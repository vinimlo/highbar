"""Tests for shared subset_match utility."""

from __future__ import annotations

import pytest

from highbar.assertions._match import (
    _NEAR_MISSES,
    MATCHER_KEYS,
    _stem,
    subset_match,
    validate_expected,
)


class TestSubsetMatch:
    def test_none_expected_returns_true(self) -> None:
        assert subset_match(None, {"a": 1}) is True

    def test_non_dict_actual_returns_false(self) -> None:
        assert subset_match({"a": 1}, "not a dict") is False
        assert subset_match({"a": 1}, 42) is False
        assert subset_match({"a": 1}, [1, 2]) is False

    def test_subset_match_succeeds(self) -> None:
        assert subset_match({"a": 1}, {"a": 1, "b": 2}) is True

    def test_exact_match_succeeds(self) -> None:
        assert subset_match({"a": 1, "b": 2}, {"a": 1, "b": 2}) is True

    def test_missing_key_fails(self) -> None:
        assert subset_match({"a": 1, "c": 3}, {"a": 1, "b": 2}) is False

    def test_value_mismatch_fails(self) -> None:
        assert subset_match({"a": 1}, {"a": 2}) is False

    def test_empty_expected_matches_anything(self) -> None:
        assert subset_match({}, {"a": 1}) is True
        assert subset_match({}, {}) is True

    def test_none_actual_returns_false(self) -> None:
        assert subset_match({"a": 1}, None) is False


class TestMatchers:
    """Matcher dicts in expected values: contains, icontains, matches, equals and negations."""

    def test_icontains_ignores_case(self) -> None:
        """The motivating bug: the model writes 'Coca-Cola' one run and 'coca-cola' the next."""
        assert subset_match({"product": {"icontains": "coca"}}, {"product": "Coca-Cola"})
        assert subset_match({"product": {"icontains": "COCA"}}, {"product": "coca-cola"})

    def test_contains_is_case_sensitive_like_response_contains(self) -> None:
        assert subset_match({"product": {"contains": "Coca"}}, {"product": "Coca-Cola"})
        assert not subset_match({"product": {"contains": "coca"}}, {"product": "Coca-Cola"})
        assert not subset_match({"country": {"contains": "US"}}, {"country": "business"})

    def test_contains_fails_when_absent(self) -> None:
        assert not subset_match({"product": {"contains": "pizza"}}, {"product": "Coca-Cola"})
        assert not subset_match({"product": {"icontains": "pizza"}}, {"product": "Coca-Cola"})

    def test_matches_applies_a_regex(self) -> None:
        assert subset_match({"order_id": {"matches": r"^\d+$"}}, {"order_id": "12345"})
        assert not subset_match({"order_id": {"matches": r"^\d+$"}}, {"order_id": "abc"})

    def test_text_matchers_coerce_numbers(self) -> None:
        """`contains` and `matches` agree on what a number looks like."""
        assert subset_match({"qty": {"matches": r"^\d+$"}}, {"qty": 42})
        assert subset_match({"order_id": {"contains": "123"}}, {"order_id": 12345})
        assert subset_match({"order_id": {"not_contains": "9"}}, {"order_id": 12345})

    @pytest.mark.parametrize("actual", [None, {"code": "abc"}, ["abc"]])
    def test_matches_never_matches_none_or_containers(self, actual: object) -> None:
        """str(None) is 'None', which would otherwise satisfy ^[a-zA-Z]+$."""
        assert not subset_match({"v": {"matches": r"^[a-zA-Z]+$"}}, {"v": actual})
        assert not subset_match({"v": {"matches": ".*"}}, {"v": actual})

    def test_not_contains(self) -> None:
        assert subset_match({"text": {"not_contains": "pizza"}}, {"text": "Coca-Cola"})
        assert not subset_match({"text": {"not_contains": "Coca"}}, {"text": "Coca-Cola"})
        assert subset_match({"text": {"not_contains": "coca"}}, {"text": "Coca-Cola"})
        assert not subset_match({"text": {"not_icontains": "coca"}}, {"text": "Coca-Cola"})

    @pytest.mark.parametrize("key", ["not_contains", "not_icontains"])
    @pytest.mark.parametrize("actual", [None, {"code": "timeout"}, {"code": 504}])
    def test_negation_fails_when_it_cannot_be_evaluated(self, key: str, actual: object) -> None:
        """A negative assertion on None or a dict checked nothing, so it must not be green."""
        assert not subset_match({"error": {key: "timeout"}}, {"error": actual})

    def test_contains_on_a_list_is_membership(self) -> None:
        assert subset_match({"tags": {"contains": "drink"}}, {"tags": ["drink", "cold"]})
        assert not subset_match({"tags": {"contains": "food"}}, {"tags": ["drink", "cold"]})
        assert not subset_match({"tags": {"contains": "Drink"}}, {"tags": ["drink", "cold"]})
        assert subset_match({"tags": {"icontains": "Drink"}}, {"tags": ["drink", "cold"]})
        assert subset_match({"tags": {"not_contains": "food"}}, {"tags": ["drink", "cold"]})
        assert not subset_match({"tags": {"not_contains": "drink"}}, {"tags": ["drink", "cold"]})

    def test_several_conditions_must_all_hold(self) -> None:
        matcher = {"name": {"icontains": "coca", "not_icontains": "zero"}}

        assert subset_match(matcher, {"name": "Coca-Cola"})
        assert not subset_match(matcher, {"name": "Coca-Cola Zero"})

    def test_matchers_work_at_any_depth(self) -> None:
        expected = {"order": {"status": {"contains": "ship"}}}

        assert subset_match(expected, {"order": {"status": "shipped", "id": 7}})
        assert not subset_match(expected, {"order": {"status": "pending", "id": 7}})

    def test_equals_escapes_a_literal_that_looks_like_a_matcher(self) -> None:
        """A param whose real value is `{"contains": "x"}` must still be comparable."""
        literal = {"contains": "x"}

        assert subset_match({"payload": {"equals": literal}}, {"payload": literal})
        assert not subset_match({"payload": {"equals": literal}}, {"payload": {"contains": "y"}})

    def test_equals_is_exact_for_nested_dicts(self) -> None:
        """The way to opt out of subset matching one level down."""
        assert subset_match({"opts": {"equals": {"size": "L"}}}, {"opts": {"size": "L"}})
        assert not subset_match(
            {"opts": {"equals": {"size": "L"}}}, {"opts": {"size": "L", "ice": True}}
        )


