#!/usr/bin/env python3
"""Serveur MCP « Création » : Qwen génère lui-même images, vidéos, musiques et scènes 3D,
sans que l'utilisateur ouvre ComfyUI, ACE-Step ou Blender.

- Images : Qwen-Image 2.1 (génération et retouche), Qwen-Image-Edit 2511 (retouche photo) et FLUX.1-schnell, via l'API de ComfyUI.
- Vidéos : famille Wan (2.2 A14B fp16/fp8, 2.2 5B, 2.1 14B, 2.1 1.3B), LTX-2.5 (avec son), Kandinsky 5 Pro/Lite, via ComfyUI.
- Musique : ACE-Step (interface Gradio locale, port 7865).
- 3D : démarre Blender en arrière-plan avec le module « Blender MCP » (port 9876), puis
  publie un rendu et les fichiers de la scène.

Chaque création est un « travail » (jobs/<id>.json) : l'outil rend la main tout de suite avec un
lien vers la visionneuse de l'orchestrateur (:9090/creation/voir/<id>), qui suit l'avancement
et affiche le résultat ; le chat l'intègre directement sous le message.
"""
import hashlib
import json
import math
import os
import queue
import random
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
from datetime import datetime
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
from mcp.server.mcpserver import MCPServer

COMFY = "http://127.0.0.1:8188"
ACE = "http://127.0.0.1:7865"
ORCH_PUBLIC = "http://localhost:9090"  # le chat réécrit « localhost » avec l'adresse du navigateur
MODELS = Path("/home/user/ComfyUI/models")
COMFY_INPUT = Path("/home/user/ComfyUI/input")
COMFY_OUTPUT = Path("/home/user/ComfyUI/output")
HOME = Path(__file__).parent
JOBS = HOME / "jobs"
RESULTS = HOME / "resultats"
UPLOADS = Path("/home/user/data/open-webui/uploads")
BLENDER_PORT = 9876
GB = 1024 ** 3

JOBS.mkdir(exist_ok=True)
RESULTS.mkdir(exist_ok=True)
mcp = MCPServer("creation")

NEG_IMAGE = ("blurry, low quality, lowres, jpeg artifacts, deformed, distorted, disfigured, bad anatomy, extra fingers, "
             "missing fingers, extra limbs, watermark, signature, text artifacts, oversaturated, ugly")
# Négatif officiel de Wan (en chinois, c'est celui sur lequel le modèle a été entraîné) + équivalent anglais.
NEG_VIDEO = ("色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，最差质量，低质量，JPEG压缩残留，丑陋的，残缺的，"
             "多余的手指，画得不好的手部，画得不好的脸部，畸形的，毁容的，形态畸形的肢体，手指融合，静止不动的画面，杂乱的背景，三条腿，背景人很多，倒着走, "
             "oversaturated, overexposed, static, blurry details, subtitles, worst quality, low quality, jpeg artifacts, ugly, deformed, "
             "extra fingers, poorly drawn hands, poorly drawn face, fused fingers, messy background, three legs, walking backwards")


# ───────────────────────────── Catalogue ─────────────────────────────
def _have(*rels: str) -> bool:
    return all((MODELS / r).exists() for r in rels)


UMT5_16, UMT5_8 = "text_encoders/umt5_xxl_fp16.safetensors", "text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"
WAN21_VAE, WAN22_VAE = "vae/wan_2.1_vae.safetensors", "vae/wan2.2_vae.safetensors"
LORA = {"t2v": ("loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors", "loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors"),
        "i2v": ("loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors", "loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors")}

VIDEO_MODELS = {
    "wan22-14b-fp16": {"nom": "Wan 2.2 A14B pleine précision", "famille": "wan22", "prec": "fp16", "ram": 50, "qualite": 5, "vitesse": 1,
                       "fichiers": {"t2v": ["diffusion_models/wan2.2_t2v_high_noise_14B_fp16.safetensors", "diffusion_models/wan2.2_t2v_low_noise_14B_fp16.safetensors"],
                                    "i2v": ["diffusion_models/wan2.2_i2v_high_noise_14B_fp16.safetensors", "diffusion_models/wan2.2_i2v_low_noise_14B_fp16.safetensors"]},
                       "note": "La meilleure qualité de mouvement. Très lent sans le mode rapide."},
    "wan22-14b-fp8": {"nom": "Wan 2.2 A14B fp8", "famille": "wan22", "prec": "fp8", "ram": 28, "qualite": 5, "vitesse": 2,
                      "fichiers": {"t2v": ["diffusion_models/wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors", "diffusion_models/wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors"],
                                   "i2v": ["diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors", "diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors"]},
                      "note": "Qualité quasi identique au fp16, moitié de mémoire. Le meilleur choix par défaut."},
    "wan22-5b": {"nom": "Wan 2.2 5B", "famille": "wan22_5b", "prec": "fp16", "ram": 18, "qualite": 3, "vitesse": 4,
                 "fichiers": {"t2v": ["diffusion_models/wan2.2_ti2v_5B_fp16.safetensors"], "i2v": ["diffusion_models/wan2.2_ti2v_5B_fp16.safetensors"]},
                 "note": "Rapide, 720p, 24 images/s. Bien pour tester une idée."},
    "wan21-14b-fp16": {"nom": "Wan 2.1 14B pleine précision", "famille": "wan21", "prec": "fp16", "ram": 44, "qualite": 4, "vitesse": 1,
                       "fichiers": {"t2v": ["diffusion_models/wan2.1_t2v_14B_fp16.safetensors"], "i2v": ["diffusion_models/wan2.1_i2v_720p_14B_fp16.safetensors"]},
                       "note": "Génération précédente de Wan, solide."},
    "wan21-14b-fp8": {"nom": "Wan 2.1 14B fp8", "famille": "wan21", "prec": "fp8", "ram": 25, "qualite": 4, "vitesse": 2,
                      "fichiers": {"t2v": ["diffusion_models/wan2.1_t2v_14B_fp8_scaled.safetensors"], "i2v": ["diffusion_models/wan2.1_i2v_720p_14B_fp8_scaled.safetensors"]},
                      "note": ""},
    "wan21-1.3b": {"nom": "Wan 2.1 1.3B", "famille": "wan21", "prec": "fp16", "ram": 10, "qualite": 2, "vitesse": 5,
                   "fichiers": {"t2v": ["diffusion_models/wan2.1_t2v_1.3B_fp16.safetensors"], "i2v": []},
                   "note": "Le plus petit et le plus rapide, 480p, texte → vidéo uniquement."},
    "ltx25": {"nom": "LTX-2.5 22B distillé (int8)", "famille": "ltx25", "prec": "int8", "ram": 42, "qualite": 5, "vitesse": 4,
              "fichiers": {"t2v": ["diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors"],
                           "i2v": ["diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors"]},
              "note": "Lightricks. Vidéo AVEC LE SON (bruitages, ambiance, voix) : décris aussi les sons dans le prompt. "
                      "8 étapes + affinage ×2, 24 images/s, jusqu'à 10 s. Le plus rapide ici : 3 s en 720p avec son = 5 min (mesuré)."},
    "kandinsky5-pro": {"nom": "Kandinsky 5 Pro 19B", "famille": "kandinsky5", "prec": "bf16", "ram": 56, "qualite": 5, "vitesse": 1,
                       "fichiers": {"t2v": ["diffusion_models/kandinsky5pro_t2v_sft_5s.safetensors"],
                                    "i2v": ["diffusion_models/kandinsky5pro_i2v_sft_5s.safetensors"]},
                       "note": "Très belle image mais TRÈS lent ici : 46 min pour 1 s en 768×512 (mesuré). 5 s maximum."},
    "kandinsky5-lite": {"nom": "Kandinsky 5 Lite 2B", "famille": "kandinsky5", "prec": "bf16", "ram": 18, "qualite": 3, "vitesse": 3,
                        "fichiers": {"t2v": ["diffusion_models/kandinsky5lite_t2v_sft_5s.safetensors"],
                                     "i2v": ["diffusion_models/kandinsky5lite_i2v_5s.safetensors"]},
                        "note": "Petit modèle, 768×512, 24 images/s, 5 s maximum. Lent ici : ≈ 20 min pour 2 s (mesuré)."},
}
LTX25 = {"te": "text_encoders/gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors", "vae": "vae/ltx-2.5-video-vae-bf16.safetensors",
         "audio": "vae/ltx-2.5-audio-vae-bf16.safetensors", "up": "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors"}
KANDINSKY5 = {"te": "text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors", "clip_l": "text_encoders/clip_l.safetensors",
              "vae": "vae/hunyuan_video_vae_bf16.safetensors"}
# Négatifs des gabarits officiels (LTX-2.5) et du code de référence de Kandinsky 5.
NEG_LTX = "pc game, console game, video game, cartoon, childish, ugly, blurry, low quality, distorted, watermark, subtitles"
NEG_KANDINSKY = "Static, 2D cartoon, cartoon, 2d animation, paintings, images, worst quality, low quality, ugly, deformed, walking backwards"
IMAGE_MODELS = {
    "qwen-image": {"nom": "Qwen-Image 2.1", "ram": 34, "note": "Meilleure qualité, comprend les descriptions longues, écrit du texte lisible dans l’image, "
                   "jusqu’à 2048 px. ≈ 2 min 30 par image 1024², mesuré ici.",
                   "fichiers": ["diffusion_models/qwen_image_2.1_bf16.safetensors", "text_encoders/qwen3vl_8b_bf16.safetensors", "vae/qwen_image_2.1_vae_bf16.safetensors"]},
    "flux-schnell": {"nom": "FLUX.1-schnell", "ram": 36, "note": "Très rapide (4 étapes), bon photoréalisme, moins précis sur les longues descriptions.",
                     "fichiers": ["diffusion_models/flux1-schnell.safetensors", "text_encoders/t5xxl_fp16.safetensors", "text_encoders/clip_l.safetensors", "vae/ae.safetensors"]},
}

# Variante rapide de Qwen-Image 2.1 (croquis) : LoRA PrunaAI/P-Q-Image-2.1-Comfy v0.2, 6 étapes, programme de bruit de sa fiche.
# Banc du 05/11/2026 : 26 s au lieu de 96 s, et même image que le classique à graine égale. Le Turbo officiel (modèle complet
# ou LoRA, 34 s) composait autrement et a été supprimé.
TURBO_VARIANTES = {
    "pq6": {"nom": "Qwen-Image 2.1 + LoRA Pruna 6 étapes", "etapes": 6, "sigmas": "1.0, 0.961054, 0.918949, 0.769302, 0.545554, 0.222292, 0",
            "unet": "diffusion_models/qwen_image_2.1_bf16.safetensors", "lora": "loras/p_q_image_2.1_6_steps_v0.2_comfyui_bf16.safetensors"},
}

# Variante non censurée (FP8), hors catalogue : voir generer_image (jeton administrateur)
UC_FICHIER = "diffusion_models/qwen-image-2.1-UC-fp8.safetensors"
JETON_UC = Path(__file__).parent / "jeton_uc.txt"

EDIT_2511 = {"nom": "Qwen-Image-Edit 2511", "ram": 32,
             "fichiers": ["diffusion_models/qwen_image_edit_2511_fp8mixed.safetensors", "text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
                          "vae/qwen_image_vae.safetensors"],
             "lightning": {4: "loras/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
                           8: "loras/Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors"},
             # Version pleine précision (≈ 57 Go au lieu de 30) : utilisable depuis le plafond GPU à 105 Gio.
             "fichiers_bf16": ["diffusion_models/qwen_image_edit_2511_bf16.safetensors", "text_encoders/qwen_2.5_vl_7b.safetensors",
                               "vae/qwen_image_vae.safetensors"], "ram_bf16": 60}
EDIT_PRECISION_DEFAUT = "bf16"


def _edit_files(precision: str) -> list:
    if precision == "auto":
        precision = EDIT_PRECISION_DEFAUT
    if precision == "bf16" and _have(*EDIT_2511["fichiers_bf16"]):
        return EDIT_2511["fichiers_bf16"]
    return EDIT_2511["fichiers"]


def _video_ok(mid: str, mode: str) -> bool:
    m = VIDEO_MODELS[mid]
    f = m["fichiers"].get(mode) or []
    if not f:
        return False
    if m["famille"] == "ltx25":
        return _have(*f, *LTX25.values())
    if m["famille"] == "kandinsky5":
        return _have(*f, *KANDINSKY5.values())
    extra = [WAN22_VAE, UMT5_8] if m["famille"] == "wan22_5b" else [WAN21_VAE, UMT5_16 if m["prec"] == "fp16" and _have(UMT5_16) else UMT5_8]
    if m["famille"] == "wan21" and mode == "i2v":
        extra.append("clip_vision/clip_vision_h.safetensors")
    return _have(*f, *extra)


def _mem_available_gb() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024 / GB
    return 0.0


def _free_for(need_gb: float) -> float:
    """Mémoire libre ; si elle ne suffit pas, décharge d'abord les modèles que ComfyUI garde en
    cache (mémoire unifiée : ses chiffres de « VRAM » incluent aussi Qwen, inutilisables ici)."""
    free = _mem_available_gb()
    if need_gb > free - 6 and not _pending:
        _free_comfy()
        time.sleep(3)
        free = _mem_available_gb()
    return free


def _liberable_par_pause() -> float:
    """29/11/2026 : mémoire que la mise en pause de Qwen va rendre (les vidéos sont « exclusives » : Qwen est arrêté avant
    le calcul). Sans ce compte, Wan 2.2 A14B / LTX-2.5 étaient refusés dès que Qwen était chargé (≈ 67 Go)."""
    if not _halogen_up():
        return 0.0
    try:
        r = subprocess.run(["ps", "-C", "flash_serve", "-o", "rss="], capture_output=True, text=True, timeout=5)
        return sum(int(x) for x in r.stdout.split()) / 1048576
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


@mcp.tool()
def catalogue_creation() -> str:
    """Liste ce qui peut être créé ici et avec quels modèles : à appeler AVANT de générer, pour
    choisir le modèle adapté (installé, assez de mémoire libre, qualité ou vitesse voulue).
    Donne aussi la mémoire libre en ce moment."""
    free = _mem_available_gb()
    out = {"memoire_libre_go": round(free, 1),
           "regle": "Choisis un modèle dont ram_go < memoire_libre_go - 6 (Qwen, toi, reste chargé pendant la génération). Les modèles d'image/vidéo "
              "gardés en cache par ComfyUI sont déchargés automatiquement si la place manque.",
           "images": [{"id": k, **{x: v[x] for x in ("nom", "note")}, "ram_go": v["ram"], "installe": _have(*v["fichiers"])} for k, v in IMAGE_MODELS.items()],
           "retouche_image": {
               "edit-2511": {"nom": EDIT_2511["nom"], "installe": _have(*EDIT_2511["fichiers"]), "ram_go": EDIT_2511["ram"],
                             "note": "Modèle dédié à la retouche photo (défaut) : garde les visages, les produits et le reste de l’image, "
                                     "jusqu’à 3 images (ex. « mets la veste de l’image 2 à la personne de l’image 1 »). "
                                     "rapide=True (défaut) : 4 étapes Lightning ; rapide=False : 40 étapes, meilleure finesse, ≈ 10 × plus long."},
               "qwen-image-2.1": {"nom": "Qwen-Image 2.1 Edit", "installe": _have(*IMAGE_MODELS["qwen-image"]["fichiers"]),
                                  "note": "Le modèle de génération sait aussi retoucher (jusqu’à 2048 px)."}},
           "videos": [{"id": k, "nom": v["nom"], "note": v["note"], "ram_go": v["ram"], "qualite_sur_5": v["qualite"], "vitesse_sur_5": v["vitesse"],
                       "texte_vers_video": _video_ok(k, "t2v"), "image_vers_video": _video_ok(k, "i2v")} for k, v in VIDEO_MODELS.items()],
           "video_mode_rapide": "rapide=True (Wan 2.2 A14B seulement, si les LoRA 4 étapes sont installés) : ≈ 5 × plus rapide, qualité un peu moindre. "
                                f"LoRA installés : {_have(*LORA['t2v'], *LORA['i2v'])}",
           "musique": {"id": "ace-step", "installe": _ace_up(), "note": "Chanson complète avec paroles (ou instrumental), jusqu'à 4 min. Styles en tags anglais."},
           "3d": {"personnage_creature_objet": "image_vers_3d(image) — IA spécialisée (Pixal3D / TRELLIS 2) : vrai modèle texturé .glb "
                                               "depuis UNE image (en générer une d'abord avec generer_image si besoin : sujet entier, fond blanc, de face), "
                                               "puis importer_dans_blender(id) et publier_3d. Ne JAMAIS modéliser un personnage avec des primitives.",
                  "installe": {m: _have(f, *COMMUNS_3D) for m, f in MODELES_3D.items()},
                  "scene_geometrique": "ouvrir_blender puis blender_execute_code (architecture, objets simples, décor), puis publier_3d."},
           "temps_indicatifs": "Mesuré ici : image Qwen 1024² ≈ 2 min 30 ; image FLUX ≈ 1 min 45 ; musique ACE-Step 20 s ≈ 4 min 40 ; "
                               "vidéo Wan 2.2 5B de 2 s en 720p ≈ 15 min. Les vidéos A14B sont bien plus longues (estimées, pas encore mesurées). "
                               "Pendant une vidéo, une image Qwen-Image ou une retouche, toi (Qwen) es mis en pause : propose des durées courtes."}
    return json.dumps(out, ensure_ascii=False, indent=1)


# ───────────────────────────── Travaux ─────────────────────────────
def _job_new(kind: str, **meta) -> dict:
    jid = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    job = {"id": jid, "type": kind, "etat": "en_attente", "cree": time.time(), "fichiers": [], **meta}
    _job_save(job)
    return job


def _job_save(job: dict) -> None:
    tmp = JOBS / (job["id"] + ".json.tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1))
    tmp.replace(JOBS / (job["id"] + ".json"))


def _job_load(jid: str) -> dict | None:
    p = JOBS / (Path(jid).name + ".json")
    return json.loads(p.read_text()) if p.exists() else None


def _link(job: dict) -> str:
    return f"{ORCH_PUBLIC}/creation/voir/{job['id']}"


def _reply(job: dict, extra: str = "") -> str:
    if _exclusive(job):
        extra += (" IMPORTANT : cette création est lourde, tu (Qwen) vas être mis en pause dès la fin de ta réponse pour lui laisser toute la "
                  "mémoire, puis relancé automatiquement. Termine ta réponse MAINTENANT, en une ou deux phrases, sans appeler attendre_resultat ni "
                  "d'autre outil : donne le lien, la durée estimée, et préviens que l'IA sera indisponible pendant la génération (une fenêtre "
                  "l'annonce aussi à tout le monde) et qu'elle revient toute seule.")
    return json.dumps({"id": job["id"], "etat": job["etat"], "position_file": job.get("position"), "lien": _link(job),
                       "consigne": "Donne ce lien tel quel à l'utilisateur (il s'affiche en visionneuse dans le chat). "
                                   "Appelle attendre_resultat(id) pour savoir quand c'est prêt et vérifier le résultat." + extra,
                       "estimation_s": job.get("estimation_s")}, ensure_ascii=False)


# Une seule création à la fois : ComfyUI, ACE-Step et Qwen se partagent le même pool de mémoire
# GPU (≈ 62 Go, dont ≈ 29 Go pour Qwen), deux créations simultanées finissent en « out of memory ».
_queue: "queue.Queue[tuple[str, tuple]]" = queue.Queue()
_pending: list[str] = []
_last_model = [""]


def _enqueue(job: dict, task: tuple) -> None:
    _pending.append(job["id"])
    job["position"] = len(_pending)
    _job_save(job)
    _queue.put((job["id"], task))


# ── Pause de Qwen pendant les créations lourdes ──
# Qwen (Halogen) occupe ≈ 29 Go du pool GPU de 62 Go : vidéos et Qwen-Image (génération ou retouche) n’y tiennent pas à côté.
# Pour ces travaux, on attend la fin de la réponse en cours, on arrête Halogen, on génère, puis on le
# relance. pause_ia.json est lu par l'orchestrateur (réponse « IA en pause » au chat) et par le chat
# (fenêtre d'avertissement + bandeau).
PAUSE_FILE = HOME / "pause_ia.json"
HALOGEN_UNIT = "halogen-flash"
HALOGEN_MODELS = "http://127.0.0.1:8731/v1/models"
ORCH_LOCAL = "http://127.0.0.1:9090"


def _exclusive(job: dict) -> bool:
    # Qwen-Image (≈ 40 Go chargés) ne tient pas à côté de Qwen : la génération du 27/10 a gelé Halogen.
    # Depuis le 31/10, par sécurité (demande de l'utilisateur) : TOUTE image (génération ou retouche, FLUX compris)
    # et l'image → 3D (Pixal3D / TRELLIS 2, ≈ 15 Go + calculs lourds) mettent aussi Qwen en pause.
    if job.get("type") in ("video", "image", "analyse_video"):   # 23/11 : Qwen3-VL / Qwen3-Omni ne tiennent pas à côté de Qwen
        return True
    if job.get("type") == "3d" and job.get("modele") != "Blender":
        return True
    return job.get("modele", "").startswith("Qwen-Image")


def _pause_set(job: dict, etape: str) -> None:
    now = time.time()
    p = {"actif": True, "etape": etape, "job": job["id"], "type": job["type"], "titre": job.get("prompt_fr") or job.get("prompt", "")[:80],
         "modele": job.get("modele"), "lien": "/creation/voir/" + job["id"], "debut": now,
         "fin_estimee": now + (job.get("estimation_s") or 300) + 120}
    if PAUSE_FILE.exists():
        old = json.loads(PAUSE_FILE.read_text())
        p["debut"] = old.get("debut", now)
    tmp = PAUSE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(p, ensure_ascii=False))
    tmp.replace(PAUSE_FILE)


def _halogen_up() -> bool:
    try:
        return requests.get(HALOGEN_MODELS, timeout=3).status_code == 200
    except requests.RequestException:
        return False


def _wait_chat_idle(max_s: int = 240) -> None:
    """Attend que plus aucune réponse de Qwen ne soit en cours (celle qui a lancé la création se termine)."""
    t0, calm = time.time(), 0
    while time.time() - t0 < max_s:
        try:
            busy = requests.get(ORCH_LOCAL + "/halogen/activite", timeout=3).json().get("en_cours", 0)
        except (requests.RequestException, ValueError):
            busy = 0
        calm = calm + 1 if not busy else 0
        if calm >= 4:
            return
        time.sleep(2)


def _qwen_stop(job: dict) -> None:
    _pause_set(job, "arret_qwen")
    subprocess.run(["systemctl", "--user", "stop", HALOGEN_UNIT], timeout=180)
    _restart_comfy()  # repartir d'un ComfyUI vierge, qui voit alors toute la mémoire rendue par Qwen


def _qwen_start() -> None:
    if PAUSE_FILE.exists():
        p = json.loads(PAUSE_FILE.read_text())
        p["etape"] = "redemarrage_qwen"
        PAUSE_FILE.write_text(json.dumps(p, ensure_ascii=False))
    # ComfyUI garde 15 à 20 Go de poids en mémoire vive même après /free : seul un redémarrage les rend.
    # Sans ça, Qwen redémarre sur une mémoire saturée et le noyau passe son temps à compacter (Qwen figé).
    _restart_comfy()
    # Même compaction mémoire que l'orchestrateur après DeepSeek : évite des démarrages de plusieurs minutes.
    subprocess.run(["sudo", "-n", "/usr/local/bin/compact-memory.sh"], timeout=60, capture_output=True)
    subprocess.run(["systemctl", "--user", "start", HALOGEN_UNIT], timeout=180)
    for _ in range(300):
        if _halogen_up():
            break
        time.sleep(2)
    PAUSE_FILE.unlink(missing_ok=True)


def _next_is_exclusive() -> bool:
    # 18/11/2026 (bibliothèque, relecture E09) : on regarde par-dessus les agrandissements en attente (travaux légers
    # de quelques secondes) : file image → agrandissement → image = UNE seule pause de Qwen, pas un arrêt/relance de plus.
    for jid in _pending[1:]:
        nxt = _job_load(jid)
        if nxt and nxt.get("type") == "agrandissement":
            continue
        return bool(nxt and _exclusive(nxt))
    return False


def _garder_pause(job: dict, paused_here: bool) -> bool:
    """Fin d'un travail : Qwen reste en pause si un travail exclusif suit (par-dessus les agrandissements). Un
    agrandissement qui a tourné PENDANT une pause la garde aussi (sinon il relancerait Qwen juste avant l'image suivante)."""
    return (paused_here or job.get("type") == "agrandissement") and _next_is_exclusive()


# ── Arrêt d'une création par l'utilisateur (bouton ⏹ de la visionneuse) ──
# L'orchestrateur dépose jobs/<id>.annuler et interrompt ComfyUI ; ici, la file saute le travail ou l'arrête.
class _Annulee(Exception):
    pass


def _annule(jid: str) -> bool:
    return (JOBS / f"{jid}.annuler").exists()


def _comfy_interrompre(prompt_id: str) -> None:
    try:
        q = requests.get(COMFY + "/queue", timeout=5).json()
        if any(item[1] == prompt_id for item in q.get("queue_running", [])):
            requests.post(COMFY + "/interrupt", json={"prompt_id": prompt_id}, timeout=10)
        requests.post(COMFY + "/queue", json={"delete": [prompt_id]}, timeout=10)
    except (requests.RequestException, ValueError):
        pass


# Tenu pendant tout le travail sur ComfyUI (arrêt de Qwen, génération, relance) : la veille mémoire ne redémarre
# jamais ComfyUI au milieu d'une création, mais peut agir pendant que la file attend la fin d'une réponse de Qwen.
_verrou_comfy = threading.Lock()


def _worker() -> None:
    while True:
        jid, (kind, payload) = _queue.get()
        job = _job_load(jid)
        paused_here = False
        lourd = kind in ("comfy", "analyse") and _exclusive(job)
        if lourd and not _annule(jid) and _halogen_up():
            _pause_set(job, "attente_fin_reponse")
            _wait_chat_idle()
        with _verrou_comfy:
            try:
                if _annule(jid):
                    raise _Annulee
                if lourd:
                    if _halogen_up():
                        _qwen_stop(job)
                    _pause_set(job, "generation")
                    paused_here = True
                if _annule(jid):   # arrêtée pendant la mise en pause de Qwen
                    raise _Annulee
                # Changer de modèle : on vide d'abord le cache de ComfyUI pour lui laisser toute la place.
                if kind == "ace" or job.get("modele") != _last_model[0]:
                    _free_comfy()
                    # Après un échec, ComfyUI garde parfois de la mémoire GPU que /free ne rend pas :
                    # seul un redémarrage la libère (≈ 15 s, rien d'autre n'est en cours puisque la file est unique).
                    if kind == "comfy" and _gpu_free_gb() < 12:
                        _restart_comfy()
                _last_model[0] = job.get("modele", "")
                if kind == "comfy":
                    _comfy_run(job, payload)
                elif kind == "voix":
                    _voix_run(job, payload)
                elif kind == "analyse":
                    _analyse_run(job, payload)
                else:
                    _ace_run(job, payload)
            except _Annulee:
                job = _job_load(jid) or job
                job.update(etat="annule", erreur="Arrêtée par l'utilisateur.", fin=time.time(), position=0)
                _job_save(job)
                _last_model[0] = ""   # la génération interrompue a pu laisser ComfyUI à moitié chargé
            except Exception as e:  # noqa: BLE001 — l'échec doit remonter dans la visionneuse, pas tuer la file
                job.update(etat="erreur", erreur=str(e)[:1500], fin=time.time())
                _job_save(job)
            finally:
                # Plusieurs créations lourdes à la suite : Qwen reste en pause jusqu'à la dernière.
                if PAUSE_FILE.exists() and not _garder_pause(job, paused_here):
                    try:
                        if not paused_here and _halogen_up():
                            PAUSE_FILE.unlink(missing_ok=True)   # arrêtée avant même la mise en pause de Qwen
                        else:
                            _qwen_start()
                    except Exception as e:  # noqa: BLE001
                        print("[creation] relance de Qwen impossible :", e, flush=True)
                elif kind == "comfy" and not PAUSE_FILE.exists() and not _halogen_up():
                    # Qwen est tombé pendant une création légère : la mémoire gardée par ComfyUI l'empêcherait
                    # de redémarrer (il refuse sous 16 Go libres et boucle sans fin).
                    _restart_comfy()
                    subprocess.run(["sudo", "-n", "/usr/local/bin/compact-memory.sh"], timeout=60, capture_output=True)
                _pending.remove(jid)
                for i, other in enumerate(_pending):
                    o = _job_load(other)
                    if o:
                        o["position"] = i + 1
                        _job_save(o)


def _comfy_run(job: dict, graph: dict) -> None:
    r = requests.post(COMFY + "/prompt", json={"prompt": graph, "client_id": "creation-" + job["id"]}, timeout=30)
    d = r.json()
    if r.status_code != 200 or d.get("node_errors"):
        job.update(etat="erreur", erreur="ComfyUI a refusé la chaîne : " + json.dumps(d.get("node_errors") or d, ensure_ascii=False)[:1500])
        _job_save(job)
        return
    job.update(etat="en_cours", prompt_id=d["prompt_id"], debut=time.time(), position=0)
    _job_save(job)
    lost = 0
    while job["etat"] == "en_cours":
        time.sleep(2)
        if _annule(job["id"]):
            _comfy_interrompre(job["prompt_id"])
            raise _Annulee
        job = _comfy_refresh(job)
        # Ni dans la file ni dans l'historique : ComfyUI a redémarré en cours de route (plantage).
        lost = lost + 1 if job["etat"] == "en_cours" and not _comfy_knows(job["prompt_id"]) else 0
        if lost >= 10:
            job.update(etat="erreur", fin=time.time(), erreur="ComfyUI s'est arrêté pendant la création (le plus souvent : mémoire GPU insuffisante, "
                       "Qwen et ComfyUI se partagent ≈ 62 Go). Réessaie avec un modèle plus léger, une taille plus petite ou une durée plus courte.")
            _job_save(job)


def _comfy_knows(prompt_id: str) -> bool:
    try:
        q = requests.get(COMFY + "/queue", timeout=5).json()
        if any(item[1] == prompt_id for item in q.get("queue_running", []) + q.get("queue_pending", [])):
            return True
        return bool(requests.get(f"{COMFY}/history/{prompt_id}", timeout=5).json())
    except (requests.RequestException, ValueError):
        return True  # ComfyUI injoignable (en train de redémarrer) : on attend encore


