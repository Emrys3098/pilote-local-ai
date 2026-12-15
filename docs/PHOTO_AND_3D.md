# Photo and 3D: how a local model learns to see, copy and model

This is the most detailed part of the training system. Principle: **the student never grades itself**. Images are
judged by **measurement** (pixels, geometry, compilers), and by a **different vision model** when taste or layout
matters.

---

## Part A. Photo and vision

### A1. Faithful copy of an application from screenshots ([`src/training/faithful_copy/`](../src/training/faithful_copy))

Problem: asked to "copy this app", Qwen produced *something related*, not a clone. Goal: same interface, same
behaviour.

**Tools given to Qwen** (`outils.py`, served as the "Faithful copy" tool server):

| Tool | What it does |
|---|---|
| `recopie_inspecter` | headless Chromium (CDP) → accessibility tree, texts, boxes, and in **blind mode** no styles and no source |
| `recopie_essayer` | plays a scenario of actions (click, type, wait, capture…) on the original and records the states |
| `recopie_pipette` ("eyedropper") | **measures from pixels**: colours, font family by **rendering candidate fonts and comparing ink**, a second sub-pixel pass, plus `forme()` for corner radius / ring / shadow (rendered on a transparent background) and italic / strike / vertical offset. 69 / 84 fonts identified exactly |
| `recopie_comparer` | **obligation register ✔/✘** (each visible text, box, colour, state) + **pixel diff** + **vision side by side** (the local model looks at both screenshots and lists the differences) |
| `recopie_methode` | the method written by the teacher (v1 → v5) |

**Score** = 0.7 × obligations + 0.3 × pixels, on hidden scenarios (`banc/scenarios.json`).

**How the teacher made the grader fair** (every change re-graded old runs; scores are kept as `score_ancien_correcteur`):

* font compared on the **rendered** family (Tahoma / Arial / Verdana all render as `sans-serif` there);
* colour and font ignored on blocks without their own text;
* Chromium `--disable-lcd-text` (grey-scale anti-aliasing, deterministic pixels);
* radius compared **as drawn** ("pill" / "ellipse" when at maximum), colour compared **as seen** (opacity blended);
* text elements matched first, then by text + box instead of `nth-of-type`. An empty table cell had shifted every match.

**Method evolution** (each version answers the regressions of the previous one):

| Version | Main change | Blind score |
|---|---|---|
| raw | — | 55 % |
| v2 | blind-mode section, eyedropper | 83 % |
| v3 | **extreme states first** (all checked, empty, error) before styling; never call a gap "noise" without a cross-check with the eyedropper | 88.9 % |
| v4 | mixed fields and labels, per-side borders, exact characters (`'` ≠ `’`, U+202F narrow space), document-size warning | 89 % (3 apps at 100 %) |
| v5 | **first copy by round 12 at the latest**, round countdown, top/bottom 1px rules | queued |

### A2. Photo recognition with open domains ([`src/training/recognition/`](../src/training/recognition))

The admin teaches Qwen to recognise **whatever they choose**: warship classes, game consoles, aircraft, coins…
on partial, blurry, black-and-white or infrared photos. A first version tied to one subject was **rejected**:
"if tomorrow I want consoles, I must be able to". So the core has **no subject at all**.

* A **domain** = `grille.json` (description, the admin's *method*, criteria: what to look at, with weights and the
  question to ask) + `reco.db` (sheets: class / model; specimens with identifiers such as hull number, serial or
  registration; reference images; corrections).
* **Scoring**: agreement +weight, contradiction −2×weight, known identifier read on the photo +12.
* **Measurement on the photo** (`reco_mesurer`): bow/stern, waterline/top, cos(angle), pinhole model → silhouette
  ratios and real length when distance and focal length are known.
* **Visual memory**: DINOv3 ViT-L embeddings (**bf16**: fp16 gives NaN), ≈ 59 img/s, index per domain, black-and-white
  query mode.
