"""Vitesse : style commun servi à part, mémoire d'une requête, caches de rendus. Un test par cache : jamais la réponse
d'un compte chez un autre, jamais une réponse périmée après une action."""
import re

import pytest

from claunote import apparence, db, main
from tests.test_site import anonyme, client  # noqa: F401


# --- Style commun (/static/style-<variante>.css) ---------------------------------------------------------------

def test_style_commun_hors_de_la_page_et_garde_un_an(client):
    page = client.get("/bibliotheque").text
    lien = re.search(r'<link rel="stylesheet" href="(/static/style-claunote\.css\?v=\w{10})">', page).group(1)
    assert page.index(lien) < page.index("</head>") and "--fond-ambiance" not in page   # bloquant, avant le corps
    r = client.get(lien)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/css")
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "--fond-ambiance" in r.text and "{{" not in r.text and "{%" not in r.text and "vigie" not in r.text.lower()


def test_une_adresse_et_un_style_par_theme(client):
    vus = {}
    for v in main.VARIANTES_STYLE:
        vus[v] = client.get(f"/static/style-{v}.css").text
    assert set(vus) == {"claunote", "vigie", "hiver", "printemps", "ete", "automne"} and len(set(vus.values())) == 6
    assert '[data-saison="ete"]' in vus["ete"] and "data-saison=" not in vus["claunote"]
    for inconnu in ("auto", "aucune", "x"):
        assert client.get(f"/static/style-{inconnu}.css").status_code == 404


def test_theme_change_change_l_adresse_du_style(client):
    client.post("/reglages/apparence", data={"mode": "clair", "style": "claunote", "saison": "hiver"})
    assert "/static/style-hiver.css?v=" in client.get("/bibliotheque").text
    client.post("/reglages/apparence", data={"mode": "clair", "style": "claunote", "saison": "aucune"})
    assert "/static/style-claunote.css?v=" in client.get("/bibliotheque").text
    apparence.debloquer_vigie({"id": 1})
    client.post("/reglages/apparence", data={"mode": "auto", "style": "vigie", "saison": "ete"})
    assert "/static/style-vigie.css?v=" in client.get("/bibliotheque").text


def test_style_lisible_sans_compte(anonyme):
    assert "/static/style-claunote.css?v=" in anonyme.get("/connexion").text
    assert anonyme.get("/static/style-claunote.css", follow_redirects=False).status_code == 200


# --- Mémoire d'une requête (db.memoire_requete) ------------------------------------------------------------------

@pytest.fixture
def compteur():
    appels = []

    @db.une_fois
    def lue(*a, **k):
        appels.append(a)
        return [{"n": len(appels)}]
    lue.appels = appels
    return lue


def test_memoire_d_une_requete_seulement(compteur):
    assert compteur() == [{"n": 1}] and compteur() == [{"n": 2}]   # hors d'une requête GET : toujours lu
    with db.memoire_requete():
        assert compteur() == [{"n": 3}] and compteur() == [{"n": 3}] and compteur(5) == [{"n": 4}]
    with db.memoire_requete():
        assert compteur() == [{"n": 5}]   # la requête suivante relit


def test_memoire_jamais_partagee_entre_comptes(compteur):
    with db.memoire_requete():
        with db.pour_compte(1):
            un = compteur()
            with db.partages():
                assert compteur() != un
        with db.pour_compte(2):
            assert compteur() != un
        with db.pour_compte(1, tout_voir=True):
            assert compteur() != un
        with db.sans_compte():
            assert compteur() != un
        with db.pour_compte(1):
            assert compteur() == un


def test_memoire_rend_des_copies_et_vieillit(compteur, monkeypatch):
    with db.memoire_requete():
        compteur()[0]["n"] = "changé par une page"
        assert compteur() == [{"n": 1}]
        assert compteur([1]) == [{"n": 2}] and compteur([1]) == [{"n": 3}]   # argument en liste : lu à chaque fois
        monkeypatch.setattr(db, "MEMOIRE_MAX", -1)
        assert compteur() == [{"n": 4}]


@pytest.mark.parametrize("requete,simple", [
    ("SELECT 1", True), ("  select 1", True), ("SET ROLE x", True), ("RESET ROLE", True),
    ("WITH a AS (SELECT 1) SELECT * FROM a", True), ("WITH a AS (DELETE FROM t RETURNING 1) SELECT * FROM a", False),
    ("INSERT INTO t VALUES (1)", False), ("update t set a = 1", False), ("DELETE FROM t", False), ("CALL f()", False),
    (db._q("UPDATE t SET {}".replace("{}", "{a} = 1"), a=db.sql.Identifier("a")), False)])
def test_ecriture_reconnue(requete, simple):
    assert db._lecture_simple(requete) is simple
