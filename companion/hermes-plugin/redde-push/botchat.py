"""The arrival notice in Mr. Frog's Bot Chat (fork, 2026-12-15, the owner's "push plus cards").

Near a place with parcels waiting, ONE notification: the codes in its words, and a tap that opens
Mr. Frog's Bot Chat (a `routine` note with `p` "mr-frog" and no `x`/`i`/`o`/`s`: Redde's bot route,
Shared/PushSeal.swift `fill` -> userInfo "bot", Echo/Services/Notifier.swift `route` ->
`LaunchRouter.requestBot`). In that chat, just after the note has gone, Mr. Frog posts one short line
and one `choice` card per parcel ("Alza locker: 795 591"; Collected / Later): the plugin gives him
the parcels as a hidden prompt (`display_kind` "hidden", as a workstream's report goes into its
chat, work.py `report`), which the person never sees, only his answer. A Collected tap comes back to
him as the person's message, and he ticks the parcel's list item off with `redde_list` (a ticked
parcel is collected: lists.py `change`, parcels.collected_from_list). Later: a few words, nothing
else. Every tap is a model call (the app sends it as a message); the arrival itself is one.

The notification goes FIRST (2026-12-15, the owner: "the three minutes delay is unacceptable"; a
notice about a place arrives at the place, never held): `arrive` sends it at once, in the same
call, with no wait of any kind, and returns whether it went, as before. It carries every code, so it
never needs the cards. The cards come after, best effort: nothing waits on them and nothing is sent
when they are done or fail; the plugin's trace says how they went (a `cards` line: "posted", or
"none: <why>"). The tap may beat them by seconds.

Which process: Hermes runs this plugin's loop in both its gateway and its Dashboard, and the "home"
pass (places.look, so this) runs in whichever holds its lock at the time. A hidden prompt can only be
put into a chat from the Dashboard's process (work.py `call`: Hermes's session methods, in-process).
The Hermes API's runs (`POST /v1/runs`, work_runs.py `turn`) have no hidden kind, so the prompt
would show in the chat as the person's message, and need the bot's own API key. So an arrival's
cards are a job in the main home's `redde-push/arrival-jobs.json`, done by the Dashboard's process.
`arrive` writes the job and starts one small daemon thread (`follow`, its hard deadline `WORKER_S`)
and returns: every wait is that thread's, never the loop's. In the Dashboard, the thread claims
the job and does it (`post`); in the gateway, the Dashboard's watcher (started by the loop's `beat`
there, looks every second) claims it, and the thread only watches it to its end, to trace a job no
Dashboard took on in `HANDOFF_WAIT`, or one it took and never finished. A job is claimed under a
file lock, once, only while fresh (`HANDOFF_WAIT`): one prompt an arrival, never a late one (a job
a restarted process left behind is dropped, traced, by the watcher). With no Dashboard alive (no beat
in `ALIVE_S`), no Bot Chat or no parcels, no job: a trace line, nothing else.

His answer to the hidden prompt is not pushed as a reply (`quiet_reply`, `_on_reply`), nor a failure
of that turn (`quiet_end`): one notification an arrival. The mark is made before the prompt goes in
and lasts `MARK_S` (an answer up to 10 minutes late is still his), for one reply. The marks are in
a file too, since the turn may end in the other process.

Not held by a daily cap, quiet hours or spacing (`l` "now", no gate). Off:
REDDE_ARRIVAL_BOTCHAT=off (the process environment or any profile's .env) brings back the briefing
and the check-off ideas note exactly as before (places.arrive).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import envs

log = logging.getLogger("redde_push")

SWITCH = ("REDDE_ARRIVAL_BOTCHAT",)
#: Mr. Frog: his profile (the note's `p`, his chat's profile) and his name (the note's `d`).
BOT, BOT_NAME = "mr-frog", "Mr. Frog"
#: The title that makes a session a bot's chat (Redde's ServerBots.swift `BotChat.title`).
CHAT_TITLE = "Bot Chat"
#: The most cards a `redde_show` call takes (cards.MAX_CARDS), and the most parcels given cards.
CARDS_PER_CALL = 4
MOST_PARCELS = 8
#: A busy chat is waited on this long; his turn this long after the prompt went in (only to say in
#: the trace how the cards went: the notification has gone already). On the worker's thread only.
BUSY_WAIT = 60.0
TURN_WAIT = 120.0
#: A job no Dashboard has claimed after this long gets no cards (none come late).
HANDOFF_WAIT = 20.0
#: A job the Dashboard claimed and hasn't finished this long past its own deadlines (it was
#: restarted): traced as not finished.
RESCUE_S = 30.0
#: The worker's hard deadline, from its start: every wait above fits in it.
WORKER_S = 240.0
#: How long the mark that keeps his answer off the phone lasts (one reply).
MARK_S = 600.0
#: A Dashboard is alive while its loop beat within this long (the loop beats every 30 s).
ALIVE_S = 90.0
#: How often a wait looks again.
POLL = 1.0
#: Jobs and marks older than this are dropped.
KEEP_S = 3600.0

JOBS = "arrival-jobs.json"
MARKS = "arrival-quiet.json"
BEAT = "arrival-dashboard.json"

#: What Mr. Frog is told, hidden: the place by its everyday name, and a line per parcel (`_line`).
#: No list, item or parcel id: the list and the item by their words, as the person sees them.
PROMPT = (
    "[Redde, not the user: they are near {place}, where {waiting}. They don't see this note. Redde has "
    "already sent them one notification with the codes, and its tap opens this chat, so your cards should "
    "simply be here when they look.\n"
    "Now: write one short, friendly line (no codes, no parcel details), then call redde_show (search for it "
    "if it isn't loaded) with one card of type \"choice\" per parcel below, in this order, at most 4 cards "
    "per call (a second call for the rest). Each card: \"title\" exactly as given, \"subtitle\" as given "
    "when there is one, and \"options\" exactly [{{\"title\": \"Collected\"}}, {{\"title\": \"Later\"}}]. "
    "Nothing more: don't repeat the codes or the parcels in your words, and don't mention this note.\n"
    "When an answer comes back as \"[Redde card ...: the user picked ...]\": Collected: check that parcel's "
    "item off with redde_list (action \"check\", its list and item as given below), then confirm in one "
    "short line. Later: say so in a few words and leave it open; do nothing else.\n"
    "Parcels:\n{parcels}]"
)


def on(home: Path) -> bool:
    """The arrival in Mr. Frog's chat: on unless REDDE_ARRIVAL_BOTCHAT says off."""
    said = (envs.key(home, SWITCH) or "on").strip().lower()
    return said not in ("off", "0", "false", "no")


