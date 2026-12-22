"""Passage de PostgreSQL 16 à 19 : le vrai infra/postgres/convertir.sh, entre un vrai serveur 16 (créé ici, jetable) et
le serveur 19 des tests. Seul Docker n'y est pas : l'enchaînement des conteneurs est vérifié sur docker-compose.yml."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

import psycopg
import pytest
from psycopg import sql

RACINE = Path(__file__).resolve().parents[2]
SCRIPT = RACINE / "infra" / "postgres" / "convertir.sh"
BIN = Path("/usr/lib/postgresql/16/bin")
URL = os.environ.get("CLAUNOTE_TEST_DB")
# PostgreSQL refuse de tourner en root : on passe alors par l'utilisateur postgres
SOUS = ["runuser", "-u", "postgres", "--"] if os.geteuid() == 0 else []


def _version() -> int:
    with psycopg.connect(URL) as c:
        return c.info.server_version // 10000


pytestmark = [pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)"),
              pytest.mark.skipif(not (BIN / "initdb").exists(), reason="serveur PostgreSQL 16 absent"),
              pytest.mark.skipif(bool(URL) and _version() != 19, reason="le serveur des tests n'est pas en PostgreSQL 19")]


def _lancer(*cmd, **k):
    return subprocess.run([*SOUS, *map(str, cmd)], capture_output=True, text=True, timeout=300, **k)


class Ancienne:
    """Une base en 16 (dossier jetable) et sa conversion vers le serveur 19."""

    def __init__(self, d: Path, base: str):
        self.d, self.base, self.data = d, base, d / "data"
        self.rapport = d / "conversion.log"

    def demarrer(self):
        r = _lancer(BIN / "pg_ctl", "-D", self.data, "-l", self.d / "log", "-w", "start",
                    "-o", f"-c listen_addresses='' -k {self.d} -c fsync=off")
        assert r.returncode == 0, r.stdout + r.stderr

    def arreter(self, mode="fast"):
        assert _lancer(BIN / "pg_ctl", "-D", self.data, "-m", mode, "-w", "stop").returncode == 0

    def sql(self, *requetes, base=None):
        """Démarre le serveur 16, exécute, arrête : comme l'ancienne version du site après un retour arrière."""
        self.demarrer()
        try:
            with psycopg.connect(host=str(self.d), user=urlparse(URL).username, dbname=base or self.base, autocommit=True) as c:
                for q in requetes:
                    c.execute(q)
        finally:
            self.arreter()

    def convertir(self, *choix, **env) -> subprocess.CompletedProcess:
        u = urlparse(URL)
        e = {"POSTGRES_USER": u.username, "POSTGRES_PASSWORD": unquote(u.password or ""), "POSTGRES_DB": self.base,
             "CONVERSION_HOTE": u.hostname, "CONVERSION_PORT": str(u.port or 5432), "CONVERSION_ANCIEN": str(self.data),
             "CONVERSION_TRAVAIL": str(self.d / "travail"), "CONVERSION_RAPPORT": str(self.rapport),
             "CONVERSION_MARGE_MO": "10", "CONVERSION_ATTENTE": "5", **env}
        r = _lancer("bash", SCRIPT, *choix, env={**os.environ, **e})
        assert not (self.d / "travail").exists()   # la copie jetable part toujours, réussite ou échec
        return r


def _neuf(requete, base=None):
    u = urlparse(URL)._replace(path="/" + (base or "postgres")).geturl()
    with psycopg.connect(u, autocommit=True) as c:
        cur = c.execute(requete)
        return cur.fetchall() if cur.description else None


def _bases(prefixe: str) -> list[str]:
    return sorted(r[0] for r in _neuf(sql.SQL("SELECT datname FROM pg_database WHERE starts_with(datname, {})")
                                      .format(sql.Literal(prefixe))))


