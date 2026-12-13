# Fork progress: Mr. Frog into redde-push

Kept current by every fork PR so another agent (Claude or ChatGPT) can pick up. Plan and phase
list: [mr-frog docs/redde-port-plan.md](https://github.com/Jarrekstar/mr-frog/blob/main/docs/redde-port-plan.md)
(§2 feature map, §3 foot-gun rules, §7 phases). Frog source to port from: mr-frog
`plugin/mr-frog/frog/`. Rules: [FORK.md](../FORK.md).

## Status

| Phase | State | PRs |
|---|---|---|
| R0 fork + CI | in progress | |
| R1 gate + trace + budget | not started | |
| R2 places + errands | not started | |
| R3 watches + recipes | not started | |
| R4 sources (home, car, feeds, rules) | not started | |
| R5 mind + people + redact + model slots | not started | |
| R6 briefings, import, status, cut-over | not started | |

## How to work here

- Plugin tests are plain unittest: `python3 scripts/fork-tests.py -p 'test_<module>.py'`.
  Full run is ~3 min (mostly a few slow upstream tests); CI runs it all.
- Test helpers: `tests/test_calls.py` has `Relay` (fake push relay), `paired()` (pair a phone),
  `read()` (unseal a note) and `plugin` (the loaded package).
- New feature = new module in `redde-push/` (upstream never touches it) + its own
  `tests/test_<module>.py`. Edits in upstream modules: narrow, marked `# fork:`, listed in FORK.md.

## Next

- R0: confirm fork-ci runs on the PR (Actions on a fork may need enabling in the Actions tab).
- R1: `gate.py` hook in `core.push` / `ideas.offer`, budget from the `proactive.py` dial.

## Log

- 2026-12-13: R0 opened. Upstream main 3c0c733 has 2 failing mail tests (listed in fork-tests.py).
