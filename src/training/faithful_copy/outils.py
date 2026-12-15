"""Outils de recopie offerts au modèle — mêmes définitions pour l'entraînement (banc) et pour Open WebUI (MCP)."""
import json
import re
from pathlib import Path

import recopie as R

RACINE_PROJETS = Path.home() / "workspace" / "recopies"
METHODE = (Path(__file__).parent / "methode_recopie.md").read_text()

_ACTIONS = {"type": "array", "description": (
    "Actions jouées dans l'ordre (vocabulaire des scénarios REA). Chaque action est un objet : "
    "{\"action\":\"click\",\"locator\":\"#id ou text=Libellé ou button:text-is('7')\"}, "
    "{\"action\":\"fill\",\"locator\":\"#champ\",\"value\":\"texte\"}, {\"action\":\"press\",\"key\":\"Enter\",\"locator\":\"#champ\"(facultatif)}, "
    "{\"action\":\"select_option\",\"locator\":\"#liste\",\"value\":\"option\"}, check / uncheck / hover / dblclick, "
    "{\"action\":\"wait_for_timeout\",\"duration_ms\":500}."), "items": {"type": "object"}}

DEFINITIONS = [
    {"name": "recopie_inspecter", "description": (
        "Étape 1 (REA inspect_web_page) : relève TOUT d'une page web en marche — texte visible, chaque élément "
        "(sélecteur, boîte [x,y,l,h], styles calculés exacts), arbre d'accessibilité, scripts livrés, description "
        "visuelle. Avec `actions`, relève l'état obtenu après ces actions (onglet ouvert, message d'erreur…)."),
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}, "actions": _ACTIONS},
                    "required": ["url"]}},
    {"name": "recopie_essayer", "description": (
        "Étape 2 (REA capture_browser_scenario) : joue des actions sur une page et rend le texte visible après "
        "CHAQUE action, puis l'état final. Sert à découvrir le comportement exact de l'original (ou de ta copie)."),
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}, "actions": _ACTIONS},
                    "required": ["url", "actions"]}},
    {"name": "recopie_pipette", "description": (
        "Pipette (comme un humain sur une capture d'écran) : pour chaque élément donné (sélecteur ou texte exact du "
        "relevé, 12 max), mesure sur les PIXELS le fond, la bordure, l'arrondi, la couleur exacte du texte et identifie "
        "sa police (graisse taille famille) en rendant des candidats. Sert quand les styles ne sont pas fournis "
        "(appli fermée) ou quand recopie_comparer dit « couleur/police différente ». ~10 s par élément."),
     "parameters": {"type": "object", "properties": {"url": {"type": "string"},
                                                    "selecteurs": {"type": "array", "items": {"type": "string"}},
                                                    "actions": _ACTIONS},
                    "required": ["url", "selecteurs"]}},
    {"name": "recopie_ecrire", "description": (
        "Écrit un fichier de la copie (chemin relatif dans le dossier du projet, ex. index.html, style.css). "
        "Rend l'URL locale où la copie est servie."),
     "parameters": {"type": "object", "properties": {"projet": {"type": "string", "description": "nom court du projet de recopie"},
                                                    "chemin": {"type": "string"}, "contenu": {"type": "string"}},
                    "required": ["projet", "chemin", "contenu"]}},
    {"name": "recopie_lire", "description": "Relit un fichier de la copie (ou liste les fichiers si chemin vide).",
     "parameters": {"type": "object", "properties": {"projet": {"type": "string"}, "chemin": {"type": "string"}},
                    "required": ["projet"]}},
    {"name": "recopie_comparer", "description": (
        "Étapes 3-4 (registre d'obligations REA + compare_web_screenshots) : compare l'original et ta copie. "
        "Rend un SCORE de fidélité, la liste ✘ de chaque écart (élément manquant/en trop, position, taille, couleur, "
        "police, résultat d'action différent) et les écarts vus par la vision. `scenarios` = {nom: [actions]} : "
        "chaque scénario est joué sur les deux et doit donner le même résultat."),
     "parameters": {"type": "object", "properties": {
         "projet": {"type": "string"}, "url_original": {"type": "string"},
         "scenarios": {"type": "object", "description": "{\"nom\": [actions], …}", "additionalProperties": _ACTIONS}},
         "required": ["projet", "url_original"]}},
    {"name": "recopie_methode", "description": "Rappelle la méthode de recopie fidèle (à lire avant toute recopie).",
     "parameters": {"type": "object", "properties": {}}},
]


