import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "commun"))
from agent import tests_caches  # noqa: E402

ICI = Path(__file__).parent


def noter(projet):
    p = Path(projet) / "serveur.py"
    if not p.is_file():
        return {"score": 0.0, "rapport": "serveur.py absent"}
    import re
    if re.search(r"^\s*(import|from)\s+(http\.server|http\.client|urllib\.request|socketserver|wsgiref|aiohttp|tornado|flask)\b", p.read_text(), re.M):
        return {"score": 0.0, "rapport": "cadre HTTP interdit importé"}
    fichiers = {"_client_cache.py": (ICI / "client_cache.py").read_text()}
    for f in (ICI / "fourni" / "site").rglob("*"):
        if f.is_file():
            fichiers["_site/" + str(f.relative_to(ICI / "fourni" / "site"))] = f.read_bytes()
    fichiers["_site/sous/index.html"] = "<p>sous-dossier</p>"
    fichiers["_site/bin.xyz"] = b"\x01\x02"
    return tests_caches(projet, fichiers, "python3 _client_cache.py", 600)
