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
| R2 places + errands | done | #4 |
| R3 watches + recipes | done | #5 |
| R4 sources (home, car, feeds, rules) | done | #6, #7, #8 |
| R5 mind + people + redact + model slots | done | #9, #10, #11 |
| R6 briefings, import, status, cut-over | code done (cut-over is host side) | #12, #13, R6d |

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
- Life360 (2026-12-15): the owner's `device_tracker.life360_*` read without being attached to their
  person (HASS_LIFE360, else a confident name match; ambiguity = problem, never another person's
  tracker); fix time = `last_seen`; `speed` km/h → m/s, `driving` = moving. A NEW arrival is also
  verified by one provider's moving-then-stopped sequence (`places.stopped_at`); a quiet phone is
  "unknown", never "away"; `where()` says `settled` ("not moving since …") while the provider still
  answers. `measured` in `/redde-push places`: how often each provider's fix changes.

## Watches + recipes (R3)

- `keep_an_eye_on` `must` ("field: value" in his words) → `watchrules.py` sidecar
  `watch-rules.json` by watch id, with revision. Run's turn note: requirements + recipe + ask for a
  `FACTS:` line. `routines.look`: FACTS checked in code: other value → held (receipt), unknown →
  quiet with "couldn't confirm", stale revision → held.
- Recipes = watch templates (exact_item, family_outing); family outing searches `places.towns()`.
- Frog's `public_web.py` + plugin-run recipe runner dropped: Redde watches run on the agent's own
  tools (search, browser), which is equal or better; code keeps only the hard gate.
- Frog's rubric LLM judge: moved to R5 (mind ideas), since watch finds are asked-for (never judged).

## Home + rules (R4a)

- `home.py`: one HA `/api/states` a minute (shared with `places.ha_read`), Frog's entity filter,
  boot artifacts, `ha:house.occupied`, hourly forecast facts, `host:disk:/`, `host:memory`,
  `location:owner` from places; HA zones = named places for `near`/`left`; source health → stale.
- `rules.py`: Frog's engine without pydantic/sqlite; shipped `rules_default.json` (22 of Frog's 24:
  `errand_at_place` and `parcel_locker_arrival` are `places.py` errands now). Owner override
  `redde-push/rules.json|yaml` in main home; bad file refused, last good kept.
- Cards: urgent → `l: now`; hint screen/digest → `kinds` "quiet" → gate puts it in the deck;
  else gated. Dial off/less respected (`proactive.card_allowed`). `until_clear` → `clear` note by id.
- Buttons → the card's request ("In Home Assistant: Turn off …"); the agent runs it with its HA tools.

## Car (R4b)

- `car.py`: TeslaMate MQTT (stdlib MQTT 3.1.1, QoS 0, retained = catch-up), own daemon thread,
  one process (`car.lock` flock), backoff 5/30/120/600 s. Started from the schedules' loop.
- Facts `tesla:car<N>.<leaf>` via `home.offer_facts` (batched 10 s) → rules read them;
  `last_trip_km` when a live drive ends (retained state on connect is never a trip).
- While driving: `places.offer(home, "tesla", lat, lon, 15 m, speed m/s)` every 10 s.
- Settings: MQTT_HOST / MQTT_PORT / MQTT_USER / MQTT_PASSWORD / MQTT_TLS / TESLAMATE_PREFIX /
  TESLAMATE_CARS from env or any profile .env (`envs.key`). No MQTT_HOST → no car, nothing runs.

## Home routines (R4c)

- `household.py`: Frog's household module in one file (routines, plan, offers) + Redde glue.
  Learns manual starts (logbook: person/wall switch, never automations, scripts or its own
  HOUSEHOLD_HASS_USER_ID / a 3-min guard round what it ran) from 14 days of HA history, per
  device, every 4 h (6 devices a pass). Climate (any `climate.*` but the car) and lights.
- Due → one idea card (`kinds` ["household"], through the gate). Button request ends
  "(home routine offer <id>)"; `_on_turn` → `household.turn_note` → plan hash + live re-check
  → `home.call_service` per step → note tells the agent it's done. Late tap / changed / already
  on → nothing runs, the agent is told why. Lapsed cards are cleared from the phone.
- Gate kept it quiet → "undelivered" (not held against it); left alone → rest ladder 3/7/14/30 d.
- `/redde-push household`: routines learned, last offers, why nothing was asked.

