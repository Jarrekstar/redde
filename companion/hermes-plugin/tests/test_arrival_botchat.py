"""python3 scripts/fork-tests.py -p 'test_arrival_botchat.py'

The arrival notice in Mr. Frog's Bot Chat (fork, redde-push/botchat.py, 2026-12-15, "push plus
cards", push first): near a place with parcels waiting, ONE notification (the codes in its words)
whose tap opens Mr. Frog's Bot Chat, sent AT ONCE from `arrive`; the cards (a hidden prompt has him
post a line and one Collected / Later card per parcel) follow, best effort, on a worker thread,
and nothing is sent when they are done. Hermes's Dashboard session methods are a fake here
(`FakeServer`, as test_work.py has them), the gateway's API too (`fake_ask`, its /v1/runs), the
relay is `core.push`, the clock is fake and every wait is recorded with its thread.
"""
from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from test_calls import plugin  # noqa: F401  (loads redde_push)
from test_work import APIServerAdapter, FakeServer

core = plugin.core
botchat = importlib.import_module("redde_push.botchat")
places = importlib.import_module("redde_push.places")
parcels = importlib.import_module("redde_push.parcels")
lists = plugin.lists
trace = importlib.import_module("redde_push.trace")
work, work_runs = plugin.work, plugin.work_runs

from test_arrival_notice import ALZA, FOX, NOW, ZBOX, at, parcel_item  # noqa: E402
from test_parcels import ALZA_BODY, ALZA_MSG, FOXPOST_FWD_BODY, FOXPOST_FWD_MSG, _fake_geo  # noqa: E402

TESCO = {"n": "Tesco Budaörs", "lat": 47.4543, "lon": 18.9511, "a": "2040 Budaörs, Kinizsi út 1-3."}
CHAT = "20261215_bot_chat"
START = 1_800_000_000.0
LOOP = threading.main_thread().name   # the loop's thread, as far as these tests go


def errand(*items, place=TESCO) -> dict:
    return {"key": "k", "place": place, "items": list(items)}


def bot_chat(root: Path, sessions=((CHAT, "Bot Chat", 0, None),)) -> None:
    """Mr. Frog's state.db with its sessions table, as Hermes keeps it: (id, title, archived, parent)."""
    home = root / "profiles" / "mr-frog"
    home.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home / "state.db")
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, title TEXT, archived INTEGER NOT NULL DEFAULT 0, "
                "started_at REAL, last_activity_at REAL, parent_session_id TEXT, end_reason TEXT)")
    for n, (sid, title, archived, parent) in enumerate(sessions):
        con.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?)", (sid, "desktop", title, archived, n, n, parent, None))
    con.commit()
    con.close()


