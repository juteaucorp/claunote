"""Durcissement des conteneurs (recommandations ANSSI pour Docker) : verrouillé ici pour qu'une modification de
docker-compose.yml ou d'un Dockerfile ne le défasse pas sans qu'on le voie."""
import datetime as dt
import json
import os
import re
from pathlib import Path

import pytest

from claunote import maj, sante

RACINE = Path(__file__).resolve().parents[2]
COMPOSE = (RACINE / "docker-compose.yml").read_text(encoding="utf-8")


def _blocs(section: str) -> dict[str, str]:
    """Blocs de 2e niveau d'une section du fichier (services:, networks:), sans bibliothèque YAML."""
    corps = re.search(rf"^{section}:\n(.*?)(?=^\S)", COMPOSE + "\nfin:", re.S | re.M).group(1)
    morceaux = re.split(r"^  ([\w-]+):[^\n]*\n", corps, flags=re.M)
    return dict(zip(morceaux[1::2], morceaux[2::2]))


SERVICES = _blocs("services")
RESEAUX = _blocs("networks")


def _reseaux(bloc: str) -> set[str]:
    m = re.search(r"^    networks: \[([^\]]*)\]", bloc, re.M)
    if m:
        return {r.strip() for r in m.group(1).split(",")}
    m = re.search(r"^    networks:\n((?:      .*\n)+)", bloc, re.M)   # forme détaillée (alias)
    return set(re.findall(r"^      ([\w-]+):", m.group(1), re.M)) if m else set()


def test_tous_les_services_sont_connus():
    assert set(SERVICES) == {"permissions", "db", "conversion", "web", "caddy", "cloudflared", "relais", "worker", "ollama",
                             "lecture", "pronote", "maj", "flaresolverr"}


@pytest.mark.parametrize("nom", [n for n in SERVICES if n != "maj"])
def test_aucun_privilege_systeme(nom):
    bloc = SERVICES[nom]
    assert "<<: *durci" in bloc, f"{nom} : cap_drop ALL + no-new-privileges (ancre x-durci) manquants"
    assert "privileged" not in bloc and "network_mode: host" not in bloc
    assert "docker.sock" not in bloc


@pytest.mark.parametrize("nom", list(SERVICES))
def test_processus_bornes_et_personne_ne_gagne_de_droits(nom):
    bloc = SERVICES[nom]
    assert re.search(r"^    pids_limit: \d+", bloc, re.M), f"{nom} : pids_limit manquant"
    assert "no-new-privileges" in bloc or "<<: *durci" in bloc


def test_ancre_durci():
    assert re.search(r"^x-durci: &durci\n  cap_drop: \[ALL\]\n  security_opt: \[no-new-privileges:true\]",
                     COMPOSE, re.M)


def test_privileges_rendus_au_strict_minimum():
    caps = {n: re.search(r"^    cap_add: \[([^\]]*)\]", b, re.M) for n, b in SERVICES.items()}
    caps = {n: {c.strip() for c in m.group(1).split(",")} for n, m in caps.items() if m}
    assert caps == {"permissions": {"CHOWN", "DAC_READ_SEARCH", "FOWNER"},
                    "db": {"CHOWN", "DAC_READ_SEARCH", "FOWNER", "SETGID", "SETUID"},
                    "caddy": {"NET_BIND_SERVICE"}}


def test_disque_en_lecture_seule_la_ou_rien_n_y_ecrit():
    for nom in ("permissions", "caddy", "relais", "cloudflared", "pronote"):
        assert "read_only: true" in SERVICES[nom], nom


def test_reseaux_separes():
    assert "internal: true" in RESEAUX["base"] and "internal: true" in RESEAUX["services"]
    assert "internal" not in RESEAUX["exposition"] and "internal" not in RESEAUX["sortie"]
    assert "internal" not in RESEAUX["cloudflare"]   # cloudflared joint Cloudflare par là
    assert "internal: true" in RESEAUX["navigateur"] and "internal" not in RESEAUX["sortie-navigateur"]
    # Pas d'enable_icc=false sur « sortie » : le DNS de Docker y rendrait parfois l'adresse de Pronote sur ce réseau,
    # et le worker ne le joindrait plus (vérifié sur un vrai Docker)
    assert "enable_icc" not in COMPOSE
    attendus = {
        "db": {"base"},                                  # jamais Internet, seulement le site et le worker
        "conversion": {"base"},                          # la base neuve seulement
        "caddy": {"exposition"}, "relais": {"exposition", "cloudflare"},   # ne voient que le site
        "cloudflared": {"cloudflare"},                   # Internet et le relais, jamais le site directement
        "web": {"exposition", "base", "services"},
        "worker": {"base", "services", "sortie", "navigateur"},
        "pronote": {"services", "sortie"}, "ollama": {"services", "sortie"}, "lecture": {"services", "sortie"},
        # Downdetector (profil facultatif) : son Chromium lit des pages tierces, il ne voit aucun autre conteneur
        "flaresolverr": {"navigateur", "sortie-navigateur"},
        "maj": {"sortie"},
    }
    assert {n: _reseaux(SERVICES[n]) for n in attendus} == attendus
    assert "network_mode: none" in SERVICES["permissions"]
    assert all(_reseaux(b) or "network_mode" in b for b in SERVICES.values())   # plus de réseau « default »


