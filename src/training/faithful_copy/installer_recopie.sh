#!/bin/bash
# Outils de recopie fidèle (méthode REA) pour Qwen dans Open WebUI : service mcpo sur le port 8018,
# déclaré comme serveur d'outils actif par défaut. Les copies vont dans ~/workspace/recopies/<projet>/.
set -e
cd "$(dirname "$0")"
[ -f .cle_mcpo ] || (umask 077; echo "RECOPIE_CLE=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')" > .cle_mcpo)
cp recopie-mcp.service ~/.config/systemd/user/recopie-mcp.service
systemctl --user daemon-reload
systemctl --user enable --now recopie-mcp.service
. ./.cle_mcpo
for i in $(seq 1 20); do curl -sf -H "Authorization: Bearer $RECOPIE_CLE" http://127.0.0.1:8018/openapi.json >/dev/null && break; sleep 2; done
curl -sf -H "Authorization: Bearer $RECOPIE_CLE" http://127.0.0.1:8018/openapi.json >/dev/null && echo "recopie-mcp OK (port 8018)." || { echo "❌ recopie-mcp ne répond pas"; exit 1; }
systemctl --user stop open-webui
cp ~/data/open-webui/webui.db ~/data/open-webui/webui.db.avant-recopie-$(date +%Y%m%d-%H%M)
RECOPIE_CLE="$RECOPIE_CLE" python3 - <<'P'
import json, os, sqlite3
db = sqlite3.connect(os.path.expanduser("~/data/open-webui/webui.db"))
def lire(k):
    r = db.execute("select value from config where key=?", (k,)).fetchone()
    return json.loads(r[0]) if r else None
conns = lire("tool_server.connections")
url = "http://host.containers.internal:8018"
idx = next((i for i, c in enumerate(conns) if c.get("url") == url), None)
if idx is None:
    modele = next(c for c in conns if c.get("url") == "http://host.containers.internal:8017")   # même structure que le catalogue
    conns.append({"type": "openapi", "url": url, "path": "openapi.json", "auth_type": "bearer", "key": os.environ["RECOPIE_CLE"],
                  "forward_cookies": modele.get("forward_cookies", False), "headers": modele.get("headers"),
                  "spec": "", "spec_type": modele.get("spec_type", "url"),
                  "config": {"enable": True, "access_grants": modele["config"].get("access_grants"),
                             "function_name_filter_list": ""},
                  "info": {"id": "recopie", "name": "Recopie fidèle",
                           "description": "Recopier une application à l'identique (méthode REA) : inspecter, essayer, écrire, comparer"}})
    idx = len(conns) - 1
db.execute("update config set value=? where key='tool_server.connections'", (json.dumps(conns),))
meta = lire("models.default_metadata") or {}   # les outils actifs par défaut sont DANS ce JSON (clé toolIds)
ids = meta.setdefault("toolIds", [])
if f"server:{idx}" not in ids:
    ids.append(f"server:{idx}")
    db.execute("update config set value=? where key='models.default_metadata'", (json.dumps(meta),))
db.commit()
print(f"Open WebUI : Recopie fidèle déclarée (server:{idx}).")
P
systemctl --user start open-webui
echo "Open WebUI redémarré. Terminé."
