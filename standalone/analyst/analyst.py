"""The Analyst: an outside reviewer that grades Qwen's work /10 BEFORE it is delivered, and relaunches Qwen if needed.

Generalises the per-domain judges used on the author's station (Gemma 4 judging watch/phone screenshots, the game
"beauty jury", the design review in src/tools/design/revue.py) into one reusable gate:

    work produced by Qwen ──► EVIDENCE (measured, not guessed) ──► JUDGE (a DIFFERENT model) ──► score /10
                                                                                  │
                         score ≥ threshold and no blocking defect ── DELIVER ◄────┤
                         otherwise ── RELAUNCH Qwen with the critique (never the code of the fix) ──► new attempt

Principles (all learned in practice):
  * the one who builds is not the one who grades: the judge is another model (default: Gemma via Ollama);
  * facts first: tests are RUN, pages are RENDERED, images are LOOKED AT; an empty screenshot or failing tests cap
    the score whatever the judge says;
  * stable judge: temperature 0, fixed seed (same evidence -> same grade); several jurors can be averaged;
  * a judge that cannot answer properly REFUSES: unreadable answer -> UNDETERMINED, never "pass";
  * the critique lists defects (what / expected / observed / severity) but never writes the fix: Qwen fixes.

Kinds of work: "image" (file), "website" (URL or local html, rendered with headless Chromium), "code" (folder +
test command), "text" (any document). Only dependency: requests. Chromium is needed for "website".

Environment:
  ANALYST_JUDGE_URL    OpenAI-compatible endpoint of the judge  (default http://127.0.0.1:11434/v1/chat/completions)
  ANALYST_JUDGES       comma-separated judge models              (default gemma4:26b)
  ANALYST_THRESHOLD    minimum score to deliver                  (default 8)
  ANALYST_CHROMIUM     chromium binary                            (default chromium)
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import requests

JUDGE_URL = os.environ.get("ANALYST_JUDGE_URL", "http://127.0.0.1:11434/v1/chat/completions")
JUDGES = [j.strip() for j in os.environ.get("ANALYST_JUDGES", "gemma4:26b").split(",") if j.strip()]
THRESHOLD = float(os.environ.get("ANALYST_THRESHOLD", "8"))
CHROMIUM = os.environ.get("ANALYST_CHROMIUM", "chromium")

JUDGE_SYSTEM = """You are the ANALYST: an independent reviewer. Another AI produced the work below for a user.
Judge ONLY against the user's instructions and the evidence given (measured facts outrank impressions).
Do not rewrite the work and never give the code of a fix: describe what is wrong so that the author can fix it.
Answer with ONE JSON object and nothing else:
{"score": <0-10 number>, "verdict": "DELIVER" | "FIX",
 "defects": [{"what": "...", "expected": "...", "observed": "...", "severity": "blocking" | "major" | "minor"}],
 "summary": "<one sentence>"}
