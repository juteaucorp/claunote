"""Tests par propriétés (Hypothesis) : les analyseurs de texte fragiles reçoivent des milliers d'entrées
générées (caractères bizarres, HTML piégé, formules cassées) et doivent toujours tenir leurs promesses :
ne jamais planter, ne jamais laisser passer de HTML dangereux.

Une entrée qui casse est gardée par Hypothesis et rejouée en premier la fois suivante.
"""
import datetime as dt
import os
from html.parser import HTMLParser

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from claunote import collage, demande, formules, main, nombres

# Morceaux qui font peur aux analyseurs : balises, formules, Markdown, liens piégés, caractères invisibles
MORCEAUX = st.sampled_from([
    "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<b>", "</b>", "<p>", "</td>", "<table><tr><td>",
    "[lien](javascript:alert(1))", "[a](java\tscript:x)", "$", "$$", "\\frac{", "}", "\\(", "\\)", "\\[", "\\]",
    "**", "*", "_", "`", "```", "```dot\n", "```svg\n", "\n", "\n\n", "|", "| --- |", "# ", "- ", "1. ", "&", "&lt;",
    "<br>", "<", ">", "​", " ", "é", "→", "🦋", "<svg onload=alert(1)>", "<a href='javascript:x'>",
])
TEXTE = st.lists(st.one_of(MORCEAUX, st.text(max_size=12)), max_size=25).map("".join)
# Plus fouillé à la main : HYPOTHESIS_EXEMPLES=5000 python -m pytest tests/test_proprietes.py
REGLAGES = settings(max_examples=int(os.environ.get("HYPOTHESIS_EXEMPLES", 150)), deadline=None, suppress_health_check=[HealthCheck.too_slow])



class _Danger(HTMLParser):
    """Lit le HTML produit comme le ferait le navigateur et relève ce qui exécuterait du code."""
    def __init__(self):
        super().__init__()
        self.trouve = []

    def handle_starttag(self, balise, attributs):
        if balise in ("script", "iframe", "object", "embed", "base", "form", "meta"):
            self.trouve.append(balise)
        for nom, valeur in attributs:
            propre = "".join(c for c in (valeur or "") if ord(c) > 32).lower()
            if nom.startswith("on") or (nom in ("href", "src", "xlink:href", "action") and propre.startswith(("javascript:", "data:text"))):
                self.trouve.append(f"{balise} {nom}={valeur}")


def dangers(rendu: str) -> list[str]:
    d = _Danger()
    d.feed(rendu)
    d.close()
    return d.trouve


@REGLAGES
@given(TEXTE)
def test_rendu_markdown_jamais_de_html_dangereux(texte):
    rendu = main.rendu_markdown(texte)
    assert isinstance(rendu, str)
    assert not dangers(rendu), rendu


@REGLAGES
@given(TEXTE)
def test_formules_en_ligne_sans_danger(texte):
    assert not dangers(str(formules.en_ligne(texte)))
    assert isinstance(formules.en_ligne_texte(texte), str)


@REGLAGES
@given(TEXTE)
def test_formules_proteger_restaurer_ne_perd_pas_de_formule(texte):
    protege, maths = formules.proteger(texte)
    assert isinstance(protege, str)
    rendu = formules.restaurer(protege, maths)
    assert rendu.count('class="math') >= len(maths) or not maths or "\x00" in texte


@REGLAGES
@given(TEXTE)
def test_collage_word_ne_plante_jamais(texte):
    assert isinstance(collage.html_en_markdown(texte), str)
    collage.utile(texte)


@REGLAGES
@given(st.lists(st.lists(TEXTE, min_size=1, max_size=4), min_size=1, max_size=4))
def test_tableau_toujours_bien_forme(grille):
    md = collage.ecrire_tableau(grille)
    lignes = [l for l in md.split("\n") if l.strip()]   # Markdown ne coupe qu'aux \n (pas aux \x1e, \u2028…)
    # Une rangée par ligne de la grille + la ligne de séparation : une cellule ne casse jamais le tableau
    assert len(lignes) == len(grille) + 1, md


@REGLAGES
@given(TEXTE, st.dates(min_value=dt.date(2020, 1, 1), max_value=dt.date(2035, 12, 31)))
def test_reviser_en_une_phrase_ne_plante_jamais(texte, jour):
    choix = [{"niveau": "BTS1", "matiere": "Réseaux", "n": 3}, {"niveau": "BTS2", "matiere": "Mathématiques", "n": 2}]
    compris = demande.comprendre(texte, choix, aujourdhui=jour)
    assert isinstance(compris, dict)
    assert isinstance(demande.phrase(compris), str)


@given(st.integers(min_value=-(10**9 - 1), max_value=10**9 - 1))
def test_pastille_jamais_arrondie_vers_le_haut(n):
    texte = nombres.abrege(n)
    if abs(n) < 1000:
        assert texte == str(n)
    else:
        valeur = float(texte[:-1].replace(",", ".").lstrip("-")) * (10**6 if texte.endswith("M") else 1000)
        assert valeur <= abs(n)
        assert len(texte) <= 7   # « -999,9M » au pire : tient dans la pastille
