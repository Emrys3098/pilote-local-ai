import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun_cao import noter_attendu  # noqa: E402


def noter(p):
    return noter_attendu(p, Path(__file__).parent / 'attendu.json')
