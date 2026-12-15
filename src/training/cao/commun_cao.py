"""Correcteur commun du banc CAO : mesures exactes du STEP produit (aucune vision : tout se mesure)."""
import json
import subprocess
from pathlib import Path

ICI = Path(__file__).parent
CAO = Path.home() / "scripts" / "cao_mcp"
PY = CAO / ".venv" / "bin" / "python3"


def bwrap(projet, argv, delai=300):
    args = ["bwrap", "--die-with-parent", "--unshare-all", "--new-session",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/sbin", "/sbin",
            "--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--ro-bind", str(CAO), str(CAO), "--ro-bind", str(ICI), str(ICI),
            "--bind", str(projet), "/projet", "--chdir", "/projet", "--setenv", "HOME", "/tmp"] + argv
    r = subprocess.run(args, capture_output=True, text=True, timeout=delai)
    return r.returncode, r.stdout + r.stderr


def mesurer(projet, requete):
    projet = Path(projet)
    (projet / "_req.json").write_text(json.dumps(requete))
    try:
        code, sortie = bwrap(projet, [str(PY), "-I", str(ICI / "mesure_cao.py"), "/projet/_req.json", "/projet/_mesure.json"])
        return json.loads((projet / "_mesure.json").read_text())
    except (OSError, ValueError):
        raise RuntimeError("mesure impossible : " + sortie[-1500:])
    finally:
        for f in ("_req.json", "_mesure.json"):
            (projet / f).unlink(missing_ok=True)


class Bilan:
    def __init__(self):
        self.lignes, self.pts, self.tot = [], 0.0, 0.0

    def ok(self, cond, texte, poids=1.0):
        self.tot += poids
        self.pts += poids if cond else 0
        self.lignes.append(("✔ " if cond else "✘ ") + texte)
        return cond

    def resultat(self):
        return {"score": self.pts / self.tot if self.tot else 0.0,
                "rapport": f"{self.pts:.1f}/{self.tot:.1f} points\n" + "\n".join(self.lignes)}


def noter_attendu(projet, attendu_json):
    """attendu.json : {"pieces": {nom: {"fichier", "dims", "tol", "volume", "tol_vol", "dedans": [[x,y,z,"libellé"]],
    "dehors": [...], "rayons": [...], "anneaux": [{"r","z","transitions","fraction","tol_frac","libelle"}]}}}"""
    att = json.loads(Path(attendu_json).read_text())
    b = Bilan()
    req = {"pieces": {}}
    for nom, a in att["pieces"].items():
        if not (Path(projet) / a["fichier"]).is_file():
            b.ok(False, f"{a['fichier']} absent", 10)
            continue
        req["pieces"][nom] = {"fichier": a["fichier"], "points": a.get("dedans", []) + a.get("dehors", []),
                              "anneaux": [{"r": x["r"], "z": x["z"], "n": 720} for x in a.get("anneaux", [])]}
    if not req["pieces"]:
        return b.resultat()
    m = mesurer(projet, req)
    for nom, a in att["pieces"].items():
        if nom not in m:
            continue
        r = m[nom]
        if not b.ok(r.get("ok"), f"[{nom}] STEP lisible", 2):
            b.lignes.append(r.get("erreur", "")[-600:])
            continue
        b.ok(r["valide"] and r["solides"] == 1, f"[{nom}] un seul solide valide ({r['solides']} solide(s), valide={r['valide']})", 2)
        tol = a.get("tol", 0.05)
        b.ok(all(abs(x - y) <= tol for x, y in zip(r["dims"], a["dims"])),
             f"[{nom}] encombrement {', '.join(f'{x:.3f}' for x in r['dims'])} (attendu {a['dims']} ±{tol})", 2)
        b.ok(abs(r["min"][2]) <= 0.01, f"[{nom}] posé sur Z=0 (bas à {r['min'][2]:.3f})", 1)
        if "volume" in a:
            ecart = abs(r["volume"] - a["volume"]) / a["volume"]
            b.ok(ecart <= a.get("tol_vol", 0.01), f"[{nom}] volume {r['volume']:.1f} mm³ (attendu {a['volume']:.1f}, écart {ecart:.2%})", 3)
        pts = a.get("dedans", []) + a.get("dehors", [])
        n_in = len(a.get("dedans", []))
        for i, p in enumerate(pts):
            voulu = i < n_in
            b.ok(r["dedans"][i] == voulu, f"[{nom}] {p[3]} ({p[0]}, {p[1]}, {p[2]}) : {'matière' if voulu else 'vide'} attendu", 1)
        for rv in a.get("rayons", []):
            b.ok(any(abs(x - rv) <= 0.02 for x in r["rayons"]), f"[{nom}] cylindre de rayon {rv} présent", 1)
        for x, mes in zip(a.get("anneaux", []), r["anneaux"]):
            if "transitions" in x:
                b.ok(mes["transitions"] == x["transitions"],
                     f"[{nom}] {x['libelle']} : {mes['transitions']} changements matière/vide (attendu {x['transitions']})", x.get("poids", 3))
            if "fraction" in x:
                b.ok(abs(mes["fraction"] - x["fraction"]) <= x.get("tol_frac", 0.05),
                     f"[{nom}] {x['libelle']} : {mes['fraction']:.1%} de matière (attendu {x['fraction']:.0%})", 2)
    return b.resultat()
