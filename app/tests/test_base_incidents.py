"""Incidents sur une vraie base PostgreSQL : un incident ouvert par service, articles rattachés depuis le fil de
chaque compte, suivi par compte, tables illisibles au nom d'un compte."""
import datetime as dt
import threading

import pytest

from claunote import comptes, db, incidents
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _article(c, flux_id, cle, titre, evenement, score=0.9, heures=1, alerte=False):
    return c.execute(
        "INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, sujets, tri, annonce, alerte, score, evenement) "
        "VALUES (%s, %s, 'https://ex.fr/' || %s, %s, '', now() - make_interval(hours => %s), '{1}', 'ia', true, %s, %s, %s) "
        "RETURNING id", (flux_id, cle, cle, titre, heures, alerte, score, evenement)).fetchone()["id"]


def test_pannes_du_fil_rattachees_a_un_seul_incident(base):  # noqa: F811
    incidents._RATTACHES.clear()
    flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    with db.connect() as c:
        _article(c, flux_id, "m1", "Panne Microsoft 365 : Outlook perturbé", "panne-microsoft-365", heures=3)
        _article(c, flux_id, "m2", "Microsoft 365 : erreurs 503 atténuées", "microsoft-365-503")
        _article(c, flux_id, "f1", "Fuite de données chez Free", "fuite-free")
        _article(c, flux_id, "o1", "OVH en panne", "panne-ovh", score=0.3)   # pas assez important : pas d'incident
    assert incidents.detecter() == 1
    assert incidents.detecter() == 0   # déjà rattachés : rien à refaire
    (inc,) = db.incidents_ouverts()
    assert inc["service"] == "microsoft-365" and sorted(inc["articles"]) == ["m1", "m2"]
    assert inc["debut"] < inc["dernier_article"]
    assert set(db.incidents_des_cles(["m1", "f1"])) == {"m1"}
    assert [a["cle"] for a in db.articles_des_cles(["m1", "m2"])] == ["m2", "m1"]
    # Un autre compte qui suit la même panne : même incident, ses articles à lui
    autre = db.creer_compte("camille", "h", "invite", ["actualites"])
    with comptes.pour(autre):
        flux2 = db.flux_ajouter("https://autre.fr/feed", "Autre", "autre.fr")
        with db.connect() as c:
            _article(c, flux2, "m3", "Microsoft 365 en panne", "panne-microsoft-365")
        incidents.detecter()
        assert [a["cle"] for a in db.articles_des_cles(["m1", "m3"])] == ["m3"]   # jamais les articles de l'admin
    assert sorted(db.incident(inc["id"])["articles"]) == ["m1", "m2", "m3"]
    # Au nom d'un compte, les tables ne se lisent pas : seulement par ces fonctions
    with db.pour_compte(autre), db.connect() as c, pytest.raises(Exception):
        c.execute("SELECT * FROM incidents").fetchall()


def test_panne_finie_pas_rouverte_apres_un_redemarrage(base):  # noqa: F811
    incidents._RATTACHES.clear()
    flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    with db.connect() as c:
        _article(c, flux_id, "m1", "Panne Microsoft 365 : Outlook perturbé", "panne-microsoft-365", heures=20)
    assert incidents.detecter() == 1
    (inc,) = db.incidents_ouverts()
    db.incident_maj(inc["id"], statut="clos", clos_le=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=8))
    incidents._RATTACHES.clear()   # mise à jour du site : le worker redémarre
    assert incidents.detecter() == 0 and not db.incidents_ouverts()
    with db.connect() as c:        # une nouvelle panne du même service s'ouvre toujours
        _article(c, flux_id, "m2", "Microsoft 365 de nouveau en panne", "panne-microsoft-365", heures=0)
    assert incidents.detecter() == 1


def test_suivre_clore_et_rouvrir(base):  # noqa: F811
    maintenant = dt.datetime.now(dt.timezone.utc)
    i, neuf = db.incident_rattacher("github", "GitHub", "g1", "panne-github", maintenant - dt.timedelta(hours=1))
    assert neuf and db.incident_rattacher("github", "GitHub", "g2", None, maintenant) == (i, False)
    db.incident_maj(i, journal=[{"le": "", "genre": "officiel", "texte": "x", "source": ""}])
    assert db.incident_suivre(i, 1) and db.incident_suivi_par(i, 1)
    assert db.incident_suiveurs(i)[0]["vu"] == 1   # ce qui était déjà dit n'est pas renvoyé
    assert [s["compte_id"] for s in db.incident_suiveurs(i)] == [1]
    db.incident_maj(i, statut="clos", clos_le=maintenant)
    # Un article en retard (publié avant la clôture) reste sur l'incident clos ; une nouvelle panne en ouvre un autre
    assert db.incident_rattacher("github", "GitHub", "g3", None, maintenant - dt.timedelta(minutes=5)) == (i, False)
    j, neuf = db.incident_rattacher("github", "GitHub", "g4", None, maintenant + dt.timedelta(minutes=5))
    assert neuf and j != i
    assert not db.incident_suivre(i, 1, False) and not db.incident_suivi_par(i, 1)


