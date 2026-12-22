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


def periode(nom, debut, fin):
    return {"nom": nom, "debut": f"{debut}T00:00:00Z", "fin": f"{fin}T00:00:00Z"}


def lue(p, points):
    """La période `p` lue sur Pronote : une note et des moyennes officielles à `points`."""
    return {"periode": p["nom"], "debut": p["debut"], "fin": p["fin"], "moyenne": v(points), "moyenne_classe": v(10),
            "moyennes": [{"matiere": "M", "eleve": v(points), "sur": v(20)}],
            "notes": [{"id": p["nom"], "matiere": "M", "date": p["debut"], "valeur": v(points), "sur": v(20),
                       "moyenne_classe": None, "coefficient": 1, "commentaire": ""}]}


@pytest.mark.parametrize("avant", [
    [periode("Semestre 1", "2025-09-01", "2026-01-31"), periode("Semestre 2", "2026-02-01", "2026-07-01")],
    [periode(f"Trimestre {i}", d, f) for i, d, f in ((1, "2025-09-01", "2025-11-30"), (2, "2025-12-01", "2026-02-28"),
                                                     (3, "2026-03-01", "2026-07-01"))]], ids=["semestres", "trimestres"])
def test_nouvelle_annee_scolaire(base, avant):
    """À la rentrée, les moyennes de l'an dernier ne passent plus pour celles de cette année."""
    import datetime as dt

    from claunote import pronote, resultats
    annee = periode("Année continue", "2025-09-01", "2026-07-01")
    s1, s2 = periode("Semestre 1", "2026-09-01", "2027-01-31"), periode("Semestre 2", "2027-02-01", "2027-07-01")
    nouvelle = [periode("Année continue", "2026-09-01", "2027-07-01"), s1, s2]
    with db.pour_compte(1):
        for p in avant:
            pronote.ranger_notes({**lue(p, 8), "periodes": [annee, *avant]})
        pronote.ranger_notes({**lue(annee, 8), "notes": [], "periodes": [annee, *avant]})
        for _ in range(2):   # rejouée à chaque synchro
            pronote.ranger_notes({**lue(s1, 16), "periodes": nouvelle})
        d, connues = db.resultats_donnees(), db.periodes_notes()
        with db.connect() as c:
            en_base = {r["nom"] for r in c.execute("SELECT nom FROM pronote_periodes")}
    maintenant = dt.datetime(2026, 12, 10, tzinfo=pronote.PARIS)
    r, an = resultats.calculer(d, None, maintenant), resultats.calculer(d, "annee", maintenant)
    assert [o["nom"] for o in r["onglets"]] == ["Semestre 1", "Semestre 2", "Année"] and r["cle"] == "Semestre 1"
    assert r["moyenne"] == 16 and an["moyenne"] == 16 and not an["officielle"]
    assert [p["nom"] for p in connues] == ["Année continue", "Semestre 1", "Semestre 2"]
    assert en_base >= {p["nom"] for p in avant}   # rien d'effacé : seulement caché


def test_semestre_decale_garde_ses_notes(base):
    s1 = periode("Semestre 1", "2026-09-01", "2027-01-31")
    with db.pour_compte(1):
        db.enregistrer_periodes([s1])
        db.enregistrer_periode_notes(lue(s1, 14))
        db.enregistrer_periodes([periode("Semestre 1", "2026-10-15", "2027-02-28")])
        d = db.resultats_donnees()
    assert d["periodes"][0]["moyenne"] == v(14) and len(d["notes"]) == 1


def test_ramenee_sur_20_gardee_avec_le_bareme(base):  # noqa: F811
    """Un vieux service Pronote ne la donne pas : on garde « pas su », sans la dire fausse."""
    b = bloc("Semestre 1", ("a", 12), ("c", 18), ("d", 9), moyenne=13)
    b["notes"][0]["ramenee"], b["notes"][1]["ramenee"] = True, False
    with db.pour_compte(1):
        db.enregistrer_periode_notes(b)
        assert sorted((n["valeur"]["points"], n["sur"].get("ramenee")) for n in db.resultats_donnees()["notes"]) == [
            (9, None), (12, True), (18, False)]