class TestLiteralsAreUnchanged:
    """The original behaviour must not regress: a plain value compares by equality."""

    def test_exact_equality_still_applies(self) -> None:
        assert subset_match({"order_id": "12345"}, {"order_id": "12345"})
        assert not subset_match({"order_id": "12345"}, {"order_id": "54321"})

    def test_case_still_matters_for_a_plain_string(self) -> None:
        assert not subset_match({"product": "coca-cola"}, {"product": "Coca-Cola"})

    def test_a_nested_dict_that_is_not_a_matcher_is_subset_matched(self) -> None:
        assert subset_match({"opts": {"size": "L"}}, {"opts": {"size": "L"}})
        assert subset_match({"opts": {"size": "L"}}, {"opts": {"size": "L", "ice": True}})
        assert not subset_match({"opts": {"size": "L"}}, {"opts": {"size": "M"}})
        assert not subset_match({"opts": {"size": "L"}}, {"opts": "L"})


# Every key the plural fold reaches and refuses, with the matcher it was meant to be
# (I57). test_i57_the_list_is_every_key_the_fold_reaches keeps it whole.
_PLURAL_SLIPS = [
    ("matchs", "matches"),
    ("equal", "equals"),  # a word, but `equals` takes any value: it could be a slip
    ("equales", "equals"),
    ("contain", "contains"),  # a word, but also one letter from `contains` (I27)
    ("containes", "contains"),
    ("lenes", "len"),
    ("ins", "in"),
    ("ines", "in"),
    ("alls", "all"),
    ("alles", "all"),
    ("anys", "any"),
    ("anyes", "any"),
    ("gts", "gt"),
    ("gtes", "gt"),
    ("gtees", "gte"),
    ("lts", "lt"),
    ("ltes", "lt"),
    ("ltees", "lte"),
    ("len_ltees", "len_lte"),
    ("chars_ltees", "chars_lte"),
    ("matches_schemas", "matches_schema"),
    ("matches_schemaes", "matches_schema"),
    ("contains_alls", "contains_all"),
    ("contains_alles", "contains_all"),
    ("icontain", "icontains"),
    ("icontaines", "icontains"),
    ("imatch", "imatches"),
    ("imatchs", "imatches"),
    ("not_match", "not_matches"),
    ("not_matchs", "not_matches"),
    ("not_contain", "not_contains"),
    ("not_containes", "not_contains"),
    ("not_icontain", "not_icontains"),
    ("not_icontaines", "not_icontains"),
    ("not_imatch", "not_imatches"),
    ("not_imatchs", "not_imatches"),
]


