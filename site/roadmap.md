---
description: What highbar does not do yet and might do next, such as tool stubs, SDKs in other languages and LLM-graded checks, with no dates.
---

# Roadmap

The rest of this site describes what highbar does. These are the things it deliberately does not do yet, and might next. There are no dates.

- **Tool stubs.** Replacing a tool's result in a test, so the agent can be tested against a failure without breaking a real system. Today, a clean state per test comes from session hooks.
- **Variations on the earlier turns of a conversation.** Today only [the last turn](/guides/multi-turn#variations-on-the-last-turn) can have them.
- **SDKs in other languages.** The [trace contract](/reference/trace-contract) is the stable interface; an SDK is a convenience over it.
- **LLM-graded checks, kept apart.** A judge for the quality of an answer, as its own kind of check. The deterministic verdict stays what it is: no model takes part in the verdict of a spec without a judge, and a judge never changes what a deterministic assertion decided.

For graded quality today, see the [comparison](/comparison).

Ideas and requests: [GitHub issues](https://github.com/vinimlo/highbar/issues).
