"""« Mes derniers dépôts » de bout en bout : déposé sur le site, puis traité par le code du worker (stockage sur la VM,
seule la lecture par l'IA est remplacée). Les états montrés viennent de ce que le worker écrit vraiment."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from claunote import db, depots, importation, sensible, worker
from claunote.agent import Analyse, ErreurAgent, LimiteAtteinte
from claunote.stockage_local import Local
from tests.demo import graine, parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
H = {"origin": "http://localhost"}


@pytest.fixture
def kd(demo, monkeypatch, tmp_path):  # noqa: F811
    from claunote import main, notifications
    kd = Local.from_env()
    etudes, inbox = kd.racines()
    for module in (worker, main):
        monkeypatch.setattr(module, "INBOX_ID", inbox)
    monkeypatch.setattr(worker, "ETUDES_ID", etudes)
    monkeypatch.setattr(worker, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(worker, "STABLE", 0)
    worker._vus.clear()
    monkeypatch.setattr(sensible, "examiner", lambda *a, **k: None)
    monkeypatch.setattr(worker.decoupage, "a_decouper", lambda chemin: False)
    monkeypatch.setattr(notifications, "document_personnel", lambda *a, **k: None)
    monkeypatch.setattr(worker, "analyser", lambda *a, **k: Analyse("Texte du cours", "Les VLAN", "BTS2", "Réseaux", "TP", confiance=0.9,
                                                                     modele="sonnet"))
    with db.connect() as c:   # l'inbox de la démonstration : déjà vue
        c.execute("INSERT INTO import_fichiers (kdrive_id, lot, chemin, nom, categorie, decision, compte_id) SELECT kdrive_id, '', nom, nom, "
                  "'document', 'fait', compte_id FROM documents ON CONFLICT DO NOTHING")
    return kd


def deposer(ident, *noms, contenu=graine.PDF):
    with parcours.client(ident) as c:
        r = c.post("/deposer?paquet=1", files=[("fichiers", (n, contenu + n.encode(), "application/pdf")) for n in noms], headers=H)
        assert r.status_code == 200, r.text
        return r.json()


def inbox(kd):
    return [i for i in worker.parcourir(kd, worker.INBOX_ID, []) if not re.match(r"scan-\d+|a-trier", i["name"])]


def trier(kd):
    worker.trier_inbox(kd, inbox(kd))   # vu une première fois, puis stable
    worker.trier_inbox(kd, inbox(kd))


def lire(kd):
    for item in worker.a_traiter(kd, inbox(kd)):
        if not re.match(r"scan-\d+", item["name"]):
            worker.traiter(kd, {**item, "local": False})


def vu(ident):
    with db.pour_compte(db.compte_par_identifiant(ident)["id"]):
        return [(d["nom"], d["etat"], d["texte"]) for d in depots.recents()[0]]


def test_meme_nom_deux_comptes_en_meme_temps(kd):
    with ThreadPoolExecutor(2) as fils:
        list(fils.map(lambda k: deposer(k, "tp.pdf"), ("admin", "camille")))
    assert vu("admin") == vu("camille") == [("tp.pdf", "attente", "en attente d'analyse")]
    trier(kd)
    lire(kd)
    for ident in ("admin", "camille"):
        assert vu(ident) == [("tp.pdf", "range", "Réseaux · TP · BTS2")]
    with db.connect() as c:
        docs = c.execute("SELECT compte_id FROM documents WHERE titre = 'Les VLAN' ORDER BY compte_id").fetchall()
    assert [d["compte_id"] for d in docs] == [1, db.compte_par_identifiant("camille")["id"]]


def test_document_en_erreur_supprime_ne_revient_pas_en_attente(kd, monkeypatch):
    def echec(*a, **k):
        raise ErreurAgent("illisible")
    monkeypatch.setattr(worker, "analyser", echec)
    deposer("admin", "flou.pdf")
    trier(kd)
    lire(kd)
    assert vu("admin") == [("flou.pdf", "erreur", "lecture impossible")]
    with db.connect() as c:
        doc = c.execute("SELECT id FROM documents WHERE nom = 'flou.pdf'").fetchone()["id"]
    with parcours.client("admin") as c:
        assert c.post(f"/doc/{doc}/supprimer", headers=H).status_code == 303
    assert vu("admin") == []
    worker.vider_corbeille(kd)   # le fichier est parti : il n'attend plus rien
    assert vu("admin") == []


def test_pages_reunies_puis_document_supprime(kd, monkeypatch):
    deposer("admin", "p1.pdf", "p2.pdf")
    trier(kd)
    with db.connect() as c:
        c.execute("UPDATE import_fichiers SET sur = true WHERE decision = 'page'")
    assert vu("admin") == [("p2.pdf", "attente", "pages à réunir en un PDF…")]
    monkeypatch.setattr(importation, "fusionner_pdf", lambda chemins: graine.PDF)
    assert worker.executer_choix(kd)
    assert [v[1:] for v in vu("admin")] == [("attente", "en attente d'analyse")]
    lire(kd)
    assert [v[1:] for v in vu("admin")] == [("range", "Réseaux · TP · BTS2")]
    with db.connect() as c:
        doc = c.execute("SELECT id FROM documents WHERE titre = 'Les VLAN'").fetchone()["id"]
    with parcours.client("admin") as c:
        c.post(f"/doc/{doc}/supprimer", headers=H)
    worker.vider_corbeille(kd)
    assert vu("admin") == []


def test_pages_reunies_peut_etre_personnelles(kd, monkeypatch):
    """Le PDF réuni attend un avis : ses pages le disent, au lieu d'« en attente d'analyse »."""
    deposer("admin", "p1.pdf", "p2.pdf")
    trier(kd)
    with db.connect() as c:
        c.execute("UPDATE import_fichiers SET sur = true WHERE decision = 'page'")
    monkeypatch.setattr(importation, "fusionner_pdf", lambda chemins: graine.PDF)
    worker.executer_choix(kd)
    monkeypatch.setattr(sensible, "examiner", lambda *a, **k: sensible.Verdict("doute", "identite", ["carte"]))
    lire(kd)
    assert [v[1:] for v in vu("admin")] == [("avis", "peut-être personnel, à confirmer")]


def test_personnel_sur_doute_supprime_ou_analyse(kd, monkeypatch):
    deposer("admin", "carte.pdf")
    trier(kd)
    monkeypatch.setattr(sensible, "examiner", lambda *a, **k: sensible.Verdict("sur", "identite", ["carte"]))
    lire(kd)
    assert vu("admin") == [("carte.pdf", "fini", "document personnel, mis à la corbeille sans être lu")]
    deposer("admin", "a.pdf", "b.pdf")
    trier(kd)
    monkeypatch.setattr(sensible, "examiner", lambda *a, **k: sensible.Verdict("doute", "identite", ["carte"]))
    lire(kd)
    assert {v[2] for v in vu("admin")[:2]} == {"peut-être personnel, à confirmer"}
    ids = {s["nom"]: s["id"] for s in db.sensibles("doute")}
    with parcours.client("admin") as c:
        c.post("/import/personnels", data={"ids": ids["a.pdf"], "action": "supprimer"}, headers=H)
        c.post("/import/personnels", data={"ids": ids["b.pdf"], "action": "analyser"}, headers=H)
    assert dict((v[0], v[2]) for v in vu("admin")[:2]) == {"a.pdf": "en cours de suppression", "b.pdf": "en attente d'analyse"}
    worker.executer_choix(kd)
    lire(kd)
    assert dict((v[0], v[1]) for v in vu("admin")) == {"b.pdf": "range", "carte.pdf": "fini"}


def test_limite_de_claude_puis_suspendu(kd, monkeypatch):
    """Claude s'arrête au milieu : le document attend, il n'est pas « en lecture » pendant des heures."""
    def limite(*a, **k):
        raise LimiteAtteinte("limite")
    monkeypatch.setattr(worker, "analyser", limite)
    deposer("admin", "long.pdf")
    trier(kd)
    with pytest.raises(LimiteAtteinte):
        lire(kd)
    db.etat_ecrire("service", json.dumps({"claude": {"etat": "limite"}}))   # publié par le worker (publier)
    kid = next(i["id"] for i in inbox(kd))
    assert "lecture en cours" not in vu("admin")[0][2]
    db.file_choisir([kid], "suspendre")
    assert vu("admin") == [("long.pdf", "attente", "analyse mise en attente")]
