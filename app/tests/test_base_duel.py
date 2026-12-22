"""Mode duel sur une vraie base PostgreSQL (voir test_base_comptes.py) : seuls les deux joueurs voient le duel,
une seule réponse par question, statuts qui ne changent qu'une fois, rien de lisible au nom d'un compte."""
import pytest

from claunote import db
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")

QUESTIONS = [{"question": "Port SSH ?", "choix": ["21", "22"], "reponse": 1, "explication": "22/TCP"}]


def test_duel_entre_deux_comptes(base):  # noqa: F811
    camille = db.creer_compte("camille", "h", "invite", ["reviser"])
    dominique = db.creer_compte("dominique", "h", "invite", ["reviser"])
    d = db.creer_duel(1, camille, None, "Ports", QUESTIONS, 20)
    assert db.duel(d, 1)["adversaire_nom"] == "camille" and db.duel(d, camille)["createur_nom"] == "admin"
    assert db.duel(d, dominique) is None                        # pas un des deux joueurs
    assert [x["id"] for x in db.duels_du_compte(camille)] == [d] and db.duels_du_compte(dominique) == []
    assert db.nb_duels_a_jouer(camille) == 1 and db.nb_duels_a_jouer(1) == 0   # défi reçu, pas encore accepté
    assert db.changer_statut_duel(d, ("invite",), "pret")
    assert not db.changer_statut_duel(d, ("invite",), "pret")   # déjà fait par l'autre
    assert db.nb_duels_a_jouer(1) == 1
    assert not db.repondre_duel(d, camille, 0, 1, 1000)          # pas encore commencé
    assert db.changer_statut_duel(d, ("pret",), "en_cours", debut_ms=500)
    db.noter_presence_duel(d, camille, 600)
    assert db.repondre_duel(d, camille, 0, 1, 1000)
    assert not db.repondre_duel(d, camille, 0, 0, 1100)          # la première réponse compte
    assert db.repondre_duel(d, 1, 0, 0, 1200)
    lu = db.duel(d, 1)
    assert lu["debut_ms"] == 500 and lu["presence"] == {str(camille): 600}
    assert lu["reponses"] == {str(camille): {"0": {"choix": 1, "le": 1000}}, "1": {"0": {"choix": 0, "le": 1200}}}
    assert db.changer_statut_duel(d, ("en_cours",), "fini") and db.duel(d, 1)["fini_le"] is not None
    # Au nom d'un compte (row-level security), la table n'est pas lisible du tout : seulement par ces fonctions
    with db.pour_compte(camille), db.connect() as c, pytest.raises(Exception):
        c.execute("SELECT * FROM duels").fetchall()


def test_defis_sans_suite_expirent(base):  # noqa: F811
    camille = db.creer_compte("camille", "h", "invite", ["reviser"])
    d = db.creer_duel(1, camille, None, "Ports", QUESTIONS, 20)
    joue = db.creer_duel(1, camille, None, "Ports", QUESTIONS, 20)
    db.changer_statut_duel(joue, ("invite",), "en_cours", debut_ms=1)
    with db.connect() as c:
        c.execute("UPDATE duels SET cree_le = now() - interval '2 hours'")
    assert db.expirer_duels(1800) == 1
    assert db.duel(d, 1)["statut"] == "expire" and db.duel(joue, 1)["statut"] == "en_cours"


def test_pastille_sans_les_duels_perimes(base):  # noqa: F811
    """Le statut ne change qu'en ouvrant le duel : la pastille ne doit pas attendre ça pour s'éteindre."""
    import time
    camille = db.creer_compte("camille", "h", "invite", ["reviser"])
    maintenant = int(time.time() * 1000)
    en_cours = db.creer_duel(1, camille, None, "Ports", QUESTIONS, 20)
    db.changer_statut_duel(en_cours, ("invite",), "en_cours", debut_ms=maintenant)
    defi = db.creer_duel(1, camille, None, "Ports", QUESTIONS, 20)
    assert db.nb_duels_a_jouer(camille) == 2 and db.nb_duels_a_jouer(1) == 1
    with db.connect() as c:
        c.execute("UPDATE duels SET cree_le = now() - interval '31 minutes' WHERE id = %s", (defi,))
        c.execute("UPDATE duels SET debut_ms = %s WHERE id = %s", (maintenant - 60_000, en_cours))   # 5 + 1 × (20 + 5) s
    assert db.nb_duels_a_jouer(camille) == 0 and db.nb_duels_a_jouer(1) == 0