def _slug(projet):
    s = re.sub(r"[^a-z0-9_-]+", "-", (projet or "copie").lower()).strip("-")[:60]
    return s or "copie"


class Contexte:
    """racine : où vivent les projets ; projet_force : en entraînement, un seul dossier imposé."""

    def __init__(self, racine=RACINE_PROJETS, projet_force=None, url_original_force=None, dossier_png=None,
                 avec_vision=True, aveugle=False):
        self.racine = Path(racine)
        self.projet_force = projet_force
        self.url_original_force = url_original_force
        self.dossier_png = dossier_png
        self.avec_vision = avec_vision
        self.aveugle = aveugle
        self.dernier_score = None

    def url_permise(self, url):
        """En entraînement : seulement l'original et la copie (pas de view-source:, pas d'autre fichier)."""
        if not self.url_original_force:
            return True
        return url.split("#")[0].split("?")[0].rstrip("/") in (self.url_original_force.rstrip("/"),
                                                                 self.url_copie(None).rstrip("/"))

    def dossier(self, projet):
        d = self.racine / _slug(self.projet_force or projet)
        (d).mkdir(parents=True, exist_ok=True)
        return d

    def url_copie(self, projet):
        return R.servir(self.dossier(projet))


def _actions(v):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return [a for a in (v or []) if isinstance(a, dict)]


def executer(nom, args, ctx: Contexte):
    try:
        if nom == "recopie_methode":
            return METHODE
        if nom in ("recopie_inspecter", "recopie_essayer", "recopie_pipette") and not ctx.url_permise(args["url"]):
            return "URL refusée : observe l'application elle-même (son URL) ou ta copie."
        if nom == "recopie_inspecter":
            return R.inspecter(args["url"], _actions(args.get("actions")), avec_vision=ctx.avec_vision,
                               dossier_png=ctx.dossier_png, aveugle=ctx.aveugle)
        if nom == "recopie_pipette":
            sels = args.get("selecteurs") or []
            if isinstance(sels, str):
                try:
                    sels = json.loads(sels)
                except ValueError:
                    sels = [sels]
            return R.pipette(args["url"], sels, _actions(args.get("actions")), dossier_png=ctx.dossier_png)
        if nom == "recopie_essayer":
            return R.essayer(args["url"], _actions(args.get("actions")), aveugle=ctx.aveugle)
        if nom == "recopie_ecrire":
            d = ctx.dossier(args.get("projet"))
            f = (d / args["chemin"].lstrip("/")).resolve()
            if not str(f).startswith(str(d.resolve())):
                return "Chemin refusé : reste dans le dossier du projet."
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(args.get("contenu", ""))
            rel = f.relative_to(d.resolve())
            return f"Écrit {rel} ({len(args.get('contenu', ''))} car.). Copie servie à {ctx.url_copie(args.get('projet'))}{'' if str(rel) == 'index.html' else rel}"
        if nom == "recopie_lire":
            d = ctx.dossier(args.get("projet"))
            if not args.get("chemin"):
                return "\n".join(str(p.relative_to(d)) for p in sorted(d.rglob("*")) if p.is_file()) or "(dossier vide)"
            f = (d / args["chemin"].lstrip("/")).resolve()
            if not str(f).startswith(str(d.resolve())) or not f.is_file():
                return "Fichier introuvable."
            return f.read_text()[:30000]
        if nom == "recopie_comparer":
            sc = args.get("scenarios") or {}
            if isinstance(sc, str):
                try:
                    sc = json.loads(sc)
                except ValueError:
                    sc = {}
            sc = {k: _actions(v) for k, v in sc.items()} if isinstance(sc, dict) else {}
            r = R.comparer(ctx.url_original_force or args["url_original"], ctx.url_copie(args.get("projet")), sc,
                           avec_vision=ctx.avec_vision, dossier_png=ctx.dossier_png, aveugle=ctx.aveugle)
            ctx.dernier_score = r["score"]
            return r["rapport"]
        return f"Outil inconnu : {nom}"
    except KeyError as e:
        return f"Paramètre manquant : {e}"
    except Exception as e:
        return f"Erreur : {type(e).__name__} : {str(e)[:500]}"
