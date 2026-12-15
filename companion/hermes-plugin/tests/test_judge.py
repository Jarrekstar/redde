"""python3 scripts/fork-tests.py -p 'test_judge.py'

The judge (fork, redde-push/judge.py + redact.py): a model's second look before an agent's unasked
idea rings; it only ever makes a card quieter, sees only redacted text, and fails open."""
import importlib
import json
import threading
import time
import unittest
from unittest import mock

from test_gate import Base, gate, trace

judge = importlib.import_module("redde_push.judge")
redact = importlib.import_module("redde_push.redact")


def model(rows, seen=None, wait=0.0):
    def call(**kw):
        if seen is not None:
            seen.append(kw)
        if wait:
            time.sleep(wait)
        return rows if isinstance(rows, str) else json.dumps(rows)
    return call


STRONG = {"id": 1, "fit": 2, "delta": 2, "action": 2, "timing": 2, "evidence_ids": ["e1"], "reason": "x"}
WEAK = {"id": 1, "fit": 0, "delta": 1, "action": 1, "timing": 0, "evidence_ids": [], "reason": "generic"}


class Judged(Base):
    def offer_with(self, call, title="Book the vet", why="His jab is due Friday", **kw):
        with mock.patch.object(judge, "ask", wraps=lambda home, made, budget, now=None: judge_ask(home, made, budget, now, call)):
            return self_offer(self, title, why, **kw)

    def test_a_weak_idea_goes_quiet_a_strong_one_rings(self):
        self.offer_with(model([WEAK]))
        self.assertEqual(self.sent()["z"], "drawer")
        self.assertEqual(trace.read(self.main)[-1]["code"], "judged")
        self.offer_with(model([STRONG]), title="Renew the car insurance")
        self.assertNotIn("z", self.sent())
        self.assertEqual(trace.read(self.main)[-1]["code"], "loud")

    def test_fails_open_on_a_bad_answer_or_no_model(self):
        self.offer_with(model("I think these are fine"))
        self.assertNotIn("z", self.sent())
        self.offer_with(None, title="Water the plants")   # (no Hermes helper here)
        self.assertNotIn("z", self.sent())

    def test_too_slow_and_the_card_rings_on_the_gates_word(self):
        with mock.patch.object(judge, "WAIT_S", 0.3):
            self.offer_with(model([WEAK], wait=1.0))
        self.assertNotIn("z", self.sent())
        self.assertEqual(trace.read(self.main)[-1]["code"], "fail_open")
        time.sleep(1.0)
        self.assertEqual(trace.read(self.main)[-1]["code"], "fail_open", "a late verdict is dropped")

    def test_redde_own_cards_and_turned_off_are_never_judged(self):
        seen = []
        gate.set_enabled(self.main, True)
        judge.set_enabled(self.main, False)
        self.offer_with(model([WEAK], seen))
        self.assertEqual(seen, [])
        self.assertIn("judge off", gate.slash(self.main, []))
        judge.set_enabled(self.main, True)
        self.assertFalse(judge.applies(self.main, "redde", ["usual"]))
        self.assertFalse(judge.applies(self.main, "quiet", []))

    def test_the_model_sees_redacted_text(self):
        seen = []
        self.offer_with(model([STRONG], seen), title="Pay the bill", why="IBAN HU42117730161111101800000000, 25 000 Ft due")
        sent = seen[0]["messages"][1]["content"]
        self.assertNotIn("117730161111101800000000", sent)
        self.assertNotIn("25 000 Ft", sent)
        self.assertEqual(seen[0]["task"], "redde_judge")

    def test_the_budget_leaves_room_for_hidden_reasoning(self):
        seen = []
        self.offer_with(model([STRONG], seen))
        self.assertEqual(judge.REASONING_TOKEN_ALLOWANCE, 1500)
        self.assertEqual(seen[0]["max_tokens"], 120 * 1 + 60 + judge.REASONING_TOKEN_ALLOWANCE)


def judge_ask(home, made, budget, now, call):
    return ORIGINAL_ASK(home, made, budget, now, call=call)


ORIGINAL_ASK = judge.ask


def self_offer(test, title, why, **kw):
    from test_gate import ideas
    return ideas.offer(test.store, test.main, kw.pop("profile", "default"), "Sol",
                       [{"title": title, "why": why, "request": f"Do {title}"}], **kw)


class Routing(unittest.TestCase):
    def test_uncited_facts_cap_fit_and_timing(self):
        rings, scores = judge.route({**STRONG, "evidence_ids": []}, {"e1"}, 5)
        self.assertTrue(scores["capped"])
        self.assertEqual((scores["fit"], scores["timing"]), (1, 1))
        self.assertTrue(rings, "loose tier: 6 with fit 1 still rings")
        self.assertFalse(judge.route({**STRONG, "evidence_ids": []}, {"e1"}, 2)[0], "strict tier needs fit 2")

    def test_no_concrete_step_never_rings(self):
        self.assertFalse(judge.route({**STRONG, "action": 1}, {"e1"}, 8)[0])


class Redaction(unittest.TestCase):
    def test_codes_money_accounts_health(self):
        text, mapping = redact.Redactor().redact(
            "Locker code: 483920, pay 12 500 Ft from 11773016-11111018, blood pressure 140/90 mmHg")
        for secret in ("483920", "12 500 Ft", "11773016-11111018", "140/90"):
            self.assertNotIn(secret, text)
        self.assertEqual(redact.Redactor().restore(text, mapping).count("483920"), 1)


if __name__ == "__main__":
    unittest.main()
