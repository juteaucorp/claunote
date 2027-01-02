"""Durcissement des conteneurs (recommandations ANSSI pour Docker) : verrouillé ici pour qu'une modification de
docker-compose.yml ou d'un Dockerfile ne le défasse pas sans qu'on le voie."""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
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


@pytest.mark.skipif(os.geteuid() != 0, reason="chown demande root")
def test_maj_au_service_maj_seulement(tmp_path):
    """Le site écrit dans /maj, mais ne peut ni échanger un fichier ou un dossier du service maj (root, socket Docker)
    contre un lien, ni changer les versions en service, ni lire les copies de la base. Ses demandes marchent toujours."""
    for d in [tmp_path, *tmp_path.parents]:   # l'utilisateur du site doit pouvoir y entrer
        if d.stat().st_uid == 0 and d != d.parent:
            d.chmod(d.stat().st_mode | 0o011)
    dossier = tmp_path / "maj"
    (dossier / "construit").mkdir(parents=True)
    (dossier / "sauvegardes").mkdir()
    for f in ("etat.json", "construit/web", "sauvegardes/avant-1234567.dump", "tunnel_actif", "conversion.log"):
        (dossier / f).write_text("avant")
    for f in [dossier, *dossier.rglob("*")]:   # l'état laissé par les versions d'avant : tout au site
        os.chown(f, 10001, 0)
        f.chmod(0o775 if f.is_dir() else 0o664)
    os.symlink(tmp_path, dossier / "vu")   # laissé là : une fois à root, le site ne pourrait plus l'enlever
    script = (RACINE / "infra" / "permissions.sh").read_text().replace("/maj", str(dossier))
    for d in ("/cache", "/secrets", "/jeton", "/tunnel", "/fichiers", "/modeles"):
        script = script.replace(f" {d}", f" {tmp_path}/absent")
    (dossier / "construit").chmod(0o700)   # fermé par le site : le service (sans DAC_OVERRIDE) n'y écrit qu'une fois à root
    os.symlink(tmp_path, dossier / "construit" / "lien")
    droits = ["setpriv", "--bounding-set", "-all,+chown,+dac_read_search,+fowner", "--no-new-privs"] if shutil.which("setpriv") else []
    for _ in range(2):   # rejouable
        subprocess.run([*droits, "sh", "-c", script], check=True, capture_output=True)
    assert not (dossier / "vu").is_symlink() and not (dossier / "construit" / "lien").is_symlink()
    (dossier / ".ecriture.abc").mkdir(mode=0o700)   # le dossier provisoire de sur()

    def site(commande: str) -> bool:
        return subprocess.run(["sh", "-c", commande], cwd=dossier, user=10001, group=0, extra_groups=[],
                              capture_output=True).returncode == 0
    for interdit in ("mv .ecriture.abc vole", "mv etat.json vole", "rm -f etat.json", "echo x > construit/web", "rm -f construit/web",
                     "mv construit vole", "mv sauvegardes vole", "cat sauvegardes/*.dump", "chmod 777 ."):
        assert not site(interdit), interdit
    for permis in ("cat etat.json construit/web conversion.log", "echo verifier > demande.tmp && mv demande.tmp demande", "rm tunnel_actif",
                   "echo oui > tunnel_actif"):
        assert site(permis), permis
    (dossier / "demande").unlink()   # root retire la demande une fois lue
    assert (dossier / "conversion.log").stat().st_uid == 999   # le service conversion peut remplacer son compte rendu


def test_ecritures_du_service_maj_jamais_dans_le_dossier_d_un_lien(tmp_path):
    """« action-vu » est effacé après chaque action : le site peut le recréer. S'il y remet un lien vers un dossier juste
    après la vérification de sur(), mv rangeait le fichier DANS ce dossier (du dépôt, par exemple), en root."""
    maj, depot = tmp_path / "maj", tmp_path / "depot"
    maj.mkdir(), depot.mkdir()
    sur = (RACINE / "infra/maj/sur.sh").read_text().replace("/maj/", f"{maj}/")
    pirate = f'rm() {{ command rm "$@"; case "$2" in {maj}/action-vu) ln -s {depot} {maj}/action-vu ;; esac; }}\n'
    os.symlink(depot, maj / "action-vu")
    subprocess.run(["sh", "-c", f"{sur}\n{pirate}echo contenu | sur {maj}/action-vu"], check=True)
    assert list(depot.iterdir()) == [] and (maj / "action-vu").read_text() == "contenu\n"
    boucle = (RACINE / "infra/maj/boucle.sh").read_text().replace("/maj/", f"{maj}/")
    signer = boucle[boucle.index("signer() {"):boucle.index("lancer() {")]
    os.symlink(depot, maj / "vu")
    subprocess.run(["sh", "-c", f"{signer}\nsigner"], check=True)
    assert list(depot.iterdir()) == [] and not (maj / "vu").is_symlink() and (maj / "vu").read_text()


def test_jeton_github_au_service_maj_seulement():
    for nom in ("web", "worker"):   # env_file leur donne tout .env ; ce jeton-là ne leur sert à rien
        assert 'GITHUB_TOKEN: ""' in SERVICES[nom], nom


def test_modeles_du_service_lecture_figes():
    serveur = (RACINE / "lecture" / "serveur.py").read_text()
    assert re.search(r'VERSION_FORMULES = "[0-9a-f]{40}"', serveur) and "revision=VERSION_FORMULES" in serveur
    assert "use_safetensors=True" in serveur and "trust_remote_code" not in serveur
    assert "allowed_formats=[InputFormat.PDF]" in serveur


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


def test_navigateur_de_downdetector_a_jour():
    """Son Chromium vient de Debian chaque semaine, jamais celui, figé, de l'image officielle ; et il tourne sans root."""
    bloc = SERVICES["flaresolverr"]
    assert "context: ./infra/flaresolverr" in bloc and 'SEMAINE: "${SEMAINE:-}"' in bloc and "    image:" not in bloc
    d = (RACINE / "infra" / "flaresolverr" / "Dockerfile").read_text()
    assert d.index("\nARG SEMAINE=") < d.index("apt-get update") < d.index("chromium-driver")
    assert 'APT::Update::Error-Mode "any"' in d
    assert d.rstrip().endswith("USER flaresolverr")