def _comfy_refresh(job: dict) -> dict:
    """Met à jour un travail ComfyUI depuis l'historique (terminé / erreur)."""
    if job.get("etat") not in ("en_cours", "en_attente") or not job.get("prompt_id"):
        return job
    try:
        h = requests.get(f"{COMFY}/history/{job['prompt_id']}", timeout=10).json().get(job["prompt_id"])
    except (requests.RequestException, ValueError):
        return job
    if not h:
        return job
    st = h.get("status", {})
    if st.get("status_str") == "error" and _annule(job["id"]):
        job.update(etat="annule", erreur="Arrêtée par l'utilisateur.", fin=time.time())
    elif st.get("status_str") == "error":
        msgs = [m for m in st.get("messages", []) if m[0] == "execution_error"]
        err = msgs[0][1].get("exception_message", "erreur") if msgs else "erreur inconnue"
        job.update(etat="erreur", erreur=str(err)[:1500], fin=time.time())
    elif st.get("completed"):
        files = []
        for out in h.get("outputs", {}).values():
            # images / gifs / vidéos / modèles 3D (SaveGLB) : toute liste de fichiers enregistrés en sortie
            for liste in out.values():
                for it in liste if isinstance(liste, list) else []:
                    if isinstance(it, dict) and it.get("filename") and it.get("type") == "output":
                        files.append(str(COMFY_OUTPUT / it.get("subfolder", "") / it["filename"]))
        if job.get("croquis") or job.get("agrandi"):  # …_croquis1_… / …_agrandi1_… : l'ordre des fichiers est celui des numéros
            import re
            files.sort(key=lambda f: int(m.group(1)) if (m := re.search(r"_(?:croquis|agrandi)(\d+)_", Path(f).name)) else 0)
        job.update(etat="termine", fichiers=files, fin=time.time())
        if job.get("post"):
            try:
                _post_traiter(job)
            except Exception as e:  # noqa: BLE001 — on garde le résultat brut plutôt que rien
                job["erreur_post"] = f"{type(e).__name__}: {e}"[:500]
        if job["type"] == "video":
            _free_comfy()  # les modèles vidéo occupent 20 à 60 Go : on rend la mémoire tout de suite
            _last_model[0] = ""
    _job_save(job)
    return job


def _gpu_free_gb() -> float:
    try:
        return requests.get(COMFY + "/system_stats", timeout=5).json()["devices"][0]["vram_free"] / GB
    except (requests.RequestException, KeyError, IndexError, ValueError):
        return 0.0


def _restart_comfy() -> None:
    subprocess.run(["systemctl", "--user", "restart", "comfyui"], timeout=120)
    for _ in range(90):
        time.sleep(2)
        try:
            if requests.get(COMFY + "/system_stats", timeout=3).ok:
                return
        except requests.RequestException:
            pass


def _free_comfy() -> None:
    try:
        requests.post(COMFY + "/free", json={"unload_models": True, "free_memory": True}, timeout=20)
    except requests.RequestException:
        pass


def _chemin_image(src: str) -> Path:
    """Chemin réel d'une image : id de création (« id » ou « id#2 » pour la 2e variante), chemin, ou nom de fichier
    envoyé dans le chat."""
    path = None
    jid, _, rang = (src or "").partition("#")
    job = _job_load(jid) if jid and "/" not in jid else None
    if job and job.get("fichiers"):
        i = int(rang) - 1 if rang.isdigit() else 0
        path = Path(job["fichiers"][min(max(i, 0), len(job["fichiers"]) - 1)])
    elif src and Path(src).is_file():
        path = Path(src)
    elif src:
        hits = sorted(UPLOADS.glob("*" + Path(src).name), key=lambda p: p.stat().st_mtime, reverse=True)
        path = hits[0] if hits else None
    if not path or not path.is_file():
        raise FileNotFoundError(f"Image introuvable : {src!r}. Utilise images_recentes() pour trouver le bon chemin.")
    return path


def _upload_input(src: str) -> str:
    """Copie une image (chemin, id de création précédente, nom de fichier envoyé dans le chat)
    dans le dossier d'entrée de ComfyUI et renvoie son nom."""
    path = _chemin_image(src)
    COMFY_INPUT.mkdir(exist_ok=True)
    name = "creation_" + uuid.uuid4().hex[:8] + path.suffix.lower()
    shutil.copy(path, COMFY_INPUT / name)
    return name


# Qwen-Image-Edit ne lit que 2 images de référence : au-delà, la 1re reste « image 2 » et toutes les autres sont
# réunies en une planche (grille de vignettes) qui devient « image 3 ». L'utilisateur peut en donner autant qu'il veut.
REFERENCES_MAX = 120


def _planche(sources: list[str]) -> str:
    ims = []
    for src in sources[:REFERENCES_MAX]:
        im = Image.open(_chemin_image(src))
        im.draft("RGB", (512, 512))
        ims.append(im.convert("RGB"))
    col = math.ceil(math.sqrt(len(ims)))
    lig = math.ceil(len(ims) / col)
    case = max(96, 1024 // col)
    planche = Image.new("RGB", (col * case, lig * case), "white")
    for i, im in enumerate(ims):
        im.thumbnail((case - 8, case - 8))
        planche.paste(im, ((i % col) * case + (case - im.width) // 2, (i // col) * case + (case - im.height) // 2))
    COMFY_INPUT.mkdir(exist_ok=True)
    nom = "creation_planche_" + uuid.uuid4().hex[:8] + ".png"
    planche.save(COMFY_INPUT / nom)
    return nom


def _references(images_reference: list[str] | None) -> tuple[list[str], str]:
    """Images de référence → (noms dans le dossier d'entrée de ComfyUI, 2 au plus ; phrase à ajouter à la consigne)."""
    refs = [r for r in (images_reference or []) if r]
    if len(refs) <= 2:
        return [_upload_input(r) for r in refs], ""
    return [_upload_input(refs[0]), _planche(refs[1:])], (
        f" Image 3 is a contact sheet of {min(len(refs) - 1, REFERENCES_MAX)} more reference examples of the same kind: "
        "take inspiration from what they have in common (shape, materials, colors, details), do not copy the grid layout.")


@mcp.tool()
def images_recentes(nombre: int = 15) -> str:
    """Images disponibles comme point de départ (retouche, image → vidéo) : images envoyées par
    l'utilisateur dans le chat et images créées précédemment. Donne le chemin à utiliser."""
    items = []
    for p in UPLOADS.glob("*") if UPLOADS.exists() else []:
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            items.append((p.stat().st_mtime, "envoyée dans le chat", str(p)))
    for j in JOBS.glob("*.json"):
        d = json.loads(j.read_text())
        for f in d.get("fichiers", []):
            if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                items.append((d.get("fin", d["cree"]), "créée (" + d.get("prompt_fr", d.get("prompt", ""))[:60] + ")", f))
    items.sort(reverse=True)
    return json.dumps([{"date": datetime.fromtimestamp(t).strftime("%d/%m %H:%M"), "origine": o, "chemin": c} for t, o, c in items[:nombre]], ensure_ascii=False, indent=1)


def _te_device() -> str:
    """L'encodeur de texte ne sert qu'une fois par création, mais ComfyUI le garde sur le GPU pendant tout le
    calcul : tant que le plafond GPU est bas (≈ 62 Go dont ≈ 29 Go pour Qwen), on l'exécute sur le processeur
    pour laisser cette place au modèle d'image ou de vidéo."""
    try:
        total = requests.get(COMFY + "/system_stats", timeout=5).json()["devices"][0]["vram_total"] / GB
    except (requests.RequestException, KeyError, IndexError, ValueError):
        return "cpu"
    return "default" if total > 90 else "cpu"


def _seed(graine: int) -> int:
    return graine if graine and graine > 0 else random.randint(1, 2 ** 48)


def _round16(v: int) -> int:
    return max(256, int(round(v / 16)) * 16)


# ───────────────────────────── Images ─────────────────────────────
@mcp.tool()
def generer_image(prompt_anglais: str, prompt_negatif_anglais: str = "", modele: str = "qwen-image", largeur: int = 1024, hauteur: int = 1024,
                  etapes: int = 0, graine: int = 0, nombre: int = 1, demande_utilisateur: str = "", jeton: str = "", variante: str = "",
                  ignorer_personnages: bool = False) -> str:
    """Génère une ou plusieurs images. Le prompt DOIT être en anglais, détaillé (sujet, style, lumière,
    cadrage, couleurs, ambiance). modele : qwen-image (meilleur, texte lisible) ou flux-schnell (rapide).
    largeur/hauteur : multiples de 16, ex. 1024x1024, 1344x768 (paysage), 768x1344 (portrait), max 2048.
    etapes : 0 = réglage conseillé (25 Qwen, 4 FLUX). graine : 0 = au hasard (sinon reproductible).
    nombre : 1 à 4 variantes. demande_utilisateur : la demande d'origine en français (affichée).
    variante : laisser vide (réglage de banc d'essai, réservé aux tests).
    PERSONNAGE ENREGISTRÉ (personnage_fiche) : jamais ici — dessiner_personnage part de son image de référence.
    ignorer_personnages=True seulement si l'image ne le montre pas vraiment (simple mention du nom)."""
    if not ignorer_personnages:
        nommes = _personnages_nommes(f"{prompt_anglais} {demande_utilisateur}")
        if nommes:
            noms = ", ".join(p["nom"] for p in nommes)
            return (f"Refusé : {noms} a une fiche de personnage avec une image de référence. Une description seule le "
                    f"redessinerait autrement (visage, coiffure, couleurs). Utilise dessiner_personnage(\"{nommes[0]['nom']}\", "
                    "consigne_anglais) — ou ignorer_personnages=True si l'image ne le montre pas.")
    return _generer_image(prompt_anglais, prompt_negatif_anglais, modele, largeur, hauteur, etapes, graine, nombre, demande_utilisateur, jeton, variante)


def _generer_image(prompt_anglais: str, prompt_negatif_anglais: str = "", modele: str = "qwen-image", largeur: int = 1024, hauteur: int = 1024,
                   etapes: int = 0, graine: int = 0, nombre: int = 1, demande_utilisateur: str = "", jeton: str = "", variante: str = "",
                   meta: dict | None = None) -> str:
    # « qwen-image-uc » : Qwen-Image 2.1 Uncensored (FP8), réservé à l'administrateur. L'outil ne sait pas quel compte
    # parle (le relais mcpo ne transmet pas l'identité) : l'orchestrateur ne donne le jeton qu'aux conversations admin.
    uc = modele == "qwen-image-uc"
    if uc:
        attendu = JETON_UC.read_text().strip() if JETON_UC.is_file() else ""
        if not attendu or jeton.strip() != attendu:
            return "Modèle inconnu : qwen-image-uc. Choix : " + ", ".join(IMAGE_MODELS)
        if not _have(UC_FICHIER, *IMAGE_MODELS["qwen-image"]["fichiers"][1:]):
            return "Qwen-Image 2.1 Uncensored n'est pas installé."
        modele = "qwen-image"
    elif modele not in IMAGE_MODELS:
        return f"Modèle inconnu : {modele}. Choix : {', '.join(IMAGE_MODELS)}"
    if not uc and not _have(*IMAGE_MODELS[modele]["fichiers"]):
        return f"{IMAGE_MODELS[modele]['nom']} n'est pas installé."
    w, h, n = _round16(min(largeur, 2048)), _round16(min(hauteur, 2048)), max(1, min(nombre, 4))
    seed = _seed(graine)
    neg = prompt_negatif_anglais or NEG_IMAGE
    var = TURBO_VARIANTES.get(variante) if modele == "qwen-image" and variante and not uc else None
    if variante and var is None and variante != "cache":
        return f"Variante inconnue : {variante}. Choix : cache, {', '.join(TURBO_VARIANTES)}"
    if var and not _have(var["unet"], *([var["lora"]] if var.get("lora") else [])):
        return f"La variante {variante} n'est pas installée."
    if modele == "qwen-image" and var:
        # Variantes rapides (croquis) : 8 ou 6 étapes, cfg 1, programme de bruit fixe (gabarits officiels ComfyUI / Pruna).
        steps = var["etapes"]
        g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": Path(var["unet"]).name, "weight_dtype": "default"}},
             "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_8b_bf16.safetensors", "type": "qwen_image", "device": _te_device()}},
             "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
             "4": {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["2", 0], "prompt": prompt_anglais, "negative_prompt": "", "resolution": max(w, h)}},
             "5": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": n}},
             "9": {"class_type": "ManualSigmas", "inputs": {"sigmas": var["sigmas"]}},
             "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
             "11": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
             "12": {"class_type": "CFGGuider", "inputs": {"model": ["1c", 0], "positive": ["4", 0], "negative": ["4", 1], "cfg": 1}},
             "6": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["11", 0], "guider": ["12", 0], "sampler": ["10", 0], "sigmas": ["9", 0], "latent_image": ["5", 0]}},
             "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["3", 0]}}}
        src = ["1", 0]
        if var.get("lora"):
            g["1l"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": src, "lora_name": Path(var["lora"]).name, "strength_model": 1.0}}
            src = ["1l", 0]
        g["1c"] = {"class_type": "QwenImage21Cache", "inputs": {"model": src, "device": "auto", "dtype": "default"}}
        est = 150 * (w * h / 1024 ** 2) * n * steps / 25
    elif modele == "qwen-image":
        steps = etapes or 25
        unet = Path(UC_FICHIER).name if uc else "qwen_image_2.1_bf16.safetensors"
        g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
             "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_8b_bf16.safetensors", "type": "qwen_image", "device": _te_device()}},
             "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
             "4": {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["2", 0], "prompt": prompt_anglais, "negative_prompt": neg, "resolution": max(w, h)}},
             "5": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": n}},
             "6": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["4", 0], "negative": ["4", 1], "latent_image": ["5", 0], "seed": seed,
                                                         "steps": steps, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}},
             "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["3", 0]}}}
        if variante == "cache":  # cache du préfixe texte (gabarit officiel ComfyUI) : à mesurer avant d'en faire le réglage par défaut
            g["1c"] = {"class_type": "QwenImage21Cache", "inputs": {"model": ["1", 0], "device": "auto", "dtype": "default"}}
            g["6"]["inputs"]["model"] = ["1c", 0]
        est = 150 * (w * h / 1024 ** 2) * n * steps / 25
    else:
        steps = etapes or 4
        g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "flux1-schnell.safetensors", "weight_dtype": "default"}},
             "2": {"class_type": "DualCLIPLoader", "inputs": {"clip_name1": "clip_l.safetensors", "clip_name2": "t5xxl_fp16.safetensors", "type": "flux", "device": _te_device()}},
             "3": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
             "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt_anglais}},
             "4n": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": ""}},
             "5": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": n}},
             "6": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["4", 0], "negative": ["4n", 0], "latent_image": ["5", 0], "seed": seed,
                                                         "steps": steps, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}},
             "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["3", 0]}}}
        est = 40 * (w * h / 1024 ** 2) * n
    nom_modele = "Qwen-Image 2.1 Uncensored" if uc else IMAGE_MODELS[modele]["nom"]
    if var:
        nom_modele = var["nom"]
    elif variante == "cache":
        nom_modele += " (cache)"
    job = _job_new("image", modele=nom_modele, prompt=prompt_anglais, negatif=neg if modele == "qwen-image" and not var else "",
                   prompt_fr=demande_utilisateur, reglages={"taille": f"{w}×{h}", "etapes": steps, "graine": seed, "nombre": n, **({"variante": variante} if variante else {})},
                   estimation_s=round(est), **(meta or {}))
    g["8"] = {"class_type": "SaveImage", "inputs": {"images": ["7", 0], "filename_prefix": "creation/" + job["id"]}}
    _enqueue(job, ("comfy", g))
    return _reply(job)


@mcp.tool()
def croquis_image(prompt_anglais: str, largeur: int = 1024, hauteur: int = 1024, nombre: int = 4, demande_utilisateur: str = "") -> str:
    """CROQUIS RAPIDES : plusieurs propositions d'image en ≈ 26 s chacune (au lieu de ≈ 1 min 40 pour une image finale), pour
    choisir la composition AVANT de payer la qualité finale. À utiliser quand la demande est vague ou ouverte (« une affiche
    pour… », « un personnage qui… ») ou quand l'utilisateur veut voir des pistes. Le prompt DOIT être en anglais et détaillé.
    nombre : 2 à 6 croquis (graines différentes), numérotés 1, 2, 3… dans l'ordre de la visionneuse.
    Les croquis sont déjà de bonne qualité. Ensuite : finaliser_croquis(id, numero) redessine le croquis choisi en qualité
    finale ; c'est pratiquement la même image (même graine), avec des détails plus soignés."""
    var = TURBO_VARIANTES["pq6"]
    if not _have(*IMAGE_MODELS["qwen-image"]["fichiers"], var["lora"]):
        return "Les croquis ne sont pas disponibles (Qwen-Image 2.1 ou le LoRA Pruna manque)."
    w, h, n = _round16(min(largeur, 2048)), _round16(min(hauteur, 2048)), max(2, min(nombre, 6))
    graines = [random.randint(1, 2 ** 48) for _ in range(n)]
    g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": Path(IMAGE_MODELS["qwen-image"]["fichiers"][0]).name, "weight_dtype": "default"}},
         "1l": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": Path(var["lora"]).name, "strength_model": 1.0}},
         "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_8b_bf16.safetensors", "type": "qwen_image", "device": _te_device()}},
         "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
         "4": {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["2", 0], "prompt": prompt_anglais, "negative_prompt": "", "resolution": max(w, h)}},
         "5": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
         "9": {"class_type": "ManualSigmas", "inputs": {"sigmas": var["sigmas"]}},
         "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
         "12": {"class_type": "CFGGuider", "inputs": {"model": ["1l", 0], "positive": ["4", 0], "negative": ["4", 1], "cfg": 1}}}
    job = _job_new("image", modele="Croquis (Qwen-Image 2.1 + Pruna 6 étapes)", prompt=prompt_anglais, prompt_fr=demande_utilisateur, croquis=True,
                   reglages={"taille": f"{w}×{h}", "etapes": var["etapes"], "nombre": n, "graines": graines},
                   estimation_s=round(20 + 26 * n * (w * h / 1024 ** 2)))
    # Une branche par croquis (une graine chacune) : finaliser_croquis refait exactement la même graine en 25 étapes.
    for i, gr in enumerate(graines, 1):
        g[f"n{i}"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": gr}}
        g[f"s{i}"] = {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": [f"n{i}", 0], "guider": ["12", 0], "sampler": ["10", 0],
                                                                         "sigmas": ["9", 0], "latent_image": ["5", 0]}}
        g[f"d{i}"] = {"class_type": "VAEDecode", "inputs": {"samples": [f"s{i}", 0], "vae": ["3", 0]}}
        g[f"v{i}"] = {"class_type": "SaveImage", "inputs": {"images": [f"d{i}", 0], "filename_prefix": f"creation/{job['id']}_croquis{i}"}}
    _enqueue(job, ("comfy", g))
    return _reply(job, " Ensuite : montre les croquis numérotés (1 = le premier dans la visionneuse) et demande lequel finaliser (finaliser_croquis).")


@mcp.tool()
def finaliser_croquis(croquis: str, numero: int = 1, demande_utilisateur: str = "") -> str:
    """Redessine en QUALITÉ FINALE (Qwen-Image 2.1, 25 étapes, ≈ 1 min 40) le croquis choisi parmi ceux de croquis_image.
    croquis : l'id renvoyé par croquis_image. numero : le croquis choisi par l'utilisateur (1 = le premier).
    Le résultat garde la composition du croquis (même graine). Pour CHANGER quelque chose, utilise plutôt modifier_image
    ou retoucher_zone sur l'image finale."""
    j = _job_load(croquis.strip())
    if not j or not j.get("croquis"):
        return f"{croquis} n'est pas une planche de croquis (utilise l'id renvoyé par croquis_image)."
    graines = j["reglages"]["graines"]
    if not 1 <= numero <= len(graines):
        return f"Numéro invalide : la planche contient {len(graines)} croquis (1 à {len(graines)})."
    w, h = (int(x) for x in j["reglages"]["taille"].split("×"))
    return _generer_image(j["prompt"], largeur=w, hauteur=h, graine=graines[numero - 1],
                          demande_utilisateur=demande_utilisateur or f"Version finale du croquis n° {numero}",
                          meta={"parent": j["id"], "source_creation": j["id"], "croquis_numero": numero})


# Agrandissement d'images (pixel art, sprites) — 18/11/2026, Bibliothèque Pixel Art (chantier 4). Modèle ESRGAN de 67 Mo
# (ComfyUI tuile en 512 px et réserve ≈ 2 à 4,5 Go de mémoire GPU pendant le calcul) : travail LÉGER, type « agrandissement » ABSENT de _exclusive →
# Qwen n'est PAS mis en pause. Nœuds natifs de ComfyUI (UpscaleModelLoader + ImageUpscaleWithModel), rien d'autre à installer.
MODELES_AGRANDIR = {"4x-PixelPerfectV4": {"fichier": "upscale_models/4x-PixelPerfectV4.pth", "facteur": 4, "licence": "WTFPL"}}
AGRANDIR_MAX_IMAGES = 8
AGRANDIR_MAX_COTE = 1024
AGRANDIR_MAX_PIXELS = 2_100_000   # E09 : total d'entrée par appel (la bibliothèque envoie ≤ 2 Mpx) — quelques dizaines de s de GPU au plus
AGRANDIR_S_PAR_MPX = 30   # secondes par mégapixel d'ENTRÉE (mesure du 18/11 : voir l'estimation ci-dessous)


def _graphe_agrandir(fichier_modele: str, noms_entree: list[str], prefixe: str) -> dict:
    """Un chargeur de modèle, puis une branche LoadImage → ImageUpscaleWithModel → SaveImage(<prefixe>_agrandi<i>) par image.
    L'alpha lu par LoadImage est ignoré : l'appelant envoie couleurs et transparence en images séparées s'il en a besoin."""
    g = {"m": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": fichier_modele}}}
    for i, nom in enumerate(noms_entree, 1):
        g[f"l{i}"] = {"class_type": "LoadImage", "inputs": {"image": nom}}
        g[f"u{i}"] = {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["m", 0], "image": [f"l{i}", 0]}}
        g[f"s{i}"] = {"class_type": "SaveImage", "inputs": {"images": [f"u{i}", 0], "filename_prefix": f"{prefixe}_agrandi{i}"}}
    return g


@mcp.tool()
def agrandir_image(images: list[str], modele: str = "4x-PixelPerfectV4", demande_utilisateur: str = "") -> str:
    """Agrandit ×4 du pixel art (sprites ; modèle local spécialisé, mauvais sur les photos), contours nets. Travail
    léger : Qwen n'est pas mis en pause. images : 1 à 8 chemins ou ids de création, images fixes, 1024 px de côté et
    2 Mpx en tout au plus ; résultats dans le même ordre. La transparence n'est pas gardée (fond opaque)."""
    m = MODELES_AGRANDIR.get(modele)
    if not m:
        return f"Modèle inconnu : {modele!r}. Choix : {', '.join(MODELES_AGRANDIR)}."
    if not _have(m["fichier"]):
        return f"Le modèle d'agrandissement {modele} n'est pas installé."
    srcs = [s for s in ([images] if isinstance(images, str) else images or []) if s]
    if not 1 <= len(srcs) <= AGRANDIR_MAX_IMAGES:
        return f"Donne 1 à {AGRANDIR_MAX_IMAGES} images à agrandir (reçu : {len(srcs)})."
    chemins, tailles = [], []
    for src in srcs:   # tout est vérifié AVANT de copier quoi que ce soit ou de créer le travail
        try:
            chemin = _chemin_image(src)
        except FileNotFoundError as e:
            return str(e)
        try:
            with Image.open(chemin) as im:
                w, h = im.size
                images_dedans = getattr(im, "n_frames", 1)
                im.verify()
        except Exception:  # noqa: BLE001 — fichier qui n'est pas une image, image tronquée, bombe de décompression…
            return f"Image illisible : {src!r}."
        if images_dedans > 1:   # E09 : LoadImage de ComfyUI chargerait TOUTES les images (GIF/APNG/WebP animés)
            return f"Image animée : {Path(chemin).name} contient {images_dedans} images ; donne une image fixe (PNG)."
        if max(w, h) > AGRANDIR_MAX_COTE:
            return f"Image trop grande : {Path(chemin).name} fait {w}×{h} px ({AGRANDIR_MAX_COTE} px de côté au plus avant agrandissement)."
        chemins.append(chemin)
        tailles.append(f"{w}×{h}")
    pixels = sum(int(a) * int(b) for a, b in (t.split("×") for t in tailles))
    if pixels > AGRANDIR_MAX_PIXELS:
        return (f"Trop de pixels en une fois : {pixels / 1e6:.1f} Mpx ({AGRANDIR_MAX_PIXELS / 1e6:.1f} Mpx au plus) ; "
                "envoie moins d'images ou des images plus petites.")
    mpx = pixels / 1e6
    noms = [_upload_input(str(c)) for c in chemins]
    job = _job_new("agrandissement", modele=modele, agrandi=True,
                   prompt=f"Agrandissement ×{m['facteur']} ({modele}) de {len(noms)} image(s)",
                   prompt_fr=demande_utilisateur or f"Agrandir ×{m['facteur']} {len(noms)} image(s)",
                   reglages={"images": len(noms), "facteur": m["facteur"], "tailles": tailles},
                   estimation_s=round(10 + AGRANDIR_S_PAR_MPX * mpx))
    _enqueue(job, ("comfy", _graphe_agrandir(Path(m["fichier"]).name, noms, f"creation/{job['id']}")))
    return _reply(job, f" Les {len(noms)} image(s) agrandie(s) ×{m['facteur']} sont rendues dans l'ordre donné.")


# Poses d'un personnage (Fisher Pose + LoRA VNCCS Pose Studio, Qwen-Image 2.1) — 06/11/2026. Le mannequin 3D est « image 1 »,
# le personnage « image 2 » : le personnage est redessiné dans la pose du mannequin, en gardant son apparence.
FISHER_POSES_DIR = Path.home() / "ComfyUI/custom_nodes/ComfyUI-Fisher-Pose/web/editor/common-poses"
POSES = {"debout": "stand", "debout-detendu": "stand-relaxed", "mains-sur-les-hanches": "hands-on-hips", "bras-croises": "arms-crossed",
         "mains-dans-les-poches": "hands-in-pockets", "salut-de-la-main": "wave", "montrer-du-doigt": "point", "bras-ouverts": "open-arms",
         "mains-en-l-air": "hands-up", "salut-militaire": "salute", "reflechir": "think", "telephone": "phone", "prier": "pray",
         "s-incliner": "bow", "marcher": "walk", "courir": "run", "sauter": "jump", "coup-de-pied": "kick", "garde-combat": "guard",
         "s-appuyer": "lean", "accroupi": "squat", "a-genoux": "kneel", "un-genou-a-terre": "kneel-one", "assis-sur-chaise": "sit-chair",
         "assis-en-tailleur": "sit-cross", "assis-genoux-serres": "sit-hug-knees", "de-profil": "side", "trois-quarts": "three-quarter",
         "de-dos": "back"}
# Le mannequin ne montre pas le mobilier : on le précise pour ces poses (sinon le personnage s'assoit sur du vide).
POSE_PRECISIONS = {"assis-sur-chaise": "sitting on a simple wooden chair, the chair is fully visible",
                   "s-appuyer": "leaning against a wall", "telephone": "holding a phone to the ear",
                   "assis-en-tailleur": "sitting cross-legged on the ground", "assis-genoux-serres": "sitting on the ground hugging the knees"}
POSE_FICHIERS = ("loras/VNCCS_QI2_PoseStudioV1.1.safetensors", "diffusion_models/qwen_image_2.1_bf16.safetensors",
                 "text_encoders/qwen3vl_8b_bf16.safetensors", "vae/qwen_image_2.1_vae_bf16.safetensors")


def _mannequin(pose: str, w: int, h: int) -> str:
    """Image du mannequin (pose de la bibliothèque, ou image fournie : capture de l'éditeur 3D de Fisher Pose), au format voulu,
    encodée pour le nœud FisherQwenFreePose."""
    import base64
    import io
    cle = (pose or "").strip().lower().replace(" ", "-").replace("'", "-")
    if cle in POSES:
        src = FISHER_POSES_DIR / f"{POSES[cle]}.webp"
    elif cle in POSES.values():
        src = FISHER_POSES_DIR / f"{cle}.webp"
    else:
        src = _chemin_image(pose)
    im = Image.open(src).convert("RGB")
    im.thumbnail((w, h), Image.LANCZOS) if im.width > w or im.height > h else None
    k = min(w / im.width, h / im.height)
    im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    fond = Image.new("RGB", (w, h), "white")
    fond.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    buf = io.BytesIO()
    fond.save(buf, "PNG")
    return json.dumps({"poseReference": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()})


