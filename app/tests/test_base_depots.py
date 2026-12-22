"""« Mes derniers dépôts » (page Ajouter) sur une vraie base : du fichier envoyé à l'endroit où il est rangé.
Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py)."""
import pytest

from claunote import db, depots
from claunote.importation import Fichier
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _vu(compte=1, tous=False):
    with db.pour_compte(compte):
        return {d["nom"]: (d["etat"], d["texte"], d["vers"]) for d in depots.recents(tous)[0]}


def _doc(kid, nom, **champs):
    i = db.creer(kid, nom)
    if champs:
        db.maj(i, **champs)
    return i


def _trier(*fichiers):
    db.import_enregistrer("Lot", [Fichier(k, nom, ["Lot"], **champs) for k, nom, champs in fichiers])


def test_du_depot_au_rangement(base):
    db.noter_depot(10, 1, "tp1.pdf")
    assert _vu() == {"tp1.pdf": ("attente", "en attente d'analyse", None)}
    with db.pour_compte(1):
        i = _doc(10, "tp1.pdf")
        assert _vu()["tp1.pdf"][:2] == ("attente", "lecture en cours…")
        db.maj(i, statut="a_verifier")
        assert _vu()["tp1.pdf"] == ("avis", "à vérifier", "verifier")
        db.maj(i, statut="erreur")
        assert _vu()["tp1.pdf"] == ("erreur", "lecture impossible", "verifier")
        db.maj(i, statut="classe", niveau="BTS2", matiere="Réseaux", type="TP", titre="VLAN")
        (d,), autres = depots.recents()
        assert (d["titre"], d["texte"], d["doc"], autres) == ("VLAN", "Réseaux · TP · BTS2", i, False)
        db.maj(i, statut="hors_cours")
        assert _vu()["tp1.pdf"][:2] == ("fini", "mis hors cours")


def test_tri_qui_attend_un_avis_et_scans_reunis(base):
    for k, nom in ((1, "vieux.tmp.pdf"), (2, "p1.jpg"), (3, "p2.jpg"), (4, "cours.docx"), (5, "cours.pdf"), (6, "gros.pdf")):
        db.noter_depot(k, 1, nom)
    _trier((1, "vieux.tmp.pdf", {"decision": "inutile"}), (2, "p1.jpg", {"decision": "page", "groupe": "Lot/p", "sur": False}),
           (3, "p2.jpg", {"decision": "page", "groupe": "Lot/p", "sur": False}), (5, "cours.pdf", {"decision": "analyser"}),
           (4, "cours.docx", {"decision": "variante", "principal": 5}), (6, "gros.pdf", {"decision": "suspendu"}))
    vu = _vu()
    assert vu["vieux.tmp.pdf"] == ("avis", "peut-être inutile, à confirmer", "import")
    assert vu["gros.pdf"][1] == "analyse mise en attente"
    with db.pour_compte(1):
        scans = [d for d in depots.recents()[0] if d["nom"] in ("p1.jpg", "p2.jpg")]
        assert [(d["pages"], d["texte"], d["vers"]) for d in scans] == [(2, "pages à regrouper", "import")]
        _doc(5, "cours.pdf", statut="classe", niveau="BTS2", matiere="CEJM", type="Cours", titre="Le contrat")
        assert vu["cours.docx"][0] == "attente" and _vu()["cours.docx"][1] == "CEJM · Cours · BTS2"   # suit le PDF gardé


def test_supprime_disparait_et_depots_d_avant_jamais_montres(base):
    db.noter_depot(1, 1, "a.pdf")
    db.noter_depot(2, 1, "b.pdf")
    db.noter_depot(3, 1)              # morceau de scan, document Pronote, dépôt d'avant : sans nom
    with db.pour_compte(1):
        i = _doc(1, "a.pdf", statut="classe", niveau="BTS2", matiere="CEJM", type="Cours")
        with db.connect() as c:
            c.execute("DELETE FROM documents WHERE id = %s", (i,))
            c.execute("INSERT INTO kdrive_corbeille (kdrive_id) VALUES (1) ON CONFLICT DO NOTHING")
    db.depot_supprime(2)
    assert _vu() == {}


def test_chacun_les_siens_meme_avec_tout_voir(base):
    camille = db.creer_compte("camille", "h", "invite", ["deposer"])
    db.noter_depot(1, 1, "admin.pdf")
    db.noter_depot(2, camille, "camille.pdf")
    assert list(_vu(1)) == ["admin.pdf"] and list(_vu(camille)) == ["camille.pdf"]
    with db.pour_compte(1, tout_voir=True):
        assert [d["nom"] for d in depots.recents()[0]] == ["admin.pdf"]
    with db.pour_compte(camille), db.connect() as c:   # la base elle-même le refuse
        assert [r["kdrive_id"] for r in c.execute("SELECT kdrive_id FROM depots").fetchall()] == [2]


def test_les_derniers_puis_tout_le_mois(base):
    for k in range(9):
        db.noter_depot(k + 1, 1, f"f{k}.pdf")
    with db.connect() as c:
        c.execute("UPDATE depots SET le = now() - interval '40 days' WHERE kdrive_id = 1")
    with db.pour_compte(1):
        courts, autres = depots.recents()
        assert len(courts) == depots.MONTRES and autres
        assert len(depots.recents(tous=True)[0]) == 8 and depots.recents(tous=True)[1] is False
