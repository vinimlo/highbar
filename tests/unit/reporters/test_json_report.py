"""The report file: valid on every way out, never mistaken for an older run (spec D19)."""

from __future__ import annotations

import json
import math
import os
import subprocess
from dataclasses import replace
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from highbar.domain.models import (
    AgentConfig,
    Budget,
    Counts,
    ExecutionOutcome,
    PhrasingOutcome,
    RunSummary,
    Spec,
    Status,
    Suite,
    SuiteOutcome,
    ToolOutcome,
    TurnOutcome,
    Usage,
)
from highbar.domain.models import Test as Case
from highbar.domain.models import TestOutcome as Outcome
from highbar.engine.selection import Selection
from highbar.engine.usage import add_up, merged, turn_usage
from highbar.reporters.json_report import JsonReport, ReportError

STARTED = "2026-10-30T11:49:00.120Z"
SPEC = Spec(agent=AgentConfig(endpoint="http://x/chat"), suites=[Suite(name="S", tests=[Case()])])


def _test(*, response: str | None = "coração", args: dict[str, Any] | None = None) -> Outcome:
    tool = ToolOutcome("lookup", args if args is not None else {"q": "x"}, None, 120.0)
    late = ToolOutcome("log", {}, "boom", 1.0, late=True)
    turn = TurnOutcome("olá", response, 5.5, {"test": "abc"}, (tool, late))
    passed = ExecutionOutcome("abc", 1, STARTED, Status.PASSED, 6.0, (), (turn,))
    broken = ExecutionOutcome(
        "def", 2, STARTED, Status.ERROR, 1.0, ("HTTP error",), (TurnOutcome("olá", None, None, {}),)
    )
    return Outcome(
        id="S/olá",
        suite="S",
        name="olá",
        definition_sha256="ab" * 32,
        status=Status.ERROR,
        runs=2,
        min_pass=1,
        counts=Counts(passed=2, failed=0, error=1),
        duration_ms=7.0,
        errors=("HTTP error (1 of 2 runs)",),
        phrasings=(
            PhrasingOutcome("trigger", "olá", Status.ERROR, Counts(1, 0, 1), (passed, broken)),
            PhrasingOutcome("variation", "oi", Status.PASSED, Counts(1, 0, 0), (passed,)),
            PhrasingOutcome("conversation", None, Status.PASSED, Counts(), ()),
        ),
    )


def _summary(*tests: Outcome) -> RunSummary:
    return RunSummary(
        total=len(tests),
        passed=0,
        failed=0,
        errored=len(tests),
        duration_ms=7.0,
        variations=1,
        tests=tests,
        warnings=("careful",),
    )


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema() -> dict[str, Any]:
    schema_file = resources.files("highbar.reporters").joinpath("report.schema.json")
    return json.loads(schema_file.read_text(encoding="utf-8"))


