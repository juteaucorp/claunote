"""Périodes et notes Pronote sur une vraie base : séparées par compte, notes d'une période remplacées.
Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py)."""
import pytest

from claunote import db
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")

v = lambda x: {"genre": 0, "points": x}


def bloc(periode, *notes, moyenne=None):
    return {"periode": periode, "debut": "2026-09-01T00:00:00Z", "fin": "2027-01-31T00:00:00Z",
            "moyenne": v(moyenne) if moyenne else None, "moyenne_classe": v(11), "moyennes": [{"matiere": "M", "eleve": v(14)}],
            "notes": [{"id": i, "matiere": "M", "date": "2026-10-01T08:00:00Z", "valeur": v(n), "sur": v(20),
                       "moyenne_classe": v(10), "min": v(2), "max": v(19), "coefficient": 1, "commentaire": "",
                       "bonus": i == "b"} for i, n in notes]}


def test_periodes_et_notes_par_compte(base):
    invite = db.creer_compte("camille", "h", "invite", ["agenda"])
    with db.pour_compte(1):
        db.enregistrer_periodes([{"nom": "Semestre 1", "debut": "2026-09-01T00:00:00Z", "fin": "2027-01-31T00:00:00Z"},
                                 {"nom": "Semestre 2", "debut": "2027-02-01T00:00:00Z", "fin": "2027-07-01T00:00:00Z"}])
        db.enregistrer_periode_notes(bloc("Semestre 1", ("a", 12), ("b", 18), moyenne=13.4))
        # Nouvelle lecture : les ids Pronote ont changé, les anciennes notes de la période sont remplacées
        db.enregistrer_periode_notes(bloc("Semestre 1", ("x", 12), ("y", 18), ("z", 9), moyenne=13))
        db.enregistrer_periodes([{"nom": "Semestre 1", "debut": None, "fin": None}])   # ne perd pas les moyennes
    with db.pour_compte(invite):
        db.enregistrer_periode_notes(bloc("Semestre 1", ("a", 5)))
        d = db.resultats_donnees()
        assert [p["nom"] for p in d["periodes"]] == ["Semestre 1"] and len(d["notes"]) == 1
    with db.pour_compte(1):
        d = db.resultats_donnees()
        ps = {p["nom"]: p for p in d["periodes"]}
        assert ps["Semestre 1"]["moyenne"] == v(13) and ps["Semestre 1"]["lu_le"] and ps["Semestre 2"]["lu_le"] is None
        assert ps["Semestre 1"]["moyennes"][0]["matiere"] == "M"
        assert sorted(n["valeur"]["points"] for n in d["notes"]) == [9, 12, 18]
        assert d["notes"][0]["note_max"] == v(19)
        assert [p["nom"] for p in db.periodes_notes()] == ["Semestre 1", "Semestre 2"]
