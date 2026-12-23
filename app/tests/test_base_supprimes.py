"""« Récemment supprimés » sur une vraie base : tout ce qui partait avec l'élément revient, par compte, 30 jours.
Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py)."""
import datetime as dt

import pytest

from claunote import db, points_faibles, supprimes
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


def _quiz_avec_une_reponse_de_l_admin(invite: int) -> int:
    with db.pour_compte(invite):
        rev = db.creer_revision("quiz", "OSPF", [_cours(1, "OSPF")])
    db.reponses_quiz_noter(1, rev, [{"question": 0, "juste": True, "doc_id": None, "matiere": None, "notion": ""}])
    return rev


def test_quiz_fait_par_l_admin_en_tout_voir_se_restaure(base):
    invite = db.creer_compte("camille", "h", "invite", ["reviser"])
    rev = _quiz_avec_une_reponse_de_l_admin(invite)
    with db.pour_compte(invite):
        sid = supprimes.mettre_de_cote("revision", "OSPF", [("revisions", rev)])
        with db.connect() as c:   # la réponse de l'admin n'est pas recopiée chez le propriétaire
            lignes = c.execute("SELECT lignes FROM supprimes").fetchone()["lignes"]
        assert "reponses_quiz" not in [x["table"] for x in lignes]
        assert supprimes.restaurer(sid) == f"/revision/{rev}"
        assert db.revision(rev)["sujet"] == "OSPF"


def test_ligne_d_un_autre_compte_deja_gardee_est_laissee_de_cote(base):
    """Éléments supprimés avant la correction : la photo contient déjà la réponse de l'admin."""
    invite = db.creer_compte("camille", "h", "invite", ["reviser"])
    rev = _quiz_avec_une_reponse_de_l_admin(invite)
    with db.connect() as c:
        reponse = c.execute("SELECT to_jsonb(q.*) AS l FROM reponses_quiz q").fetchone()["l"]
    with db.pour_compte(invite):
        sid = supprimes.mettre_de_cote("revision", "OSPF", [("revisions", rev)])
    with db.connect() as c:
        c.execute("UPDATE supprimes SET lignes = lignes || %s", (supprimes.Jsonb([{"table": "reponses_quiz", "ligne": reponse}]),))
    with db.pour_compte(invite):
        supprimes.restaurer(sid)
        assert db.revision(rev)
    with db.connect() as c:
        assert not c.execute("SELECT 1 FROM reponses_quiz").fetchone()
        # L'élément lui-même au nom d'un autre compte : toujours refusé
        c.execute("INSERT INTO supprimes (compte_id, genre, titre, lignes, liens, kdrive) VALUES (%s, 'note', 'x', %s, '[]', '{}')",
                  (invite, supprimes.Jsonb([{"table": "notes", "ligne": {"id": 99, "compte_id": 1, "titre": "x"}}])))
    with db.pour_compte(invite), pytest.raises(supprimes.RestaurationImpossible):
        supprimes.restaurer(supprimes.liste()[0]["id"])


def test_reponses_au_quiz_d_un_autre_pas_notees(base):
    invite = db.creer_compte("camille", "h", "invite", ["reviser"])
    with db.pour_compte(invite):
        rev = db.creer_revision("quiz", "OSPF", [])
        with db.connect() as c:
            c.execute("UPDATE revisions SET contenu = %s WHERE id = %s", ('[{"question": "q"}]', rev))
    with db.pour_compte(1, tout_voir=True):
        points_faibles.noter_quiz(1, db.revision(rev), [0], 1)
    with db.connect() as c:
        assert not c.execute("SELECT 1 FROM reponses_quiz").fetchone()
    with db.pour_compte(invite):
        points_faibles.noter_quiz(invite, db.revision(rev), [0], 1)
    with db.connect() as c:
        assert c.execute("SELECT compte_id FROM reponses_quiz").fetchone()["compte_id"] == invite


def test_fiche_mise_dans_une_autre_campagne_entre_temps_y_reste(base):
    with db.pour_compte(1):
        a = db.creer_campagne("A", "", dt.date(2027, 1, 1), dt.date(2027, 1, 9))
        b = db.creer_campagne("B", "", dt.date(2027, 1, 1), dt.date(2027, 1, 9))
        fiche = db.creer_revision("fiche", "R", [], campagne_id=a)
        sid = supprimes.mettre_de_cote("campagne", "A", [("campagnes", a)])
        with db.connect() as c:
            c.execute("UPDATE revisions SET campagne_id = %s WHERE id = %s", (b, fiche))
        supprimes.restaurer(sid)
        assert db.revision(fiche)["campagne_id"] == b
