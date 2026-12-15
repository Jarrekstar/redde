"""python3 scripts/fork-tests.py -p 'test_arrival_botchat.py'

The arrival notice in Mr. Frog's Bot Chat (fork, redde-push/botchat.py, 2026-12-15, "push plus
cards"): near a place with parcels waiting, ONE notification (the codes in its words) whose tap opens
Mr. Frog's Bot Chat, where, before it goes, he has posted a line and one Collected / Later card per
parcel, told by a hidden prompt. Hermes's Dashboard session methods are a fake here (`FakeServer`, as
test_work.py has them), the gateway's API too (`fake_ask`, its /v1/runs), the relay is `core.push`.
"""
from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import tempfile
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
    moves on, and a wait is when the scripted turn happens (`self.turn`)."""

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
        self.clock = [1_800_000_000.0]
        for name, value in (("_clock", lambda: self.clock[0]), ("_sleep", self._sleep)):
            patcher = mock.patch.object(botchat, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        main = mock.patch.object(plugin, "_main_home", return_value=self.root)
        main.start()
        self.addCleanup(main.stop)
        self.turn = "answers"   # what Mr. Frog's turn does: answers, fails, hangs
        self.on_sleep = []      # what else happens on a wait (the other process)
        self.server = None

    def _push(self, device, words, **_):
        self.events.append(("push", words.get("t")))
        self.pushed.append(dict(words))
        return {"apns": 200}

    def _sleep(self, seconds):
        self.clock[0] += seconds
        for step in list(self.on_sleep):
            step()
        if self.server is None:
            return
        for sid, record in self.server._sessions.items():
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

    def submits(self):
        return [p for n, p, _ in (self.server.calls if self.server else []) if n == "prompt.submit"]

    def arrive(self, e=None):
        return places.arrive(self.root, self.store, e or errand(parcel_item(**ALZA), parcel_item(**FOX)), None, NOW)

    def traced(self):
        return [r for r in trace.read(self.root) if r.get("code") == "errand"]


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
        many = errand(*[parcel_item(**{**ALZA, "code_display": f"{n}" * 90}) for n in range(5)])
        made = botchat.note_for(many, None, NOW)
        self.assertLessEqual(len(made["t"]), 80)
        self.assertLessEqual(len(made["b"]), core.BODY_LIMIT)

    def test_the_switch(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(botchat.on(Path(d)))
            (Path(d) / ".env").write_text("REDDE_ARRIVAL_BOTCHAT=off\n")
            self.assertFalse(botchat.on(Path(d)))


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

    def test_one_hidden_prompt_then_one_notification(self):
        self.assertTrue(self.arrive())
        submits = self.submits()
        self.assertEqual(len(submits), 1, "one prompt an arrival, not one a parcel")
        self.assertEqual(submits[0]["display_kind"], "hidden")
        self.assertEqual(submits[0]["text"], botchat.prompt_for(errand(parcel_item(**ALZA), parcel_item(**FOX)), NOW))
        resume = next(p for n, p, _ in self.server.calls if n == "session.resume")
        self.assertEqual((resume["session_id"], resume["profile"]), (CHAT, "mr-frog"))
        self.assertEqual([e[0] for e in self.events], ["submit", "reply", "push"], "the notification after his turn")
        self.assertEqual(len(self.pushed), 1)
        made = self.pushed[0]
        self.assertEqual({k: made[k] for k in ("k", "p", "d", "t", "b", "l")},
                         {"k": "routine", "p": "mr-frog", "d": "Mr. Frog", "t": "📦 2 parcels waiting at Tesco",
                          "b": "Alza locker: 795 591\nFOXPOST: 222581511", "l": "now"})
        for absent in ("x", "i", "o", "s", "z"):
            self.assertNotIn(absent, made)
        self.assertEqual(self.traced()[-1]["cards"], "posted")

    def test_his_answer_is_not_pushed_as_a_reply_but_his_next_one_is(self):
        submitted = []
        fake = types.SimpleNamespace(submit=lambda kind, session, platform, **kw: submitted.append((kind, kw.get("body"))) or 1)
        turns = types.SimpleNamespace(ended=lambda s: None, reply_is_of_a_task=lambda s: False)
        waiting = types.SimpleNamespace(forget=lambda s: None)
        with mock.patch.object(plugin, "_state", return_value=(self.store, fake)), \
                mock.patch.object(plugin, "_watchers", return_value=(turns, waiting)):
            self.assertTrue(self.arrive())
            self.assertEqual(submitted, [], "the answer to the hidden prompt: no reply notification")
            plugin._on_reply(session_id=CHAT, platform="desktop", turn_id="t2", assistant_response="Ticked off the Alza one.")
            self.assertEqual(submitted, [("reply", "Ticked off the Alza one.")], "a later reply pushes as ever")
        self.assertEqual(len(self.pushed), 1)

    def test_a_failed_turn_still_sends_the_notice_and_no_failure_note(self):
        self.turn = "fails"
        submitted = []
        fake = types.SimpleNamespace(submit=lambda kind, session, platform, **kw: submitted.append(kind) or 1)
        with mock.patch.object(plugin, "_state", return_value=(self.store, fake)):
            self.assertTrue(self.arrive())
        self.assertEqual(submitted, [], "no 'the turn ended with an error' for his hidden turn")
        self.assertEqual(len(self.pushed), 1)
        self.assertEqual(self.pushed[0]["p"], "mr-frog")
        self.assertIn("turn failed", self.traced()[-1]["cards"])

    def test_a_turn_that_runs_too_long_sends_the_notice_once(self):
        self.turn = "hangs"
        self.assertTrue(self.arrive())
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("hadn't answered", self.traced()[-1]["cards"])
        self.assertGreaterEqual(self.clock[0] - 1_800_000_000.0, botchat.TURN_WAIT)
        # His answer, late: still not pushed as a reply.
        self.assertTrue(botchat.quiet_reply(self.root, CHAT))

    def test_a_busy_chat_is_waited_on_then_left(self):
        self.server._sessions["live"] = {"session_key": CHAT, "running": True, "seen": True}
        self.assertTrue(self.arrive())
        self.assertEqual(self.submits(), [], "never into a running turn: he would hear it twice")
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("busy", self.traced()[-1]["cards"])

    def test_a_prompt_hermes_refuses(self):
        self.server.refuse.add("prompt.submit")
        self.assertTrue(self.arrive())
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("couldn't go into", self.traced()[-1]["cards"])
        self.assertEqual(botchat.mark_of(self.root, CHAT), "", "no mark left behind")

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
        self.assertEqual((self.submits(), self.pushed), ([], []))
        self.assertEqual(self.traced()[-1]["note"], "no phone to notify")

    def test_mr_frog_muted_on_the_phone_nothing(self):
        self.store.set_mutes(["dev"], {"b:mr-frog": 0})
        self.assertFalse(self.arrive())
        self.assertEqual((self.submits(), self.pushed), ([], []))

    def test_a_job_is_done_once(self):
        self.assertTrue(self.arrive())
        self.assertEqual(botchat.drain(self.root, self.store), 0, "nothing left for the watcher")
        self.assertEqual(len(self.pushed), 1)


class NoChat(Base):
    def test_no_bot_chat_the_notice_alone(self):
        self.dashboard()
        self.assertTrue(self.arrive())
        self.assertEqual(self.submits(), [])
        self.assertEqual([n["p"] for n in self.pushed], ["mr-frog"])
        self.assertIn("no Bot Chat", self.traced()[-1]["cards"])

    def test_a_shopping_errand_no_prompt(self):
        bot_chat(self.root)
        self.dashboard()
        milk = {"list": "Groceries", "id": "1", "text": "milk", "kind": "shopping"}
        self.assertTrue(self.arrive(errand(milk, place={"n": "Spar, Érd", "lat": 47.39, "lon": 18.9})))
        self.assertEqual(self.submits(), [])
        self.assertEqual([(n["p"], n["t"], n["b"]) for n in self.pushed], [("mr-frog", "🛒 At Spar", "milk")])


class FromTheGateway(Base):
    """The arrival found by the gateway's loop, which can't put a hidden prompt into a chat."""

    def setUp(self):
        super().setUp()
        bot_chat(self.root)
        self.gateway()

    def test_no_dashboard_alive_the_notice_alone_now_and_no_api_run(self):
        self.assertTrue(self.arrive())
        self.assertEqual([n["p"] for n in self.pushed], ["mr-frog"])
        self.assertEqual(self.asked, [], "never /v1/runs: its input would show in the chat")
        self.assertIn("no Dashboard process", self.traced()[-1]["cards"])
        self.assertEqual(self.clock[0], 1_800_000_000.0, "and no wait")

    def test_the_dashboard_takes_it_on_and_sends_the_one_notice(self):
        self.on_sleep.append(self.dashboard_process)
        with botchat._locked(self.root, botchat.BEAT) as seen:
            seen["at"] = self.clock[0]
        self.assertTrue(self.arrive())
        self.assertEqual(self.asked, [])
        self.assertEqual(len(self.submits()), 1)
        self.assertEqual(self.submits()[0]["display_kind"], "hidden")
        self.assertEqual([e[0] for e in self.events], ["submit", "reply", "push"])
        self.assertEqual(len(self.pushed), 1)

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

    def test_a_dashboard_that_claims_it_then_goes_is_rescued_once(self):
        with botchat._locked(self.root, botchat.BEAT) as seen:
            seen["at"] = self.clock[0]

        def claims_and_dies():   # (the Dashboard claims the job, then is restarted)
            for key, job in botchat._read(self.root, botchat.JOBS).items():
                if job.get("state") == "queued":
                    botchat._claim(self.root, key, "posting")
        self.on_sleep.append(claims_and_dies)
        self.assertTrue(self.arrive())
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("didn't finish", self.traced()[-1]["cards"])
        # The Dashboard, back, finishing the turn it had begun: it sends nothing more.
        (key, job), = botchat._read(self.root, botchat.JOBS).items()
        self.assertEqual(botchat._do(self.root, self.store, key, {**job, "why": "late"}, mine="posting"), 0)
        self.assertEqual(len(self.pushed), 1, "never twice")

    def test_a_dashboard_that_never_takes_it_on(self):
        with botchat._locked(self.root, botchat.BEAT) as seen:
            seen["at"] = self.clock[0]
        self.assertTrue(self.arrive())
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("no Dashboard took", self.traced()[-1]["cards"])
        self.assertEqual(botchat.drain(self.root, self.store), 0)
        self.assertEqual(len(self.pushed), 1, "never twice")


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
        return places.visits(self.root, now, asker=lambda h: False,
                             notify=lambda e, d, n: places.arrive(self.root, self.store, e, d, n))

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
        self.assertEqual(self.submits(), [])
        loud = [n for n in self.pushed if not n.get("z")]
        self.assertEqual([(n["k"], n["x"], n["i"], n["p"], n["t"]) for n in loud],
                         [("routine", "brief", places.ARRIVAL_JOB, "default", "📦 2 parcels waiting at Tesco Budaörs")],
                         "the old title too: the everyday name is the new path's")
        self.assertEqual([(n["k"], n["z"]) for n in self.pushed if n.get("z")], [("ideas", "drawer")])


if __name__ == "__main__":
    unittest.main()