# ---- what is said --------------------------------------------------------------------------------

#: Words a shop's name carries that say what kind of shop it is, left off its everyday name.
_KIND_WORDS = {"hipermarket", "hypermarket", "szupermarket", "supermarket", "aruhaz", "bevasarlokozpont"}


def everyday_name(place: dict | str, towns: tuple[str, ...] = ()) -> str:
    """A place as a notification's title says it, short enough for a lock screen: its name's first
    part (places.short_place) less the town (any of its words found in the rest of the name, its
    address, or `towns`) and the kind of shop ("Tesco Budaörs" -> "Tesco", "Tesco Hipermarket
    Törökbálint" -> "Tesco" once Törökbálint is known as a town). Its first word always stays."""
    from . import places
    whole = places.short_place(place)
    words = whole.split()
    if len(words) < 2:
        return whole
    name = str(place.get("n") if isinstance(place, dict) else place or "")
    rest = name.split(",", 1)[1] if "," in name else ""
    address = str(place.get("a") or "") if isinstance(place, dict) else ""
    known = set(places.fold(f"{rest} {address} {' '.join(towns)}").replace(",", " ").split())
    kept = [words[0]] + [w for w in words[1:] if places.fold(w) not in known and places.fold(w) not in _KIND_WORDS]
    return " ".join(kept)


def _parcels(errand: dict, now: float) -> list[dict]:
    """The errand's parcels still to collect (the loop's `_open` has taken the others off already;
    again here, so nothing collected is ever offered)."""
    out = []
    for item in errand.get("items") or []:
        parcel = item.get("parcel")
        if not isinstance(parcel, dict) or str(parcel.get("status") or "") in ("collected", "expired"):
            continue
        out.append(item)
    return out[:MOST_PARCELS]


