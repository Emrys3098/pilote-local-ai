# The Analyst: an outside review /10 before anything is delivered

Code: [`standalone/analyst/analyst.py`](../standalone/analyst/analyst.py) (tests: `test_analyst.py`).

Qwen is good at saying "done". The Analyst makes sure the work is **looked at by someone else** before it reaches the
user. That reviewer is a different model, working from measured evidence and giving a score out of 10.

```
 Qwen finishes ──► EVIDENCE (measured)                   ──► JUDGE(S): another model ──► score /10 + defects
                     image  : the file itself (blank? → cap 2)       temperature 0, seed 42        │
                     website: headless Chromium, desktop + phone      strict JSON                  │
                              screenshots + visible text              unreadable → UNDETERMINED     │
                     code   : the test command is RUN (fail → cap 4), file list, git diff          │
                     text   : the document                                                          │
                                                                                                    ▼
          score ≥ 8, no "blocking" defect, every juror says DELIVER ──► DELIVER to the user
          otherwise ──► RELAUNCH Qwen with the critique:
              "🔎 ANALYST: your work scored 5/10 (minimum 8). It was NOT delivered. Fix these points…
               - [major] cat colour: expected red, observed blue"
          after 3 rounds still failing ──► escalate (DeepSeek → GPT-OSS) or tell the human honestly
```

## Rules (each one came from a real failure)

1. **The builder is not the grader.** The default judge is Gemma (`ANALYST_JUDGES=gemma4:26b`). Several jurors can
   be listed. Scores are averaged, and **any** juror saying FIX means FIX.
2. **Facts beat impressions.** Failing tests cap the score at 4, an almost-empty image at 2, a page that does not
   render at 3, and code without a test command at 7, whatever the judge says.
3. **Stable grades.** Temperature 0 and a fixed seed: the same evidence gets the same score, so a relaunch is
   measured fairly.
4. **No answer is not a pass.** If no judge returns valid JSON with a score in [0, 10], the verdict is `UNDETERMINED`
   and the work is **not** delivered.
5. **Critique, never the fix.** The judge describes *what / expected / observed / severity* and never writes code.
   Qwen fixes the work and learns from it.
6. **Instructions are the reference.** The judge grades against the user's own words (for example "image vs prompt",
   "site vs brief"), not against its own taste.

## Use

```bash
python standalone/analyst/analyst.py image   out/cat.png        "a red cat on a blue sofa, watercolor"
python standalone/analyst/analyst.py website http://127.0.0.1:5173 @brief.md
python standalone/analyst/analyst.py code    ~/workspace/projets/todo "@OBJECTIF.md" --tests "npm test"
# exit code 0 = DELIVER, 1 = relaunch (the critique for Qwen is printed)
```

In an agent loop:

```python
from analyst import review_loop, evidence_website
work, review = review_loop(produce=lambda feedback: run_qwen(task, feedback),   # your call to Qwen
                           instructions=task, collect=evidence_website, max_rounds=3)
```

In Pilote, the natural hook is `terminer_etape` (finish_step): refuse it while `review.deliver` is false and put
`review.feedback_for_worker()` back in the step conversation. The specialised judges already work that way (watch
and phone screenshots, game beauty jury, design review: see [PHOTO_AND_3D.md](PHOTO_AND_3D.md#a4-visual-judges-the-second-eye)).
In the chat, the hook is the end of Qwen's answer, before it is shown, for image or site deliverables.

## In production on the author's station (wired, running every day)

| Where | Analyst / judge | Score | What happens below the bar | Code |
|---|---|---|---|---|
| **Pilote, watch apps** (Garmin) | measured layout check, then the **Gemma 4 jury** on the simulator screenshots vs the mock-up | **/10** + serious defects | `terminer_etape` **refused**, critique sent back to Qwen. After 2 refusals the step goes through and is logged | `src/tools/judges_watch_phone/garmin_audit.py`, `src/pilote/runner.py` (`_critique`, `garmin_critique`) |
| **Pilote, phone apps** (PWA/APK) | same jury on Chromium phone-size screenshots | **/10** | same | `src/tools/judges_watch_phone/telephone.py` (`tel_critique`) |
| **Pilote, web games** (last step) | **beauty jury**: Gemma 4, or Qwen-vision in a FRESH conversation that does not know it is judging its own game | **/10** | Qwen relaunched with the defects ("it looks amateur") | `src/pilote/runner.py` (`_beaute_barriere`, `_juge_qwen_vision`) |
| **Pilote, any UI step** | empty or blank captures detected (< 2 KB or ≤ 3 colours) | — | refused | `runner.py` (`_capture_vide`) |
| **Pilote, every step** | the runner checks itself that the tests passed after the last write | pass/fail | `terminer_etape` refused | `runner.py` |
| **Design** | **jury** of several Gemma calls, temperature 0, fixed seed, measured contrast / fonts / overflow, no code given | **/10** averaged, agreement | verdict A_CORRIGER (to fix), critique to the developer (Qwen) | `src/tools/design/revue.py` |
| **Chat** | **🔎 End check** (like a Claude Code *Stop hook*): Qwen announces success without proof → its final message is held back and it is relaunched with the reason | pass/relaunch | Qwen verifies before delivering (once per request) | `src/orchestrator/boucle_qwen.py`, `src/orchestrator/end_check_extract.py` |

`standalone/analyst/analyst.py` is the **same principle extracted as one generic, English, reusable module**
(image / website / code / text → /10 → deliver or relaunch), so that anyone can put it in front of their own local
model. It is covered by offline tests with fake judges.
