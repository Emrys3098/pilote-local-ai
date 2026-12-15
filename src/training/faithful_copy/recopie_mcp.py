"""Serveur MCP « recopie » : donne à Qwen, dans Open WebUI, les mêmes outils que ceux de son entraînement
(banc/entrainement.py) pour recopier une application web À L'IDENTIQUE, sur le mécanisme de REA :
observer (inspect_web_page) → essayer (scénarios) → registre d'obligations → comparer (compare_web_screenshots).
Les copies vivent dans ~/workspace/recopies/<projet>/ et sont servies en local pour être comparées.
"""
from mcp.server.mcpserver import MCPServer

import outils as O

mcp = MCPServer("recopie")
CTX = O.Contexte()


@mcp.tool()
def recopie_methode() -> str:
    """Méthode de recopie fidèle (à lire AVANT de recopier/cloner/reproduire une application)."""
    return O.METHODE


@mcp.tool()
def recopie_inspecter(url: str, actions: list[dict] | None = None) -> str:
    """Étape 1 (REA inspect_web_page) : relève TOUT d'une page web en marche — texte visible, chaque élément
    (sélecteur, boîte [x,y,l,h], styles calculés exacts), arbre d'accessibilité, scripts livrés, description
    visuelle. Avec `actions` (même format que recopie_essayer), relève l'état obtenu après ces actions."""
    return O.executer("recopie_inspecter", {"url": url, "actions": actions or []}, CTX)


@mcp.tool()
def recopie_essayer(url: str, actions: list[dict]) -> str:
    """Étape 2 (REA capture_browser_scenario) : joue des actions et rend le texte visible après CHAQUE action.
    Actions : {"action":"click","locator":"#id | text=Libellé | button:text-is('7')"},
    {"action":"fill","locator":"#champ","value":"…"}, {"action":"press","key":"Enter"},
    {"action":"select_option","locator":"#liste","value":"…"}, check, uncheck, hover, dblclick,
    {"action":"wait_for_timeout","duration_ms":500}."""
    return O.executer("recopie_essayer", {"url": url, "actions": actions}, CTX)


@mcp.tool()
def recopie_pipette(url: str, selecteurs: list[str], actions: list[dict] | None = None) -> str:
    """Pipette sur les PIXELS d'une capture : pour chaque élément (sélecteur ou texte exact du relevé, 12 max),
    fond, bordure, arrondi, couleur exacte du texte et police identifiée (graisse taille famille) par rendu de
    candidats. Utile pour une appli dont on n'a pas les styles, ou quand la comparaison dit « couleur/police différente »."""
    return O.executer("recopie_pipette", {"url": url, "selecteurs": selecteurs, "actions": actions or []}, CTX)


@mcp.tool()
def recopie_ecrire(projet: str, chemin: str, contenu: str) -> str:
    """Écrit un fichier de la copie (chemin relatif : index.html, style.css…) dans ~/workspace/recopies/<projet>/.
    Rend l'URL locale où la copie est servie."""
    return O.executer("recopie_ecrire", {"projet": projet, "chemin": chemin, "contenu": contenu}, CTX)


@mcp.tool()
def recopie_lire(projet: str, chemin: str = "") -> str:
    """Relit un fichier de la copie, ou liste les fichiers du projet si `chemin` est vide."""
    return O.executer("recopie_lire", {"projet": projet, "chemin": chemin}, CTX)


@mcp.tool()
def recopie_comparer(projet: str, url_original: str, scenarios: dict[str, list[dict]] | None = None) -> str:
    """Étapes 3-4 (registre d'obligations REA + compare_web_screenshots) : compare l'original et la copie.
    Rend un SCORE de fidélité, chaque écart ✘ (manquant, en trop, position, taille, couleur, police, résultat
    d'action différent) et les écarts vus par la vision. `scenarios` = {"nom": [actions]} joués sur les deux."""
    return O.executer("recopie_comparer", {"projet": projet, "url_original": url_original,
                                           "scenarios": scenarios or {}}, CTX)


if __name__ == "__main__":
    mcp.run()