def _closed(schema: Any) -> Any:
    """``schema`` with no room for a field it does not name."""
    if isinstance(schema, list):
        return [_closed(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    closed = {key: _closed(value) for key, value in schema.items()}
    return {**closed, "additionalProperties": False} if "properties" in schema else closed


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory outside any repository, used as the cwd."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _spec_file(directory: Path, name: str = "x.highbar.yaml") -> str:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("suites: []\n", encoding="utf-8")
    return str(path)


def _finished(path: Path, spec_path: str, summary: RunSummary, *, code: int = 1) -> dict[str, Any]:
    report = JsonReport(path, version="1.2.3")
    report.start()
    report.plan([(spec_path, SPEC)])
    report.add(spec_path, SPEC, summary, True)
    report.finish(code)
    return _read(path)


class TestSelection:
    """A run of part of the tests says so: complete and exit 0 alone read as the whole
    suite (the review of #45 at 3c16f42)."""

    def test_hb17_a_cut_run_records_its_options_and_what_it_left_out(self, workdir: Path) -> None:
        path, spec_path = workdir / "report.json", _spec_file(workdir)
        report = JsonReport(path, version="1.2.3")
        report.start()
        cut = Selection(suites=(), keywords=(), tags=("smoke",), picked=2, left_out=5)
        report.plan([(spec_path, SPEC)], selection=cut)
        report.add(spec_path, SPEC, _summary(_test()), True)
        report.finish(0)

        data = _read(path)
        assert data["selection"] == {
            "suites": [],
            "keywords": [],
            "tags": ["smoke"],
            "picked": 2,
            "left_out": 5,
        }
        # --tag left 5 tests out: part of the tests is not complete (#45's review, F1).
        assert data["complete"] is False
        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)

    def test_hb17_a_tag_that_cut_nothing_leaves_the_run_complete(self, workdir: Path) -> None:
        path, spec_path = workdir / "report.json", _spec_file(workdir)
        report = JsonReport(path, version="1.2.3")
        report.start()
        every = Selection(suites=(), keywords=(), tags=("smoke",), picked=1, left_out=0)
        report.plan([(spec_path, SPEC)], selection=every)
        report.add(spec_path, SPEC, _summary(_test()), True)
        report.finish(0)

        data = _read(path)
        assert data["complete"] is True
        assert data["selection"]["left_out"] == 0

    def test_hb17_a_whole_run_has_no_selection(self, workdir: Path) -> None:
        data = _finished(workdir / "report.json", _spec_file(workdir), _summary(_test()))

        assert data["selection"] is None


class TestStart:
    def test_j4_start_replaces_an_older_report(self, workdir: Path) -> None:
        path = workdir / "report.json"
        path.write_text('{"exit_code": 0, "complete": true}', encoding="utf-8")

        JsonReport(path, version="1.2.3").start()

        data = _read(path)
        assert data["exit_code"] is None
        assert data["complete"] is False
        assert data["specs"] == []

    def test_parent_directories_are_created(self, workdir: Path) -> None:
        path = workdir / "a" / "b" / "report.json"

        JsonReport(path, version="1.2.3").start()

        assert path.exists()

    def test_j6_unwritable_path_raises_report_error(self, workdir: Path) -> None:
        locked = workdir / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        try:
            with pytest.raises(ReportError, match="locked"):
                JsonReport(locked / "report.json", version="1.2.3").start()
        finally:
            locked.chmod(0o700)

    def test_a_directory_as_target_raises_report_error(self, workdir: Path) -> None:
        target = workdir / "reports"
        target.mkdir()

        with pytest.raises(ReportError, match="reports"):
            JsonReport(target, version="1.2.3").start()

        assert list(workdir.iterdir()) == [target]


class TestWrite:
    def test_write_leaves_no_temporary_file(self, workdir: Path) -> None:
        _finished(workdir / "report.json", _spec_file(workdir), _summary(_test()))

        assert sorted(p.name for p in workdir.iterdir()) == ["report.json", "x.highbar.yaml"]

    def test_a_failed_rename_leaves_the_old_file_and_no_temporary(
        self, workdir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = workdir / "report.json"
        report = JsonReport(path, version="1.2.3")
        report.start()
        before = path.read_bytes()

        def fail(*args: object) -> None:
            raise OSError("no space left")

        monkeypatch.setattr("highbar.reporters.json_report.os.replace", fail)

        with pytest.raises(ReportError, match="no space left"):
            report.finish(0)

        assert path.read_bytes() == before
        assert [p.name for p in workdir.iterdir()] == ["report.json"]

    def test_surrogate_in_a_response_is_still_a_valid_file(self, workdir: Path) -> None:
        path = workdir / "report.json"
        response = json.loads('"broken \\ud800 emoji"')

        data = _finished(path, _spec_file(workdir), _summary(_test(response=response)))

        turn = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]["turns"][0]
        assert "broken" in turn["response"]

    def test_nan_in_args_is_null(self, workdir: Path) -> None:
        path = workdir / "report.json"
        args = {"score": math.nan, "top": [math.inf]}

        _finished(path, _spec_file(workdir), _summary(_test(args=args)))

        # json.loads would accept the bare NaN; a strict reader would not.
        def refuse(constant: str) -> None:
            raise AssertionError(f"{constant} in the file")

        data = json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse)
        tool = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]["turns"][0]["tools"][0]
        assert tool["args"] == {"score": None, "top": [None]}

    def test_text_stays_readable(self, workdir: Path) -> None:
        path = workdir / "report.json"

        _finished(path, _spec_file(workdir), _summary(_test()))

        assert "coração" in path.read_text(encoding="utf-8")

    def test_a_value_from_yaml_that_is_not_json_is_written_as_text(self, workdir: Path) -> None:
        path = workdir / "report.json"
        summary = _summary(_test(args={"when": Path("x")}))

        data = _finished(path, _spec_file(workdir), summary)

        assert "when" in json.dumps(data)

    def test_a_key_from_yaml_that_is_not_text_is_written_as_text(self, workdir: Path) -> None:
        """`default=str` covers values only: a date as a key would end the write."""
        path = workdir / "report.json"

        data = _finished(path, _spec_file(workdir), _summary(_test(args={date(2026, 10, 30): 1})))

        (turn,) = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]["turns"]
        assert turn["tools"][0]["args"] == {"2026-10-30": 1}

    def test_file_mode_follows_the_umask(self, workdir: Path) -> None:
        path = workdir / "report.json"
        previous = os.umask(0o027)
        try:
            JsonReport(path, version="1.2.3").start()
        finally:
            os.umask(previous)

        assert path.stat().st_mode & 0o777 == 0o640

    def test_existing_file_keeps_its_mode(self, workdir: Path) -> None:
        path = workdir / "report.json"
        path.write_text("{}", encoding="utf-8")
        path.chmod(0o600)

        JsonReport(path, version="1.2.3").start()

        assert path.stat().st_mode & 0o777 == 0o600


