"""Historique des versions des notes sur une vraie base : ce qui est gardé (pas chaque frappe), retour en arrière
réversible, éclaircissement des vieilles versions, séparation par compte."""
import datetime as dt

import pytest

from claunote import db, supprimes
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _vieillir(note_id: int, minutes: int):
    """Fait comme si la dernière écriture datait d'il y a `minutes` minutes (pause dans l'écriture)."""
    with db.sans_compte(), db.connect() as c:
        c.execute("UPDATE notes SET maj_le = maj_le - make_interval(mins => %s), cree_le = cree_le - make_interval(mins => %s) "
                  "WHERE id = %s", (minutes, minutes, note_id))
        c.execute("UPDATE notes_versions SET garde_le = garde_le - make_interval(mins => %s) WHERE note_id = %s",
                  (minutes, note_id))


def test_pas_chaque_frappe_mais_la_fin_de_chaque_seance(base):
    with db.pour_compte(1):
        i = db.creer_note("VLAN", "")["id"]
        for texte in ("t", "tr", "trunk", "trunk 802.1Q"):          # enregistrement automatique pendant la frappe
            assert db.maj_note(i, None, contenu=texte)[0] == "ok"
        assert db.versions_note(i) == []                            # une séance en cours : rien de gardé
        _vieillir(i, 30)                                            # pause, puis reprise
        db.maj_note(i, None, contenu="trunk 802.1Q, VLAN natif")
        db.maj_note(i, None, contenu="trunk 802.1Q, VLAN natif 99")
        versions = db.versions_note(i)
        assert [(v["contenu"], v["raison"]) for v in versions] == [("trunk 802.1Q", "seance")]
        db.changer_note(i, epinglee=True)                           # épingler n'est pas une version
        assert len(db.versions_note(i)) == 1


def test_gros_effacement_et_longue_seance(base):
    with db.pour_compte(1):
        long = "ligne de cours\n" * 100
        i = db.creer_note("TP", long)["id"]
        db.maj_note(i, None, contenu="oups")                        # tout effacé d'un coup : l'avant est gardé
        assert [v["raison"] for v in db.versions_note(i)] == ["gros_changement"]
        assert db.versions_note(i)[0]["contenu"] == long
        with db.sans_compte(), db.connect() as c:                  # 25 min d'écriture continue
            c.execute("UPDATE notes_versions SET garde_le = garde_le - interval '25 minutes' WHERE note_id = %s", (i,))
        db.maj_note(i, None, contenu="oups, je réécris")
        assert [v["raison"] for v in db.versions_note(i)][0] == "point"


def test_revenir_a_une_version_sans_rien_perdre(base):
    with db.pour_compte(1):
        i = db.creer_note("OSPF", "aire 0")["id"]
        _vieillir(i, 10)
        db.maj_note(i, None, titre="OSPF v2", contenu="aire 0 et aire 1")
        v = db.versions_note(i)[0]
        assert db.revenir_version_note(i, v["id"]) is not None
        n = db.note(i)
        assert (n["titre"], n["contenu"]) == ("OSPF", "aire 0")
        versions = db.versions_note(i)
        assert versions[0]["raison"] == "avant_retour" and versions[0]["contenu"] == "aire 0 et aire 1"
        assert db.revenir_version_note(i, 999999) is None
        with db.connect() as c:                                     # le réglage ne traîne pas sur la connexion
            assert (c.execute("SELECT current_setting('claunote.version_raison', true) AS r").fetchone()["r"] or "") == ""


def test_chacun_son_historique(base):
    invite = db.creer_compte("camille", "h", "invite", ["notes"])
    with db.pour_compte(1):
        i = db.creer_note("Perso", "secret")["id"]
        _vieillir(i, 10)
        db.maj_note(i, None, contenu="secret v2")
        vid = db.versions_note(i)[0]["id"]
        with db.connect() as c:
            c.execute("UPDATE notes SET public = true WHERE id = %s", (i,))
    with db.pour_compte(invite):
        assert db.versions_note(i) == [] and db.version_note(i, vid) is None   # même une note publique
        assert db.revenir_version_note(i, vid) is None
        with db.connect() as c, pytest.raises(Exception):
            c.execute("INSERT INTO notes_versions (note_id, compte_id, le) VALUES (%s, 1, now())", (i,))
    with db.pour_compte(1, tout_voir=True):
        assert len(db.versions_note(i)) == 1
    with db.pour_compte(1):
        supprimes.mettre_de_cote("note", "", [("notes", i)])
    with db.sans_compte(), db.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM notes_versions").fetchone()["n"] == 0


def test_vieilles_versions_eclaircies_sans_plafond(base):
    maintenant = dt.datetime(2026, 12, 8, 12, 0, tzinfo=dt.timezone.utc)
    with db.pour_compte(1):
        i = db.creer_note("Long", "x")["id"]
    lignes = []
    for jours in range(0, 200):
        for heure in (8, 14, 20):
            lignes.append(maintenant - dt.timedelta(days=jours) + dt.timedelta(hours=heure - 12))
    with db.sans_compte(), db.connect() as c:
        for le in lignes:
            c.execute("INSERT INTO notes_versions (note_id, compte_id, contenu, le) VALUES (%s, 1, 'v', %s)", (i, le))
    assert db.eclaircir_versions_notes(maintenant) > 0
    with db.pour_compte(1):
        restes = [v["le"] for v in db.versions_note(i)]
    recentes = [le for le in restes if le >= maintenant - dt.timedelta(days=7)]
    assert len(recentes) == len([le for le in lignes if le >= maintenant - dt.timedelta(days=7)])   # tout gardé
    moyen = [le for le in restes if maintenant - dt.timedelta(days=80) < le < maintenant - dt.timedelta(days=8)]
    assert len(moyen) == len({le.date() for le in moyen})                     # une par jour
    vieux = [le for le in restes if le < maintenant - dt.timedelta(days=100)]
    assert vieux and len(vieux) <= 15                                          # une par semaine
    assert db.eclaircir_versions_notes(maintenant) == 0                        # stable
