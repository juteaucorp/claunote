"""Scripts du navigateur : un texte venu d'un compte (titre de note, de fiche…) n'y redevient jamais du HTML."""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "claunote" / "static"


def test_titre_vigie_reecrit_en_texte_pas_en_html():
    """scrambleText part du textContent du titre : l'écrire dans innerHTML exécutait un titre « <img onerror=…> »."""
    js = (STATIC / "animations.js").read_text()
    assert "innerHTML: scrambleText" not in js
    assert "textContent: scrambleText" in js