@mcp.tool()
def poser_personnage(image: str, pose: str, consigne_anglais: str = "", largeur: int = 768, hauteur: int = 1024, graine: int = 0,
                     demande_utilisateur: str = "") -> str:
    """Redessine un PERSONNAGE dans une POSE précise, en gardant son apparence (visage, coiffure, tenue, style) : idéal pour
    les fiches de personnage d'un film, une même héroïne debout / assise / qui court, ou pour préparer l'image de départ d'un
    plan. Mannequin 3D Fisher Pose + LoRA VNCCS (Qwen-Image 2.1, ≈ 1 min 40). image : le personnage (id de création ou
    chemin), de préférence en pied sur fond simple. pose : une pose de la bibliothèque — debout, debout-detendu,
    mains-sur-les-hanches, bras-croises, mains-dans-les-poches, salut-de-la-main, montrer-du-doigt, bras-ouverts,
    mains-en-l-air, salut-militaire, reflechir, telephone, prier, s-incliner, marcher, courir, sauter, coup-de-pied,
    garde-combat, s-appuyer, accroupi, a-genoux, un-genou-a-terre, assis-sur-chaise, assis-en-tailleur, assis-genoux-serres,
    de-profil, trois-quarts, de-dos — ou l'image d'un mannequin posé (capture de l'éditeur 3D de Fisher Pose dans ComfyUI).
    consigne_anglais : précision facultative EN ANGLAIS (expression, décor simple, accessoire : "smiling, holding a lantern").
    largeur/hauteur : multiples de 16 (768×1024 conseillé pour un personnage en pied)."""
    if not _have(*POSE_FICHIERS):
        return "Le module de poses n'est pas encore installé (LoRA VNCCS Pose Studio manquant)."
    w, h = (max(256, min(2048, int(v) // 16 * 16)) for v in (largeur, hauteur))
    try:
        pose_json = _mannequin(pose, w, h)
        name = _upload_input(image)
    except (FileNotFoundError, OSError) as e:
        return f"{e} — poses disponibles : {', '.join(POSES)}"
    seed = _seed(graine)
    precision = POSE_PRECISIONS.get((pose or "").strip().lower(), "")
    consigne_anglais = ", ".join(x for x in (precision, consigne_anglais.strip()) if x)
    g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen_image_2.1_bf16.safetensors", "weight_dtype": "default"}},
         "1l": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "VNCCS_QI2_PoseStudioV1.1.safetensors", "strength_model": 1.0}},
         "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_8b_bf16.safetensors", "type": "qwen_image", "device": _te_device()}},
         "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
         "r": {"class_type": "LoadImage", "inputs": {"image": name}},
         "4": {"class_type": "FisherQwenFreePose", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "reference_image": ["r", 0], "width": w, "height": h,
                                                               "reference_resolution": 1024, "extra_prompt": consigne_anglais, "pose_json": pose_json}},
         "6": {"class_type": "KSampler", "inputs": {"model": ["1l", 0], "positive": ["4", 0], "negative": ["4", 1], "latent_image": ["4", 2], "seed": seed,
                                                     "steps": 25, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}},
         "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["3", 0]}}}
    job = _job_new("image", modele="Pose (Fisher Pose + VNCCS)", prompt=f"Pose « {pose} » " + consigne_anglais, prompt_fr=demande_utilisateur,
                   source=image, parent=str(image).partition("#")[0] if "/" not in str(image) else None,
                   reglages={"taille": f"{w}×{h}", "pose": pose, "graine": seed}, estimation_s=round(110 * w * h / 1024 ** 2) + 30)
    g["8"] = {"class_type": "SaveImage", "inputs": {"images": ["7", 0], "filename_prefix": "creation/" + job["id"]}}
    _enqueue(job, ("comfy", g))
    return _reply(job)


@mcp.tool()
def modifier_image(image: str, consigne_anglais: str, prompt_negatif_anglais: str = "", resolution: int = 1024, etapes: int = 0,
                   graine: int = 0, demande_utilisateur: str = "", modele: str = "auto", images_reference: list[str] | None = None,
                   rapide: bool = True, precision: str = "auto", proteger_verrous: bool = True) -> str:
    """Retouche une photo ou une image existante EN ENTIER (toute l'image est redessinée). Pour corriger un DÉTAIL,
    utilise plutôt retoucher_zone : seule la zone change, le reste reste identique au pixel près, en pleine résolution. image : chemin (voir images_recentes) ou id d'une
    création précédente. consigne_anglais : la modification, en anglais et précise (ex. "Replace the
    sky with a dramatic orange sunset, keep the people unchanged"). Les images s'appellent « image 1 »
    (celle à retoucher) puis « image 2 », « image 3 » (images_reference, Qwen-Image-Edit seulement) :
    "Put the jacket from image 2 on the man in image 1". Autant de références que tu veux : au-delà de 2, la 1re
    reste « image 2 » et toutes les autres sont réunies en une planche « image 3 » (mets la plus parlante en 1er).
    modele : "auto" (Qwen-Image-Edit 2511 s'il est installé, sinon Qwen-Image 2.1), "edit-2511" ou
    "qwen-image-2.1". rapide : 4 étapes Lightning (défaut) ; False = 40 étapes, plus fin, bien plus long.
    resolution : taille du plus grand côté pour Qwen-Image 2.1 (512 à 2048) ; Qwen-Image-Edit
    travaille autour d'un mégapixel en gardant les proportions. etapes : 0 = valeur conseillée.
    precision (Qwen-Image-Edit) : "auto" (conseillé), "bf16" (pleine précision) ou "fp8" (plus léger).
    proteger_verrous : les zones verrouillées (verrouiller_zone) de l'image d'origine sont recollées telles quelles
    sur le résultat (ne mets False que si l'utilisateur veut que ces zones changent aussi)."""
    refs = list(images_reference or [])
    try:
        verrous = _verrous_de(image) if proteger_verrous else []
    except FileNotFoundError as e:
        return str(e)
    if modele == "auto":
        modele = "edit-2511" if _have(*EDIT_2511["fichiers"]) else "qwen-image-2.1"
    if modele not in ("edit-2511", "qwen-image-2.1"):
        return "modele inconnu : choisis auto, edit-2511 ou qwen-image-2.1."
    if modele == "edit-2511" and not _have(*EDIT_2511["fichiers"]):
        return "Qwen-Image-Edit 2511 n'est pas encore installé (téléchargement en cours ?) : utilise modele=\"qwen-image-2.1\"."
    try:
        name = _upload_input(image)
        ref_names, note_refs = _references(refs) if modele == "edit-2511" else ([], "")
    except FileNotFoundError as e:
        return str(e)
    consigne_anglais += note_refs
    seed = _seed(graine)
    prefix = None
    if modele == "qwen-image-2.1":
        steps = etapes or 25
        neg = prompt_negatif_anglais or NEG_IMAGE
        job = _job_new("image", modele="Qwen-Image 2.1 Edit", prompt=consigne_anglais, negatif=neg, prompt_fr=demande_utilisateur, source=image,
                       reglages={"resolution": resolution, "etapes": steps, "graine": seed}, estimation_s=round(170 * (resolution / 1024) ** 2 * steps / 25))
        g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen_image_2.1_bf16.safetensors", "weight_dtype": "default"}},
             "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_8b_bf16.safetensors", "type": "qwen_image", "device": _te_device()}},
             "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
             "4": {"class_type": "LoadImage", "inputs": {"image": name}},
             "5": {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["2", 0], "images.image_1": ["4", 0], "vae": ["3", 0], "prompt": consigne_anglais,
                                                                      "negative_prompt": neg, "resolution": max(512, min(resolution, 2048))}},
             "6": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["5", 0], "negative": ["5", 1], "latent_image": ["5", 2], "seed": seed,
                                                         "steps": steps, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}},
             "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["3", 0]}}}
    else:
        # Graphe du modèle officiel ComfyUI « image_qwen_image_edit_2511 » : image 1 mise à l'échelle (≈ 1 Mpx) sert de
        # référence et de latent de départ ; références par index au pas de temps zéro ; Lightning = 4 ou 8 étapes à cfg 1.
        lightning = 8 if (rapide and etapes == 8) else 4 if rapide else 0
        if rapide and lightning and not _have(EDIT_2511["lightning"][lightning]):
            lightning = 0
        steps = lightning or etapes or 40
        cfg = 1 if lightning else 4
        neg = prompt_negatif_anglais if not lightning else ""
        files = _edit_files(precision)
        prec = "bf16" if files is EDIT_2511["fichiers_bf16"] else "fp8"
        job = _job_new("image", modele=EDIT_2511["nom"] + f" {prec}" + (f" Lightning {lightning} étapes" if lightning else ""), prompt=consigne_anglais,
                       negatif=neg, prompt_fr=demande_utilisateur, source=image,
                       reglages={"etapes": steps, "cfg": cfg, "graine": seed, "images_reference": refs[:40], "precision": prec},
                       estimation_s=round(100 + 14.8 * steps * (2 if cfg > 1 else 1) * ((2 + len(ref_names)) / 2) ** 2))  # recalé sur les durées réelles du 02/11
        g = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": Path(files[0]).name, "weight_dtype": "default"}},
             "c": {"class_type": "CLIPLoader", "inputs": {"clip_name": Path(files[1]).name, "type": "qwen_image", "device": _te_device()}},
             "v": {"class_type": "VAELoader", "inputs": {"vae_name": Path(files[2]).name}},
             "ms": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["u", 0], "shift": 3.1}},
             "cn": {"class_type": "CFGNorm", "inputs": {"model": ["ms", 0], "strength": 1}},
             "i1": {"class_type": "LoadImage", "inputs": {"image": name}},
             "sc": {"class_type": "FluxKontextImageScale", "inputs": {"image": ["i1", 0]}}}
        model = ["cn", 0]
        if lightning:
            g["lo"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["cn", 0], "lora_name": Path(EDIT_2511["lightning"][lightning]).name, "strength_model": 1}}
            model = ["lo", 0]
        imgs = {"image1": ["sc", 0]}
        for i, rn in enumerate(ref_names, start=2):
            g[f"i{i}"] = {"class_type": "LoadImage", "inputs": {"image": rn}}
            imgs[f"image{i}"] = [f"i{i}", 0]
        g["tp"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["c", 0], "vae": ["v", 0], "prompt": consigne_anglais, **imgs}}
        g["tn"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["c", 0], "vae": ["v", 0], "prompt": neg, **imgs}}
        g["rp"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["tp", 0], "reference_latents_method": "index_timestep_zero"}}
        g["rn"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["tn", 0], "reference_latents_method": "index_timestep_zero"}}
        g["le"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["sc", 0], "vae": ["v", 0]}}
        g["6"] = {"class_type": "KSampler", "inputs": {"model": model, "positive": ["rp", 0], "negative": ["rn", 0], "latent_image": ["le", 0], "seed": seed,
                                                        "steps": steps, "cfg": cfg, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}}
        g["7"] = {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["v", 0]}}
    g["8"] = {"class_type": "SaveImage", "inputs": {"images": ["7", 0], "filename_prefix": "creation/" + job["id"]}}
    job.update(parent=image, source=str(_chemin_image(image)), verrous=verrous)
    if verrous:
        job["post"] = {"type": "verrous"}
    _job_save(job)
    _enqueue(job, ("comfy", g))
    return _reply(job, (f" {len(verrous)} zone(s) verrouillée(s) seront recollées telles quelles sur le résultat." if verrous else "") +
                  " Rappel : pour un simple détail, retoucher_zone est bien plus rapide et ne touche pas au reste.")


@mcp.tool()
def durees_reelles(type_creation: str = "") -> str:
    """Durées RÉELLES mesurées des créations passées (médiane et cas lent, par modèle) + ce qui attend dans la file.
    À appeler AVANT de lancer un lot (plusieurs images lourdes, une vidéo en plusieurs plans, une bande-annonce) pour
    annoncer à l'utilisateur le temps total et le temps de pause de Qwen — chiffres mesurés, pas devinés.
    type_creation : image, video, musique, design, 3d, voix, voix_off (vide = tout)."""
    import statistics  # noqa: PLC0415
    par: dict = {}
    for f in JOBS.glob("*.json"):
        try:
            j = json.loads(f.read_text())
        except ValueError:
            continue
        if j.get("etat") != "termine" or not j.get("debut") or not j.get("fin"):
            continue
        if type_creation and j.get("type") != type_creation:
            continue
        d = j["fin"] - j["debut"]
        if d >= 5:
            par.setdefault((j.get("type"), j.get("modele")), []).append(d)
    lignes = []
    for (t, m), v in sorted(par.items(), key=lambda kv: -len(kv[1])):
        v.sort()
        lignes.append({"type": t, "modele": m, "nombre": len(v), "mediane_min": round(statistics.median(v) / 60, 1),
                       "lent_min": round(v[int(len(v) * 0.9) - 1 if len(v) >= 5 else -1] / 60, 1)})
    attente = [json.loads(f.read_text()) for f in JOBS.glob("*.json")]
    attente = [j for j in attente if j.get("etat") in ("en_attente", "en_cours")]
    return json.dumps({"durees": lignes[:30], "file": {"creations": len(attente),
                                                       "minutes_estimees": round(sum(j.get("estimation_s") or 300 for j in attente) / 60)},
                       "consigne": "Additionne les médianes des étapes prévues (+ la file) et annonce le total AVANT de lancer ; "
                                   "« lent » = 9 fois sur 10 c'est plus rapide. Les vidéos et Qwen-Image mettent Qwen en pause."},
                      ensure_ascii=False)


# ───────────────────────────── Personnages : fiche + image de référence (13/11/2026) ─────────────────────────────
# Leçon de la vidéo « agent designer » (Fabs) et de notre film raté du 13/11 (Gaspard devenu un homme brun) : une
# description ne suffit pas, le modèle dessine quelqu'un d'autre. Un personnage = une IMAGE DE RÉFÉRENCE + une FICHE,
# et chaque nouvelle image de lui part de cette référence (Qwen-Image-Edit), jamais d'un texte seul.
PERSONNAGES = HOME / "personnages"


def _slug(nom: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40] or "personnage"


def _perso(nom_ou_slug: str) -> dict | None:
    f = PERSONNAGES / f"{_slug(nom_ou_slug)}.json"
    return json.loads(f.read_text()) if f.is_file() else None


def _personnages_nommes(texte: str) -> list[dict]:
    if not PERSONNAGES.is_dir():
        return []
    out = []
    for f in PERSONNAGES.glob("*.json"):
        try:
            p = json.loads(f.read_text())
        except ValueError:
            continue
        if re.search(r"\b" + re.escape(p["nom"]) + r"\b", texte, re.I):
            out.append(p)
    return out


@mcp.tool()
def personnage_fiche(nom: str, image: str, description_anglais: str, fiche: str = "", design: str = "") -> str:
    """Enregistre un PERSONNAGE (héros, mascotte, boss, logo-personnage) : son image de RÉFÉRENCE + sa fiche. Ensuite,
    toute nouvelle image de lui se fait avec dessiner_personnage (qui part toujours de la référence) — jamais avec
    generer_image et une description seule : sans référence, le modèle dessine quelqu'un d'autre.
    nom : son nom (ex. « Le Voyageur ») ; image : id de création ou chemin de l'image validée par l'utilisateur ;
    description_anglais : traits qui font son identité (« small traveller, terracotta hood with a leaf at the tip,
    ochre scarf, round face, paper-cut style ») ; fiche : en français, caractère, tenue, couleurs (codes), à ne jamais changer ;
    design : id d'un design (outil Design) dont le DESIGN.md doit recevoir cette fiche (section Personnages)."""
    try:
        chemin = _chemin_image(image)
    except FileNotFoundError as e:
        return str(e)
    PERSONNAGES.mkdir(exist_ok=True)
    slug = _slug(nom)
    ancien = _perso(slug) or {}
    ref = PERSONNAGES / f"{slug}{chemin.suffix.lower() or '.png'}"
    shutil.copy2(chemin, ref)
    p = {"nom": nom, "slug": slug, "reference": str(ref), "reference_source": image, "description_anglais": description_anglais,
         "fiche": fiche, "cree": ancien.get("cree") or time.time(), "maj": time.time(),
         "versions_reference": (ancien.get("versions_reference") or []) + ([ancien["reference_source"]] if ancien.get("reference_source") else [])}
    (PERSONNAGES / f"{slug}.json").write_text(json.dumps(p, ensure_ascii=False, indent=1))
    note = ""
    if design:
        try:
            import sys as _sys  # noqa: PLC0415
            _sys.path.insert(0, str(Path.home() / "scripts/design_mcp"))
            import charte  # noqa: PLC0415
            f = RESULTS / f"design-{design}" / "DESIGN.md"
            if not f.is_file():
                raise FileNotFoundError("ce design n'a pas encore de DESIGN.md (appelle design_charte une fois)")
            ligne = (f"### {nom}\n- Image de référence : `{ref}` (création `{image}`)\n- Identité (prompt) : {description_anglais}\n"
                     + (f"- Fiche : {fiche}\n" if fiche else "") + f"- Nouvelles images : dessiner_personnage(\"{nom}\", …)")
            sec = charte.lire_sections(charte.separer(f.read_text())[1]).get("Personnages et images de référence", "")
            garde = "" if sec.startswith("_Aucun") else re.sub(rf"### {re.escape(nom)}\n(?:- .*\n?)*", "", sec).strip()
            f.write_text(charte.modifier_section(f.read_text(), "Personnages et images de référence", (garde + "\n\n" + ligne).strip()))
            note = f" Fiche ajoutée au DESIGN.md du design {design}."
        except Exception as e:  # noqa: BLE001
            note = f" (DESIGN.md non mis à jour : {e})"
    return json.dumps({"personnage": slug, "nom": nom, "reference": str(ref),
                       "consigne": "Pour toute nouvelle image de ce personnage : dessiner_personnage(nom, consigne). Jamais "
                                   "generer_image avec sa description seule." + note}, ensure_ascii=False)


@mcp.tool()
def personnages() -> str:
    """Liste les personnages enregistrés (nom, image de référence, identité, fiche)."""
    if not PERSONNAGES.is_dir():
        return "[]"
    out = []
    for f in sorted(PERSONNAGES.glob("*.json")):
        try:
            p = json.loads(f.read_text())
            out.append({k: p.get(k) for k in ("nom", "slug", "reference", "reference_source", "description_anglais", "fiche")})
        except ValueError:
            continue
    return json.dumps(out, ensure_ascii=False)


@mcp.tool()
def dessiner_personnage(personnage: str, consigne_anglais: str, scene: str = "", fidele: bool = False, graine: int = 0,
                        demande_utilisateur: str = "") -> str:
    """Nouvelle image d'un personnage ENREGISTRÉ (personnage_fiche), en partant TOUJOURS de son image de référence
    (Qwen-Image-Edit) : même visage, coiffure, couleurs, proportions et tenue — seul ce que dit la consigne change.
    consigne_anglais : ce qui change (« same character at level 10, wearing golden armour, heroic pose, plain background »).
    scene : (facultatif) image d'un décor où le placer — le personnage y est ajouté d'après sa référence.
    fidele : True = 40 étapes (≈ 20 min, identité la plus sûre) ; False = Lightning 4 étapes (≈ 2-3 min).
    Regarde ensuite le résultat avec la vision À CÔTÉ de la référence : si le visage, la coiffure ou les couleurs ont
    changé, recommence avec fidele=True plutôt que de garder un autre personnage."""
    p = _perso(personnage)
    if not p:
        return f"Personnage inconnu : « {personnage} ». Enregistre-le d'abord avec personnage_fiche (image de référence + fiche)."
    garde = (" Keep EXACTLY the same character identity: same face, hairstyle, colours, proportions, outfit details and art "
             f"style ({p['description_anglais']}).")
    if scene:
        c = f"Place the character from image 2 into image 1. {consigne_anglais}." + garde + " Do not redesign the character."
        r = modifier_image(scene, c, images_reference=[p["reference"]], graine=graine, rapide=not fidele,
                           demande_utilisateur=demande_utilisateur or f"{p['nom']} : {consigne_anglais}", proteger_verrous=False)
    else:
        c = f"The same character as in image 1. {consigne_anglais}." + garde
        r = modifier_image(p["reference"], c, graine=graine, rapide=not fidele,
                           demande_utilisateur=demande_utilisateur or f"{p['nom']} : {consigne_anglais}", proteger_verrous=False)
    try:
        d = json.loads(r)
        j = _job_load(d["id"])
        if j:
            j["personnage"] = p["slug"]
            _job_save(j)
        d["personnage"] = p["nom"]
        d["reference"] = p["reference"]
        return json.dumps(d, ensure_ascii=False)
    except (ValueError, KeyError):
        return r


# ───────────────────────────── Retouches locales, versions et verrous ─────────────────────────────
# Une retouche de l'image entière redessine TOUT : chaque passage peut abîmer un détail réussi ou en faire revenir un
# ancien, et Qwen-Image-Edit ramène l'image à ≈ 1 Mpx. Ici, seule une zone est retouchée (sur un recadrage agrandi,
# donc plus fin et plus rapide), puis recollée avec un fondu sur l'original en pleine résolution : hors de la zone,
# les pixels restent identiques. Les versions gardent leur filiation, et les zones « verrouillées » sont protégées.
RESULTATS = HOME / "resultats"
VERROUS_FICHIER = HOME / "verrous.json"
COLONNES_GRILLE = 12
POLICE = "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf"


def _grille(w: int, h: int, colonnes: int = COLONNES_GRILLE) -> tuple[int, int]:
    return colonnes, max(1, round(colonnes * h / w))


def _zone_px(zone: str, w: int, h: int) -> tuple[int, int, int, int]:
    """« C3 », « C3:E5 » (cases de quadriller_image), « x,y,l,h » en pixels ou « 10%,20%,30%,25% »."""
    z = (zone or "").replace(" ", "").upper()
    cases = z.split(":")
    if all(c[:1].isalpha() and c[1:].isdigit() for c in cases) and 1 <= len(cases) <= 2:
        nc, nl = _grille(w, h)
        cs = [ord(c[0]) - 65 for c in cases]
        ls = [int(c[1:]) - 1 for c in cases]
        if not all(0 <= c < nc for c in cs) or not all(0 <= l < nl for l in ls):
            raise ValueError(f"case hors de la grille ({nc} colonnes A-{chr(64 + nc)}, {nl} lignes 1-{nl})")
        c0, c1, l0, l1 = min(cs), max(cs), min(ls), max(ls)
        return (round(c0 * w / nc), round(l0 * h / nl), round((c1 + 1) * w / nc), round((l1 + 1) * h / nl))
    parts = z.split(",")
    if len(parts) == 4:
        pct = all(p.endswith("%") for p in parts)
        v = [float(p.rstrip("%")) for p in parts]
        if pct:
            v = [v[0] * w / 100, v[1] * h / 100, v[2] * w / 100, v[3] * h / 100]
        x, y, l, hh = v
        x0, y0, x1, y1 = max(0, round(x)), max(0, round(y)), min(w, round(x + l)), min(h, round(y + hh))
        if x1 - x0 >= 8 and y1 - y0 >= 8:
            return (x0, y0, x1, y1)
    raise ValueError("zone illisible : donne des cases de la grille (« C3 » ou « C3:E5 », voir quadriller_image), "
                     "ou « x,y,largeur,hauteur » en pixels, ou les mêmes valeurs en %.")


SELECTIONS = HOME / "selections"


def _selections_de(src: str, w: int | None = None, h: int | None = None, profondeur: int = 0) -> tuple[Path | None, list]:
    """Sélections (éditeur ✏️ de la visionneuse ou outil selectionner) d'une image. Une version retouchée localement
    garde le cadrage : si elle n'en a pas, on reprend celles de sa version parente de même taille."""
    p = _chemin_image(src).resolve()
    if w is None:
        w, h = Image.open(p).size
    d = SELECTIONS / hashlib.sha1(str(p).encode()).hexdigest()[:16]
    try:
        idx = json.loads((d / "index.json").read_text())
    except (OSError, ValueError):
        idx = []
    idx = [x for x in idx if x.get("taille", [w, h]) == [w, h]]
    if idx or profondeur > 20:
        return d, idx
    jid = (src or "").partition("#")[0]
    job = _job_load(jid) if jid and "/" not in jid else None
    parent = job and (job.get("parent") or job.get("source"))
    if parent:
        try:
            return _selections_de(parent, w, h, profondeur + 1)
        except FileNotFoundError:
            pass
    return d, []


def _zone(zone: str, image: str, w: int, h: int) -> tuple[tuple[int, int, int, int], Path | None]:
    """Comme _zone_px, plus « sel:jarre » ou « sel:jarre+main » (sélections enregistrées) → (boîte, masque PNG)."""
    z = (zone or "").strip()
    if z.lower().startswith("masque:"):   # masque PNG produit par l'atelier (blanc = à retoucher)
        f = Path(z[7:])
        if not f.is_file() or not f.resolve().is_relative_to(RESULTATS.resolve()):
            raise ValueError("masque introuvable")
        m = Image.open(f).convert("L").resize((w, h))
        if not m.getbbox():
            raise ValueError("le masque est vide")
        return m.getbbox(), f
    if not z.lower().startswith("sel:"):
        return _zone_px(z, w, h), None
    d, idx = _selections_de(image, w, h)
    noms = [n.strip().lower() for n in z[4:].split("+") if n.strip()]
    connus = {x["nom"]: x for x in idx}
    absents = [n for n in noms if n not in connus]
    if not noms or absents:
        raise ValueError(f"sélection inconnue : {', '.join(absents) or '(vide)'} — sélections de cette image : "
                         f"{', '.join(connus) or 'aucune'} (l'utilisateur les crée avec ✏️ Sélectionner, ou toi avec selectionner).")
    m = Image.new("L", (w, h), 0)
    for n in noms:
        m.paste(255, (0, 0), Image.open(d / f"{n}.png").convert("L").resize((w, h)))
    RESULTATS.mkdir(exist_ok=True)
    f = RESULTATS / f"masque_{uuid.uuid4().hex[:10]}.png"
    m.save(f)
    return m.getbbox(), f


def _job_instantane(fichiers: list[Path], **meta) -> dict:
    job = _job_new("image", **meta)
    job.update(etat="termine", fichiers=[str(f) for f in fichiers], debut=time.time(), fin=time.time(), position=0)
    _job_save(job)
    return job


def _verrous_registre() -> dict:
    try:
        return json.loads(VERROUS_FICHIER.read_text())
    except (OSError, ValueError):
        return {}


def _verrous_de(src: str) -> list:
    """Verrous d'une image : ceux de sa création (hérités de version en version) ou ceux posés sur un fichier envoyé."""
    jid = (src or "").partition("#")[0]
    job = _job_load(jid) if jid and "/" not in jid else None
    if job is not None:
        return job.get("verrous", [])
    return _verrous_registre().get(str(_chemin_image(src)), [])


def _verrous_ecrire(src: str, verrous: list) -> None:
    jid = (src or "").partition("#")[0]
    job = _job_load(jid) if jid and "/" not in jid else None
    if job is not None:
        job["verrous"] = verrous
        _job_save(job)
    else:
        reg = _verrous_registre()
        reg[str(_chemin_image(src))] = verrous
        VERROUS_FICHIER.write_text(json.dumps(reg, ensure_ascii=False, indent=1))


def _chevauche(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _binaire(m: Image.Image) -> Image.Image:
    return m.convert("L").point(lambda x: 255 if x > 127 else 0)


def _rect(taille, boite) -> Image.Image:
    m = Image.new("L", taille, 0)
    ImageDraw.Draw(m).rectangle([boite[0], boite[1], boite[2] - 1, boite[3] - 1], fill=255)
    return m


def _forme_verrou(v: dict, taille) -> Image.Image | None:
    """Forme exacte d'un verrou posé sur une sélection détourée (None pour un verrou rectangulaire)."""
    if v.get("masque") and Path(v["masque"]).is_file():
        return _binaire(Image.open(v["masque"]).resize(taille))
    return None


def _verrous_genants(verrous: list, boite, masque, w: int, h: int) -> list:
    """Verrous que la zone touche vraiment : par leur forme exacte quand ils en ont une, sinon par leur boîte."""
    zone = None
    out = []
    for v in _verrous_echelle(verrous, w, h):
        if not _chevauche(v["boite"], boite):
            continue
        forme = _forme_verrou(v, (w, h))
        if forme is not None:
            if zone is None:
                zone = _binaire(Image.open(masque).resize((w, h))) if masque else _rect((w, h), boite)
            if not ImageChops.multiply(forme, zone).getbbox():
                continue
        out.append(v)
    return out


def _debordement(res: Image.Image, region: Image.Image, sel: Image.Image) -> Image.Image:
    """Ce que le modèle a dessiné EN DEHORS de la sélection mais qui y est relié (la cuillère d'une grenade qui dépasse) :
    pixels nettement changés, de proche en proche à partir de la sélection. Les changements isolés (taches, retouches
    parasites ailleurs dans le recadrage) ne sont pas repris. Tout en coordonnées du recadrage."""
    d = ImageChops.difference(res, region).convert("L").point(lambda x: 255 if x > 40 else 0)
    d = d.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(5))
    d = ImageChops.multiply(d, _rect(d.size, (6, 6, d.size[0] - 6, d.size[1] - 6)))  # le bord du recadrage dérive souvent
    sel = _binaire(sel)
    cur = ImageChops.multiply(sel.filter(ImageFilter.MaxFilter(5)), d)
    for _ in range(300):
        nxt = ImageChops.multiply(cur.filter(ImageFilter.MaxFilter(5)), d)
        if not ImageChops.difference(nxt, cur).getbbox():
            break
        cur = nxt
    return ImageChops.subtract(cur, sel)


def _verrous_echelle(verrous: list, w: int, h: int) -> list:
    """Boîtes des verrous ramenées à une image de taille w × h (les verrous gardent la taille où ils ont été posés)."""
    out = []
    for v in verrous:
        vw, vh = v.get("taille", [w, h])
        b = v["boite"]
        out.append({**v, "boite": [round(b[0] * w / vw), round(b[1] * h / vh), round(b[2] * w / vw), round(b[3] * h / vh)],
                    "taille": [w, h]})
    return out


def _masque_fondu(taille: tuple[int, int], boite, fondu: int) -> Image.Image:
    """Masque plein dans la boîte, fondu doux sur `fondu` pixels autour (les bords de la retouche ne se voient pas)."""
    m = Image.new("L", taille, 0)
    d = ImageDraw.Draw(m)
    e = fondu // 2
    d.rectangle([boite[0] - e, boite[1] - e, boite[2] + e - 1, boite[3] + e - 1], fill=255)
    return m.filter(ImageFilter.GaussianBlur(max(1, fondu / 2))) if fondu > 0 else m


def _masque_forme(masque: Image.Image, fondu: int) -> Image.Image:
    """Masque de forme libre (sélection) élargi de fondu/2 puis adouci : couvre l'objet et ses bords."""
    m = masque.convert("L")
    e = fondu // 3
    if e > 0:
        m = m.filter(ImageFilter.MaxFilter(2 * min(e, 15) + 1))
    # une forme détourée colle déjà à l'objet : fondu plus serré qu'un rectangle, pour ne pas déborder sur les voisins
    return m.filter(ImageFilter.GaussianBlur(max(1, fondu / 4))) if fondu > 0 else m


def _fondu_auto(boite) -> int:
    return max(8, min(48, round(min(boite[2] - boite[0], boite[3] - boite[1]) * 0.12)))


