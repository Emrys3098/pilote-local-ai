# Escalation: Qwen → DeepSeek-R1 → GPT-OSS → back to Qwen

Code:
* runner side (when and why): [`src/pilote/runner.py`](../src/pilote/runner.py). Search for `_escalader`,
  `_deepseek`, `_dossier_auto`, `_plancher`, `NIVEAUX`, `analyse_approfondie`.
* orchestrator side (how): [`src/orchestrator/escalation_extract.py`](../src/orchestrator/escalation_extract.py).
  See `_chaine_reflexion`, `_compact_for_deepseek`, `_preparer_memoire` and the `/pilote/deepseek` endpoint.
* clean re-implementation with tests: [`standalone/escalation/relay.py`](../standalone/escalation/relay.py).

## 1. The ladder

A struggling local model usually needs **more thinking first**, and a **different brain** only after that. Pilote
climbs one rung per signal, and only as far as needed:

| Rung | What happens | Triggered by |
|---|---|---|
| 0 | normal reasoning of the profile (`low` / `medium` / `xhigh`) | — |
| 1 | **+1 reasoning level, +10 rounds**, plus a message: "step back, re-read the exact error, change approach if it failed twice" | 3 failed test runs in a row; 60 % of rounds used without concluding; 2nd visual-check refusal; and so on |
| 2 | same, up to the maximum level (`xhigh`) | the next signal |
| 3 | **DeepSeek-R1 70B**, with a relay to **GPT-OSS 120B** if needed | a signal while **already at max**, once per step automatically. Qwen can also call `analyse_approfondie` itself, max 3 per step |
| 4 | attempt rolled back, retried with +1 level, +20 rounds and the previous patch | step not concluded |
| 5 | **automatic split** into 2-4 sub-steps (plan only, max reasoning) | 2 failed attempts |
| 6 | `[!]` blocked, phone alert, project continues | 3 failures |

**Rung 1 is not given away for free.** It needs *no progress in the last 10 rounds* (no write, including a
`sed -i`, and no passing test) **and** at least 20 minutes on the step. If Qwen is moving, it gets +10 rounds
instead (at most twice), and DeepSeek is kept for real blockages.

**Per-project memory** (`_plancher`): if 2 of the last 3 steps were hard, the project's minimum reasoning goes up
one notch (capped at `medium`; the maximum is kept for one-off rescues). After 3 easy steps in a row, it goes back
down, never below the profile.

## 2. The brief

The senior model must not read a 200k-token transcript. Two ways to build the brief:

* **In the chat** (`_compact_for_deepseek`): Qwen itself is asked for a brief with four parts: (1) the exact problem,
  (2) the strictly indispensable context, (3) what was tried or ruled out, (4) the precise question. If that call
  fails, the code falls back to a truncated history.
* **In Pilote** (`_dossier_auto`): the runner builds it from the step mission (objective, plan, handoff, capped at
  14k chars) plus the **last 24 actions with their exact outputs**, and ends with: *"Qwen no longer progresses on
  this step: {reason}. Diagnose the REAL cause from the exact outputs above, say what it is doing wrong, give a
  numbered action plan with corrected code when possible."*

## 3. The relay inside one pause

Memory budget on a 128 GB box: Qwen ~63 GB, DeepSeek-R1 70B ~42 GB, GPT-OSS 120B ~65 GB. **Only one fits**.

```
lock (one escalation at a time)
  stop the Qwen server ───────────────────────────────────────────────┐
  unload every Ollama model; if RAM is still short, ask ComfyUI to    │
      free its cache, but ONLY if it is not rendering something       │
  DeepSeek-R1  (system prompt ends with the mandatory VERDICT line)   │
  unload DeepSeek                                                     │
  if answer < 200 chars, error, or last verdict = NOT SOLVED:         │
      GPT-OSS 120B, think=high, gets brief + "previous attempt by     │
      DeepSeek, judged insufficient, do not copy it" (≤30k chars)     │ finally:
      unload GPT-OSS                                                  │   unload all
  user pressed Stop → abort, no relay                                 │   compact memory
                                                                      │   restart Qwen
return (analysis, source) ◄───────────────────────────────────────────┘
```

GPT-OSS can also be called **directly** (`!!gpt` in the chat, or `{"modele": "gpt"}` on `/pilote/deepseek`). Its
answer then goes back to Qwen the same way.

## 4. Back to Qwen

* Chat: the analysis is added as a system message: *"A stronger reasoning model (DeepSeek-R1 / GPT-OSS 120b) analysed
  this problem for you. Use its analysis to write the final answer in your own style."* Qwen keeps the conversation,
  the tools and the voice.
* Pilote: the analysis is appended to the step conversation as *"🧠 You were going round in circles ({reason}) while
  your reasoning was already at max: DeepSeek-R1 analysed your session. Check it against the facts, then apply it."*
  plus 15 extra rounds. Both events are posted to the follow-up chat ("🧠 DeepSeek called in…", "🧠 analysis received,
  Qwen resumes").

## 5. Safety valves

* **Vigie** (hardware monitor) can refuse an escalation when the machine is overloaded. Qwen is then told
  "continue alone".
* The worker restart is in `finally`. A crash of a senior model never leaves the station without its main model.
* Three DeepSeek calls max per step. After that, Qwen must apply the advice or report a blocker.
* The escalation was once silently unreachable in small projects: the three thresholds were all consumed by the
  reasoning ladder. A third threshold (12 failed renders, 9 failed compiles) was added so that DeepSeek is
  reached when already at max.

## 6. Re-using it with your own stack

```bash
export RELAY_WORKER_URL=http://127.0.0.1:8080/v1/chat/completions   # llama.cpp / vLLM / any OpenAI-compatible
export RELAY_WORKER_STOP="systemctl --user stop llama-server"
export RELAY_WORKER_START="systemctl --user start llama-server"
ollama pull deepseek-r1:70b && ollama pull gpt-oss:120b
echo "…your detailed brief…" | python standalone/escalation/relay.py
```

In an agent loop: `messages = relay.escalate(messages)` and continue the loop with the worker.