class TestBody:
    def test_report_matches_the_schema(self, workdir: Path) -> None:
        path = workdir / "report.json"
        data = _finished(path, _spec_file(workdir), _summary(_test()))

        schema = _schema()
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.Draft202012Validator(schema).validate(data)

    def test_the_schema_names_every_field_of_the_report(self, workdir: Path) -> None:
        """The shipped schema has to allow new fields, so this checks a closed copy of it."""
        path = workdir / "report.json"
        data = _finished(path, _spec_file(workdir), _summary(_test()))

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)

    def test_i6_the_schema_accepts_a_field_it_does_not_know(self, workdir: Path) -> None:
        """A new field stays within a version, so a validating reader must not break on it."""
        path = workdir / "report.json"
        data = _finished(path, _spec_file(workdir), _summary(_test()))
        data["later"] = 1
        data["specs"][0]["later"] = 1
        data["specs"][0]["tests"][0]["later"] = 1
        execution = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]
        execution["turns"][0]["usage"] = {"prompt_tokens": 12}
        execution["turns"][0]["tools"][0]["later"] = 1

        jsonschema.Draft202012Validator(_schema()).validate(data)

    def test_hb21_a_negative_control_says_what_it_expected(self, workdir: Path) -> None:
        control = replace(_test(), status=Status.PASSED, expect_status=Status.FAILED)
        path = workdir / "report.json"

        data = _finished(path, _spec_file(workdir), _summary(control, _test()))

        first, second = data["specs"][0]["tests"]
        assert (first["status"], first["expect_status"]) == ("passed", "failed")
        assert second["expect_status"] is None
        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)

    def test_an_unfinished_report_matches_the_schema_too(self, workdir: Path) -> None:
        path = workdir / "report.json"
        JsonReport(path, version="1.2.3").start()

        jsonschema.Draft202012Validator(_schema()).validate(_read(path))

    def test_the_body_says_what_ran(self, workdir: Path) -> None:
        spec_path = _spec_file(workdir)

        data = _finished(workdir / "report.json", spec_path, _summary(_test()), code=1)

        assert data["schema_version"] == 1
        assert data["highbar_version"] == "1.2.3"
        assert data["exit_code"] == 1
        assert data["complete"] is True
        assert data["stopped"] is None
        assert data["summary"] == {
            "total": 1,
            "passed": 0,
            "failed": 0,
            "errored": 1,
            "variations": 1,
        }
        (spec,) = data["specs"]
        assert spec["path"] == spec_path
        assert spec["complete"] is True
        assert spec["warnings"] == ["careful"]
        (test,) = spec["tests"]
        assert test["status"] == "error"
        assert test["counts"] == {"passed": 2, "failed": 0, "error": 1}

    def test_sha256_is_the_file_as_it_was_planned(self, workdir: Path) -> None:
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "report.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, SPEC)])
        expected = __import__("hashlib").sha256(Path(spec_path).read_bytes()).hexdigest()

        Path(spec_path).write_text("changed during the run\n", encoding="utf-8")
        report.add(spec_path, SPEC, _summary(), True)
        report.finish(0)

        assert _read(workdir / "report.json")["specs"][0]["sha256"] == expected

    def test_complete_needs_every_planned_spec(self, workdir: Path) -> None:
        first, second = _spec_file(workdir, "a.highbar.yaml"), _spec_file(workdir, "b.highbar.yaml")
        report = JsonReport(workdir / "report.json", version="1.2.3")
        report.start()
        report.plan([(first, SPEC), (second, SPEC)])
        report.add(first, SPEC, _summary(), True)
        report.finish(0)

        assert _read(workdir / "report.json")["complete"] is False

    def test_a_spec_that_stopped_is_not_complete(self, workdir: Path) -> None:
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "report.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, SPEC)])
        report.add(spec_path, SPEC, _summary(), False)
        report.stop("interrupted", "stopped by signal 15")
        report.finish(143)

        data = _read(workdir / "report.json")
        assert data["complete"] is False
        assert data["specs"][0]["complete"] is False
        assert data["stopped"] == {
            "reason": "interrupted",
            "message": "stopped by signal 15",
            "unfinished_totals": None,
        }
        assert data["exit_code"] == 143

    def test_i19_what_tests_left_halfway_spent_is_under_stopped(self, workdir: Path) -> None:
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "report.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, SPEC)])
        report.add(spec_path, SPEC, replace(_summary(), unfinished=(USAGE, None)), False)
        report.stop("interrupted", "stopped by Ctrl-C")
        report.finish(130)

        data = _read(workdir / "report.json")
        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        # Half a test is no result: its cost is in no total, only under `stopped`.
        assert data["totals"] is None
        assert data["specs"][0]["totals"] is None
        unfinished = data["stopped"]["unfinished_totals"]
        assert (unfinished["turns"], unfinished["cost"]) == (2, {"USD": 0.00021})
        assert unfinished["complete"] is False

    def test_i58_usage_without_a_cost_is_in_the_untagged_totals(self, workdir: Path) -> None:
        tokens = Usage(input_tokens=100, output_tokens=10)
        summary = replace(_summary(), untagged=(tokens,))

        data = _finished(workdir / "report.json", _spec_file(workdir), summary)

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        untagged = data["untagged_totals"]
        assert (untagged["input_tokens"], untagged["cost"]) == (100, {})
        assert untagged["warnings"] == ["1 of 1 turn with no cost"]
        assert data["specs"][0]["untagged_totals"] == untagged
        assert (data["totals"], data["specs"][0]["totals"]) == (None, None)

    def test_i58_two_currencies_are_kept_apart(self, workdir: Path) -> None:
        euro, dollar = Usage(cost=1.5, currency="EUR"), Usage(cost=9.0, currency="USD")
        summary = replace(_summary(), untagged=(euro, dollar))

        data = _finished(workdir / "report.json", _spec_file(workdir), summary)

        assert data["untagged_totals"]["cost"] == {"EUR": 1.5, "USD": 9.0}

    def test_stopped_message_is_masked(self, workdir: Path) -> None:
        agent = AgentConfig(endpoint="http://x/chat", secrets={"s3cr3t-value": "TOKEN"})
        spec = Spec(agent=agent, suites=[])
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "report.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, spec)])
        report.stop("crashed", "ValueError: bad s3cr3t-value")
        report.finish(1)

        assert _read(workdir / "report.json")["stopped"]["message"] == "ValueError: bad ${TOKEN}"