@pytest.fixture(scope="module")
def modele():
    """Dossier d'une base en 16 remplie par les vraies migrations, avec deux comptes et leurs notes."""
    d = Path(tempfile.mkdtemp(prefix="claunote-pg16-"))
    if SOUS:
        shutil.chown(d, "postgres")
    a = Ancienne(d, "modele")
    r = _lancer(BIN / "initdb", "-D", a.data, "-U", urlparse(URL).username, "-A", "trust", "-E", "UTF8", "--locale=C")
    assert r.returncode == 0, r.stderr
    a.demarrer()
    try:
        utilisateur = urlparse(URL).username
        with psycopg.connect(host=str(d), user=utilisateur, dbname="postgres", autocommit=True) as c:
            c.execute("CREATE DATABASE modele")
        r = subprocess.run([sys.executable, "-c", "from claunote import db; db.init()"], cwd=RACINE / "app", text=True,
                           env={**os.environ, "DATABASE_URL": f"postgresql://{utilisateur}@/modele?host={d}"}, capture_output=True)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(host=str(d), user=utilisateur, dbname="modele", autocommit=True) as c:
            c.execute("INSERT INTO comptes (identifiant, role) SELECT 'eleve' || i, 'membre' FROM generate_series(1, 2) i")
            c.execute("INSERT INTO notes (titre, contenu, compte_id) SELECT 'Œuvre n° ' || i, repeat('réseau ', i % 50), k.id "
                      "FROM generate_series(1, 300) i, comptes k WHERE k.identifiant LIKE 'eleve%'")
    finally:
        a.arreter()
    yield a
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def ancienne(modele):
    d = Path(tempfile.mkdtemp(prefix="claunote-pg16-"))
    base = f"conv_{uuid.uuid4().hex[:10]}_test"
    if SOUS:
        shutil.chown(d, "postgres")
    _lancer("cp", "-a", modele.data, d / "data")
    a = Ancienne(d, base)
    a.sql(sql.SQL("ALTER DATABASE modele RENAME TO {}").format(sql.Identifier(base)), base="postgres")
    yield a
    shutil.rmtree(d, ignore_errors=True)
    for b in _bases(base):
        _neuf(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(b)))
    _neuf(sql.SQL("DELETE FROM claunote_conversion WHERE base = {}").format(sql.Literal(base)))


def _empreinte(dossier: Path) -> str:
    return _lancer("bash", "-c", f"cd '{dossier}' && find . -type f -exec md5sum {{}} + | sort -k2 | md5sum").stdout


def test_conversion_complete_puis_rien_a_refaire(ancienne):
    avant = _empreinte(ancienne.data)
    r = ancienne.convertir()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "points identiques" in r.stdout and "en place" in ancienne.rapport.read_text()
    assert _empreinte(ancienne.data) == avant   # la base en 16 n'a pas bougé d'un octet : retour arrière possible
    assert _bases(ancienne.base) == [ancienne.base]
    assert _neuf("SELECT count(*) FROM notes", ancienne.base) == [(600,)]
    # Séparation des comptes toujours tenue par la base neuve
    vus = _neuf("SELECT id FROM comptes WHERE identifiant = 'eleve1'", ancienne.base)[0][0]
    u = urlparse(URL)._replace(path="/" + ancienne.base).geturl()
    with psycopg.connect(u, autocommit=True) as c:
        c.execute("SET ROLE claunote_compte")
        c.execute("SELECT set_config('claunote.compte', %s, false)", (str(vus),))
        assert c.execute("SELECT count(*), count(DISTINCT compte_id) FROM notes").fetchone() == (300, 1)
        # Numérotation reprise à la suite, pas depuis 1
        assert c.execute("INSERT INTO notes (titre, contenu) VALUES ('a', 'b') RETURNING id").fetchone()[0] > 600
    r = ancienne.convertir()
    assert r.returncode == 0 and "rien à faire" in r.stdout
    assert _neuf("SELECT count(*) FROM notes", ancienne.base) == [(601,)]   # pas écrasée au démarrage suivant


def test_installation_neuve(ancienne):
    shutil.rmtree(ancienne.data)
    ancienne.data.mkdir()
    r = ancienne.convertir()
    assert r.returncode == 0 and "Installation neuve" in r.stdout and _bases(ancienne.base) == [ancienne.base]
    assert "rien à faire" in ancienne.convertir().stdout