* **Collecting references**: Wikimedia Commons downloader (category search). Commons categories are noisy, so
  each image goes through **automatic annotation by the vision model** following the domain's own criteria
  (≈ 21 s/img, flag `pertinente` = relevant), a **majority vote over 20-30 images per sheet**, and admin validation.
* 20 MCP tools `reco_*`, all taking a `domaine` parameter. The `navires.json` template has 39 purely descriptive
  criteria and **zero invented country rules**: the admin adds them.

### A3. Local photo editing (Creation server, [`src/tools/creation/`](../src/tools/creation))

Qwen edits photos with tools rather than by regenerating the whole image:

* `selectionner` / `selections_image`: object masks with **SAM 3** from an English noun ("the red car");
* `retoucher_zone`: inpainting of one zone with an English instruction, quality and variants; `verrouiller_zone`
  protects what must not change; `effacer_zone`; `fusionner_versions`;
* `ouvrir_atelier`: a layered workshop with **depth from MoGe**, `extraire_calque`, `remplacer_calque`,
  `harmoniser_atelier`, editing history;
* `croquis_image` → `finaliser_croquis`: drafts **for the human to choose from**. Qwen never finalises one in
  the human's place;
* `poser_personnage`: pose control; character sheets for consistency across images.

### A4. Visual judges: the second eye

Wherever Qwen produces something visual inside Pilote, a **different** model checks it before the step may end:

* Garmin watch apps / phone apps (`garmin_critique`, `tel_critique`): **Gemma 4** judges the latest screenshots
  against the mock-up. A measured layout check (overflows, clipped text, contrast) runs first. If the judge says
  "fix", `terminer_etape` is **refused**. After 2 refusals the step goes through and the event is logged.
  **Empty captures** (< 2 KB or ≤ 3 colours) are refused.
* Web games, on the last step: a **beauty jury**. Gemma 4, or Qwen-vision in a **fresh** conversation (so it does
  not know it is judging its own game) when memory is short. This came from a run that was playable but ugly.
* Design review ([`src/tools/design/revue.py`](../src/tools/design/revue.py)): the reviewer **does not read the code**.
  It looks at the rendered app on desktop and phone, compares it with the mock-ups and `DESIGN.md`, and lists gaps
  (element, expected, observed, severity) **without giving code**. Temperature 0 and a fixed seed, so the same
  screenshot always gets the same grade. Contrast, colours, fonts, image weight and overflows are **measured** in
  the page. An unreadable answer means **UNDETERMINED**, never "validated".
* If the judge is unavailable, the step passes, but **this is written in the journal**.

---

## Part B. 3D

### B1. 3D modelling bench, Blender ([`src/training/modelisation3d/`](../src/training/modelisation3d))

Qwen models by **writing Python scripts for Blender**, run headless in a sandbox without network.

8 tasks: **gear, lidded box, threaded M8 nut, phone stand, twisted vase, low-poly tree, rigged character "walk",
chest "open"** (animated).

**Measured grader** (`mesure_blender.py`, runs *inside* Blender):

* import STL / GLB / OBJ (STL in mm, GLB in metres);
* **watertightness** (manifold edges);
* **BVH ray probes**: rays from given origins and directions must hit or miss, which checks teeth, threads,
  holes and lid clearance without comparing meshes;
* bounding boxes and proportions;
* **signed bone poses** over the frames of a named action (does the leg actually swing forward and back?);
  bone shapes created by the glTF importer are ignored;
* animated object detection.

**Vision feedback for the student** (`rendu_blender.py`, `commun3d.voir`): the `apercu` (preview) tool renders
**4 views (front, side, top, 3/4)** and a vision model describes shape, proportions and **visible defects**,
answering Qwen's precise question ("is the lid flush?"). Vision weighs 10-25 % of a task's grade. Geometry
weighs the rest.

Results (raw phase): gear 98 %, lidded box 97 %, M8 nut 99 %, phone stand 98 %, twisted vase 95 %, low-poly tree
93 %, **rigged walking character 0 %**. Rigging plus animation through scripts is still unsolved for the student.

