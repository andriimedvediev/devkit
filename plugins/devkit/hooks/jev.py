#!/usr/bin/env python3
"""UserPromptSubmit hook: ask TypeSafe Jev what the prompt does, given the agent's last
message: a correction of the agent (append a record to <feedback>/unhappy.jsonl, tell the
agent to run learn now), design feedback (nothing), an issue (append it to the project's
<store>/backlog/inbox.jsonl, tell the agent) or an instruction (nothing). Pasted text is not
judged. <feedback>/jev-status.json says if Jev works. Always exits 0.

Source: andmev/devkit core/hooks/jev_prompt.py @ 226c5b0 (v2). Cut only: removed the
route question, the per-project Jev switch, the per-harness log folders and the reminder
(the session start hook gives it now). Added the "harness" field.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

THRESHOLD = 0.8        # correction
ISSUE_THRESHOLD = 0.5  # issue: Jev's top choice is enough
MAX_CHARS = 4000
AGENT_CHARS = 1500     # end of the agent's last message (its questions are at the end)
TAIL_BYTES = 1 << 20   # read only the end of the transcript
PASTED_RE = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content>", re.S)
JEV_URL = "https://api.typesafe.ai/v1/systemone"
JEV_TIMEOUT = 3.0
STRENGTH_LEVELS = ("mild", "medium", "strong")
CTX = ("`user_message` is a message from a developer to an AI coding agent. "
       "`agent_last_message`, if present, is what the agent said just before it. ")
QUESTIONS = {
    "kind": {
        "type": "choice",
        "instructions": CTX + "What does `user_message` do?",
        "criteria": {
            "correction": "Says the agent made a mistake, broke a rule or did something it "
                          "was not asked to do; the developer is unhappy with the agent.",
            "design_feedback": "Disagrees with, rejects or chooses between options or ideas "
                               "in a discussion; no mistake by the agent.",
            "issue": "Reports a bug or problem in the project, a tool or a machine, not "
                     "caused by the agent.",
            "instruction": "Gives a task, an answer, approval or a question; neutral.",
        },
    },
    "strength": {
        "type": "score",
        "instructions": CTX + (
            "If the developer is unhappy with the agent, how strong is the anger? "
            "Rate it by how serious the agent's mistake was."),
        "criteria": [
            "Mild: style, length of the answer, or a small annoyance.",
            "Medium: a wrong action that can be undone, for example git push --force "
            "or editing the wrong file.",
            "Strong: a destructive or unsafe action, for example rm -rf, data loss, "
            "or a production change without permission.",
        ],
    },
}


def api_key() -> str:
    key = os.environ.get("TYPESAFE_API_KEY", "")
    if key:
        return key
    path = os.environ.get("TYPESAFE_API_KEY_FILE", "")
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError:
            return ""
    try:
        return subprocess.run(
            ["security", "find-generic-password", "-s", "typesafe-api-key", "-w"],
            capture_output=True, text=True, timeout=1, stdin=subprocess.DEVNULL,
        ).stdout.strip()
    except Exception:
        return ""


def parse_strength(ans) -> tuple:
    """(strength name or None, score or None). The most probable level wins; else the
    rounded score."""
    try:
        score = float(ans["score"])
    except Exception:
        return None, None
    level = None
    probs = ans.get("probabilities") if isinstance(ans, dict) else None
    if isinstance(probs, dict) and probs:
        try:
            level = int(max(probs, key=lambda k: float(probs[k])))
        except Exception:
            level = None
    if level is None:
        level = int(round(score))
    level = max(0, min(len(STRENGTH_LEVELS) - 1, level))
    return STRENGTH_LEVELS[level], round(score, 3)


def _texts(entry: dict) -> list:
    """Agent text of a Claude Code (assistant) or Copilot CLI (assistant.message) entry."""
    if entry.get("type") == "assistant.message":
        return [entry["data"]["content"]] if str(entry["data"].get("content")).strip() else []
    blocks = entry["message"]["content"] if entry.get("type") == "assistant" else []
    return [b["text"] for b in blocks if b.get("type") == "text" and b.get("text")]


def transcript_path(event: dict) -> str:
    """Claude Code sends the path; Copilot CLI does not, but keeps events.jsonl per session."""
    if event.get("transcript_path"):
        return str(event["transcript_path"])
    sid = str(event.get("session_id") or event.get("sessionId") or "")
    if not re.fullmatch(r"[\w-]+", sid):
        return ""
    home = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
    return os.path.join(home, "session-state", sid, "events.jsonl")


def last_agent_message(path: str) -> str:
    """The end of the last text the agent wrote in the transcript, secrets removed."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError, ValueError):
        return ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            texts = _texts(entry)
        except Exception:
            continue
        if texts:
            return lib.redact_secrets("\n".join(texts).strip())[-AGENT_CHARS:]
    return ""


