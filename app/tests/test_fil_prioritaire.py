"""File de travaux à priorités (A4) : ce que quelqu'un attend devant l'écran (oraux, fiches, quiz, campagnes,
référentiels) passe par un fil à part du worker, réveillé par le site (LISTEN/NOTIFY), jamais derrière les analyses."""
import threading
import time

import pytest

from claunote import db, worker
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)


@pytest.fixture
def sans_arret():
    worker.ARRET.clear()
    yield
    worker.ARRET.clear()


def test_tour_prioritaire_prend_les_demandes_dans_l_ordre(monkeypatch, sans_arret):
    faits = []
    monkeypatch.setattr(worker.db, "arreter_travaux_comptes_inactifs", lambda: faits.append("inactifs"))
    monkeypatch.setattr(worker, "corriger_oraux", lambda: faits.append("oraux"))
    monkeypatch.setattr(worker, "revisions_en_attente", lambda kd: faits.append("revisions"))
    monkeypatch.setattr(worker, "referentiels_en_attente", lambda: faits.append("referentiels"))
    monkeypatch.setattr(worker.CLAUDE, "disponible", lambda: True)
    worker.tour_prioritaire(None)
    assert faits == ["inactifs", "oraux", "revisions", "referentiels"]
    faits.clear()
    monkeypatch.setattr(worker.CLAUDE, "disponible", lambda: False)   # Claude en pause : rien ne part
    worker.tour_prioritaire(None)
    assert faits == ["inactifs"]


def test_le_tour_de_fond_ne_prend_plus_les_demandes(monkeypatch, sans_arret):
    """Un seul fil lit ces files : jamais deux fois la même fiche, et le tour de fond n'est plus retardé par elles."""
    appels = []
    for nom in ("corriger_oraux", "revisions_en_attente", "referentiels_en_attente"):
        monkeypatch.setattr(worker, nom, lambda *a, nom=nom: appels.append(nom))
    monkeypatch.setattr(worker, "etiqueter_en_attente", lambda: None)
    monkeypatch.setattr(worker, "surveiller_disque", lambda: None)
    monkeypatch.setattr(worker.db, "arreter_travaux_comptes_inactifs", lambda: 0)
    monkeypatch.setattr(worker, "reclasser_en_attente", lambda: None)
    monkeypatch.setattr(worker, "indexer_si_calme", lambda: None)
    monkeypatch.setattr(worker.CLAUDE, "disponible", lambda: True)
    monkeypatch.setattr(worker.KDRIVE, "disponible", lambda: False)   # le tour s'arrête après les étapes sans kDrive
    worker.tour(None, 0.0)
    assert appels == []


def test_activite_du_fil_prioritaire_a_part(sans_arret):
    """La page État montre ce que fait chaque fil : la fiche en cours ne remplace pas l'analyse en cours."""
    worker.ETAT["activite"] = "Analyse de scan.pdf"

    def dans_le_fil():
        worker._FIL.set(worker.FIL_PRIORITAIRE)
        worker.activite("Fiche « VLAN »")

    t = threading.Thread(target=dans_le_fil)
    t.start()
    t.join()
    assert worker.ETAT["prioritaire"] == "Fiche « VLAN »" and worker.ETAT["activite"] == "Analyse de scan.pdf"
    worker.ETAT["prioritaire"] = worker.ETAT["activite"] = None


def test_sans_ecoute_l_arret_reveille(sans_arret):
    worker.ARRET.set()
    debut = time.monotonic()
    assert worker.attendre_demande(None, 30) is None
    assert time.monotonic() - debut < 1


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_le_site_reveille_le_fil_tout_de_suite(base, sans_arret):
    ecoute = worker.ecouter_demandes()
    assert ecoute is not None
    try:
        debut = time.monotonic()
        threading.Timer(0.3, lambda: db.demander_scan(prioritaire=True)).start()
        assert worker.attendre_demande(ecoute, 30) is ecoute
        assert time.monotonic() - debut < 5   # pas la relecture d'une minute
        assert db.etat_valeur("scan") is None  # pas de tour de fond pour rien
        debut = time.monotonic()
        assert worker.attendre_demande(ecoute, 0.5) is ecoute   # rien de demandé : la fin du délai
        assert time.monotonic() - debut >= 0.4
    finally:
        ecoute.close()


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_file_d_attente_compte_les_demandes(base):
    with db.connect() as c:
        c.execute("INSERT INTO revisions (genre, sujet, doc_ids, statut, oral) "
                  "VALUES ('oral', 'OSPF', '{}', 'pret', '{\"statut\": \"a_corriger\"}')")
        c.execute("INSERT INTO revisions (genre, sujet, doc_ids) VALUES ('fiche', 'VLAN', '{}')")
    f = db.file_attente()
    assert f["oraux"] == 1 and f["revisions"] == 1 and f["referentiels"] == 0


def test_le_fil_survit_a_une_coupure_de_la_base(monkeypatch, sans_arret):
    tours = []

    def tour(kd):
        tours.append(1)
        if len(tours) == 1:
            raise RuntimeError("base coupée")
        worker.ARRET.set()
    monkeypatch.setattr(worker, "tour_prioritaire", tour)
    monkeypatch.setattr(worker, "ecouter_demandes", lambda: None)
    monkeypatch.setattr(worker, "attendre_demande", lambda e: None)
    monkeypatch.setattr(worker.erreurs, "noter", lambda *a, **k: None)
    worker.fil_prioritaire(None)
    assert len(tours) == 2
