# The working environment: what Qwen can use

```
 Browser / phone ──► Open WebUI (chat UI, accounts, tool servers)
                         │  OpenAI-compatible
                         ▼
                    ORCHESTRATOR (FastAPI proxy, :9090)
                     · cache-stable prompt assembly (skills and specialist packs at the END of the fixed system block)
                     · deferred tools by role · effort markers (!!effort, !!deep, !!gpt) · escalation chain
                     · guardian (auto "Continue"), chat → Pilote switch, speed metrics, compaction in place
                         │
          ┌──────────────┼───────────────────────────┐
          ▼              ▼                           ▼
   Qwen 3.8 Flash-Next   Ollama: DeepSeek-R1 70B,     ComfyUI (images, video, TRELLIS.2 image→3D),
   (main model, 262k     GPT-OSS 120B, Gemma 4 26B    Blender, build123d, Chromium/Playwright
   context)              (judge), embeddings
```

## Tool servers (MCP exposed through `mcpo` as OpenAPI, registered in Open WebUI)

| Server | Purpose | In this repo |
|---|---|---|
| **Pilote** | create, follow, pause, resume and instruct long projects | `src/pilote/pilote_mcp.py` |
| **Creation** | images, sketches, inpainting by zone, SAM 3 selections, layered workshop with depth, video, music, voices, **image→3D**, Blender publishing | `src/tools/creation/` |
| **CAD (3D printing)** | build123d modelling, previews, mesh import and repair, booleans, slicing | `src/tools/cad_3d_printing/` |
| **Faithful copy** | inspect, play, eyedropper, compare (copy an app from screenshots) | `src/training/faithful_copy/` |
| **Design** | redesign or create a design (static / animated), DESIGN.md, Gemma jury review | `src/tools/design/` |
| **Recognition** | photo recognition, admin-defined domains | `src/training/recognition/` |
| Files | read and write files in the workspace | — |
| Project | Claude-Code-like tools (read / edit / grep / run) for a workspace project | — |
| Code workshop | ~70 languages in network-less podman containers, Monkey C compiler | — |
| Rust workshop | cargo check / test / clippy in a sandbox | — |
| Pixel workshop | CC0 sprite library (~150k), drawing with preview, animation | — |
| Navigator | real browser plus screenshots, to verify visually | — |
| Vision | read every image of one or more folders | — |
| Blender | Blender control (blender-mcp) | — |
| Documentation | local, up-to-date library and SDK docs (a local Context7: Garmin, Blender, Python, Node, ~140 frameworks) | — |
| Knowledge | offline Kiwix archives: Wikipedia, Stack Overflow / Stack Exchange, medicine, science, law | — |
| Inspiration | descriptions and features of ~100k popular GitHub projects (no code) | — |
| Library | propose and download new offline datasets, with size and free space shown, after admin approval | — |
| Tool catalogue | on-demand access to 1,000+ rarely used tools (REA reverse-engineering, Craft suite: photo, vector, video, PDF, CAD 2D…) | — |
| Meta | lets Qwen enable or disable other tool servers | — |

Not published: phone (ADB) and laptop control, mail, Android emulator tools, and one adult-content server. They
are personal, or outside the subject of this repository.

## Loading tools without breaking the cache

Tool definitions are part of the prompt. Changing them invalidates the KV cache, and REA alone exposed 229 tools
(3.4 MB of definitions, about 456k tokens).

* a small **always-loaded** set; everything else is **deferred** and belongs to a **role**
  (`src/orchestrator/outils_differes.py`, `ROLES`). Qwen asks for a role, and the role's tools are appended once;
* rule: **never grow the always-loaded set**. A new tool gets a role;
* rarely used tools live behind a **catalogue** (`search` then `call`), with results capped at 24k characters;
* if tools exceed 30 % of the context, they are trimmed and a system note says so;
* the token/character ratio is **learned** from real timings per chat. A fixed 4 chars/token is wrong for code.

## Skills

`skills_store.py`: personal and public skills. They are **permanent** (in the fixed block, cached) or per turn
(inserted just before the last user message). A non-admin edit of a public skill creates a **revision**. The old
version stays in service until the admin validates the new one.