### B2. CAD for 3D printing ([`src/training/cao/`](../src/training/cao), [`src/tools/cad_3d_printing/`](../src/tools/cad_3d_printing))

Target printer: an FDM printer (0.4 mm nozzle, 256 mm³ bed). Choice: **build123d** (Python, OpenCascade kernel). FreeCAD
is GUI-first and its Python API is verbose and fragile for an LLM. The STEP output opens in FreeCAD for the human.

**Tool server** `cao_server.py` (port 8033):

| Tool | What it does |
|---|---|
| `cao_modeliser` | runs Qwen's build123d code in **bwrap without network** (variable `piece` or `pieces`) → STEP / STL / 3MF + **measurements**, watertightness, fits-on-bed check |
| `cao_apercu` | a **numpy z-buffer renderer**: 4 orthographic views plus a scale bar. **Never Blender**, to keep the GPU memory free for the LLM |
| `cao_importer_maillage` | imports any mesh (e.g. from image→3D): repair, otherwise **voxel remesh (1/300) + Taubin smoothing**, always watertight; rotation, `couper_base_mm` (flat base), max triangles, **minimum wall thickness** (inward rays, alert < 0.8 mm) |
| `cao_fusionner` | boolean union / difference with **manifold3d**: an AI sculpture + a dimensioned base + a magnet pocket = one printable body |
| `cao_decouper` | slicing with the printer's slicer CLI (flattened printer and filament profiles) |

**CAD bench**: 6 parts (bracket, spacer, reducer, plate, enclosure, gear), graded **100 % by measurement on the STEP
file**: bounding box, volume vs reference, **material / void probe points** (`is_inside`), radii, **ring
counting for gear teeth**. `creer_taches.py` writes the statements and hidden references, then `calibrer.py`
(mandatory) fills the reference volumes. Wrong parts were tested on purpose: no fillet = 78 %, no countersink = 83 %,
17 teeth instead of 18 = 69 %. The student's sandbox only sees the CAD venv: no reference, no grader, no key.
Result: **raw 99 % → method 100 %**.

Inside Pilote ([`pilote_cao.py`](../src/tools/cad_3d_printing/pilote_cao.py)), a CAD project gets the tools
`cao_modeliser`, `cao_regarder` (previews **injected as images** into the conversation), `cao_generer_image`,
`cao_sculpter` (image→3D), `cao_importer`, `cao_fusionner`, `cao_decouper`. Real example: a magnetic **Staunton chess
set**. Six pieces with a 10×3 mm magnet under each base, a knight whose head is **AI-sculpted from an image and fused
onto the bishop's base**, and an 8×8 board in 4 dovetailed quarters (0.2 mm clearance).

### B3. Image → 3D (Creation server)

`image_vers_3d` runs a ComfyUI graph ([`graphe_image_vers_3d.json`](../src/tools/creation/graphe_image_vers_3d.json),
TRELLIS.2): background removal → structured latent → mesh with texture (2048 px, about 300k faces). Then come
`importer_dans_blender` and `publier_3d` (framed turntable render, Eevee). For printing, the result goes through
`cao_importer_maillage` (above), which always produces a watertight part. Example: a Viking axe went from image to
3D to a watertight mesh in 22 s.

### B4. Animation (Plateau, Blender), for context only

Pilote also drives a Blender animation engine (one 40 s film delivered after 307 commits). Hard rules learned:
**zero interpenetration**, a character faithful while moving, a clean image, and **look at the frames yourself before
showing them**. The animation engine itself is not published here.

---

## Why this works on one desktop

* Only one heavy model runs at a time. Rendering **pauses** the LLM server, CAD previews use numpy, and vision
  judges are small or reuse Qwen-vision.
* Every grade is **reproducible**: fixed seeds, temperature 0 for judges, deterministic Chromium text rendering,
  graders calibrated on references and deliberately broken parts.
