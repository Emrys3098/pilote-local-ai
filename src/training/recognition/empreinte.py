"""Empreintes d'images DINOv3 ViT-L/16 (poids déjà présents dans ComfyUI, rien à télécharger) — reco navale."""
from __future__ import annotations
import numpy as np, torch
from PIL import Image, ImageOps
from safetensors.torch import load_file
from transformers import DINOv3ViTConfig, DINOv3ViTModel

POIDS = "/home/user/ComfyUI/models/clip_vision/dino_v3_vit_l.safetensors"
MOY, ECT = np.array([0.485, 0.456, 0.406], "f4"), np.array([0.229, 0.224, 0.225], "f4")
_m = None


def modele():
    global _m
    if _m is None:
        sd = load_file(POIDS)
        inter = sd["layer.0.mlp.up_proj.weight"].shape[0] if "layer.0.mlp.up_proj.weight" in sd else 4096
        cfg = DINOv3ViTConfig(hidden_size=1024, num_hidden_layers=24, num_attention_heads=16, intermediate_size=inter,
                              patch_size=16, num_register_tokens=4, image_size=224,
                              use_gated_mlp="layer.0.mlp.gate_proj.weight" in sd,
                              layerscale_value=1.0, key_bias=False)
        m = DINOv3ViTModel(cfg)
        attendu = set(m.state_dict())
        sd = {("model." + k if k not in attendu and "model." + k in attendu else k): v for k, v in sd.items()}
        manque, inattendu = m.load_state_dict(sd, strict=False)
        if [k for k in manque if "rope" not in k] or inattendu:
            raise RuntimeError(f"poids incompatibles : manque={manque[:5]} inattendu={inattendu[:5]}")
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        _m = m.to(dev, dtype=torch.bfloat16 if dev == "cuda" else torch.float32).eval()
    return _m


def _prep(chemin: str, cote: int = 224) -> np.ndarray:
    im = ImageOps.exif_transpose(Image.open(chemin)).convert("RGB")
    im.thumbnail((cote, cote), Image.BICUBIC)                      # image entière, sans couper la proue/poupe
    fond = Image.new("RGB", (cote, cote), (124, 116, 104)); fond.paste(im, ((cote - im.width) // 2, (cote - im.height) // 2))
    return ((np.asarray(fond, "f4") / 255 - MOY) / ECT).transpose(2, 0, 1)


@torch.inference_mode()
def empreintes(chemins: list[str]) -> np.ndarray:
    m = modele(); p = next(m.parameters())
    x = torch.from_numpy(np.stack([_prep(c) for c in chemins])).to(p.device, p.dtype)
    o = m(pixel_values=x)
    h = o.last_hidden_state
    v = torch.cat([h[:, 0], h[:, 5:].mean(1)], 1).float()          # CLS + moyenne des patchs (forme globale + détails)
    return torch.nn.functional.normalize(v, dim=1).cpu().numpy().astype("f2")