class TestValidateExpected:
    """Malformed matchers are rejected up front, by the parser."""

    @pytest.mark.parametrize(
        "expected",
        [
            None,
            {"order_id": "123"},
            {"product": {"icontains": "coca", "not_icontains": "zero"}},
            {"order": {"status": {"matches": "^ship"}}},
            # The operand of `equals` is a literal: anything goes inside it.
            {"filter": {"equals": {"contain": "x", "matches": "[0-9"}}},
            {"opts": {"size": "L", "container": "cup"}},
        ],
    )
    def test_accepts_well_formed_values(self, expected: object) -> None:
        validate_expected(expected, "params")

    def test_rejects_an_invalid_regex(self) -> None:
        with pytest.raises(ValueError, match=r"params\.order_id: invalid regex"):
            validate_expected({"order_id": {"matches": "[0-9"}}, "params")

    def test_rejects_a_non_string_regex(self) -> None:
        with pytest.raises(ValueError, match="needs a regex string"):
            validate_expected({"order_id": {"matches": 123}}, "params")

    def test_rejects_a_misspelled_matcher(self) -> None:
        """`{contain: ...}` would otherwise be compared as a literal dict, silently."""
        with pytest.raises(ValueError, match="did you mean 'contains'"):
            validate_expected({"product": {"contain": "coca"}}, "params")

    @pytest.mark.parametrize(
        ("key", "intended"),
        [
            ("not_contian", "not_contains"),  # two letters swapped
            ("mathces", "matches"),
            ("eqauls", "equals"),
            ("contian", "contains"),
            ("contans", "contains"),  # a letter missing, in a long name
            ("not_imatchs", "not_imatches"),
            ("containss", "contains"),  # a letter too many
            ("contsins", "contains"),  # a wrong letter, in a long name
            ("len_let", "len_lte"),
            ("Not-Contian", "not_contains"),
        ],
    )
    def test_i27_rejects_a_matcher_one_letter_off(self, key: str, intended: str) -> None:
        """A typo the case and plural folding missed was compared as a literal dict.

        `{order_id: {not_contian: "1043"}}` passed `highbar validate`, then failed every
        run with "params: expected {'order_id': {'not_contian': '1043'}}, got {'order_id':
        '1042'}", on an agent that did exactly what the test meant to check.
        """
        with pytest.raises(
            ValueError,
            match=rf"params\.order_id: unknown matcher '{key}' — did you mean '{intended}'\?",
        ):
            validate_expected({"order_id": {key: "1043"}}, "params")

    @pytest.mark.parametrize(
        "key",
        # One letter from a matcher, and ordinary names in an argument: `matches` is one
        # wrong letter from `batches` and `matched`, one extra from `matchers`, and its
        # stem `match` one more than `math`; `quals` is one short of `equals`, `in` of `min`.
        [
            "container",
            "batches",
            "patches",
            "matched",
            "matcher",
            "matchers",
            "math",
            "maths",
            "quals",
            "min",
            "id",
            "many",
        ],
    )
    def test_i27_accepts_a_word_near_a_matcher(self, key: str) -> None:
        validate_expected({"filter": {key: "x", "size": "L"}}, "params")

    @pytest.mark.parametrize(
        "key",
        [
            "len_gte",  # `len_` with a bound it does not have
            "len_gt",
            "len_lt",
            "not_equals",  # `not_` before a name that has no negative
            "not_in",
            "not_lt",
            "not_any",
            "not_all",
            "not_len",
            "not_equal",  # and a plural dropped on top
            "iequals",  # `i` before a name that has no case-blind form
            "contains_any",  # `_any` and `_all` after a name that has neither
            "matches_all",
            "equals_any",
            "in_any",
            "icontains_any",
            "not_contains_all",
            "Not-Equals",
            "len-gte",
        ],
    )
    def test_i56_rejects_a_matcher_name_that_does_not_exist(self, key: str) -> None:
        """A name made of the parts of real matchers was compared as a literal dict.

        `{order_id: {not_equals: "9999"}}` passed `highbar validate`, then failed every
        run with "params: expected {'order_id': {'not_equals': '9999'}}, got {'order_id':
        '1042'}", on an agent that did exactly what the test meant to check.
        """
        with pytest.raises(
            ValueError,
            match=(
                rf"params\.order_id: unknown matcher '{key}' — highbar has no matcher by "
                r"that name \(the matchers are all, any, chars_lte, contains, .*, not_matches\)\. "
                r"For a literal dict with this key, wrap it as \{equals: \{\.\.\.\}\}$"
            ),
        ):
            validate_expected({"order_id": {key: "9999"}}, "params")

    def test_i56_rejects_it_beside_ordinary_keys(self) -> None:
        with pytest.raises(ValueError, match="unknown matcher 'not_in'"):
            validate_expected({"filter": {"not_in": ["a"], "size": "L"}}, "params")

    def test_i56_rejects_it_inside_an_item_matcher(self) -> None:
        with pytest.raises(
            ValueError, match=r"params\.docs\.any\.chunks: unknown matcher 'len_gte'"
        ):
            validate_expected({"docs": {"any": {"chunks": {"len_gte": 1}}}}, "params")

    @pytest.mark.parametrize(
        "key",
        # Argument names that start or end like a matcher and are not built from one:
        # `match_all` is an Elasticsearch query, `not_before` a time bound.
        [
            "not_before",
            "not_after",
            "match_all",
            "match_any",
            "in_stock",
            "any_of",
            "all_of",
            "index",
            "items",
            "intent",
            "length",
            "len_max",
            "contains_text",
            "notes",
        ],
    )
    def test_i56_accepts_a_word_made_like_a_matcher(self, key: str) -> None:
        validate_expected({"filter": {key: "x", "size": "L"}}, "params")
        validate_expected({"filter": {key: "x"}}, "params")

    def test_i56_a_literal_with_such_a_key_is_wrapped_in_equals(self) -> None:
        literal = {"equals": {"not_equals": "9999"}}
        validate_expected({"order_id": literal}, "params")
        assert subset_match({"order_id": literal}, {"order_id": {"not_equals": "9999"}})
        assert not subset_match({"order_id": literal}, {"order_id": "1042"})

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("match", {"title": "coca"}),
            ("match", {}),
            ("match", ["coca", "pepsi"]),
            ("match", {"contains": "coca"}),
            ("lens", "50mm"),
            ("lens", None),
            ("lens", True),
            ("lens", 1.8),
            ("lens", -1),
            ("lens", {"contains": "50"}),
        ],
    )
    def test_i57_accepts_a_word_with_a_value_its_matcher_is_never_given(
        self, key: str, value: object
    ) -> None:
        """Dropping or adding a plural to a matcher name makes these words.

        `{query: {match: {title: "x"}}}` failed `highbar validate` with "did you mean
        'matches'?", and `{camera: {lens: "50mm"}}` with "did you mean 'len'?".
        """
        validate_expected({"filter": {key: value}}, "params")
        validate_expected({"filter": {key: value, "size": "L"}}, "params")

    @pytest.mark.parametrize(
        ("key", "value", "intended"),
        [
            ("match", "^coca", "matches"),
            ("match", "", "matches"),
            ("match", 1042, "matches"),
            ("match", 10.5, "matches"),
            ("match", True, "matches"),
            ("match", None, "matches"),
            ("lens", 3, "len"),
            ("lens", 0, "len"),
            ("equal", "1042", "equals"),  # `equals` takes any value, an object too
            ("equal", {"id": "1042"}, "equals"),
            ("equal", True, "equals"),
            ("contain", {"id": "1042"}, "contains"),
        ],
    )
    def test_i57_refuses_a_word_with_a_value_its_matcher_could_be_given(
        self, key: str, value: object, intended: str
    ) -> None:
        """`{title: {match: "^coca"}}` read as an object fails an agent that did right."""
        for keys in ({key: value}, {key: value, "size": "L"}):
            with pytest.raises(ValueError, match=rf"'{key}' — did you mean '{intended}'\?"):
                validate_expected({"title": keys}, "params")

    def test_i57_the_value_under_a_word_is_still_checked(self) -> None:
        with pytest.raises(ValueError, match=r"params\.query\.match\.title: unknown matcher"):
            validate_expected({"query": {"match": {"title": {"matchs": "^c"}}}}, "params")
        with pytest.raises(ValueError, match=r"params\.query\.match\.title: invalid regex"):
            validate_expected({"query": {"match": {"title": {"matches": "[0-9"}}}}, "params")

    def test_i57_a_refused_word_is_wrapped_in_equals(self) -> None:
        literal = {"equals": {"match": True}}
        validate_expected({"filter": literal}, "params")
        assert subset_match({"filter": literal}, {"filter": {"match": True}})
        assert not subset_match({"filter": literal}, {"filter": {"match": False}})

    def test_i57_the_elasticsearch_match_query_is_compared_as_written(self) -> None:
        expected = {"query": {"match": {"title": "coca"}}}
        validate_expected(expected, "params")
        assert subset_match(expected, {"query": {"match": {"title": "coca"}}, "size": 10})
        assert not subset_match(expected, {"query": {"match": {"title": "pepsi"}}})
        assert not subset_match(expected, {"query": "coca"})

    @pytest.mark.parametrize(
        ("key", "intended"),
        [
            *_PLURAL_SLIPS,
            # A word written another way is a slip on top of the plural.
            ("Match", "matches"),
            ("EQUAL", "equals"),
            ("Lens", "len"),
        ],
    )
    def test_i57_a_plural_slip_is_still_refused(self, key: str, intended: str) -> None:
        with pytest.raises(
            ValueError,
            match=rf"params\.order_id: unknown matcher '{key}' — did you mean '{intended}'\?",
        ):
            validate_expected({"order_id": {key: "1043"}}, "params")

    def test_i57_the_list_is_every_key_the_fold_reaches(self) -> None:
        """A matcher added later brings its own plural slips: they must be listed above."""
        reached = {
            typed
            for key in MATCHER_KEYS
            for typed in (_stem(key), _stem(key) + "s", _stem(key) + "es")
            if typed not in MATCHER_KEYS and _stem(typed) in _NEAR_MISSES
        }
        assert reached == {key for key, _ in _PLURAL_SLIPS} | {"match", "lens"}
        assert len(reached) == 38

    @pytest.mark.parametrize("key", ["not_equal", "iequal"])
    def test_i57_a_word_inside_a_matcher_name_is_still_refused(self, key: str) -> None:
        """The words are accepted alone: with a matcher's affixes they are no word."""
        with pytest.raises(ValueError, match=rf"unknown matcher '{key}'"):
            validate_expected({"order_id": {key: "1043"}}, "params")

    def test_i57_a_word_beside_a_matcher_still_mixes(self) -> None:
        with pytest.raises(ValueError, match="mixes matcher keys"):
            validate_expected({"title": {"matches": "^c", "match": "coca"}}, "params")

    def test_rejects_a_matcher_mixed_with_other_keys(self) -> None:
        with pytest.raises(ValueError, match="mixes matcher keys"):
            validate_expected({"product": {"contains": "coca", "size": "L"}}, "params")

    def test_rejects_a_bad_matcher_nested_in_a_literal_dict(self) -> None:
        with pytest.raises(ValueError, match=r"result\.order\.status"):
            validate_expected({"order": {"status": {"matches": "("}}}, "result")


