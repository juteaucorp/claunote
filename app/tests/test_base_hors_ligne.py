"""Hors ligne sur une vraie base PostgreSQL (voir test_base_comptes.py) : ce que le téléphone garde est au compte,
et une réponse de flashcard donnée sans réseau est enregistrée à son heure."""
import datetime as dt

import pytest

from claunote import db, hors_ligne, revision
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _paquet(sujet: str) -> int:
    doc = db.creer(abs(hash(sujet)) % 10**8, f"{sujet}.pdf")
    rev = db.creer_revision("cartes", sujet, [doc])
    db.maj_revision(rev, "pret", contenu="x")
    db.creer_cartes(rev, [{"recto": f"{sujet} ?", "verso": "oui"}])
    return rev


def test_chacun_ses_pages_et_ses_cartes(base):  # noqa: F811
    invite = db.creer_compte("camille", "h", "invite", ["reviser", "notes"])
    with db.pour_compte(1):
        rev_admin = _paquet("Admin")
        db.creer_note(titre="Ma note", contenu="x")
    with db.pour_compte(invite):
        rev_invite = _paquet("Camille")
        assert [r["id"] for r in db.revisions_hors_ligne()] == [rev_invite]
        assert [k["revision_id"] for k in db.cartes_hors_ligne()] == [rev_invite]
        assert db.notes_hors_ligne() == []
    # Même avec « Tout voir », le téléphone de l'admin ne garde que ses fiches à lui
    with db.pour_compte(1, tout_voir=True):
        assert [r["id"] for r in db.revisions_hors_ligne()] == [rev_admin]
        assert [k["revision_id"] for k in db.cartes_hors_ligne()] == [rev_admin]
        assert [n["titre"] for n in db.notes_hors_ligne()] == ["Ma note"]
    # L'empreinte change quand la fiche change
    with db.pour_compte(1):
        avant = db.revisions_hors_ligne()[0]["v"]
        db.maj_revision(rev_admin, "pret", contenu="y")
        assert db.revisions_hors_ligne()[0]["v"] != avant
        with db.connect() as c:
            c.execute("UPDATE revisions SET archive_le = now() WHERE id = %s", (rev_admin,))
        assert db.revisions_hors_ligne() == [] and db.cartes_hors_ligne() == []


def test_reponse_hors_ligne_a_son_heure(base):  # noqa: F811
    with db.pour_compte(1):
        rev = _paquet("Ports")
        carte = db.cartes(rev)[0]
        maintenant = dt.datetime.now(dt.timezone.utc)
        quand = maintenant - dt.timedelta(hours=5)
        res = hors_ligne.synchroniser([{"carte": carte["id"], "note": 4, "le": quand.timestamp() * 1000}], maintenant)
        assert res == {"appliquees": 1, "ignorees": 0}
        k = db.carte(carte["id"])
        assert abs((k["vue_le"] - quand).total_seconds()) < 1 and k["repetitions"] == 1
        with db.connect() as c:
            le = c.execute("SELECT le FROM revues_cartes WHERE carte_id = %s", (carte["id"],)).fetchone()["le"]
        assert abs((le - quand).total_seconds()) < 1
        # Renvoyée deux fois (réseau coupé pendant la réponse du serveur) : pas comptée deux fois
        assert hors_ligne.synchroniser([{"carte": carte["id"], "note": 4, "le": quand.timestamp() * 1000}],
                                       maintenant) == {"appliquees": 0, "ignorees": 1}
        # Une réponse en ligne garde l'heure du serveur
        db.maj_carte(carte["id"], 4, revision.repetition(k, 4))
        assert db.carte(carte["id"])["vue_le"] > quand + dt.timedelta(hours=4)
    # La carte d'un autre compte : ignorée
    invite = db.creer_compte("camille", "h", "invite", ["reviser"])
    with db.pour_compte(invite):
        assert hors_ligne.synchroniser([{"carte": carte["id"], "note": 0, "le": maintenant.timestamp() * 1000}]) \
            == {"appliquees": 0, "ignorees": 1}
