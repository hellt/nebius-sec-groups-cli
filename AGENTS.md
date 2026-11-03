# AGENTS.md

## Project

This repo contains a single tool, `sg.py`, which shows
the effective security groups (including implicit defaults) of a VM network
interface via the authenticated `npc` CLI.

## Documentation rule (mandatory)

**Keep the docs in sync with the code.** For every change you make to this
project, update `README.md` in the same commit so it stays accurate:

- Any change to the script's behavior, CLI arguments/options, defaults,
  output, API calls, or pipeline steps **must** be reflected in `README.md`
  (sections *How it works*, *Usage* / argument table, or *Rule evaluation
  model* as appropriate).
- New files, renamed files, or changed requirements must be reflected in the
  *Files* and *Requirements* sections.
- If a change makes part of the README stale or wrong, fix that part — never
  leave the README contradicting the code.
- Do not delete or weaken this rule.

Before finishing any task, re-read the changed parts of the code and the
README and confirm they agree.
