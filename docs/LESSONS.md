# Lessons: measured, not guessed

The short list of things that changed results, each with its date in the journal of the station (2026).

## Pilote

* **Over-testing is the #1 waste.** The first run produced 3.7k lines of code and 28k lines of tests. A cap of
  "≤ N new tests per step" brought the pace back from ~20 to 5-9 min per step.
* **Cosmetic polishing kills steps.** Steps were blocked 3 times with the work already done. The fix was a round
  countdown at 15 / 5 / 1 plus the rule "conclude immediately".
* **Qwen reads too much.** It did about 45 reads before its first write. Fix: the reading guard (refuse from 16),
  the "next step: how-to" handoff, and targeted-failure extraction from test output.
  Replay of one step: **126 min → 33 → 18 → 17 min**.
* **Do not let it edit a test blind.** Editing an existing test is refused if code changed since the last full test
  run, unless that test itself was run. It sounds trivial, but it gave the record time.
* **Parallel sub-agents do not pay on one GPU.** The server reads one request at a time. Writing scales only to
  ~×1.24 with 2 writers, and fresh writers need 4 minutes to get going. Splitting is now decided by Pilote, only
  for large translation or conversion jobs (×1.73).
* **Lying about tests must be impossible, not forbidden.** The runner checks the tests itself. Rules alone were
  ignored.
* **Escalation must stay reachable.** Small profiles had used up every struggle signal on the reasoning ladder, so
  DeepSeek was never called. A third threshold was added.
* **Plans get destroyed.** Qwen copied a condensed plan view back, and a re-plan reused step ids. Fixes: the
  condensed view is restored automatically, renumbering is refused, and a duplicate id blocks the project with an
  alert instead of looping 85 times.
* **The OS matters.** Kernel memory compaction froze the GPU queue for minutes. One script that runs out of memory
  killed the LLM server. Fixes: two sysctls, and a memory cap on every sandboxed command.

## Training

* A bench that is too easy lies (97 % by reading `view-source:`). Make it blind.
* Grade the grader: run a reference (= 100 %) and broken parts before trusting any number.
* One run = ±5-10 points of luck. Play each phase twice before calling something a regression.
* Never leak a bench answer into a method.
* Separate the fields of a knowledge card (explanation / code / traps). With a single field, the model summarises
  and loses the code.
* For "LoRA without weights", **position** matters as much as content: at the end of the fixed system block, never
  moving, so it stays in the KV cache.

## Operations

* Rendering (Blender / ComfyUI) next to the LLM: 62 → 27 tok/s. Heavy vision-judge runs next to it once froze the
  LLM server for about an hour. Pause the LLM instead, or run judges in quiet windows.
* Users want **continuous news**. A progress point every 10 minutes, phone notifications, files sent as
  attachments.
* When stopping the runner, wait for the commit, not for the journal line.