## Judge (R5a)

- `judge.py`: Frog's 0-2 rubric (fit, delta, action, timing; uncited fact caps fit/timing at 1;
  strict tier at budget <= 4). Runs inside `gate.screen` only when the code checks said "loud", only
  for `source` agent/job with no Redde `kinds`, not for a "more" wish. Weak → quiet `judged`.
- Model = Hermes helper slot `redde_judge` (`ctx.register_auxiliary_task`): shows in Redde's
  Helper models screen. `agent.auxiliary_client.call_llm(task="redde_judge")`.
- `redact.py` (Frog's, verbatim) on all judge input. Fail open: no model / bad JSON / past
  `judge.WAIT_S` (30 s; gate waits that long only once the judge started) → gate's word; a late
  verdict is dropped (`gave_up`). `/redde-push gate judge on|off`.

## People (R5b)

- `people.py` + tool `redde_person` (save/contacted/forget/list): name, aliases, emails, relation,
  key, birthday/anniversary/nameday (YYYY-MM-DD or MM-DD). Main home `people.json`.
- In touch: Follow-Through's `followthrough.json` "people" (last mail per address, in/out) is the
  source; each newer mail date for a kept address = a contact day; usual gap = median from 4 days.
- Key person's date: card a week ahead + on the day, kind `person_date` (in `gate.DATED`: never
  gated), mark "look". Key person quiet > 1.5x usual gap AND a reason (date within 7 days or an
  open Follow-Through item with their address) → "Check in with X?" gated, once a week.
- Weekly quiet card "Keep these people?" for addresses mailed both ways >= 2 in 45 days.
- `people.context()` = lines for planning runs (used by R5c). `/redde-push people`.

## Mind (R5c)

- No second job: Redde's Morning Ideas / Routine Suggestions runs ARE the mind. `mind.run_note`
  (`pre_llm_call`, platform cron, prompt starts "Morning ideas." / "Routine suggestions.") adds
  Frog's context: month + season by latitude (none in tropics), `people.context`, sensed home/car
  facts (`mind.SENSED`) + stale sources, `places.towns`, `places.errands`; and Frog's grounding
  rules (two independent checked things named in the why, silence over generic, no guessed facts,
  look up local offers, no made-up links). Heads-Ups / Week Ahead get people's dates only.
- Their written IDEA lines → `routines` → gate (source "job") → judge. So mind = prompt + gate + judge.

## Briefings (R6a)

- `briefings.run_note` (cron, prompt starts "Evening wrap-up for the user."): loud k/budget today,
  quiet-gated titles + codes (last 8), errands waiting at places; health problems (stale sources,
  disk < 10%, rules file refused / rule erroring, household read errors, gate fail-opens) → asks for
  one final "Health: " line. Nothing wrong → no health line (no daily noise).
- Morning side: errands + people + sensed already in `mind.run_note` (R5c).

## Status + import (R6b, R6c)

- `status.py`: `/redde-push fork` → JSON: version, gate (on, budget, rang/quiet/fail-open/judged
  today, judge on/off), home sources + stale, location (provider, age), rules, home routines,
  people; each part fails alone. Plus the warning: in-app "Update plugin" drops the fork.
  (Upstream `/redde-push status` is an app protocol word: left alone.)
- `importfrog.py`: `/redde-push import-frog <frog.db>` (dry run) / `... write`. Known+key people
  (dates, aliases, emails, contact days) → people.json; open facts → facts.json; open errands →
  list "Errands (from Mr. Frog)" ("title (at place)"; re-place with redde_errand); open watches →
  list "Watches to set up again (from Mr. Frog)". Idempotent. Promises stay (Follow-Through rereads mail).

## Cron prompts hidden (2026-12-14)

- Hermes stores a cron run's prompt (with its "[IMPORTANT: You are running as a scheduled cron job" preamble)
  as a plain user row in the run's session; Redde (like Conduit) draws it as the person's bubble.
- `cronhide.py`: sets `display_kind = 'hidden'` on the run's first user row (+ any preamble row) in that
  profile's `state.db` (Redde skips hidden user rows; the model still reads them), and titles runs titled by
  their prompt "<job name> · <date>". On `post_llm_call` for platform cron, and a 2-day sweep each loop pass.
  Guard test: `tests/test_cronhide.py` (no cron prompt left visible after a sweep).