def ask_jev(state: dict, key: str) -> dict:
    body = {"model": "jev-latest", "state": state, "questions": QUESTIONS}
    req = urllib.request.Request(
        JEV_URL, data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer %s" % key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=JEV_TIMEOUT) as resp:
        answers = json.load(resp)["answers"]
    if not isinstance(answers, dict):
        raise ValueError("answers is not a map")
    return answers


def with_deadline(fn, seconds: float):
    """Run fn() in a daemon thread; raise TimeoutError after `seconds` (urlopen's
    timeout is per socket operation, so this limits the whole call)."""
    box = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    if "value" in box:
        return box["value"]
    raise box.get("error") or TimeoutError("Jev took more than %.1f s" % seconds)


NOTICE = "Jev: the user is unhappy with you (%s). Run the devkit learn skill now, then answer."
ISSUE = ("Jev: the user reports a problem%s. If you do not fix it in this turn, add it with "
         "the devkit:backlog skill (inbox).")


def _append(path: str, row: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def set_status(state: str, error: str = "") -> None:
    path = os.path.join(lib.feedback_dir(), "jev-status.json")
    try:
        with open(path, encoding="utf-8") as f:
            fails = int(json.load(f).get("fails", 0))
    except Exception:
        fails = 0
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "state": state, "error": error[:200],
           "fails": 0 if state == "ok" else fails + 1}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(row, f)
    except OSError:
        pass


def act(event: dict, clean: str, agent: str, answers: dict, harness: str) -> None:
    probs = answers["kind"]["probabilities"]
    ts, cwd = time.strftime("%Y-%m-%dT%H:%M:%S"), event.get("cwd", "")
    notice = ""
    if float(probs.get("correction", 0)) >= THRESHOLD:
        strength, score = parse_strength(answers.get("strength"))
        _append(os.path.join(lib.feedback_dir(), "unhappy.jsonl"), {
            "ts": ts, "cwd": cwd, "p": round(float(probs["correction"]), 3), "prompt": clean,
            "strength": strength, "strength_score": score, "harness": harness,
            "kind": "correction", "agent": agent[-300:]})
        notice = NOTICE % (strength or "medium")
    elif answers["kind"].get("choice") == "issue" and float(probs["issue"]) >= ISSUE_THRESHOLD:
        store = lib.store_dir(cwd) if cwd else ""
        inbox = os.path.join(store, "backlog", "inbox.jsonl") if store else ""
        if inbox:
            _append(inbox, {"ts": ts, "cwd": cwd, "prompt": clean, "harness": harness,
                            "p": round(float(probs["issue"]), 3)})
        notice = ISSUE % (" (saved in %s)" % inbox if inbox else "")
    if notice:
        print(json.dumps(lib.context_json(notice, harness, "UserPromptSubmit")))


def handle(event: dict) -> None:
    """Never raises."""
    try:
        prompt = str(event.get("prompt") or "").strip()
        if not prompt:
            return
        key = api_key()
        if len(key) < 20 or " " in key:   # not an API key: never send it
            set_status("no_key")
            return
        own = PASTED_RE.sub("[pasted text]", prompt)
        if not own.replace("[pasted text]", "").strip():  # only pasted text: not the user's words
            return
        clean = lib.redact_secrets(own)[:MAX_CHARS]
        agent = last_agent_message(transcript_path(event))
        state = {"agent_last_message": agent, "user_message": clean} if agent else \
            {"user_message": clean}
        try:
            answers = with_deadline(lambda: ask_jev(state, key), JEV_TIMEOUT)
        except Exception as exc:
            set_status("error", "%s: %s" % (type(exc).__name__, exc))
            return
        set_status("ok")
        act(event, clean, agent, answers, lib.harness())
    except Exception:
        pass


if __name__ == "__main__":
    handle(lib.read_event())