class TestIgnoringCase:
    def test_imatches_finds_what_matches_misses(self) -> None:
        answer = {"note": "Onze anos de garantia"}

        assert subset_match({"note": {"imatches": "^onze anos"}}, answer)
        assert not subset_match({"note": {"matches": "^onze anos"}}, answer)
        assert not subset_match({"note": {"imatches": "^seis anos"}}, answer)

    def test_not_imatches_refuses_what_not_matches_lets_through(self) -> None:
        answer = {"note": "Onze anos de garantia"}

        assert not subset_match({"note": {"not_imatches": "onze"}}, answer)
        assert subset_match({"note": {"not_matches": "onze"}}, answer)
        assert subset_match({"note": {"not_imatches": "seis"}}, answer)

    @pytest.mark.parametrize("actual", [None, {"a": 1}, ["abc"]])
    def test_a_value_with_no_text_form_fails_both(self, actual: object) -> None:
        assert not subset_match({"v": {"imatches": ".*"}}, {"v": actual})
        assert not subset_match({"v": {"not_imatches": "x"}}, {"v": actual})

    @pytest.mark.parametrize("key", ["imatches", "not_imatches"])
    def test_invalid_regex_is_rejected(self, key: str) -> None:
        with pytest.raises(ValueError, match=rf"params.note: invalid regex in '{key}'"):
            validate_expected({"note": {key: "("}}, "params")

    @pytest.mark.parametrize("key", ["imatches", "not_imatches"])
    def test_a_pattern_has_to_be_text(self, key: str) -> None:
        with pytest.raises(ValueError, match=rf"'{key}' needs a regex string"):
            validate_expected({"note": {key: 123}}, "params")


class TestNotMatches:
    def test_not_matches_in_params_and_on_a_non_text_value(self) -> None:
        assert subset_match({"note": {"not_matches": "[0-9]{16}"}}, {"note": "card on file"})
        assert not subset_match(
            {"note": {"not_matches": "[0-9]{16}"}}, {"note": "card 4111111111111111"}
        )
        # Like the other negatives: a value it cannot read is a failure, not a pass.
        assert not subset_match({"note": {"not_matches": "x"}}, {"note": None})
        assert not subset_match({"note": {"not_matches": "x"}}, {"note": {"a": 1}})

    def test_invalid_regex_in_not_matches_is_rejected(self) -> None:
        with pytest.raises(ValueError, match=r"params.note: invalid regex in 'not_matches'"):
            validate_expected({"note": {"not_matches": "("}}, "params")


class TestComparisons:
    """HB-7: lt, lte, gt, gte compare numbers, and only numbers."""

    def test_each_comparison_holds_on_its_side_of_the_bound(self) -> None:
        assert subset_match({"n": {"lt": 3}}, {"n": 2})
        assert not subset_match({"n": {"lt": 3}}, {"n": 3})
        assert subset_match({"n": {"lte": 3}}, {"n": 3})
        assert not subset_match({"n": {"lte": 3}}, {"n": 4})
        assert subset_match({"n": {"gt": 3}}, {"n": 4})
        assert not subset_match({"n": {"gt": 3}}, {"n": 3})
        assert subset_match({"n": {"gte": 3}}, {"n": 3})
        assert not subset_match({"n": {"gte": 3}}, {"n": 2})

    def test_ints_and_floats_compare_with_each_other(self) -> None:
        assert subset_match({"tokens": {"lte": 6000}}, {"tokens": 5999.5})
        assert subset_match({"score": {"gte": 0.5}}, {"score": 1})

    def test_a_range_is_two_conditions(self) -> None:
        bounded = {"limit": {"gte": 1, "lte": 3}}

        assert subset_match(bounded, {"limit": 2})
        assert not subset_match(bounded, {"limit": 0})
        assert not subset_match(bounded, {"limit": 4})

    @pytest.mark.parametrize("key", ["lt", "lte", "gt", "gte"])
    @pytest.mark.parametrize("actual", ["2", None, True, False, [1], {"n": 1}, float("nan")])
    def test_hb7_a_value_that_is_not_a_number_fails(self, key: str, actual: object) -> None:
        """A numeric string, a bool or a missing value is not evidence of a bound.

        `True < 3` is true in Python, and `"2"` is what a model writes when the schema
        says integer: either would make a bound green on a value it never checked.
        """
        assert not subset_match({"n": {key: 3}}, {"n": actual})

    def test_hb7_a_missing_key_fails(self) -> None:
        assert not subset_match({"n": {"lte": 3}}, {"other": 1})


class TestLengths:
    """HB-7: len and len_lte measure lists, and only lists."""

    def test_len_is_the_exact_length(self) -> None:
        assert subset_match({"docs": {"len": 2}}, {"docs": ["a", "b"]})
        assert not subset_match({"docs": {"len": 2}}, {"docs": ["a"]})
        assert subset_match({"docs": {"len": 0}}, {"docs": []})

    def test_len_lte_is_a_ceiling(self) -> None:
        assert subset_match({"docs": {"len_lte": 3}}, {"docs": [1, 2, 3]})
        assert subset_match({"docs": {"len_lte": 3}}, {"docs": []})
        assert not subset_match({"docs": {"len_lte": 3}}, {"docs": [1, 2, 3, 4]})

    @pytest.mark.parametrize("key", ["len", "len_lte"])
    @pytest.mark.parametrize("actual", ["ab", None, {"a": 1, "b": 2}, 2])
    def test_hb7_a_value_that_is_not_a_list_fails(self, key: str, actual: object) -> None:
        """A string has a length too, but a list that came as a string is the defect."""
        assert not subset_match({"docs": {key: 2}}, {"docs": actual})

    def test_combines_with_contains(self) -> None:
        expected = {"ids": {"len_lte": 3, "contains": "t-7"}}

        assert subset_match(expected, {"ids": ["t-1", "t-7"]})
        assert not subset_match(expected, {"ids": ["t-1", "t-2"]})


