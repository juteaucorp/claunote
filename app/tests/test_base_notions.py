"""Carte des notions sur une vraie base (pgvector) : cours moyens, voisins, ses cours seulement."""
import pytest

from claunote import db, modele_sens, notions
from tests.test_base_comptes import URL, base  # noqa: F401

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _cours(kid: int, niveau: str, matiere: str, titre: str, vecteur: list[float], compte: int | None = None) -> int:
    with db.pour_compte(compte):
        i = db.creer(kid, titre + ".pdf")
        db.maj(i, statut="classe", niveau=niveau, matiere=matiere, type="Cours", titre=titre)
        with db.connect() as c:
            c.execute("INSERT INTO passages (document_id, rang, texte, vecteur, sens_par) VALUES (%s, 0, %s, %s::vector, %s)",
                      (i, titre, "[" + ",".join(map(str, vecteur)) + "]", modele_sens.SIGNATURE))
    return i


def test_carte_notions_relie_les_cours_proches(base):
    with db.connect() as c:
        if not c.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone():
            pytest.skip("pgvector absent")
    v = lambda *x: list(x) + [0.0] * (768 - len(x))  # noqa: E731
    base2 = _cours(1, "Seconde", "Maths", "Base 2", v(1, 0.1))
    reseau = _cours(2, "BTS2", "Réseaux", "Sous-réseaux", v(1, 0.2))
    conte = _cours(3, "6e", "Français", "Le conte", v(0, 0, 1))
    invite = db.creer_compte("camille", "h", "invite", ["bibliotheque"])
    _cours(4, "BTS2", "Réseaux", "Pas à moi", v(1, 0.15), compte=invite)
    with db.pour_compte(1):
        noeuds, liens = db.carte_notions(voisins=1)
        sig = db.signature_carte_notions()
    assert {n["id"] for n in noeuds} == {base2, reseau, conte}
    proches = {(l["de"], l["vers"]) for l in liens}
    assert (base2, reseau) in proches and (reseau, base2) in proches
    assert next(l["sim"] for l in liens if l["de"] == base2) > 0.95
    assert sig == f"3:{sig.split(':')[1]}"


def test_carte_refaite_quand_un_cours_change_de_titre_ou_de_matiere(base):
    if not db.vecteurs_possibles():
        pytest.skip("pgvector absent")
    i = _cours(1, "BTS2", "Réseaux", "OSPF", [1.0] + [0.0] * 767)
    with db.pour_compte(1):
        assert notions.carte()["noeuds"][0]["matiere"] == "Réseaux"
        db.maj(i, matiere="Maths", titre="Graphes")
        n = notions.carte()["noeuds"][0]
    assert (n["matiere"], n["titre"]) == ("Maths", "Graphes")
