import io
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from tests import helpers
from tests.helpers import tempdir

import jev

STRENGTH = {"score": 1.2, "probabilities": {"0": 0.1, "1": 0.8, "2": 0.1}}


def kind(name, p=0.9):
    probs = {k: 0.0 for k in ("correction", "design_feedback", "issue", "instruction")}
    probs[name] = p
    return {"kind": {"choice": name, "probabilities": probs}, "strength": STRENGTH}


UNHAPPY = kind("correction")


class JevTest(unittest.TestCase):
    def setUp(self):
        self.fb = tempdir(self)
        env = {k: v for k, v in os.environ.items() if k != "COPILOT_CLI"}
        env["DEVKIT_FEEDBACK_DIR"] = self.fb
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        k = mock.patch.object(jev, "api_key", return_value="k" * 30)
        k.start()
        self.addCleanup(k.stop)
        o = mock.patch("sys.stdout", io.StringIO())
        o.start()
        self.addCleanup(o.stop)

    def records(self):
        path = os.path.join(self.fb, "unhappy.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(l) for l in f]

    def test_unhappy_writes_record(self):
        with mock.patch.object(jev, "ask_jev", return_value=UNHAPPY):
            jev.handle({"prompt": "wrong again", "cwd": "/x"})
        [r] = self.records()
        self.assertEqual(set(r), {"ts", "cwd", "p", "prompt", "strength", "strength_score",
                                  "harness", "kind", "agent"})
        self.assertEqual((r["strength"], r["p"], r["harness"], r["cwd"]),
                         ("medium", 0.9, "claude", "/x"))

    def test_happy_writes_nothing(self):
        with mock.patch.object(jev, "ask_jev", return_value=kind("correction", 0.5)):
            jev.handle({"prompt": "thanks", "cwd": "/x"})
        self.assertEqual(self.records(), [])

    def test_prompt_redacted(self):
        with mock.patch.object(jev, "ask_jev", return_value=UNHAPPY) as ask:
            jev.handle({"prompt": "password=hunter2 why", "cwd": "/x"})
        self.assertNotIn("hunter2", json.dumps(ask.call_args[0][0]))
        self.assertNotIn("hunter2", self.records()[0]["prompt"])

    def test_no_key_no_request(self):
        with mock.patch.object(jev, "api_key", return_value=""), \
                mock.patch.object(jev, "ask_jev") as ask:
            jev.handle({"prompt": "wrong", "cwd": "/x"})
        ask.assert_not_called()

    def test_timeout_writes_nothing(self):
        def slow(*_):
            time.sleep(5)
            return UNHAPPY
        with mock.patch.object(jev, "ask_jev", side_effect=slow):
            t = time.time()
            jev.handle({"prompt": "wrong", "cwd": "/x"})
            self.assertLess(time.time() - t, 3.5)
        self.assertEqual(self.records(), [])

    def test_copilot_harness_field(self):
        with mock.patch.dict(os.environ, {"COPILOT_CLI": "1"}), \
                mock.patch.object(jev, "ask_jev", return_value=UNHAPPY):
            jev.handle({"prompt": "wrong", "cwd": "/x"})
        self.assertEqual(self.records()[0]["harness"], "copilot")

    def run_handle(self, answers, copilot=False):
        env = {"COPILOT_CLI": "1"} if copilot else {}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(jev, "ask_jev", return_value=answers), \
                mock.patch("sys.stdout", out):
            jev.handle({"prompt": "wrong again", "cwd": "/x"})
        return out.getvalue()

    def test_unhappy_tells_agent_now(self):
        out = json.loads(self.run_handle(UNHAPPY))
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "UserPromptSubmit")
        self.assertIn("learn", hso["additionalContext"])
        self.assertIn("medium", hso["additionalContext"])
        self.assertNotIn("additionalContext", out)

    def test_happy_prints_nothing(self):
        self.assertEqual(self.run_handle(kind("instruction")), "")

    def test_copilot_tells_agent_now(self):
        # Copilot CLI 1.0.128 adds the flat additionalContext of this hook to the prompt.
        out = json.loads(self.run_handle(UNHAPPY, copilot=True))
        self.assertIn("learn", out["additionalContext"])
        self.assertEqual(len(self.records()), 1)

    def copilot_events(self, sid, *texts):
        folder = os.path.join(self.fb, "session-state", sid)
        os.makedirs(folder)
        with open(os.path.join(folder, "events.jsonl"), "w") as f:
            for t in texts:
                f.write(json.dumps({"type": "assistant.message", "data": {"content": t}}) + "\n")
                f.write(json.dumps({"type": "assistant.message", "data": {
                    "content": "", "toolRequests": [{"name": "bash"}]}}) + "\n")

    def test_copilot_state_from_session_events(self):
        self.copilot_events("abc-123", "old", "Option A or B? I recommend A.")
        with mock.patch.dict(os.environ, {"COPILOT_HOME": self.fb}), \
                mock.patch.object(jev, "ask_jev", return_value=kind("design_feedback")) as ask:
            jev.handle({"prompt": "no, B", "cwd": "/x", "session_id": "abc-123"})
        self.assertEqual(ask.call_args[0][0]["agent_last_message"], "Option A or B? I recommend A.")

    def test_session_id_cannot_leave_session_state(self):
        with mock.patch.dict(os.environ, {"COPILOT_HOME": self.fb}):
            self.assertEqual(jev.transcript_path({"session_id": "../../etc"}), "")

    # ---- context, kinds, inbox, status (2026-12-18) ----

    def transcript(self, *texts):
        path = os.path.join(self.fb, "t.jsonl")
        with open(path, "w") as f:
            for t in texts:
                f.write(json.dumps({"type": "user", "message": {"content": "q"}}) + "\n")
                f.write(json.dumps({"type": "assistant", "message": {"content": [
                    {"type": "thinking", "thinking": "hidden"},
                    {"type": "text", "text": t}]}}) + "\n")
                f.write(json.dumps({"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "name": "Bash"}]}}) + "\n")
        return path

    def test_state_has_last_agent_message(self):
        path = self.transcript("old answer", "Option A or B? I recommend A.")
        with mock.patch.object(jev, "ask_jev", return_value=kind("design_feedback")) as ask:
            jev.handle({"prompt": "no, B", "cwd": "/x", "transcript_path": path})
        self.assertEqual(ask.call_args[0][0], {"agent_last_message": "Option A or B? I recommend A.",
                                               "user_message": "no, B"})

    def test_state_without_transcript(self):
        with mock.patch.object(jev, "ask_jev", return_value=kind("instruction")) as ask:
            jev.handle({"prompt": "go", "cwd": "/x", "transcript_path": "/nope.jsonl"})
        self.assertEqual(ask.call_args[0][0], {"user_message": "go"})

    def test_last_agent_message_is_cut_and_redacted(self):
        path = self.transcript("start " * 100 + "middle " * 400 + "Which one?")
        msg = jev.last_agent_message(path)
        self.assertLessEqual(len(msg), jev.AGENT_CHARS)
        self.assertTrue(msg.endswith("Which one?"))
        self.assertNotIn("start", msg)
        self.assertNotIn("hunter2", jev.last_agent_message(self.transcript("password=hunter2 ok")))

    def test_design_feedback_writes_nothing(self):
        self.assertEqual(self.run_handle(kind("design_feedback")), "")
        self.assertEqual(self.records(), [])

    def test_correction_record_has_kind_and_agent(self):
        path = self.transcript("I pushed to main.")
        with mock.patch.object(jev, "ask_jev", return_value=UNHAPPY):
            jev.handle({"prompt": "I did not ask to push!", "cwd": "/x", "transcript_path": path})
        r = self.records()[0]
        self.assertEqual((r["kind"], r["agent"]), ("correction", "I pushed to main."))

    def test_pasted_content_is_not_judged(self):
        prompt = '<pasted_content id="a1">Codex: FAILED, wrong again</pasted_content>'
        with mock.patch.object(jev, "ask_jev") as ask:
            jev.handle({"prompt": prompt, "cwd": "/x"})
        ask.assert_not_called()
        with mock.patch.object(jev, "ask_jev", return_value=kind("instruction")) as ask:
            jev.handle({"prompt": "look at this: " + prompt, "cwd": "/x"})
        self.assertEqual(ask.call_args[0][0]["user_message"], "look at this: [pasted text]")

    def test_issue_goes_to_inbox_and_tells_agent(self):
        store = os.path.join(self.fb, "store")
        with mock.patch.object(jev.lib, "store_dir", return_value=store):
            out = self.run_handle(kind("issue", 0.7))
        inbox = os.path.join(store, "backlog", "inbox.jsonl")
        with open(inbox) as f:
            [r] = [json.loads(l) for l in f]
        self.assertEqual((r["prompt"], r["cwd"]), ("wrong again", "/x"))
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("devkit:backlog", ctx)
        self.assertIn(inbox, ctx)
        self.assertEqual(self.records(), [])

    def test_issue_without_store_still_tells_agent(self):
        with mock.patch.object(jev.lib, "store_dir", return_value=""):
            out = self.run_handle(kind("issue"))
        self.assertIn("devkit:backlog", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def status(self):
        with open(os.path.join(self.fb, "jev-status.json")) as f:
            return json.load(f)

    def test_status_ok_resets_fails(self):
        with mock.patch.object(jev, "ask_jev", side_effect=RuntimeError("down")):
            jev.handle({"prompt": "a", "cwd": "/x"})
            jev.handle({"prompt": "b", "cwd": "/x"})
        self.assertEqual((self.status()["state"], self.status()["fails"]), ("error", 2))
        with mock.patch.object(jev, "ask_jev", return_value=kind("instruction")):
            jev.handle({"prompt": "c", "cwd": "/x"})
        self.assertEqual((self.status()["state"], self.status()["fails"]), ("ok", 0))

    def test_status_no_key(self):
        with mock.patch.object(jev, "api_key", return_value=""):
            jev.handle({"prompt": "a", "cwd": "/x"})
        self.assertEqual(self.status()["state"], "no_key")

    def test_bad_stdin(self):
        env = dict(os.environ, TYPESAFE_API_KEY="")
        p = subprocess.run([sys.executable, os.path.join(helpers.HOOKS, "jev.py")],
                           input="x", capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
