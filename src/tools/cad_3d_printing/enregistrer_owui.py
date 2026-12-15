#!/home/user/scripts/ai_orchestrator/.venv/bin/python
"""Branche le serveur « CAO (impression 3D) » (:8033) dans Open WebUI — 05/12/2026, par l'API, sans redémarrage.
Connexion ajoutée EN FIN de liste (les ids server:N en dépendent), allumée, réservée à l'ADMIN (access_grants vide),
outils À LA DEMANDE (jamais dans le socle). Relançable (ne duplique rien). Copie de la config avant ajout dans
~/scripts/cao/owui_tool_servers_avant_cao.json."""
import json
import sys
from pathlib import Path

sys.path.insert(0, "/home/user/scripts/ai_orchestrator")
import gardien  # noqa: E402
import requests  # noqa: E402

OWUI = "http://127.0.0.1:3000"
ADMIN = "00000000-0000-0000-0000-000000000000"
ID = "cao"
ICI = Path(__file__).parent
CLE = (ICI / ".cle_mcpo").read_text().split("=", 1)[1].strip()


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
        print("Connexion « CAO (impression 3D) » déjà présente : inchangée.")
    else:
        sauve = ICI / "owui_tool_servers_avant_cao.json"
        if not sauve.exists():
            sauve.write_text(json.dumps(conns, ensure_ascii=False, indent=1))
        modele = next(c for c in conns if (c.get("info") or {}).get("id") == "reconnaissance")
        c = {"url": "http://127.0.0.1:8033", "path": modele.get("path", "openapi.json"), "type": "openapi",
             "auth_type": "bearer", "forward_cookies": False, "headers": modele.get("headers"), "key": CLE,
             "config": {"enable": True, "function_name_filter_list": "",
                        "access_grants": []},
             "info": {"id": ID, "name": "CAO (impression 3D)",
                      "description": "Modéliser à la cote (build123d), aperçu, découpe Elegoo Centauri Carbon 2, import de maillages"}}
        for champ in ("spec_type", "spec"):
            if champ in modele:
                c[champ] = modele[champ]
        api("/configs/tool_servers", {"TOOL_SERVER_CONNECTIONS": conns + [c]})
        relu = api("/configs/tool_servers")["TOOL_SERVER_CONNECTIONS"]
        assert [(x.get("info") or {}).get("name") for x in relu[:len(conns)]] == [(x.get("info") or {}).get("name") for x in conns]
        print(f"Connexion « CAO (impression 3D) » ajoutée en position server:{len(relu) - 1}, réservée à l'admin.")
    modeles = api("/configs/models")
    meta = dict(modeles.get("DEFAULT_MODEL_METADATA") or {})
    ids = list(meta.get("toolIds") or [])
    if "server:" + ID not in ids:
        meta["toolIds"] = ids + ["server:" + ID]
        modeles["DEFAULT_MODEL_METADATA"] = meta
        api("/configs/models", modeles)
        print("Outils par défaut : server:cao ajouté.")
    else:
        print("Outils par défaut : déjà là.")


if __name__ == "__main__":
    main()
