# Fork progress: Mr. Frog into redde-push

Kept current by every fork PR so another agent (Claude or ChatGPT) can pick up. Plan and phase
list: [mr-frog docs/redde-port-plan.md](https://github.com/Jarrekstar/mr-frog/blob/main/docs/redde-port-plan.md)
(§2 feature map, §3 foot-gun rules, §7 phases). Frog source to port from: mr-frog
`plugin/mr-frog/frog/`. Rules: [FORK.md](../FORK.md).

## Status

| Phase | State | PRs |
|---|---|---|
| R0 fork + CI | done | #1 |
| R1 gate + trace + budget | R1a in review (gate, budget, receipts, fail-open, kill switch) | |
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

## How the gate sits in Redde (R1a)

- Every unasked card set reaches the phone through `ideas.offer` (agents' `suggest_to_user`,
  Follow-Through via `routines._follow_offer`, usual buys, Days Out, appointments, Jellyfin, mail
  rule ideas) or as job-written ideas in `routines.look`. Both call `gate.screen_safely`.
- Never gated: `l: now`, Follow-Through's dated kinds (`proactive.SOON`). Everything else not an
  idea set (replies, reminders, briefings, watches, mail rules, calls) never reaches the gate.
- Gated: loud while today's budget lasts (dial off/less/normal/more = 0/2/5/8, `gate.json`
  overrides) and not a repeat heading within 72 h; else `z: drawer` (quiet, still in the deck).
- Redde's own holds stay: dial "off"/"less" refusals (`proactive.card_allowed`, `ideas_refused`),
  Don't Suggest This, quiet after 3 ignored sets (receipt code `ignored`).
- Receipts: main home `redde-push/trace.jsonl`; `/redde-push why [words]`, `/redde-push gate [on|off]`.
- Not yet gated: Gone Quiet (`silence.py`) runs as a routine note; R1b.

## Next


- R1b: judge (Frog's 0-2 rubric via a Redde helper model, cheap, fail open to code-only); feedback
  evidence (card taken = its request arrives as the person's message; `ideas touched`; Don't
  Suggest This); wish predicates (AND) in Don't Suggest This; `redde_why` tool; receipts for saves
  by Redde tools (list add, watch, reminder, fact) via `post_tool_call`; Gone Quiet through the gate.

## Log

- 2026-12-13: R1a: gate.py, trace.py, tests/test_gate.py (10 tests).
- 2026-12-13: R0 opened. `test_device...test_filters_mirror_tool_promises` hangs: skipped in fork-tests.py. Upstream main 3c0c733 has 2 failing mail tests (listed in fork-tests.py).