USAGE = Usage(
    model="gpt-4o-mini",
    provider="openai",
    input_tokens=1000,
    output_tokens=200,
    cached_input_tokens=800,
    cost=0.00021,
    currency="USD",
    llm_calls=2,
)


def _spending(*usages: Usage | None) -> RunSummary:
    """One test of one execution with a turn per usage, summed at every level."""
    totals = add_up(usages)
    turns = tuple(
        TurnOutcome("olá", "oi", 5.5, {"test": "abc"}, usage=usage, budget=Budget(max_cost=0.5))
        for usage in usages
    )
    execution = ExecutionOutcome("abc", 1, STARTED, Status.PASSED, 6.0, (), turns, totals)
    phrasing = PhrasingOutcome("conversation", None, Status.PASSED, Counts(1), (execution,))
    test = Outcome(
        id="S/olá",
        suite="S",
        name="olá",
        definition_sha256="ab" * 32,
        status=Status.PASSED,
        runs=1,
        min_pass=1,
        counts=Counts(1),
        duration_ms=7.0,
        phrasings=(phrasing,),
        budget=Budget(max_input_tokens=2000),
        totals=totals,
    )
    return RunSummary(
        total=1,
        passed=1,
        failed=0,
        errored=0,
        duration_ms=7.0,
        tests=(test,),
        totals=totals,
        suites=(SuiteOutcome("S", totals),),
    )