class Base(unittest.TestCase):
    """A main home with one phone paired and Mr. Frog's Bot Chat; time is a fake clock that a wait
    moves on, and a wait is when the scripted turn happens (`self.turn`). The cards' worker
    (botchat._start) is a real daemon thread, recorded; `arrive` runs it to its end after the call
    has returned (`self.defer`: not started until then, so what `arrive` alone did can be looked at)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("REDDE_ARRIVAL_BOTCHAT", None)
        self.store = core.Store(self.root)
        self.store.add({"id": "dev", "name": "iPhone", "relay": "https://relay.example", "pub": "A" * 43, "key": "B" * 43})
        self.events: list = []
        self.pushed: list[dict] = []
        push = mock.patch.object(core, "push", side_effect=self._push)
        push.start()
        self.addCleanup(push.stop)
        self.clock = [START]
        self.waits: list[str] = []     # the thread of every wait
        self.workers: list = []        # the cards' workers started
        self.defer = False
        for name, value in (("_clock", lambda: self.clock[0]), ("_sleep", self._sleep), ("_start", self._start)):
            patcher = mock.patch.object(botchat, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        main = mock.patch.object(plugin, "_main_home", return_value=self.root)
        main.start()
        self.addCleanup(main.stop)
        self.turn = "answers"   # what Mr. Frog's turn does: answers, fails, hangs
        self.on_sleep = []      # what else happens on a wait (the other process)
        self.server = None
        self.marked_at_submit = None

    def _push(self, device, words, **_):
        self.events.append(("push", words.get("t")))
        self.pushed.append(dict(words))
        return {"apns": 200}

    def _start(self, run):
        thread = threading.Thread(target=run, name="redde-push-arrival-cards", daemon=True)
        self.workers.append(thread)
        if not self.defer:
            thread.start()
        return thread

    def run_workers(self):
        """The cards' workers, started (when deferred) and waited for: each ends by itself."""
        for thread in self.workers:
            if thread.ident is None:
                thread.start()
            thread.join(60)
            self.assertFalse(thread.is_alive(), "the worker ends by itself (its hard deadline)")
            self.assertTrue(thread.daemon)

    def _sleep(self, seconds):
        self.waits.append(threading.current_thread().name)
        self.clock[0] += seconds
        for step in list(self.on_sleep):
            step()
        if self.server is None:
            return
        server = self.server
        for sid, record in list(server._sessions.items()):
            if record.get("running") and record.get("session_key") == CHAT and not record.get("seen"):
                record["seen"] = True
                if self.turn == "hangs":
                    continue
                if self.turn == "answers":
                    self.events.append(("reply", sid))
                    plugin._on_reply(session_id=CHAT, platform="desktop", turn_id="t-hidden",
                                     assistant_response="Here you go, two parcels at Tesco.")
                    plugin._on_turn_end(session_id=CHAT, platform="desktop", turn_id="t-hidden", failed=False)
                else:
                    plugin._on_turn_end(session_id=CHAT, platform="desktop", turn_id="t-hidden", failed=True,
                                        turn_exit_reason="provider_error")
                record["running"] = False

    def dashboard(self):
        """This process is the Dashboard: Hermes's session methods in memory."""
        self.server = FakeServer()
        original = self.server._methods["prompt.submit"]

        def submit(rid, params):
            self.events.append(("submit", params.get("display_kind")))
            self.marked_at_submit = botchat.mark_of(self.root, CHAT)
            return original(rid, params)
        self.server._methods["prompt.submit"] = submit
        sys.modules["tui_gateway.server"] = self.server
        self.addCleanup(sys.modules.pop, "tui_gateway.server", None)
        return self.server

    def gateway(self):
        """This process is the gateway serving the Hermes API: its /v1/runs recorded."""
        self.asked = []
        runner = types.SimpleNamespace(adapters={"api_server": APIServerAdapter()})
        sys.modules["gateway.run"] = types.SimpleNamespace(_gateway_runner_ref=lambda: runner)
        self.addCleanup(sys.modules.pop, "gateway.run", None)

        def fake_ask(method, path, profile, body=None, wait=0):
            self.asked.append((method, path, profile, body))
            return {"run_id": "run_1"} if path == "/v1/runs" else {}
        patcher = mock.patch.object(work_runs, "ask", side_effect=fake_ask)
        patcher.start()
        self.addCleanup(patcher.stop)

    def beat(self):
        """A Dashboard alive: its loop beat just now."""
        with botchat._locked(self.root, botchat.BEAT) as seen:
            seen["at"] = self.clock[0]

    def submits(self):
        return [p for n, p, _ in (self.server.calls if self.server else []) if n == "prompt.submit"]

    def arrive(self, e=None):
        """places.arrive as the loop calls it, on the loop's thread, which never waits; then the
        cards' worker, run to its end. What `arrive` had done when it returned: `self.returned`."""
        before = self.clock[0]
        went = places.arrive(self.root, self.store, e or errand(parcel_item(**ALZA), parcel_item(**FOX)), None, NOW)
        self.returned = {"went": went, "pushed": len(self.pushed), "events": [k for k, _ in self.events],
                         "clock": self.clock[0] - before}
        self.assertEqual(self.clock[0], before, "arrive() itself never waits")
        if went:
            self.assertGreaterEqual(self.returned["pushed"], 1, "the notification has gone when arrive() returns")
        self.run_workers()
        self.assertNotIn(LOOP, self.waits, "no wait on the loop's thread")
        for name, _, thread in (self.server.calls if self.server else []):
            self.assertNotEqual(thread, LOOP, f"{name} was called on the loop's thread")
        return went

    def traced(self):
        return [r for r in trace.read(self.root) if r.get("code") == "errand"]

    def cards(self) -> str:
        """The cards' outcome as the trace says it: one `cards` line an arrival."""
        lines = [r["cards"] for r in self.traced() if r.get("route") == "cards"]
        self.assertEqual(len(lines), 1, f"one cards line an arrival: {lines}")
        return lines[0]

    def one_push_first(self):
        kinds = [k for k, _ in self.events]
        self.assertEqual(len(self.pushed), 1, "one notification an arrival")
        self.assertEqual(kinds.count("push"), 1)
        self.assertEqual(kinds[0], "push", "the notification before anything else")

    def replies_pushed(self):
        """The plugin's reply notifications, as `_on_reply` hands them on (patched `_state`)."""
        self.reply_pushes = []
        fake = types.SimpleNamespace(submit=lambda kind, session, platform, **kw:
                                     self.reply_pushes.append((kind, kw.get("body"))) or 1)
        turns = types.SimpleNamespace(ended=lambda s: None, reply_is_of_a_task=lambda s: False)
        waiting = types.SimpleNamespace(forget=lambda s: None)
        for patcher in (mock.patch.object(plugin, "_state", return_value=(self.store, fake)),
                        mock.patch.object(plugin, "_watchers", return_value=(turns, waiting))):
            patcher.start()
            self.addCleanup(patcher.stop)


