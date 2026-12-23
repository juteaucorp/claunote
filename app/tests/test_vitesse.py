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


def test_style_garde_seulement_a_l_adresse_de_sa_version(client):
    """Une page ouverte avant une mise à jour demande sa version d'avant et reçoit la nouvelle : gardée un an à cette
    adresse (navigateur, Cloudflare), elle serait ressortie au retour arrière de la mise à jour."""
    for chemin in ("style-claunote.css", "site.js", "vendor/idiomorph.min.js"):
        bonne = main._version_statique(chemin)
        assert "immutable" in client.get(f"/static/{chemin}?v={bonne}").headers["cache-control"]
        assert client.get(f"/static/{chemin}?v=0123456789").headers["cache-control"] == "no-store"
        assert client.get(f"/static/{chemin}").headers["cache-control"] == "public, max-age=3600"
    # Mille écritures du même fichier ne remplissent pas la mémoire des versions
    avant = len(main._VERSIONS_STATIQUES)
    for autre in ("./site.js", "vendor//idiomorph.min.js", "vendor/../site.js", "site.js/"):
        assert main._version_statique(autre) is None
    assert len(main._VERSIONS_STATIQUES) == avant
    # Un refus (pays, adresse bannie) ou une absence n'est jamais gardé à la place du style
    assert client.get("/static/style-inconnu.css?v=1").headers["cache-control"] == "no-store"
    refus = client.get("/static/style-claunote.css?v=1", headers={"cf-connecting-ip": "203.0.113.9", "cf-ipcountry": "RU"})
    assert refus.status_code == 403 and refus.headers["cache-control"] == "no-store"
    # Un fichier relu et inchangé (304) reste gardé
    un = client.get("/static/site.js")
    assert "no-store" not in client.get("/static/site.js", headers={"if-none-match": un.headers["etag"]}).headers.get("cache-control", "")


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


# --- Étages de contrôle des requêtes ----------------------------------------------------------------------------

def test_etages_de_controle_dans_l_ordre():
    """Du plus près de la page au plus à l'extérieur ; un seul middleware les appelle tous, sous la compression."""
    assert [f.__name__ for f in main.ETAGES] == [
        "profiler_page", "exiger_connexion", "appareil_approuve", "garde_internet", "anti_csrf", "borne_corps_public",
        "en_tetes_securite", "message_apres_action", "chronometrer"]
    assert len(main.app.user_middleware) == 2 and main.app.user_middleware[0].cls.__name__ == "GZipMiddleware"


# --- Rendus gardés (rendus.py) -------------------------------------------------------------------------------------

def test_garde_bornee_et_par_contenu_exact():
    from claunote import rendus
    faits = []

    @rendus.garde(10_000)
    def majuscules(t):
        faits.append(t)
        return t.upper()
    assert majuscules("a") == majuscules("a") == "A" and faits == ["a"]
    assert majuscules("a ") == "A " and faits == ["a", "a "]   # un caractère de plus : un autre rendu
    for i in range(200):
        majuscules(f"texte {i}")
    assert majuscules.garde.octets <= 10_000 and len(majuscules.garde._d) < 200
    majuscules("a")
    assert faits[-1] == "a"   # chassé par les suivants : refait
    majuscules("x" * 5000)
    majuscules("x" * 5000)
    assert faits[-2:] == ["x" * 5000] * 2   # trop gros pour la place : jamais gardé


def test_pdf_garde_par_contenu(monkeypatch):
    from claunote import pdf
    n = {"id": 1, "compte_id": 1, "titre": "VLAN", "contenu": "Un **VLAN**", "matiere": "Réseaux", "niveau": "BTS2"}
    un = pdf.note_pdf(n)
    faits = []
    import weasyprint
    vrai = weasyprint.HTML.write_pdf
    monkeypatch.setattr(weasyprint.HTML, "write_pdf", lambda self, *a, **k: faits.append(1) or vrai(self, *a, **k))
    assert pdf.note_pdf(dict(n)) == un and not faits
    # Le même texte chez un autre compte donne le même PDF ; une virgule de plus en donne un autre, tout de suite
    autre = pdf.note_pdf({**n, "contenu": "Un **VLAN**,"})
    assert autre != un and len(faits) == 1
    assert pdf.note_pdf({**n, "titre": "VLAN 2"}) not in (un, autre) and len(faits) == 2