def test_ancien_volume_efface_plus_tard(ancienne):
    assert ancienne.convertir().returncode == 0
    shutil.rmtree(ancienne.data)
    ancienne.data.mkdir()
    r = ancienne.convertir()
    assert r.returncode == 0 and "rien à faire" in r.stdout
    assert _neuf("SELECT count(*) FROM notes", ancienne.base) == [(600,)]


def test_coupure_au_milieu_aucune_base_visible_puis_reprise(ancienne):
    faux = ancienne.d / "bin"
    faux.mkdir()
    for f in BIN.iterdir():
        (faux / f.name).symlink_to(f)
    (faux / "pg_dump").unlink()
    (faux / "pg_dump").write_text(f'#!/bin/bash\n"{BIN}/pg_dump" "$@" | head -c 150000\nexit 1\n')
    (faux / "pg_dump").chmod(0o755)
    faux.chmod(0o755)
    r = ancienne.convertir(CONVERSION_BIN=str(faux))
    assert r.returncode == 5 and "transfert interrompu" in r.stdout and "ÉCHEC" in ancienne.rapport.read_text()
    assert ancienne.base not in _bases(ancienne.base)   # le site ne trouve pas de base : il ne peut pas démarrer dessus
    r = ancienne.convertir()
    assert r.returncode == 0, r.stdout + r.stderr
    assert _bases(ancienne.base) == [ancienne.base]


def test_arret_brutal_de_l_ancien_serveur(ancienne):
    """L'ancien conteneur tué (pas arrêté) : postmaster.pid reste, et la fin du travail n'est que dans le journal."""
    ancienne.demarrer()
    with psycopg.connect(host=str(ancienne.d), user=urlparse(URL).username, dbname=ancienne.base, autocommit=True) as c:
        c.execute("INSERT INTO notes (titre, contenu, compte_id) VALUES ('dernière', 'x', 1)")
    ancienne.arreter("immediate")
    (ancienne.data / "postmaster.pid").write_text(f"1\n{ancienne.data}\n1\n5432\n\n\n\n")
    r = ancienne.convertir()
    assert r.returncode == 0, r.stdout + r.stderr
    assert _neuf("SELECT count(*) FROM notes WHERE titre = 'dernière'", ancienne.base) == [(1,)]


def _illisible(a, quoi):
    if quoi == "version":
        (a.data / "PG_VERSION").write_text("15\n")
    elif quoi == "pas une base":
        shutil.rmtree(a.data)
        a.data.mkdir()
        (a.data / "document.txt").write_text("x")
    elif quoi == "contrôle":
        (a.data / "global" / "pg_control").write_bytes(b"\0" * 8192)
    else:   # une page de la table des notes abîmée sur le disque
        a.demarrer()
        with psycopg.connect(host=str(a.d), user=urlparse(URL).username, dbname=a.base) as c:
            chemin = c.execute("SELECT pg_relation_filepath('notes')").fetchone()[0]
        a.arreter()
        with open(a.data / chemin, "r+b") as f:
            f.write(b"\xff" * 4096)


@pytest.mark.parametrize("quoi", ["version", "pas une base", "contrôle", "page abîmée"])
def test_ancienne_base_illisible_le_site_ne_demarre_pas(ancienne, quoi):
    _illisible(ancienne, quoi)
    r = ancienne.convertir()
    assert r.returncode == 4 and "ÉCHEC" in r.stdout, r.stdout + r.stderr
    assert _bases(ancienne.base) == []


def test_pas_assez_de_place_refuse_avant_de_commencer(ancienne):
    r = ancienne.convertir(CONVERSION_MARGE_MO="99999999")
    assert r.returncode == 3 and "pas assez de place" in r.stdout and "Go" in r.stdout
    assert _bases(ancienne.base) == []