## Next

- R6d done: `tests/eval/judge_cases.jsonl` (Frog's labeled cases + generic/stale/timely ones);
  `python3 scripts/fork-eval.py [--min 0.8]` on the host runs the judge on the real helper model and
  prints agreement + misses; CI (`test_judge_eval.py`) checks the set and the scoring. Add a case
  for each card Zoltan calls dumb.
- Cut-over (Zoltan, host): install fork (`hermes plugins install Jarrekstar/redde/...`), pair the
  phone in Redde, `/redde-push import-frog <frog.db>` then `write`, set `auxiliary.redde_judge`,
  MQTT_* + HASS_* in .env, turn off `conduit_push` + Frog v3. Then delete `plugin/mr-frog/` in mr-frog.

## Log

- 2026-12-15: Life360 for the owner's location (`places.py`): `_life360` resolution (HASS_LIFE360 / name match / attached; other people's trackers never), `_observed` (`last_seen` → `last_reported` → `last_updated`, offset required), `_motion` (Life360 km/h, `driving`), `stopped_at` arrival rule, `settled` in `where()`, per-provider trail + change cadence (`measured`), HA fixes of anyone but the current owner dropped each read; `/redde-push places` shows sources by name (no entity ids), `/redde-push fork` location shows the source's name. Tests: `test_places_life360.py`. WebSocket stage not built.
- 2026-12-15: Parcel pickup gaps: (1) fixed `places.lock` self-deadlock (`routines.py` uses `rooms_lock("home")`, `places._locked` reentrant), cross-profile `HASS_PERSON` lookup + problem surfacing, multi-parcel arrival cards; (2) `parcels.py` courier mail parser (AlzaBox, FOXPOST A-BOX/Z-BOX, GLS, Packeta, DPD, MPL, forwarded mails, Z-BOX auth vs opening code, place consolidation, collected/expired tick-off); (3) `watchhealth.py` model-independent 3-streak `l="now"` alerts even on `deliver="local"`, `llm_request` output token caps (1024 watch / 4096 cron), opt-in `REDDE_WATCH_FALLBACK_MODEL`; (4) `mail.py` UTF-8 IMAP search (`CHARSET UTF-8` / `UTF8=ACCEPT` + fallback) and flexible `read` IDs; (5) `receipts.py` per-notification delivery receipts (`sent`/APNs, `delivered_cleared`, `tapped`, `failed`) surfaced in `redde_why` and `/redde-push receipts`.
- 2026-12-14: cronhide.py: cron runs' prompts marked display_kind hidden + runs titled by job (Zoltan: only the reply, never the prompt).
- 2026-12-13: R6d: judge eval set, scripts/fork-eval.py, tests/test_judge_eval.py. R6b+c merged (#13).
- 2026-12-13: R6b+c: status.py, importfrog.py + tests. R6a merged (#12).
- 2026-12-13: R6a: briefings.py, tests/test_briefings.py. R5c merged (#11).
- 2026-12-13: R5c: mind.py (idea-run context + Frog rules), tests/test_mind.py.
- 2026-12-13: R5b: people.py, redde_person, tests/test_people.py. R5a merged (#9).
- 2026-12-13: R5a: judge.py, redact.py, gate hook, tests/test_judge.py. R4c merged (#8).
- 2026-12-13: R4c: household.py, tests/test_household.py (17). R4b merged (#7).
- 2026-12-13: R4b: car.py, tests/test_car.py. R4a merged (#6).
- 2026-12-13: R4a: home.py, rules.py, rules_default.json, tests/test_rules.py (one case per rule).
- 2026-12-13: R3 (#5): watchrules.py, recipes.py, tests/test_watchrules.py.
- 2026-12-13: R2 (#4): places.py, redde_errand, tests/test_places.py (16 incl. Spar replay).
- 2026-12-13: R1b (#3): learning, wishes, redde_why/redde_wish, save receipts, Gone Quiet gated (19 gate tests).
- 2026-12-13: R1a (#2): gate.py, trace.py, tests/test_gate.py (10 tests).
- 2026-12-13: R0 opened. `test_device...test_filters_mirror_tool_promises` hangs: skipped in fork-tests.py. Upstream main 3c0c733 has 2 failing mail tests (listed in fork-tests.py).