def test_article_de_bilan_apres_la_cloture(base, monkeypatch):  # noqa: F811
    """Page officielle restée à « correctif en surveillance » : la panne se clôt, et l'article de bilan publié ensuite
    ne rallume pas « En direct »."""
    maintenant = dt.datetime.now(dt.timezone.utc)
    maj = maintenant - dt.timedelta(days=2)
    lu = {"url": "https://status.ex.com", "global": {"indicateur": "major", "texte": "Partial System Outage"}, "incidents": [
        {"nom": "Service Interruption", "statut": "monitoring", "maj": maj, "debut": maj, "message": "Restored.",
         "url": "https://status.ex.com/incidents/1"}]}
    monkeypatch.setattr(incidents, "trouver_pages", lambda *a, **k: [["https://status.ex.com", "statuspage"]])
    monkeypatch.setattr(incidents, "lire_page", lambda *a: lu)
    monkeypatch.setattr(incidents, "releve_downdetector", lambda slug, c: None)
    monkeypatch.setattr(incidents.signaux, "relever", lambda *a: [])
    i, _ = db.incident_rattacher("blackboard", "Blackboard", "b1", "panne-blackboard", maj - dt.timedelta(hours=4))
    assert incidents.surveiller() == 1
    assert db.incident(i)["statut"] == "clos" and not db.incidents_ouverts()
    j, neuf = db.incident_rattacher("blackboard", "Blackboard", "b2", "panne-blackboard", maintenant + dt.timedelta(minutes=5))
    assert neuf and db.incident_clos_avant("blackboard", j)["id"] == i and db.incident_clos_avant("blackboard", i) is None
    assert incidents.surveiller() == 1
    assert db.incident(j)["statut"] == "clos" and not db.incidents_ouverts()


def test_releve_ecrit_en_base_et_previent(base, monkeypatch):  # noqa: F811
    i, _ = db.incident_rattacher("doctolib", "Doctolib", "d1", "panne-doctolib",
                                 dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1))
    db.incident_suivre(i, 1)
    monkeypatch.setattr(incidents, "trouver_pages", lambda *a, **k: [])
    monkeypatch.setattr(incidents, "releve_downdetector", lambda slug, c: None)
    monkeypatch.setattr(incidents, "lire_page", lambda *a: pytest.fail("aucune page"))
    assert incidents.surveiller() == 1
    inc = db.incident(i)
    assert inc["downdetector"] == "" and inc["pages_le"] is not None and inc["prochain_le"] > inc["releve_le"]
    assert incidents.surveiller() == 0   # pas encore son tour


def test_articles_simultanes_un_seul_incident(base):  # noqa: F811
    """Le verrou tient toute la transaction : 8 articles de la même panne au même instant, un incident, aucun perdu."""
    depart, erreurs = threading.Barrier(8), []

    def rattacher(i):
        try:
            depart.wait()
            db.incident_rattacher("ovh", "OVH", f"o{i}", None, dt.datetime.now(dt.timezone.utc))
        except Exception as e:   # noqa: BLE001 — remontée au test
            erreurs.append(e)
    for _ in range(5):   # la course ne se perd pas à chaque fois
        fils = [threading.Thread(target=rattacher, args=(i,)) for i in range(8)]
        [f.start() for f in fils]
        [f.join() for f in fils]
        with db.connect() as c:
            assert erreurs == [] and [len(r["articles"]) for r in c.execute("SELECT articles FROM incidents")] == [8]
            c.execute("DELETE FROM incidents")


def test_menage_du_worker_efface_les_vieux_incidents(base, monkeypatch):  # noqa: F811
    from claunote import worker
    vieux, _ = db.incident_rattacher("github", "GitHub", "g1", None, dt.datetime.now(dt.timezone.utc))
    recent, _ = db.incident_rattacher("ovh", "OVH", "o1", None, dt.datetime.now(dt.timezone.utc))
    with db.connect() as c:
        c.execute("UPDATE incidents SET statut = 'clos', clos_le = now() - make_interval(days => CASE WHEN id = %s THEN 100 "
                  "ELSE 10 END)", (vieux,))
    monkeypatch.setitem(worker._disque, "vu", -10**9)
    monkeypatch.setattr(worker, "nettoyer_cache", lambda: 0)
    monkeypatch.setattr(worker.kdrive_seul, "elaguer", lambda: 0)
    monkeypatch.setattr(worker.disque, "etat", lambda: None)
    worker.surveiller_disque()
    assert db.incident(vieux) is None and db.incident(recent)