def card_of(item: dict, now: float) -> dict:
    """One parcel's card as Mr. Frog is told to make it: its title in the notification's own words
    ("Alza locker: 795 591"; a pay-first parcel "FOXPOST Z-BOX: pay 4560 Ft first", never its payment
    code as an opening code), the subtitle only what to pay or a deadline within 24 h, in words: no
    code is ever on a card but in its title."""
    from . import places
    parcel = item["parcel"]
    said = places._parcel_words(parcel, now)
    title, why = said["card"]
    if places._pay_first(parcel):
        due = places._due(parcel, now)
        why = _upper(due) + "." if due else "The opening code comes by mail once it's paid."
    return {"title": title, "subtitle": why}


def _upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def _line(item: dict, now: float) -> str:
    card = card_of(item, now)
    line = f"- title \"{card['title']}\""
    if card["subtitle"]:
        line += f"; subtitle \"{card['subtitle']}\""
    texts = " ".join(str(item.get("text") or "").split())
    return line + f"; list \"{item.get('list') or ''}\", item \"{texts}\""


def prompt_for(errand: dict, now: float, towns: tuple[str, ...] = ()) -> str:
    """The hidden prompt for an arrival: one for every parcel at the place."""
    boxes = _parcels(errand, now)
    waiting = "a parcel is waiting" if len(boxes) == 1 else f"{len(boxes)} parcels are waiting"
    return PROMPT.format(place=everyday_name(errand["place"], towns), waiting=waiting,
                         parcels="\n".join(_line(i, now) for i in boxes))


def note_for(errand: dict, dist: float | None, now: float, towns: tuple[str, ...] = ()) -> dict:
    """The one notification: Mr. Frog's (`p` "mr-frog", `d` "Mr. Frog"), a routine note with no
    briefing, goal or session (a tap opens his chat), marked "now". The words are the arrival
    notice's (places.notice_for), the place by its everyday name in the title."""
    from . import core, places
    said = places.notice_for(errand, dist, now, name=everyday_name(errand["place"], towns))
    return core.marked(core.routine_note(BOT, BOT_NAME, said["title"], said["body"]), "now")


def _towns(root: Path) -> tuple[str, ...]:
    try:
        from . import places
        return tuple(t["value"] for t in places.towns(root, most=10))
    except Exception:
        return ()


# ---- Mr. Frog's Bot Chat -------------------------------------------------------------------------

def bot_home(root: Path, profile: str = BOT) -> Path:
    return Path(root) if profile == "default" else Path(root) / "profiles" / profile


def find_chat(root: Path, profile: str = BOT) -> str | None:
    """The bot's chat as Redde finds it (ServerBots.swift `findBotChat`): the session titled "Bot
    Chat" in its profile, not archived, at the latest part of it when Hermes has compressed it.
    Read only, from the profile's state.db (as routines.py `bot_reply` reads a bot's chat)."""
    db = bot_home(root, profile) / "state.db"
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        have = {row[1] for row in con.execute("PRAGMA table_info(sessions)")}
        if "title" not in have:
            return None
        live = "AND COALESCE(archived, 0) = 0" if "archived" in have else ""
        order = "COALESCE(last_activity_at, started_at)" if "last_activity_at" in have else "started_at"
        row = con.execute(f"SELECT id FROM sessions WHERE title = ? {live} ORDER BY {order} DESC LIMIT 1",
                          (CHAT_TITLE,)).fetchone()
        if row is None:
            return None
        found = str(row[0])
        if {"parent_session_id", "end_reason"} <= have:
            for _ in range(50):   # (compressed: on to the part it continues in)
                ended = con.execute("SELECT end_reason FROM sessions WHERE id = ?", (found,)).fetchone()
                if not ended or str(ended[0] or "") != "compression":
                    break
                child = con.execute(f"SELECT id FROM sessions WHERE parent_session_id = ? {live} "
                                    f"ORDER BY {order} DESC LIMIT 1", (found,)).fetchone()
                if child is None:
                    break
                found = str(child[0])
        return found
    except sqlite3.Error:
        return None
    finally:
        con.close()


# ---- files shared by Hermes's processes ----------------------------------------------------------

def _folder(root: Path) -> Path:
    folder = Path(root) / "redde-push"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@contextmanager
