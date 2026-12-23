"""Mémoire perso de l'IA (memoire.py) sans base : textes, choix de ce que l'IA lit, page."""
import datetime as dt

from claunote import memoire
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)


def _s(cle, texte, poids=1, matiere=None, epingle=False, source="quiz", genre="erreur", jours=0):
    return {"id": hash(cle) % 1000, "cle": cle, "texte": texte, "poids": poids, "matiere": matiere, "epingle": epingle,
            "source": source, "genre": genre, "oublie": False,
            "maj_le": dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=jours)}


def test_propre_sans_markdown_ni_reperes():
    assert memoire.propre("**Le masque** /26 [D1] [IA]\n`x`") == "Le masque /26 x"
    assert len(memoire.propre("mot " * 200)) <= memoire.TEXTE_MAX and memoire.propre("mot " * 200).endswith("…")


def test_choisir_priorites():
    souvenirs = [_s("quiz:1:0", "vieux", poids=5, jours=30), _s("x", "maths", matiere="Maths"),
                 _s("moi:1", "écrit par moi", source="moi"), _s("e", "épinglé", epingle=True),
                 _s("style:simple", "simple", genre="preference")]
    textes = [s["texte"] for s in memoire.choisir(souvenirs, "Fais une fiche de Maths")]
    assert textes == ["épinglé", "écrit par moi", "maths", "vieux"]   # style vu 1 fois : pas lu


def test_points_copie():
    md = "## À retravailler en priorité\n- **VLAN** natif\n* trunk\n3) ACL\n\n## Flashcards de tes erreurs\n- non"
    assert memoire.points_copie(md) == ["VLAN natif", "trunk", "ACL"]
    assert memoire.points_copie("# rien") == []


def test_page_memoire(client, monkeypatch):
    monkeypatch.setattr(memoire, "liste", lambda compte_id=None: [_s("moi:1", "je confonds VLAN natif", source="moi")])
    monkeypatch.setattr(memoire, "reglage", lambda compte_id=None: {"active": True, "depuis": None})
    r = client.get("/reglages/memoire")
    assert r.status_code == 200 and "je confonds VLAN natif" in r.text and "Tout effacer" in r.text
    assert "Ce que l'IA sait de moi" in client.get("/reglages").text.replace("&#39;", "'")
    assert 'href="/reglages/memoire"' in client.get("/reglages/profil").text
