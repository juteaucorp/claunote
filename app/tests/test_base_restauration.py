"""Vraie restauration d'un vrai pg_dump chiffré dans une base jetable, et mesures de santé, sur PostgreSQL.
Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py) et pg_dump est là."""
import datetime as dt
import os
import shutil
import subprocess

import psycopg
import pytest
from psycopg import sql

from claunote import db, reglages, restauration, securite
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)
from tests.test_kdrive_seul import FauxKDrive

pytestmark = [pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)"),
              pytest.mark.skipif(not shutil.which("pg_dump"), reason="pg_dump absent")]


def _bases():
    with db.connect() as c:
        return {r["datname"] for r in c.execute("SELECT datname FROM pg_database").fetchall()}


def test_vraie_sauvegarde_restauree_puis_base_jetable_effacee(base, tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(reglages, "CLE", tmp_path / "secrets" / "claunote.key")
    monkeypatch.setattr(securite, "noter", lambda *a, **k: None)
    db.creer_compte("camille", "h", "invite", ["notes"])
    with db.pour_compte(1):
        db.creer_note("VLAN", "trunk", "BTS2", "Réseaux")
    dump = tmp_path / "base.dump"
    subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--file", str(dump), URL], check=True)
    reglages.chiffrer_fichier(dump, tmp_path / "base.chiffre")
    kd = FauxKDrive()
    dossier = kd.ensure_path(1, ["Claunote", "Sauvegardes"])
    jour = dt.datetime.now(dt.timezone.utc).astimezone(restauration.kdrive_seul.notifications.PARIS).date()
    kd.upload(dossier, f"claunote-{jour}.dump.chiffre", (tmp_path / "base.chiffre").read_bytes())

    e = restauration.tester(kd, 1)
    assert e["ok"], e["erreur"]
    assert e["lignes"]["comptes"] == 2 and e["lignes"]["notes"] == 1 and e["tables"] > 20
    assert restauration.BASE_TEST not in _bases()                      # effacée après le test
    assert not any((tmp_path / "cache").rglob("*.dump*"))
    assert restauration.etat()["ok"]
    with db.connect() as c:                                             # alerte aux admins notée
        assert c.execute("SELECT titre FROM notifications WHERE cle LIKE 'restauration:%'").fetchone()["titre"] \
            == "✅ Sauvegarde vérifiée"


def test_mesures_de_sante_en_base(base):
    m = {"cpu": 12.5, "ram_pct": 40.0, "ram_mo": 3200, "ram_total_mo": 8000, "swap_mo": 0, "charge": 0.3,
         "disque_libre_go": 20.0, "base_mo": float(db.taille_base_mo())}
    db.sante_noter(m)
    assert db.sante_derniere()["ram_mo"] == 3200 and len(db.sante_recentes(5)) == 1
    assert db.sante_serie(24)[0]["cpu"] == pytest.approx(12.5)
    le = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)
    db.sante_pages_noter([{"le": le, "chemin": "/actualites", "n": 2, "moyenne_ms": 3000, "p95_ms": 4000, "max_ms": 4000},
                          {"le": le, "chemin": "/cours", "n": 8, "moyenne_ms": 80, "p95_ms": 120, "max_ms": 130}])
    db.sante_pages_noter([{"le": le, "chemin": "/actualites", "n": 2, "moyenne_ms": 1000, "p95_ms": 1200, "max_ms": 1200}])
    a = db.sante_page("/actualites", 15)
    assert a["n"] == 4 and a["moyenne_ms"] == pytest.approx(2000) and a["max_ms"] == 4000
    assert [p["chemin"] for p in db.sante_pages_lentes(24)] == ["/actualites", "/cours"]
    assert db.sante_page("/inconnue", 15)["n"] == 0
    with db.connect() as c:
        c.execute("UPDATE sante_mesures SET le = now() - interval '20 days'")
    assert db.sante_purger() == 1 and db.sante_derniere() is None
    # Fermées au rôle des comptes : une requête au nom d'un compte ne les lit pas
    with db.pour_compte(1), pytest.raises(Exception):
        with db.connect() as c:
            c.execute("SELECT * FROM sante_mesures").fetchall()


@pytest.mark.parametrize("chiffree", [False, True])
def test_remettre_une_sauvegarde_plus_ancienne_que_la_base(base, tmp_path, monkeypatch, chiffree):
    """Retour à la copie d'avant une mise à jour : tout revient (même les tables liées à une table ajoutée depuis),
    les droits des comptes aussi, et la base abîmée reste à côté."""
    monkeypatch.setattr(reglages, "CLE", tmp_path / "claunote.key")
    nom = URL.rsplit("/", 1)[1].split("?")[0]
    invite = db.creer_compte("camille", "h", "invite", ["notes"])
    with db.pour_compte(invite):
        db.creer_note("AVANT", "trunk", "BTS2", "Réseaux")
    dump = tmp_path / "avant.dump"
    subprocess.run(["pg_dump", "--format=custom", "--file", str(dump), URL], check=True)
    if chiffree:
        reglages.chiffrer_fichier(dump, tmp_path / "avant.dump.chiffre")
        dump = tmp_path / "avant.dump.chiffre"
    with db.connect() as c:
        c.execute("CREATE TABLE ajoutee_depuis (compte_id INT REFERENCES comptes(id), note_id INT REFERENCES notes(id))")
        c.execute("UPDATE comptes SET nom = 'ABIME'; UPDATE notes SET titre = 'ABIME'")
    try:
        with pytest.raises(RuntimeError, match="arrête d'abord"), psycopg.connect(URL):
            restauration.remettre(dump)
        r = restauration.remettre(dump)
        db._pool = None
        assert r["ancienne"] == f"{nom}_avant_restauration" and r["lignes"]["comptes"] == 2
        assert db.init() == [] and db.compte(invite)["nom"] is None
        with db.pour_compte(invite):
            assert [n["titre"] for n in db.notes()] == ["AVANT"]
        with db.connect() as c:
            assert c.execute("SELECT to_regclass('ajoutee_depuis') AS t").fetchone()["t"] is None
        assert f"{nom}_avant_restauration" in _bases() and f"{nom}_restauree" not in _bases()
    finally:
        with psycopg.connect(URL, autocommit=True) as c:
            c.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(f"{nom}_avant_restauration")))


def test_remettre_un_fichier_abime_ne_change_rien(base, tmp_path):
    db.creer_compte("camille", "h", "invite", [])
    entier = tmp_path / "b.dump"
    subprocess.run(["pg_dump", "--format=custom", "--file", str(entier), URL], check=True)
    for contenu in (b"n'importe quoi", entier.read_bytes()[:-20000]):   # illisible, puis coupé avant la fin
        (tmp_path / "abime.dump").write_bytes(contenu)
        with pytest.raises((subprocess.CalledProcessError, RuntimeError)):
            restauration.remettre(tmp_path / "abime.dump")
        db._pool = None
        assert len(db.comptes()) == 2 and not any(b.endswith(("_restauree", "_avant_restauration")) for b in _bases())
        db.fermer()