def _locked(root: Path, name: str):
    """A file's contents, read and written back under a lock across processes."""
    folder = _folder(root)
    handle = open(os.open(folder / f"{name}.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
    try:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except ImportError:
            pass
        path = folder / name
        try:
            data = json.loads(path.read_text())
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            temporary = folder / f"{name}.{uuid.uuid4().hex[:8]}.tmp"
            temporary.write_text(json.dumps(data, ensure_ascii=False))
            os.chmod(temporary, 0o600)
            temporary.replace(path)
    finally:
        handle.close()


def _read(root: Path, name: str) -> dict:
    try:
        data = json.loads((Path(root) / "redde-push" / name).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---- the turn's reply, kept off the phone -------------------------------------------------------

def hold(root: Path, session: str, until: float) -> None:
    """Marks the chat: its next reply is Mr. Frog's answer to the hidden prompt. Made before the
    prompt goes in, so no answer can come before it."""
    with _locked(root, MARKS) as marks:
        now = _clock()
        for key in [k for k, v in marks.items() if float((v or {}).get("until") or 0) < now - KEEP_S]:
            marks.pop(key, None)
        marks[session] = {"state": "waiting", "until": until}


def quiet_reply(root: Path, session: str) -> bool:
    """For `_on_reply`: the answer to the hidden prompt (not pushed; its turn has answered). Once:
    a later reply in the chat is pushed as any other."""
    if not session or session not in _read(root, MARKS):
        return False
    with _locked(root, MARKS) as marks:
        mark = marks.get(session)
        if not mark or mark.get("state") != "waiting" or float(mark.get("until") or 0) < _clock():
            return False
        mark["state"] = "replied"
        return True


def quiet_end(root: Path, session: str, failed: bool) -> bool:
    """For `_on_turn_end`: the hidden prompt's turn ended (its failure isn't pushed either). The
    mark goes: the next turn in the chat is the person's."""
    if not session or session not in _read(root, MARKS):
        return False
    with _locked(root, MARKS) as marks:
        mark = marks.get(session)
        if not mark or mark.get("state") not in ("waiting", "replied") or float(mark.get("until") or 0) < _clock():
            return False
        mark["state"] = "failed" if failed and mark.get("state") == "waiting" else "ended"
        mark["until"] = _clock() + 30   # (read by the waiting job, then dropped)
        return True


def mark_of(root: Path, session: str) -> str:
    return str((_read(root, MARKS).get(session) or {}).get("state") or "")


def release(root: Path, session: str) -> None:
    with _locked(root, MARKS) as marks:
        marks.pop(session, None)


# ---- the Dashboard -------------------------------------------------------------------------------

#: Hooks for the tests: the clock and the wait.
_clock = time.time
_sleep = time.sleep


def can_post() -> bool:
    """This process is a Dashboard with Hermes's session methods: as work.py `engine_for` tells
    "serve", not a gateway that has them loaded too (its own chats are the API's, or its owner's)."""
    from . import work, work_runs
    return work.server() is not None and not work_runs.available() and not work_runs.owner_runs_chats()


def _busy(chat: str) -> bool:
    from . import work
    return work.running(chat)


def _submit(chat: str, text: str) -> None:
    """Into the chat as a turn of its own the person sees only the answer of (work.py `report`)."""
    from . import work
    runtime = work.open_session(chat, BOT)
    work.call("prompt.submit", {"session_id": runtime, "text": text, "queued": True, "display_kind": "hidden"})


def post(root: Path, chat: str, text: str, until: float | None = None) -> tuple[bool, str]:
    """The hidden prompt into the bot's chat, once it is idle, and his turn watched to its end:
    (it answered, why not). In the Dashboard's process only, on the cards' worker thread (`follow`)
    or the watcher's, never the loop's: nothing is sent whatever comes of it. `until`: the hard
    deadline every wait here ends by."""
    from . import work
    until = _clock() + BUSY_WAIT + TURN_WAIT if until is None else until
    deadline = min(_clock() + BUSY_WAIT, until)
    while _busy(chat) and _clock() < deadline:
        _sleep(POLL)
    if _busy(chat):
        return False, f"{BOT_NAME}'s chat was busy for {round(BUSY_WAIT)} s"
    # The mark first: his answer can't come before it, however soon it comes; it outlives the
    # wait below by far (MARK_S), so a late answer is still kept off the phone, once.
    hold(root, chat, _clock() + MARK_S)
    try:
        _submit(chat, text)
    except work.WorkError as error:
        release(root, chat)
        return False, f"the prompt couldn't go into {BOT_NAME}'s chat: {error}"
    deadline, ran = min(_clock() + TURN_WAIT, until), False
    while _clock() < deadline:
        state = mark_of(root, chat)
        if state in ("replied", "ended"):
            return True, ""
        if state == "failed":
            release(root, chat)
            return False, f"{BOT_NAME}'s turn failed"
        running = _busy(chat)
        if ran and not running:
            return True, ""   # (ended with no word from the hooks: his answer is in the chat)
        ran = ran or running
        _sleep(POLL)
    return False, f"{BOT_NAME} hadn't answered after {round(TURN_WAIT)} s"


def beat(root: Path, store) -> None:
    """From the loop, in the Dashboard's process: says it is alive, and keeps its watcher going."""
    with _locked(root, BEAT) as seen:
        seen.update({"pid": os.getpid(), "at": _clock()})
    _watch(root, store)


def alive(root: Path, now: float | None = None) -> bool:
    now = _clock() if now is None else now
    return now - float(_read(root, BEAT).get("at") or 0) <= ALIVE_S


_watcher: threading.Thread | None = None
_watcher_lock = threading.Lock()


def _watch(root: Path, store) -> None:
    global _watcher
    with _watcher_lock:
        if _watcher is not None and _watcher.is_alive():
            return

        def run():
            while True:
                try:
                    drain(root, store)
                except Exception:
                    log.debug("redde-push: an arrival job failed", exc_info=True)
                time.sleep(POLL)

        _watcher = threading.Thread(target=run, name="redde-push-arrivals", daemon=True)
        _watcher.start()


# ---- jobs ----------------------------------------------------------------------------------------

#: A job's states: "queued" (written by `arrive`) -> "posting" (claimed by the Dashboard, fresh
#: only) -> "done"; or "queued" -> "expired" (no Dashboard took it in HANDOFF_WAIT); or "posting"
#: -> "abandoned" (not finished by the worker's deadline). Every move is a claim under the file's
#: lock, and only the move into "posting" puts a prompt in: one an arrival, never late, never twice.
#: Nothing in a job is ever sent to a phone: the notification went before the job was written.

def _claim(root: Path, key: str, by: str, states=("queued",), fresh: float | None = None) -> dict | None:
    """The job, now `by`'s, when it was in one of `states` (and, `fresh` set, written no longer
    ago than that): one owner a step."""
    with _locked(root, JOBS) as jobs:
        job = jobs.get(key)
        if not job or job.get("state") not in states:
            return None
        if fresh is not None and _clock() - float(job.get("at") or 0) > fresh:
            return None
        job.update({"state": by, "claimed": _clock(), "pid": os.getpid()})
        return dict(job)


def _cards(root: Path, title: str, why: str) -> None:
    """How an arrival's cards went, as one trace line (route "cards", its `cards` field "posted" or
    "none: <why>"): the owner's only sign of it. Never a notification."""
    from . import trace
    trace.write(root, {"route": "cards", "code": "errand", "titles": [title], "gated": False, "profile": BOT,
                       "cards": "posted" if not why else f"none: {why}"})
    if why:
        log.info("redde-push: an arrival's cards weren't posted: %s", why)


def _finish(root: Path, key: str, job: dict, why: str) -> bool:
    """The Dashboard's job, done: traced, unless it was given up on meanwhile (`follow`, past its
    deadline), when it says nothing more."""
    with _locked(root, JOBS) as jobs:
        found = jobs.get(key)
        if not found or found.get("state") != "posting":
            log.info("redde-push: an arrival's cards ended after they were given up on (%s)", why or "posted")
            return False
        found.update({"state": "done", "why": why, "done": _clock()})
    _cards(root, str(job.get("title") or ""), why)
    return True


def _do(root: Path, key: str, job: dict, until: float | None = None) -> bool:
    """One job, claimed ("posting"): the prompt into the chat, his turn watched (by `until`), the
    outcome traced. Sends nothing."""
    ok, why = post(root, job["chat"], job["prompt"], until)
    return _finish(root, key, job, why)


def drain(root: Path, store=None) -> int:
    """The Dashboard's watcher (its own thread): every fresh job waiting, done; a stale one (its
    finder's worker gone with a restart) dropped and traced, never posted late. How many done."""
    if not can_post():
        return 0
    done = 0
    for key, job in list(_read(root, JOBS).items()):
        if (job or {}).get("state") != "queued":
            continue
        taken = _claim(root, key, "posting", fresh=HANDOFF_WAIT)
        if taken is not None:
            _do(root, key, taken, float(taken.get("at") or _clock()) + WORKER_S - RESCUE_S)
            done += 1
        elif _claim(root, key, "expired") is not None:
            _cards(root, str(job.get("title") or ""), "no Dashboard took the cards on")
    return done


def _send(root: Path, store, made: dict, targets: list) -> int:
    """The notification, to the phones that haven't muted Mr. Frog, and a trace of how it went."""
    from . import core, trace
    sent = core.Pusher(store).send(targets, made) if targets else 0
    trace.write(root, {"route": "loud" if sent else "failed", "code": "errand", "titles": [made.get("t", "")],
                       "note": made.get("m") or "", "gated": False, "profile": BOT})
    return sent


def _start(run) -> threading.Thread:
    """The cards' worker: a daemon thread (it never holds a process open at exit), one an arrival."""
    thread = threading.Thread(target=run, name="redde-push-arrival-cards", daemon=True)
    thread.start()
    return thread


def follow(root: Path, key: str) -> None:
    """The cards' worker, off the loop's thread, ended by `WORKER_S` from its start whatever
    happens. In the Dashboard's process: the job, claimed and done here (`post`). Elsewhere, or when
    the watcher took it first: the job watched, to trace one no Dashboard took on in HANDOFF_WAIT
    (it then never will: `expired`) or one it took and never finished (`abandoned`)."""
    try:
        start = _clock()
        until = start + WORKER_S
        title = str((_read(root, JOBS).get(key) or {}).get("title") or "")
        if can_post():
            taken = _claim(root, key, "posting", fresh=HANDOFF_WAIT)
            if taken is not None:
                _do(root, key, taken, until - RESCUE_S)
                return
        handoff = min(start + HANDOFF_WAIT, until)
        while _clock() < handoff and (_read(root, JOBS).get(key) or {}).get("state") == "queued":
            _sleep(POLL)
        if _claim(root, key, "expired") is not None:
            _cards(root, title, "no Dashboard took the cards on")
            return
        while _clock() < until and (_read(root, JOBS).get(key) or {}).get("state") == "posting":
            _sleep(POLL)
        if _claim(root, key, "abandoned", states=("posting",)) is not None:
            _cards(root, title, "the Dashboard didn't finish it")
    except Exception:
        log.debug("redde-push: an arrival's cards failed", exc_info=True)


def _queue(home: Path, errand: dict, now: float, towns: tuple[str, ...], title: str, sent: int) -> None:
    """The cards, after the notification: a job and its worker, or a trace line saying why none.
    No wait here: a few file reads, then the worker's thread does the rest."""
    if not sent:
        return _cards(home, title, "the notification didn't go, so no cards")
    if not _parcels(errand, now):
        return _cards(home, title, "no parcels at this place, so no cards")
    chat = find_chat(home)
    if chat is None:
        return _cards(home, title, f"no Bot Chat for {BOT_NAME} (the {BOT} profile)")
    if not (can_post() or alive(home)):
        return _cards(home, title, "no Dashboard process to post the cards")
    key = uuid.uuid4().hex[:12]
    with _locked(home, JOBS) as jobs:
        for old in [k for k, v in jobs.items() if _clock() - float((v or {}).get("at") or 0) > KEEP_S]:
            jobs.pop(old, None)
        jobs[key] = {"state": "queued", "at": _clock(), "chat": chat, "title": title,
                     "prompt": prompt_for(errand, now, towns)}
    _start(lambda: follow(home, key))


def arrive(home: Path, store, errand: dict, dist: float | None = None, now: float | None = None) -> bool:
    """places.arrive with the switch on: the one notification FIRST, at once, with no wait of any
    kind; then the cards in Mr. Frog's chat, best effort, on a worker thread (`_queue`, `follow`),
    nothing sent when they are done. Whether the notification went (False, and nothing done, with
    no phone to send it to), as before."""
    from . import trace
    now = time.time() if now is None else now
    towns = _towns(home)
    made = note_for(errand, dist, now, towns)
    title = made.get("t", "")
    targets = store.unmuted(store.devices, "b:" + BOT)
    if not targets:
        trace.write(home, {"route": "failed", "code": "errand", "titles": [title],
                           "note": "no phone to notify", "gated": False, "profile": BOT})
        return False
    sent = _send(home, store, made, targets)
    try:
        _queue(home, errand, now, towns, title, sent)
    except Exception:
        log.debug("redde-push: an arrival's cards failed", exc_info=True)
    return bool(sent)