def _post_traiter(job: dict) -> None:
    """Après ComfyUI : recolle les recadrages retouchés dans l'original (retoucher_zone) ou recolle les zones
    verrouillées de l'image d'origine sur une retouche complète (modifier_image)."""
    post = job["post"]
    base = Image.open(job["source"]).convert("RGB")
    RESULTATS.mkdir(exist_ok=True)
    sorties = []
    for i, f in enumerate(job["fichiers"], 1):
        res = Image.open(f).convert("RGB")
        if post["type"] == "incrustation":
            x0, y0, x1, y1 = job["recadrage"]
            res = res.resize((x1 - x0, y1 - y0), Image.LANCZOS)
            bz = job["zone"]
            boite = (bz[0] - x0, bz[1] - y0, bz[2] - x0, bz[3] - y0)
            region = base.crop((x0, y0, x1, y1))
            fondu = job.get("adoucissement") or _fondu_auto(bz)
            if job.get("masque"):
                sel = Image.open(job["masque"]).crop((x0, y0, x1, y1))
                if job.get("deborder"):
                    sel = ImageChops.lighter(_binaire(sel), _debordement(res, region, sel))
                masque = _masque_forme(sel, fondu)
            else:
                masque = _masque_fondu(region.size, boite, fondu)
            region.paste(res, (0, 0), masque)
            out = base.copy()
            out.paste(region, (x0, y0))
            # les zones verrouillées restent celles de l'original, même si la zone retouchée les recouvre —
            # sauf si la retouche a été forcée : la forme retouchée l'emporte, le verrou protège tout le reste
            retouche = Image.new("L", out.size, 0)
            retouche.paste(masque, (x0, y0))
            for v in _verrous_echelle(job.get("verrous", []), *out.size):
                mv = (_masque_forme(Image.open(v["masque"]).resize(out.size), 6) if v.get("masque") and Path(v["masque"]).is_file()
                      else _masque_fondu(out.size, v["boite"], 6))
                if job.get("forcer"):
                    mv = ImageChops.subtract(mv, retouche)
                out.paste(base, (0, 0), mv)
        else:  # verrous : la retouche complète a pu changer de taille, on y recolle les zones protégées de l'original
            out = res
            src = base.resize(out.size, Image.LANCZOS)
            for v in _verrous_echelle(job.get("verrous", []), *out.size):
                if v.get("masque") and Path(v["masque"]).is_file():
                    mq = _masque_forme(Image.open(v["masque"]).resize(out.size), _fondu_auto(v["boite"]))
                else:
                    mq = _masque_fondu(out.size, v["boite"], _fondu_auto(v["boite"]))
                out.paste(src, (0, 0), mq)
        p = RESULTATS / f"{job['id']}_{i}.png"
        out.save(p)
        sorties.append(str(p))
    job["fichiers_bruts"] = job["fichiers"]
    job["fichiers"] = sorties
    if post["type"] == "verrous":
        w, h = Image.open(sorties[0]).size
        job["verrous"] = _verrous_echelle(job.get("verrous", []), w, h)


@mcp.tool()
def quadriller_image(image: str, colonnes: int = 12) -> str:
    """Affiche l'image avec une grille numérotée (colonnes A, B, C… ; lignes 1, 2, 3…) pour désigner une zone sans
    ambiguïté, avec l'utilisateur : « la main est en D5:E6 ». Instantané, sans IA. Donne le lien à l'utilisateur.
    Les cases servent ensuite de `zone` à retoucher_zone, fusionner_versions et verrouiller_zone (grille de 12 colonnes)."""
    try:
        path = _chemin_image(image)
    except FileNotFoundError as e:
        return str(e)
    if colonnes != COLONNES_GRILLE:
        colonnes = COLONNES_GRILLE  # une seule grille de référence, pour que les cases veuillent dire la même chose partout
    img = Image.open(path).convert("RGB")
    w, h = img.size
    nc, nl = _grille(w, h, colonnes)
    calque = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(calque)
    taille = max(14, round(min(w / nc, h / nl) * 0.18))
    try:
        police = ImageFont.truetype(POLICE, taille)
    except OSError:
        police = ImageFont.load_default()
    for c in range(1, nc):
        x = round(c * w / nc)
        d.line([(x, 0), (x, h)], fill=(255, 255, 255, 170), width=max(1, w // 800))
    for l in range(1, nl):
        y = round(l * h / nl)
        d.line([(0, y), (w, y)], fill=(255, 255, 255, 170), width=max(1, w // 800))
    for c in range(nc):
        for l in range(nl):
            t = f"{chr(65 + c)}{l + 1}"
            x, y = round(c * w / nc) + 4, round(l * h / nl) + 3
            bb = d.textbbox((x, y), t, font=police)
            d.rectangle([bb[0] - 3, bb[1] - 2, bb[2] + 3, bb[3] + 2], fill=(0, 0, 0, 150))
            d.text((x, y), t, font=police, fill=(255, 255, 255, 235))
    out = Image.alpha_composite(img.convert("RGBA"), calque).convert("RGB")
    RESULTATS.mkdir(exist_ok=True)
    job = _job_new("image", modele="Grille de repérage", prompt=f"grille {nc}×{nl} sur {path.name}", parent=image)
    p = RESULTATS / f"{job['id']}_grille.png"
    out.save(p)
    job.update(etat="termine", fichiers=[str(p)], debut=time.time(), fin=time.time(), position=0)
    _job_save(job)
    return json.dumps({"lien": _link(job), "grille": f"{nc} colonnes (A-{chr(64 + nc)}) × {nl} lignes (1-{nl})",
                       "taille_image": f"{w}×{h}",
                       "consigne": "Donne ce lien tel quel. Demande à l'utilisateur (ou déduis-en toi-même en regardant "
                                   "la grille) les cases EXACTES du détail à changer, par ex. « D5:E6 », puis utilise-les "
                                   "comme zone. Les zones s'écrivent toujours par rapport à l'image d'origine, pas à la grille."},
                      ensure_ascii=False)


import re as _re

# Changement de couleur demandé dans une retouche : on rappelle au modèle de garder une teinte naturelle et la matière
# d'origine (sinon : iris bleu « fluo » uniforme, sans fibres ni reflets — vu le 06/11 sur l'œil d'un chat)
COULEUR_RE = _re.compile(r"\b(colou?r|blue|green|red|yellow|amber|golden|brown|black|white|grey|gray|purple|violet|pink|"
                         r"orange|hazel|turquoise|teal|blond|blonde|silver|iris|tint|hue|dye[ds]?)\b", _re.I)
COULEUR_REALISTE = (" The new color must look natural and consistent with the picture's style, not oversaturated, flat or neon: keep the original "
                    "texture, fine details, fibres, shading, reflections and highlights of the material, only the hue changes.")


def _poser_motif(region: Image.Image, motif: Path, boite: tuple, masque: Image.Image | None) -> Image.Image:
    """Pose le motif de l'utilisateur (blason, logo…) dans la zone du recadrage AVANT la retouche : le modèle redessine
    alors un motif déjà en place (il en garde les formes) au lieu de le recopier depuis une autre image (il l'invente).
    Avec une sélection, le motif est étiré sur la forme et coupé à ses bords ; sinon il tient dans la boîte, centré."""
    m = Image.open(motif)
    alpha = m.getchannel("A") if m.mode in ("RGBA", "LA") or "transparency" in m.info else None
    m = m.convert("RGB")
    if masque is not None and masque.getbbox():
        bx0, by0, bx1, by1 = masque.getbbox()
        taille, pos = (bx1 - bx0, by1 - by0), (bx0, by0)
    else:
        bw, bh = boite[2] - boite[0], boite[3] - boite[1]
        k = min(bw / m.width, bh / m.height)
        taille = (max(1, round(m.width * k)), max(1, round(m.height * k)))
        pos = (boite[0] + (bw - taille[0]) // 2, boite[1] + (bh - taille[1]) // 2)
    # le filtre médian casse l'escalier des sprites en pixel art sans toucher aux formes
    m = m.resize(taille, Image.LANCZOS).filter(ImageFilter.MedianFilter(3))
    a = alpha.resize(taille, Image.LANCZOS) if alpha else Image.new("L", taille, 255)
    if masque is not None:
        a = ImageChops.multiply(a, _binaire(masque).crop((pos[0], pos[1], pos[0] + taille[0], pos[1] + taille[1])))
    out = region.copy()
    out.paste(m, pos, a)
    return out


@mcp.tool()
def retoucher_zone(image: str, zone: str, consigne_anglais: str, qualite: str = "rapide", variantes: int = 1,
                   marge: float = 0.6, adoucissement: int = 0, graine: int = 0, demande_utilisateur: str = "",
                   forcer: bool = False, images_reference: list[str] | None = None, deborder: bool = False,
                   motif: str = "", liberte_motif: float = 0.55) -> str:
    """Retouche LOCALE d'un détail : seule la zone est redessinée, tout le reste de l'image reste identique au pixel
    près, en pleine résolution. C'est l'outil à utiliser pour corriger UN détail d'une image déjà réussie (main,
    visage, objet, texte, fond à un endroit…), au lieu de modifier_image qui redessine toute l'image.
    image : id de création (« id#2 » = 2e variante), chemin ou fichier envoyé. zone : de préférence une SÉLECTION
    « sel:jarre » (ou « sel:jarre+main ») — détourée par l'utilisateur avec ✏️ Sélectionner ou par toi avec
    selectionner : la retouche suit alors la forme exacte de l'objet ; sinon des cases de quadriller_image
    (« D5:E6 »), ou « x,y,largeur,hauteur » en pixels, ou en % (« 40%,55%,20%,15% »), un peu plus larges que le détail. consigne_anglais : ce qu'il faut obtenir DANS la zone, précis et visuel (ex. "a relaxed
    left hand with five slender fingers resting on the desk").
    qualite : "rapide" (Lightning 8 étapes, quelques minutes — pour essayer) ou "finale" (40 étapes, plus fin).
    variantes : 1 à 4 propositions différentes d'un coup (l'utilisateur choisit). Durées mesurées en rapide :
    ≈ 3,5 min pour 1 variante, ≈ 6 min avec une photo de référence (qui multiplie le calcul par 2,25) ; chaque
    variante en plus ajoute ≈ 2 min (≈ 4,5 min avec référence). Avec une référence, commence par 1 variante.
    marge : contexte autour de la zone montré au modèle (0,6 = 60 % de la taille de la zone de chaque côté).
    adoucissement : largeur du fondu des bords en pixels (0 = automatique).
    forcer : True pour retoucher quand même une zone verrouillée (seulement si l'utilisateur le demande). La zone
    retouchée l'emporte alors sur le verrou, qui protège toujours le reste.
    deborder : True quand tu AJOUTES ou REMPLACES par un objet qui peut dépasser de la sélection (grenade avec sa
    cuillère, flamme, personnage plus grand) : ce qui dépasse en restant relié à la sélection est gardé au lieu d'être
    coupé net. Laisse False pour une simple retouche de détail. Pour une SUPPRESSION, utilise plutôt effacer_zone.
    images_reference : images (pièce jointe, id, chemin) à intégrer DANS la zone ou dont s'inspirer, appelées « image 2 »
    et « image 3 » dans la consigne : "Replace the computer tower with the exact computer from image 2, same angle and
    lighting as the scene". Choisis alors une zone assez grande pour l'objet à sa taille finale. Autant que tu veux :
    au-delà de 2, la 1re reste « image 2 » et toutes les autres sont réunies en une planche « image 3 » (le calcul
    reste celui de 2 références) — passe TOUTES celles que l'utilisateur a jointes à cette zone, la plus parlante en 1er.
    CHANGEMENT DE COULEUR (yeux, cheveux, vêtement…) : demande une teinte NATURELLE et réaliste et ce qu'il faut garder —
    jamais « vivid », « bright », « saturated », « neon ». Ex. "the same eye, same shape and pupil, with a natural
    light-blue iris, keeping the original iris fibres, texture, reflections and lighting".
    motif : MOTIF À GARDER À L'IDENTIQUE (blason, logo, emblème, tatouage, inscription, motif d'un sprite…) — l'image où
    l'utilisateur montre ce motif (pièce jointe, id, chemin), recadrée au plus près si possible. Il est d'abord POSÉ dans
    la zone (étiré sur la sélection « sel:… », sinon centré dans la boîte), puis le modèle le redessine dans le style de
    l'image en gardant ses formes. C'est la seule façon fiable d'obtenir un motif fidèle : NE le mets PAS aussi en
    images_reference et ne le décris pas en détail dans consigne_anglais (une description fausse l'emporte sur l'image) ;
    écris seulement le rendu voulu, ex. "Redraw this shield emblem cleanly in the illustration style of the picture: keep
    exactly the same shapes, layout and colors, only remove the pixelation and blend it into the shield."
    liberte_motif (avec motif seulement) : part redessinée par le modèle. 0,55 par défaut ; 0,4 = très fidèle (des
    défauts du motif d'origine peuvent rester) ; 0,7 = rendu plus propre mais formes moins sûres. Si le motif d'origine
    est en pixel art et que le résultat reste pixelisé, relance à 0,65."""
    try:
        path = _chemin_image(image)
        img = Image.open(path)
        w, h = img.size
        boite, masque = _zone(zone, image, w, h)
        verrous = _verrous_de(image)
        refs, note_refs = _references(images_reference)
        motif_path = _chemin_image(motif) if motif else None
    except (FileNotFoundError, ValueError) as e:
        return str(e)
    denoise = round(max(0.25, min(float(liberte_motif or 0.55), 0.9)), 2) if motif_path else 1
    genants = _verrous_genants(verrous, boite, masque, w, h)
    if genants and not forcer:
        return ("Refusé : la zone touche une zone VERROUILLÉE (" + " ; ".join(f"« {v['description']} » {v['boite']}" for v in genants) +
                "). Réduis la zone, ou demande à l'utilisateur s'il veut vraiment la modifier (forcer=True).")
    if not _have(*_edit_files("auto")):
        return "Qwen-Image-Edit 2511 n'est pas installé : retouche locale impossible."
    bw, bh = boite[2] - boite[0], boite[3] - boite[1]
    m = round(max(bw, bh) * max(0.0, min(marge, 2.0)))
    rec = (max(0, boite[0] - m), max(0, boite[1] - m), min(w, boite[2] + m), min(h, boite[3] + m))
    COMFY_INPUT.mkdir(exist_ok=True)
    nom = "creation_zone_" + uuid.uuid4().hex[:8] + ".png"
    region = img.convert("RGB").crop(rec)
    if motif_path:
        mq = Image.open(masque).convert("L").crop(rec) if masque else None
        region = _poser_motif(region, motif_path, (boite[0] - rec[0], boite[1] - rec[1], boite[2] - rec[0], boite[3] - rec[1]), mq)
    region.save(COMFY_INPUT / nom)
    variantes = max(1, min(int(variantes or 1), 4))
    rapide = qualite != "finale"
    lightning = 8 if rapide and _have(EDIT_2511["lightning"][8]) else 4 if rapide and _have(EDIT_2511["lightning"][4]) else 0
    steps = lightning or 40
    cfg = 1 if lightning else 4
    files = _edit_files("auto")
    prec = "bf16" if files is EDIT_2511["fichiers_bf16"] else "fp8"
    # Où est la zone dans le recadrage : le modèle doit savoir ce qu'il a le droit de changer
    rx0, ry0 = (boite[0] - rec[0]) / (rec[2] - rec[0]), (boite[1] - rec[1]) / (rec[3] - rec[1])
    rx1, ry1 = (boite[2] - rec[0]) / (rec[2] - rec[0]), (boite[3] - rec[1]) / (rec[3] - rec[1])
    consigne = (f"This is a close-up crop of a larger picture. Edit ONLY the region from {rx0:.0%} to {rx1:.0%} of the width "
                f"and from {ry0:.0%} to {ry1:.0%} of the height: {consigne_anglais.strip()} "
                "Everything outside that region must stay exactly the same. Keep the same art style, lighting, colors, "
                "sharpness, perspective and scale, so the edit blends seamlessly into the rest of the picture."
                + (" The motif already drawn in that region is the exact design to keep: same shapes, same layout, same "
                   "proportions and same colors — do not reinterpret, add or remove any part of it, only clean up its "
                   "rendering and blend it into the picture." if motif_path else "")
                + (COULEUR_REALISTE if COULEUR_RE.search(consigne_anglais) else "")
                + (" Image 1 is the crop to edit; the other images are references only." + note_refs if refs else ""))
    seed = _seed(graine)
    job = _job_new("image", modele=EDIT_2511["nom"] + f" {prec} — retouche locale" + (f" Lightning {lightning} étapes" if lightning else " 40 étapes"),
                   prompt=consigne_anglais, prompt_fr=demande_utilisateur, parent=image, source=str(path),
                   zone=list(boite), recadrage=list(rec), adoucissement=adoucissement, post={"type": "incrustation"},
                   masque=str(masque) if masque else None, forcer=bool(genants and forcer), deborder=bool(deborder and masque),
                   verrous=verrous, reglages={"zone": zone, "etapes": steps, "cfg": cfg, "graine": seed, "variantes": variantes,
                                              "precision": prec, "taille_finale": f"{w}×{h}", "images_reference": list(images_reference or [])[:40],
                                              **({"motif": motif, "liberte_motif": denoise} if motif_path else {})},
                   # mesuré le 02/11 : ≈ 100 s fixes + 14,8 s par étape et par variante (×2 si cfg > 1), ×2,25 par photo de référence
                   estimation_s=round(100 + 14.8 * steps * (2 if cfg > 1 else 1) * variantes * ((2 + len(refs)) / 2) ** 2))
    g = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": Path(files[0]).name, "weight_dtype": "default"}},
         "c": {"class_type": "CLIPLoader", "inputs": {"clip_name": Path(files[1]).name, "type": "qwen_image", "device": _te_device()}},
         "v": {"class_type": "VAELoader", "inputs": {"vae_name": Path(files[2]).name}},
         "ms": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["u", 0], "shift": 3.1}},
         "cn": {"class_type": "CFGNorm", "inputs": {"model": ["ms", 0], "strength": 1}},
         "i1": {"class_type": "LoadImage", "inputs": {"image": nom}},
         "sc": {"class_type": "FluxKontextImageScale", "inputs": {"image": ["i1", 0]}}}
    model = ["cn", 0]
    if lightning:
        g["lo"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["cn", 0], "lora_name": Path(EDIT_2511["lightning"][lightning]).name, "strength_model": 1}}
        model = ["lo", 0]
    imgs = {"image1": ["sc", 0]}
    for i, rn in enumerate(refs, start=2):
        g[f"i{i}"] = {"class_type": "LoadImage", "inputs": {"image": rn}}
        imgs[f"image{i}"] = [f"i{i}", 0]
    g["tp"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["c", 0], "vae": ["v", 0], "prompt": consigne, **imgs}}
    g["tn"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["c", 0], "vae": ["v", 0], "prompt": "", **imgs}}
    g["rp"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["tp", 0], "reference_latents_method": "index_timestep_zero"}}
    g["rn"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["tn", 0], "reference_latents_method": "index_timestep_zero"}}
    g["le"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["sc", 0], "vae": ["v", 0]}}
    lat = ["le", 0]
    if variantes > 1:
        g["rb"] = {"class_type": "RepeatLatentBatch", "inputs": {"samples": ["le", 0], "amount": variantes}}
        lat = ["rb", 0]
    g["6"] = {"class_type": "KSampler", "inputs": {"model": model, "positive": ["rp", 0], "negative": ["rn", 0], "latent_image": lat, "seed": seed,
                                                    "steps": steps, "cfg": cfg, "sampler_name": "euler", "scheduler": "simple", "denoise": denoise}}
    g["7"] = {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["v", 0]}}
    g["8"] = {"class_type": "SaveImage", "inputs": {"images": ["7", 0], "filename_prefix": "creation/" + job["id"] + "_zone"}}
    _enqueue(job, ("comfy", g))
    return _reply(job, f" Retouche LOCALE de la zone {list(boite)} (image {w}×{h}) : le reste de l'image est garanti identique "
                       f"au pixel près et la résolution est conservée."
                       + (" Verrou(s) levé(s) seulement sur la zone retouchée, ils protègent toujours le reste : "
                          + " ; ".join(f"« {v['description']} »" for v in genants) + "." if job["forcer"] else "")
                       + f" {variantes} variante(s) : « {job['id']}#1 »"
                       + (f" à « {job['id']}#{variantes} »" if variantes > 1 else "") + ". Si l'utilisateur aime un détail du "
                       "résultat, propose de le verrouiller (verrouiller_zone).")


@mcp.tool()
def fusionner_versions(base: str, source: str, zones: str, adoucissement: int = 0) -> str:
    """Prend une ou plusieurs zones dans une AUTRE version de l'image et les recolle sur la version de base, avec un
    fondu. Instantané, sans IA. Idéal quand un détail était plus beau dans une version précédente : on le récupère
    tel quel au lieu de le redemander au modèle. base, source : id de création (« id#2 » = 2e variante), chemins.
    zones : cases de quadriller_image (calculées sur la BASE), plusieurs séparées par « ; » (« C2:D3 ; F6 »), ou
    « x,y,l,h » en pixels de la base. Si les deux versions n'ont pas la même taille, la source est remise à
    l'échelle de la base (elles doivent avoir le même cadrage)."""
    try:
        pb, ps = _chemin_image(base), _chemin_image(source)
        b, s_ = Image.open(pb).convert("RGB"), Image.open(ps).convert("RGB")
        zs = [_zone(z, base, *b.size) for z in zones.split(";") if z.strip()]
        boites = [x[0] for x in zs]
    except (FileNotFoundError, ValueError) as e:
        return str(e)
    if not boites:
        return "Aucune zone donnée."
    s_ = s_.resize(b.size, Image.LANCZOS) if s_.size != b.size else s_
    out = b.copy()
    for bx, mq in zs:
        f = adoucissement or _fondu_auto(bx)
        out.paste(s_, (0, 0), _masque_forme(Image.open(mq), f) if mq else _masque_fondu(b.size, bx, f))
    RESULTATS.mkdir(exist_ok=True)
    job = _job_new("image", modele="Fusion de versions", prompt=f"zones {zones} reprises de {source}", parent=base,
                   source=str(pb), autre_source=source, zones=[list(x) for x in boites], verrous=_verrous_de(base))
    p = RESULTATS / f"{job['id']}_fusion.png"
    out.save(p)
    job.update(etat="termine", fichiers=[str(p)], debut=time.time(), fin=time.time(), position=0)
    _job_save(job)
    return json.dumps({"id": job["id"], "lien": _link(job), "consigne": "Donne ce lien tel quel ; regarde le résultat "
                       "(vision) pour vérifier que la jonction ne se voit pas, sinon augmente adoucissement ou élargis la zone."},
                      ensure_ascii=False)


@mcp.tool()
def verrouiller_zone(image: str, zone: str, description: str) -> str:
    """Protège un détail que l'utilisateur aime (« j'adore ses yeux », « le logo est parfait ») : la zone ne sera plus
    retouchée par retoucher_zone (sauf forcer=True) et, après une retouche COMPLÈTE avec modifier_image, elle est
    recollée telle quelle sur le résultat. Le verrou se transmet aux versions suivantes. zone : de préférence une
    sélection « sel:nom » (forme exacte de l'objet, selectionner si besoin) ; un rectangle bloque aussi tout le décor
    qu'il recouvre et empêche ensuite d'effacer ou retoucher à côté. Un objet déjà verrouillé à sa forme exacte n'a pas
    besoin d'un 2e verrou (historique_image liste les verrous).
    description : en français, ce qui est protégé. Verrouille dès que l'utilisateur dit qu'un détail lui plaît."""
    try:
        path = _chemin_image(image)
        w, h = Image.open(path).size
        boite, masque = _zone(zone, image, w, h)
        verrous = _verrous_de(image)
    except (FileNotFoundError, ValueError) as e:
        return str(e)
    verrous = [v for v in verrous if v.get("description") != description] + [
        {"description": description, "boite": list(boite), "taille": [w, h], "pose": datetime.now().strftime("%d/%m %H:%M"),
         **({"masque": str(masque)} if masque else {})}]
    _verrous_ecrire(image, verrous)
    return json.dumps({"verrous": [f"« {v['description']} » {v['boite']}" for v in verrous],
                       "consigne": "Confirme à l'utilisateur ce qui est désormais protégé."}, ensure_ascii=False)


@mcp.tool()
def deverrouiller_zone(image: str, description: str = "") -> str:
    """Retire un verrou (par sa description) ou tous les verrous (description vide) d'une image."""
    try:
        verrous = _verrous_de(image)
    except FileNotFoundError as e:
        return str(e)
    reste = [v for v in verrous if description and v.get("description") != description]
    _verrous_ecrire(image, reste)
    return json.dumps({"retires": len(verrous) - len(reste), "restants": [v["description"] for v in reste]}, ensure_ascii=False)


# ───────────────────────────── Suite Craft (Photocraft…) ─────────────────────────────
# Les logiciels Craft tournent en bac à sable (craft-mcp, port 8016) et ne voient que ~/workspace/craft : les images y
# sont copiées à l'aller et les résultats reviennent comme nouvelles versions (même filiation, mêmes verrous).
CRAFT_URL = "http://127.0.0.1:8016/"
CRAFT_ESPACE = Path.home() / "workspace" / "craft"
CRAFT_CLE_FICHIER = Path.home() / "scripts" / "craft_mcp" / ".cle_mcpo"


def _craft(app: str, chemin: str, **corps):
    cle = next((l.split("=", 1)[1].strip().strip('"') for l in CRAFT_CLE_FICHIER.read_text().splitlines() if l.startswith("CRAFT_CLE=")), "")
    r = requests.post(CRAFT_URL + app + "/" + chemin, json=corps, headers={"Authorization": "Bearer " + cle}, timeout=600)
    try:
        d = r.json()
        while isinstance(d, str):
            d = json.loads(d)
    except ValueError:
        d = r.text
    if r.status_code != 200 or (isinstance(d, dict) and ("detail" in d or "error" in d)):
        raise RuntimeError(f"{app} {chemin} : {str(d)[:400]}")
    return d


def _photocraft(id: str, **params):
    return _craft("photocraft", "command_run", id=id, params=params)


def _version_importee(fichier: Path, parent: str, modele: str, titre: str, **meta) -> dict:
    """Range une image venue de Craft comme nouvelle version de `parent` (verrous hérités)."""
    job = _job_new("image", modele=modele, prompt=titre, prompt_fr=titre, parent=parent,
                   source=str(_chemin_image(parent)), verrous=_verrous_de(parent), **meta)
    p = RESULTATS / f"{job['id']}_1.png"
    RESULTATS.mkdir(exist_ok=True)
    Image.open(fichier).convert("RGB").save(p)
    job.update(etat="termine", fichiers=[str(p)], debut=time.time(), fin=time.time(), position=0)
    _job_save(job)
    return job


@mcp.tool()
def effacer_zone(image: str, zone: str, demande_utilisateur: str = "", forcer: bool = False, elargir: int = 6) -> str:
    """EFFACE proprement un élément (personnage, objet, ombre, tache, reste d'objet, silhouette fantôme) avec le
    remplissage d'après le contenu de Photocraft (suite Craft) : le décor autour est prolongé, RIEN n'est inventé,
    pas d'IA générative, instantané (quelques secondes). À utiliser pour toute SUPPRESSION, et en recours dès que
    retoucher_zone a échoué deux fois (objet qui revient, fantôme, flou). Pour remplacer par autre chose : effacer_zone
    puis retoucher_zone (deborder=True) sur la même sélection.
    zone : de préférence une sélection « sel:nom » (forme exacte, ombre comprise si elle a été détourée), sinon comme
    retoucher_zone. Les zones verrouillées à forme exacte sont automatiquement exclues (ce qu'elles protègent reste
    intact même si la sélection les touche) ; un verrou rectangulaire bloque comme pour retoucher_zone (forcer=True
    seulement si l'utilisateur le demande). elargir : pixels ajoutés autour de la sélection pour avaler le contour.
    Le reste de l'image est garanti identique au pixel près. Regarde le résultat (lien) avant de conclure."""
    try:
        path = _chemin_image(image)
        base = Image.open(path).convert("RGB")
        w, h = base.size
        boite, masque = _zone(zone, image, w, h)
        verrous = _verrous_de(image)
    except (FileNotFoundError, ValueError) as e:
        return str(e)
    genants = _verrous_genants(verrous, boite, masque, w, h)
    bloquants = [v for v in genants if _forme_verrou(v, (w, h)) is None]
    if bloquants and not forcer:
        return ("Refusé : la zone touche une zone VERROUILLÉE (" + " ; ".join(f"« {v['description']} » {v['boite']}" for v in bloquants) +
                "). Réduis la zone, ou demande à l'utilisateur s'il veut vraiment la modifier (forcer=True).")
    m = _binaire(Image.open(masque).resize((w, h))) if masque else _rect((w, h), boite)
    if elargir > 0:
        m = m.filter(ImageFilter.MaxFilter(2 * min(int(elargir), 25) + 1))
    for v in genants:   # forme exacte protégée (un peu élargie : le remplissage ne mord pas son contour)
        forme = _forme_verrou(v, (w, h))
        if forme is not None and not forcer:
            m = ImageChops.subtract(m, forme.filter(ImageFilter.MaxFilter(5)))
    if not m.getbbox():
        return "Rien à effacer : la zone est entièrement couverte par des verrous."
    dossier = CRAFT_ESPACE / "creation" / uuid.uuid4().hex[:10]
    dossier.mkdir(parents=True, exist_ok=True)
    base.save(dossier / "image.png")
    m.save(dossier / "masque.png")
    x, y = next((x, y) for y in range(boite[1], boite[3]) for x in range(boite[0], boite[2]) if m.getpixel((x, y)) > 127)
    ouvert = False
    try:
        _craft("photocraft", "doc_open", path=str(dossier / "image.png"))
        ouvert = True
        calque = _craft("photocraft", "doc_place", path=str(dossier / "masque.png"))["layer"]
        _photocraft("layer.rasterize.smartObject", layer=calque)
        _photocraft("select.magicWand", x=x, y=y, tolerance=127, contiguous=False, antiAlias=True)
        _photocraft("layer.delete", layer=calque)
        fond = next(c["id"] for c in _craft("photocraft", "doc_inspect")["layers"] if c["kind"] == "Pixel")
        _photocraft("layer.select", layer=fond)
        _photocraft("edit.fill", contents="contentAware")
        _photocraft("select.deselect")
        _craft("photocraft", "doc_save", path=str(dossier / "resultat.png"))
    except (RuntimeError, requests.RequestException, KeyError, StopIteration) as e:
        return f"Photocraft n'a pas pu effacer la zone : {e}. Repli possible : retoucher_zone."
    finally:
        if ouvert:
            try:
                _craft("photocraft", "doc_close")
            except (RuntimeError, requests.RequestException):
                pass
    # seul l'intérieur du masque change (fondu très court) : le reste est l'original au pixel près
    res = Image.open(dossier / "resultat.png").convert("RGB")
    out = base.copy()
    out.paste(res, (0, 0), m.filter(ImageFilter.GaussianBlur(1.5)))
    out.save(dossier / "final.png")
    job = _version_importee(dossier / "final.png", image, "Photocraft — remplissage d'après le contenu",
                            demande_utilisateur or f"Effacer {zone}", zone=list(m.getbbox()))
    shutil.rmtree(dossier, ignore_errors=True)
    return json.dumps({"id": job["id"], "etat": "termine", "lien": _link(job), "zone_effacee": list(m.getbbox()),
                       "verrous_respectes": [v["description"] for v in genants if v not in bloquants and not forcer],
                       "consigne": "Donne ce lien tel quel à l'utilisateur, regarde le résultat et vérifie qu'il ne reste ni "
                                   "contour ni ombre ; sinon recommence avec elargir plus grand ou une sélection plus large."},
                      ensure_ascii=False)


