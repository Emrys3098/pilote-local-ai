# Teacher → student: training a local model without fine-tuning

The student is **Qwen 3.8 (local)**. Its weights are never modified. What improves is **what it is given**:
methods, examples, traps, specialist packs, tools, and the feedback loops around it. The teachers are other AIs plus
**measurement**.

| Teacher | Role |
|---|---|
| **Claude** (cloud, author's assistant) | designs benches and **graders**, writes and revises `methode_*.md` after studying every regression, solves the same exercise in parallel for comparison |
| **DeepSeek-R1 70B / GPT-OSS 120B** (local) | senior reasoners called live when Qwen is stuck (see [ESCALATION.md](ESCALATION.md)) |
| **Gemma 4** (local, a *different* vision model) | **independent visual judge**: screenshots of apps, watch faces, games and renders. "The one who builds is not the one who grades" |
| **Compilers, test suites, geometry, pixels** | the ground truth. Hidden tests the student never sees |
| **The admin (human)** | teaches domains (photo recognition), validates skill revisions, decides when a pack is activated |

## 1. The loop

```
1. A bench: N tasks, each with a statement, a sandbox and a HIDDEN grader (tests_caches, measured, never shown).
2. Phase "brut" (raw): Qwen alone with generic tools.                   → baseline score
3. Phase "methode": same tasks + a method written by the teacher.       → does the method help?
4. Phase "aide" (aided): + teacher hints on the failures.               → ceiling with help
5. EVERY regression (score lower than the best previous one) is analysed one by one
   → grader fixed if it was unfair, or method v(N+1). Then the phase is played TWICE (one run = ±5-10 pts of luck).
6. What works becomes a method, skill or specialist pack that Qwen loads in daily use.
```

Rules learned the hard way:

* **Never put an answer from the bench in the method.** Once, a method contained an expected label from a hidden
  task, and the campaign had to be restarted.
* Calibrate graders on a **reference solution (= 100 %)** and on **deliberately wrong** ones. For example, a CAD
  part without its fillet must score 78 %, and a gear with 17 teeth instead of 18 must score 69 %.
* Make the bench harder when the student "cheats". The first copy bench scored 97 % because Qwen read
  `view-source:`, so a **blind** mode was added (vision + texts + boxes + a11y only).
* A method can **lower** the score. On games, the generic method helped the platformer (+19) but hurt the shmup
  (-23). Keep methods per genre, and measure.

## 2. Infrastructure

* **Bench engine** [`src/training/commun/agent.py`](../src/training/commun/agent.py): agent loop against the local
  model, file tools plus `executer` in **bwrap without network or /home**, `tests_caches()` (hidden tests), round
  countdown, campaigns, resume after interruption (finished tasks are kept).
* **Scheduler** [`src/training/ordonnanceur.py`](../src/training/ordonnanceur.py): a queue of campaigns. It trains
  only in an allowed window (weekdays 7:00-16:00 by default, with an override file) and **freezes the whole
  process group (`SIGSTOP`)** as soon as a human uses Qwen or a Pilote project runs. It resumes after 10 min of calm.
  Every score, regression and crash is sent to the phone.
* **Test registry** [`src/training/test_registry/registre.py`](../src/training/test_registry/registre.py): every bench
  can be replayed on **another model** (`QWEN_MODELE`, `REGISTRE_ETIQUETTE`, `CARNET_GEL=1`) to compare model
  versions fairly.

## 3. The benches

| Bench (folder) | Tasks | Grader | Results (raw → method) |
|---|---|---|---|
| `agentique/` (agentic coding) | inflate (vs zlib), mini-SQL (vs sqlite3), regex engine (vs `re`), SAT solver in C (planted / pigeonhole / Tseitin instances calibrated with CaDiCaL), HTTP client on raw sockets | reference implementations; forbidden imports checked | 85 % → 79 % (SAT is the wall: 39 % → 0 %) |
| `faithful_copy/` (copy an app **from screenshots**) | 6 original apps (converter, todo, minified calculator, budget, quiz, settings) | obligations ✔/✘ + pixels + side-by-side vision | blind: **55 % → 89 %** (method v4b), aided **99 %** |
| `modelisation3d/` (Blender scripts) | gear, lidded box, threaded M8 nut, phone stand, twisted vase, low-poly tree, rigged walking character, animated chest | measured inside Blender (see PHOTO_AND_3D.md) | 93-99 % on rigid parts; **rigged character 0 %** (open problem) |
| `cao/` (CAD for 3D printing, build123d) | bracket, spacer, reducer, plate, enclosure, gear | measured on the STEP file | 99 % → **100 %** |
| `jeux/` (games, three.js) | 2D platformer, 2D shmup, 3D racing, 3D maze | played through `window.__jeu` with Playwright | 75 % → 70 % (platformer +19, shmup −23: per-genre methods) |
| `garmin/` (watch apps, Monkey C) | touch app, trip counter, back-to-start, alert zone, waypoint navigation | real compiler + simulator + screenshots | raw 99 %, specialist 93 % (the bench is near its ceiling, see §4) |

Methods (what the teacher wrote for the student) are next to each bench: `methode_agentique.md`, `methode_3d.md`,
`methode_cao.md`, `methode_jeux.md`, `methode_garmin.md`, `methode_recopie.md`.

## 4. Specialists: "LoRA without weights" ([`src/training/specialists/`](../src/training/specialists))

The engine's model (Qwen 3.8 Flash-Next) cannot take LoRA adapters. So the equivalent is done in the prompt:

* a **pack** (≤ 90,000 chars) of traps plus techniques **with real, compiled code**, placed **at the END of the
  fixed system block**. It never moves, so the KV cache reuses it: re-reading went from 7.1 s to 2.6 s on the
  second conversation;
* **4 nearest example cards** (embedding search with `qwen3-embedding:0.6b`, ~40 ms) inserted just before the last
  message;
* cards have separate fields `explanation / code / traps`. With a single "content" field, Qwen summarised and
  dropped the code;
* the pack is triggered by keywords found in **any** user message of the conversation, so it never changes place.

**Night self-training** (`autoentrainement.py`): Qwen invents an exercise, writes it with the current specialist,
the **real compiler** judges, and Qwen fixes it from the errors (3 tries) using the real API names. Each success
produces verified code cards plus "error → fix" pairs that were actually encountered. One night: 56 exercises,
40 solved, 140 fixes, 346 cards.

A/B test (12 apps written in one shot without tools, judged by the compiler):

| | public set | **hidden set** |
|---|---|---|
| raw | 0 / 12 compile (85 errors) | 0 / 12 |
| pack v1 (written from 47 sources) | 6 / 12 | 3 / 12 |
| pack v1 + nearest examples | 6 / 12 (6 errors) | — |
| **pack v2 (after the self-training night)** | **8 / 12** | **7 / 12** |

## 5. Comparison runs (Claude vs Qwen)

For every fix Qwen makes, the same fix is made in parallel by Claude on a disposable copy, and **both are timed**.
This is how the Pilote speed work was driven: the same step was replayed until Qwen alone went from 126 min to
17 min (see [LESSONS.md](LESSONS.md)).

## 6. Distillation with skill-distill (optional)

The open-source [skill-distill](https://github.com/sybil-solutions/skill-distill) loop (MIT) can turn a good Claude
Code session into a skill that the local model reproduces: teacher session → skill → student run on a fresh copy →
compare → fix the skill. It is installed with Qwen as the student through a Claude-Code-compatible local endpoint.
**Not yet run end-to-end on this station**, so no results are claimed.