class TestUsage:
    def test_ac2_each_turn_shows_every_field_and_the_closed_schema_names_them(
        self, workdir: Path
    ) -> None:
        data = _finished(workdir / "r.json", _spec_file(workdir), _spending(USAGE))

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        (turn,) = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]["turns"]
        assert turn["usage"] == {
            "model": "gpt-4o-mini",
            "provider": "openai",
            "input_tokens": 1000,
            "output_tokens": 200,
            "cached_input_tokens": 800,
            "cost": 0.00021,
            "currency": "USD",
            "llm_calls": 2,
        }
        assert turn["budget"] == {"max_input_tokens": None, "max_cost": 0.5}

    def test_ac4_every_level_has_its_sum(self, workdir: Path) -> None:
        data = _finished(workdir / "r.json", _spec_file(workdir), _spending(USAGE, USAGE))

        expected = {
            "turns": 2,
            "input_tokens": 2000,
            "output_tokens": 400,
            "cached_input_tokens": 1600,
            "llm_calls": 4,
            "cost": {"USD": 0.00042},
            "complete": True,
            "warnings": [],
        }
        (spec,) = data["specs"]
        (test,) = spec["tests"]
        assert data["totals"] == expected
        assert spec["totals"] == expected
        assert spec["suites"] == [{"name": "S", "totals": expected}]
        assert test["totals"] == expected
        assert test["phrasings"][0]["executions"][0]["totals"] == expected
        assert test["budget"] == {"max_input_tokens": 2000, "max_cost": None}

    def test_ac4_the_run_adds_up_its_specs(self, workdir: Path) -> None:
        first, second = _spec_file(workdir, "a.highbar.yaml"), _spec_file(workdir, "b.highbar.yaml")
        report = JsonReport(workdir / "r.json", version="1.2.3")
        report.start()
        report.add(first, SPEC, _spending(USAGE), True)
        report.add(second, SPEC, _spending(USAGE), True)
        report.finish(0)

        data = _read(workdir / "r.json")

        assert data["totals"]["input_tokens"] == 2000
        assert data["totals"]["cost"] == {"USD": 0.00042}
        assert [spec["totals"]["input_tokens"] for spec in data["specs"]] == [1000, 1000]

    def test_ac5_a_partial_sum_is_marked_in_the_file(self, workdir: Path) -> None:
        euro = Usage(input_tokens=1, output_tokens=1, cost=1.5, currency="EUR")

        data = _finished(workdir / "r.json", _spec_file(workdir), _spending(USAGE, euro, None))

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        totals = data["totals"]
        assert totals["cost"] == {"USD": 0.00021, "EUR": 1.5}
        assert totals["complete"] is False
        assert "1 of 3 turns with no usage" in totals["warnings"]

    def test_q3_a_turn_of_several_records_fits_the_closed_schema(self, workdir: Path) -> None:
        euro = Usage(cost=1.5, currency="EUR")
        turn = turn_usage([USAGE, euro], [USAGE])

        data = _finished(workdir / "r.json", _spec_file(workdir), _spending(turn))

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        (shown,) = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]["turns"]
        assert (shown["usage"]["cost"], shown["usage"]["currency"]) == (None, None)
        assert data["totals"]["cost"] == {"USD": 0.00021, "EUR": 1.5}
        assert "1 of 1 turn next to usage with no test context" in " ".join(
            data["totals"]["warnings"]
        )

    def test_a_tools_own_records_key_stays_in_the_file(self, workdir: Path) -> None:
        """What leaves the file is a field of a usage, not a key of what the agent sent."""
        test = _test(args={"records": [1], "unattributed": 2})

        data = _finished(workdir / "r.json", _spec_file(workdir), _summary(test))

        execution = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]
        assert execution["turns"][0]["tools"][0]["args"] == {"records": [1], "unattributed": 2}

    def test_merged_is_the_sum_the_file_shows(self, workdir: Path) -> None:
        turn = merged([USAGE, USAGE])

        data = _finished(workdir / "r.json", _spec_file(workdir), _spending(turn))

        assert data["totals"]["input_tokens"] == 2000
        (shown,) = data["specs"][0]["tests"][0]["phrasings"][0]["executions"][0]["turns"]
        assert shown["usage"]["input_tokens"] == 2000

    def test_ac1_a_report_without_usage_has_null_totals(self, workdir: Path) -> None:
        data = _finished(workdir / "r.json", _spec_file(workdir), _summary(_test()))

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        assert data["totals"] is None
        assert data["specs"][0]["totals"] is None

    def test_an_unfinished_report_has_no_totals_yet(self, workdir: Path) -> None:
        path = workdir / "r.json"
        JsonReport(path, version="1.2.3").start()

        assert _read(path)["totals"] is None

    def test_ac12_budget_exceeded_is_a_reason_the_schema_knows(self, workdir: Path) -> None:
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "r.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, SPEC)])
        report.add(spec_path, SPEC, _spending(USAGE), False)
        report.stop("budget_exceeded", "--max-cost 0.0001: the run spent 0.00021 USD")
        report.finish(3)

        data = _read(workdir / "r.json")

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        assert data["stopped"]["reason"] == "budget_exceeded"
        assert (data["exit_code"], data["complete"]) == (3, False)
        assert data["totals"]["cost"] == {"USD": 0.00021}

    @staticmethod
    def _stopped_after_every_spec(workdir: Path, reason: str, code: int) -> dict[str, Any]:
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "r.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, SPEC)])
        report.add(spec_path, SPEC, _spending(USAGE), True)
        report.stop(reason, "the reason")
        report.finish(code)
        return _read(workdir / "r.json")

    def test_hb32_a_ceiling_passed_once_every_test_ran_leaves_the_run_complete(
        self, workdir: Path
    ) -> None:
        data = self._stopped_after_every_spec(workdir, "budget_exceeded", 3)

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        assert data["stopped"]["reason"] == "budget_exceeded"
        assert (data["exit_code"], data["complete"]) == (3, True)

    def test_hb32_any_other_stop_leaves_the_run_incomplete(self, workdir: Path) -> None:
        """Only the ceiling and repeated errors can come at the end; the rest stop a run
        halfway."""
        assert self._stopped_after_every_spec(workdir, "interrupted", 130)["complete"] is False

    def test_hb34_ac12_repeated_errors_is_a_reason_the_schema_knows(self, workdir: Path) -> None:
        enum = _schema()["properties"]["stopped"]["oneOf"][1]["properties"]["reason"]["enum"]

        assert {"budget_exceeded", "repeated_errors"} <= set(enum)

    def test_hb34_ac8_repeated_errors_at_the_last_execution_leave_the_run_complete(
        self, workdir: Path
    ) -> None:
        data = self._stopped_after_every_spec(workdir, "repeated_errors", 4)

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        assert data["stopped"]["reason"] == "repeated_errors"
        assert (data["exit_code"], data["complete"]) == (4, True)

    def test_hb34_ac7_repeated_errors_in_the_middle_of_a_spec_leave_it_incomplete(
        self, workdir: Path
    ) -> None:
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "r.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, SPEC)])
        report.add(spec_path, SPEC, _summary(_test()), False)
        report.stop("repeated_errors", "5 executions in a row failed with HTTP 500 from x")
        report.finish(4)

        data = _read(workdir / "r.json")

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        assert (data["exit_code"], data["complete"]) == (4, False)
        assert data["specs"][0]["complete"] is False
        assert data["stopped"] == {
            "reason": "repeated_errors",
            "message": "5 executions in a row failed with HTTP 500 from x",
            "unfinished_totals": None,
        }

    def test_hb34_ac9_the_message_is_masked_in_the_file(self, workdir: Path) -> None:
        agent = AgentConfig(endpoint="http://x/chat", secrets={"s3cr3t-value": "KEY"})
        spec = Spec(agent=agent, suites=[])
        spec_path = _spec_file(workdir)
        report = JsonReport(workdir / "r.json", version="1.2.3")
        report.start()
        report.plan([(spec_path, spec)])
        report.stop("repeated_errors", "failed with HTTP 500 from http://x/chat?key=s3cr3t-value")
        report.finish(4)

        message = _read(workdir / "r.json")["stopped"]["message"]

        assert message == "failed with HTTP 500 from http://x/chat?key=${KEY}"

    def test_hb34_ac12_a_report_from_before_repeated_errors_is_still_valid(
        self, workdir: Path
    ) -> None:
        """The reason was added to the enum: the reports it already took still pass."""
        data = self._stopped_after_every_spec(workdir, "budget_exceeded", 3)

        jsonschema.Draft202012Validator(_closed(_schema())).validate(data)
        assert data["stopped"]["reason"] == "budget_exceeded"


