"""18/11/2026 — verdict de jouabilité des jeux de plateforme (jeu_mesure)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jeu_mesure as JM

T = 16
HEROS = {"largeur": 12, "hauteur": 14}


def mesure(h_tuiles=4.0, en_lair=0.8, vitesse=110.0, petit=0.4, grilles=None, vue=(384, 216), affichage=(1280, 720)):
    return {"contrat": True, "erreurs": [], "tuile": T, "vue": {"largeur": vue[0], "hauteur": vue[1]}, "niveaux": 1,
            "heros": dict(HEROS), "saut": {"hauteur": h_tuiles * T, "enLair": en_lair, "decolle": True},
            "petit_saut": {"hauteur": h_tuiles * T * petit}, "vitesse": vitesse,
            "affichage": {"largeur": affichage[0], "hauteur": affichage[1], "fenetre_l": 1280, "fenetre_h": 720},
            "grilles": grilles or []}


def niveau(marches, largeur_marche=6, hauteur=14):
    """Escalier : chaque marche monte de `marches[i]` tuiles. Départ à gauche, arrivée sur la dernière marche."""
    cols = []
    sol = 2
    cols += [sol] * 4
    for m in marches:
        sol += m
        cols += [sol] * largeur_marche
    w = len(cols)
    lignes = []
    for y in range(hauteur):
        lignes.append("".join("#" if y >= hauteur - cols[x] else "." for x in range(w)))
    return {"lignes": lignes, "depart": {"cx": 1, "cy": hauteur - 3}, "arrivee": {"cx": w - 2, "cy": hauteur - cols[-1] - 1}}


def test_escalier_confortable_ok():
    v = JM.verdict(mesure(grilles=[niveau([2, 2, 2, 2])]))
    assert v["ok"], v["problemes"]


def test_marche_a_la_limite_detectee():
    # saut de 3,5 tuiles, marge 80 % = 2,8 tuiles : une marche de 3 tuiles passe « au saut parfait » seulement
    v = JM.verdict(mesure(h_tuiles=3.5, en_lair=0.75, grilles=[niveau([2, 3, 2, 2])]))
    assert not v["ok"]
    assert any("LIMITE" in p for p in v["problemes"]), v["problemes"]


def test_marche_infranchissable():
    v = JM.verdict(mesure(h_tuiles=3.5, en_lair=0.75, grilles=[niveau([2, 5, 2])]))
    assert any("INATTEIGNABLE" in p for p in v["problemes"]), v["problemes"]


def test_niveau_plat_refuse():
    v = JM.verdict(mesure(grilles=[niveau([0, 1, 0, 1])]))
    assert any("trop plat" in p for p in v["problemes"]), v["problemes"]


def test_cas_v9_bis_saut_trop_bas():
    # V9 bis : impulsion 330, gravité 1500 → 36 px = 2,3 tuiles
    v = JM.verdict(mesure(h_tuiles=36.3 / 16, en_lair=0.44, grilles=[niveau([1, 1, 1])]))
    assert any("saut trop bas" in p for p in v["problemes"]), v["problemes"]


def test_saut_non_variable_et_petit_affichage():
    v = JM.verdict(mesure(petit=0.95, affichage=(900, 506), grilles=[niveau([2, 2, 2])]))
    txt = " ".join(v["problemes"])
    assert "non variable" in txt and "fenêtre" in txt


def test_trou_franchissable_et_trou_trop_large():
    def trou(largeur):
        h = 12
        lignes = []
        for y in range(h):
            l = ""
            for x in range(40):
                dans_trou = 15 <= x < 15 + largeur
                l += "#" if y >= h - 2 and not dans_trou else "."
            lignes.append(l)
        # 3 marches pour avoir des vrais sauts avant le trou
        return {"lignes": lignes, "depart": {"cx": 1, "cy": h - 3}, "arrivee": {"cx": 38, "cy": h - 3}}
    p = JM.physique(mesure())
    ok = JM.analyser_niveau(trou(3), p, HEROS)
    assert ok.get("ok") or "trop plat" in ok.get("motif", ""), ok
    ko = JM.analyser_niveau(trou(12), p, HEROS)
    assert not ko["ok"] and "INATTEIGNABLE" in ko["motif"], ko


def test_contrat_absent():
    v = JM.verdict({"contrat": False, "erreurs": ["contrat de mesure incomplet : window.__mesure absent"]})
    assert not v["ok"] and "absent" in v["problemes"][0]


def test_carte_jointe_au_refus():
    v = JM.verdict(mesure(h_tuiles=3.5, en_lair=0.75, grilles=[niveau([2, 5, 2])]))
    carte = next(p for p in v["problemes"] if p.startswith("CARTE"))
    assert "X" in carte.splitlines()[-1] and "o" in carte


def test_planche_quadrillee(tmp_path):
    from PIL import Image
    import planche_grille as PG
    ts = tmp_path / "tileset.png"
    Image.new("RGBA", (64, 48), (0, 0, 0, 0)).save(ts)
    fond = tmp_path / "back.png"
    Image.new("RGBA", (64, 48)).save(fond)
    assert PG.est_tileset(ts) and not PG.est_tileset(fond)
    out = PG.planche(ts, "essai")
    assert out and out.is_file() and Image.open(out).width > 64
