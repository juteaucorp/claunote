"""Audit des bugs après #166-#178 : programme de campagne qui plante en boucle, préchargement d'Actualités qui
marquait les alertes urgentes comme vues."""
import os
import re
from pathlib import Path

import pytest

from claunote import db
from tests.test_worker import FauxKD, worker  # noqa: F401  (fixture)

TEMPLATES = Path(__file__).resolve().parent.parent / "claunote" / "templates"


def test_campagne_qui_plante_ne_bloque_plus_les_revisions(worker, monkeypatch, faux_comptes):  # noqa: F811
    essais, vus = {"n": 0}, []
    monkeypatch.setattr(worker.db, "campagnes_en_attente", lambda: [{"id": 3, "titre": "BTS blanc", "compte_id": 1}])
    monkeypatch.setattr(worker.db, "revisions_en_attente", lambda: [{"id": 5, "genre": "fiche", "sujet": "VLAN",
                                                                     "compte_id": 1}])

    def plante(campagne):
        raise KeyError("doc_ids")

    def compter(table, i):
        assert (table, i) == ("campagnes", 3)
        essais["n"] += 1
        return essais["n"]

    monkeypatch.setattr(worker, "traiter_campagne", plante)
    monkeypatch.setattr(worker.db, "compter_essai", compter)
    monkeypatch.setattr(worker.db, "maj_campagne", lambda i, statut, programme=None, erreur=None:
                        vus.append((i, statut, erreur)))
    monkeypatch.setattr(worker, "traiter_revision", lambda kd, rev: vus.append(("revision", rev["id"])))
    for _ in range(worker.ESSAIS_MAX):
        worker.revisions_en_attente(FauxKD({}))
    # Les révisions passent à chaque tour ; la campagne passe en erreur au bout de ESSAIS_MAX plantages
    assert vus.count(("revision", 5)) == worker.ESSAIS_MAX
    erreurs = [v for v in vus if v[0] == 3]
    assert len(erreurs) == 1 and erreurs[0][1] == "erreur" and "KeyError" in erreurs[0][2]


def test_campagne_garde_les_pannes_de_claude_pour_le_worker(worker, monkeypatch, faux_comptes):  # noqa: F811
    monkeypatch.setattr(worker.db, "campagnes_en_attente", lambda: [{"id": 3, "titre": "BTS blanc", "compte_id": 1}])

    def limite(campagne):
        raise worker.LimiteAtteinte("limite")

    monkeypatch.setattr(worker, "traiter_campagne", limite)
    monkeypatch.setattr(worker.db, "compter_essai", lambda *a: pytest.fail("une limite n'est pas un plantage"))
    with pytest.raises(worker.LimiteAtteinte):
        worker.revisions_en_attente(FauxKD({}))


def test_actualites_jamais_prechargee():
    tpl = (TEMPLATES / "base.html").read_text()
    bloc = tpl[tpl.index("const precharger"):tpl.index("sw.postMessage({ precharger")]
    assert re.search(r'a\.pathname === "/actualites"\) return', bloc)


URL = os.environ.get("CLAUNOTE_TEST_DB")


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_base_essais_d_une_campagne(monkeypatch):
    import datetime as dt
    monkeypatch.undo()
    monkeypatch.setenv("DATABASE_URL", URL)
    db.fermer()
    db._pool = None
    db._etat_connexion.clear()
    with db.connect() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db._etat["le"] = 0
    db.init()
    try:
        with db.connect() as c:
            k = c.execute("INSERT INTO campagnes (titre, debut, fin) VALUES ('t', %s, %s) RETURNING id",
                          (dt.date.today(), dt.date.today())).fetchone()["id"]
        assert db.compter_essai("campagnes", k) == 1 and db.compter_essai("campagnes", k) == 2
        db.relancer_campagne(k)   # relancée à la main : ses essais repartent de zéro
        assert db.compter_essai("campagnes", k) == 1
        assert [x["id"] for x in db.campagnes_en_attente()] == [k]
    finally:
        db.fermer()
        db._pool = None
