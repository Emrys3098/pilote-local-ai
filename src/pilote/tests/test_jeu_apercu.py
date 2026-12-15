"""17/11/2026 — règle de capture des jeux web (jeu_web + barrière de runner)."""
import os, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jeu_web  # noqa: E402


def test_fichiers_visuels(tmp_path):
    (tmp_path / "src").mkdir(); (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "physique.js").write_text("x")
    (tmp_path / "tests" / "rendu.test.js").write_text("x")
    assert jeu_web.derniere_modif_visuelle(tmp_path) == 0.0     # logique pure + tests : pas d'aperçu exigé
    (tmp_path / "src" / "rendu.js").write_text("x")
    assert jeu_web.derniere_modif_visuelle(tmp_path) > 0
    assert not jeu_web.actif(tmp_path)
    (tmp_path / "index.html").write_text("<canvas></canvas>")
    assert jeu_web.actif(tmp_path)


def test_apercu_page_simple(tmp_path):
    (tmp_path / "index.html").write_text("<body style='background:#0a0'><canvas></canvas><script src='absent.js'></script>"
                                         "<script>throw new Error('boum')</script></body>")
    r = jeu_web.apercu(tmp_path, "test-pytest", '[{"attendre":100},{"capture":"a"}]')
    assert len(r["images"]) == 1 and Path(r["images"][0]).is_file()
    assert any("boum" in e for e in r["erreurs"]) and any("absent.js" in e for e in r["erreurs"])
