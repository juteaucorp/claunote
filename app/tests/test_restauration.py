"""Test de restauration mensuel : quand il part, ce qu'il vérifie, ce qu'il dit quand ça rate (sans vraie base)."""
import datetime as dt
import json
import subprocess

import pytest

from claunote import db, kdrive_seul, reglages, restauration, securite
from tests.test_kdrive_seul import FauxKDrive

PARIS = lambda j, h: dt.datetime(2026, 12, j, h, 30, tzinfo=dt.timezone.utc) - dt.timedelta(hours=1)  # noqa: E731


def test_du_une_fois_par_mois_apres_4h_et_lendemain_si_rate():
    assert not restauration.du(PARIS(7, 3), {}, demande=False)          # avant 4 h : la sauvegarde de 3 h d'abord
    assert restauration.du(PARIS(7, 4), {}, demande=False)              # jamais testé
    assert restauration.du(PARIS(7, 2), {"le": "2026-12-07T04:00:00+01:00"}, demande=True)   # bouton : tout de suite
    ok = {"le": "2026-12-01T04:30:00+01:00", "ok": True, "dernier_ok": "2026-12-01T04:30:00+01:00"}
    assert not restauration.du(PARIS(20, 9), ok, demande=False)
    assert restauration.du(PARIS(31, 9), ok, demande=False)             # 30 jours après
    rate = {"le": "2026-12-07T04:30:00+01:00", "ok": False, "dernier_ok": "2026-11-01T04:30:00+01:00"}
    assert not restauration.du(PARIS(7, 9), rate, demande=False)        # raté ce matin : pas d'acharnement
    assert restauration.du(PARIS(8, 4), rate, demande=False)            # le lendemain


def test_verifier_tolere_la_journee_mais_pas_une_sauvegarde_vide():
    vraie = {"tables": {f"t{i}" for i in range(40)} | {"comptes"}, "lignes": {"comptes": 2, "documents": 300}}
    bonne = {"tables": set(vraie["tables"]) - {"t1"}, "lignes": {"comptes": 2, "documents": 290}}
    assert restauration.verifier(bonne, vraie) is None                  # 10 documents arrivés depuis 3 h, une table neuve
    assert "aucun compte" in restauration.verifier({**bonne, "lignes": {"documents": 290}}, vraie)
    assert "documents" in restauration.verifier({**bonne, "lignes": {"comptes": 2, "documents": 3}}, vraie)
    assert "tables manquent" in restauration.verifier({"tables": {"comptes"}, "lignes": {"comptes": 1}}, vraie)


@pytest.fixture
def monde(tmp_path, monkeypatch):
    """kDrive en mémoire avec une sauvegarde chiffrée, état et journal en mémoire, pg_restore simulé."""
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DATABASE_URL", "postgresql://claunote:pw@db:5432/claunote")
    monkeypatch.setattr(reglages, "CLE", tmp_path / "secrets" / "claunote.key")
    kd = FauxKDrive()
    dossier = kd.ensure_path(1, ["Claunote", "Sauvegardes"])
    (tmp_path / "base.dump").write_bytes(b"PGDMP base")
    reglages.chiffrer_fichier(tmp_path / "base.dump", tmp_path / "base.chiffre")
    kd.upload(dossier, "claunote-2026-12-06.dump.chiffre", b"vieux")
    kd.upload(dossier, "claunote-2026-12-07.dump.chiffre", (tmp_path / "base.chiffre").read_bytes())
    etats, journal, notifs, sql, commandes = {}, [], [], [], []
    monkeypatch.setattr(db, "etat_ecrire", lambda cle, v: etats.update({cle: v}))
    monkeypatch.setattr(db, "etat_valeur", lambda cle: etats.get(cle))
    monkeypatch.setattr(securite, "noter", lambda type, request=None, detail="", **k: journal.append((type, detail)))
    monkeypatch.setattr(db, "notifier_compte", lambda compte, cle, titre, corps="", url="/": notifs.append((titre, corps)))
    monkeypatch.setattr(restauration, "_sql_base_test", lambda requete: sql.append(requete.as_string()))
    compte = {"tables": {"comptes", "documents"}, "lignes": {"comptes": 1, "documents": 12}}
    monkeypatch.setattr(restauration, "_compter", lambda base: compte)

    def executer(cmd, **k):
        commandes.append((cmd, k.get("env", {}).get("PGDATABASE")))
        if cmd[0] == "pg_restore":
            dump = cmd[-1]
            assert open(dump, "rb").read() == b"PGDMP base"   # déchiffrée avec la clé du site
        return subprocess.CompletedProcess(cmd, 0, stdout=b"; liste\n", stderr=b"")
    return {"kd": kd, "etats": etats, "journal": journal, "notifs": notifs, "sql": sql, "commandes": commandes,
            "executer": executer, "cache": tmp_path / "cache"}


