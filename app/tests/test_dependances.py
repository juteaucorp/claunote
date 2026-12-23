"""Dépendances : les exceptions de sécurité restent justifiées, et les bibliothèques embarquées sont bien celles annoncées."""
import importlib.metadata
import re
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
EMBARQUEES = RACINE / "app/claunote/static/vendor"


def test_imagemath_de_pillow_jamais_appele():
    """CVE-2026-137940 est ignorée par pip-audit (tests.yml) parce que personne n'appelle ImageMath : le vérifier ici, dans
    Claunote et dans tout ce que l'image de l'appli installe (Pillow lui-même mis à part)."""
    dossiers = [RACINE / "app/claunote", RACINE / "lecture"]
    installes = Path(str(importlib.metadata.distribution("pillow").locate_file("")))
    appelants = [str(f) for d in dossiers for f in d.rglob("*.py") if "ImageMath" in f.read_text("utf-8", "ignore")]
    appelants += [str(f) for f in installes.rglob("*.py") if f.relative_to(installes).parts[0] != "PIL"
                  and "ImageMath" in f.read_text("utf-8", "ignore")]
    assert not appelants, appelants


def test_versions_embarquees_annoncees():
    """LISEZMOI.md dit la version de chaque bibliothèque recopiée : les fichiers qui portent la leur doivent dire pareil."""
    notice = (EMBARQUEES / "LISEZMOI.md").read_text("utf-8")
    for fichier, paquet, motif in (
            ("anime.min.js", "animejs", r"Anime\.js v([\d.]+)"), ("sortable.min.js", "sortablejs", r"Sortable ([\d.]+)"),
            ("../htmx.min.js", "htmx.org", r'version:"([\d.]+)"')):
        texte = (EMBARQUEES / fichier).read_text("utf-8")
        assert f"{paquet}@{re.search(motif, texte)[1]}" in notice, fichier