class TestComparisonOperands:
    """HB-7: a bound that is not a number fails at `highbar validate`."""

    @pytest.mark.parametrize("key", ["lt", "lte", "gt", "gte"])
    @pytest.mark.parametrize("operand", [3, 0, -1, 2.5])
    def test_accepts_a_number(self, key: str, operand: object) -> None:
        validate_expected({"n": {key: operand}}, "params")

    @pytest.mark.parametrize("key", ["lt", "lte", "gt", "gte"])
    @pytest.mark.parametrize(
        ("operand", "kind"), [("3", "str"), (True, "bool"), (None, "NoneType"), ([3], "list")]
    )
    def test_hb7_rejects_a_bound_that_is_not_a_number(
        self, key: str, operand: object, kind: str
    ) -> None:
        with pytest.raises(ValueError, match=rf"params\.n: '{key}' needs a number, got {kind}"):
            validate_expected({"n": {key: operand}}, "params")

    @pytest.mark.parametrize("key", ["len", "len_lte"])
    @pytest.mark.parametrize("operand", [0, 3])
    def test_accepts_a_whole_length(self, key: str, operand: int) -> None:
        validate_expected({"docs": {key: operand}}, "result")

    @pytest.mark.parametrize("key", ["len", "len_lte"])
    @pytest.mark.parametrize("operand", [-1, 2.5, "3", True, None])
    def test_hb7_rejects_a_length_that_is_not_a_whole_number(
        self, key: str, operand: object
    ) -> None:
        with pytest.raises(ValueError, match=rf"result\.docs: '{key}' needs a whole number"):
            validate_expected({"docs": {key: operand}}, "result")

    def test_hb7_a_literal_dict_with_these_keys_is_a_matcher_now(self) -> None:
        """`{equals: {...}}` is the way to compare such a dict as a literal."""
        assert not subset_match({"range": {"lt": 5}}, {"range": {"lt": 5}})
        assert subset_match({"range": {"equals": {"lt": 5}}}, {"range": {"lt": 5}})

    @pytest.mark.parametrize("key", ["lt", "lte", "gt", "gte"])
    @pytest.mark.parametrize("operand", [float("inf"), float("-inf"), float("nan")])
    def test_hb7_rejects_a_bound_that_is_not_finite(self, key: str, operand: float) -> None:
        """`lte: .inf` holds for every number: a check that cannot fail."""
        with pytest.raises(ValueError, match=rf"params\.n: '{key}' needs a finite number"):
            validate_expected({"n": {key: operand}}, "params")


class TestHugeBounds:
    def test_hb7_an_int_beyond_float_range_is_a_valid_bound(self) -> None:
        huge = int("9" * 400)

        validate_expected({"n": {"lte": huge}}, "params")
        assert subset_match({"n": {"lte": huge}}, {"n": 10**300})
        assert not subset_match({"n": {"gt": huge}}, {"n": 1.0})


class TestOneOf:
    """HB-7: `in` holds when the value equals one of the listed values."""

    def test_in_is_one_of(self) -> None:
        assert subset_match({"plan": {"in": ["basic", "pro"]}}, {"plan": "pro"})
        assert not subset_match({"plan": {"in": ["basic", "pro"]}}, {"plan": "Pro"})
        assert subset_match({"n": {"in": [1, 2]}}, {"n": 2})

    def test_in_compares_whole_values(self) -> None:
        assert subset_match({"opts": {"in": [{"size": "L"}]}}, {"opts": {"size": "L"}})
        assert not subset_match({"opts": {"in": [{"size": "L"}]}}, {"opts": {"size": "L", "x": 1}})

    def test_hb7_in_fails_on_a_missing_value(self) -> None:
        assert not subset_match({"plan": {"in": ["basic", "pro"]}}, {"other": "pro"})


class TestContainsAll:
    """HB-7: `contains_all` is `contains` for each item of its list."""

    def test_on_a_list_every_item_is_there(self) -> None:
        expected = {"ids": {"contains_all": ["t-1", "t-7"]}}

        assert subset_match(expected, {"ids": ["t-7", "t-2", "t-1"]})
        assert not subset_match(expected, {"ids": ["t-7", "t-2"]})

    def test_on_text_every_piece_is_there(self) -> None:
        expected = {"note": {"contains_all": ["refund", "1042"]}}

        assert subset_match(expected, {"note": "refund for order 1042"})
        assert not subset_match(expected, {"note": "refund for order 1043"})

    @pytest.mark.parametrize("actual", [None, {"a": "refund"}])
    def test_hb7_a_value_it_cannot_read_fails(self, actual: object) -> None:
        assert not subset_match({"note": {"contains_all": ["refund"]}}, {"note": actual})


class TestEachItem:
    """HB-7: `any` and `all` match the items of a list, like a value of params."""

    def test_any_needs_one_item_that_matches(self) -> None:
        docs = {
            "documents": [
                {"id": "t-1", "chunks": [0, 1, 2]},
                {"id": "t-7", "chunks": [3]},
            ]
        }

        assert subset_match({"documents": {"any": {"id": "t-1", "chunks": [0, 1, 2]}}}, docs)
        assert not subset_match({"documents": {"any": {"id": "t-1", "chunks": [0, 1]}}}, docs)
        assert subset_match({"documents": {"any": {"id": {"matches": "^t-[0-9]$"}}}}, docs)

    def test_all_needs_every_item_to_match(self) -> None:
        expected = {"documents": {"all": {"status": "published"}}}

        assert subset_match(
            expected, {"documents": [{"status": "published"}, {"status": "published", "n": 1}]}
        )
        assert not subset_match(
            expected, {"documents": [{"status": "published"}, {"status": "draft"}]}
        )

    def test_items_can_be_scalars_and_matchers(self) -> None:
        assert subset_match({"scores": {"all": {"gte": 0.5}}}, {"scores": [0.5, 0.9]})
        assert not subset_match({"scores": {"all": {"gte": 0.5}}}, {"scores": [0.5, 0.4]})
        assert subset_match({"tags": {"any": {"icontains": "drink"}}}, {"tags": ["Cold Drink"]})

    def test_hb7_all_on_an_empty_list_fails(self) -> None:
        """Every item of nothing matched, and nothing was checked: not evidence."""
        assert not subset_match({"documents": {"all": {"status": "published"}}}, {"documents": []})

    @pytest.mark.parametrize("key", ["any", "all"])
    @pytest.mark.parametrize("actual", [None, "published", {"status": "published"}])
    def test_hb7_a_value_that_is_not_a_list_fails(self, key: str, actual: object) -> None:
        assert not subset_match(
            {"documents": {key: {"status": "published"}}}, {"documents": actual}
        )

    def test_combines_with_a_length(self) -> None:
        expected = {"documents": {"len_lte": 3, "all": {"status": "published"}}}

        assert subset_match(expected, {"documents": [{"status": "published"}]})
        assert not subset_match(expected, {"documents": [{"status": "published"}] * 4})