def test_permissions_avant_les_services_sans_root():
    for nom in ("web", "worker", "lecture"):
        assert "permissions: {condition: service_completed_successfully}" in SERVICES[nom], nom
    script = (RACINE / "infra" / "permissions.sh").read_text()
    assert "chown -h" in script and "-xdev" in script   # jamais au travers d'un lien ni sur un autre disque
    assert "-type d ! -perm -070 -exec chmod" in script and "-type f ! -perm -060 -exec chmod" in script
    # groupe 0 + umask 002 : l'ancienne version (root sans privilèges) relit ces fichiers après un retour arrière
    assert '-exec chown -h "$u:0"' in script
    assert "umask 002" in SERVICES["worker"]
    for chemin in ("/cache", "/secrets", "/jeton", "/maj", "/tunnel", "/fichiers"):
        assert chemin in script and f":{chemin}" in SERVICES["permissions"]


def test_conversion_de_la_base_sans_droits_ni_ecriture_sur_l_ancienne():
    """Le service qui lit l'ancienne base (PostgreSQL 16) tourne en utilisateur postgres et ne peut pas y écrire."""
    bloc = SERVICES["conversion"]
    assert "user: postgres" in bloc and 'restart: "no"' in bloc and "cap_add" not in bloc
    assert "- pgdata:/var/lib/postgresql/data:ro" in bloc and "./infra/postgres:/postgres:ro" in bloc
    assert all("- pgdata:" not in SERVICES[n] for n in SERVICES if n != "conversion")


def test_client_postgresql_au_moins_aussi_recent_que_la_base():
    """pg_dump refuse un serveur plus récent que lui : la sauvegarde de nuit s'arrêterait."""
    serveur = int(re.search(r"image: pgvector/pgvector:pg(\d+)", SERVICES["db"]).group(1))
    app = (RACINE / "app" / "Dockerfile").read_text()
    assert int(re.search(r"postgresql-client-(\d+)", app).group(1)) >= serveur
    ci = (RACINE / ".github" / "workflows" / "tests.yml").read_text()
    assert f"pgvector/pgvector:pg{serveur}" in ci


def test_images_sans_root():
    app = (RACINE / "app" / "Dockerfile").read_text()
    assert "useradd --uid 10001 --gid 0" in app and app.rstrip().splitlines()[-1].startswith("CMD")
    assert "umask 002 && exec uvicorn" in app
    assert [l for l in app.splitlines() if l.startswith("USER ")][-1] == "USER claunote"
    assert "/root/.local" not in app
    assert "ENV DISABLE_AUTOUPDATER=1" in app   # Claude Code ne change pas de version tout seul en marche
    lecture = (RACINE / "lecture" / "Dockerfile").read_text()
    assert "useradd --uid 10002 --gid 0" in lecture
    assert [l for l in lecture.splitlines() if l.startswith("USER ")][-1] == "USER lecture"
    pronote = (RACINE / "pronote" / "Dockerfile").read_text()
    assert [l for l in pronote.splitlines() if l.startswith("USER ")][-1] == "USER node"


def test_fichiers_du_service_maj_lisibles_par_le_site():
    boucle = (RACINE / "infra" / "maj" / "boucle.sh").read_text()
    assert 'chmod 644 "$f"' in boucle and 'chmod 644 "$j"' in boucle
    assert "chmod 644 /proc/self/fd/1" in (RACINE / "infra" / "maj" / "action.sh").read_text()


@pytest.mark.skipif(os.geteuid() == 0, reason="root lit tout : impossible de simuler un fichier illisible")
def test_vu_illisible_lu_par_sa_date(tmp_path, monkeypatch):
    """Ancien boucle.sh : /maj/vu créé en 600 par root, illisible pour le site qui ne tourne plus en root."""
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    vu = tmp_path / "vu"
    vu.write_text("pas lisible")
    vu.chmod(0)
    try:
        assert maj.present()   # date du fichier : à l'instant
        ancien = (dt.datetime.now() - dt.timedelta(minutes=10)).timestamp()
        os.utime(vu, (ancien, ancien))
        assert not maj.present()
    finally:
        vu.chmod(0o644)


@pytest.mark.parametrize("tache", ["permissions", "conversion"])
def test_tache_de_demarrage_cachee_de_la_sante(tmp_path, tache):
    f = tmp_path / "conteneurs.json"
    f.write_text(json.dumps({"le": "2026-12-08T09:00:00+01:00", "ps": [
        {"Name": f"claunote-{tache}-1", "Service": tache, "State": "exited", "ExitCode": 0},
        {"Name": "claunote-web-1", "Service": "web", "State": "running", "ExitCode": 0}], "stats": []}))
    assert [c["service"] for c in sante.conteneurs(f)["liste"]] == ["web"]
    f.write_text(json.dumps({"le": "x", "ps": [
        {"Name": f"claunote-{tache}-1", "Service": tache, "State": "exited", "ExitCode": 1}], "stats": []}))
    assert "code 1" in sante.conteneurs(f)["liste"][0]["probleme"]   # un échec, lui, se voit
