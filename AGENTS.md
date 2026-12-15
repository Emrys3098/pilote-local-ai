# AGENTS.md: install Pilote, the reasoning relay and the Analyst for a local Qwen

Written for **an AI coding agent** (Claude Code, Codex, Qwen-Code, OpenHands…) asked by its human to "set this up
for my local Qwen". Humans can follow it too. Do the phases in order and check each **VERIFY** line before moving on.
Do not skip phase 0.

## Phase 0: inspect the machine (read-only)

1. RAM / VRAM: `free -g`, GPU type. **Planning rule:** the worker model plus one senior model must not be loaded
   together unless they fit with ≥ 15 GB to spare. On 128 GB unified memory, only one ~60 GB model at a time.
2. Inference server for the worker. Anything OpenAI-compatible works (llama.cpp `llama-server`, vLLM, Ollama
   `/v1`, LM Studio…). Note its URL, its model name, and **the commands that stop and start it** (systemd unit?).
3. `ollama list`: is there a senior (`deepseek-r1:70b`, `gpt-oss:120b`, or any smaller pair for small machines,
   e.g. `deepseek-r1:14b` + `gpt-oss:20b`) and a judge (`gemma4:26b`, or any vision model different from the worker)?
4. `bwrap --version` (bubblewrap is **required** for the sandbox), `git`, `python3 ≥ 3.11`, `chromium` (for UI
   checks and the Analyst's website mode).
5. Ask the human **before** downloading models (tens of GB) or changing system settings.

## Phase 1: the reasoning relay (smallest, standalone)

```bash
cd standalone/escalation
python -m pytest -q                          # VERIFY: 4 passed (no model needed)
export RELAY_WORKER_URL=http://127.0.0.1:8080/v1/chat/completions
export RELAY_WORKER_MODEL=<worker model name>
export RELAY_WORKER_STOP="<command that stops the worker server>"     # leave empty if both fit in memory
export RELAY_WORKER_START="<command that starts it>"
export RELAY_SENIOR_1=deepseek-r1:70b RELAY_SENIOR_2=gpt-oss:120b
echo "Problem: ... Context: ... Tried: ... Question: ..." | python relay.py
```

VERIFY: JSON with `analysis` and `source`, **and the worker server is up again afterwards** (`curl $URL/../models`).

Integration in any agent loop: when the agent is stuck (N failed test runs in a row at max reasoning), call
`messages = relay.escalate(messages)` and continue. Limit it to 3 calls per task.

## Phase 2: the Analyst (quality gate before delivery)

```bash
cd standalone/analyst
python -m pytest -q                          # VERIFY: 8 passed
export ANALYST_JUDGE_URL=http://127.0.0.1:11434/v1/chat/completions ANALYST_JUDGES=gemma4:26b ANALYST_THRESHOLD=8
python analyst.py website https://example.com "A page that says Example Domain with a link"
```

VERIFY: exit code 0 with a score ≥ 8, then try a wrong brief ("a red shopping cart page") and expect exit 1 plus a
critique. If the judge and the worker do not fit together, pause the worker the same way as in phase 1.

## Phase 3: Pilote (the long-project runner)

`src/pilote/` is the **original** code. It is French, and its paths are tied to the author's station. Two options:

* **A. Fast:** start from the minimal, English-friendly core
  [agent-pilote](https://github.com/Emrys3098/agent-pilote) (router, agent loop, bwrap sandbox, Pilote with fresh
  context, checks, escalation and handoff; 13 tests without a model). Then port the features listed in
  [docs/PILOTE.md](docs/PILOTE.md) one by one, in this order of value:
  1. the runner checks the tests itself (`terminer_etape` refused otherwise),
  2. reset and rollback per step, attempt patches, 3 failures → `[!]` and move on,
  3. the handoff ending with "NEXT STEP — how-to",
  4. the reasoning ladder + relay,
  5. automatic step splitting after 2 failures,
  6. the reading guard and targeted failures,
  7. the step watchdog (3 h alert / 6 h pause),
  8. the Analyst on UI steps.
* **B. Full:** adapt `src/pilote/` directly:
  1. copy `src/pilote` to `~/scripts/pilote`, create `.venv` (`requests`, `mcp`, `mcpo`);
  2. in `runner.py`, point `call_qwen` at your worker URL. The author's engine "Halogen" takes
     `reasoning: {effort, max_tokens}`; with llama.cpp or vLLM, map effort to your server's reasoning parameter or drop it;
  3. `ORCH_DEEPSEEK` (`http://127.0.0.1:9090/pilote/deepseek`) expects the orchestrator. Replace `_deepseek()` with
     a direct call to `standalone/escalation/relay.think_harder(dossier)`;
  4. optional imports (Garmin, pixel, CAD, animation, docs, Kiwix, work window) are loaded only for projects that
     need them. Remove or stub any import that fails at start;
  5. run `bac_a_sable.py`'s self-test: the log must say the sandbox was verified. **Never** run Pilote with an
     unverified sandbox;
  6. services: `pilote-runner.service` (the loop) and `pilote-mcp.service` (`mcpo --port 8013 -- python pilote_mcp.py`),
     both with `Restart=always`;
  7. Open WebUI → Admin → Settings → Tools → add `http://127.0.0.1:8013` with its key.

VERIFY (both options): create a **mini** project ("CLI unit converter: km↔miles, °C↔°F, with tests"). Expected: a
plan of ~5-6 steps, each step a commit, then the project marked done. The reference run took **7 minutes**. Then
kill the runner in the middle of a step and restart it. Expected: the step restarts from a clean tree, and the
journal says "resumed".

## Phase 4: monitoring (strongly recommended before letting it run for days)

* `src/monitoring/surveillant.py`: adapt `SERVICES` and the notifier (any ntfy topic; **use a private random topic
  name**);
* systemd drop-in for every AI service: `Restart=always`, `RestartSec=15`, `StartLimitIntervalSec=0`;
* optional `src/orchestrator/gardien.py` if you use Open WebUI. It needs Open WebUI's secret key to post "Continue"
  server-side. Explain that to the human and get their consent.

## Phase 5: training (optional)

Read [docs/TRAINING.md](docs/TRAINING.md). Start with **one** bench (`src/training/cao` is the most self-contained:
build123d + a measured grader). Always run `calibrer.py` before trusting a score. Use the scheduler
(`ordonnanceur.py`) so that training never competes with a human using the model.

## Rules for the installing agent

* Never publish or log secrets (Open WebUI key, mcpo keys, ntfy topics).
* Never disable the sandbox to "make it work".
* Ask before: model downloads, `sudo`, BIOS or kernel settings, opening ports beyond localhost.
* Report honestly what was verified and what was not.