class TestListOperands:
    """HB-7: the operands of in, contains_all, any and all are checked at load time."""

    @pytest.mark.parametrize("key", ["in", "contains_all"])
    @pytest.mark.parametrize("operand", [[], "pro", None, {"a": 1}])
    def test_hb7_in_and_contains_all_need_a_non_empty_list(self, key: str, operand: object) -> None:
        """`in: []` can never hold, and `contains_all: []` always does."""
        with pytest.raises(ValueError, match=rf"params\.plan: '{key}' needs a non-empty list"):
            validate_expected({"plan": {key: operand}}, "params")

    @pytest.mark.parametrize("key", ["any", "all"])
    def test_hb7_a_bad_matcher_inside_any_or_all_is_found(self, key: str) -> None:
        with pytest.raises(ValueError, match=rf"result\.documents\.{key}\.id: invalid regex"):
            validate_expected({"documents": {key: {"id": {"matches": "("}}}}, "result")

    @pytest.mark.parametrize("key", ["any", "all"])
    def test_hb7_a_misspelled_matcher_inside_any_or_all_is_found(self, key: str) -> None:
        with pytest.raises(ValueError, match="did you mean 'contains'"):
            validate_expected({"documents": {key: {"id": {"contain": "t-"}}}}, "result")

    def test_well_formed_list_matchers_pass(self) -> None:
        validate_expected(
            {
                "plan": {"in": ["basic", "pro"]},
                "ids": {"contains_all": ["t-1"]},
                "documents": {"any": {"id": "t-1"}, "all": {"chunks": {"len_lte": 3}}},
            },
            "result",
        )


class TestOperandsThatCannotFail:
    """Review of #27: an operand that holds on any input is refused at load time."""

    @pytest.mark.parametrize("key", ["any", "all"])
    def test_hb7_any_or_all_of_an_empty_object_is_refused(self, key: str) -> None:
        """`all: {}` only says "these are objects": green on any list of objects."""
        with pytest.raises(ValueError, match=rf"result\.documents: '{key}' needs something"):
            validate_expected({"documents": {key: {}}}, "result")

    def test_hb7_an_empty_piece_in_contains_all_is_refused(self) -> None:
        """ "" is in every text, so it adds a check that cannot fail."""
        with pytest.raises(ValueError, match=r"params\.q: 'contains_all' has an empty text"):
            validate_expected({"q": {"contains_all": ["refund", ""]}}, "params")

    @pytest.mark.parametrize("key", ["any", "all"])
    def test_hb7_an_empty_object_deeper_inside_any_or_all_is_refused(self, key: str) -> None:
        with pytest.raises(ValueError, match=rf"'{key}' needs something"):
            validate_expected({"documents": {"any": {"tags": {key: {}}}}}, "result")


class TestEmptyOperands:
    """HB-36: params and result refuse what `response` already refuses.

    `""` is in every text and an empty pattern matches every text, so a positive matcher
    with one holds on anything; a negative one can never hold. `{}` is different: as a
    value it still says "this argument is there and is an object", which can fail.
    """

    @pytest.mark.parametrize(
        "key",
        [
            "contains",
            "icontains",
            "matches",
            "imatches",
            "not_contains",
            "not_icontains",
            "not_matches",
            "not_imatches",
        ],
    )
    def test_hb36_an_empty_text_operand_is_refused(self, key: str) -> None:
        with pytest.raises(ValueError, match=rf"params\.q: '{key}' cannot be empty"):
            validate_expected({"q": {key: ""}}, "params")

    def test_hb36_equals_an_empty_text_is_still_a_check(self) -> None:
        validate_expected({"q": {"equals": ""}}, "params")
        assert not subset_match({"q": {"equals": ""}}, {"q": "x"})

    def test_hb36_an_empty_object_loads_and_checks_presence_and_type(self) -> None:
        """Review of #31: `{order: {}}` is "order is there and is an object"."""
        validate_expected({"order": {}}, "result")
        assert subset_match({"order": {}}, {"order": {"id": 1}})
        assert not subset_match({"order": {}}, {"total": 3})
        assert not subset_match({"order": {}}, {"order": "1"})
        assert not subset_match({"order": {}}, {"order": None})

    def test_hb36_an_empty_object_deeper_down_loads_and_checks(self) -> None:
        validate_expected({"order": {"items": {}}}, "result")
        assert subset_match({"order": {"items": {}}}, {"order": {"items": {"a": 1}}})
        assert not subset_match({"order": {"items": {}}}, {"order": {"items": ["a"]}})

    def test_hb36_equals_an_empty_object_is_still_a_check(self) -> None:
        validate_expected({"order": {"equals": {}}}, "result")
        assert subset_match({"order": {"equals": {}}}, {"order": {}})
        assert not subset_match({"order": {"equals": {}}}, {"order": {"id": 1}})

    def test_hb36_an_empty_list_compares_as_a_value(self) -> None:
        validate_expected({"tags": []}, "params")
        assert not subset_match({"tags": []}, {"tags": ["a"]})


class TestHB38BoolIsNotANumber:
    """HB-38: in Python True == 1, so `retries: 0` held on `false` and `confirm: true` on `1`.

    A model that sends 1 where the tool asks for a boolean made the mistake the test
    exists to catch: a boolean and a number are never equal, at any depth.
    """

    @pytest.mark.parametrize(
        ("expected", "actual"),
        [
            (0, False),
            (1, True),
            (True, 1),
            (False, 0),
            (1.0, True),
            ([1, 0], [True, False]),
            ({"a": 1}, {"a": True}),
            ([{"a": 0}], [{"a": False}]),
        ],
    )
    def test_hb38_a_plain_value(self, expected: object, actual: object) -> None:
        assert subset_match({"x": expected}, {"x": actual}) is False

    @pytest.mark.parametrize(
        ("matcher", "actual"),
        [
            ({"equals": 0}, False),
            ({"equals": True}, 1),
            ({"equals": [1]}, [True]),
            ({"in": [0, 1]}, False),
            ({"in": [True]}, 1),
            ({"contains": 1}, [True, False]),
            ({"contains": False}, [0]),
            ({"contains_all": [1]}, [True]),
        ],
    )
    def test_hb38_a_matcher(self, matcher: dict[str, object], actual: object) -> None:
        assert subset_match({"x": matcher}, {"x": actual}) is False

    def test_hb38_not_contains_a_number_holds_on_a_list_of_booleans(self) -> None:
        assert subset_match({"x": {"not_contains": 1}}, {"x": [True]}) is True

    @pytest.mark.parametrize(
        ("expected", "actual"),
        [
            (0, 0),
            (1, 1.0),
            (True, True),
            (False, False),
            ([1, True], [1.0, True]),
            ({"a": False}, {"a": False, "b": 1}),
        ],
    )
    def test_hb38_same_kinds_still_match(self, expected: object, actual: object) -> None:
        assert subset_match({"x": expected}, {"x": actual}) is True

    def test_hb38_matchers_on_same_kinds_still_hold(self) -> None:
        assert subset_match({"x": {"in": [0, 1]}}, {"x": 1}) is True
        assert subset_match({"x": {"equals": False}}, {"x": False}) is True
        assert subset_match({"x": {"contains": True}}, {"x": [False, True]}) is True
        assert subset_match({"x": {"contains_all": [1, 2]}}, {"x": [2, 1]}) is True


