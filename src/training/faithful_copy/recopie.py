"""Recopie fidèle d'une application web, sur le mécanisme de REA.

REA (rétro-ingénierie) observe une application en marche au lieu de deviner :
  1. inspect_web_page        → structure, arbre d'accessibilité, scripts livrés (le code réel du comportement)
  2. capture_browser_scenario → on JOUE des actions et on relève ce qui change (même vocabulaire d'actions ici)
  3. registre d'obligations   → chaque chose observée devient une obligation que la copie doit tenir
  4. compare_web_screenshots / verify_reconstruction → on mesure l'écart, on corrige, on recommence

Ce module enchaîne ces étapes pour Qwen : un Chromium sans tête (CDP) que REA observe, navigateur.js qui joue
les actions et relève les styles calculés, puis le registre ✔/✘ original ↔ copie.
"""
import base64
import re
import functools
import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ICI = Path(__file__).parent
REA = os.environ.get("RECOPIE_REA", "http://127.0.0.1:8004")
# la vision (description de l'original, écarts côte à côte) est un instrument de mesure : elle reste Qwen 3.8 sur
# Halogen quel que soit le modèle évalué, pour que tous les modèles soient jugés par le même œil
HALOGEN = os.environ.get("RECOPIE_VISION_URL", "http://127.0.0.1:8731/v1/chat/completions")
VISION_MODELE = os.environ.get("RECOPIE_VISION_MODELE", "halogen-qwen3.8-flash-next")
CHROME = os.environ.get("RECOPIE_CHROME") or str(next(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"), ""))
LARGEUR, HAUTEUR = 1280, 800
MAX_RAPPORT = 22_000   # caractères rendus au modèle par appel


def _port_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _post(url, corps, delai=120):
    entetes = {"Content-Type": "application/json"}
    if url.startswith(REA):  # 04/12/2026 : REA exige sa clé depuis le 16/11 (401 sans elle)
        try:
            entetes["Authorization"] = "Bearer " + Path("/home/user/.config/rea/.cle_mcpo").read_text().split("=", 1)[1].strip()
        except Exception:  # noqa: BLE001
            pass
    req = urllib.request.Request(url, json.dumps(corps).encode(), entetes)
    with urllib.request.urlopen(req, timeout=delai) as r:
        return json.load(r)


# ─── serveur de fichiers pour la copie (et les originaux du banc) ──────────────────────────────────────────

class _Silencieux(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


_serveurs: dict[str, tuple[ThreadingHTTPServer, str]] = {}
_verrou = threading.Lock()


def servir(dossier) -> str:
    """Sert un dossier en HTTP local (une fois par dossier) et renvoie son URL."""
    dossier = str(Path(dossier).resolve())
    with _verrou:
        if dossier not in _serveurs:
            port = _port_libre()
            srv = ThreadingHTTPServer(("127.0.0.1", port), functools.partial(_Silencieux, directory=dossier))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            _serveurs[dossier] = (srv, f"http://127.0.0.1:{port}/")
        return _serveurs[dossier][1]


# ─── navigateur observé par REA ──────────────────────────────────────────────────────────────────────────

class Navigateur:
    """Un Chromium sans tête avec port CDP : REA s'y branche, navigateur.js aussi."""

    def __init__(self):
        self.port = _port_libre()
        self.profil = tempfile.mkdtemp(prefix="recopie-chrome-")
        self.proc = subprocess.Popen(
            [CHROME, "--headless=new", f"--remote-debugging-port={self.port}", f"--user-data-dir={self.profil}",
             "--no-first-run", "--no-default-browser-check", f"--window-size={LARGEUR},{HAUTEUR}",
             "--hide-scrollbars", "--force-color-profile=srgb", "--disable-lcd-text", "--lang=fr-FR", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.cdp = f"http://127.0.0.1:{self.port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(self.cdp + "/json/version", timeout=1)
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("Chromium ne répond pas en CDP")

    def fermer(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.profil, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.fermer()

    def fermer_onglet(self, target_id):
        if target_id:
            try:
                urllib.request.urlopen(f"{self.cdp}/json/close/{target_id}", timeout=5)
            except OSError:
                pass

    def jouer(self, url, actions=(), png=None, texte_par_etape=False, garder=False, page_entiere=False, cibles=None,
              transparent=False):
        """Ouvre url dans un nouvel onglet, joue les actions, relève la page (et capture si png)."""
        q = {"cdp": self.cdp, "url": url, "actions": list(actions), "png": png, "page_entiere": page_entiere, "cibles": cibles, "transparent": transparent,
             "texte_par_etape": texte_par_etape, "largeur": LARGEUR, "hauteur": HAUTEUR}
        r = subprocess.run(["node", str(ICI / "navigateur.js")], input=json.dumps(q), capture_output=True,
                           text=True, timeout=180, cwd=ICI)
        try:
            res = json.loads(r.stdout)
        except ValueError:
            raise RuntimeError(f"navigateur.js : {r.stderr[-800:]}")
        if not garder:
            self.fermer_onglet(res.get("target_id"))
        return res

    # ── appels REA ──
    def rea_inspecter(self, target_id):
        return _post(f"{REA}/inspect_web_page", {
            "cdp_endpoint": self.cdp, "target_id": target_id, "observation_ms": 800,
            "include_accessibility_text": True, "include_script_sources": True, "include_storage_keys": True})


def rea_comparer_png(png_a, png_b):
    """compare_web_screenshots de REA : part de pixels changés entre deux PNG de même taille."""
    def artefact(p):
        b = Path(p).read_bytes()
        return {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b), "media_type": "image/png",
                "data_base64": base64.b64encode(b).decode()}
    try:
        r = _post(f"{REA}/compare_web_screenshots", {"before": artefact(png_a), "after": artefact(png_b),
                                                      "channel_threshold": 16})
        return r.get("normalized_result", r)
    except Exception as e:   # REA indisponible : on mesure nous-mêmes
        return {"erreur_rea": str(e)[:200], **_diff_pixels(png_a, png_b)}


def _diff_pixels(png_a, png_b):
    from PIL import Image, ImageChops
    a, b = Image.open(png_a).convert("RGB"), Image.open(png_b).convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size)
    d = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 16 else 0)
    return {"changed_ratio": sum(1 for v in d.getdata() if v) / (a.size[0] * a.size[1])}


def ratio_change(cmp):
    for cle in ("changed_ratio", "changed_pixel_ratio"):
        if cle in cmp:
            return float(cmp[cle])
    for v in cmp.values():   # format REA imbriqué : on cherche la première mesure de ratio
        if isinstance(v, dict):
            r = ratio_change(v)
            if r is not None:
                return r
    return None


# ─── vision : décrire l'original, lister les écarts visibles ──────────────────────────────────────────────

def voir(pngs, consigne, delai=600):
    """Demande à Qwen-vision (Halogen) de regarder une ou plusieurs captures."""
    contenu = [{"type": "text", "text": consigne}]
    for p in pngs:
        contenu.append({"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(Path(p).read_bytes()).decode()}})
    try:
        r = _post(HALOGEN, {"model": VISION_MODELE, "max_tokens": 3000, "temperature": 0.1,
                            "reasoning": {"effort": "low"}, "messages": [{"role": "user", "content": contenu}]}, delai)
        return (r["choices"][0]["message"].get("content") or "").strip()
    except Exception as e:
        return f"(vision indisponible : {e})"


def cote_a_cote(png_a, png_b, sortie):
    from PIL import Image, ImageDraw
    a, b = Image.open(png_a).convert("RGB"), Image.open(png_b).convert("RGB")
    h = max(a.height, b.height)
    img = Image.new("RGB", (a.width + b.width + 20, h + 30), "white")
    img.paste(a, (0, 30)); img.paste(b, (a.width + 20, 30))
    d = ImageDraw.Draw(img)
    d.text((10, 8), "ORIGINAL", fill="red"); d.text((a.width + 30, 8), "COPIE", fill="blue")
    img.save(sortie)
    return sortie


# ─── mise en forme ───────────────────────────────────────────────────────────────────────────────────────

def _ligne_element(e, styles=True):
    t = f"{e['sel']} <{e['tag']}> box={e['box']}"
    for k in ("texte", "type", "valeur", "placeholder", "options", "coche", "desactive", "src"):
        if k in e:
            t += f" {k}={json.dumps(e[k], ensure_ascii=False)}"
    st = e.get("style", {})
    if not styles:
        return t
    t += " | " + "; ".join(f"{k}:{v}" for k, v in st.items())
    return t + (f"; pile déclarée:{e['police_declaree']}" if e.get("police_declaree") else "")


def _resume_rea(insp):
    """Ce que REA apporte en plus du relevé : arbre d'accessibilité, scripts livrés, ressources, réseau."""
    n = insp.get("normalized_result", insp)
    parts = []
    acc = [x for x in n.get("accessibility", {}).get("nodes", []) if not x.get("ignored") and x.get("role") not in ("StaticText", "InlineTextBox", "none", "generic")]
    if acc:
        parts.append("ARBRE D'ACCESSIBILITÉ (rôle « nom ») :\n" + "\n".join(
            f"- {x['role']} « {x.get('name', '')} »" for x in acc[:120]))
    scripts = n.get("scripts", {}).get("items", [])
    for s in scripts:
        src = (s.get("source") or {}).get("artifact", {}).get("text")
        if src:
            parts.append(f"SCRIPT LIVRÉ ({s.get('url')}, {s.get('length')} car.) — c'est le comportement réel à reproduire :\n```js\n{src[:9000]}\n```")
    res = n.get("resources", [])
    if isinstance(res, dict):
        res = res.get("items", [])
    if res:
        parts.append("RESSOURCES : " + ", ".join(str(r.get("url")) for r in res[:40]))
    req = n.get("network", {}).get("requests", {})
    req = req.get("items", []) if isinstance(req, dict) else req
    if req:
        parts.append("REQUÊTES RÉSEAU : " + ", ".join(f"{r.get('method')} {r.get('url')}" for r in req[:30]))
    stock = n.get("storage", {})
    if stock and json.dumps(stock).count("key") :
        parts.append("STOCKAGE (clés) : " + json.dumps(stock, ensure_ascii=False)[:800])
    return "\n\n".join(parts)


def _couper(t, n=MAX_RAPPORT):
    return t if len(t) <= n else t[:n] + f"\n… (rapport coupé, {len(t) - n} car. de plus)"


# ─── les 3 opérations offertes au modèle ──────────────────────────────────────────────────────────────────

def inspecter(url, actions=(), avec_vision=True, dossier_png=None, aveugle=False):
    """Étape 1 de REA : tout relever sur l'original (structure, styles, scripts, aspect).
    aveugle : comme pour une appli fermée (bureau, téléphone) — capture vue par la vision, textes, boîtes et
    accessibilité (ce que donne un vidage d'interface), mais ni styles calculés ni code source."""
    dossier_png = Path(dossier_png or tempfile.mkdtemp(prefix="recopie-"))
    png = str(dossier_png / f"original-{int(time.time() * 1000)}.png")
    with Navigateur() as nav:
        rel = nav.jouer(url, actions, png=png, garder=True)
        try:
            rea = _resume_rea(nav.rea_inspecter(rel["target_id"]))
        except Exception as e:
            rea = f"(REA inspect_web_page indisponible : {e})"
        nav.fermer_onglet(rel.get("target_id"))
    if rel.get("erreur"):
        return f"Erreur en ouvrant {url} : {rel['erreur']}"
    t = [f"ORIGINAL {rel['url']} — titre « {rel['titre']} » — fenêtre {LARGEUR}×{HAUTEUR}",
         f"PAGE : fond {rel['page']['fond']}, police {rel['page']['police']}, taille du document {rel['page']['largeur']}×{rel['page']['hauteur']}"]
    if actions:
        t.append("ACTIONS JOUÉES AVANT LE RELEVÉ : " + json.dumps(rel["etapes"], ensure_ascii=False)[:1500])
    if avec_vision:
        t.append("ASPECT (vision) :\n" + voir([png], (
            "Voici la capture d'une application web (1280×800). Décris-la pour qu'un développeur la recopie À "
            "L'IDENTIQUE : disposition générale (colonnes, en-tête, barres), chaque zone de haut en bas et de "
            "gauche à droite, icônes et leur forme, couleurs dominantes, espacements, coins arrondis, ombres. "
            "Ne propose aucune amélioration, décris seulement.")))
    t.append("TEXTE VISIBLE :\n" + rel["texte_visible"][:4000])
    if aveugle:
        from PIL import Image
        img = Image.open(png).convert("RGB")

        def fond_px(b):   # couleur dominante de la boîte sur la capture (pipette rapide)
            x, y, l, h = b
            zone = img.crop((max(0, x), max(0, y), min(LARGEUR, x + l), min(HAUTEUR, y + h)))
            cs = zone.getcolors(zone.width * zone.height) if zone.width and zone.height else None
            return f" fond(pixels)=rgb{max(cs)[1]}" if cs else ""
        t[1] = f"PAGE : taille du document {rel['page']['largeur']}×{rel['page']['hauteur']}"
        t.append("ÉLÉMENTS VISIBLES (sélecteur, boîte [x,y,l,h], texte, fond mesuré sur les pixels — couleur du texte et "
                 "police exactes : recopie_pipette) :\n" +
                 "\n".join(_ligne_element(e, styles=False) + fond_px(e["box"]) for e in rel["elements"]))
        t.append(rea.split("SCRIPT LIVRÉ")[0].strip())
    else:
        t.append("ÉLÉMENTS VISIBLES (sélecteur, boîte [x,y,l,h], texte, styles calculés) :\n" +
                 "\n".join(_ligne_element(e) for e in rel["elements"]))
        t.append(rea)
    t.append(f"Capture enregistrée : {png}")
    return _couper("\n\n".join(t))


def essayer(url, actions, aveugle=False):
    """Étape 2 de REA (capture_browser_scenario) : jouer des actions et relever l'état après chacune."""
    with Navigateur() as nav:
        rel = nav.jouer(url, actions, texte_par_etape=True)
    if rel.get("erreur"):
        return f"Erreur : {rel['erreur']}"
    t = []
    for i, e in enumerate(rel["etapes"], 1):
        t.append(f"Étape {i} {json.dumps(e['action'], ensure_ascii=False)} → {'ok' if e['ok'] else 'ÉCHEC ' + e.get('erreur', '')}\n"
                 f"  texte visible après : {e.get('texte_visible', '')[:1200]!r}")
    t.append("ÉTAT FINAL — éléments :\n" + "\n".join(_ligne_element(e, styles=not aveugle) for e in rel["elements"][:150]))
    return _couper("\n".join(t))


def pipette(url, selecteurs, actions=(), dossier_png=None):
    """Pipette sur la CAPTURE (pixels seulement) : couleurs exactes et police identifiée par rendu de candidats.
    Utilisable en aveugle : rien n'est lu dans les styles ni dans le code de la page."""
    import pipette as P
    from concurrent.futures import ThreadPoolExecutor
    dossier_png = Path(dossier_png or tempfile.mkdtemp(prefix="recopie-"))
    png = str(dossier_png / f"pipette-{int(time.time() * 1000)}.png")
    sels = [s for s in selecteurs if isinstance(s, str) and s.strip()][:12]
    with Navigateur() as nav:
        rel = nav.jouer(url, actions, png=png, cibles=sels)
    if rel.get("erreur"):
        return f"Erreur en ouvrant {url} : {rel['erreur']}"
    img = P.capture(png)

    def un(e):
        if "box" not in e:
            return f"• {e['demande']} : aucun élément visible (sélecteur CSS, text=…, ou texte exact affiché)"
        c = P.couleurs(img, e["box"])
        plus = f" (1er des {e['nombre']})" if e.get("nombre", 1) > 4 else ""
        t = f"• {e['demande']}{plus} <{e['tag']}>" + (f" «{e['texte'][:40]}»" if e.get("texte") else "") + \
            f" box={e['box']} : fond {c.get('fond')}"
        if "bordure" in c:
            t += f", bordure {c['bordure']}"
        for k in ("bordure haut", "bordure bas", "bordure gauche", "bordure droite"):
            if k in c:
                t += f", {k} {c[k]}"
        if e["tag"] in ("td", "th", "tr") and any(k in c for k in ("bordure haut", "bordure bas")):
            t += (" (tableau : un trait ENTRE deux lignes peut être le bas de l'une ou le haut de l'autre — tranche en "
                  "regardant s'il y a un trait au-dessus de la 1re ligne et sous la dernière)")
        f = P.forme(img, e["box"], Navigateur, servir, tempfile.mkdtemp(prefix="forme-", dir=dossier_png))
        for k in ("arrondi", "anneau", "ombre"):
            if k in f:
                t += f", {k} {f[k]}"
        if e.get("texte"):
            if e.get("box_texte"):   # libellé mêlé à un enfant : on lit ses propres mots, à leur place
                c = {**c, **{k: v for k, v in P.couleurs(img, e["box_texte"]).items() if k == "texte"}}
            r = P.identifier(img, e.get("box_texte", e["box"]), e["texte"], c["fond"], c.get("texte", "rgb(0, 0, 0)"), Navigateur, servir,
                             tempfile.mkdtemp(prefix="pipette-", dir=dossier_png))
            if r:
                sur = "sûr" if r["ecart"] <= 6 else ("probable" if r["ecart"] <= 20 else "incertain")
                t += f", texte {r['texte']}, police {r['police']} ({sur}, écart {r['ecart']})"
                if "\u202f" in e["texte"] or "\xa0" in e["texte"]:
                    exact = e["texte"].replace("\u202f", "[U+202F]").replace("\xa0", "[U+00A0]")
                    t += f", texte exact «{exact}» (espaces spéciales à ces places SEULEMENT, les autres sont normales)"
                for k in ("style", "casse", "espacement_lettres"):
                    if k in r:
                        t += f", {k.replace('_', ' ')} {r[k]}"
                if sur != "sûr" and r["autres"]:
                    t += f" — autres candidats : {', '.join(r['autres'])}"
            else:
                t += f", texte ≈{c.get('texte')} (police non identifiée : texte sur plusieurs lignes, mêlé à un autre élément, ou glyphe spécial)"
        return t

    with ThreadPoolExecutor(4) as ex:
        lignes = list(ex.map(un, rel.get("cibles", [])[:16]))
    return ("PIPETTE (mesures sur les pixels de la capture ; police = graisse taille famille rendue) :\n" +
            "\n".join(lignes) + f"\nCapture : {png}")


def _norm(s):
    return " ".join((s or "").split()).lower()


def _registre_statique(ro, rc, styles=True):
    """Obligations tirées du relevé de l'original : chaque élément doit exister, au même endroit, au même style."""
    obligations = []
    restants = list(rc["elements"])

    def prendre(e):
        cands = [c for c in restants if c["tag"] == e["tag"] or ("texte" in e and _norm(c.get("texte")) == _norm(e.get("texte")))]
        if "texte" in e:
            cands = [c for c in cands if _norm(c.get("texte")) == _norm(e["texte"])] or \
                    [c for c in restants if _norm(e["texte"]) and _norm(e["texte"]) in _norm(c.get("texte"))]
        else:   # un bloc sans texte ne doit pas prendre la place d'un élément qui porte un texte
            cands = [c for c in cands if "texte" not in c] or cands
        if not cands:
            return None
        bx = e["box"]
        c = min(cands, key=lambda c: abs(c["box"][0] - bx[0]) + abs(c["box"][1] - bx[1]))
        restants.remove(c)
        return c

    # les éléments à texte d'abord (appariés par leur texte), les blocs sans texte ensuite : sinon une cellule vide
    # placée avant (colonne invisible) prend la case du montant de la copie et tout le reste paraît manquer
    paires = {id(e): prendre(e) for e in sorted(ro["elements"], key=lambda e: "texte" not in e)}
    for e in ro["elements"]:
        quoi = f"«{e['texte'][:50]}»" if "texte" in e else f"<{e['tag']}{' ' + e.get('type', '') if e.get('type') else ''}> {e['sel']}"
        c = paires[id(e)]
        if not c:
            obligations.append((False, f"MANQUE {quoi} (original : {_ligne_element(e, styles)[:220]})"))
            continue
        ecarts = []
        bo, bc = e["box"], c["box"]
        if abs(bo[0] - bc[0]) > 8 or abs(bo[1] - bc[1]) > 8:
            ecarts.append(f"position {bc[:2]} au lieu de {bo[:2]}")
        if abs(bo[2] - bc[2]) > max(6, bo[2] * 0.06) or abs(bo[3] - bc[3]) > max(4, bo[3] * 0.08):
            ecarts.append(f"taille {bc[2]}×{bc[3]} au lieu de {bo[2]}×{bo[3]}")
        so, sc = e.get("style", {}), c.get("style", {})
        if "texte" not in e and e["tag"] not in ("input", "textarea", "select", "button"):
            # couleur et police d'un bloc sans texte propre ne se voient pas : pas d'obligation
            so = {k: v for k, v in so.items() if k not in ("couleur", "police")}
            sc = {k: v for k, v in sc.items() if k not in ("couleur", "police")}
        for k in sorted(set(so) | set(sc)):
            if so.get(k) != sc.get(k):
                ecarts.append(f"{k} {sc.get(k, '(aucun)')} au lieu de {so.get(k, '(aucun)')}")
        for k in ("type", "placeholder", "options", "valeur", "coche", "desactive"):
            if e.get(k) != c.get(k):
                ecarts.append(f"{k} {c.get(k)!r} au lieu de {e.get(k)!r}")
        obligations.append((not ecarts, f"{quoi} " + ("conforme" if not ecarts else "— " + " ; ".join(ecarts))))
    for c in restants:
        if "texte" in c:
            obligations.append((False, f"EN TROP dans la copie : «{c['texte'][:50]}» ({c['sel']}) — l'original ne l'a pas"))
    if ro["titre"] != rc["titre"]:
        obligations.append((False, f"titre de page « {rc['titre']} » au lieu de « {ro['titre']} »"))
    if ro["page"]["fond"] != rc["page"]["fond"]:
        obligations.append((False, f"fond de page {rc['page']['fond']} au lieu de {ro['page']['fond']}"))
    return obligations


def _registre_scenario(nom, eo, ec):
    obligations = []
    for i, (a, b) in enumerate(zip(eo, ec), 1):
        act = json.dumps(a["action"], ensure_ascii=False)
        if a["ok"] and not b["ok"]:
            obligations.append((False, f"[{nom}] étape {i} {act} impossible sur la copie : {b.get('erreur', '')[:200]}"))
            continue
        to, tc = _norm(a.get("texte_visible")), _norm(b.get("texte_visible"))
        if to == tc:
            obligations.append((True, f"[{nom}] étape {i} {act} : même résultat"))
        else:
            obligations.append((False, f"[{nom}] étape {i} {act} : résultat différent\n    original : {a.get('texte_visible', '')[:500]!r}\n    copie    : {b.get('texte_visible', '')[:500]!r}"))
    return obligations


def comparer(url_original, url_copie, scenarios=None, avec_vision=True, dossier_png=None, aveugle=False):
    """Étapes 3-4 de REA : registre d'obligations ✔/✘ + écart en pixels (+ écarts vus par la vision)."""
    scenarios = scenarios or {}
    dossier_png = Path(dossier_png or tempfile.mkdtemp(prefix="recopie-"))
    t0 = int(time.time() * 1000)
    po, pc = str(dossier_png / f"cmp-original-{t0}.png"), str(dossier_png / f"cmp-copie-{t0}.png")
    with Navigateur() as nav:
        ro = nav.jouer(url_original, png=po)
        rc = nav.jouer(url_copie, png=pc)
        if rc.get("erreur"):
            return {"score": 0.0, "rapport": f"La copie ne s'ouvre pas : {rc['erreur']}"}
        obligations = _registre_statique(ro, rc, not aveugle)
        for nom, actions in scenarios.items():
            fo = nav.jouer(url_original, actions, texte_par_etape=True)
            fc = nav.jouer(url_copie, actions, texte_par_etape=True)
            obligations += _registre_scenario(nom, fo["etapes"], fc["etapes"])
            # l'aspect après le scénario compte aussi (thème sombre, case cochée, bouton devenu rouge…)
            if "elements" in fo and "elements" in fc:
                ko = [m for ok, m in _registre_statique(fo, fc, not aveugle) if not ok]
                obligations.append((not ko, f"[{nom}] aspect final " + ("conforme" if not ko else
                                    f"différent ({len(ko)} écarts) : " + " | ".join(ko[:8]))))
    cmp = rea_comparer_png(po, pc)
    ratio = ratio_change(cmp)
    tenues = sum(1 for ok, _ in obligations if ok)
    part_oblig = tenues / max(1, len(obligations))
    sim = 1 - ratio if ratio is not None else part_oblig
    score = round(0.7 * part_oblig + 0.3 * sim, 4)
    t = [f"SCORE DE FIDÉLITÉ {score:.0%} — obligations tenues {tenues}/{len(obligations)}, "
         f"pixels identiques {sim:.1%} (REA compare_web_screenshots)"]
    # indice (pas une obligation notée) : un document plus haut étire un fond en dégradé et décale toute l'image
    to, tc = ro.get("page", {}), rc.get("page", {})
    if (to.get("largeur"), to.get("hauteur")) != (tc.get("largeur"), tc.get("hauteur")):
        t.append(f"⚠ TAILLE DU DOCUMENT {tc.get('largeur')}×{tc.get('hauteur')} au lieu de {to.get('largeur')}×{to.get('hauteur')} : "
                 "marges/paddings/hauteurs en trop ou en moins — un fond en dégradé s'étire sur tout le document, "
                 "c'est souvent la cause de « pixels identiques » bas.")
    if sim < 0.95:
        t.append(f"⚠ Seulement {sim:.0%} de pixels identiques : un écart GLOBAL (fond de page, dégradé, taille du document, "
                 "décalage de tout le contenu) pèse plus que tous les ✘ ci-dessous. Cherche-le d'abord.")
    ko = [m for ok, m in obligations if not ok]
    if ko:
        if aveugle:   # pas de valeurs de style exactes : seulement QUOI diffère (la vision dit comment)
            ko = [re.sub(r"(couleur|fond|police|bordure|arrondi|ombre|fond_image|align|casse|deco|curseur) [^;]*? au lieu de [^;]*?(?= ;|$)",
                         r"\1 différent(e)", m) for m in ko]
        t.append(f"À CORRIGER ({len(ko)}) :\n" + "\n".join("✘ " + m for m in ko))
    if avec_vision and sim < 0.995:
        t.append("ÉCARTS VISIBLES (vision, original à gauche, copie à droite) :\n" + voir(
            [cote_a_cote(po, pc, str(dossier_png / f"cmp-cote-{t0}.png"))],
            "À gauche l'ORIGINAL, à droite la COPIE censée être identique. Liste précisément chaque différence "
            "visible (élément manquant ou en trop, position, taille, couleur, police, icône, espacement, arrondi). "
            "Une ligne par différence, de la plus visible à la moins visible. Si c'est identique, dis-le."))
    ok = [m for ok, m in obligations if ok]
    if ok:
        t.append(f"DÉJÀ CONFORMES ({len(ok)}) : " + " · ".join(m.split(" conforme")[0].split(" : même")[0] for m in ok)[:2500])
    t.append(f"Captures : {po} | {pc}")
    return {"score": score, "obligations": len(obligations), "tenues": tenues, "pixels": sim,
            "rapport": _couper("\n\n".join(t))}
