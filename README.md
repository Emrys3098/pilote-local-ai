# Pilote: a local LLM that runs software projects for days, and learns from senior models

**Pilote** ("autopilot" in French) lets a **local** model (Qwen 3.8, on one 128 GB desktop, no cloud) build
large projects **on its own for days**. It works one step at a time and gets a fresh context at every
step. Tests decide whether a step is done, and every success is a git commit. When it gets stuck, it
**hands its reasoning to stronger local models (DeepSeek-R1 70B, then GPT-OSS 120B) and gets the answer back**.

This repository also holds the **teacher → student training system** that made the local model good
enough to work this way, with special attention to **photos and 3D**. There is no fine-tuning and no
weight changes. It is built from graded benches, methods written by teachers, visual judges and
"specialist packs".

> Real numbers from the author's station (AMD Ryzen AI Max+ 395, 128 GB unified memory, Fedora):
>
> | Pilote project | Duration | Commits | Steps done |
> |---|---|---|---|
> | game-data extraction toolkit (guest user) | **12 days** (03→15 Dec 2026) | **707** | 132 / 134 |
> | headless game client re-implementation | **9 days** | **872** | 63 / 63 |
> | animated short film (Blender, 40 s, delivered) | 15 days | 307 | 83 / 84 |
> | Garmin watch app (Monkey C) | 2.5 days | 59 | 42 / 42 |
> | calculator CLI (first run ever) | 16 h 20 | 84 | 80 / 80, 4,760 tests |
>
> Same step (`E106`) replayed while Pilote was being tuned: **126 min → 17 min (×7)**, with zero failed attempts.

---

## Why this exists

Long agent sessions on local models usually fail for one of three reasons:

1. **The context fills up.** Compaction loses details, and the model starts working on a "summary of a summary".
2. **The model gets stuck** on a bug and loops for hours, because nobody stronger is there to help.
3. **Nobody is watching.** A crash, an OOM or a frozen tool at 3 a.m. stops everything until a human wakes up.

Pilote answers each one:

| Problem | Pilote's answer |
|---|---|
| Context fills up | **Fresh context per step**: `OBJECTIVE + PLAN + HANDOFF + one mission`. The previous step writes a handoff ("next step: how-to") with model code, files, lines and traps. |
| Model gets stuck | A **reasoning ladder** (low → medium → max), then **DeepSeek-R1 → GPT-OSS relay**, then **automatic step splitting**, then `[!] blocked`, and the project moves on. |
| Nobody watching | A **watchdog per step** (3 h → phone alert, 6 h → auto-pause), a **chat guardian** that re-sends "Continue" after crashes, a **24/7 monitor** with ntfy push notifications, `systemd` restart-always, git bundles. |
| Model "cheats" (says done, isn't) | `terminer_etape` (finish_step) is **refused** unless the runner itself saw the tests pass after the last write. Visual checks (screenshots + a *different* vision model) are required for UI steps. |

---

## The reasoning relay (Qwen → DeepSeek → GPT-OSS → Qwen)

```
 Qwen (worker, 63 GB) ── stuck? ──► brief: problem / indispensable context / tried / exact question
        ▲                           (chat: Qwen writes it · Pilote: runner builds it from mission + last 24 actions)
        ▲                                   │
        │                          Qwen is PAUSED (only one big model fits in 128 GB)
        │                                   ▼
        │                       DeepSeek-R1 70B  ──►  "VERDICT: SOLVED" ? ──yes──┐
        │                                   │ no / empty / error                  │
        │                                   ▼  (same pause, no restart)           │
        │                       GPT-OSS 120B (think=high) gets brief +            │
        │                       "previous attempt, insufficient, do not copy"     │
        │                                   │                                     │
        └──── Qwen restarted (always, in `finally`) ◄── analysis injected ◄───────┘
              "A stronger model analysed this for you: check it against the facts, apply it, continue."
```

* **Who triggers it?** Qwen can call the `analyse_approfondie` (deep analysis) tool itself, at most 3 times per step.
  The runner also calls it **automatically** when Qwen is already at maximum reasoning and still shows a
  "struggle signal": 3/6/9 failed test runs in a row, 2 visual-check refusals, or 60 % of its turns used without progress.
* **Why a brief:** the senior never reads a 200k-token conversation. It reads one precise problem, with the exact outputs.
* **Why the verdict line:** it is a cheap, reliable way to decide whether the second senior is needed.
* **Why one pause:** restarting the 63 GB worker between the two seniors fragments memory. The worker is
  restarted once, at the end, in a `finally` block, even after an error or a Stop.

➡ Standalone, tested implementation: [`standalone/escalation/relay.py`](standalone/escalation/relay.py).
Original code: [`src/orchestrator/escalation_extract.py`](src/orchestrator/escalation_extract.py).
Walkthrough: [`docs/ESCALATION.md`](docs/ESCALATION.md).

---

## The Analyst: an outside review /10 before delivery

Before work reaches the user, an **independent model** (default Gemma 4, temperature 0, fixed seed) grades it
**/10 against the user's own instructions**. It looks at an image against its prompt, a website rendered on
desktop and phone, code whose tests are actually run, or a document. **Measured facts cap the grade**: failing tests
give at most 4, a blank render at most 2. Below 8, or with any blocking defect, **Qwen is relaunched with the
critique** (what / expected / observed / severity, never the fix). If no judge returns a readable answer, the work
is **not validated**. After 3 rounds, it escalates to DeepSeek → GPT-OSS or reports honestly to the human.

On the station this runs **in production** inside Pilote: the Gemma jury /10 on watch and phone screenshots, the beauty jury /10
for games, the design jury /10, and the chat's **🔎 end check** that relaunches Qwen when it claims success without proof.
The standalone module is the same gate as one generic, reusable file.

➡ [`standalone/analyst/analyst.py`](standalone/analyst/analyst.py) · [`docs/ANALYST.md`](docs/ANALYST.md)

---

## Teacher → student: training a local model without touching its weights

The student is **Qwen**. Teachers are **stronger or different models** (Claude as author of methods and
graders, DeepSeek-R1 and GPT-OSS as senior reasoners, **Gemma 4 as an independent visual judge**) and **measurement**
(compilers, geometry, pixels, test suites hidden from the student).

```
           ┌───────────── bench (hidden tests / measured grader) ─────────────┐
 task ───► │  phase "raw"      : Qwen alone                                    │──► score
           │  phase "method"   : Qwen + a method written by the teacher        │──► score
           │  phase "aided"    : Qwen + method + teacher hints on failures     │──► score
           └──────────────────────────────────────────────────────────────────┘
                    │ every regression is analysed one by one → method vN+1 (never leak the answers)
                    ▼
       methods / specialist packs / skills loaded into Qwen's prompt (cache-stable, at the END of the system block)
```

| Area | What is measured | Example result |
|---|---|---|
| **Faithful copy of an app from screenshots** (photo/vision) | obligations ✔/✘ + pixel diff + side-by-side vision | blind copy **55 % → 89 %** (method v4/v5), aided 99 % |
| **3D modelling** (Blender scripts) | watertightness, BVH ray probes, bone poses, 4 rendered views judged by vision | gear 98 %, M8 nut 99 %, lidded box 97 %, phone stand 98 %, twisted vase 95 % |
| **CAD for 3D printing** (build123d → STEP) | bounding box, volume vs reference, inside/outside probes, radii, tooth count | raw 99 % → method **100 %** on 6 parts |
| **2D/3D games** (three.js, Playwright) | real play through `window.__jeu` (pause/step/place) | 2D platformer 65 % → **84 %** with method |
| **Hard algorithmic work** | vs zlib, sqlite3, `re`, CaDiCaL… | inflate 100 %, mini-SQL 97 %, regex 100 % |
| **Garmin watch apps** (Monkey C) | compiler + simulator | "specialist pack": hidden set **0/12 → 7/12** compiling at the first try |
| **Photo recognition, open domains** (ships, consoles…) | admin-taught criteria + DINOv3 embeddings | system ready; the admin teaches each domain |

➡ [`docs/TRAINING.md`](docs/TRAINING.md) · [`docs/PHOTO_AND_3D.md`](docs/PHOTO_AND_3D.md)

---

## The environment Qwen works in (Open WebUI tool servers)

Qwen runs behind **Open WebUI** plus a custom **orchestrator** (OpenAI-compatible proxy) and has about 40 tool
servers (MCP through `mcpo`). The ones that matter here are Pilote, Creation (image / video / music / **image→3D**),
CAD & 3D printing, Faithful copy, Design (with a Gemma jury), Recognition, Pixel workshop, Code workshops (Rust plus
~70 languages in network-less containers), offline docs and Kiwix archives, and a GitHub "inspiration" index.
Tools are **loaded on demand by role** so that the prompt prefix stays cacheable.

➡ [`docs/OPEN_WEBUI_TOOLS.md`](docs/OPEN_WEBUI_TOOLS.md)

---

## Repository map

```
README.md                    ← you are here
AGENTS.md                    ← step-by-step install guide written FOR AN AI AGENT (and humans)
docs/
  PILOTE.md                  ← the runner: step lifecycle, guards, rollback, splitting, handoff, sandbox
  ESCALATION.md              ← Qwen → DeepSeek-R1 → GPT-OSS → Qwen, in detail
  ANALYST.md                 ← outside review /10 before delivery, relaunch below the threshold
  MONITORING.md              ← guardian (auto "Continue"), watchdog, 24/7 monitor, ntfy, crash resilience
  TRAINING.md                ← teacher → student method, scheduler, benches, specialists, registry
  PHOTO_AND_3D.md            ← vision-based copy, photo recognition, Blender / CAD / image→3D benches, visual judges
  OPEN_WEBUI_TOOLS.md        ← every tool server Qwen can use and how tools are loaded
  LESSONS.md                 ← what failed, what was measured, what was kept (worth reading first)
  GLOSSARY_FR_EN.md          ← the code is French: identifier/term glossary
standalone/escalation/       ← clean English re-implementation of the relay + offline tests
standalone/analyst/          ← the Analyst (image / website / code / text → score /10 → deliver or relaunch) + tests
src/                         ← ORIGINAL code from the station (French comments), with private data removed
  pilote/                    ← runner.py (4.8k lines), common.py, pilote_mcp.py, guide_decision.py, bac_a_sable.py…
  orchestrator/              ← guardian, chat→Pilote switch, deferred tools, skills, speed, escalation extract
  monitoring/                ← 24/7 monitor
  training/                  ← scheduler + benches (agentic, 3D, CAD, games, Garmin, faithful copy, specialists, recognition)
  tools/                     ← CAD/3D-printing server, Creation server (image/video/3D), Design server + Gemma review,
                               watch & phone workshops with the Gemma /10 judge
```

## Honest notes

* `src/` is the **real code** that runs every day on the author's machine. It is **not a pip package**. Paths assume
  `~/scripts/...`, the model server is *Halogen* (the author's engine, OpenAI-compatible), and comments and prompts
  are **in French**. [`AGENTS.md`](AGENTS.md) explains how to adapt it to llama.cpp / vLLM / Ollama.
* A smaller, dependency-free and English-friendly **core** (router + agent loop + bwrap sandbox + Pilote) that runs on
  `qwen3:4b` lives in a separate repo: **[agent-pilote](https://github.com/Emrys3098/agent-pilote)**.
* Removed from this publication: secrets, personal data, private projects, phone/Mac remote-control tools, and
  one adult-content module. Nothing else was changed.
* Everything runs **100 % locally**. The only network calls are optional: SearXNG web search, Wikimedia Commons downloads.

## License

MIT. See [LICENSE](LICENSE). Third-party models (Qwen, DeepSeek-R1, GPT-OSS, Gemma, TRELLIS, DINOv3…) keep their own licenses.