@mcp.tool()
def envoyer_vers_craft(image: str) -> str:
    """Copie une image dans l'espace de la suite Craft (~/workspace/craft/creation/) pour la travailler toi-même avec
    un logiciel Craft via le catalogue d'outils (photocraft : tampon de clonage, correcteur, calques, filtres,
    sélections ; vectorcraft, lightcraft…). Recours quand les outils automatiques échouent. Ensuite : doc_open sur le
    chemin rendu, tes commandes (command_run), doc_save en PNG dans le même dossier, puis importer_depuis_craft pour
    en faire une nouvelle version. Les sélections enregistrées sont copiées aussi (masques blanc sur noir)."""
    try:
        path = _chemin_image(image)
        w, h = Image.open(path).size
        d, idx = _selections_de(image, w, h)
    except FileNotFoundError as e:
        return str(e)
    dossier = CRAFT_ESPACE / "creation" / (Path(image.replace("#", "_")).stem or uuid.uuid4().hex[:10])
    dossier.mkdir(parents=True, exist_ok=True)
    Image.open(path).convert("RGB").save(dossier / "image.png")
    masques = {}
    for s in idx:
        if (d / f"{s['nom']}.png").is_file():
            shutil.copy(d / f"{s['nom']}.png", dossier / f"selection_{s['nom']}.png")
            masques[s["nom"]] = str(dossier / f"selection_{s['nom']}.png")
    return json.dumps({"image": str(dossier / "image.png"), "selections": masques, "dossier": str(dossier),
                       "consigne": "Ouvre l'image avec photocraft (catalogue d'outils : doc_open path=…). Pour charger une "
                                   "sélection : doc_place du masque, layer.rasterize.smartObject, select.magicWand sur un pixel "
                                   "blanc (contiguous=false), layer.delete du masque, layer.select du calque image. Enregistre "
                                   "avec doc_save path=<dossier>/resultat.png puis appelle importer_depuis_craft."},
                      ensure_ascii=False)


@mcp.tool()
def importer_depuis_craft(chemin: str, parent: str, description: str) -> str:
    """Ramène une image travaillée dans la suite Craft (fichier sous ~/workspace/craft) comme NOUVELLE VERSION de
    `parent` (filiation, verrous et sélections conservés). description : en français, ce qui a été fait. Les zones
    verrouillées de `parent` sont recollées telles quelles, comme après toute retouche."""
    f = Path(chemin).expanduser().resolve()
    if not f.is_file() or not f.is_relative_to(CRAFT_ESPACE.resolve()):
        return f"Fichier introuvable sous {CRAFT_ESPACE} : {chemin}"
    try:
        base = Image.open(_chemin_image(parent)).convert("RGB")
        res = Image.open(f).convert("RGB")
    except (FileNotFoundError, OSError) as e:
        return str(e)
    if res.size != base.size:
        return f"Taille différente de la version parente ({res.size[0]}×{res.size[1]} au lieu de {base.size[0]}×{base.size[1]}) : garde le cadrage."
    for v in _verrous_echelle(_verrous_de(parent), *base.size):
        forme = _forme_verrou(v, base.size)
        res.paste(base, (0, 0), forme if forme is not None else _rect(base.size, v["boite"]))
    tmp = f.with_name(f.stem + "_import.png")
    res.save(tmp)
    job = _version_importee(tmp, parent, "Suite Craft — retouche manuelle", description)
    tmp.unlink(missing_ok=True)
    return json.dumps({"id": job["id"], "etat": "termine", "lien": _link(job),
                       "consigne": "Donne ce lien tel quel à l'utilisateur et vérifie le résultat."}, ensure_ascii=False)


# ───────────────────── Médias pour les montages (Filmcraft, Soundcraft…) ─────────────────────
OPENVERSE = "https://api.openverse.org/v1"
MONTAGE = CRAFT_ESPACE / "montage"
MEDIA_MAX = 400 * 1024 * 1024
_TYPES_MEDIA = ("image/", "audio/", "video/")


def _projet_montage(projet: str) -> Path:
    nom = "".join(c if c.isalnum() or c in "-_" else "-" for c in projet.strip().lower()).strip("-")[:40] or "montage"
    d = MONTAGE / nom
    d.mkdir(parents=True, exist_ok=True)
    return d


def _hote_public(url: str) -> bool:
    import ipaddress
    from urllib.parse import urlparse
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    try:
        adresses = {a[4][0] for a in socket.getaddrinfo(u.hostname, None)}
    except OSError:
        return False
    return all(ipaddress.ip_address(a.split("%")[0]).is_global for a in adresses)


@mcp.tool()
def chercher_medias_libres(requete: str, genre: str = "image", nombre: int = 8, usage_commercial: bool = False) -> str:
    """Cherche sur Internet des images ou des musiques/sons SOUS LICENCE LIBRE (Creative Commons, domaine public :
    Openverse — Wikimedia, Flickr, Freesound, Jamendo…) pour illustrer un montage. `requete` : mots-clés, de préférence
    en ANGLAIS (bien plus de résultats) ; `genre` : "image" ou "audio" ; `usage_commercial` : true si la vidéo sera
    monétisée/publiée par une entreprise. Chaque résultat donne le lien direct du fichier (à passer à telecharger_media),
    l'auteur et la licence (à créditer). Pour un média précis introuvable ici, cherche sur le web puis passe le lien
    DIRECT du fichier à telecharger_media."""
    genre = "audio" if genre.strip().lower() in ("audio", "son", "musique", "music", "sound") else "images"
    params = {"q": requete, "page_size": max(1, min(int(nombre), 20))}
    if usage_commercial:
        params["license_type"] = "commercial"
    try:
        r = requests.get(f"{OPENVERSE}/{genre}/", params=params, timeout=30, headers={"User-Agent": "creation-mcp/1.0"})
        r.raise_for_status()
        res = r.json().get("results", [])
    except (requests.RequestException, ValueError) as e:
        return f"Recherche impossible : {e}"
    if not res:
        return "Aucun résultat : essaie d'autres mots-clés en anglais, plus simples."
    out = []
    for x in res:
        o = {"titre": x.get("title"), "fichier": x.get("url"), "page": x.get("foreign_landing_url"), "auteur": x.get("creator"),
             "licence": f"CC {x.get('license', '').upper()} {x.get('license_version') or ''}".strip() if x.get("license") not in ("cc0", "pdm")
             else ("CC0 (domaine public)" if x.get("license") == "cc0" else "domaine public"), "source": x.get("source")}
        if genre == "audio":
            o["duree_s"] = round((x.get("duration") or 0) / 1000) or None
        else:
            o["taille"] = f"{x.get('width')}×{x.get('height')}" if x.get("width") else None
        out.append({k: v for k, v in o.items() if v})
    return json.dumps({"resultats": out, "rappel": "Crédite l'auteur et la licence (telecharger_media le note dans CREDITS.txt)."},
                      ensure_ascii=False)


@mcp.tool()
def telecharger_media(source: str, projet: str, nom: str = "", credit: str = "") -> str:
    """Met un média dans le dossier d'un projet de montage (~/workspace/craft/montage/<projet>/), le seul que les
    logiciels Craft (Filmcraft, Soundcraft, Photocraft…) peuvent ouvrir. `source` : lien DIRECT d'une image, d'un son
    ou d'une vidéo sur Internet (pas une page web), OU id / lien d'une création (image, vidéo, musique générée par
    toi : tous ses fichiers sont copiés). `nom` : nom de fichier facultatif ; `credit` : « titre — auteur — licence »
    pour un média trouvé sur Internet (ajouté à CREDITS.txt). Renvoie le chemin à donner à Filmcraft (media_import)."""
    d = _projet_montage(projet)
    jid = source.strip().rstrip("/").rsplit("/", 1)[-1].partition("#")[0].partition("?")[0]
    if "/creation/voir/" in source or not source.strip().startswith(("http://", "https://")):
        job = _job_load(jid) if jid else None
        if not job:
            return f"Création inconnue : {source}. Donne un lien direct (http…) ou l'id d'une création."
        copies = []
        for f in job.get("fichiers", []):
            cible = d / (f"{nom}_{len(copies) + 1}{Path(f).suffix}" if nom else Path(f).name)
            shutil.copy2(f, cible)
            copies.append(str(cible))
        return json.dumps({"fichiers": copies, "dossier": str(d)}, ensure_ascii=False) if copies else "Cette création n'a aucun fichier."
    if not _hote_public(source):
        return "Lien refusé : il faut une adresse Internet publique (http/https) pointant directement sur le fichier."
    try:
        with requests.get(source, stream=True, timeout=60, headers={"User-Agent": "Mozilla/5.0 (creation-mcp)"}) as r:
            r.raise_for_status()
            ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
            if not ctype.startswith(_TYPES_MEDIA):
                return (f"Ce lien renvoie « {ctype or 'inconnu'} », pas un média : c'est sans doute une page web. "
                        "Ouvre-la (navigateur) pour trouver le lien direct du fichier (.jpg, .png, .mp3, .wav, .mp4…).")
            from urllib.parse import unquote, urlparse
            base = Path(unquote(urlparse(r.url).path)).name or "media"
            ext = Path(base).suffix.lower() or {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "audio/mpeg": ".mp3",
                                               "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/ogg": ".ogg", "video/mp4": ".mp4"}.get(ctype, "")
            stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in (nom or Path(base).stem))[:60] or "media"
            cible, i = d / f"{stem}{ext}", 1
            while cible.exists():
                i += 1
                cible = d / f"{stem}_{i}{ext}"
            taille = 0
            with open(cible, "wb") as out:
                for bloc in r.iter_content(1 << 16):
                    taille += len(bloc)
                    if taille > MEDIA_MAX:
                        out.close()
                        cible.unlink(missing_ok=True)
                        return "Fichier trop gros (plus de 400 Mo)."
                    out.write(bloc)
    except requests.RequestException as e:
        return f"Téléchargement impossible : {e}"
    with open(d / "CREDITS.txt", "a") as c:
        c.write(f"{cible.name} : {credit or 'crédit non précisé'} — {source}\n")
    return json.dumps({"fichier": str(cible), "type": ctype, "taille_ko": taille // 1024, "dossier": str(d),
                       "credits": str(d / "CREDITS.txt")}, ensure_ascii=False)


