"""17/11/2026 — Pilote : règle de capture pour les jeux / pages web (index.html à la racine du projet).

jeu_apercu sert le projet en local, l'ouvre dans Chromium sans écran (1024×640), joue les actions demandées et renvoie
les captures (montrées à Qwen au tour suivant) + les erreurs JS / fichiers manquants. Pas de second regard : Qwen juge."""
from __future__ import annotations

import functools
import http.server
import json
import subprocess
import threading
import time
from pathlib import Path

SCRIPT = Path(__file__).with_name("jeu_apercu.cjs")
CAPTURES = Path.home() / ".local/state/pilote/captures"
# fichiers dont la modification exige un nouvel aperçu (l'affichage) ; la logique pure (physique, collisions…) n'en exige pas
MOTS_VISUELS = ("rendu", "render", "draw", "dessin", "sprite", "camera", "camér", "hud", "ui", "ecran", "écran", "screen",
                "fond", "decor", "décor", "asset", "atlas", "style", "theme", "affich", "main", "jeu", "game", "index")


def actif(dossier: Path) -> bool:
    return (dossier / "index.html").is_file()


def _visuel(p: Path) -> bool:
    if p.suffix.lower() in (".png", ".gif", ".css", ".html"):
        return True
    if p.suffix.lower() not in (".js", ".mjs"):
        return False
    nom = p.stem.lower()
    return any(m in nom for m in MOTS_VISUELS)


def derniere_modif_visuelle(dossier: Path) -> float:
    ts = []
    for p in dossier.rglob("*"):
        rel = p.relative_to(dossier).parts
        if not p.is_file() or rel[0] in (".git", ".pilote", "node_modules", "tests", "test") or "test" in p.name:
            continue
        if _visuel(p):
            ts.append(p.stat().st_mtime)
    return max(ts, default=0.0)


class _Silence(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass


def apercu(dossier: Path, nom: str, actions) -> dict:
    """{"texte", "images", "erreurs"} — actions : liste ou JSON (voir jeu_apercu.cjs)."""
    if not actif(dossier):
        return {"texte": "Refusé : pas d'index.html à la racine du projet.", "images": [], "erreurs": []}
    brut = actions if isinstance(actions, str) else json.dumps(actions or [])
    sortie = CAPTURES / nom / time.strftime("%H%M%S")
    sortie.mkdir(parents=True, exist_ok=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Silence, directory=str(dossier)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        p = subprocess.run(["node", str(SCRIPT), f"http://127.0.0.1:{srv.server_address[1]}/index.html", str(sortie), brut],
                           capture_output=True, text=True, timeout=90)
        res = json.loads((p.stdout.strip().splitlines() or ["{}"])[-1])
    except Exception as e:  # noqa: BLE001
        res = {"captures": [], "erreurs": [f"aperçu impossible : {type(e).__name__} {e}"]}
    finally:
        srv.shutdown()
        srv.server_close()
    erreurs = list(dict.fromkeys(res.get("erreurs") or []))[:10]
    images = [c for c in res.get("captures") or [] if Path(c).is_file()][:4]
    texte = f"jeu_apercu : {len(images)} capture(s) (1024×640)."
    texte += ("\n❌ Erreurs :\n" + "\n".join(f"- {e}" for e in erreurs)) if erreurs else "\nAucune erreur JS ni fichier manquant."
    texte += ("\nREGARDE les captures : héros bien visible et à la bonne taille par rapport aux ennemis et aux tuiles, fond qui "
              "couvre tout l'écran (aucune bande noire ou vide), niveau posé au bon endroit, textes lisibles. Corrige ce qui cloche.")
    return {"texte": texte, "images": images, "erreurs": erreurs, "t": time.time()}