def test_pdf_verifie_les_droits_avant(client, monkeypatch):
    """Le PDF gardé ne court-circuite pas la page : l'élément est relu (et refusé) à chaque demande."""
    note = {"id": 7, "compte_id": 1, "titre": "Secret", "contenu": "abc", "matiere": None, "niveau": None, "public": False,
            "document_id": None, "archive_le": None, "genre": "note"}
    monkeypatch.setattr(db, "note", lambda i: dict(note) if i == 7 else None)
    assert client.get("/notes/7/pdf").status_code == 200
    monkeypatch.setattr(db, "note", lambda i: None)   # supprimée, ou plus à lui
    monkeypatch.setattr(db, "note_partagee", lambda i: None)
    assert client.get("/notes/7/pdf").status_code == 404


def test_paquet_anki_refait_si_une_carte_change(monkeypatch):
    from claunote import anki
    faits = []
    vrai = anki.exporter
    monkeypatch.setattr(anki, "exporter", lambda d: faits.append(1) or vrai(d))
    c = {"id": 1, "recto": "VLAN ?", "verso": "Réseau virtuel", "source": "D1"}
    un = anki.fichier([(3, "Réseaux", [c], {"D1": "Cours"})])
    assert anki.fichier([(3, "Réseaux", [dict(c)], {"D1": "Cours"})]) is un and len(faits) == 1
    for change in ([(3, "Réseaux", [{**c, "verso": "Autre"}], {"D1": "Cours"})], [(3, "Réseaux", [c], {"D1": "Cours 2"})],
                   [(3, "Réseaux 2", [c], {"D1": "Cours"})], [(3, "Réseaux", [{**c, "id": 2}], {"D1": "Cours"})]):
        avant = len(faits)
        anki.fichier(change)
        assert len(faits) == avant + 1


def test_delais_des_cartes_jamais_vues_calcules_une_fois():
    import datetime as dt

    from claunote import revision
    le = dt.datetime(2026, 12, 22, 10, tzinfo=dt.timezone.utc)
    neuves = [{"id": i, "fsrs": None, "repetitions": 0, "vue_le": None} for i in (1, 2)]
    vue = {"id": 3, **revision.repetition(neuves[0], 5, le - dt.timedelta(days=20), hasard=False)}
    commun = {}
    for k in [*neuves, vue, neuves[0]]:
        assert revision.delais(k, le, commun) == {n: revision.delai(k, n, le) for n in revision.NOTES}
    assert revision.delais(vue, le, commun) != commun


def test_visite_des_actualites_pas_reecrite_a_chaque_page(monkeypatch):
    from claunote import actualites
    etat, ecrits = {}, []
    monkeypatch.setattr(db, "etat_valeur", etat.get)
    monkeypatch.setattr(db, "etat_ecrire", lambda c, v: (ecrits.append(v), etat.__setitem__(c, v)))
    t = 1_790_000_000.0
    assert actualites.visite(maintenant=t) is None and len(ecrits) == 1
    assert actualites.visite(maintenant=t + 10) is None and len(ecrits) == 1   # même visite, rien à noter
    assert actualites.visite(maintenant=t + 60) is None and len(ecrits) == 2
    suite = t + 60 + actualites.VISITE_PAUSE + 1
    assert actualites.visite(maintenant=suite).timestamp() == t + 60 and len(ecrits) == 3   # nouvelle visite
    assert actualites.visite(maintenant=suite + 5).timestamp() == t + 60 and len(ecrits) == 3


def test_attributs_des_modeles_comme_jinja():
    """Le raccourci pour les lignes de la base rend exactement ce que Jinja rendait."""
    from claunote.main import _attribut_jinja, templates
    from jinja2 import Undefined
    lu = templates.env.getattr
    ligne = {"titre": "VLAN", "items": 3, "vide": None}
    assert lu(ligne, "titre") == "VLAN" and lu(ligne, "vide") is None
    assert lu(ligne, "items") == _attribut_jinja(ligne, "items") != 3   # la méthode gagne, comme avant
    assert isinstance(lu(ligne, "absent"), Undefined) and lu("abc", "upper")() == "ABC"
    rendu = templates.env.from_string("{{ a.titre }}{{ a.absent }}{% for k, v in a.items() %}{{ k }}{% endfor %}")
    assert rendu.render(a={"titre": "x", "b": 1}) == "xtitreb"
