"""Reasoning relay for a local agent: Qwen -> DeepSeek-R1 -> GPT-OSS -> back to Qwen.

Standalone, dependency-light re-implementation (only `requests`) of the escalation chain that runs on the
author's station (see src/orchestrator/escalation_extract.py for the original, French-commented code).

Why a relay and not "just a bigger model"?
  * On a 128 GB unified-memory box only ONE big model fits at a time. The worker model (Qwen, ~63 GB) is
    PAUSED, the senior model is loaded, it thinks, it is unloaded, the worker is restarted.
  * The worker writes the brief itself (problem, indispensable context, what was tried, exact question),
    so the senior model never has to read a 200k-token conversation.
  * The first senior (DeepSeek-R1 70B) must end with "VERDICT: SOLVED" or "VERDICT: NOT SOLVED".
    Not solved / empty / error  ->  the second senior (GPT-OSS 120B) gets the brief PLUS the failed attempt
    ("do not copy it") inside the SAME pause (restarting the worker between them fragments memory).
  * The answer is injected back into the worker's context as a system note; the worker resumes the job.
  * A lock guarantees one pause at a time; the worker is ALWAYS restarted (finally:), even on error.

Configuration (environment variables):
  RELAY_WORKER_URL       OpenAI-compatible chat endpoint of the worker   (default http://127.0.0.1:8731/v1/chat/completions)
  RELAY_WORKER_MODEL     worker model name                               (default qwen)
  RELAY_WORKER_STOP      shell command that stops the worker server      (default: none = do not pause it)
  RELAY_WORKER_START     shell command that starts it again              (default: none)
  RELAY_OLLAMA           Ollama base URL                                 (default http://127.0.0.1:11434)
  RELAY_SENIOR_1         first senior model                              (default deepseek-r1:70b)
  RELAY_SENIOR_2         second senior model                             (default gpt-oss:120b)
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time

import requests

WORKER_URL = os.environ.get("RELAY_WORKER_URL", "http://127.0.0.1:8731/v1/chat/completions")
WORKER_MODEL = os.environ.get("RELAY_WORKER_MODEL", "qwen")
WORKER_STOP = os.environ.get("RELAY_WORKER_STOP", "")
WORKER_START = os.environ.get("RELAY_WORKER_START", "")
OLLAMA = os.environ.get("RELAY_OLLAMA", "http://127.0.0.1:11434")
SENIOR_1 = os.environ.get("RELAY_SENIOR_1", "deepseek-r1:70b")
SENIOR_2 = os.environ.get("RELAY_SENIOR_2", "gpt-oss:120b")

BRIEF_INSTRUCTION = (
    "Prepare a brief for a stronger reasoning model that will solve ONE precise problem for you and hand the "
    "solution back before you resume. Write exactly what it needs and nothing more:\n"
    "1. The exact problem to solve.\n2. The strictly indispensable technical context (not the whole history).\n"
    "3. What has already been tried or ruled out.\n4. The precise question it must answer.\n"
    "Answer ONLY with the brief.")

SENIOR_1_SYSTEM = (
    "You are a deep-reasoning model called in as reinforcement by a local orchestrator. Another model judged this "
    "task too hard. Analyse the problem in depth and produce a concrete, actionable solution (not just leads): "
    "your answer is handed back verbatim to that lighter model, which will finish the job.\n"
    "You MUST end with a last line on its own: 'VERDICT: SOLVED' if you have a reliable solution, or "
    "'VERDICT: NOT SOLVED' if you did not find one (another model will then take over).")

SENIOR_2_SYSTEM = (
    "You are a reasoning model called as LAST RESORT by a local orchestrator. A first model got stuck, then a second "
    "one did not find a reliable solution. Analyse the problem afresh, do not blindly reuse the discarded leads, and "
    "produce a structured, actionable solution. Your answer goes back to the first model, which finishes the job. "
    "If unsure, say precisely what remains uncertain and how to verify it.")

VERDICT_RE = re.compile(r"^\W*VERDICT\s*:\s*(NOT\s+SOLVED|SOLVED|NON\s+R[ÉE]SOLU|R[ÉE]SOLU)\W*$", re.I | re.M)
_PAUSE_LOCK = threading.Lock()   # two escalations at the same time = two big models in RAM = crash


def _sh(cmd: str) -> None:
    if cmd:
        subprocess.run(cmd, shell=True, check=True, timeout=600)


def _worker_up(timeout_s: int = 900) -> bool:
    base = WORKER_URL.split("/v1/")[0]
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        try:
            if requests.get(base + "/v1/models", timeout=3).status_code == 200:
                return True
        except requests.RequestException:
            pass
        time.sleep(2)
    return False


def _ollama_unload_all() -> None:
    try:
        loaded = requests.get(f"{OLLAMA}/api/ps", timeout=5).json().get("models", [])
    except requests.RequestException:
        return
    for m in loaded:
        requests.post(f"{OLLAMA}/api/generate", json={"model": m.get("name"), "keep_alive": 0}, timeout=60)


def _ollama_chat(model: str, system: str, content: str, max_tokens: int, think=None) -> str:
    payload = {"model": model, "stream": False, "options": {"num_ctx": 65536, "num_predict": max_tokens},
               "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
    if think:
        payload["think"] = think          # gpt-oss native reasoning level: low / medium / high
    r = requests.post(f"{OLLAMA}/api/chat", json=payload, timeout=3600)   # NATIVE api: /v1 ignores num_ctx
    r.raise_for_status()
    msg = r.json().get("message") or {}
    return (msg.get("content") or "").strip() or (msg.get("thinking") or "").strip()


def failed(answer: str) -> bool:
    """A senior answer counts as a failure if it is (almost) empty or its LAST verdict is 'not solved'."""
    if len((answer or "").strip()) < 200:
        return True
    verdicts = VERDICT_RE.findall(answer)
    return bool(verdicts) and verdicts[-1].upper().startswith(("NOT", "NON"))


def strip_verdict(answer: str) -> str:
    return VERDICT_RE.sub("", answer or "").strip()


def worker_brief(messages: list[dict]) -> str:
    """The worker summarises its own problem for the senior (falls back to the raw tail of the history)."""
    try:
        r = requests.post(WORKER_URL, json={"model": WORKER_MODEL, "max_tokens": 4096,
                                            "messages": messages + [{"role": "user", "content": BRIEF_INSTRUCTION}]},
                          timeout=900)
        r.raise_for_status()
        brief = r.json()["choices"][0]["message"]["content"].strip()
        if brief:
            return brief
    except (requests.RequestException, KeyError, IndexError, ValueError):
        pass
    tail = [m for m in messages if isinstance(m.get("content"), str)][-24:]
    return "\n\n".join(f"[{m['role']}] {m['content'][:6000]}" for m in tail)


def think_harder(brief: str, max_tokens: int = 16384, direct_to_second: bool = False) -> tuple[str, str]:
    """Pause the worker, ask senior 1, relay to senior 2 if needed, ALWAYS restart the worker.
    Returns (analysis, source) where source is SENIOR_1 or SENIOR_2."""
    with _PAUSE_LOCK:
        _sh(WORKER_STOP)
        try:
            first = ""
            if not direct_to_second:
                _ollama_unload_all()
                try:
                    first = _ollama_chat(SENIOR_1, SENIOR_1_SYSTEM, brief, max_tokens)
                except requests.RequestException as e:
                    first = f"(error: {e})"
                finally:
                    _ollama_unload_all()
                if not failed(first):
                    return strip_verdict(first), SENIOR_1
            content = brief
            if first.strip() and not first.startswith("(error"):
                content += ("\n\n---\nPrevious attempt by another model (judged insufficient, do NOT copy it):\n"
                            + strip_verdict(first)[:30_000])
            try:
                second = _ollama_chat(SENIOR_2, SENIOR_2_SYSTEM, content, max(max_tokens, 16384), think="high")
            finally:
                _ollama_unload_all()
            if second.strip():
                return second, SENIOR_2
            return strip_verdict(first), SENIOR_1           # nothing better: hand back the first attempt anyway
        finally:
            _sh(WORKER_START)
            _worker_up()


def inject(messages: list[dict], analysis: str, source: str) -> list[dict]:
    """Hand the senior's reasoning back to the worker, which resumes the work in its own words."""
    return messages + [{"role": "system", "content": (
        f"A stronger reasoning model ({source}) analysed this problem for you. Check it against the facts, then "
        f"apply it and continue the work:\n\n{analysis}")}]


def escalate(messages: list[dict], max_tokens: int = 16384) -> list[dict]:
    """Full loop used by an agent runner: brief -> senior 1 -> (senior 2) -> messages for the worker."""
    analysis, source = think_harder(worker_brief(messages), max_tokens)
    return inject(messages, analysis, source)


if __name__ == "__main__":
    import json
    import sys
    brief = sys.stdin.read()
    if len(brief) < 50:
        sys.exit("usage: echo 'a detailed problem brief' | python relay.py")
    print(json.dumps(dict(zip(("analysis", "source"), think_harder(brief))), ensure_ascii=False, indent=1))
