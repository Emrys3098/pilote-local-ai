#!/home/user/scripts/ai_orchestrator/.venv/bin/python
"""Branche le serveur « Reconnaissance » (:8027, domaines libres) dans Open WebUI — 18/11/2026, par l'API,
sans redémarrage. Connexion ajoutée EN FIN de liste (les ids server:N en dépendent), allumée, réservée à l admin,
outils À LA DEMANDE (jamais dans le socle). server:reconnaissance dans les outils par défaut. Relançable (ne duplique rien).
Sauvegarde de la config avant ajout : sauvegardes/owui_config_20261125-avant-reco.json."""
import sys
from pathlib import Path

sys.path.insert(0, "/home/user/scripts/ai_orchestrator")
import gardien  # noqa: E402
import requests  # noqa: E402

OWUI = "http://127.0.0.1:3000"
ADMIN = "00000000-0000-0000-0000-000000000000"
ID = "reconnaissance"
CLE = Path(__file__).with_name(".cle_mcpo").read_text().split("=", 1)[1].strip()


def h():
    return {"Authorization": f"Bearer {gardien._token(ADMIN)}"}


def api(chemin, corps=None):
    if corps is None:
        r = requests.get(OWUI + "/api/v1" + chemin, headers=h(), timeout=30)
    else:
        r = requests.post(OWUI + "/api/v1" + chemin, headers=h(), json=corps, timeout=60)
    r.raise_for_status()
    return r.json()


def main():
    conns = api("/configs/tool_servers")["TOOL_SERVER_CONNECTIONS"]
    if any((c.get("info") or {}).get("id") == ID for c in conns):
        print("Connexion « Reconnaissance » déjà présente : inchangée.")
    else:
        modele = next(c for c in conns if (c.get("info") or {}).get("id") == "projet" or (c.get("info") or {}).get("name") == "Projet")
        c = {"url": "http://127.0.0.1:8027", "path": modele.get("path", "openapi.json"), "type": "openapi",
             "auth_type": "bearer", "forward_cookies": False, "headers": modele.get("headers"), "key": CLE,
             "config": {"enable": True, "function_name_filter_list": "",
                        "access_grants": []},
             "info": {"id": ID, "name": "Reconnaissance",
                      "description": "Reconnaître ce que l admin veut (navires, consoles, avions…) sur une photo, selon sa méthode"}}
        for champ in ("spec_type", "spec"):
            if champ in modele:
                c[champ] = modele[champ]
        api("/configs/tool_servers", {"TOOL_SERVER_CONNECTIONS": conns + [c]})
        relu = api("/configs/tool_servers")["TOOL_SERVER_CONNECTIONS"]
        assert [(x.get("info") or {}).get("name") for x in relu[:len(conns)]] == [(x.get("info") or {}).get("name") for x in conns]
        print(f"Connexion « Reconnaissance » ajoutée en position server:{len(relu) - 1}, allumée, réservée à l admin.")
    modeles = api("/configs/models")
    meta = dict(modeles.get("DEFAULT_MODEL_METADATA") or {})
    ids = list(meta.get("toolIds") or [])
    if "server:reconnaissance" not in ids:
        meta["toolIds"] = ids + ["server:reconnaissance"]
        modeles["DEFAULT_MODEL_METADATA"] = meta
        api("/configs/models", modeles)
        print("Outils par défaut : server:reconnaissance ajouté.")
    else:
        print("Outils par défaut : déjà là.")


if __name__ == "__main__":
    main()
