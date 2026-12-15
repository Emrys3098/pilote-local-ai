"""Exécution des scénarios de jeu (jouer.js) dans le bac à sable, pour Qwen comme pour les correcteurs."""
import glob
import json
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI.parent / "commun"))
from agent import bac_a_sable, voir  # noqa: E402,F401

CHROMIUM = sorted(glob.glob(str(Path.home() / ".cache/ms-playwright/chromium-*/chrome-linux64/chrome")))[-1]
PW = Path.home() / "scripts/recopie/node_modules/playwright-core"
EXTRA = [ICI, Path(CHROMIUM).parent, PW]


def jouer(projet, actions, attente=500, delai=240):
    """Joue `actions` dans le jeu du projet (index.html). Renvoie {"erreurs": [...], "resultats": [...]}"""
    projet = Path(projet)
    (projet / "_captures").mkdir(exist_ok=True)
    (projet / "_scenario.json").write_text(json.dumps({"actions": actions, "attente_initiale": attente}))
    code, sortie = bac_a_sable(projet, f"CHROMIUM={CHROMIUM} PLAYWRIGHT_CORE={PW} node {ICI}/jouer.js /projet "
                               "/projet/_scenario.json /projet/_captures", delai, extra_ro=EXTRA)
    (projet / "_scenario.json").unlink(missing_ok=True)
    for ligne in reversed(sortie.strip().splitlines()):
        try:
            return json.loads(ligne)
        except ValueError:
            continue
    return {"erreurs": ["le pilote de test a échoué : " + sortie[-1500:]], "resultats": []}