@mcp.tool()
def publier_montage(chemin: str, description: str) -> str:
    """Montre à l'utilisateur un fichier terminé dans un logiciel Craft (vidéo exportée par Filmcraft, son de
    Soundcraft, image, PDF…) : il est copié dans les créations et un lien d'aperçu est renvoyé, à donner TEL QUEL.
    `chemin` : fichier sous ~/workspace/craft (ex. la vidéo exportée) ; `description` : ce que c'est, en français.
    Les crédits (CREDITS.txt du projet) sont joints s'ils existent."""
    f = Path(chemin).expanduser().resolve()
    if not f.is_relative_to(CRAFT_ESPACE.resolve()) or not f.is_file():
        return f"Fichier introuvable dans l'espace Craft : {chemin}"
    genre = {".mp4": "video", ".webm": "video", ".mov": "video", ".mp3": "musique", ".wav": "musique", ".flac": "musique",
             ".ogg": "musique", ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image"}.get(f.suffix.lower(), "fichier")
    meta = {}
    credits = f.parent / "CREDITS.txt"
    if credits.is_file():
        meta["reglages"] = {"Crédits": credits.read_text()[-3000:]}
    job = _job_new(genre, modele="Suite Craft — montage", prompt=description, prompt_fr=description, **meta)
    RESULTATS.mkdir(exist_ok=True)
    cible = RESULTATS / f"{job['id']}_1{f.suffix.lower()}"
    shutil.copy2(f, cible)
    job.update(etat="termine", fichiers=[str(cible)], debut=time.time(), fin=time.time(), position=0)
    _job_save(job)
    return json.dumps({"id": job["id"], "lien": _link(job), "consigne": "Donne ce lien tel quel à l'utilisateur."}, ensure_ascii=False)


def _apercu_selections(path: Path, d: Path, idx: list, titre: str, parent: str) -> dict:
    """Image de contrôle : chaque sélection teintée de sa couleur et contournée, avec son nom."""
    img = Image.open(path).convert("RGB")
    w, h = img.size
    out = img.convert("RGBA")
    dessin = Image.new("RGBA", img.size, (0, 0, 0, 0))
    dd = ImageDraw.Draw(dessin)
    try:
        police = ImageFont.truetype(POLICE, max(14, w // 60))
    except OSError:
        police = ImageFont.load_default()
    for x in idx:
        c = x.get("couleur", "#00d4ff").lstrip("#")
        rgb = tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
        m = Image.open(d / f"{x['nom']}.png").convert("L").resize((w, h))
        out = Image.alpha_composite(out, Image.composite(Image.new("RGBA", (w, h), rgb + (110,)), Image.new("RGBA", (w, h), (0, 0, 0, 0)), m))
        bord = ImageChops.difference(m.filter(ImageFilter.MaxFilter(5)), m)
        out = Image.alpha_composite(out, Image.composite(Image.new("RGBA", (w, h), rgb + (255,)), Image.new("RGBA", (w, h), (0, 0, 0, 0)), bord))
        bx = x["boite"]
        dd.text((bx[0] + 4, max(0, bx[1] - w // 50)), x["nom"], font=police, fill=(255, 255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0, 255))
    out = Image.alpha_composite(out, dessin).convert("RGB")
    job = _job_new("image", modele="Sélections", prompt=titre, parent=parent)
    f = RESULTATS / f"{job['id']}_selections.png"
    RESULTATS.mkdir(exist_ok=True)
    out.save(f)
    job.update(etat="termine", fichiers=[str(f)], debut=time.time(), fin=time.time(), position=0)
    _job_save(job)
    return job


@mcp.tool()
def selections_image(image: str) -> str:
    """Sélections (objets détourés) disponibles sur une image : celles que l'utilisateur a faites avec ✏️ Sélectionner
    dans la visionneuse (baguette magique, pinceau) et celles faites avec selectionner. Chacune s'utilise comme zone
    « sel:nom » dans retoucher_zone, fusionner_versions et verrouiller_zone. Montre l'aperçu à l'utilisateur."""
    try:
        path = _chemin_image(image)
        d, idx = _selections_de(image)
    except FileNotFoundError as e:
        return str(e)
    if not idx:
        return json.dumps({"selections": [], "consigne": "Aucune sélection. L'utilisateur peut détourer l'élément lui-même "
                           "(bouton ✏️ Sélectionner sous l'image), ou toi avec selectionner(image, objet en anglais, nom)."}, ensure_ascii=False)
    job = _apercu_selections(path, d, idx, "sélections : " + ", ".join(x["nom"] for x in idx), image)
    return json.dumps({"selections": [{"zone": f"sel:{x['nom']}", "boite": x["boite"], "part_image": f"{x['aire']:.1%}"} for x in idx],
                       "apercu": _link(job), "consigne": "Donne le lien de l'aperçu tel quel."}, ensure_ascii=False)


@mcp.tool()
def selectionner(image: str, objet_anglais: str, nom: str, couleur: str = "#00d4ff") -> str:
    """Détoure TOI-MÊME un élément de l'image (SAM 3, quelques secondes, sans pause de l'IA) à partir de mots anglais
    simples : "jar", "left hand", "flintlock pistol", "computer tower" (32 mots-clés au plus ; un seul objet de ce
    type est retenu, le plus probable). Enregistre la sélection sous `nom` (en français) et renvoie un aperçu à
    MONTRER à l'utilisateur pour qu'il valide avant la retouche ; s'il n'est pas satisfait, il peut l'ajuster avec
    ✏️ Sélectionner. image : id de création (« id#2 » pour la 2e variante)."""
    jid, _, rang = (image or "").partition("#")
    job = _job_load(jid) if jid and "/" not in jid else None
    if not job:
        return "selectionner a besoin de l'id d'une création (voir images_recentes / historique_image)."
    n = int(rang) if rang.isdigit() else 1
    try:
        r = requests.post(f"{ORCH_LOCAL}/creation/segmenter/{jid}/{n}", json={"texte": objet_anglais}, timeout=700).json()
        if r.get("error"):
            return "Détourage impossible : " + r["error"]
        w = requests.post(f"{ORCH_LOCAL}/creation/selections/{jid}/{n}", json={"nom": nom, "masque": r["masque"], "couleur": couleur}, timeout=60).json()
    except requests.RequestException as e:
        return f"Détourage impossible : {e}"
    if w.get("error"):
        return f"Rien de détouré pour « {objet_anglais} » ({w['error']}) : essaie d'autres mots, ou demande à l'utilisateur de le faire avec ✏️ Sélectionner."
    d, idx = _selections_de(image)
    apercu = _apercu_selections(_chemin_image(image), d, [x for x in idx if x["nom"] == w["nom"]], f"sélection « {w['nom']} » ({objet_anglais})", image)
    return json.dumps({"zone": f"sel:{w['nom']}", "part_image": f"{w['aire']:.1%}", "boite": w["boite"], "apercu": _link(apercu),
                       "consigne": "Montre l'aperçu (lien tel quel) et fais valider la sélection AVANT de retoucher. "
                                   f"Lien pour l'ajuster à la main : {ORCH_PUBLIC}/creation/selection/{jid}?n={n}"}, ensure_ascii=False)


@mcp.tool()
def ouvrir_atelier(image: str = "", nouvelle_toile: str = "") -> str:
    """Donne le lien de l'ATELIER 🎨 à l'utilisateur, pour qu'il te MONTRE ce qu'il veut au lieu de l'écrire :
    détourer à la baguette magique, déplacer / agrandir / tourner / retourner un élément, insérer une image (photo
    d'un objet réel) à la bonne place et à la bonne profondeur, garder des éléments au premier plan, poser des
    briques et un mannequin en 3D dans l'espace de la photo. Il clique ensuite sur « 📤 Envoyer à Qwen » et te donne
    l'id de la maquette (lire_atelier puis harmoniser_atelier). image : id de création à travailler ;
    nouvelle_toile : « 1920x1088 » pour composer une image NOUVELLE à partir de zéro (bac à sable en briques)."""
    if nouvelle_toile:
        try:
            l, h = [int(x) for x in nouvelle_toile.lower().replace("×", "x").split("x")[:2]]
        except ValueError:
            l, h = 1920, 1088
        r = requests.post(f"{ORCH_LOCAL}/creation/atelier-api/toile", json={"largeur": l, "hauteur": h}, timeout=30).json()
        return json.dumps({"lien": ORCH_PUBLIC + r["atelier"], "consigne": "Donne ce lien : l'utilisateur compose sa scène en briques (🧱), "
                           "puis « 📤 Envoyer à Qwen » ; ensuite modifier_image sur la maquette (« turn this blockout into … »)."}, ensure_ascii=False)
    jid, _, rang = (image or "").partition("#")
    if not _job_load(jid):
        return "Donne l'id d'une création (images_recentes), ou nouvelle_toile pour partir de zéro."
    return json.dumps({"lien": f"{ORCH_PUBLIC}/creation/atelier/{jid}?n={int(rang) if rang.isdigit() else 1}",
                       "consigne": "Donne ce lien tel quel et explique en une phrase ce qu'il peut y faire."}, ensure_ascii=False)


def _atelier_api(image: str) -> str | None:
    jid, _, rang = (image or "").partition("#")
    if not jid or "/" in jid or not _job_load(jid):
        return None
    return f"{ORCH_LOCAL}/creation/atelier-api/{jid}/{int(rang) if rang.isdigit() else 1}"


def _appel(methode: str, url: str, corps: dict | None = None, delai: int = 600) -> dict:
    r = requests.request(methode, url, json=corps, timeout=delai)
    d = r.json()
    if isinstance(d, dict) and d.get("error"):
        raise RuntimeError(d["error"])
    return d


@mcp.tool()
def etapes_atelier(image: str) -> str:
    """Structure d'un projet de l'atelier : ses calques (nom, description), ceux qui sont devenus des ÉTAPES
    (projets à part, avec leur dernière version) et, si ce projet est lui-même une étape, le projet dont il vient.
    image : id de la création de base du projet (celle ouverte dans l'atelier)."""
    api = _atelier_api(image)
    if not api:
        return "Donne l'id de la création ouverte dans l'atelier."
    try:
        return json.dumps(_appel("GET", api + "/etapes"), ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        return f"Impossible : {e}"


@mcp.tool()
def extraire_calque(image: str, calque: str) -> str:
    """Isole un calque du projet en ÉTAPE : il devient une création à part (l'objet seul sur fond blanc), que tu peux
    transformer SANS toucher au reste — ex. modifier_image(étape, "Redraw this machine as a hand-drawn anime-style
    illustration, same angle and proportions, plain white background", images_reference=[image de base] pour le
    style). Ensuite remplacer_calque pour le remettre à sa place. calque : son nom (ou id)."""
    api = _atelier_api(image)
    if not api:
        return "Donne l'id de la création ouverte dans l'atelier."
    try:
        r = _appel("POST", api + f"/calque/{requests.utils.quote(calque)}/extraire", {})
    except Exception as e:  # noqa: BLE001
        return f"Impossible : {e} (vois etapes_atelier pour les noms des calques)"
    return json.dumps({"etape": r["id"], "lien": f"{ORCH_PUBLIC}/creation/voir/{r['id']}", "atelier_de_l_etape": ORCH_PUBLIC + r["atelier"],
                       "consigne": "Transforme maintenant l'étape (modifier_image ou retoucher_zone sur cet id), garde un fond uni, "
                                   "puis remplacer_calque(image, calque, id du résultat)."}, ensure_ascii=False)


@mcp.tool()
def remplacer_calque(image: str, calque: str, nouvelle_image: str, detourer: bool = True) -> str:
    """Réinjecte une version transformée (typiquement le résultat d'une étape) à la place d'un calque du projet :
    détourée automatiquement (detourer=True, conseillé si elle a un fond), à la même position, hauteur, rotation,
    miroir et profondeur. nouvelle_image : id de création (« id#2 » = 2e variante)."""
    api = _atelier_api(image)
    if not api:
        return "Donne l'id de la création ouverte dans l'atelier."
    try:
        r = _appel("POST", api + f"/calque/{requests.utils.quote(calque)}/remplacer", {"creation": nouvelle_image, "detourer": detourer})
    except Exception as e:  # noqa: BLE001
        return f"Impossible : {e}"
    return json.dumps({"calque": r["calque"]["nom"], "version": nouvelle_image, "consigne": "C'est en place (l'atelier ouvert se met à jour "
                       "tout seul). Fais assembler_atelier puis harmoniser_atelier, ou propose à l'utilisateur de vérifier dans l'atelier."},
                      ensure_ascii=False)


@mcp.tool()
def assembler_atelier(image: str) -> str:
    """Assemble le projet de l'atelier tel qu'il est enregistré (calques, places libérées, premiers plans, profondeur)
    en une MAQUETTE, sans que l'utilisateur ait à cliquer sur « Envoyer à Qwen ». Renvoie l'id de la maquette, à
    passer à harmoniser_atelier (ou à modifier_image pour une toile vierge)."""
    api = _atelier_api(image)
    if not api:
        return "Donne l'id de la création ouverte dans l'atelier."
    try:
        r = _appel("POST", api + "/assembler", {})
    except Exception as e:  # noqa: BLE001
        return f"Impossible : {e}"
    return json.dumps({"maquette": r["id"], "lien": ORCH_PUBLIC + r["lien"], "consigne": "Montre la maquette (lien), puis harmoniser_atelier(maquette)."},
                      ensure_ascii=False)


def _maquette(image: str) -> dict | None:
    j = _job_load((image or "").partition("#")[0]) if image and "/" not in image else None
    return j if j and j.get("atelier") else None


@mcp.tool()
def lire_atelier(maquette: str) -> str:
    """Ce que l'utilisateur a composé dans l'ATELIER (🎨, bouton « Envoyer à Qwen ») : calques placés (objets
    détourés ou importés, rendus de briques 3D), avec leur nom, la description qu'il a écrite, leur boîte, échelle,
    rotation, miroir, profondeur, et ce qui reste au premier plan. maquette : l'id donné par l'atelier.
    Regarde aussi la maquette avec la vision : c'est le plan EXACT voulu (position, taille, orientation)."""
    j = _maquette(maquette)
    if not j:
        return "Ce n'est pas une maquette de l'atelier (l'id est donné par le bouton « 📤 Envoyer à Qwen »)."
    return json.dumps({"maquette": j["id"], "lien": _link(j), "image_de_depart": j.get("parent"), "plan": j["atelier"]["plan"],
                       "consigne": "Résume à l'utilisateur ce que tu as compris, puis harmoniser_atelier."}, ensure_ascii=False)


@mcp.tool()
def harmoniser_atelier(maquette: str, consigne_anglais: str = "", qualite: str = "rapide", variantes: int = 0,
                       images_reference: list[str] | None = None, demande_utilisateur: str = "") -> str:
    """Transforme la maquette de l'atelier en image finie : les objets placés par l'utilisateur sont intégrés
    naturellement (lumière, ombres de contact, perspective, matières, raccords), les places libérées sont comblées,
    en GARDANT exactement la position, la taille, l'orientation et la silhouette qu'il a choisies. Seule la zone
    calculée par l'atelier change (le reste et le premier plan restent identiques au pixel). consigne_anglais : ce
    qu'il faut en plus (aspect, usure, détails), en anglais ; les descriptions des calques sont ajoutées
    automatiquement. images_reference : photos de l'objet réel (ex. sa pièce jointe) pour plus de fidélité.
    Pour une maquette sur TOILE VIERGE (scène composée en briques), utilise plutôt modifier_image sur la maquette."""
    j = _maquette(maquette)
    if not j:
        return "Ce n'est pas une maquette de l'atelier (l'id est donné par le bouton « 📤 Envoyer à Qwen »)."
    plan = j["atelier"]["plan"]
    morceaux = []
    for k in plan.get("calques", []):
        d = f"\"{k['nom']}\"" + (f" ({k['description']})" if k.get("description") else "")
        if k.get("rendu_3d"):
            d += ": the flat colored blocks are only a placeholder showing where and how big it must be — replace them with the real object"
        morceaux.append(d)
    texte = ("This picture is a rough collage made by the user: objects were cut out and pasted in place. Turn it into a "
             "seamless, finished picture. Keep EXACTLY the position, size, orientation and outline of every pasted object; "
             "integrate them naturally: matching lighting and color grading, correct perspective, soft contact shadows and "
             "occlusion, consistent texture detail and sharpness with the rest of the scene."
             + (" Objects: " + "; ".join(morceaux) + "." if morceaux else "")
             + (" Areas where an object was moved away must be filled with the background that belongs there, without any trace of the object." if plan.get("places_liberees") else "")
             + (" " + consigne_anglais.strip() if consigne_anglais.strip() else ""))
    variantes = variantes or (1 if images_reference else 2)   # une photo de référence multiplie le calcul par 2,25
    return retoucher_zone(maquette, "masque:" + j["atelier"]["zone"], texte, qualite=qualite, variantes=variantes, marge=0.35,
                          demande_utilisateur=demande_utilisateur or "Harmoniser la maquette de l'atelier", forcer=True,
                          images_reference=images_reference)


# ───────────────── Plan de création (méthode REA appliquée aux images) ─────────────────
# Le plan vit dans un fichier : l'interprète (gardien) le relit à Qwen à chaque reprise automatique, après chaque
# génération, jusqu'à ce que toutes les exigences soient vérifiées.
PLANS = HOME / "plans"
STATUTS = {"a_faire": "⬜", "en_cours": "🔄", "fait": "✅", "a_refaire": "↩️", "abandonne": "✖️"}


def _plan_texte(pl: dict) -> str:
    l = [f"PLAN {pl['id']} — objectif : {pl['objectif']}", "Demande d'origine (à relire mot à mot) :", pl["demande"], "", "Exigences :"]
    l += [f"  {STATUTS.get(e['statut'], '⬜')} E{i} {e['texte']}" + (f" — {e['note']}" if e.get("note") else "") for i, e in enumerate(pl["exigences"], 1)]
    l += ["", "Étapes :"]
    l += [f"  {STATUTS.get(e['statut'], '⬜')} {i}. {e['texte']}" + (f" — {e['note']}" if e.get("note") else "") for i, e in enumerate(pl["etapes"], 1)]
    if pl.get("analyse"):
        l += ["", "Analyse : " + pl["analyse"]]
    return "\n".join(l)


@mcp.tool()
def plan_creation(demande_utilisateur: str, objectif: str, analyse: str, exigences: list[str], etapes: list[str]) -> str:
    """À appeler AVANT de lancer une création en plusieurs temps (image retouchée en plusieurs passes, assemblage…).
    Relis la demande plusieurs fois et analyse-la sous plusieurs angles (sujet, composition, proportions, style,
    lumière, détails cités, ce qui ne doit PAS changer, ce qui est implicite) : `analyse` résume ces angles.
    exigences : une phrase VÉRIFIABLE par exigence, tirée de la demande (tout ce que l'utilisateur a dit, y compris
    « garder … », « pas … »). etapes : l'ordre des opérations (une génération / retouche par étape, avec contrôle).
    demande_utilisateur : la demande COMPLÈTE de l'utilisateur, recopiée telle quelle.
    Après chaque résultat tu seras relancé automatiquement avec ce plan : tiens-le à jour (plan_creation_maj)."""
    PLANS.mkdir(exist_ok=True)
    pid = uuid.uuid4().hex[:8]
    pl = {"id": pid, "cree": time.time(), "demande": demande_utilisateur.strip(), "objectif": objectif.strip(), "analyse": analyse.strip(),
          "exigences": [{"texte": e.strip(), "statut": "a_faire"} for e in exigences if e.strip()],
          "etapes": [{"texte": e.strip(), "statut": "a_faire"} for e in etapes if e.strip()]}
    (PLANS / f"{pid}.json").write_text(json.dumps(pl, ensure_ascii=False, indent=1))
    return (f"plan_creation_id:{pid}\n" + _plan_texte(pl) + "\n\nMontre ce plan à l'utilisateur en bref, puis lance la 1re étape. "
            "Tu n'as pas besoin de son accord pour continuer : il n'est pas forcément devant son écran.")


@mcp.tool()
def plan_creation_maj(plan_id: str, quoi: str, numero: int, statut: str, note: str = "") -> str:
    """Met à jour le plan : quoi = "exigence" ou "etape", numero (1, 2…), statut = a_faire / en_cours / fait /
    a_refaire / abandonne, note = la preuve (ce que tu as vu sur l'image) ou ce qui manque. Une exigence n'est « fait »
    que si tu l'as VÉRIFIÉE sur le résultat avec la vision."""
    f = PLANS / f"{Path(plan_id).name}.json"
    if not f.is_file():
        return "Plan inconnu."
    pl = json.loads(f.read_text())
    liste = pl["exigences" if quoi.startswith("exig") else "etapes"]
    if not 1 <= numero <= len(liste):
        return f"Numéro hors du plan (1 à {len(liste)})."
    if statut not in STATUTS:
        return "Statut : " + ", ".join(STATUTS)
    liste[numero - 1].update(statut=statut, note=note.strip()[:400])
    f.write_text(json.dumps(pl, ensure_ascii=False, indent=1))
    reste = [e for e in pl["exigences"] if e["statut"] not in ("fait", "abandonne")]
    return _plan_texte(pl) + ("\n\nToutes les exigences sont vérifiées : tu peux conclure avec le lien final." if not reste
                              else f"\n\n{len(reste)} exigence(s) encore à satisfaire.")


@mcp.tool()
def plan_creation_lire(plan_id: str) -> str:
    """Relit le plan (demande d'origine, exigences cochées, étapes)."""
    f = PLANS / f"{Path(plan_id).name}.json"
    return _plan_texte(json.loads(f.read_text())) if f.is_file() else "Plan inconnu."


# ───────────────── Veille mémoire : ComfyUI ne doit jamais étouffer Qwen ─────────────────
# Les outils de l'atelier (SAM 3, MoGe, BiRefNet) et les créations légères chargent des modèles dans ComfyUI pendant
# que Qwen tourne ; ComfyUI les garde. Si la mémoire libre s'effondre (swap, compaction), Qwen ralentit fortement.
VEILLE_LOG = HOME / "veille_memoire.log"
SEUIL_LIBRE_GO = 20


def _mem_dispo_go() -> float:
    for l in open("/proc/meminfo"):
        if l.startswith("MemAvailable:"):
            return int(l.split()[1]) / 1048576
    return 0.0


def _comfy_rss_go() -> float:
    try:
        pid = subprocess.run(["pgrep", "-f", "ComfyUI/.venv/bin/python3 main.py"], capture_output=True, text=True).stdout.split()[0]
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * 4096 / 2 ** 30
    except (IndexError, OSError, ValueError):
        return 0.0


def _comfy_occupe() -> bool:
    try:
        q = requests.get(COMFY + "/queue", timeout=5).json()
        return bool(q.get("queue_running") or q.get("queue_pending"))
    except (requests.RequestException, ValueError):
        return True


# Filet de sécurité (incident du 04/11 : ComfyUI inactif gardait 33 Go après un manque de mémoire, Halogen figé ≈ 15 min) :
# dès que ComfyUI ne fait rien, qu'aucune création n'est en route et qu'il garde plus de SEUIL_RSS_GO deux relevés de
# suite, on lui fait rendre sa mémoire — que la mémoire libre soit déjà basse ou pas encore.
SEUIL_RSS_GO = 12
PERIODE_VEILLE_S = 30


def _veille_memoire() -> None:
    gros = bas = 0
    while True:
        time.sleep(PERIODE_VEILLE_S)
        if _comfy_occupe() or not _verrou_comfy.acquire(blocking=False):
            gros = bas = 0
            continue
        try:
            libre, rss = _mem_dispo_go(), _comfy_rss_go()
            gros = gros + 1 if rss > SEUIL_RSS_GO else 0
            bas = bas + 1 if libre < SEUIL_LIBRE_GO and rss > 6 else 0
            if gros < 2 and bas < 2:   # deux relevés de suite : laisse finir un détourage en rafale
                continue
            _free_comfy()
            time.sleep(8)
            action = "libération des modèles de ComfyUI"
            if (_comfy_rss_go() > SEUIL_RSS_GO or _mem_dispo_go() < SEUIL_LIBRE_GO) and _comfy_rss_go() > 6 and not _comfy_occupe():
                _restart_comfy()
                subprocess.run(["sudo", "-n", "/usr/local/bin/compact-memory.sh"], timeout=60, capture_output=True)
                action = "redémarrage de ComfyUI + compaction"
            with open(VEILLE_LOG, "a") as j:
                j.write(f"{time.strftime('%d/%m %H:%M:%S')} mémoire libre {libre:.1f} Go (ComfyUI {rss:.1f} Go) → {action} → "
                        f"{_mem_dispo_go():.1f} Go libres, ComfyUI {_comfy_rss_go():.1f} Go\n")
            gros = bas = 0
        except Exception as e:  # noqa: BLE001
            with open(VEILLE_LOG, "a") as j:
                j.write(f"{time.strftime('%d/%m %H:%M:%S')} erreur de veille : {e}\n")
        finally:
            _verrou_comfy.release()


@mcp.tool()
def historique_image(image: str) -> str:
    """Toutes les versions qui ont mené à cette image (de la plus récente à la première), avec la consigne de chaque
    étape, la zone retouchée, les verrous et le lien. Sert à retrouver la version où un détail était réussi, puis à le
    récupérer avec fusionner_versions."""
    par_fichier = {}
    for f in JOBS.glob("*.json"):
        try:
            j = json.loads(f.read_text())
        except ValueError:
            continue
        for k, x in enumerate(j.get("fichiers", []), 1):
            par_fichier[x] = f"{j['id']}#{k}" if len(j.get("fichiers", [])) > 1 else j["id"]
        for x in j.get("fichiers_bruts", []):
            par_fichier.setdefault(x, j["id"])
    chaine, vus, cur = [], set(), image
    while cur and cur not in vus and len(chaine) < 40:
        vus.add(cur)
        jid = cur.partition("#")[0]
        j = _job_load(jid) if "/" not in jid else None
        if j is None:
            jid = par_fichier.get(cur)
            j = _job_load(jid.partition("#")[0]) if jid else None
            if j is None:
                chaine.append({"image": cur, "note": "fichier envoyé ou externe (début de l'historique)"})
                break
            cur = jid
        chaine.append({"id": cur, "date": datetime.fromtimestamp(j.get("cree", 0)).strftime("%d/%m %H:%M"),
                       "outil": j.get("modele"), "consigne": (j.get("prompt") or "")[:160], "zone": j.get("zone") or j.get("zones"),
                       "verrous": [v["description"] for v in j.get("verrous", [])], "lien": _link(j)})
        src = j.get("source")
        cur = j.get("parent") or (src if src and "/" not in src else par_fichier.get(src) if src else None)
    return json.dumps({"versions": chaine}, ensure_ascii=False)


# ───────────────────────────── Vidéos ─────────────────────────────
def _wan_graph(mid: str, mode: str, prompt: str, neg: str, w: int, h: int, frames: int, fps: int, seed: int, rapide: bool, img: str | None, prefix: str,
               boucle: bool = False) -> dict:
    # Échantillonneur euler partout (les modèles officiels de Wan 2.1 / 5B utilisent uni_pc) : uni_pc appelle un
    # solveur linéaire HIP qui échoue à s'allouer quand la mémoire GPU est presque pleine (HIPSOLVER_STATUS_ALLOC_FAILED).
    m = VIDEO_MODELS[mid]
    files = m["fichiers"][mode]
    g: dict = {}
    if m["famille"] == "wan22_5b":
        g = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": Path(files[0]).name, "weight_dtype": "default"}},
             "c": {"class_type": "CLIPLoader", "inputs": {"clip_name": Path(UMT5_8).name, "type": "wan", "device": _te_device()}},
             "v": {"class_type": "VAELoader", "inputs": {"vae_name": Path(WAN22_VAE).name}},
             "ms": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["u", 0], "shift": 8}},
             "p": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": prompt}},
             "n": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": neg}},
             "l": {"class_type": "Wan22ImageToVideoLatent", "inputs": {"vae": ["v", 0], "width": w, "height": h, "length": frames, "batch_size": 1}},
             "k": {"class_type": "KSampler", "inputs": {"model": ["ms", 0], "positive": ["p", 0], "negative": ["n", 0], "latent_image": ["l", 0], "seed": seed,
                                                         "steps": 20, "cfg": 5, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}}}
        if img:
            g["img"] = {"class_type": "LoadImage", "inputs": {"image": img}}
            g["l"]["inputs"]["start_image"] = ["img", 0]
        last = "k"
    else:
        te = UMT5_16 if m["prec"] == "fp16" and _have(UMT5_16) else UMT5_8
        g["c"] = {"class_type": "CLIPLoader", "inputs": {"clip_name": Path(te).name, "type": "wan", "device": _te_device()}}
        g["v"] = {"class_type": "VAELoader", "inputs": {"vae_name": Path(WAN21_VAE).name}}
        g["p"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": prompt}}
        g["n"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": neg}}
        pos, negc = ["p", 0], ["n", 0]
        if mode == "i2v":
            g["img"] = {"class_type": "LoadImage", "inputs": {"image": img}}
            g["i2v"] = {"class_type": "WanImageToVideo", "inputs": {"positive": pos, "negative": negc, "vae": ["v", 0], "width": w, "height": h,
                                                                   "length": frames, "batch_size": 1, "start_image": ["img", 0]}}
            if boucle:   # boucle parfaite : la dernière image est imposée = la première (gabarit officiel « first-last frame »)
                g["i2v"]["class_type"] = "WanFirstLastFrameToVideo"
                g["i2v"]["inputs"]["end_image"] = ["img", 0]
            if m["famille"] == "wan21":
                g["cvl"] = {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": "clip_vision_h.safetensors"}}
                g["cve"] = {"class_type": "CLIPVisionEncode", "inputs": {"clip_vision": ["cvl", 0], "image": ["img", 0], "crop": "none"}}
                if boucle:
                    g["i2v"]["inputs"]["clip_vision_start_image"] = ["cve", 0]
                    g["i2v"]["inputs"]["clip_vision_end_image"] = ["cve", 0]
                else:
                    g["i2v"]["inputs"]["clip_vision_output"] = ["cve", 0]
            pos, negc, lat = ["i2v", 0], ["i2v", 1], ["i2v", 2]
        else:
            g["l"] = {"class_type": "EmptyHunyuanLatentVideo", "inputs": {"width": w, "height": h, "length": frames, "batch_size": 1}}
            lat = ["l", 0]
        if m["famille"] == "wan21":
            g["u"] = {"class_type": "UNETLoader", "inputs": {"unet_name": Path(files[0]).name, "weight_dtype": "default"}}
            g["ms"] = {"class_type": "ModelSamplingSD3", "inputs": {"model": ["u", 0], "shift": 8}}
            g["k"] = {"class_type": "KSampler", "inputs": {"model": ["ms", 0], "positive": pos, "negative": negc, "latent_image": lat, "seed": seed,
                                                           "steps": 30, "cfg": 6, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}}
            last = "k"
        else:  # Wan 2.2 A14B : expert « bruit fort » puis expert « bruit faible »
            steps, split, cfg, shift = (4, 2, 1, 5) if rapide else (20, 10, 3.5, 8)
            for tag, f in (("hi", files[0]), ("lo", files[1])):
                g["u" + tag] = {"class_type": "UNETLoader", "inputs": {"unet_name": Path(f).name, "weight_dtype": "default"}}
                src = ["u" + tag, 0]
                if rapide:
                    g["lr" + tag] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": src, "strength_model": 1.0,
                                                                                    "lora_name": Path(LORA[mode][0 if tag == "hi" else 1]).name}}
                    src = ["lr" + tag, 0]
                g["ms" + tag] = {"class_type": "ModelSamplingSD3", "inputs": {"model": src, "shift": shift}}
            g["k1"] = {"class_type": "KSamplerAdvanced", "inputs": {"model": ["mshi", 0], "add_noise": "enable", "noise_seed": seed, "steps": steps, "cfg": cfg,
                                                                    "sampler_name": "euler", "scheduler": "simple", "positive": pos, "negative": negc,
                                                                    "latent_image": lat, "start_at_step": 0, "end_at_step": split, "return_with_leftover_noise": "enable"}}
            g["k2"] = {"class_type": "KSamplerAdvanced", "inputs": {"model": ["mslo", 0], "add_noise": "disable", "noise_seed": 0, "steps": steps, "cfg": cfg,
                                                                    "sampler_name": "euler", "scheduler": "simple", "positive": pos, "negative": negc,
                                                                    "latent_image": ["k1", 0], "start_at_step": split, "end_at_step": 10000,
                                                                    "return_with_leftover_noise": "disable"}}
            last = "k2"
    g["d"] = {"class_type": "VAEDecode", "inputs": {"samples": [last, 0], "vae": ["v", 0]}}
    g["cv"] = {"class_type": "CreateVideo", "inputs": {"images": ["d", 0], "fps": fps}}
    g["s"] = {"class_type": "SaveVideo", "inputs": {"video": ["cv", 0], "filename_prefix": prefix, "format": "auto", "format.codec": "auto"}}
    return g


def _ltx25_graph(mode: str, prompt: str, neg: str, w: int, h: int, frames: int, fps: int, seed: int, img: str | None, prefix: str) -> dict:
    # Repris du gabarit officiel ComfyUI video_ltx2_5_t2v/i2v.json (sous-graphe aplati, amélioration de prompt désactivée :
    # Qwen écrit déjà le prompt). Passe 1 à mi-résolution (8 sigmas distillés), latent vidéo agrandi ×2, passe 2 (3 sigmas).
    g = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": Path(VIDEO_MODELS["ltx25"]["fichiers"][mode][0]).name, "weight_dtype": "default"}},
         "c": {"class_type": "CLIPLoader", "inputs": {"clip_name": Path(LTX25["te"]).name, "type": "ltxv", "device": _te_device()}},
         "v": {"class_type": "VAELoader", "inputs": {"vae_name": Path(LTX25["vae"]).name}},
         "va": {"class_type": "VAELoader", "inputs": {"vae_name": Path(LTX25["audio"]).name}},
         "up": {"class_type": "LatentUpscaleModelLoader", "inputs": {"model_name": Path(LTX25["up"]).name}},
         "p": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": prompt}},
         "n": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": neg}},
         "cond": {"class_type": "LTXVConditioning", "inputs": {"positive": ["p", 0], "negative": ["n", 0], "frame_rate": float(fps)}},
         "lv": {"class_type": "EmptyLTXVLatentVideo", "inputs": {"width": w // 2, "height": h // 2, "length": frames, "batch_size": 1}},
         "la": {"class_type": "LTXVEmptyLatentAudio", "inputs": {"audio_vae": ["va", 0], "frames_number": frames, "frame_rate": fps, "batch_size": 1}},
         "g1": {"class_type": "LTXVDualCFGGuider", "inputs": {"model": ["u", 0], "positive": ["cond", 0], "negative": ["cond", 1], "video_cfg": 1, "audio_cfg": 1}},
         "s1": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler_ancestral"}},
         "sig1": {"class_type": "ManualSigmas", "inputs": {"sigmas": "1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0"}},
         "bruit1": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
         "sep1": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["k1", 0]}},
         "agr": {"class_type": "LTXVLatentUpsampler", "inputs": {"samples": ["sep1", 0], "upscale_model": ["up", 0], "vae": ["v", 0]}},
         "sig2": {"class_type": "ManualSigmas", "inputs": {"sigmas": "0.85, 0.7250, 0.4219, 0.0"}},
         "bruit2": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
         "g2": {"class_type": "LTXVDualCFGGuider", "inputs": {"model": ["u", 0], "positive": ["cond", 0], "negative": ["cond", 1], "video_cfg": 1, "audio_cfg": 1}},
         "s2": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler_ancestral"}},
         "sep2": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["k2", 0]}},
         "d": {"class_type": "VAEDecodeTiled", "inputs": {"samples": ["sep2", 0], "vae": ["v", 0], "tile_size": 512, "overlap": 64,
                                                          "temporal_size": 64, "temporal_overlap": 16}},
         "da": {"class_type": "LTXVAudioVAEDecode", "inputs": {"samples": ["sep2", 1], "audio_vae": ["va", 0]}},
         "cv": {"class_type": "CreateVideo", "inputs": {"images": ["d", 0], "audio": ["da", 0], "fps": float(fps)}},
         "s": {"class_type": "SaveVideo", "inputs": {"video": ["cv", 0], "filename_prefix": prefix, "format": "auto", "format.codec": "auto"}}}
    lat1, lat2 = ["lv", 0], ["agr", 0]
    if mode == "i2v":
        g["img"] = {"class_type": "LoadImage", "inputs": {"image": img}}
        g["rs"] = {"class_type": "ResizeImageMaskNode", "inputs": {"input": ["img", 0], "resize_type": "scale longer dimension",
                                                                    "resize_type.longer_size": 1536, "scale_method": "lanczos"}}
        g["pre"] = {"class_type": "LTXVPreprocess", "inputs": {"image": ["rs", 0], "img_compression": 18}}
        g["i1"] = {"class_type": "LTXVImgToVideoInplace", "inputs": {"vae": ["v", 0], "image": ["pre", 0], "latent": lat1, "strength": 0.7, "bypass": False}}
        g["i2"] = {"class_type": "LTXVImgToVideoInplace", "inputs": {"vae": ["v", 0], "image": ["pre", 0], "latent": lat2, "strength": 1.0, "bypass": False}}
        lat1, lat2 = ["i1", 0], ["i2", 0]
    g["av1"] = {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": lat1, "audio_latent": ["la", 0]}}
    g["av2"] = {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": lat2, "audio_latent": ["sep1", 1]}}
    g["k1"] = {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["bruit1", 0], "guider": ["g1", 0], "sampler": ["s1", 0], "sigmas": ["sig1", 0],
                                                                 "latent_image": ["av1", 0]}}
    g["k2"] = {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["bruit2", 0], "guider": ["g2", 0], "sampler": ["s2", 0], "sigmas": ["sig2", 0],
                                                                 "latent_image": ["av2", 0]}}
    return g


def _kandinsky5_graph(mid: str, mode: str, prompt: str, neg: str, w: int, h: int, frames: int, fps: int, seed: int, img: str | None, prefix: str) -> dict:
    # Repris des gabarits officiels ComfyUI video_kandinsky5_t2v/i2v.json (50 étapes, cfg 5, euler_ancestral/beta, shift 5).
    g = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": Path(VIDEO_MODELS[mid]["fichiers"][mode][0]).name, "weight_dtype": "default"}},
         "c": {"class_type": "DualCLIPLoader", "inputs": {"clip_name1": Path(KANDINSKY5["te"]).name, "clip_name2": Path(KANDINSKY5["clip_l"]).name,
                                                          "type": "kandinsky5", "device": _te_device()}},
         "v": {"class_type": "VAELoader", "inputs": {"vae_name": Path(KANDINSKY5["vae"]).name}},
         "ms": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["u", 0], "shift": 5}},
         "p": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": prompt}},
         "n": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["c", 0], "text": neg}},
         "i2v": {"class_type": "Kandinsky5ImageToVideo", "inputs": {"positive": ["p", 0], "negative": ["n", 0], "vae": ["v", 0],
                                                                    "width": w, "height": h, "length": frames, "batch_size": 1}},
         "k": {"class_type": "KSampler", "inputs": {"model": ["ms", 0], "positive": ["i2v", 0], "negative": ["i2v", 1], "latent_image": ["i2v", 2],
                                                    "seed": seed, "steps": 50, "cfg": 5, "sampler_name": "euler_ancestral", "scheduler": "beta", "denoise": 1}}}
    last = ["k", 0]
    if mode == "i2v":
        g["img"] = {"class_type": "LoadImage", "inputs": {"image": img}}
        g["sc"] = {"class_type": "ImageScale", "inputs": {"image": ["img", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center"}}
        g["i2v"]["inputs"]["start_image"] = ["sc", 0]
        g["rep"] = {"class_type": "ReplaceVideoLatentFrames", "inputs": {"destination": ["k", 0], "source": ["i2v", 3], "index": 0}}
        g["norm"] = {"class_type": "NormalizeVideoLatentStart", "inputs": {"latent": ["rep", 0], "start_frame_count": 4, "reference_frame_count": 5}}
        last = ["norm", 0]
    g["d"] = {"class_type": "VAEDecode", "inputs": {"samples": last, "vae": ["v", 0]}}
    g["cv"] = {"class_type": "CreateVideo", "inputs": {"images": ["d", 0], "fps": float(fps)}}
    g["s"] = {"class_type": "SaveVideo", "inputs": {"video": ["cv", 0], "filename_prefix": prefix, "format": "auto", "format.codec": "auto"}}
    return g


@mcp.tool()
def generer_video(prompt_anglais: str, modele: str = "wan22-14b-fp8", image_depart: str = "", duree_secondes: float = 5, format_image: str = "paysage",
                  resolution: str = "720p", rapide: bool = True, prompt_negatif_anglais: str = "", graine: int = 0, demande_utilisateur: str = "",
                  boucle: bool = False) -> str:
    """Génère une vidéo. prompt_anglais : EN ANGLAIS, décris la scène ET le mouvement ET la caméra
    (ex. "slow dolly-in", "aerial drone shot flying forward", "handheld"). modele : voir catalogue_creation
    (wan22-14b-fp8 conseillé ; ltx25 pour une vidéo AVEC SON — décris alors aussi les sons ; kandinsky5-pro / -lite ;
    wan22-5b ou wan21-1.3b pour aller vite). image_depart : pour animer une image
    (chemin ou id de création, voir images_recentes) ; vide = texte → vidéo. duree_secondes : 1 à 8 (5 conseillé ; ltx25 jusqu'à 10, kandinsky5 5 max).
    format_image : paysage, portrait ou carre. resolution : 480p ou 720p. rapide : mode 4 étapes (A14B seulement).
    boucle : True = boucle PARFAITE (la dernière image est forcée identique à la première) pour un GIF ou un fond animé
    infini ; demande une image_depart et un modèle Wan (wan22-14b-fp8 conseillé). Décris un mouvement CYCLIQUE
    (vagues, nuages, pluie, cheveux au vent, lumières qui clignotent), pas un trajet. Ensuite : boucler_video(id)."""
    if modele not in VIDEO_MODELS:
        return f"Modèle inconnu : {modele}. Choix : {', '.join(VIDEO_MODELS)}"
    mode = "i2v" if image_depart else "t2v"
    m = VIDEO_MODELS[modele]
    if boucle and (mode != "i2v" or m["famille"] not in ("wan22", "wan21")):
        return ("boucle=True demande une image_depart (génère d'abord l'image avec generer_image) et un modèle Wan 14B "
                "(wan22-14b-fp8 ou wan21-…). Sinon : génère la vidéo normalement puis boucler_video(id, methode='fondu').")
    if not _video_ok(modele, mode):
        dispo = [k for k in VIDEO_MODELS if _video_ok(k, mode)]
        return f"{m['nom']} ({'image → vidéo' if mode == 'i2v' else 'texte → vidéo'}) n'est pas (encore) installé. Disponibles : {', '.join(dispo) or 'aucun'}."
    free = _free_for(m["ram"]) + _liberable_par_pause()   # 29/11 : toute vidéo met Qwen en pause avant le calcul
    if m["ram"] > free - 6:
        plus_leger = [k for k, v in sorted(VIDEO_MODELS.items(), key=lambda kv: -kv[1]["qualite"]) if v["ram"] < free - 6 and _video_ok(k, mode)]
        return (f"Pas assez de mémoire libre pour {m['nom']} (≈ {m['ram']} Go nécessaires, {free:.0f} Go libres). "
                f"Modèles qui passent maintenant : {', '.join(plus_leger) or 'aucun — attends la fin des autres travaux'}. Demande à l'utilisateur ou choisis le premier.")
    fam = m["famille"]
    fps = 24 if fam in ("wan22_5b", "ltx25", "kandinsky5") else 16
    if fam == "ltx25":   # dimensions multiples de 64 : la 1re passe tourne à mi-résolution (latent ÷ 32)
        base = (1280, 704) if resolution == "720p" else (768, 448)
    elif fam == "kandinsky5":
        base = (1280, 768) if resolution == "720p" and modele == "kandinsky5-pro" else (768, 512)
    elif fam == "wan22_5b" or resolution == "720p" and modele != "wan21-1.3b":
        base = (1280, 704) if fam == "wan22_5b" else (1280, 720)
    else:
        base = (832, 480)
    w, h = {"paysage": base, "portrait": base[::-1], "carre": (min(base),) * 2}.get(format_image, base)
    if fam == "ltx25":
        frames = int(max(1, min(duree_secondes, 10)) * fps) // 8 * 8 + 1
    elif fam == "kandinsky5":
        frames = min(int(max(1, duree_secondes) * fps) // 4 * 4 + 1, 121)
    else:
        frames = int(max(1, min(duree_secondes, 8)) * fps) // 4 * 4 + 1
    seed = _seed(graine)
    neg = prompt_negatif_anglais or {"ltx25": NEG_LTX, "kandinsky5": NEG_KANDINSKY}.get(fam, NEG_VIDEO)
    rap = bool(rapide and fam == "wan22" and _have(*LORA[mode]))
    img = None
    if mode == "i2v":
        try:
            img = _upload_input(image_depart)
        except FileNotFoundError as e:
            return str(e)
    # Secondes par image générée, pour Qwen en pause. Mesuré le 27/10/2026 : Wan 2.2 5B, 49 images en 1280×704 = 880 s
    # (≈ 16,5 s/image). Les autres modèles sont extrapolés depuis cette mesure (à remplacer quand ils auront tourné).
    # Mesuré le 05/11/2026 : Kandinsky 5 Lite, 49 images en 768×512 = 4 835 s (95 s/étape : le PyTorch de Fedora n'a pas
    # de flash attention, ComfyUI retombe sur l'attention « sub-quadratic »). Depuis, ComfyUI tourne sur le PyTorch d'AMD
    # avec flash attention : Kandinsky 5 Lite 20 s/étape au lieu de 95 ; LTX-2.5, 73 images en 1280×704 = 294 s ;
    # Kandinsky 5 Pro, 25 images en 768×512 = 2 772 s.
    per_frame = ({"wan22": 13 if rap else 85, "wan22_5b": 16.5, "wan21": 55, "ltx25": 3.5,
                  "kandinsky5": 250 if modele == "kandinsky5-pro" else 50}[fam] * (w * h) / (1280 * 704) * (1.5 if m["prec"] == "fp16" else 1))
    job = _job_new("video", modele=m["nom"] + (" · mode rapide 4 étapes" if rap else "") + (" · boucle parfaite" if boucle else ""), boucle=boucle, prompt=prompt_anglais, negatif=neg, prompt_fr=demande_utilisateur,
                   source=image_depart or None, reglages={"taille": f"{w}×{h}", "duree_s": round(frames / fps, 1), "images": frames, "fps": fps, "graine": seed},
                   estimation_s=round(60 + per_frame * frames))
    if fam == "ltx25":
        graphe = _ltx25_graph(mode, prompt_anglais, neg, w, h, frames, fps, seed, img, "creation/" + job["id"])
    elif fam == "kandinsky5":
        graphe = _kandinsky5_graph(modele, mode, prompt_anglais, neg, w, h, frames, fps, seed, img, "creation/" + job["id"])
    else:
        graphe = _wan_graph(modele, mode, prompt_anglais, neg, w, h, frames, fps, seed, rap, img, "creation/" + job["id"], boucle=boucle)
    _enqueue(job, ("comfy", graphe))
    return _reply(job, " Une vidéo prend plusieurs minutes : préviens l'utilisateur de l'estimation.")


# ───────────────────────────── Musique ─────────────────────────────
def _ace_up() -> bool:
    try:
        return requests.get(ACE + "/gradio_api/info", timeout=3).status_code == 200
    except requests.RequestException:
        return False


def _ace_run(job: dict, args: list) -> None:
    try:
        r = requests.post(ACE + "/gradio_api/call/__call__", json={"data": args}, timeout=30)
        eid = r.json()["event_id"]
        job.update(etat="en_cours", debut=time.time())
        _job_save(job)
        result, event = None, None
        with requests.get(f"{ACE}/gradio_api/call/__call__/{eid}", stream=True, timeout=1800) as s:
            for line in s.iter_lines(decode_unicode=True):
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:") and event in ("complete", "error"):
                    result = (event, line[5:].strip())
                    break
        if not result or result[0] == "error":
            raise RuntimeError("ACE-Step a renvoyé une erreur : " + (result[1] if result else "pas de réponse"))
        data = json.loads(result[1])
        src = data[0]["path"] if isinstance(data[0], dict) else data[0]
        dst = RESULTS / (job["id"] + Path(src).suffix)
        shutil.copy(src, dst)
        job.update(etat="termine", fichiers=[str(dst)], fin=time.time())
    except Exception as e:  # noqa: BLE001 — tout échec doit remonter dans la visionneuse
        job.update(etat="erreur", erreur=str(e)[:1500], fin=time.time())
    _job_save(job)


@mcp.tool()
def generer_musique(style_tags_anglais: str, paroles: str = "", duree_secondes: int = 90, etapes: int = 60, graine: int = 0,
                    demande_utilisateur: str = "") -> str:
    """Compose un morceau avec ACE-Step. style_tags_anglais : tags anglais séparés par des virgules
    (genre, instruments, ambiance, tempo, voix), ex. "french pop, female vocals, acoustic guitar, warm, 95 BPM".
    paroles : avec balises [verse] [chorus] [bridge] sur leur propre ligne (la langue des paroles est
    libre : le français est chanté en français) ; vide ou "[instrumental]" = instrumental.
    duree_secondes : 10 à 240. etapes : 60 conseillé (27 = plus rapide, moins fin)."""
    if not _ace_up():
        return "ACE-Step ne répond pas (service ace-step-gui arrêté ?)."
    lyrics = paroles.strip() or "[instrumental]"
    dur = max(10, min(int(duree_secondes), 240))
    seed = _seed(graine) % (2 ** 31)
    job = _job_new("musique", modele="ACE-Step", prompt=style_tags_anglais, paroles=lyrics, prompt_fr=demande_utilisateur,
                   reglages={"duree_s": dur, "etapes": etapes, "graine": seed}, estimation_s=round(20 + dur * 15 * etapes / 60))  # mesuré : 20 s ≈ 280 s, 30 s ≈ 490 s (60 étapes)
    args = ["mp3", dur, style_tags_anglais, lyrics, etapes, 15.0, "euler", "apg", 10.0, str(seed), 0.5, 0.0, 3.0, True, False, True, None, 0.0, 0.0,
            False, 0.5, None, "none", 1.0]
    _enqueue(job, ("ace", args))
    return _reply(job)


# ───────────────────────────── Voix (Qwen3-TTS, Chatterbox) ─────────────────────────────
# Une voix est une création (type « voix ») : un court extrait de référence et sa transcription. Elle appartient donc à
# son auteur comme les autres créations et se retrouve dans « Mes créations ». generer_voix lit ensuite n'importe quel
# texte avec elle (type « voix_off »). Les moteurs tournent dans leurs propres environnements (versions de transformers
# incompatibles) : voix_service.py est lancé à la demande et s'arrête seul après 5 min sans travail.
VOIX = Path.home() / "scripts" / "voix"
# 21/11/2026 : 8021/8022 repris le 17/11 par Atelier Pixel et Savoirs (mcpo) → generer_voix parlait à mcpo. Ports 18021/18022 (8030+ = aperçus web du Pilote).
MOTEURS_VOIX = {"qwen": 18021, "chatterbox": 18022}
PHRASE_VOIX = {"fr": "Bonjour. Je suis la voix de ce personnage, et voici comment je parle quand je raconte une histoire, "
                     "doucement d'abord, puis avec un peu plus d'énergie !",
               "en": "Hello. I am the voice of this character, and this is how I sound when I tell a story, "
                     "softly at first, then with a little more energy!"}
AUDIO_EXT = (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".opus", ".aac", ".webm", ".mp4", ".mov", ".mkv")


def _voix_service(moteur: str) -> str:
    url = f"http://127.0.0.1:{MOTEURS_VOIX[moteur]}"
    def _pret() -> bool:   # un AUTRE serveur sur ce port ne doit jamais passer pour le moteur de voix
        try:
            return requests.get(url + "/etat", timeout=2).json().get("moteur") == moteur
        except (requests.RequestException, ValueError, AttributeError):
            return False
    if _pret():
        return url
    log = open(VOIX / f"{moteur}.log", "ab")
    subprocess.Popen([str(VOIX / moteur / ".venv" / "bin" / "python3"), str(VOIX / "voix_service.py"), moteur, str(MOTEURS_VOIX[moteur])],
                     cwd=VOIX, stdout=log, stderr=log, start_new_session=True, env={**os.environ, "HF_HUB_OFFLINE": "1"})
    for _ in range(90):
        time.sleep(2)
        if _pret():
            return url
    raise RuntimeError(f"Le moteur de voix {moteur} ne démarre pas (voir {VOIX / (moteur + '.log')}).")


def _voix_run(job: dict, tache: tuple) -> None:
    moteur, route, corps = tache
    job.update(etat="en_cours", debut=time.time(), position=0)
    _job_save(job)
    r = requests.post(_voix_service(moteur) + route, json=corps, timeout=3600)
    if r.status_code != 200:
        raise RuntimeError(f"Moteur de voix {moteur} : {r.text[:800]}")
    d = r.json()
    job.update(etat="termine", fichiers=[d["sortie"]], fin=time.time())
    job.setdefault("reglages", {})["duree_audio_s"] = d.get("duree_s")
    _job_save(job)


def _audio_source(src: str) -> Path:
    """Fichier audio (ou vidéo avec son) : id de création, chemin, ou nom d'un fichier envoyé dans le chat."""
    jid = (src or "").strip().rstrip("/").rsplit("/", 1)[-1].partition("#")[0]
    job = _job_load(jid) if jid else None
    if job:
        for f in job.get("fichiers", []):
            if f.lower().endswith(AUDIO_EXT):
                return Path(f)
        raise FileNotFoundError(f"La création {jid} n'a pas de fichier audio ni vidéo.")
    if src and Path(src).is_file():
        return Path(src)
    hits = sorted(UPLOADS.glob("*" + Path(src or "?").name), key=lambda p: p.stat().st_mtime, reverse=True)
    if hits:
        return hits[0]
    raise FileNotFoundError(f"Audio introuvable : {src!r}. Donne l'id d'une création ou le nom du fichier envoyé dans le chat.")


@mcp.tool()
def creer_voix(description_anglais: str, nom: str, langue: str = "fr", texte_exemple: str = "", demande_utilisateur: str = "") -> str:
    """INVENTE une voix qui n'existe pas, à partir d'une description (Qwen3-TTS VoiceDesign), et l'enregistre comme
    création réutilisable : son id sert ensuite de `voix` dans generer_voix, pour que le même personnage garde toujours
    la même voix. description_anglais : EN ANGLAIS, précise : genre, âge, hauteur (grave/aiguë), timbre (rauque, doux,
    nasal, clair), débit, émotion, accent éventuel. Ex. "Male, around 70 years old, deep and slightly hoarse voice,
    slow and warm delivery, kind grandfather telling a bedtime story". nom : nom du personnage ou de la voix.
    langue : fr, en, de, es, it, pt, ru, ja, ko, zh. texte_exemple : la phrase dite par l'extrait (vide = phrase type).
    ≈ 1 min. Fais écouter le résultat à l'utilisateur avant de l'utiliser pour tout un film."""
    texte = texte_exemple.strip() or PHRASE_VOIX.get(langue, PHRASE_VOIX["en"])
    job = _job_new("voix", modele="Qwen3-TTS VoiceDesign", nom=nom.strip() or "Voix", prompt=description_anglais, prompt_fr=demande_utilisateur,
                   ref_texte=texte, langue=langue, reglages={"nom": nom, "langue": langue, "origine": "inventée"}, estimation_s=60)
    _enqueue(job, ("voix", ("qwen", "/concevoir", {"description": description_anglais, "texte": texte, "langue": langue,
                                                  "sortie": str(RESULTS / f"{job['id']}.wav")})))
    return _reply(job, f" Une fois prête, la voix « {nom} » s'utilise avec generer_voix(texte, voix=\"{job['id']}\").")


@mcp.tool()
def cloner_voix(audio: str, nom: str, transcription: str = "", debut_secondes: float = 0, duree_secondes: float = 12,
                langue: str = "fr", demande_utilisateur: str = "") -> str:
    """Crée une voix réutilisable à partir d'un ENREGISTREMENT (fichier audio ou vidéo envoyé dans le chat, ou id d'une
    création avec du son). UNIQUEMENT la voix de l'utilisateur, d'une personne qui a donné son accord, ou une voix sous
    licence libre (Common Voice, LibriVox) : en France la voix d'une personne est protégée comme son image. Refuse de
    cloner une personne connue ou un tiers sans accord. Garde 5 à 15 s de parole claire, sans musique
    (debut_secondes, duree_secondes). transcription : le texte EXACT dit dans cet extrait (nettement meilleure
    ressemblance ; sinon seul le timbre est copié). Renvoie un id à utiliser comme `voix` dans generer_voix."""
    try:
        src = _audio_source(audio)
    except FileNotFoundError as e:
        return str(e)
    duree = max(3.0, min(float(duree_secondes or 12), 20.0))
    job = _job_new("voix", modele="Voix clonée", nom=nom.strip() or "Voix", prompt=f"Extrait de {src.name}", prompt_fr=demande_utilisateur,
                   ref_texte=transcription.strip(), langue=langue, source=audio,
                   reglages={"nom": nom, "langue": langue, "origine": "enregistrement", "extrait": f"{debut_secondes:g} s → +{duree:g} s"})
    sortie = RESULTS / f"{job['id']}.wav"
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(max(0.0, float(debut_secondes))), "-t", str(duree), "-i", str(src),
                        "-vn", "-ac", "1", "-ar", "24000", "-af", "loudnorm=I=-18:TP=-2", str(sortie)], capture_output=True, text=True, timeout=120)
    if r.returncode or not sortie.is_file():
        job.update(etat="erreur", erreur="Lecture de l'enregistrement impossible : " + r.stderr[-500:], fin=time.time())
        _job_save(job)
        return job["erreur"]
    job.update(etat="termine", fichiers=[str(sortie)], debut=time.time(), fin=time.time())
    _job_save(job)
    return json.dumps({"id": job["id"], "etat": "termine", "lien": _link(job), "voix": job["id"],
                       "consigne": "Donne le lien tel quel. Utilise generer_voix(texte, voix=id) pour faire parler cette voix."
                       + ("" if transcription.strip() else " Sans transcription, seul le timbre est copié : demande le texte exact de l'extrait pour une meilleure ressemblance.")},
                      ensure_ascii=False)


@mcp.tool()
def generer_voix(texte: str, voix: str, langue: str = "", moteur: str = "qwen", expressivite: float = 0.5, demande_utilisateur: str = "") -> str:
    """Lit un texte à voix haute (voix off, narration, réplique d'un personnage) avec une voix de la bibliothèque.
    voix : id renvoyé par creer_voix ou cloner_voix (le même id pour toutes les répliques d'un personnage).
    texte : le texte exact, ponctué (la ponctuation donne le rythme ; « … » = hésitation). Une réplique ou un plan par
    appel pour un film ; les longs textes sont découpés en phrases automatiquement. langue : vide = celle de la voix.
    moteur : "qwen" (Qwen3-TTS, par défaut) ou "chatterbox" (Chatterbox Multilingual : autre rendu, parfois plus
    naturel en français ; expressivite 0.3 calme → 0.9 très expressif). Le fichier .wav sert ensuite au montage
    (telecharger_media(id, projet))."""
    v = _job_load(voix.strip().rstrip("/").rsplit("/", 1)[-1])
    if not v or v.get("type") != "voix":
        return f"Voix inconnue : {voix}. Crée-la d'abord avec creer_voix ou cloner_voix."
    if v.get("etat") != "termine" or not v.get("fichiers"):
        return f"La voix {voix} n'est pas encore prête (état : {v.get('etat')}). Appelle attendre_resultat(\"{v['id']}\")."
    if moteur not in MOTEURS_VOIX:
        return "moteur : qwen ou chatterbox."
    lang = (langue or v.get("langue") or "fr").lower()[:2]
    job = _job_new("voix_off", modele="Qwen3-TTS" if moteur == "qwen" else "Chatterbox Multilingual", prompt=texte, prompt_fr=demande_utilisateur,
                   source_creation=v["id"], voix=v["id"], nom=v.get("nom"),
                   reglages={"voix": v.get("nom"), "langue": lang, "moteur": moteur}, estimation_s=round(30 + len(texte) * 0.25))
    _enqueue(job, ("voix", (moteur, "/dire", {"texte": texte, "langue": lang, "ref_audio": v["fichiers"][0], "ref_texte": v.get("ref_texte", ""),
                                              "sortie": str(RESULTS / f"{job['id']}.wav"), "expressivite": float(expressivite)})))
    return _reply(job)


# ───────────────────────── Parole : transcription et doublage (21/11/2026) ─────────────────────────
# Moteurs dans ~/scripts/parole (Whisper sur le PROCESSEUR, voix Qwen3-TTS). Pas dans la file des créations : un doublage
# dure longtemps et ne doit pas bloquer les images ; il tourne dans sa propre unité systemd.
PAROLE = Path.home() / "scripts" / "parole"


def _media_partage(src: str) -> Path:
    """Comme _audio_source, mais SEULEMENT une création ou un fichier envoyé dans le chat (jamais un chemin du disque :
    l'outil est ouvert à tous les comptes)."""
    p = _audio_source(src)
    rp = p.resolve()
    if not (rp.is_relative_to(RESULTS.resolve()) or rp.is_relative_to(UPLOADS.resolve())):
        raise FileNotFoundError("Donne l'id d'une création ou le nom d'un fichier envoyé dans le chat.")
    return p


@mcp.tool()
def transcrire_audio(audio: str, langue: str = "fr", horodatage: bool = True) -> str:
    """ÉCOUTE un fichier audio ou vidéo et renvoie ce qui est dit (Whisper large-v3-turbo, local) : vidéo ou son
    envoyé dans le chat, ou id d'une création (voix off, chanson, vidéo). Sert aussi à VÉRIFIER toi-même qu'une voix
    générée dit bien le texte voulu (mot tronqué, mauvais mot) au lieu de supposer. langue : fr, en… ou "auto".
    horodatage=True : [m:ss] devant chaque phrase. ≈ 1/5 de la durée (1 min de son ≈ 12 s), 15 min de son au plus ;
    au-delà, propose doubler_video ou l'outil Transcrire du clic droit (fichiers de l'ordinateur)."""
    try:
        src = _media_partage(audio)
    except FileNotFoundError as e:
        return str(e)
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                       capture_output=True, text=True)
    try:
        duree = float(r.stdout.strip())
    except ValueError:
        duree = 0
    if duree > 15 * 60:
        return f"Trop long pour une transcription directe ({duree / 60:.0f} min > 15 min)."
    code = ("import sys,json;sys.path.insert(0,%r);import parole_commun as pc;"
            "s=pc.transcrire(sys.argv[1],None if sys.argv[2]=='auto' else sys.argv[2]);print(json.dumps(s,ensure_ascii=False))") % str(PAROLE)
    r = subprocess.run(["nice", "-n", "5", "python3", "-c", code, str(src), langue or "fr"], capture_output=True, text=True, timeout=600)
    if r.returncode:
        return "Transcription impossible : " + r.stderr[-500:]
    segs = json.loads(r.stdout.strip().splitlines()[-1])
    if not segs:
        return json.dumps({"texte": "", "note": "Aucune parole entendue (musique seule, silence ou son trop faible)."}, ensure_ascii=False)
    def mm(t):
        return f"{int(t // 60)}:{int(t % 60):02d}"
    texte = "\n".join((f"[{mm(x['debut'])}] " if horodatage else "") + x["texte"] for x in segs)
    return json.dumps({"fichier": src.name, "duree_s": round(duree, 1), "phrases": len(segs), "texte": texte[:20000]}, ensure_ascii=False)


@mcp.tool()
def doubler_video(video: str, accent: str = "anglais", voix: str = "auto", fond: str = "auto", demande_utilisateur: str = "") -> str:
    """DOUBLE une vidéo EN ANGLAIS (seule langue proposée) avec la voix de la personne qui parle : transcription → correction et
    traduction par toi (Qwen) → voix clonée (Qwen3-TTS) recalée sur chaque phrase → fond sonore conservé → vidéo
    finale + sous-titres .srt dans les deux langues. video : vidéo envoyée dans le chat ou id d'une création.
    accent : "anglais" (prononciation d'un anglophone, seul le timbre de la voix est gardé) ou "francais" (on entend
    l'accent français de l'orateur, clonage complet) ; demande-le à l'utilisateur s'il ne l'a pas dit. voix : "auto" = clonée depuis la vidéo elle-même, ou id d'une
    voix de la bibliothèque (studio de voix, cloner_voix). UNIQUEMENT la voix de l'utilisateur ou d'une personne qui a
    donné son accord (refuse une personne connue ou un tiers). fond : "auto"/"garder" (musique et bruits séparés de la
    voix), "bas" (original à −20 dB, façon documentaire), "aucun". Pas de synchronisation des lèvres.
    Long : ≈ 3 × la durée de la vidéo (mesuré : 1 min → 2 min 30 à 5 min). Donne le lien et l'estimation ; attendre_resultat(id) pour suivre."""
    try:
        src = _media_partage(video)
    except FileNotFoundError as e:
        return str(e)
    if fond not in ("auto", "garder", "bas", "aucun"):
        return "fond : auto, garder, bas ou aucun."
    if accent not in ("anglais", "francais"):
        return "accent : anglais ou francais."
    langue = "en"   # consigne de l'administrateur (21/11/2026) : doublage en anglais seulement
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                       capture_output=True, text=True)
    try:
        duree = float(r.stdout.strip())
    except ValueError:
        return "Vidéo illisible."
    job = _job_new("doublage", modele="Doublage (Whisper + Qwen + Qwen3-TTS)", nom=f"{src.stem} ({langue})", prompt=f"Doublage en {langue} de {src.name}",
                   prompt_fr=demande_utilisateur, source=video, langue=langue,
                   reglages={"langue": langue, "accent": accent, "voix": voix, "fond": fond, "duree_video_s": round(duree)}, estimation_s=round(duree * 3 + 180))
    travail = RESULTS / f"{job['id']}_travail"
    cmd = ["systemd-run", "--user", f"--unit=doublage-{job['id']}", "--nice=10", "/usr/bin/python3", str(PAROLE / "doubler.py"), str(src),
           "--langue", langue, "--accent", accent, "--voix", voix, "--fond", fond, "--travail", str(travail),
           "--sortie", str(RESULTS / f"{job['id']}.mp4"), "--job", str(JOBS / f"{job['id']}.json")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        job.update(etat="erreur", erreur="Lancement impossible : " + r.stderr[-500:], fin=time.time())
        _job_save(job)
        return job["erreur"]
    job.update(etat="en_cours", debut=time.time(), position=0)
    _job_save(job)
    return json.dumps({"id": job["id"], "etat": "en_cours", "lien": _link(job), "estimation_s": job["estimation_s"],
                       "consigne": "Donne ce lien et la durée estimée. Le doublage tourne à part : tu restes disponible. "
                                   "attendre_resultat(id) pour savoir quand c'est prêt ; puis vérifie un passage avec transcrire_audio."},
                      ensure_ascii=False)


# ───────────────────────────── Lire / écouter une vidéo (23/11/2026) ─────────────────────────────
# Qwen3-VL 30B-A3B q8 (Ollama, images horodatées) et Qwen3-Omni 30B-A3B (transformers, images + son). Aucun des deux
# ne tient à côté de Qwen : travail « exclusif » de la file (Qwen en pause, puis relancé). Script commun :
# ~/scripts/video_ia/analyser_video.py. Résultat : texte dans le travail (attendre_resultat) + page dans la visionneuse.
ANALYSE_VIDEO = Path.home() / "scripts" / "video_ia" / "analyser_video.py"
PY_OMNI = Path.home() / "ComfyUI" / ".venv" / "bin" / "python"
ANALYSE_MOTEURS = {"vl": ("Qwen3-VL 30B-A3B", "/usr/bin/python3", 15 * 60),
                   "omni": ("Qwen3-Omni 30B-A3B", str(PY_OMNI), 5 * 60)}


def _analyse_page(job: dict, texte: str) -> Path:
    import html as _h
    page = RESULTS / f"{job['id']}.html"
    page.write_text("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                    "<style>body{font:15px/1.55 system-ui;margin:16px;background:#111;color:#eee}"
                    "h1{font-size:16px;color:#7fd}.q{color:#aaa;font-style:italic}pre{white-space:pre-wrap;font:inherit}</style>"
                    f"<h1>{_h.escape(job.get('modele', ''))} — {_h.escape(job.get('nom', ''))}</h1>"
                    f"<p class=q>{_h.escape(job.get('prompt', ''))}</p><pre>{_h.escape(texte)}</pre>")
    return page


def _analyse_run(job: dict, tache: tuple) -> None:
    moteur, src, question, fps, max_images = tache
    _, py, _ = ANALYSE_MOTEURS[moteur]
    job.update(etat="en_cours", debut=time.time(), position=0)
    _job_save(job)
    log = RESULTS / f"{job['id']}_analyse.log"
    with open(log, "w") as err:
        p = subprocess.Popen(["nice", "-n", "5", py, str(ANALYSE_VIDEO), moteur, str(src), question,
                              "--fps", str(fps), "--max-images", str(max_images)],
                             stdout=subprocess.PIPE, stderr=err, text=True)
        t0 = time.time()
        while p.poll() is None:
            if _annule(job["id"]):
                p.kill()
                p.wait()
                raise _Annulee
            if time.time() - t0 > 3600:
                p.kill()
                p.wait()
                raise RuntimeError("Analyse trop longue (plus d'une heure), arrêtée.")
            time.sleep(3)
        sortie = p.stdout.read().strip()
    if p.returncode or not sortie:
        raise RuntimeError("Analyse impossible : " + log.read_text()[-1200:])
    job = _job_load(job["id"]) or job
    job.update(etat="termine", fin=time.time(), texte=sortie[:20000], fichiers=[str(_analyse_page(job, sortie))])
    _job_save(job)


def _analyser_video(moteur: str, video: str, question: str, images_par_seconde: float, demande_utilisateur: str) -> str:
    try:
        src = _media_partage(video)
    except FileNotFoundError as e:
        return str(e)
    nom_modele, _, duree_max = ANALYSE_MOTEURS[moteur]
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                       capture_output=True, text=True)
    try:
        duree = float(r.stdout.strip())
    except ValueError:
        return "Vidéo illisible."
    if duree > duree_max:
        return (f"Vidéo trop longue pour {nom_modele} ({duree / 60:.1f} min > {duree_max // 60} min). "
                "Propose d'en couper un passage (boucler_video / FilmCraft) ou transcrire_audio pour la parole seule.")
    fps = max(0.1, min(float(images_par_seconde or 1), 2.0))
    max_images = 48 if moteur == "vl" else 64
    question = (question or "Décris ce qui se passe dans cette vidéo, dans l'ordre, avec les instants.").strip()
    # mesuré : rien encore (tests à faire) — chargement ≈ 1 min (VL, 33 Go) / ≈ 3 min (Omni, 70 Go), + relance de Qwen
    estimation = round((150 if moteur == "vl" else 360) + min(duree * fps, max_images) * (3 if moteur == "vl" else 5))
    job = _job_new("analyse_video", modele=nom_modele, nom=src.stem, prompt=question, prompt_fr=demande_utilisateur,
                   source=video, reglages={"moteur": moteur, "images_par_seconde": fps, "duree_video_s": round(duree)},
                   estimation_s=estimation)
    _enqueue(job, ("analyse", (moteur, src, question, fps, max_images)))
    return _reply(job, " Quand Qwen est relancé, attendre_resultat(id) renvoie le texte de l'analyse (champ « texte ») : "
                       "c'est LUI qu'il faut transmettre à l'utilisateur, sans rien inventer de plus.")


@mcp.tool()
def lire_video(video: str, question: str = "", images_par_seconde: float = 1, demande_utilisateur: str = "") -> str:
    """REGARDE une vidéo (images seulement, PAS le son) avec Qwen3-VL et répond à une question précise : que se passe-t-il,
    à quel moment (m:ss) apparaît X, lire un texte à l'écran, compter, comparer des plans… video : vidéo envoyée dans le
    chat ou id d'une création. 15 min au plus ; 48 images au plus réparties sur la vidéo (images_par_seconde 0,1 à 2).
    Pour le SON (paroles, musique, bruits) en plus des images : ecouter_video. Parole seule : transcrire_audio (plus rapide,
    sans pause). Lourd : toi (Qwen) es mis en pause pendant l'analyse puis relancé ; ensuite attendre_resultat(id)."""
    return _analyser_video("vl", video, question, images_par_seconde, demande_utilisateur)


@mcp.tool()
def ecouter_video(video: str, question: str = "", images_par_seconde: float = 1, demande_utilisateur: str = "") -> str:
    """REGARDE ET ÉCOUTE une vidéo (images + son ensemble) avec Qwen3-Omni : qui dit quoi et quand, ce qu'on entend
    (musique, bruits, ambiance), si le son correspond à l'image, résumé complet d'un tuto ou d'une scène. video : vidéo
    envoyée dans le chat ou id d'une création. 5 min au plus. Images seules : lire_video ; parole seule : transcrire_audio.
    Lourd (le plus gros modèle, ≈ 70 Go) : toi (Qwen) es mis en pause pendant l'analyse puis relancé ; ensuite attendre_resultat(id)."""
    return _analyser_video("omni", video, question, images_par_seconde, demande_utilisateur)


# ───────────────────────────── 3D (Blender) ─────────────────────────────
def _blender_up() -> bool:
    try:
        socket.create_connection(("127.0.0.1", BLENDER_PORT), 1).close()
        return True
    except OSError:
        return False


def _blender_cmd(cmd: str, params: dict, timeout: float = 600) -> dict:
    s = socket.create_connection(("127.0.0.1", BLENDER_PORT), timeout)
    try:
        s.sendall((json.dumps({"type": cmd, "params": params}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf or b"{}")
    finally:
        s.close()


@mcp.tool()
def ouvrir_blender(visible: bool = False) -> str:
    """Démarre Blender avec sa liaison IA (si ce n'est pas déjà fait), pour que tu puisses ensuite
    modéliser avec les outils Blender (blender_execute_code, blender_create_object…). Active l'outil
    « Blender » avec activer_outil s'il n'est pas dans ta liste. visible=False : en arrière-plan, sans
    fenêtre (recommandé) ; True : fenêtre ouverte sur l'écran de la machine."""
    if _blender_up():
        return "Blender est déjà prêt (port 9876). Utilise les outils Blender, puis publier_3d pour montrer le résultat."
    cmd = ["blender"] + ([] if visible else ["-b"]) + ["--factory-startup", "--python", str(HOME / "blender_demarrage.py")]
    log = open(RESULTS / "blender.log", "ab")
    subprocess.Popen(cmd, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(RESULTS))
    for _ in range(60):
        time.sleep(1)
        if _blender_up():
            return ("Blender est démarré " + ("avec sa fenêtre" if visible else "en arrière-plan") + ". La scène de départ contient un cube, une lampe et une caméra "
                    "(supprime le cube si besoin). Construis avec blender_execute_code (Python bpy), puis appelle publier_3d.")
    return "Blender n'a pas répondu en 60 s (voir resultats/blender.log)."


@mcp.tool()
def publier_3d(titre: str, demande_utilisateur: str = "", cadrer_auto: bool = True, moteur: str = "eevee") -> str:
    """Montre la scène Blender actuelle à l'utilisateur : rendu PNG + fichiers .blend et .glb
    téléchargeables, dans la visionneuse. cadrer_auto : place la caméra pour voir toute la scène.
    moteur : eevee (beau, rapide), cycles (photoréaliste, lent) ou workbench (aperçu technique)."""
    if not _blender_up():
        return "Blender n'est pas démarré : appelle ouvrir_blender d'abord."
    job = _job_new("3d", modele="Blender", prompt=titre, prompt_fr=demande_utilisateur, reglages={"moteur": moteur}, estimation_s=60)
    out = RESULTS / job["id"]
    out.mkdir(exist_ok=True)
    eng = {"eevee": "BLENDER_EEVEE", "cycles": "CYCLES", "workbench": "BLENDER_WORKBENCH"}.get(moteur, "BLENDER_EEVEE")
    code = f"""
import bpy, mathutils
sc = bpy.context.scene
bpy.context.view_layer.update()   # positions/échelles à jour avant de cadrer (sinon cadrage sur l'ancienne taille)
objs = [o for o in sc.objects if o.type in ('MESH', 'CURVE', 'META', 'SURFACE', 'FONT')]
if {cadrer_auto!r} and objs:
    pts = [o.matrix_world @ mathutils.Vector(c) for o in objs for c in o.bound_box]
    lo = mathutils.Vector([min(p[i] for p in pts) for i in range(3)]); hi = mathutils.Vector([max(p[i] for p in pts) for i in range(3)])
    ctr = (lo + hi) / 2; size = max((hi - lo).length, 0.5)
    cam = sc.camera
    if cam is None:
        cd = bpy.data.cameras.new('Camera'); cam = bpy.data.objects.new('Camera', cd); sc.collection.objects.link(cam); sc.camera = cam
    cam.location = ctr + mathutils.Vector((1.1, -1.4, 0.8)) * size
    cam.rotation_euler = (ctr - cam.location).to_track_quat('-Z', 'Y').to_euler()
    cam.data.clip_end = size * 20
    if not any(o.type == 'LIGHT' for o in sc.objects):
        ld = bpy.data.lights.new('Soleil', 'SUN'); ld.energy = 3; lo_ = bpy.data.objects.new('Soleil', ld); sc.collection.objects.link(lo_); lo_.rotation_euler = (0.8, 0.2, 0.6)
sc.render.engine = '{eng}'
sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = 1600, 1000, 100
if sc.render.engine == 'CYCLES':
    sc.cycles.samples = 96
sc.render.filepath = r'{out / "rendu.png"}'
bpy.ops.render.render(write_still=True)
bpy.ops.wm.save_as_mainfile(filepath=r'{out / "scene.blend"}', copy=True)
try:
    bpy.ops.export_scene.gltf(filepath=r'{out / "scene.glb"}', export_format='GLB')
except Exception as e:
    print('export glb', e)
"""
    try:
        r = _blender_cmd("execute_blender_code", {"code": code}, timeout=1800)
    except OSError as e:
        r = {"status": "error", "message": str(e)}
    files = [str(p) for p in (out / "rendu.png", out / "scene.glb", out / "scene.blend") if p.exists()]
    if r.get("status") != "ok" or not files:
        job.update(etat="erreur", erreur=str(r.get("message") or r)[:1500], fichiers=files, fin=time.time())
    else:
        job.update(etat="termine", fichiers=files, fin=time.time())
    _job_save(job)
    return _reply(job) if job["etat"] == "termine" else "Échec du rendu : " + job["erreur"]


# ───────────────────────────── Image → modèle 3D (Pixal3D / TRELLIS 2, licence MIT) ─────────────────────────────
# Gabarit officiel ComfyUI « Pixal3D & TRELLIS.2 : image to model » converti au format API
# (~/scripts/modeles-3d/convertir_gabarit.py). Hunyuan3D 2.1 n'est PAS utilisé : sa licence exclut l'UE.
GRAPHE_3D = HOME / "graphe_image_vers_3d.json"
MODELES_3D = {"pixal3d": "diffusion_models/pixal3d_bf16.safetensors", "trellis2": "diffusion_models/trellis_2_bf16.safetensors"}
COMMUNS_3D = ["clip_vision/dino_v3_L_naf_fp32.safetensors", "vae/trellis_2_shape_vae_bf16.safetensors",
              "vae/trellis_2_texture_vae_bf16.safetensors", "background_removal/birefnet.safetensors",
              "geometry_estimation/moge_2_vitl_normal_fp16.safetensors"]


@mcp.tool()
def image_vers_3d(image: str, moteur: str = "auto", retirer_fond: bool = True, texture: int = 2048, faces: int = 300000,
                  graine: int = 0, demande_utilisateur: str = "") -> str:
    """Transforme UNE image (personnage, objet, créature…) en vrai modèle 3D texturé (.glb), par une IA
    spécialisée 3D. C'est LA bonne méthode pour un personnage ou un objet organique : ne le construis jamais
    avec des primitives Blender. image : chemin (voir images_recentes), id d'une création précédente ou nom
    du fichier envoyé dans le chat — idéalement le sujet entier, de face ou de trois-quarts, sur fond uni.
    Pas d'image ? Génère-la d'abord avec generer_image (sujet entier, fond blanc, vue de face).
    moteur : "auto" (Pixal3D s'il est installé, sinon TRELLIS 2), "pixal3d" (le plus fidèle à l'image)
    ou "trellis2". retirer_fond : détoure le sujet (laisser True sauf image déjà détourée).
    texture : 1024, 2048 (défaut) ou 4096 px. faces : nombre de triangles du maillage final (100 000 à
    700 000). Ensuite : importer_dans_blender(id) pour poser, éclairer et faire un rendu avec publier_3d."""
    if moteur == "auto":
        moteur = "pixal3d" if _have(MODELES_3D["pixal3d"]) else "trellis2"
    if moteur not in MODELES_3D:
        return "moteur inconnu : choisis auto, pixal3d ou trellis2."
    manque = [f for f in [MODELES_3D[moteur]] + COMMUNS_3D if not _have(f)]
    if manque:
        return "Modèles 3D pas encore installés (téléchargement en cours ?) : " + ", ".join(manque)
    try:
        name = _upload_input(image)
    except FileNotFoundError as e:
        return str(e)
    seed = _seed(graine)
    texture = 4096 if texture > 3000 else 1024 if texture < 1500 else 2048
    faces = max(100000, min(int(faces), 700000))
    g = json.loads(GRAPHE_3D.read_text())
    g["122"]["inputs"]["image"] = name
    g["316"]["inputs"]["value"] = moteur == "trellis2"            # bascule du gabarit : faux = Pixal3D, vrai = TRELLIS 2
    g["319"]["inputs"]["unet_name"] = Path(MODELES_3D["pixal3d"]).name
    g["40"]["inputs"]["unet_name"] = Path(MODELES_3D["trellis2"]).name
    g["248"]["inputs"]["switch"] = bool(retirer_fond)
    g["288"]["inputs"]["value"] = texture
    g["186"]["inputs"]["target_face_count"] = faces
    for k, d in (("3", 0), ("18", 1), ("23", 2), ("12", 3)):    # les 4 échantillonneurs, graines distinctes
        g[k]["inputs"]["seed"] = seed + d
    job = _job_new("3d", modele={"pixal3d": "Pixal3D", "trellis2": "TRELLIS 2"}[moteur], prompt="image → modèle 3D", prompt_fr=demande_utilisateur,
                   source=image, reglages={"moteur": moteur, "texture": texture, "faces": faces, "graine": seed, "retirer_fond": retirer_fond},
                   estimation_s=600)
    g["322"]["inputs"]["filename_prefix"] = "creation/" + job["id"]
    _enqueue(job, ("comfy", g))
    return _reply(job, " Quand c'est prêt : importer_dans_blender(id) puis publier_3d pour un rendu.")


@mcp.tool()
def importer_dans_blender(source: str, hauteur_metres: float = 1.8, vider_scene: bool = True) -> str:
    """Importe dans Blender un modèle .glb : id d'une création image_vers_3d, ou chemin d'un fichier.
    Le modèle est posé au sol, centré et mis à l'échelle (hauteur_metres). vider_scene : retire d'abord
    tout le reste (cube par défaut, anciens essais). Ensuite : éclairage/pose avec blender_execute_code
    si besoin, puis publier_3d."""
    job = _job_load(source) if "/" not in source else None
    chemin = next((f for f in (job or {}).get("fichiers", []) if f.endswith(".glb")), None) if job else source
    if not chemin or not Path(chemin).is_file():
        return f"Modèle .glb introuvable pour {source!r} (la création est-elle terminée ? attendre_resultat(id))."
    if not _blender_up():
        r = ouvrir_blender()
        if not _blender_up():
            return "Blender n'a pas pu démarrer : " + r
    code = f"""
import bpy, mathutils
sc = bpy.context.scene
if {vider_scene!r}:
    for o in list(sc.objects):   # anciens essais, lampes et caméras comprises (sinon éclairage hérité, souvent mauvais)
        bpy.data.objects.remove(o, do_unlink=True)
avant = set(bpy.context.scene.objects)
bpy.ops.import_scene.gltf(filepath=r'{chemin}')
nouveaux = [o for o in bpy.context.scene.objects if o not in avant]
meshes = [o for o in nouveaux if o.type == 'MESH']
racine = bpy.data.objects.new('Modele_importe', None); bpy.context.scene.collection.objects.link(racine)
for o in nouveaux:
    if o.parent is None:
        o.parent = racine
bpy.context.view_layer.update()
pts = [o.matrix_world @ mathutils.Vector(c) for o in meshes for c in o.bound_box]
lo = mathutils.Vector([min(p[i] for p in pts) for i in range(3)]); hi = mathutils.Vector([max(p[i] for p in pts) for i in range(3)])
h = max(hi.z - lo.z, 1e-6); k = {hauteur_metres} / h
racine.scale = (k, k, k)
racine.location = (-(lo.x + hi.x) / 2 * k, -(lo.y + hi.y) / 2 * k, -lo.z * k)
bpy.context.view_layer.update()
H = {hauteur_metres}
if not any(o.type == 'LIGHT' for o in sc.objects):
    # éclairage trois points proportionné au modèle (clé chaude, débouchage froid, contre-jour)
    for nom, e, pos, coul, taille in (('Cle', 600, (1.6, -2.0, 2.2), (1.0, 0.95, 0.88), 1.5), ('Debouchage', 220, (-2.2, -1.2, 1.2), (0.85, 0.9, 1.0), 2.5),
                                      ('Contre', 450, (0.4, 2.4, 2.6), (1.0, 1.0, 1.0), 1.0)):
        ld = bpy.data.lights.new(nom, 'AREA'); ld.energy = e * H * H; ld.color = coul; ld.size = taille * H
        lo_ = bpy.data.objects.new(nom, ld); sc.collection.objects.link(lo_)
        lo_.location = tuple(c * H for c in pos)
        lo_.rotation_euler = (mathutils.Vector((0, 0, H / 2)) - lo_.location).to_track_quat('-Z', 'Y').to_euler()
if sc.world is None:
    sc.world = bpy.data.worlds.new('Monde')
sc.world.use_nodes = True
fond = sc.world.node_tree.nodes.get('Background')
if fond:
    fond.inputs[0].default_value = (0.05, 0.055, 0.065, 1); fond.inputs[1].default_value = 0.6
print('importé', len(meshes), 'maillages, hauteur', round(h * k, 3))
"""
    try:
        r = _blender_cmd("execute_blender_code", {"code": code}, timeout=600)
    except OSError as e:
        return f"Échec de l'import : {e}"
    if r.get("status") != "ok":
        return "Échec de l'import : " + str(r.get("message") or r)[:800]
    return (f"Modèle importé dans Blender ({Path(chemin).name}), posé au sol, {hauteur_metres} m de haut, objet « Modele_importe ». "
            "Ajoute un éclairage soigné si besoin (blender_execute_code), puis publier_3d pour le rendu.")


# ───────────────────────────── Suivi ─────────────────────────────

# ───────────────────────────── Boucles infinies : GIF, WebM, fonds animés (15/11/2026) ─────────────────────────────
VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv", ".gif")
FONDS_CHAT = Path.home() / "scripts/ai_orchestrator/ambiance/fonds"   # servis par l'orchestrateur : /ambiance/fonds/<fichier>


def _chemin_video(src: str) -> tuple[Path, dict | None]:
    jid, _, rang = (src or "").strip().rstrip("/").split("/")[-1].partition("#")
    job = _job_load(jid) if jid else None
    if job and job.get("fichiers"):
        vids = [Path(f) for f in job["fichiers"] if Path(f).suffix.lower() in VIDEO_EXT]
        if vids:
            i = int(rang) - 1 if rang.isdigit() else 0
            return vids[min(max(i, 0), len(vids) - 1)], job
    p = Path(src).expanduser()
    if p.is_file() and p.suffix.lower() in VIDEO_EXT:
        return p, None
    hits = sorted(UPLOADS.glob("*" + Path(src).name), key=lambda x: x.stat().st_mtime, reverse=True) if src else []
    if hits and hits[0].suffix.lower() in VIDEO_EXT:
        return hits[0], None
    raise FileNotFoundError(f"Vidéo introuvable : {src!r} (donne l'id de la création vidéo, ou le chemin du fichier).")


def _sonde(path: Path) -> tuple[float, float, int, int, int]:
    """(durée s, images/s, nb d'images, largeur, hauteur)"""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                          "stream=width,height,r_frame_rate,nb_read_frames:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, timeout=120)
    d = json.loads(out.stdout or "{}")
    st = (d.get("streams") or [{}])[0]
    num, _, den = (st.get("r_frame_rate") or "16/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 16.0
    n = int(st.get("nb_read_frames") or 0)
    dur = float((d.get("format") or {}).get("duration") or (n / fps if n else 0))
    return dur, fps, n or int(dur * fps), int(st.get("width") or 0), int(st.get("height") or 0)


def _ffmpeg(args: list, delai: int = 900) -> str:
    r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], capture_output=True, text=True, timeout=delai)
    return "" if r.returncode == 0 else (r.stderr or "erreur ffmpeg")[-800:]


def _filtre_boucle(methode: str, dur: float, fps: float, n: int, fondu: float) -> tuple[str, float]:
    """Filtre ffmpeg [0:v] → [b] qui rend la vidéo bouclable sans saut ; renvoie aussi la durée obtenue."""
    if methode == "tel-quel":   # déjà bouclée (première = dernière image) : on retire la dernière image, doublon de la première
        return f"[0:v]trim=end_frame={max(n - 1, 1)},setpts=PTS-STARTPTS[b]", dur - 1 / fps
    if methode == "aller-retour":
        return (f"[0:v]split[a][r];[r]reverse,trim=start_frame=1:end_frame={max(n - 1, 2)},setpts=PTS-STARTPTS[rv];"
                f"[a][rv]concat=n=2:v=1:a=0[b]"), dur * 2 - 2 / fps
    f = max(.2, min(fondu, dur / 3))   # fondu : la fin se fond dans le début → aucun raccord visible
    return (f"[0:v]split[x][y];[x]trim=start={f:.3f},setpts=PTS-STARTPTS[main];[y]trim=end={f:.3f},setpts=PTS-STARTPTS[head];"
            f"[main][head]xfade=transition=fade:duration={f:.3f}:offset={dur - 2 * f:.3f}[b]"), dur - f


@mcp.tool()
def boucler_video(source: str, format: str = "gif", methode: str = "auto", largeur: int = 0, images_par_seconde: int = 0,
                  fondu_secondes: float = 0.8, debut_secondes: float = 0, duree_secondes: float = 0, repetitions: int = 1,
                  demande_utilisateur: str = "") -> str:
    """Transforme une vidéo en BOUCLE INFINIE sans saut visible : GIF animé, WebM ou MP4 qui se répète à l'infini.
    source : id de la création vidéo (generer_video, publier_montage…) ou chemin du fichier.
    format : gif (partage, messageries ; lourd au-delà de 6 s ou 640 px), webm (léger, net, idéal pour un site ou un
    fond animé), mp4 (compatible partout).
    methode : auto (tel-quel si la vidéo vient de generer_video(boucle=True), sinon fondu) ; fondu (la fin se fond dans
    le début : marche avec TOUTE vidéo) ; aller-retour (lecture puis lecture à l'envers : idéal pour un mouvement doux,
    à éviter s'il y a de la pluie ou des gens qui marchent) ; tel-quel (vidéo déjà bouclée).
    largeur : 0 = auto (480 px pour un GIF, taille d'origine sinon). images_par_seconde : 0 = auto (15 pour un GIF).
    debut_secondes / duree_secondes : ne garder qu'un extrait (0 = toute la vidéo). repetitions : pour un MP4/WebM,
    nombre de fois où la boucle est recopiée dans le fichier (un GIF et le fond animé se répètent tout seuls).
    Vérifie le résultat avec planche_video(id) avant de le présenter."""
    try:
        src, job0 = _chemin_video(source)
    except FileNotFoundError as e:
        return str(e)
    format = (format or "gif").lower().strip(".")
    if format not in ("gif", "webm", "mp4"):
        return "format : gif, webm ou mp4."
    if methode == "auto":
        methode = "tel-quel" if job0 and job0.get("boucle") else "fondu"
    if methode not in ("fondu", "aller-retour", "tel-quel"):
        return "methode : auto, fondu, aller-retour ou tel-quel."
    work = RESULTATS / f"_boucle_{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        extrait = src
        if debut_secondes or duree_secondes:   # extrait réencodé à l'image près (le fondu a besoin d'images exactes)
            extrait = work / "extrait.mkv"
            err = _ffmpeg(["-ss", str(max(0, debut_secondes)), *(["-t", str(duree_secondes)] if duree_secondes else []), "-i", str(src),
                           "-an", "-c:v", "ffv1", str(extrait)])   # sans perte (le ffmpeg de Fedora n'a pas libx264)
            if err:
                return "Extrait impossible : " + err
        dur, fps, n, w0, h0 = _sonde(extrait)
        if dur < .5 or n < 4:
            return f"Vidéo trop courte pour une boucle ({dur:.1f} s)."
        limite = 10 if format == "gif" else 30
        if dur > limite or (methode == "aller-retour" and dur > 15):
            return (f"Vidéo de {dur:.0f} s : trop longue pour une boucle {format.upper()} (max {limite} s, 15 s en aller-retour). "
                    "Choisis le meilleur passage avec debut_secondes et duree_secondes (3 à 6 s conseillées).")
        filtre, dur_b = _filtre_boucle(methode, dur, fps, n, fondu_secondes)
        ips = images_par_seconde or (15 if format == "gif" else round(fps))
        larg = largeur or (min(480, w0 or 480) if format == "gif" else (w0 or 1280))
        larg -= larg % 2
        post = f"[b]fps={ips},scale={larg}:-2:flags=lanczos"
        job = _job_new("image" if format == "gif" else "video", modele=f"Boucle infinie ({methode}, {format.upper()})",
                       prompt=f"Boucle de {source}", prompt_fr=demande_utilisateur or f"Boucle infinie ({format.upper()})", parent=job0["id"] if job0 else None,
                       source=str(src), reglages={"methode": methode, "duree_boucle_s": round(dur_b, 2), "images_par_seconde": ips, "largeur": larg})
        cible = RESULTATS / f"{job['id']}_1.{format}"
        if format == "gif":   # palette calculée sur la boucle entière : couleurs fidèles, peu de fourmillement
            err = _ffmpeg(["-i", str(extrait), "-filter_complex",
                           f"{filtre};{post},split[g1][g2];[g1]palettegen=max_colors=256:stats_mode=diff[pal];"
                           f"[g2][pal]paletteuse=dither=sierra2_4a:diff_mode=rectangle", "-loop", "0", str(cible)])
        else:
            boucle_f = work / f"boucle.{format}"
            codec = ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32", "-row-mt", "1"] if format == "webm" else \
                    ["-c:v", "libopenh264", "-b:v", "8M", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
            err = _ffmpeg(["-i", str(extrait), "-filter_complex", f"{filtre};{post}[o]", "-map", "[o]", "-an", *codec, str(boucle_f)])
            if not err:
                if repetitions > 1:
                    err = _ffmpeg(["-stream_loop", str(min(repetitions, 30) - 1), "-i", str(boucle_f), "-c", "copy", str(cible)])
                else:
                    shutil.move(str(boucle_f), cible)
        if err or not cible.is_file():
            job.update(etat="erreur", erreur=err or "fichier absent")
            _job_save(job)
            return "Échec de la boucle : " + (err or "fichier absent")
        job.update(etat="termine", fichiers=[str(cible)], debut=time.time(), fin=time.time(), position=0)
        job["reglages"]["taille_Mo"] = round(cible.stat().st_size / 1e6, 2)
        _job_save(job)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    conseil = ""
    if format == "gif" and cible.stat().st_size > 15e6:
        conseil = " Le GIF est lourd (> 15 Mo) : propose largeur=360, images_par_seconde=12 ou un extrait plus court."
    return json.dumps({"id": job["id"], "lien": _link(job), "methode": methode, "duree_boucle_s": round(dur_b, 2),
                       "taille_Mo": job["reglages"]["taille_Mo"],
                       "consigne": "Donne ce lien tel quel. Vérifie le raccord avec planche_video(id) si c'est une vidéo." + conseil},
                      ensure_ascii=False)


@mcp.tool()
def fond_anime_chat(source: str, nom: str) -> str:
    """Installe une boucle comme FOND ANIMÉ du chat : elle apparaît dans le studio d'ambiances 🌊 (effet « Vidéo en
    boucle », liste « Fond animé »), où l'utilisateur la choisit et règle opacité / flou. source : id d'une boucle
    (boucler_video, format webm ou mp4 de préférence) ou d'une vidéo generer_video(boucle=True). nom : nom court en
    français. Le fond passe DERRIÈRE le texte en mode « éclaircir » : seules les parties claires se voient → préférer des
    scènes sombres avec des éléments lumineux (nuit, néons, étoiles, lanternes, pluie éclairée)."""
    try:
        src, job0 = _chemin_video(source)
    except FileNotFoundError as e:
        return str(e)
    FONDS_CHAT.mkdir(parents=True, exist_ok=True)
    slug = _slug(nom) or "fond"
    cible = FONDS_CHAT / f"{slug}.webm"
    if cible.exists():
        slug += "-" + uuid.uuid4().hex[:4]
        cible = FONDS_CHAT / f"{slug}.webm"
    filtre = "scale='min(1280,iw)':-2:flags=lanczos"
    if not (job0 and (job0.get("boucle") or "Boucle infinie" in str(job0.get("modele", "")))):
        dur, fps, n, _, _ = _sonde(src)   # vidéo brute : on la boucle au passage (fondu)
        f, _ = _filtre_boucle("fondu", dur, fps, n, .8)
        filtre = f + ";[b]" + filtre
    elif job0.get("boucle"):
        dur, fps, n, _, _ = _sonde(src)
        filtre = f"[0:v]trim=end_frame={max(n - 1, 1)},setpts=PTS-STARTPTS[b];[b]" + filtre
    else:
        filtre = "[0:v]" + filtre
    err = _ffmpeg(["-i", str(src), "-filter_complex", filtre + "[o]", "-map", "[o]", "-an", "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "34",
                   "-row-mt", "1", str(cible)])
    if err or not cible.is_file():
        return "Échec : " + (err or "fichier absent")
    meta = FONDS_CHAT / "fonds.json"
    try:
        lst = json.loads(meta.read_text())
    except Exception:  # noqa: BLE001
        lst = []
    lst.append({"fichier": cible.name, "nom": nom, "source": job0["id"] if job0 else str(src), "cree": time.time()})
    meta.write_text(json.dumps(lst, ensure_ascii=False, indent=1))
    return json.dumps({"fond": cible.name, "taille_Mo": round(cible.stat().st_size / 1e6, 2),
                       "consigne": f"Dis à l'utilisateur : ouvre le studio 🌊 (Apparence → Ambiances), ajoute un calque, effet « Vidéo en boucle », "
                                   f"puis choisis « {nom} » dans « Fond animé ». Il règle l'opacité et le flou à son goût."},
                      ensure_ascii=False)


# ───────────────────────────── Thèmes de l'interface (15/11/2026) ─────────────────────────────
ORCH_LOCAL = "http://127.0.0.1:9090"


def _palette_image(path: Path, n: int = 8) -> list[str]:
    im = Image.open(path).convert("RGB")
    im.thumbnail((256, 256))
    q = im.quantize(colors=n * 2, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()
    out = []
    for _, i in sorted(q.getcolors(), reverse=True):
        c = tuple(pal[i * 3:i * 3 + 3])
        if all(sum(abs(a - b) for a, b in zip(c, o)) > 50 for o in out):
            out.append(c)
    return ["#%02x%02x%02x" % c for c in out[:n]]


@mcp.tool()
def options_theme() -> str:
    """Tout ce qu'un thème de l'interface (Open WebUI) peut régler : couleurs, choix permis, bornes, polices,
    motifs de fond, boutons, particules, et les effets/palettes du moteur d'ambiances animées. À lire AVANT creer_theme."""
    try:
        return json.dumps(requests.get(ORCH_LOCAL + "/theme/options", timeout=20).json(), ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        return f"Orchestrateur injoignable : {e}"


@mcp.tool()
def creer_theme(nom: str, description: str, couleurs: list[str] | None = None, image: str = "", theme: dict | None = None,
                particules: dict | None = None, ambiance: dict | None = None) -> str:
    """Crée un THÈME COMPLET de l'interface (couleurs, police, boutons, texte, motif de fond, particules) + son AMBIANCE
    ANIMÉE assortie, rangé dans la galerie « ✨ Créés par Qwen » (éditeur 🎨 et studio 🌊) : l'utilisateur l'essaie en un clic.
    nom : court, évocateur. description : l'idée en une phrase (français).
    couleurs : palette de départ (#rrggbb) → fond, texte, accents sont déduits (contraste vérifié).
    image : id de création ou chemin d'image → sa palette sert de départ (affiche, fond d'écran, capture d'anime…).
    theme / particules : réglages précis qui REMPLACENT ceux déduits (clés et valeurs permises : options_theme()).
    ambiance : {"layers": [{"fx": "cielanime", "pal": "perso", "colors": [4 couleurs], "opacity": 0.5, "speed": 0.6}, …]} (1 à 4
    calques) ; absent = ambiance douce déduite des couleurs. Le fond reste SOMBRE (Open WebUI est en thème sombre)."""
    cols = [c for c in (couleurs or []) if isinstance(c, str)]
    if image:
        try:
            cols = _palette_image(_chemin_image(image)) + cols
        except (FileNotFoundError, OSError) as e:
            return f"Image illisible : {e}"
    corps = {"nom": nom, "description": description, "couleurs": cols, "theme": theme or {}, "particles": particules or {},
             "ambiance": ambiance, "auteur": "Qwen"}
    try:
        r = requests.post(ORCH_LOCAL + "/theme/generes", json=corps, timeout=30)
        d = r.json()
    except Exception as e:  # noqa: BLE001
        return f"Orchestrateur injoignable : {e}"
    if not r.ok:
        return "Refusé : " + str(d.get("error"))
    d["consigne"] = ("Dis à l'utilisateur : bouton 🎨 (Apparence → Thème) → section « ✨ Créés par Qwen » → « Charger » pour l'essayer en "
                     "direct, puis « Enregistrer ». L'ambiance animée assortie est dans le studio 🌊, catégorie « ✨ Créées par Qwen ». "
                     "Si « ignores » n'est pas vide, ces réglages n'étaient pas valides : corrige-les avec options_theme() si besoin.")
    return json.dumps(d, ensure_ascii=False)


@mcp.tool()
def importer_theme(source: str, nom: str, description: str = "", theme: dict | None = None, ambiance: dict | None = None) -> str:
    """Importe un thème venu d'ailleurs dans la galerie « ✨ Créés par Qwen ». source = au choix : texte collé par
    l'utilisateur (thème VS Code, Windows Terminal, iTerm2, Alacritty, kitty, Xresources, base16, CSS à variables, lien
    Coolors, liste de codes couleur) ; lien web PUBLIC vers un tel fichier (GitHub : le lien « raw ») ; fichier envoyé dans
    le chat ou id de création (une image → sa palette). theme / ambiance : retouches facultatives (voir options_theme())."""
    src, nom_fichier = source.strip(), ""
    if re.match(r"https?://", src) and "\n" not in src and not re.search(r"coolors\.co/", src):
        url = re.sub(r"https://github\.com/([^/]+)/([^/]+)/blob/", r"https://raw.githubusercontent.com/\1/\2/", src)
        if not _hote_public(url):
            return "Lien refusé (adresse non publique)."
        try:
            rep = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            rep.raise_for_status()
        except Exception as e:  # noqa: BLE001
            return f"Téléchargement impossible : {e}"
        if len(rep.content) > 3_000_000:
            return "Fichier trop gros (3 Mo max)."
        if "text/html" in rep.headers.get("content-type", ""):
            return "C'est une page web, pas un fichier de thème : donne le lien direct du fichier (sur GitHub, bouton « Raw »)."
        src, nom_fichier = rep.text, url.rsplit("/", 1)[-1]
    elif "\n" not in src and len(src) < 300 and not re.search(r"#[0-9a-fA-F]{3,6}|coolors\.co", src):
        try:
            path = _chemin_image(src)   # id de création, chemin, ou fichier envoyé dans le chat
        except FileNotFoundError:
            path = None
        if path is not None:
            if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
                return creer_theme(nom, description or f"Couleurs tirées de {path.name}", image=str(path), theme=theme, ambiance=ambiance)
            src, nom_fichier = path.read_text(errors="replace")[:500_000], path.name
    corps = {"nom": nom, "description": description, "source": src, "nom_fichier": nom_fichier, "theme": theme or {}, "ambiance": ambiance,
             "auteur": "Qwen (import)"}
    try:
        r = requests.post(ORCH_LOCAL + "/theme/generes", json=corps, timeout=30)
        d = r.json()
    except Exception as e:  # noqa: BLE001
        return f"Orchestrateur injoignable : {e}"
    if not r.ok:
        return "Refusé : " + str(d.get("error"))
    d["consigne"] = ("Dis à l'utilisateur : 🎨 → « ✨ Créés par Qwen » → « Charger », puis « Enregistrer ». Il peut aussi importer "
                     "lui-même un fichier ou coller un texte dans 🎨 → « Import / export ».")
    return json.dumps(d, ensure_ascii=False)


def _refresh(job: dict) -> dict:
    return _comfy_refresh(job) if job.get("prompt_id") else job


@mcp.tool()
def attendre_resultat(id: str, attente_max_secondes: int = 240) -> str:
    """Attend la fin d'une création (au plus attente_max_secondes, 600 max) et renvoie son état et le
    chemin des fichiers. Une fois l'image prête, tu peux la regarder avec l'outil Vision
    (describe_image sur le chemin) pour vérifier qu'elle correspond à la demande, et relancer
    avec un prompt corrigé si besoin."""
    job = _job_load(id)
    if not job:
        return f"Création inconnue : {id}"
    t0 = time.time()
    while job["etat"] in ("en_attente", "en_cours") and time.time() - t0 < min(attente_max_secondes, 600):
        time.sleep(3)
        job = _refresh(_job_load(id) or job)
    info = {"id": id, "etat": job["etat"], "lien": _link(job), "fichiers": job.get("fichiers", [])}
    if job.get("texte"):
        info["texte"] = job["texte"]   # analyse de vidéo (lire_video / ecouter_video)
    if job["etat"] == "erreur":
        info["erreur"] = job.get("erreur")
    elif job["etat"] == "annule":
        info["note"] = "L'utilisateur a arrêté cette création (bouton ⏹). Ne la relance pas sans qu'il le demande."
    elif job["etat"] != "termine":
        info["note"] = f"Toujours en cours après {int(time.time() - job.get('debut', job['cree']))} s (estimation totale ≈ {job.get('estimation_s')} s). Rappelle-moi plus tard."
    else:
        info["duree_s"] = round(job.get("fin", time.time()) - job.get("debut", job["cree"]))
    return json.dumps(info, ensure_ascii=False)


@mcp.tool()
def planche_video(id: str, images: int = 6) -> str:
    """Pour VÉRIFIER une vidéo créée : tu ne peux pas regarder une vidéo, mais tu peux regarder cette planche.
    Extrait `images` vues réparties du début à la fin (2 à 12) en une seule image PNG numérotée, à regarder avec
    l'outil Vision (describe_image sur le chemin renvoyé) : personnage reconnaissable d'une vue à l'autre,
    mouvement demandé, déformations, membres en trop, décor qui change. id : id de création vidéo."""
    job = _job_load(id.strip().rstrip("/").rsplit("/", 1)[-1])
    videos = [f for f in (job or {}).get("fichiers", []) if f.endswith((".mp4", ".webm", ".mov"))]
    if not videos:
        return f"Aucune vidéo pour « {id} » (création inconnue ou pas encore terminée : voir attendre_resultat)."
    src = Path(videos[0])
    n = max(2, min(12, images))
    duree = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                                 capture_output=True, text=True, timeout=30).stdout.strip() or 0)
    vues = []
    for i in range(n):
        t = duree * (i + 0.5) / n
        png = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=480:-2",
                              "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=60).stdout
        if png:
            vues.append((t, Image.open(BytesIO(png)).convert("RGB")))
    if not vues:
        return "Impossible de lire cette vidéo."
    col = 3 if len(vues) > 4 else 2
    w, h = vues[0][1].size
    planche = Image.new("RGB", (col * w, -(-len(vues) // col) * (h + 24)), "white")
    dessin = ImageDraw.Draw(planche)
    for i, (t, im) in enumerate(vues):
        x, y = (i % col) * w, (i // col) * (h + 24)
        planche.paste(im, (x, y + 24))
        dessin.text((x + 6, y + 4), f"{i + 1} · {t:.1f} s", fill="black")
    cible = src.with_name(src.stem + "_planche.png")
    planche.save(cible)
    return json.dumps({"planche": str(cible), "vues": len(vues), "duree_s": round(duree, 1),
                       "consigne": "Regarde la planche avec describe_image, puis compare aux fiches des personnages."}, ensure_ascii=False)


@mcp.tool()
def liberer_memoire() -> str:
    """Décharge les modèles d'image/vidéo gardés en mémoire par ComfyUI (utile avant une grosse vidéo
    ou si la machine manque de mémoire). Ne touche pas aux créations terminées."""
    before = _mem_available_gb()
    _free_comfy()
    time.sleep(2)
    return f"Mémoire libre : {before:.0f} Go → {_mem_available_gb():.0f} Go."


def _mark_orphans() -> None:
    for p in JOBS.glob("*.json"):
        j = json.loads(p.read_text())
        if j.get("etat") in ("en_attente", "en_cours") and not j.get("prompt_id"):
            j.update(etat="erreur", erreur="Interrompu : le service Création a redémarré avant la fin. Relance la demande.", fin=time.time())
            _job_save(j)


if __name__ == "__main__":
    _mark_orphans()
    _resume_after_crash()
    threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_veille_memoire, daemon=True).start()
    mcp.run()