class TestGit:
    @staticmethod
    def _repository(root: Path) -> None:
        def git(*args: str) -> None:
            subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

        root.mkdir(parents=True, exist_ok=True)
        git("init", "-q")
        (root / "f").write_text("x", encoding="utf-8")
        git("add", "f")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")

    def test_j14_key_is_relative_to_the_repository(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._repository(tmp_path)
        _spec_file(tmp_path / "evals" / "specs")
        monkeypatch.chdir(tmp_path / "evals")

        data = _finished(tmp_path / "r.json", "specs/x.highbar.yaml", _summary())

        (spec,) = data["specs"]
        assert spec["path"] == "specs/x.highbar.yaml"
        assert spec["key"] == "evals/specs/x.highbar.yaml"
        assert len(data["git_sha"]) == 40

    @pytest.mark.parametrize("work_tree", [False, True])
    def test_m7_key_is_the_same_with_git_variables_exported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work_tree: bool
    ) -> None:
        """A git hook exports GIT_DIR, and then git takes the cwd for the top level."""
        self._repository(tmp_path)
        _spec_file(tmp_path / "evals" / "specs")
        monkeypatch.chdir(tmp_path / "evals" / "specs")
        monkeypatch.setenv("GIT_DIR", str(tmp_path / ".git"))
        if work_tree:
            monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "evals"))

        data = _finished(tmp_path / "r.json", "x.highbar.yaml", _summary())

        assert data["specs"][0]["key"] == "evals/specs/x.highbar.yaml"

    def test_key_is_the_path_outside_a_repository(self, workdir: Path) -> None:
        _spec_file(workdir)

        data = _finished(workdir / "r.json", "x.highbar.yaml", _summary())

        assert data["specs"][0]["key"] == "x.highbar.yaml"

    def test_git_sha_is_null_outside_a_repository(self, workdir: Path) -> None:
        data = _finished(workdir / "r.json", _spec_file(workdir), _summary())

        assert data["git_sha"] is None

    def test_git_that_is_not_installed_is_null(
        self, workdir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATH", str(workdir))

        data = _finished(workdir / "r.json", _spec_file(workdir), _summary())

        assert data["git_sha"] is None