class Words(unittest.TestCase):
    def test_the_hidden_prompt_is_a_constant_and_gives_each_parcel_its_card(self):
        said = botchat.prompt_for(errand(parcel_item(**ALZA), parcel_item(**FOX)), NOW)
        self.assertEqual(said, botchat.PROMPT.format(
            place="Tesco", waiting="2 parcels are waiting",
            parcels="- title \"Alza locker: 795 591\"; list \"Parcel pickups\", item \"parcel\"\n"
                    "- title \"FOXPOST: 222581511\"; list \"Parcel pickups\", item \"parcel\""))
        for must in ("one card of type \"choice\" per parcel", "at most 4 cards per call", "a second call",
                     "[{\"title\": \"Collected\"}, {\"title\": \"Later\"}]", "redde_list", "action \"check\"",
                     "Later: say so in a few words and leave it open; do nothing else",
                     "don't repeat the codes", "They don't see this note"):
            self.assertIn(must, said)

    def test_the_prompt_says_the_notification_has_gone_already(self):
        said = botchat.prompt_for(errand(parcel_item(**ALZA)), NOW)
        self.assertIn("Redde has already sent them one notification with the codes", said)
        self.assertIn("its tap opens this chat, so your cards should simply be here", said)
        self.assertNotIn("once you have answered", said)

    def test_the_prompt_carries_no_id(self):
        item = {**parcel_item(**ALZA), "id": "it_8f3a2c", "list_id": "lst_77ab"}
        rec = {**item, "parcel": {**item["parcel"], "id": "p_123", "msg_id": "acc1:INBOX:42"}}
        said = botchat.prompt_for(errand(rec), NOW)
        for internal in ("it_8f3a2c", "lst_77ab", "p_123", "acc1:INBOX:42", "\"k\""):
            self.assertNotIn(internal, said)
        self.assertIn("a parcel is waiting", said)

    def test_a_pay_first_parcel_is_never_given_as_an_opening_code(self):
        said = botchat.prompt_for(errand(parcel_item(**ZBOX), parcel_item(**ALZA)), NOW)
        self.assertIn("- title \"FOXPOST Z-BOX: pay 4560 Ft first\"; subtitle \"The opening code comes by mail once "
                      "it's paid.\"", said)
        self.assertNotIn("FOXPOST Z-BOX: 000111", said)
        self.assertNotIn("000111", said, "no code on a card but in its title")
        self.assertEqual(botchat.card_of(parcel_item(**ZBOX), NOW)["title"], "FOXPOST Z-BOX: pay 4560 Ft first")
        soon = parcel_item(**{**ZBOX, "deadline_ts": at("2026-12-15 20:00")})
        self.assertEqual(botchat.card_of(soon, NOW)["subtitle"], "Due today.")

    def test_due_soon_and_to_pay_are_the_subtitle(self):
        soon = {**ALZA, "deadline_ts": at("2026-12-15 20:00"), "cod": "12 490 Ft"}
        self.assertEqual(botchat.card_of(parcel_item(**soon), NOW), {"title": "Alza locker: 795 591",
                                                                       "subtitle": "12 490 Ft to pay, due today"})

    def test_collected_parcels_are_left_out(self):
        gone = parcel_item(**{**FOX, "status": "collected"})
        said = botchat.prompt_for(errand(parcel_item(**ALZA), gone), NOW)
        self.assertNotIn("222581511", said)
        self.assertIn("a parcel is waiting", said)

    def test_the_title_says_the_everyday_name_and_the_body_keeps_the_codes(self):
        made = botchat.note_for(errand(parcel_item(**ALZA), parcel_item(**FOX)), None, NOW)
        self.assertEqual(made["t"], "📦 2 parcels waiting at Tesco")
        self.assertEqual(made["b"], "Alza locker: 795 591\nFOXPOST: 222581511")
        self.assertEqual(botchat.everyday_name({"n": "Tesco Hipermarket Törökbálint, Raktárvárosi út"}, ("Törökbálint",)),
                         "Tesco")
        self.assertEqual(botchat.everyday_name({"n": "Spar Partner", "a": "Érd, Fő utca 5"}), "Spar Partner")
        self.assertEqual(botchat.everyday_name({"n": "Budaörs"}), "Budaörs", "a first word stays")

    def test_the_note_is_mr_frogs_and_nothing_else(self):
        made = botchat.note_for(errand(parcel_item(**ALZA), parcel_item(**FOX)), None, NOW)
        self.assertEqual((made["k"], made["p"], made["d"], made["l"]), ("routine", "mr-frog", "Mr. Frog", "now"))
        for absent in ("x", "i", "o", "s", "z", "j", "w"):
            self.assertNotIn(absent, made)
        self.assertLessEqual(len(made["t"]), 80)
        self.assertLessEqual(len(made["b"]), core.BODY_LIMIT)
        self.assertLessEqual(core.BODY_LIMIT, 500)
        many = errand(*[parcel_item(**{**ALZA, "code_display": f"{n}" * 90}) for n in range(5)])
        made = botchat.note_for(many, None, NOW)
        self.assertLessEqual(len(made["t"]), 80)
        self.assertLessEqual(len(made["b"]), core.BODY_LIMIT)

    def test_the_switch(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(botchat.on(Path(d)))
            (Path(d) / ".env").write_text("REDDE_ARRIVAL_BOTCHAT=off\n")
            self.assertFalse(botchat.on(Path(d)))

    def test_the_worker_deadline_covers_every_wait(self):
        self.assertGreaterEqual(botchat.WORKER_S, botchat.HANDOFF_WAIT + botchat.BUSY_WAIT + botchat.TURN_WAIT
                                + botchat.RESCUE_S)
        self.assertGreaterEqual(botchat.MARK_S, 600, "a late answer, up to 10 minutes on, is still his")


class FindingTheChat(unittest.TestCase):
    def test_the_bot_chat_not_archived_at_its_latest_part(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertIsNone(botchat.find_chat(root))
            bot_chat(root, [("old", "Bot Chat", 1, None), ("other", "Groceries", 0, None), ("bc1", "Bot Chat", 0, None),
                            ("bc2", None, 0, "bc1")])
            self.assertEqual(botchat.find_chat(root), "bc1")
            con = sqlite3.connect(root / "profiles" / "mr-frog" / "state.db")
            con.execute("UPDATE sessions SET end_reason = 'compression' WHERE id = 'bc1'")
            con.commit()
            con.close()
            self.assertEqual(botchat.find_chat(root), "bc2", "compressed: the part it goes on in")


class InTheDashboard(Base):
    def setUp(self):
        super().setUp()
        bot_chat(self.root)
        self.dashboard()

    def test_the_push_goes_first_then_one_hidden_prompt_and_nothing_after(self):
        self.defer = True
        self.assertTrue(self.arrive())
        self.assertEqual(self.returned["events"], ["push"], "arrive() had sent the push, and submitted nothing")
        self.assertEqual(len(self.workers), 1, "one worker an arrival")
        self.assertNotEqual(self.workers[0].name, LOOP)
        submits = self.submits()
        self.assertEqual(len(submits), 1, "one prompt an arrival, not one a parcel")
        self.assertEqual(submits[0]["display_kind"], "hidden")
        self.assertEqual(submits[0]["text"], botchat.prompt_for(errand(parcel_item(**ALZA), parcel_item(**FOX)), NOW))
        resume = next(p for n, p, _ in self.server.calls if n == "session.resume")
        self.assertEqual((resume["session_id"], resume["profile"]), (CHAT, "mr-frog"))
        self.assertEqual([k for k, _ in self.events], ["push", "submit", "reply"], "nothing sent when his turn ends")
        self.one_push_first()
        made = self.pushed[0]
        self.assertEqual({k: made[k] for k in ("k", "p", "d", "t", "b", "l")},
                         {"k": "routine", "p": "mr-frog", "d": "Mr. Frog", "t": "📦 2 parcels waiting at Tesco",
                          "b": "Alza locker: 795 591\nFOXPOST: 222581511", "l": "now"})
        for absent in ("x", "i", "o", "s", "z"):
            self.assertNotIn(absent, made)
        self.assertEqual(self.cards(), "posted")
        loud = [r for r in self.traced() if r.get("route") == "loud"]
        self.assertEqual(len(loud), 1)
        self.assertTrue(set(self.waits) <= {"redde-push-arrival-cards"}, self.waits)

    def test_a_turn_that_never_ends_arrive_has_returned_with_the_push(self):
        self.turn = "hangs"
        self.defer = True
        self.replies_pushed()
        self.assertTrue(self.arrive())
        self.assertEqual((self.returned["went"], self.returned["pushed"], self.returned["clock"]), (True, 1, 0))
        self.one_push_first()
        self.assertIn("hadn't answered", self.cards())
        self.assertLessEqual(self.clock[0] - START, botchat.WORKER_S + botchat.POLL, "the worker's hard deadline")
        # His answer, late (9 minutes after the prompt): not pushed, once; a later reply is.
        self.clock[0] = START + 540
        plugin._on_reply(session_id=CHAT, platform="desktop", turn_id="t-hidden", assistant_response="Here you go.")
        self.assertEqual(self.reply_pushes, [], "his late answer to the hidden prompt: no reply notification")
        plugin._on_reply(session_id=CHAT, platform="desktop", turn_id="t2", assistant_response="Ticked off the Alza one.")
        self.assertEqual(self.reply_pushes, [("reply", "Ticked off the Alza one.")], "one reply only: the next pushes")
        self.assertEqual(len(self.pushed), 1)

    def test_the_reply_mark_is_there_before_the_submit(self):
        self.assertTrue(self.arrive())
        self.assertEqual(self.marked_at_submit, "waiting", "marked before the prompt goes in")

    def test_his_answer_is_not_pushed_as_a_reply_but_his_next_one_is(self):
        self.replies_pushed()
        self.assertTrue(self.arrive())
        self.assertEqual(self.reply_pushes, [], "the answer to the hidden prompt: no reply notification")
        plugin._on_reply(session_id=CHAT, platform="desktop", turn_id="t2", assistant_response="Ticked off the Alza one.")
        self.assertEqual(self.reply_pushes, [("reply", "Ticked off the Alza one.")], "a later reply pushes as ever")
        self.assertEqual(len(self.pushed), 1)

    def test_a_failed_turn_no_failure_note_no_second_push(self):
        self.turn = "fails"
        self.replies_pushed()
        self.assertTrue(self.arrive())
        self.assertEqual(self.reply_pushes, [], "no 'the turn ended with an error' for his hidden turn")
        self.one_push_first()
        self.assertEqual(self.pushed[0]["p"], "mr-frog")
        self.assertIn("turn failed", self.cards())

    def test_a_busy_chat_no_wait_in_arrive_and_no_prompt(self):
        self.server._sessions["live"] = {"session_key": CHAT, "running": True, "seen": True}
        self.defer = True
        self.assertTrue(self.arrive())
        self.assertEqual(self.returned["events"], ["push"])
        self.assertEqual(self.submits(), [], "never into a running turn: he would hear it twice")
        self.one_push_first()
        self.assertIn("busy", self.cards())
        self.assertIn("redde-push-arrival-cards", self.waits, "the busy wait is the worker's")

    def test_a_busy_chat_past_any_wait_the_hard_deadline_holds(self):
        self.server._sessions["live"] = {"session_key": CHAT, "running": True, "seen": True}
        with mock.patch.object(botchat, "BUSY_WAIT", 10 ** 6), mock.patch.object(botchat, "TURN_WAIT", 10 ** 6):
            self.assertTrue(self.arrive())
        self.assertLessEqual(self.clock[0] - START, botchat.WORKER_S + botchat.POLL)
        self.one_push_first()
        self.assertIn("busy", self.cards())

    def test_a_prompt_hermes_refuses(self):
        self.server.refuse.add("prompt.submit")
        self.assertTrue(self.arrive())
        self.one_push_first()
        self.assertIn("couldn't go into", self.cards())
        self.assertEqual(botchat.mark_of(self.root, CHAT), "", "no mark left behind")
        line = trace.said([r for r in self.traced() if r.get("route") == "cards"][0])
        self.assertIn("(cards: none: the prompt couldn't go into Mr. Frog's chat", line, "/redde-push why says it")

    def test_more_than_four_parcels_two_card_calls(self):
        five = errand(*[parcel_item(**{**ALZA, "code": f"79559{n}", "code_display": f"795 59{n}"}) for n in range(5)])
        self.assertTrue(self.arrive(five))
        text = self.submits()[0]["text"]
        self.assertEqual(text.count("\n- title "), 5)
        self.assertIn("at most 4 cards per call (a second call for the rest)", text)
        self.assertEqual(len(self.submits()), 1)

    def test_no_phone_nothing_at_all(self):
        self.store.remove("dev")
        self.assertFalse(self.arrive())
        self.assertEqual((self.submits(), self.pushed, self.workers), ([], [], []))
        self.assertEqual(self.traced()[-1]["note"], "no phone to notify")

    def test_mr_frog_muted_on_the_phone_nothing(self):
        self.store.set_mutes(["dev"], {"b:mr-frog": 0})
        self.assertFalse(self.arrive())
        self.assertEqual((self.submits(), self.pushed, self.workers), ([], [], []))

    def test_the_push_did_not_go_no_cards(self):
        def down(device, words, **_):
            self.events.append(("push-failed", words.get("t")))
            raise RuntimeError("relay down")
        with mock.patch.object(core, "push", side_effect=down), mock.patch.object(core.time, "sleep"):
            self.assertFalse(self.arrive(), "as before: False, so the place stays armed")
        self.assertEqual((self.submits(), self.workers), ([], []), "no prompt for a notice that didn't go")
        self.assertIn("didn't go", self.cards())

    def test_a_job_is_done_once(self):
        self.assertTrue(self.arrive())
        self.assertEqual(botchat.drain(self.root, self.store), 0, "nothing left for the watcher")
        self.assertEqual(len(self.submits()), 1)
        self.assertEqual(len(self.pushed), 1)


class NoChat(Base):
    def test_no_bot_chat_the_notice_alone_and_no_worker(self):
        self.dashboard()
        self.assertTrue(self.arrive())
        self.assertEqual((self.submits(), self.workers), ([], []))
        self.assertEqual([n["p"] for n in self.pushed], ["mr-frog"])
        self.assertIn("no Bot Chat", self.cards())

    def test_a_shopping_errand_no_prompt(self):
        bot_chat(self.root)
        self.dashboard()
        milk = {"list": "Groceries", "id": "1", "text": "milk", "kind": "shopping"}
        self.assertTrue(self.arrive(errand(milk, place={"n": "Spar, Érd", "lat": 47.39, "lon": 18.9})))
        self.assertEqual((self.submits(), self.workers), ([], []))
        self.assertEqual([(n["p"], n["t"], n["b"]) for n in self.pushed], [("mr-frog", "🛒 At Spar", "milk")])
        self.assertIn("no parcels", self.cards())


class FromTheGateway(Base):
    """The arrival found by the gateway's loop, which can't put a hidden prompt into a chat."""

    def setUp(self):
        super().setUp()
        bot_chat(self.root)
        self.gateway()

    def dashboard_process(self):
        """The other process's watcher, a moment later: the Dashboard, draining the jobs."""
        if getattr(self, "_in_dashboard", False):
            return
        self._in_dashboard = True
        gateway = sys.modules.pop("gateway.run")
        try:
            if self.server is None:
                self.dashboard()
            botchat.drain(self.root, self.store)
        finally:
            sys.modules["gateway.run"] = gateway
            self._in_dashboard = False

    def test_no_dashboard_alive_the_notice_alone_now_and_no_api_run(self):
        self.assertTrue(self.arrive())
        self.assertEqual([n["p"] for n in self.pushed], ["mr-frog"])
        self.assertEqual(self.asked, [], "never /v1/runs: its input would show in the chat")
        self.assertIn("no Dashboard process", self.cards())
        self.assertEqual((self.clock[0], self.workers, self.waits), (START, [], []), "and no wait anywhere")

    def test_the_dashboard_takes_it_on_after_the_push(self):
        self.on_sleep.append(self.dashboard_process)
        self.beat()
        self.defer = True
        self.assertTrue(self.arrive())
        self.assertEqual(self.returned["events"], ["push"])
        self.assertEqual(self.asked, [])
        self.assertEqual(len(self.submits()), 1)
        self.assertEqual(self.submits()[0]["display_kind"], "hidden")
        self.assertEqual([k for k, _ in self.events], ["push", "submit", "reply"])
        self.one_push_first()
        self.assertEqual(self.cards(), "posted")

    def test_a_dashboard_that_claims_it_then_goes(self):
        self.beat()

        def claims_and_dies():   # (the Dashboard claims the job, then is restarted)
            for key, job in botchat._read(self.root, botchat.JOBS).items():
                if job.get("state") == "queued":
                    botchat._claim(self.root, key, "posting")
        self.on_sleep.append(claims_and_dies)
        self.assertTrue(self.arrive())
        self.one_push_first()
        self.assertIn("didn't finish", self.cards())
        self.assertLessEqual(self.clock[0] - START, botchat.WORKER_S + botchat.POLL, "the worker's hard deadline")
        # The Dashboard, slow rather than gone, finishing its turn after all: nothing more is sent
        # or traced, and no second prompt.
        (key, job), = botchat._read(self.root, botchat.JOBS).items()
        self.assertFalse(botchat._finish(self.root, key, job, ""))
        self.dashboard_process()
        self.assertEqual(self.submits(), [], "never a second prompt")
        self.assertEqual(len(self.pushed), 1, "never twice")
        self.cards()

    def test_a_dashboard_that_never_takes_it_on(self):
        self.beat()
        self.assertTrue(self.arrive())
        self.one_push_first()
        self.assertIn("no Dashboard took", self.cards())
        self.assertLessEqual(self.clock[0] - START, botchat.HANDOFF_WAIT + botchat.POLL)
        self.dashboard_process()
        self.assertEqual(self.submits(), [], "the cards never come late")
        self.assertEqual(len(self.pushed), 1, "never twice")

    def test_a_job_left_behind_by_a_restarted_gateway_is_never_posted_late(self):
        self.beat()
        self.defer = True
        went = places.arrive(self.root, self.store, errand(parcel_item(**ALZA)), None, NOW)
        self.assertTrue(went)
        self.workers.clear()   # (the gateway restarts: its worker is gone with it)
        self.clock[0] += botchat.HANDOFF_WAIT + 5
        self.dashboard_process()
        self.assertEqual(self.submits(), [], "stale: no cards minutes after the notice")
        self.assertIn("no Dashboard took", self.cards())
        self.one_push_first()


class TheVisitStaysAsItWas(Base):
    """The approach notice's visit state, cooldown and triggers are places.visits', untouched: the
    arrival only says whether the notification went."""

    def setUp(self):
        super().setUp()
        bot_chat(self.root)
        self.dashboard()
        self.clock[0] = 1765800300.0   # (the test mails' days: their pickup deadlines still ahead)
        for msg, body in ((ALZA_MSG, ALZA_BODY), (FOXPOST_FWD_MSG, FOXPOST_FWD_BODY)):
            parcels.ingest(self.root, msg, body, now=self.clock[0] - 300, get=_fake_geo)
        (self.root / ".env").write_text("")

    def visit(self, now):
        places.offer(self.root, "ha:device_tracker.life360_z", TESCO["lat"], TESCO["lon"], accuracy_m=10, at=now - 5,
                     speed=0)
        found = places.visits(self.root, now, asker=lambda h: False,
                              notify=lambda e, d, n: places.arrive(self.root, self.store, e, d, n))
        self.assertNotIn(LOOP, self.waits)
        self.run_workers()
        return found

    def test_one_notice_then_the_cooldown(self):
        now = self.clock[0]
        self.assertEqual(self.visit(now), 1)
        visit = places.load(self.root)["visits"]
        (key, kept), = visit.items()
        self.assertFalse(kept["armed"])
        self.assertEqual(kept["noticed"], now)
        self.assertEqual(self.visit(now + 60), 0, "disarmed: none again while there")
        self.assertEqual(len(self.pushed), 1)
        self.assertEqual(len(self.submits()), 1, "one prompt for both parcels")
        self.assertIn("842913", self.pushed[0]["b"])
        self.assertIn("551029", self.pushed[0]["b"])

    def test_nothing_went_nothing_disarmed(self):
        self.store.remove("dev")
        self.assertEqual(self.visit(self.clock[0]), 0)
        kept = next(iter((places.load(self.root).get("visits") or {}).values()), {})
        self.assertNotIn("noticed", kept)


class Off(Base):
    """REDDE_ARRIVAL_BOTCHAT=off: the arrival as it was (the briefing and the quiet check-off cards)."""

    def test_off_is_the_old_arrival(self):
        bot_chat(self.root)
        self.dashboard()
        os.environ["REDDE_ARRIVAL_BOTCHAT"] = "off"
        self.assertTrue(self.arrive())
        self.assertEqual((self.submits(), self.workers), ([], []))
        loud = [n for n in self.pushed if not n.get("z")]
        self.assertEqual([(n["k"], n["x"], n["i"], n["p"], n["t"]) for n in loud],
                         [("routine", "brief", places.ARRIVAL_JOB, "default", "📦 2 parcels waiting at Tesco Budaörs")],
                         "the old title too: the everyday name is the new path's")
        self.assertEqual([(n["k"], n["z"]) for n in self.pushed if n.get("z")], [("ideas", "drawer")])
        self.assertEqual([r for r in self.traced() if r.get("route") == "cards"], [])


if __name__ == "__main__":
    unittest.main()
