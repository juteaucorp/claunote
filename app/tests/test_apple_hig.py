"""Règles d'Apple (Human Interface Guidelines) appliquées au site : on ne revient pas en arrière par mégarde."""
import pathlib
import re

from tests.conftest import avec_style
from tests.test_site import anonyme, client  # noqa: F401

GABARITS = pathlib.Path(__file__).parent.parent / "claunote" / "templates"


def _lum(h):
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _contraste(a, b):
    x, y = sorted((_lum(a), _lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def test_contrastes_au_moins_4_5():
    assert _contraste("#ffffff", "#b5583a") >= 4.5          # texte blanc sur --accent-plein
    assert _contraste("#a95133", "#fbeee8") >= 4.5          # onglet actif, liens sur --accent-pale
    assert _contraste("#ffffff", "#9c4a2f") >= 4.5          # survol / contraste augmenté
    vert = re.search(r"--ok: (#\w{6})", (GABARITS / "_style_commun.html").read_text()).group(1)
    for fond in ("#fbeee8", "#f5e4e4", "#faf9f5", "#f9f3ea"):   # --accent-pale et --fond-doux, Claunote puis automne
        assert _contraste(vert, fond) >= 4.5, fond          # « 6/10 » sur Réviser


def test_page_suit_les_regles_apple(client):
    html = avec_style(client, "/bibliotheque")
    assert "--accent-plein: #b5583a" in html
    assert "font: -apple-system-body" in html                # Dynamic Type sur iPhone
    assert "prefers-contrast: more" in html                  # Contraste augmenté
    assert "min-height: 44px" in html                        # cibles au doigt
    assert 'aria-current="page"' in html                     # onglet actif lu par VoiceOver
    assert 'id="signal" role="status"' in html


def test_aucun_texte_blanc_sur_le_terracotta_clair():
    for f in GABARITS.glob("*.html"):
        for ligne in f.read_text().splitlines():
            if re.search(r"background(-color)?: ?var\(--accent\)", ligne):
                assert "sur-accent" not in ligne and "color: #fff" not in ligne, (f.name, ligne)


def test_pas_de_fenetre_alert():
    for f in list(GABARITS.glob("*.html")) + list((GABARITS.parent / "static").glob("*.js")):
        assert not re.search(r"(?<![\w.])alert\(", f.read_text()), f.name