def test_apres_un_retour_arriere_la_base_en_16_fait_foi(ancienne):
    """Convertie, mais le site neuf ne démarre pas pour une autre raison : l'ancien repart en 16 et sert encore. À la mise à
    jour suivante, garder la première conversion ferait disparaître tout ce qui a été écrit entre les deux."""
    assert ancienne.convertir().returncode == 0
    ancienne.sql("INSERT INTO notes (titre, contenu, compte_id) VALUES ('écrite après le retour', 'x', 1)")
    r = ancienne.convertir()
    assert r.returncode == 0 and "mise de côté" in r.stdout, r.stdout + r.stderr
    assert _neuf("SELECT count(*) FROM notes WHERE titre LIKE 'écrite%'", ancienne.base) == [(1,)]
    assert len(_bases(ancienne.base)) == 2   # l'essai précédent est gardé, jamais effacé
    assert "rien à faire" in ancienne.convertir().stdout


def test_les_deux_bases_ont_servi_il_refuse_de_choisir(ancienne):
    assert ancienne.convertir().returncode == 0
    _neuf("INSERT INTO sante_mesures (le) VALUES (now() + interval '3 hours')", ancienne.base)
    ancienne.sql("INSERT INTO notes (titre, contenu, compte_id) VALUES ('en 16', 'x', 1)")
    r = ancienne.convertir()
    assert r.returncode == 6 and "à toi de choisir" in r.stdout and len(_bases(ancienne.base)) == 1
    r = ancienne.convertir("garder-19")
    assert r.returncode == 0 and "rien à faire" in ancienne.convertir().stdout
    assert _neuf("SELECT count(*) FROM notes", ancienne.base) == [(600,)]
    ancienne.sql("SELECT 1")
    r = ancienne.convertir("refaire")
    assert r.returncode == 0 and _neuf("SELECT count(*) FROM notes", ancienne.base) == [(601,)]
    assert len(_bases(ancienne.base)) == 2


def test_ancienne_base_seulement_demarree_la_19_reste(ancienne):
    assert ancienne.convertir().returncode == 0
    _neuf("INSERT INTO notes (titre, contenu, compte_id) VALUES ('en 19', 'x', 1)", ancienne.base)
    ancienne.sql("SELECT 1")
    r = ancienne.convertir()
    assert r.returncode == 0 and "n'a pas changé" in r.stdout
    assert _neuf("SELECT count(*) FROM notes WHERE titre = 'en 19'", ancienne.base) == [(1,)]


def test_base_19_remplie_sans_marque_jamais_ecrasee(ancienne):
    assert ancienne.convertir().returncode == 0
    _neuf(sql.SQL("DELETE FROM claunote_conversion WHERE base = {}").format(sql.Literal(ancienne.base)))
    r = ancienne.convertir()
    assert r.returncode == 6 and "je n'y touche pas" in r.stdout and len(_bases(ancienne.base)) == 1


def test_base_convertie_puis_disparue_jamais_recreee_vide(ancienne):
    assert ancienne.convertir().returncode == 0
    _neuf(sql.SQL("DROP DATABASE {}").format(sql.Identifier(ancienne.base)))
    r = ancienne.convertir()
    assert r.returncode == 8 and "n'existe plus" in r.stdout and _bases(ancienne.base) == []


def test_postgresql_19_injoignable(ancienne):
    r = ancienne.convertir(CONVERSION_PORT="1", CONVERSION_ATTENTE="1")
    assert r.returncode == 8 and "ne répond pas" in r.stdout


def test_le_compose_ne_demarre_le_site_qu_apres_la_conversion():
    compose = (RACINE / "docker-compose.yml").read_text(encoding="utf-8")
    bloc = lambda nom: re.search(rf"^  {nom}:\n(.*?)(?=^  \S|^\S)", compose, re.S | re.M).group(1)
    for nom in ("web", "worker"):
        assert "conversion: {condition: service_completed_successfully}" in bloc(nom), nom
    assert "pgdata:/var/lib/postgresql/data:ro" in bloc("conversion") and "user: postgres" in bloc("conversion")
    assert "pgdata:" not in bloc("db") and "- pgdata19:/var/lib/postgresql\n" in bloc("db")
    assert "00-base-absente.sh:/docker-entrypoint-initdb.d/" in bloc("db")
    assert "-h 127.0.0.1" in bloc("db")
