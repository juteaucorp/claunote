"""Chapeau de Noël sur le papillon en décembre (heure de Paris), sur tous les thèmes."""
import datetime as dt
import pathlib
import re

from claunote import main, pronote
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

STATIQUE = pathlib.Path(main.__file__).parent / "static"
LOGOS = sorted(f.name for f in STATIQUE.glob("logo*.svg") if not f.stem.endswith("-noel"))


def _papillon(f):
    m = re.search(r'<path(?: transform="[^"]+")? (fill="[^"]+") d="([^"]+)"', (STATIQUE / f).read_text())
    return m.group(1), m.group(2)


def test_chaque_logo_a_sa_version_noel_au_meme_papillon():
    assert {"logo.svg", "logo-vigie.svg", "logo-hiver.svg", "logo-printemps.svg", "logo-ete.svg", "logo-automne.svg"} <= set(LOGOS)
    for nom in LOGOS:
        noel = nom.removesuffix(".svg") + "-noel.svg"
        texte = (STATIQUE / noel).read_text()
        assert "Bonnet de Noël" in texte and texte.count("<svg") == 1
        assert _papillon(nom) == _papillon(noel)   # même papillon, mêmes couleurs : seul le chapeau s'ajoute
        assert (STATIQUE / nom).read_text().split("<path")[0] == texte.split("<path")[0]


def test_logo_change_seulement_en_decembre_heure_de_paris():
    p = pronote.PARIS
    assert main.logo("logo-hiver.svg", dt.datetime(2026, 12, 1, 0, 5, tzinfo=p)).startswith("/static/logo-hiver-noel.svg?v=")
    assert main.logo("logo.svg", dt.datetime(2026, 12, 31, 23, 59, tzinfo=p)).startswith("/static/logo-noel.svg?v=")
    assert main.logo("logo-vigie.svg", dt.datetime(2027, 1, 1, 0, 0, tzinfo=p)).startswith("/static/logo-vigie.svg?v=")
    assert main.logo(quand=dt.datetime(2026, 11, 30, 23, 59, tzinfo=p)).startswith("/static/logo.svg?v=")


def test_en_tete_porte_le_chapeau_en_decembre(client, monkeypatch):
    noel = dt.datetime(2026, 12, 9, tzinfo=pronote.PARIS)
    monkeypatch.setitem(main.templates.env.globals, "logo", lambda nom=None: main.logo(nom, noel))
    page = client.get("/bibliotheque").text
    assert page.count("/static/logo-noel.svg?v=") >= 2   # icône de l'onglet + papillon de l'en-tête
    client.post("/reglages/apparence", data={"mode": "sombre", "style": "claunote", "saison": "ete"})
    assert "/static/logo-ete-noel.svg?v=" in client.get("/bibliotheque").text


def test_logo_de_la_page_deposer_suit_le_theme(client, monkeypatch):
    """Le papillon de la zone de dépôt (et toute page qui appelle logo() sans nom) suit le thème, plus d'orange codé en dur."""
    noel = dt.datetime(2026, 12, 9, tzinfo=pronote.PARIS)
    monkeypatch.setitem(main.templates.env.globals, "logo", lambda nom=None: main.logo(nom, noel))
    zone = lambda: client.get("/deposer").text.split('id="zone"')[1].split("</label>")[0]
    assert "/static/logo-noel.svg?v=" in zone()   # thème Claunote : papillon orange d'origine
    client.post("/reglages/apparence", data={"mode": "clair", "style": "claunote", "saison": "hiver"})
    assert "/static/logo-hiver-noel.svg?v=" in zone()
    client.post("/reglages/apparence", data={"mode": "clair", "style": "claunote", "saison": "aucune"})
    assert "/static/logo-noel.svg?v=" in zone()


def test_logo_theme():
    assert main.logo_theme({"style": "vigie", "saison_active": ""}) == "logo-vigie.svg"
    assert main.logo_theme({"style": "claunote", "saison_active": "ete"}) == "logo-ete.svg"
    assert main.logo_theme({"style": "claunote", "saison_active": ""}) == "logo.svg"
