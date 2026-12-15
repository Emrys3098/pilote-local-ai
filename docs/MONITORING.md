# Keeping Qwen working for days without a human

Five independent layers. Each one exists because a specific failure happened in practice.

## 1. The step watchdog (inside the runner)

`runner.py`, section "CHIEN DE GARDE PAR ÉTAPE" (step watchdog):

* a step running for **3 h** → journal line, follow-up chat note and phone notification (ntfy);
* a step running for **6 h** → **the project is paused automatically**, admin notified;
* when the admin resumes it, the step gets a new budget.

It was added after a step looped for hours. The causes were an OOM in the sandbox, and a `DROP DATABASE` frozen by
Postgres autovacuum. Defaults: `ETAPE_ALERTE_S` / `ETAPE_PAUSE_S`.

## 2. The chat guardian (`src/orchestrator/gardien.py`)

"A job that was started must never stay interrupted." Every 15 s, for each active conversation, it reads the
last message from Open WebUI's database (read-only):

| Situation | Action |
|---|---|
| turn crashed (Open WebUI / orchestrator restarted, network cut) or ended on an error | posts **"Continue"** into the conversation **server-side, without a browser**. Max 3 times in a row, with increasing delays |
| Qwen stopped because a machine was unreachable (`[[ATTENTE_MACHINE:host]]`, SSH timeout) | waits until the host answers again, then relaunches |
| answer to a question (from the phone) never delivered because no tab was open | delivers it |
| a long job finished | push notification "Qwen has finished" with a **reply page** |
| the user's device disconnected during the job | notification "Qwen continues server-side" |
| the user pressed **Stop** on purpose | never relaunched |

To post without a browser, it signs a 1-hour Open WebUI session token for that user with Open WebUI's internal
key. This is exactly what Open WebUI does for its own sub-agents. Keep that key private.

## 3. The 24/7 monitor (`src/monitoring/surveillant.py`)

Every 2 minutes:

* services (orchestrator, model server, Pilote runner and bridge, training scheduler…): alert when one goes
  down **and** when it comes back;
* Pilote journal: step done / failed / blocked / DeepSeek called in / error / project finished;
* training benches: every score and every crash;
* orchestrator tracebacks;
* **silent Qwen**: a model request running for more than 45 min;
* every new line "Question for the administrator" written by Qwen in a project's `.md` files → "❓ Question from
  Qwen" notification. Before this, those questions were never seen.

Alerts are grouped and also written to `incidents.md`. The human, or Claude Code at the start of a session, reads
that file first. A summary is sent every 4 h if anything happened.

## 4. Phone notifications and remote control (ntfy)

`askuser_relay.py`: one **private random reply topic per account**. Qwen's questions are pushed to the phone and the
answers come back into the right conversation. Files such as videos and images are sent as **attachments**
(≤ 2 MB), never as a bare link. On the station, a separate remote-control service (not published) accepts a closed
list of commands from the phone ("pause", "resume", "status").

## 5. Crash resilience (system level)

* every AI user service: systemd drop-in `Restart=always`, `RestartSec=15`, `StartLimitIntervalSec=0`;
* hardware watchdog (`RuntimeWatchdogSec=2min`), `kernel.panic=10`, `panic_on_oops=1`;
* BIOS "Restore on AC power loss";
* the runner waits **indefinitely** for the model server at boot, writes a "resumed" note to the journal and
  continues the current step from a clean tree;
* atomic `fsync` writes, `git fsck` before each step, and git bundles every ≤ 6 h;
* never stop the runner as soon as "done" appears in the journal. The journal is written **before** `git add` and
  the commit. Wait until `git log -1` changes. A step's work was lost this way.

## 6. Who may use the GPU, and when

* `travaux` ("work window") and the training **scheduler** freeze background jobs (`SIGSTOP` of the process group)
  when a human is using Qwen, or outside the allowed window. They resume after 10 minutes of calm.
* Rendering (Blender, ComfyUI) **pauses the model server** instead of running next to it. Measured: running them
  together drops Qwen from 62 to 27 tok/s and can freeze it. A user-facing chat always has priority over Pilote
  and training.
