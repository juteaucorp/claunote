"""Audit de mise en page (déc. 2026) : pages principales rendues sans erreur sur un compte vide, et garde-fous CSS
des défauts corrigés (débordement à 390 px, barres cachées sous l'en-tête ou les onglets, contraste en sombre/Vigie)."""
from pathlib import Path

import pytest

from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

GABARITS = Path(__file__).resolve().parents[1] / "claunote" / "templates"


@pytest.mark.parametrize("chemin", ["/bibliotheque", "/reviser", "/reglages", "/a-verifier", "/compte", "/doc/1"])
def test_pages_principales_sur_etat_vide(client, chemin):
    r = client.get(chemin)
    assert r.status_code == 200, chemin
    assert 'nav class="onglets verre"' in r.text   # barre d'onglets du téléphone toujours là
    assert "vigie" not in r.text.lower().replace("logo.svg", "")   # l'easter egg reste caché (commentaires CSS compris)


def _lire(nom):
    """Le gabarit ; base.html avec le style commun des pages, servi à part (_style_commun.html)."""
    texte = (GABARITS / nom).read_text(encoding="utf-8")
    return texte + _lire("_style_commun.html") if nom == "base.html" else texte


def test_hauteur_entete_definie_pour_les_barres_collantes():
    """note.html (barre d'outils) se calait sur --haut-entete, jamais défini : elle passait sous l'en-tête."""
    base = _lire("base.html")
    assert "--haut-entete: calc(65px + env(safe-area-inset-top" in base
    assert "--haut-entete: calc(59px + env(safe-area-inset-top" in base
    for nom in ("analyses.html", "organiser.html", "_revision_style.html"):
        assert "var(--haut-entete" in _lire(nom), nom


def test_pas_de_debordement_horizontal_connu():
    base = _lire("base.html")
    assert "main { overflow-wrap: break-word; }" in base                     # lien très long d'un résumé
    assert ".transcription table { display: block; max-width: 100%; overflow-x: auto;" in base
    assert "grid-template-columns: minmax(0, 1fr)" in _lire("demander.html")   # champ de question à 445 px
    assert ".barre-actions .menu-actions { position: static; }" in _lire("_reviser.html")  # menu « ••• » d'une révision


def test_toasts_au_dessus_des_onglets_jusqu_a_1000px():
    assert "@media (max-width: 1000px) { .toast-apercu" in _lire("base.html")
    assert "@media (max-width: 1000px) { .toast-collage" in _lire("note.html")


def test_texte_sur_accent_lisible_en_vigie():
    """Vigie : accent turquoise clair, le texte posé dessus prend --sur-accent (sombre) et non du blanc."""
    assert "color: #fff" not in _lire("reviser.html").split(".compte-a-rebours.proche", 1)[1].split("}", 1)[0]
    assert "button.danger { color: var(--alerte); }" in _lire("note.html")


def test_ombre_entete_sans_collision_de_classe():
    """L ombre de l en-tête posait « defile », classe déjà utilisée par les carrousels (overflow-x: auto) de Réviser :
    une fois la page défilée, l en-tête coupait le menu « ••• »."""
    js = (GABARITS.parent / "static" / "finitions.js").read_text(encoding="utf-8")
    assert 'h.classList.toggle("entete-defilee"' in js
    assert "header.entete-defilee {" in _lire("base.html")
    for nom in GABARITS.glob("*.html"):
        assert ".entete-defilee" not in nom.read_text(encoding="utf-8") or nom.name == "_style_commun.html", nom.name


def test_haut_net_sur_iphone():
    """Flou en haut sur iPhone (#143, #147, #171) : barre d'état opaque, en-tête opaque sans verre, bandeau .bord-haut.
    Aucune page ne doit remettre « black-translucent » (iOS floute alors la barre d'état ET le haut de la page)."""
    import json
    import re
    sans_commentaires = lambda t: re.sub(r"\{#.*?#\}", "", t, flags=re.S)
    for nom in GABARITS.glob("*.html"):
        t = sans_commentaires(nom.read_text(encoding="utf-8"))
        assert "apple-mobile-web-app-status-bar-style" not in t, nom.name
        assert "black-translucent" not in t, nom.name
    base = sans_commentaires(_lire("base.html"))
    regles_entete = re.findall(r"(?m)^\s*header(?:\.[\w-]+)?\s*\{[^}]*\}", base)
    assert regles_entete and not any("backdrop-filter" in r or "opacity" in r for r in regles_entete)
    assert "background: var(--entete);" in base
    bord = re.search(r"\.bord-haut \{[^}]*\}", base).group(0)
    assert "position: fixed" in bord and "background-color: var(--entete)" in bord and "pointer-events" not in bord
    assert '<div class="bord-haut" aria-hidden="true"></div>' in base
    for theme in re.findall(r"--entete: ([^;]+);", base):
        assert theme.strip() == "var(--fond-doux)", theme   # couleur unie = theme-color, jamais translucide
    manifeste = json.loads((GABARITS.parent / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifeste["display"] == "standalone"
