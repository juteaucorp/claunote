"""Dépendances : une bibliothèque à failles ne reste pas dans un seul des services, et celles embarquées sont bien celles annoncées."""
import re
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
EMBARQUEES = RACINE / "app/claunote/static/vendor"


def test_pillow_le_meme_partout():
    """Le service lecture installe Pillow par ses bibliothèques : sans version fixée, il gardait celle d'avant et ses failles."""
    versions = [re.search(r"^pillow==(\S+)", (RACINE / f).read_text("utf-8"), re.M)[1]
                for f in ("app/requirements.txt", "lecture/requirements.txt")]
    assert versions[0] == versions[1]


def test_versions_embarquees_annoncees():
    """LISEZMOI.md dit la version de chaque bibliothèque recopiée : les fichiers qui portent la leur doivent dire pareil."""
    notice = (EMBARQUEES / "LISEZMOI.md").read_text("utf-8")
    for fichier, paquet, motif in (
            ("anime.min.js", "animejs", r"Anime\.js v([\d.]+)"), ("sortable.min.js", "sortablejs", r"Sortable ([\d.]+)"),
            ("../htmx.min.js", "htmx.org", r'version:"([\d.]+)"')):
        texte = (EMBARQUEES / fichier).read_text("utf-8")
        assert f"{paquet}@{re.search(motif, texte)[1]}" in notice, fichier