class TestHB46ABooleanHasNoText:
    """Review of #71: the text matchers read True as "True", so `contains: "Tr"` held on
    `true`, and `not_contains`/`not_matches` held on any boolean without checking text.
    A boolean has no text form, as None has none: positive and negative checks fail.
    """

    @pytest.mark.parametrize(
        "matcher",
        [
            {"contains": "Tr"},
            {"icontains": "true"},
            {"matches": "^True$"},
            {"imatches": "^true$"},
            {"not_contains": "x"},
            {"not_icontains": "x"},
            {"not_matches": "^x$"},
            {"not_imatches": "^x$"},
        ],
    )
    def test_hb46_a_text_matcher_on_a_boolean_fails(self, matcher: dict[str, object]) -> None:
        assert subset_match({"x": matcher}, {"x": True}) is False
        assert subset_match({"x": matcher}, {"x": False}) is False

    def test_hb46_a_boolean_operand_is_not_text(self) -> None:
        # `contains: true` held on the text "True" (and on "untrue").
        assert subset_match({"x": {"contains": True}}, {"x": "True"}) is False
        assert subset_match({"x": {"not_contains": True}}, {"x": "no"}) is False

    def test_hb46_numbers_and_text_still_read_as_text(self) -> None:
        assert subset_match({"x": {"contains": "42"}}, {"x": 1042}) is True
        assert subset_match({"x": {"matches": r"^\d+\.5$"}}, {"x": 2.5}) is True
        assert subset_match({"x": {"not_contains": "x"}}, {"x": "abc"}) is True
        assert subset_match({"x": {"contains": True}}, {"x": [False, True]}) is True


class TestAnOperandThatIsNotText:
    """An operand with no text form read as its Python repr: `not_contains: [refund, delete]`
    looked for "['refund', 'delete']", which no text has, so the check was green on a text
    that said both. It cannot be evaluated: positive and negative checks fail.
    """

    @pytest.mark.parametrize("name", ["not_contains", "not_icontains"])
    @pytest.mark.parametrize("operand", [None, ["refund", "delete"], {"word": "refund"}])
    def test_a_negative_does_not_hold_on_a_text(self, name: str, operand: object) -> None:
        assert subset_match({"x": {name: operand}}, {"x": "I will refund and delete"}) is False

    @pytest.mark.parametrize(
        ("matcher", "actual"),
        [
            ({"contains": None}, "None of it"),
            ({"icontains": None}, "none of it"),
            ({"contains": ["a"]}, "['a']"),
            ({"contains_all": [None]}, "None of it"),
        ],
    )
    def test_a_positive_does_not_hold_on_its_repr(
        self, matcher: dict[str, object], actual: str
    ) -> None:
        assert subset_match({"x": matcher}, {"x": actual}) is False

    def test_a_list_can_still_be_asked_for_a_null_or_an_object(self) -> None:
        assert subset_match({"x": {"not_contains": None}}, {"x": ["a"]}) is True
        assert subset_match({"x": {"not_contains": None}}, {"x": ["a", None]}) is False
        assert subset_match({"x": {"contains": {"id": 1}}}, {"x": [{"id": 1}]}) is True
        assert subset_match({"x": {"not_contains": {"id": 1}}}, {"x": [{"id": 1}]}) is False


class TestTheSameValueOfAnotherTypeInAList:
    """`not_contains: 42` held on `["42"]`: a model that writes the id as text got past it.
    Neither check holds: the item is not equal, and it cannot be said to be something else.
    """

    @pytest.mark.parametrize("name", ["not_contains", "not_icontains"])
    @pytest.mark.parametrize(
        ("operand", "items"), [(42, ["42"]), ("42", [42]), (1.5, ["a", "1.5"]), ("42", ["7", 42])]
    )
    def test_a_negative_does_not_hold(self, name: str, operand: object, items: object) -> None:
        assert subset_match({"x": {name: operand}}, {"x": items}) is False

    @pytest.mark.parametrize("name", ["contains", "icontains"])
    def test_a_positive_does_not_hold_either(self, name: str) -> None:
        assert subset_match({"x": {name: 42}}, {"x": ["42"]}) is False
        assert subset_match({"x": {name: "42"}}, {"x": [42]}) is False

    def test_an_equal_item_decides(self) -> None:
        assert subset_match({"x": {"contains": 42}}, {"x": ["42", 42]}) is True
        assert subset_match({"x": {"not_contains": 42}}, {"x": ["42", 42]}) is False

    def test_another_value_is_still_another_value(self) -> None:
        assert subset_match({"x": {"not_contains": 42}}, {"x": ["7", 7, None, True]}) is True
        assert subset_match({"x": {"not_contains": "yes"}}, {"x": [True, None, {"a": 1}]}) is True
        assert subset_match({"x": {"not_contains": 42}}, {"x": []}) is True

    @pytest.mark.parametrize(
        ("operand", "item"),
        [
            (10.0, "10.00"),
            (10.0, "10"),
            (42, "42.0"),
            (7, "007"),
            ("10.50", 10.5),
            (True, "true"),
            (False, "False"),
            ("true", True),
            (None, "null"),
        ],
    )
    def test_the_same_value_written_otherwise(self, operand: object, item: object) -> None:
        assert subset_match({"x": {"not_contains": operand}}, {"x": ["a", item]}) is False
        assert subset_match({"x": {"contains": operand}}, {"x": ["a", item]}) is False

    @pytest.mark.parametrize(
        ("operand", "item"),
        [
            # As floats these two ids are the same number.
            (9007199254740992, "9007199254740993"),
            (10.1, "10.10001"),
            (1, "one"),
            (1, "sNaN"),
            (1, ""),
            (True, "yes"),
        ],
    )
    def test_a_text_that_says_something_else(self, operand: object, item: object) -> None:
        assert subset_match({"x": {"not_contains": operand}}, {"x": [item]}) is True

    def test_a_single_value_follows_the_list(self) -> None:
        assert subset_match({"x": {"not_contains": "10.00"}}, {"x": 10.0}) is False
        assert subset_match({"x": {"not_contains": 10.0}}, {"x": "10"}) is False
        assert subset_match({"x": {"not_contains": "10.00"}}, {"x": 11.0}) is True