Scale: 10 perfect · 8 deliverable, minor polish only · 6 works but visible gaps · 4 important instruction missed ·
2 wrong deliverable · 0 nothing usable. Any "blocking" defect means verdict FIX."""


@dataclass
class Evidence:
    text: str = ""                                   # facts for the judge (test output, page text, file list…)
    images: list[str] = field(default_factory=list)   # base64 PNG/JPEG
    score_cap: float = 10.0                          # measured facts can cap the grade
    facts: list[str] = field(default_factory=list)   # short list shown in the report


@dataclass
class Review:
    score: float | None
    verdict: str                                     # DELIVER | FIX | UNDETERMINED
    defects: list[dict]
    summary: str
    facts: list[str]
    jurors: list[float | None]

    @property
    def deliver(self) -> bool:
        return self.verdict == "DELIVER"

    def feedback_for_worker(self) -> str:
        """Message given back to Qwen when the work is relaunched."""
        lines = [f"🔎 ANALYST: your work scored {self.score if self.score is not None else '?'}/10 "
                 f"(minimum to deliver: {THRESHOLD:g}). It was NOT delivered. Fix these points, check the result "
                 "yourself, then finish again:"]
        for d in sorted(self.defects, key=lambda d: {"blocking": 0, "major": 1}.get(d.get("severity"), 2)):
            lines.append(f"- [{d.get('severity', '?')}] {d.get('what', '')}: expected {d.get('expected', '?')}, "
                         f"observed {d.get('observed', '?')}")
        if self.facts:
            lines.append("Measured facts: " + "; ".join(self.facts))
        return "\n".join(lines)


# ───────────────────────────── evidence: measured, not guessed ─────────────────────────────

def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode()


def evidence_image(path: str) -> Evidence:
    p = Path(path)
    ev = Evidence(images=[_b64(p)])
    size = p.stat().st_size
    ev.facts.append(f"image {p.name}, {size // 1024} KB")
    if size < 2048:                                       # blank / failed render
        ev.score_cap, ev.facts[-1] = 2, ev.facts[-1] + " (almost empty file: probably a failed render)"
    return ev


def evidence_website(url: str, width: int = 1280, height: int = 900, mobile: bool = True) -> Evidence:
    if "://" not in url:
        url = Path(url).resolve().as_uri()
    ev = Evidence()
    tmp = Path(tempfile.mkdtemp(prefix="analyst-"))
    sizes = [(width, height)] + ([(390, 844)] if mobile else [])
    for w, h in sizes:
        png = tmp / f"shot-{w}.png"
        subprocess.run([CHROMIUM, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--disable-lcd-text",
                        f"--window-size={w},{h}", f"--screenshot={png}", url],
                       capture_output=True, timeout=120)
        if png.exists() and png.stat().st_size > 2048:
            ev.images.append(_b64(png))
            ev.facts.append(f"rendered at {w}×{h}")
        else:
            ev.facts.append(f"render FAILED or blank at {w}×{h}")
            ev.score_cap = min(ev.score_cap, 3)
    dom = subprocess.run([CHROMIUM, "--headless=new", "--disable-gpu", "--dump-dom", url],
                         capture_output=True, text=True, timeout=120).stdout
    text = re.sub(r"\s+", " ", re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", dom, flags=re.S)).strip()
    ev.text = f"Visible text of the page (first 6000 chars):\n{text[:6000]}"
    shutil.rmtree(tmp, ignore_errors=True)
    return ev


def evidence_code(folder: str, test_command: str = "", timeout: int = 900) -> Evidence:
    root = Path(folder)
    ev = Evidence()
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*")
                   if p.is_file() and not any(part.startswith((".git", "node_modules", ".venv", "__pycache__"))
                                              for part in p.relative_to(root).parts))
    ev.text = "Files:\n" + "\n".join(files[:300])
    diff = subprocess.run(["git", "-C", str(root), "diff", "HEAD~1", "--stat"], capture_output=True, text=True).stdout
    if diff:
        ev.text += "\n\nLast change (git diff --stat):\n" + diff[-4000:]
    if test_command:
        r = subprocess.run(test_command, shell=True, cwd=root, capture_output=True, text=True, timeout=timeout)
        out = (r.stdout + r.stderr)[-8000:]
        ev.text += f"\n\nTest command `{test_command}` exit code {r.returncode}:\n{out}"
        ev.facts.append(f"tests exit code {r.returncode}")
        if r.returncode != 0:
            ev.score_cap = 4                                # failing tests: never deliverable
    else:
        ev.facts.append("no test command given")
        ev.score_cap = min(ev.score_cap, 7)
    return ev


def evidence_text(path_or_text: str) -> Evidence:
    p = Path(path_or_text)
    body = p.read_text(errors="replace") if len(path_or_text) < 4096 and p.exists() else path_or_text
    return Evidence(text=body[:30_000], facts=[f"{len(body)} characters"])


# ───────────────────────────── judging ─────────────────────────────

def _ask_judge(model: str, instructions: str, ev: Evidence) -> dict | None:
    content: list[dict] = [{"type": "text", "text": f"USER INSTRUCTIONS:\n{instructions}\n\nEVIDENCE:\n{ev.text}\n\n"
                                                    f"MEASURED FACTS: {'; '.join(ev.facts) or 'none'}"}]
    content += [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b}"}} for b in ev.images[:4]]
    try:
        r = requests.post(JUDGE_URL, timeout=900, json={
            "model": model, "temperature": 0, "seed": 42, "max_tokens": 2000,
            "messages": [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": content}]})
        r.raise_for_status()
        return parse_judgement(r.json()["choices"][0]["message"]["content"])
    except (requests.RequestException, KeyError, IndexError, ValueError):
        return None


def parse_judgement(answer: str) -> dict | None:
    """Strict: a JSON object with a numeric score in [0, 10] and a known verdict, otherwise None (= undetermined)."""
    answer = re.sub(r"<think>.*?</think>", "", answer or "", flags=re.S)
    m = re.search(r"\{.*\}", answer, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        score = float(d["score"])
    except (ValueError, KeyError, TypeError):
        return None
    if not 0 <= score <= 10 or d.get("verdict") not in ("DELIVER", "FIX"):
        return None
    d["score"] = score
    d["defects"] = [x for x in d.get("defects") or [] if isinstance(x, dict)]
    return d


def analyse(instructions: str, ev: Evidence, judges: list[str] | None = None, threshold: float | None = None,
            ask=_ask_judge) -> Review:
    judges, threshold = judges or JUDGES, THRESHOLD if threshold is None else threshold
    answers = [ask(j, instructions, ev) for j in judges]
    valid = [a for a in answers if a]
    if not valid:
        return Review(None, "UNDETERMINED", [], "no judge gave a readable answer: NOT validated", ev.facts,
                      [None] * len(judges))
    score = min(round(sum(a["score"] for a in valid) / len(valid), 1), ev.score_cap)
    defects = [d for a in valid for d in a["defects"]]
    blocking = any(d.get("severity") == "blocking" for d in defects)
    deliver = score >= threshold and not blocking and all(a["verdict"] == "DELIVER" for a in valid)
    return Review(score, "DELIVER" if deliver else "FIX", defects, valid[0].get("summary", ""), ev.facts,
                  [a["score"] if a else None for a in answers])


def review_loop(produce, instructions: str, collect, max_rounds: int = 3, **kw) -> tuple[object, Review]:
    """Gate in front of delivery.
    produce(feedback: str | None) -> work      (calls Qwen; feedback is None on the first round)
    collect(work) -> Evidence                  (e.g. lambda w: evidence_website(w))
    Returns the last work and its review; after max_rounds the work is returned with verdict FIX/UNDETERMINED so the
    caller can escalate (DeepSeek / GPT-OSS) or tell the human honestly instead of pretending it passed."""
    feedback = None
    for _ in range(max_rounds):
        work = produce(feedback)
        rev = analyse(instructions, collect(work), **kw)
        if rev.deliver:
            return work, rev
        feedback = rev.feedback_for_worker() if rev.score is not None else (
            "🔎 ANALYST: the reviewer could not judge your work (unreadable answer). Check the result yourself "
            "(open it, run it) and make sure it is complete, then finish again.")
    return work, rev


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Grade a piece of work /10 against instructions.")
    ap.add_argument("kind", choices=["image", "website", "code", "text"])
    ap.add_argument("target", help="image path, URL/html file, code folder, or text file")
    ap.add_argument("instructions", help="the user's instructions (or @file)")
    ap.add_argument("--tests", default="", help="test command for kind=code")
    a = ap.parse_args()
    instr = Path(a.instructions[1:]).read_text() if a.instructions.startswith("@") else a.instructions
    ev = {"image": evidence_image, "website": evidence_website, "text": evidence_text,
          "code": lambda t: evidence_code(t, a.tests)}[a.kind](a.target)
    rev = analyse(instr, ev)
    print(json.dumps({"score": rev.score, "verdict": rev.verdict, "jurors": rev.jurors, "facts": rev.facts,
                      "defects": rev.defects, "summary": rev.summary}, ensure_ascii=False, indent=1))
    if not rev.deliver:
        print("\n" + rev.feedback_for_worker())
    raise SystemExit(0 if rev.deliver else 1)
