# Fork progress: Mr. Frog into redde-push

Kept current by every fork PR so another agent (Claude or ChatGPT) can pick up. Plan and phase
list: [mr-frog docs/redde-port-plan.md](https://github.com/Jarrekstar/mr-frog/blob/main/docs/redde-port-plan.md)
(§2 feature map, §3 foot-gun rules, §7 phases). Frog source to port from: mr-frog
`plugin/mr-frog/frog/`. Rules: [FORK.md](../FORK.md).

## Status

| Phase | State | PRs |
|---|---|---|
| R0 fork + CI | done | #1 |
| R1 gate + trace + budget | done | #2, #3 |
| R2 places + errands | in review | |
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
- R1b: learning (`gate.took` in `_on_turn`: a message equal to a card's request = taken; loud sets
  left alone 48 h = weak negative; lean <= log(3/6) → quiet `learned`); wishes (`redde_wish`: mute →
  Don't Suggest This with AND words + until; less/more/always in `wishes.json`); `redde_why`; save
  receipts for SAVING tools (`trace.saved` in `_on_tool_done`); Gone Quiet gated.
- LLM rubric judge (Frog's 0-2 fit/delta/action/timing) is NOT inline (200 ms fail-open budget):
  it goes where new modules make candidates (mind R5, recipes R3, rules R4), before `ideas.offer`.

## Places + errands (R2)

- `places.py`: fixes per provider in main home `redde-push/places.json`; HA polled every 60 s
  (`/api/states`, their `person.*` + each of its `device_trackers`, Life360 included, each its own
  provider); HA env found like Jellyfin's (HASS_URL/HASS_TOKEN in any profile .env; HASS_PERSON when
  HA has several people). Fresh fix = HA `notify.mobile_app_<phone>` `request_location_update`.
- Errand = a Redde list item with a `place` ({n, lat, lon, a}) on the item or on its list.
  `redde_errand` add/here (a tool of its own: `redde_list`'s schema must stay < 2000 chars, a test
  holds it). Pinning: given lat/lon, else OpenStreetMap Nominatim nearest to the fused fix.
- Verified there (Frog P2e: two fixes >= 60 s apart, <= 50 m accuracy, within 150 m) → one idea card
  `l: now` (asked for: passes the gate), taking it checks the items off. Once per 4 h per place.
- Redde Places arrival message → turn note with that place's errands + no card this visit.
- Area history hourly (Nominatim reverse) → `places.towns()` for recipes.
- Car fixes: `places.offer(home, "tesla", ...)` (R4 `car.py`).

## Next


- R3: watches with constraints/expiry/revision (sidecar store keyed by the watch's job id, hard
  gate before a find is sent in `routines.look`), `recipes.py` (watch templates; towns from
  `places.towns()` + facts, never asked), `public_web.py`. Port from mr-frog `frog/watches.py`,
  `frog/recipes.py`, `frog/recipes.yaml`, `frog/public_web.py`. LLM rubric judge here (helper model
  via `agent.auxiliary_client.call_llm`, as mail.py does).

## Log

- 2026-12-13: R2: places.py, redde_errand, tests/test_places.py (16 incl. Spar replay).
- 2026-12-13: R1b (#3): learning, wishes, redde_why/redde_wish, save receipts, Gone Quiet gated (19 gate tests).
- 2026-12-13: R1a (#2): gate.py, trace.py, tests/test_gate.py (10 tests).
- 2026-12-13: R0 opened. `test_device...test_filters_mirror_tool_promises` hangs: skipped in fork-tests.py. Upstream main 3c0c733 has 2 failing mail tests (listed in fork-tests.py).