def test_restauration_reussie_dans_une_base_jetable(monde):
    e = restauration.tester(monde["kd"], 1, PARIS(7, 4), executer=monde["executer"])
    assert e["ok"] and e["erreur"] is None and e["sauvegarde"] == "claunote-2026-12-07.dump.chiffre"
    assert e["dernier_ok"] == e["le"] and e["lignes"] == {"comptes": 1, "documents": 12}
    # Jamais la vraie base : créée puis effacée, pg_restore pointé dessus
    assert monde["sql"] == [f'DROP DATABASE IF EXISTS "{restauration.BASE_TEST}" WITH (FORCE)',
                            f'CREATE DATABASE "{restauration.BASE_TEST}"',
                            f'DROP DATABASE IF EXISTS "{restauration.BASE_TEST}" WITH (FORCE)']
    restore = next(c for c in monde["commandes"] if c[0][0] == "pg_restore" and "--dbname" in c[0])
    assert restore[1] == restauration.BASE_TEST
    assert not any(monde["cache"].rglob("*.dump*"))                     # rien ne reste sur la VM
    assert json.loads(monde["etats"]["restauration_test"])["ok"]
    assert monde["journal"][0][0] == "restauration_ok" and monde["notifs"][0][0] == "✅ Sauvegarde vérifiée"


def test_mauvaise_cle_echec_journal_et_notification(monde, monkeypatch, tmp_path):
    from cryptography.fernet import Fernet
    (tmp_path / "secrets" / "claunote.key").write_bytes(Fernet.generate_key())   # clé d'une autre installation
    avant = {"dernier_ok": "2026-11-07T04:30:00+01:00"}
    monde["etats"]["restauration_test"] = json.dumps(avant)
    e = restauration.tester(monde["kd"], 1, PARIS(7, 4), executer=monde["executer"])
    assert not e["ok"] and "mauvaise clé" in e["erreur"] and e["dernier_ok"] == avant["dernier_ok"]
    assert monde["journal"][0][0] == "restauration_echec"
    assert monde["notifs"][0][0] == "⚠️ Test de restauration raté" and "mauvaise clé" in monde["notifs"][0][1]
    assert monde["sql"] == []                                           # aucune base créée pour rien
    assert not any(monde["cache"].rglob("*.dump*"))


def test_pg_restore_rate_base_jetable_quand_meme_effacee(monde):
    def rate(cmd, **k):
        if cmd[0] == "pg_restore" and "--dbname" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=(
                b"pg_restore: error: could not execute query: ERROR:  relation \"x\" already exists\n"
                b"Command was: CREATE TABLE x ();\npg_restore: warning: errors ignored on restore: 1\n"))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
    e = restauration.tester(monde["kd"], 1, PARIS(7, 4), executer=rate)
    assert not e["ok"] and "already exists" in e["erreur"] and "CREATE TABLE x" in e["erreur"]
    assert monde["sql"][-1].startswith("DROP DATABASE")


def test_pg_restore_plus_recent_que_la_base_toleré(monde):
    """Client PostgreSQL 17+ (image) et base 16 : « SET transaction_timeout » refusé, sans effet sur les données."""
    def recent(cmd, **k):
        if cmd[0] == "pg_restore" and "--dbname" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=(
                b"pg_restore: error: could not execute query: ERROR:  unrecognized configuration parameter "
                b"\"transaction_timeout\"\nCommand was: SET transaction_timeout = 0;\n"
                b"pg_restore: warning: errors ignored on restore: 1\n"))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
    assert restauration.tester(monde["kd"], 1, PARIS(7, 4), executer=recent)["ok"]


def test_sauvegarde_trop_vieille_ou_absente(monde):
    e = restauration.tester(monde["kd"], 1, PARIS(12, 4), executer=monde["executer"])
    assert not e["ok"] and "ne part plus" in e["erreur"] and "2026-12-07" in e["erreur"]
    vide = FauxKDrive()
    e = restauration.tester(vide, 1, PARIS(7, 4), executer=monde["executer"])
    assert not e["ok"] and "aucune sauvegarde" in e["erreur"]


def test_entretien_seulement_en_kdrive_seul(monde, monkeypatch):
    lances = []
    monkeypatch.setattr(restauration, "tester", lambda kd, i: lances.append(i) or {"ok": True, "duree": 1, "erreur": None})
    monkeypatch.setattr(restauration, "du", lambda: True)
    monkeypatch.setattr(kdrive_seul, "actif", lambda: False)
    monde["etats"][restauration.DEMANDE] = "1"
    monkeypatch.setattr(db, "etat_consommer", lambda cle: monde["etats"].pop(cle, None) is not None)
    restauration.entretien(monde["kd"], 1, log=lambda m: None)
    assert lances == [] and restauration.DEMANDE not in monde["etats"]   # bouton d'un autre stockage : oublié
    monkeypatch.setattr(kdrive_seul, "actif", lambda: True)
    restauration.entretien(monde["kd"], 1, log=lambda m: None)
    assert lances == [1]
