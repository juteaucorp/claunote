"""Migrations de la base (A1) : numérotées, appliquées une fois, jamais destructives, socle figé."""
import hashlib
import re

import psycopg
import pytest

from claunote import db
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)

# Empreinte de 0001_socle.sql : il ne doit plus jamais changer (une base qui l'a déjà ne le rejouerait pas).
SOCLE = "129b430b732ececb0784449f01b78be0fc9980d5fcabefe07c2ca6dcb0ec7a9f"
# DROP : tout, sauf ce qui se recrée ou relâche une règle (« DROP y » sans COLUMN retire aussi une colonne)
DESTRUCTIF = re.compile(r"\b(DROP\s+(?!(POLICY|TRIGGER|INDEX|DEFAULT|NOT\s+NULL)\b)\w+|RENAME|SET\s+NOT\s+NULL|TRUNCATE"
                        r"|ALTER\s+(COLUMN\s+)?\w+\s+(SET\s+DATA\s+)?TYPE)\b", re.IGNORECASE)


def test_numeros_qui_se_suivent_et_noms_valables():
    noms = sorted(f.name for f in db.MIGRATIONS.glob("*.sql") if f.name != "entretien.sql")
    assert noms and all(db.NOM_MIGRATION.match(n) for n in noms), noms
    assert [n for n, _, _ in db.migrations()] == list(range(1, len(noms) + 1))
    assert db.version_code() == len(noms)


def test_socle_fige():
    texte = (db.MIGRATIONS / "0001_socle.sql").read_text(encoding="utf-8")
    assert hashlib.sha256(texte.encode()).hexdigest() == SOCLE, "0001_socle.sql a changé : mets ce changement dans une nouvelle migration"


def test_aucune_migration_n_enleve_rien():
    """Le retour arrière d'une mise à jour fait tourner l'ancien code sur la nouvelle base : rien ne doit lui manquer."""
    fautes = []
    for numero, nom, texte in db.migrations():
        if numero == 1 or "contraction" in nom:
            continue
        sql = "\n".join(l.split("--", 1)[0] for l in texte.splitlines())
        if DESTRUCTIF.search(sql):
            fautes.append(nom)
    assert fautes == []


def test_le_garde_fou_voit_les_formes_destructives():
    for sql in ("ALTER TABLE x DROP COLUMN y", "drop table x", "ALTER TABLE x RENAME TO y", "ALTER TABLE x ALTER COLUMN y TYPE int",
                "ALTER TABLE x DROP y", "ALTER TABLE x ALTER y TYPE int", "ALTER TABLE x ALTER COLUMN y SET NOT NULL",
                "ALTER TABLE x DROP CONSTRAINT k", "DROP FUNCTION f()"):
        assert DESTRUCTIF.search(sql), sql
    assert not DESTRUCTIF.search("ALTER TABLE x ADD COLUMN IF NOT EXISTS y INT; DROP POLICY IF EXISTS p ON x")
    assert not DESTRUCTIF.search("DROP TRIGGER t ON x; DROP INDEX IF EXISTS i; ALTER TABLE x ALTER COLUMN y DROP NOT NULL")


def _versions():
    with db.sans_compte(), db.connect() as c:
        return [r["version"] for r in c.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_appliquees_une_fois(base):  # noqa: F811
    assert _versions() == list(range(1, db.version_code() + 1)) and db.version_base() == db.version_code()
    assert db.init() == []                                          # déjà à jour : rien de rejoué
    assert db.etat_valeur("schema_en_avance") is None


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_installation_d_avant_les_migrations(base):  # noqa: F811
    """Une base qui rejouait l'ancien schéma à chaque démarrage : le socle passe dessus sans rien perdre."""
    doc = db.creer(77, "vlan.pdf")
    with db.sans_compte(), db.connect() as c:
        c.execute("DROP TABLE schema_migrations")
    assert db.init()[0] == "0001_socle.sql"
    assert db.document(doc)["nom"] == "vlan.pdf" and _versions()[0] == 1


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_base_plus_recente_que_le_code(base):  # noqa: F811
    """Retour arrière après une mise à jour : la base a une migration que ce code ne connaît pas. Rien n'est défait."""
    with db.sans_compte(), db.connect() as c:
        c.execute("INSERT INTO schema_migrations (version, nom, empreinte) VALUES (999, '0999_futur.sql', 'x')")
    db._etat["le"] = 0
    assert db.init() == [] and db.etat_valeur("schema_en_avance") == "999"


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_entretien_a_chaque_demarrage_et_registre_ferme(base):  # noqa: F811
    with db.sans_compte(), db.connect() as c:
        c.execute("INSERT INTO securite (type, le) VALUES ('vieux', now() - interval '400 days'), ('recent', now())")
    db.init()
    with db.sans_compte(), db.connect() as c:
        assert [r["type"] for r in c.execute("SELECT type FROM securite").fetchall()] == ["recent"]
    with db.pour_compte(1), db.connect() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM schema_migrations").fetchall()
