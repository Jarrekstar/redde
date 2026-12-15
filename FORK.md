# Jarrekstar/redde fork

Personal fork of [goosehouse-llc/redde](https://github.com/goosehouse-llc/redde) (FSL-1.1-MIT:
personal use only, no hosted service for others). It carries Mr. Frog's features into the
`redde-push` Hermes plugin (`companion/hermes-plugin/redde-push`), built into Redde's own modules.
The iOS/Mac app is never changed: the stock App Store Redde is used. Plan:
[mr-frog docs/redde-port-plan.md](https://github.com/Jarrekstar/mr-frog/blob/main/docs/redde-port-plan.md).
Progress, for whoever continues the work: [docs/fork-progress.md](docs/fork-progress.md).

## Rules (Zoltán, 2026-12-13)

- No duplicated features. Every Mr. Frog feature Redde lacks is carried over, native to Redde's
  structure (no `frog/` folder, no adapter). Where Redde's version is weaker, Redde's is upgraded
  to Frog's level or better.
- No foot guns, never cripple a Redde feature: asked-for and dated notes are never gated; gated
  cards go quiet to the deck, never lost; the gate fails open and has a kill switch.
- Small PRs into `main`, merged on green `fork-gate`.

## Install on the host

```
hermes plugins install Jarrekstar/redde/companion/hermes-plugin/redde-push --enable
```

Never use Redde's in-app "Update plugin": it installs goosehouse's build and drops the fork's work.

## Upstream sync

GitHub "Sync fork" or `git fetch upstream && git merge upstream/main`, then
`python3 scripts/fork-tests.py`. Keep upstream's plugin version number (the app compares it); the
changelog's top line says it is the fork.

## Where the fork touches upstream files

New features live in new modules upstream never touches. Edits inside upstream files are small,
marked `# fork:` and listed here, so a merge conflict is easy to place.

| File | What |
|---|---|
| `.github/workflows/cla.yml` | CLA bot runs only in goosehouse-llc/redde |
| `redde-push/core.py` | `push()` returns relay response dict; `Pusher.send()` records per-device delivery receipts (`receipts.py`) |
| `redde-push/ideas.py` | `offer(kinds=)`, returns the note id and sets it before sending; gate call before sending (`gate.screen_safely`); Don't Suggest This entries keep `a` (every word needed) and `u` (until); records delivery receipts (`receipts.py`); `offer(quiet=)` marks a set `z` "drawer" (the arrival notice's check-off cards, `places.arrive`) |
| `redde-push/lists.py` | `change`: after a 'check', `parcels.collected_from_list` (a ticked-off parcel is collected, so a reminder mail doesn't bring it back) |
| `redde-push/mail.py` | `Imap.search_uids` UTF-8 safe search (Hungarian accents); `_ids_arg` accepts string/JSON list/singular `id` in `read`; `Inbox.sync` calls `parcels.after_sync`; `html_text` ends a line at `</td>`/`</th>` (table cells, e.g. Alza's label/value rows) |
| `redde-push/routines.py` | `_follow_offer` passes Follow-Through kinds; job-written ideas and Gone Quiet through the gate; `watchhealth.record` raises model-independent `l="now"` failure-streak alerts even on `deliver="local"` |
| `redde-push/__init__.py` | `/redde-push gate`, `/redde-push why`, `/redde-push places`, `/redde-push parcels`, `/redde-push receipts`, `/redde-push watch-health`, `/redde-push rules`, `/redde-push household`, `/redde-push people`, `/redde-push fork`, `/redde-push import-frog`; `people.register`; `gate.register`, `places.register` (tools); `watchhealth.cap_tokens` on `llm_request` middleware; `receipts.record_cleared` in `cleared`; taken-card check, Places-arrival errand note and watch rules note and home routine offer run in `_on_turn`; `mind.run_note`, `briefings.run_note` with the other run notes; save receipts in `_on_tool_done` |
| `redde-push/plugin.yaml` | tools `redde_why`, `redde_wish`, `redde_errand` |
| `redde-push/routines.py` (loop) | `rules.look` (senses the home), `parcels.sweep`, `parcels.tend` (unreadable-mail alerts, layout self-repair), then `places.look` each pass, under the `home` lock (avoids `places.lock` deadlock) |
| `redde-push/routines.py` (loop) | `car.start` (TeslaMate thread, once per process) |
| `redde-push/routines.py` (loop) | `household.look`, `people.look` after `places.look`; `cronhide.sweep` |
| `redde-push/routines.py` (loop) | `botchat.beat` in the Dashboard's process (the arrival watcher, see below) |
| `redde-push/__init__.py` (`_on_reply`) | `cronhide.tidy` for a cron run's session |
| `redde-push/__init__.py` (`_on_reply`, `_on_turn_end`) | `_arrival_reply` / `_arrival_ended`: Mr. Frog's answer to an arrival's hidden prompt is not pushed as a reply, nor its failure (`botchat.quiet_reply`, `quiet_end`) |
| `redde-push/routines.py` (watch finds) | `watchrules.check` before a find is sent: held, quiet or sent |
| `redde-push/watches.py` | `set_up` returns the watch id; `keep_an_eye_on` takes `must` and `watch` |

Fork-only modules: `gate.py` (gate + budget), `trace.py` (receipts), `receipts.py` (push delivery receipts), `places.py` (location fusion, errands, area history), `parcels.py` (courier mail → place-pinned parcel pickup errands), `parcellayouts.py` + `parcel_layouts.json` + `parcel_fixtures.json` (descriptor-driven parcel mail reading, test mails), `parcelrepair.py` (validated self-repair of mail layouts), `watchrules.py` (watch requirements, revisions), `watchhealth.py` (watch failure-streak alerts + output token caps), `recipes.py` (watch search recipes), `home.py` (HA states, zones, host health as facts), `rules.py` + `rules_default.json` (the home's rules), `car.py` (TeslaMate MQTT), `household.py` (home routine offers), `judge.py` (model second look in the gate), `redact.py`, `people.py` (people, dates, in touch), `mind.py` (idea runs' context and rules), `briefings.py` (wrap-up: held back, health), `status.py` (`/redde-push fork`), `importfrog.py` (one-off Frog import), `cronhide.py` (cron prompts hidden in run transcripts), `botchat.py` (the arrival notice in Mr. Frog's Bot Chat). Fork-only files: `FORK.md`, `docs/fork-progress.md`, `.github/workflows/fork-ci.yml`, `scripts/fork-eval.py`, `tests/eval/`,
`scripts/fork-tests.py`.

## Settings

- `REDDE_ARRIVAL_BOTCHAT` (default on; `off` in the process environment or any profile's `.env`):
  the arrival notice at a place with parcels waiting (`places.arrive`, `botchat.py`, 2026-12-15
  "push plus cards"). On: ONE notification, Mr. Frog's (`k` routine, `p` mr-frog, `d` Mr. Frog,
  `l` now, no `x`/`i`/`o`/`s`/`z`), whose tap opens his Bot Chat, sent AT ONCE from `arrive` (no
  wait of any kind: a notice about a place is never held); the title says the place's everyday
  name ("Tesco"), the body every code. Then, best effort and off the loop's thread (one daemon
  worker an arrival, hard deadline `WORKER_S`), a hidden prompt has him post one Collected / Later
  card per parcel there; the tap may beat them by seconds. Nothing more is ever sent for it: no Bot
  Chat, a busy chat, a failed, refused or slow turn, or no Dashboard process only leave a `cards`
  line in the plugin's trace (`redde-push/trace.jsonl`, route `cards`) and the log. Costs one model
  call an arrival and one a card tap. Off: the briefing-style note and the quiet check-off ideas
  note, exactly as before.
- `REDDE_PLACE_APPROACH` (default on): the approach notice within 400 m (`places.py`).

## CI

`.github/workflows/fork-ci.yml` runs every plugin test with `scripts/fork-tests.py`, which allows
the failures upstream main already has (listed in the script with why) and fails on any other.
Targeted run: `python3 scripts/fork-tests.py -p 'test_ideas.py'`.
