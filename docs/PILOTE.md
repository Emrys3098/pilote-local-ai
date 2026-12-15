# Pilote: the long-project runner

Source: [`src/pilote/`](../src/pilote) (`runner.py` is the engine, `common.py` handles the plan/git/layout,
`pilote_mcp.py` holds the chat tools, `guide_decision.py` the decision guide, `bac_a_sable.py` the sandbox).
Comments and prompts are in French; see [GLOSSARY_FR_EN.md](GLOSSARY_FR_EN.md).

## 1. Idea in one paragraph

The user describes a project in the chat. Qwen writes an **objective**, picks a **size profile** and writes a
**plan** of steps (`- [ ] E001 — title : acceptance criterion`). A background service (`pilote-runner`) then runs
steps **one by one, each in a new conversation**. Every step starts from a clean git tree. It ends either with
tests the runner saw pass plus a commit, or with a full rollback and a retry. The only memory between steps is a
**handoff file** written by the previous step. No human is needed until the project is finished. The human can
still follow, pause or add instructions from the chat or from a phone.

## 2. Files of a project

```
~/workspace/projets/<name>/
  .pilote/OBJECTIF.md      objective (+ dated user instructions appended by pilote_consigne)
  .pilote/PLAN.md          the plan: "- [ ] E001 — title : criterion", [x] done, [!] blocked
  .pilote/ETAT.md          the HANDOFF ("passation"): architecture, contracts, conventions, traps,
                           and a mandatory last section "## NEXT STEP — how-to"
  .pilote/JOURNAL.md       append-only log (protected from git reset)
  .pilote/status.json      runner state (gitignored, so a reset never rewinds it)
  <the project's own code, tests, git history>
~/workspace/projets/.sauvegardes/<name>/   git bundles (every ≤6 h, after planning, at the end; keep 20)
~/scripts/pilote/tentatives/<name>/        failed attempts kept as .patch files (outside the repo)
```

## 3. Lifecycle of one step

```
pick next "[ ]" step ──► git fsck (corrupted? → suspend + point to last bundle)
        │
        ▼
git reset --hard HEAD && git clean -fd   (JOURNAL.md preserved)
        │
        ▼
NEW conversation = SYSTEM_RULES + OBJECTIVE + PLAN (condensed if > 12k chars) + HANDOFF + MISSION(step)
        │
        ▼
agent loop (tools: read / write / replace_lines / list / execute (sandboxed) / doc search / web …)
   │   round countdown injected at 15 / 5 / 1 rounds left ("conclude now, no cosmetic polish")
   │   reading guard: reminders after 6 and 12 reads without writing; reads REFUSED from 16
   │   "🎯 TARGETED FAILURES" block prepended to test output (test, file:line, expected/got)
   │   adaptive reasoning: one level lower after a round where every action succeeded
   │   struggle signals → reasoning level up → DeepSeek → GPT-OSS (see ESCALATION.md)
   ▼
terminer_etape(tests_passed=true, summary)
   │  REFUSED unless the runner saw, after the LAST write:
   │    light: ≥1 test run · normal: tests after last write · deep/max: tests AND `git diff`
   │  REFUSED for UI steps without a fresh screenshot judged OK by a second vision model
   ▼
handoff updated → step checked [x] → git add -A → git commit "<id> : <summary>"
```

Failure paths:

* The step is **not concluded** within its round budget → the attempt is saved as a patch, the tree is reset, and
  the next attempt gets **+1 reasoning level, +20 rounds** and the path of the previous patch ("apply it if it was
  on the right track").
* **Two failed attempts** → **DECOUPE** (split) mission. Qwen, at max reasoning and without code, replaces the step
  with 2-4 sub-steps `E0401…E0404`. A sub-step is never split again.
* **3 failures** → `[!]` blocked, phone notification, and the project **moves on** to the next step.
* A step whose id is duplicated after a re-plan and therefore cannot be checked → project set to `bloque` plus an
  alert. This guard was added after a step was served 85 times in a row.

## 4. Size profiles and planning

`common.PROFILES`: mini (1-5 steps), petit (5-12), projet (12-25), moyen (25-50) … up to **gigantesque**
(1000+ steps, no limit). Each profile sets rounds per step, the max number of new tests per step, the default
reasoning effort and the plan style:

* `complet` (small projects): every step written up front.
* `progressif` (big ones): all parts written, only part 1 detailed, placeholder steps `EN000 — Detail part N`.

In `automatique` mode, the planning step must first call `choisir_profil` (with web search and a GitHub
"inspiration" index of ~100,000 projects available). Qwen may only **raise** the profile (`changer_profil` →
re-plan). The user can move it both ways. "When in doubt, choose the smaller profile" is a hard rule:
over-planning is the most common waste.

Plan safety: `_update_plan` refuses to drop or renumber remaining steps outside planning steps. A plan that was
condensed for the prompt is **restored** if Qwen copies the condensed view back. Before this fix, a
130-step plan once became 5 steps.

## 5. The handoff ("passation")

`.pilote/ETAT.md` is shown at the top of every step and is the **only** memory. It holds the architecture, the
`## Contracts` section (one line per module: role, inputs and outputs, what it does **not** do), conventions, how to
run the tests, traps, and decisions. It **must end** with `## NEXT STEP — how-to`, replaced at every step:

1. what is left (next step id and goal),
2. how to do it cleanly (files, function, line ~N, order of edits),
3. the **model to imitate**, as `file:start-end` of the closest thing already done. It is a pointer, not a copy:
   reading is ~28× cheaper per token than writing on this hardware,
4. the targeted test command,
5. known traps.

Measured effect: the "first write" moved from action ~45 to action ~12 on the same step.

## 6. The sandbox (`bac_a_sable.py`)

Every `executer` command runs under **bubblewrap**:

* read-only `/`; writable project folder plus a private `/tmp`;
* secrets masked (`~/.ssh`, `~/.config`, keyrings, `.cle*` key files, the Open WebUI secret key…);
* `--unshare-pid`. Qwen once read an API key in another service's `/proc/*/cmdline`;
* background processes killed at the end of the command;
* a fake `systemctl` that only answers what is safe;
* every command runs inside a `systemd-run --user` scope with a **memory cap** (24 GB + 4 GB swap). Before this,
  a Blender script with a scale bug allocated ~100 GB and the kernel killed the model server.

A self-test runs at start-up. If the sandbox cannot be verified, `executer` is **refused** and the admin is
notified (fail-closed).

## 7. Things that were tried, measured, and switched OFF

| Idea | Result | Status |
|---|---|---|
| Parallel read-only sub-agents (`deleguer`) | the server reads one request at a time, so 3 slices were **6× slower** | off (`PILOTE_DELEGATION=1`) |
| Two Qwen writers in parallel (`repartir`) | ×1.57 on synthetic files; on real steps the fresh writers needed 4 min before their first write | hidden from Qwen. **Pilote decides** to split only for translation/conversion jobs ≥ 10 min (×1.73 measured) |
| Chaining small steps in one conversation | kept: up to 4 steps of the same part while context < 40 % | on (`PILOTE_ENCHAINER=0` to disable) |

## 8. Talking to Pilote from the chat (`pilote_mcp.py`)

`pilote_nouveau_projet`, `pilote_etat`, `pilote_lister_projets`, `pilote_consigne` (dated instruction → re-plan of
the affected steps only, after the current step), `pilote_pause` / `pilote_reprendre` / `pilote_arreter`,
`pilote_changer_profil`, `pilote_changer_lecture`, `pilote_valider`, `pilote_quand` (run now / at night / in the
work window) and `pilote_basculer`.

**Automatic switch from chat to Pilote** (`src/orchestrator/pilote_bascule.py`): when an admin conversation
looks like a project (a `new_project` tool was called, or ≥ 25 actions with ≥ 4 writes), a dialog offers
"🧭 Run this on Pilote?". If the user says yes, Qwen writes the objective as JSON from the conversation, the folder
is copied, the project is created, and a new chat "🧭 Pilote — name" follows it.

**Follow-up chat** (`suivi_chat.py`): Pilote posts a progress point **every 10 minutes** into a dedicated
conversation: round, reasoning level, actions of the last 10 min and the last screenshot. The rule behind it
was "no news for 20 minutes is unacceptable".

## 9. Speed facts (one AMD Strix Halo box, 128 GB)

* Qwen writes ~63-77 tokens/s alone and reads ~1,750 tokens/s. A round is mostly written reasoning, so **fewer
  rounds** is the lever, not parallelism.
* Reasoning caps per level (`PLAFOND_REFLEXION`: low 700 / medium 1500 / high 2500 / xhigh 3000 tokens) plus the
  speed rules (≤ 3 reads before the first write, `grep -n` + targeted read, one full test run at the end).
* Kernel memory-compaction freezes of the GPU queue (4.6 min per step) were removed with
  `vm.compaction_proactiveness=0` and `watermark_boost_factor=0` ([`outils/reglage_memoire_gpu.sh`](../src/pilote/outils/reglage_memoire_gpu.sh)).
