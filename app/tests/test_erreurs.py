"""Page Serveur › Erreurs (erreurs.py) : regroupement par empreinte, notification qui revient, accès admin seul."""
import psycopg
import pytest

from claunote import db, disque, erreurs
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)
from tests.test_site import anonyme, client  # noqa: F401 (fixtures)


def _plante(n: int, exc=ValueError):
    raise exc(f"commande {n} introuvable pour 'x{n}'")


def _attraper(n: int, exc=ValueError) -> BaseException:
    try:
        _plante(n, exc)
    except BaseException as e:
        return e


def test_empreinte_regroupe_les_memes_erreurs():
    a, b = _attraper(12), _attraper(98765)
    assert erreurs.empreinte(a, "worker") == erreurs.empreinte(b, "worker")      # nombres et textes cités ignorés
    assert erreurs.empreinte(a, "worker") != erreurs.empreinte(a, "site")
    assert erreurs.empreinte(a, "worker") != erreurs.empreinte(_attraper(12, KeyError), "worker")
    assert erreurs.lieu(a) == "test_erreurs.py:_plante"


def test_genre_bug_ou_panne():
    assert erreurs.genre(_attraper(1)) == "bug"
    assert erreurs.genre(_attraper(1, ConnectionResetError)) == "panne"
    assert erreurs.genre(_attraper(1, TimeoutError)) == "panne"


def test_noter_ne_leve_jamais(monkeypatch):
    monkeypatch.setattr(db, "erreur_noter", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("base en panne")))
    assert erreurs.noter(_attraper(1), "site") is None


def _notifs():
    with db.sans_compte(), db.connect() as c:
        return c.execute("SELECT titre, url FROM notifications WHERE cle LIKE 'erreur:%%' ORDER BY id").fetchall()


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_regroupe_previent_une_fois_puis_quand_elle_revient(base):  # noqa: F811
    e = erreurs.noter(_attraper(1), "worker", "étape test")
    erreurs.noter(_attraper(2), "worker", "étape test")
    assert _notifs() == []
    erreurs.noter(_attraper(3), "worker", "étape test")                   # 3 fois en 1 h : on prévient
    erreurs.noter(_attraper(4), "worker", "étape test")                   # pas une deuxième fois
    assert [n["titre"] for n in _notifs()] == ["Erreur qui revient"] and _notifs()[0]["url"] == f"/etat/erreurs#e-{e}"
    [ligne] = db.erreurs_liste("bugs")
    assert ligne["nb"] == 4 and ligne["fois_24h"] == 4 and ligne["contexte"] == "étape test" and "_plante" in ligne["pile"]
    assert db.erreurs_compter()["bugs"] == 1

    assert db.erreur_resoudre(e) == 1 and db.erreurs_liste("bugs") == [] and db.erreurs_compter()["resolues"] == 1
    erreurs.noter(_attraper(5), "worker", "étape test")                   # revenue : de nouveau là, et notifiée
    [ligne] = db.erreurs_liste("bugs")
    assert ligne["revenue"] and [n["titre"] for n in _notifs()] == ["Erreur qui revient", "Erreur revenue"]


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_pannes_exterieures_jamais_notifiees(base):  # noqa: F811
    for i in range(5):
        erreurs.noter(_attraper(i, ConnectionResetError), "worker", "relève")
    assert _notifs() == [] and len(db.erreurs_liste("pannes")) == 1 and db.erreurs_liste("bugs") == []
    assert db.erreur_resoudre(None, "panne") == 1 and db.erreurs_compter()["pannes"] == 0
    assert db.erreurs_effacer_resolues() == 1 and db.erreurs_liste("resolues") == []


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_fermee_au_role_des_comptes(base):  # noqa: F811
    erreurs.noter(_attraper(1), "site")
    with db.pour_compte(1), db.connect() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM erreurs").fetchall()


def test_page_erreurs_admin(client, monkeypatch):
    import datetime as dt
    maintenant = dt.datetime.now(dt.timezone.utc)
    ligne = {"empreinte": "abcdef0123456789", "source": "worker", "genre": "bug", "type": "KeyError",
             "message": "'matiere'", "lieu": "revision.py:creer", "contexte": "révisions", "pile": "Traceback…",
             "nb": 7, "fois_24h": 3, "premiere": maintenant, "derniere": maintenant, "compte": "admin",
             "resolue_le": None, "revenue": True}
    monkeypatch.setattr(db, "erreurs_compter", lambda: {"bugs": 1, "pannes": 0, "resolues": 2, "nouveaux": 1})
    monkeypatch.setattr(db, "erreurs_liste", lambda vue="bugs": [ligne] if vue == "bugs" else [])
    resolues = []
    monkeypatch.setattr(db, "erreur_resoudre", lambda e=None, g="bug": resolues.append((e, g)) or 1)
    page = client.get("/etat/erreurs").text
    assert "<h1>Erreurs</h1>" in page and "KeyError" in page and "revision.py:creer" in page and "revenue" in page
    assert 'id="e-abcdef0123456789"' in page and "7 fois" in page and "3 en 24 h" in page
    assert 'href="/etat/erreurs"' in client.get("/etat/ressources").text          # onglet du Serveur
    r = client.post("/etat/erreurs/resoudre", data={"empreinte": "abcdef0123456789", "vue": "bugs"},
                    follow_redirects=False)
    assert r.status_code == 303 and resolues == [("abcdef0123456789", "bug")]
    client.post("/etat/erreurs/resoudre", data={"empreinte": "", "vue": "pannes"}, follow_redirects=False)
    assert resolues[-1] == (None, "panne")
    assert "Aucune panne" in client.get("/etat/erreurs?vue=pannes").text


def test_plantage_de_page_note(client, monkeypatch):
    notees = []
    monkeypatch.setattr(erreurs, "noter", lambda e, source, contexte="", *a: notees.append((type(e).__name__, source, contexte)))
    monkeypatch.setattr(disque, "repartition", lambda **k: (_ for _ in ()).throw(ZeroDivisionError("division")))
    r = client.get("/etat/ressources")
    assert r.status_code == 500 and notees == [("ZeroDivisionError", "site", "GET /etat/ressources")]


def test_lien_exterieur_ne_marque_pas_les_erreurs_vues(client, monkeypatch):
    monkeypatch.setattr(db, "erreurs_compter", lambda: {})
    monkeypatch.setattr(db, "erreurs_liste", lambda vue="bugs": [])
    client.etat.pop("erreurs_vu", None)
    assert client.get("/etat/erreurs", headers={"sec-fetch-site": "cross-site"}).status_code == 200
    assert "erreurs_vu" not in client.etat
    client.get("/etat/erreurs", headers={"sec-fetch-site": "same-origin"})
    assert client.etat["erreurs_vu"]