class TestAnObjectLookedForInAList:
    """`not_contains: {id: 1}` held on `[{id: 1, title: x}]`, compared whole with each item.
    An item with every field asked for is no evidence that the object is absent.
    """

    @pytest.mark.parametrize(
        "operand", [{"id": 1}, {"title": {"contains": "refund"}}, {"id": 1, "title": "refund"}]
    )
    def test_a_negative_does_not_hold(self, operand: object) -> None:
        items = [{"id": 2, "title": "a", "n": 0}, {"id": 1, "title": "refund", "n": 0}]

        assert subset_match({"x": {"not_contains": operand}}, {"x": items}) is False
        assert subset_match({"x": {"not_icontains": operand}}, {"x": items}) is False

    def test_an_object_that_no_item_has_is_absent(self) -> None:
        items = [{"id": 2, "title": "a"}, "refund", None]

        assert subset_match({"x": {"not_contains": {"id": 1}}}, {"x": items}) is True
        assert subset_match({"x": {"not_contains": {"id": 2, "title": "b"}}}, {"x": items}) is True

    def test_contains_still_asks_for_the_whole_object(self) -> None:
        assert subset_match({"x": {"contains": {"id": 1}}}, {"x": [{"id": 1, "n": 0}]}) is False

    @pytest.mark.parametrize(
        ("operand", "item"),
        [
            ({"id": 1}, {"id": "1"}),
            ({"id": {"equals": 1}}, {"id": "1"}),
            ({"id": {"in": [1, 2]}}, {"id": "2"}),
            ({"price": {"gt": 100}}, {"price": "150"}),
            ({"id": 1, "note": {"not_contains": "paid"}}, {"id": 1, "note": None}),
            ({"id": 1, "note": {"not_matches": "paid"}}, {"id": 1, "note": True}),
            ({"by": {"id": 1}}, {"by": {"id": "1", "n": 0}}),
        ],
    )
    def test_a_field_that_cannot_be_told_is_not_absence(
        self, operand: dict[str, object], item: dict[str, object]
    ) -> None:
        assert subset_match({"x": {"not_contains": operand}}, {"x": [item]}) is False
        assert subset_match({"x": {"contains": operand}}, {"x": [item]}) is False

    @pytest.mark.parametrize(
        ("operand", "item"),
        [
            ({"price": {"gt": 100}}, {"price": "50"}),
            ({"price": {"gt": 100}}, {"price": None}),
            ({"price": {"gt": 100}}, {"price": "a lot"}),
            ({"title": {"contains": "refund"}}, {"title": None}),
            ({"id": 1, "note": {"not_contains": "paid"}}, {"id": 1, "note": "paid"}),
            ({"by": {"id": 1}}, {"by": 1}),
            ({"by": {}}, {"by": None}),
        ],
    )
    def test_a_field_that_says_otherwise_is(
        self, operand: dict[str, object], item: dict[str, object]
    ) -> None:
        assert subset_match({"x": {"not_contains": operand}}, {"x": [item]}) is True

    def test_not_icontains_ignores_the_case_of_a_field(self) -> None:
        assert subset_match({"x": {"not_icontains": {"n": "ANA"}}}, {"x": [{"n": "ana"}]}) is False
        assert subset_match({"x": {"not_contains": {"n": "ANA"}}}, {"x": [{"n": "ana"}]}) is True

    @pytest.mark.parametrize("name", ["not_contains", "not_icontains"])
    def test_a_last_line_break_is_no_difference_in_a_field(self, name: str) -> None:
        """`content: |` keeps one, and the file may have it or not: neither is absence."""
        for asked, came in (("hello\n", "hello"), ("hello", "hello\n"), ("hello\n", "hello\n")):
            operand = {"path": "a.txt", "content": asked}
            files = [{"path": "a.txt", "content": came}]
            assert subset_match({"x": {name: operand}}, {"x": files}) is False
        other = [{"path": "a.txt", "content": "bye\n"}]
        operand = {"path": "a.txt", "content": "hello\n"}
        assert subset_match({"x": {name: operand}}, {"x": other}) is True

    @pytest.mark.parametrize(
        ("operand", "item"),
        [
            ({"by": {"equals": {"id": 1}}}, {"by": {"id": "1"}}),
            ({"tags": {"contains": "42"}}, {"tags": [42]}),
            ({"ids": [1, 2]}, {"ids": ["1", "2"]}),
        ],
    )
    def test_nor_is_what_a_matcher_or_a_list_in_a_field_cannot_tell(
        self, operand: object, item: object
    ) -> None:
        assert subset_match({"x": {"not_contains": operand}}, {"x": [item]}) is False

    @pytest.mark.parametrize(
        ("operand", "item"),
        [
            ({"note": {"contains": "refund"}}, {"note": None}),
            ({"note": {"contains": "\n"}}, {"note": "one line"}),
            ({"note": {"matches": "END\n"}}, {"note": "ENDING"}),
            ({"note": "a"}, {"note": "a\n\n"}),
            ({"ids": [1, 2]}, {"ids": ["1"]}),
            ({"ids": [1, 2]}, {"ids": ["1", "3"]}),
        ],
    )
    def test_what_such_a_field_says_otherwise_is(self, operand: object, item: object) -> None:
        assert subset_match({"x": {"not_contains": operand}}, {"x": [item]}) is True

    def test_the_whole_item_in_another_type_or_case_is_not_absent_either(self) -> None:
        exact = {"not_contains": {"equals": {"id": 1}}}
        assert subset_match({"x": exact}, {"x": [{"id": "1"}]}) is False
        assert subset_match({"x": exact}, {"x": [{"id": "1", "title": "a"}]}) is True
        rows = {"not_contains": {"equals": [1, 2]}}
        assert subset_match({"x": rows}, {"x": [["1", "2"]]}) is False
        name = {"not_icontains": {"equals": {"name": "anna"}}}
        assert subset_match({"x": name}, {"x": [{"name": "Anna"}]}) is False

    @pytest.mark.parametrize("name", ["contains", "icontains", "not_contains", "not_icontains"])
    @pytest.mark.parametrize("value", ["", "ab", 1])
    def test_a_text_has_no_items_to_ask_for(self, name: str, value: object) -> None:
        """`contains: {equals: ""}` held on every text."""
        assert subset_match({"x": {name: {"equals": value}}}, {"x": "xab1x"}) is False

    def test_equals_asks_for_the_whole_item(self) -> None:
        """The way out for an object that looks like a matcher, and for a list of lists."""
        whole = {"not_contains": {"equals": {"id": 1}}}
        assert subset_match({"x": whole}, {"x": [{"id": 1, "title": "a"}]}) is True
        assert subset_match({"x": whole}, {"x": [{"id": 1}]}) is False
        assert subset_match(
            {"x": {"contains": {"equals": {"match": "x"}}}}, {"x": [{"match": "x"}]}
        )
        rows = {"not_contains": {"equals": [1, 2]}}
        assert subset_match({"x": rows}, {"x": [[1, 2], [3]]}) is False
        assert subset_match({"x": rows}, {"x": [[1], [2]]}) is True
        assert subset_match({"x": {"not_contains": {"equals": 42}}}, {"x": ["42"]}) is False
