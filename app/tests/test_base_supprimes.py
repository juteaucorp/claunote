"""« Récemment supprimés » sur une vraie base : tout ce qui partait avec l'élément revient, par compte, 30 jours.
Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py)."""
import datetime as dt

import pytest

from claunote import db, supprimes
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _cours(kdrive_id: int, nom: str) -> int:
    i = db.creer(kdrive_id, nom)
    db.maj(i, statut="classe", niveau="BTS2", matiere="Réseaux", type="Cours", titre=nom)
    return i


def test_note_restauree_avec_ses_versions_et_son_fichier_kdrive(base):
    with db.pour_compte(1):
        n = db.creer_note("VLAN", "v1", "BTS2", "Réseaux")
        db.maj_note(n["id"], None, contenu="v2 " + "x" * 2000)   # gros changement : une version gardée
        with db.connect() as c:
            c.execute("UPDATE notes SET kdrive_id = 777 WHERE id = %s", (n["id"],))
        versions = db.versions_note(n["id"])
        assert versions
        sid = supprimes.mettre_de_cote("note", "VLAN", [("notes", n["id"])])
        assert db.note(n["id"]) is None
        # Le fichier kDrive de la note attend la fin des 30 jours avant la corbeille kDrive
        assert 777 not in db.corbeille()
        assert [e["titre"] for e in supprimes.liste()] == ["VLAN"]
        assert supprimes.restaurer(sid) == f"/notes/{n['id']}"
        remise = db.note(n["id"])
        assert remise["contenu"].startswith("v2") and remise["kdrive_id"] == 777
        assert [v["id"] for v in db.versions_note(n["id"])] == [v["id"] for v in versions]
        assert supprimes.liste() == []
        with db.connect() as c:
            assert not c.execute("SELECT 1 FROM kdrive_corbeille WHERE kdrive_id = 777").fetchone()
        with pytest.raises(LookupError):
            supprimes.restaurer(sid)


def test_fiche_restauree_avec_ses_flashcards(base):
    with db.pour_compte(1):
        doc = _cours(1, "OSPF")
        rev = db.creer_revision("cartes", "OSPF", [doc])
        db.creer_cartes(rev, [{"recto": "Aire 0 ?", "verso": "backbone"}, {"recto": "LSA ?", "verso": "annonce"}])
        db.ajouter_pieces([("schema.png", b"\x89PNG\x00\x01")], revision_id=rev)
        sid = supprimes.mettre_de_cote("revision", "OSPF", [("revisions", rev)])
        assert db.revision(rev) is None and db.cartes(rev) == []
        supprimes.restaurer(sid)
        assert db.revision(rev)["sujet"] == "OSPF"
        assert sorted(k["recto"] for k in db.cartes(rev)) == ["Aire 0 ?", "LSA ?"]
        pieces = db.pieces_jointes(revision_id=rev, contenu=True)
        assert [bytes(p["contenu"]) for p in pieces] == [b"\x89PNG\x00\x01"]


def test_campagne_avec_ses_supports_ou_programme_seul(base):
    with db.pour_compte(1):
        doc = _cours(1, "Routage")
        k = db.creer_campagne("BTS blanc", "", dt.date(2026, 12, 1), dt.date(2026, 12, 20))
        r1 = db.creer_revision("fiche", "Routage", [doc], campagne_id=k)
        db.ajouter_pieces([("sujet.pdf", b"%PDF")], revision_id=r1, campagne_id=k)
        # Tout : campagne + supports
        sid = supprimes.mettre_de_cote("campagne", "BTS blanc", [("campagnes", k), ("revisions", r1)])
        assert db.campagne(k) is None and db.revision(r1) is None
        assert supprimes.restaurer(sid) == f"/campagne/{k}"
        assert db.revision(r1)["campagne_id"] == k
        assert len(db.pieces_jointes(revision_id=r1)) == 1
        # Programme seul : le support reste, détaché, puis se rattache à la restauration
        sid = supprimes.mettre_de_cote("campagne", "BTS blanc", [("campagnes", k)])
        assert db.revision(r1)["campagne_id"] is None
        supprimes.restaurer(sid)
        assert db.revision(r1)["campagne_id"] == k


def test_conversation_et_separation_par_compte(base):
    invite = db.creer_compte("camille", "h", "invite", ["reviser"])
    with db.pour_compte(invite):
        conv = db.creer_conversation("OSPF ?")
        db.ajouter_message(conv, "eleve", "C'est quoi l'aire 0 ?")
        sid = supprimes.mettre_de_cote("conversation", "OSPF ?", [("conversations", conv)])
    with db.pour_compte(1):                       # un autre compte ne le voit pas, ne peut ni le remettre ni l'effacer
        assert supprimes.liste() == []
        with pytest.raises(LookupError):
            supprimes.restaurer(sid)
        assert supprimes.effacer(sid) is False
    with db.pour_compte(invite):
        assert supprimes.nombre() == 1
        supprimes.restaurer(sid)
        assert db.conversation(conv)["titre"] == "OSPF ?"


def test_purge_apres_30_jours_et_effacer_libere_le_fichier(base):
    with db.pour_compte(1):
        a = db.creer_note("vieille", "x")["id"]
        b = db.creer_note("récente", "y")["id"]
        with db.connect() as c:
            c.execute("UPDATE notes SET kdrive_id = 900 WHERE id = %s", (b,))
        sa = supprimes.mettre_de_cote("note", "vieille", [("notes", a)])
        sb = supprimes.mettre_de_cote("note", "récente", [("notes", b)])
        with db.connect() as c, pytest.raises(Exception):   # un compte ne retouche pas ce qui est gardé
            c.execute("UPDATE supprimes SET titre = 'x' WHERE id = %s", (sa,))
    with db.connect() as c:
        c.execute("UPDATE supprimes SET le = now() - interval '31 days' WHERE id = %s", (sa,))
    assert supprimes.purger() == 1
    with db.pour_compte(1):
        assert [e["id"] for e in supprimes.liste()] == [sb]
        assert 900 not in db.corbeille()
        assert supprimes.effacer(sb) is True
        assert 900 in db.corbeille()
