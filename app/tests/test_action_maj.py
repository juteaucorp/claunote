"""Banc d'essai de la mise à jour : le vrai infra/maj/action.sh, sur un vrai dépôt git, avec un faux « docker » qui note
les commandes (banc_maj/docker). Il prouve la logique du script, pas le comportement de vrais conteneurs."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
SERVICES = ["db", "web", "worker", "lecture", "pronote", "caddy", "ollama"]
pytestmark = pytest.mark.skipif(not all(map(shutil.which, ("sh", "bash", "git", "jq"))), reason="sh, bash, git ou jq absent")


class Banc:
    """v1 est en service (code, images, versions notées) ; v2 attend sur « GitHub », avec une migration."""

    def __init__(self, d: Path):
        self.d, self.maj, self.vm, self.amont = d, d / "maj", d / "vm", d / "amont"
        for x in ("maj/construit", "images", "conteneurs", "tmp-sh", "amont/app/claunote/migrations", "amont/infra/maintenance"):
            (d / x).mkdir(parents=True)
        shutil.copytree(RACINE / "infra" / "maj", self.amont / "infra" / "maj")
        for f in (self.amont / "infra" / "maj").glob("*.sh"):   # les chemins absolus du service, dans le dossier du test
            f.write_text(f.read_text().replace("/tmp", str(d / "tmp-sh")).replace("/proc/meminfo", str(d / "meminfo"))
                         .replace("infra/maj/", "infra/@/").replace("/maj/", f"{self.maj}/").replace("infra/@/", "infra/maj/"))
        (d / "meminfo").write_text("MemAvailable: 8000000 kB\n")
        (d / "claude_en_service").write_text("2.1.358\n")
        self.env = {**os.environ, "BANC": str(d), "DEPOT": str(self.vm), "ATTENTE_SANTE": "0", "OBSERVATION_SANTE": "0",
                    "PATH": f"{Path(__file__).parent / 'banc_maj'}:{os.environ['PATH']}",
                    "GIT_CONFIG_GLOBAL": "/dev/null", **{f"GIT_{r}_{c}": "banc@exemple.fr" for r in ("AUTHOR", "COMMITTER")
                                                         for c in ("NAME", "EMAIL")}}
        self.env.pop("COMPOSE_PROFILES", None)
        (self.amont / "docker-compose.yml").write_text("services\n")
        self.git("init", "-q", "-b", "main")
        self.v1 = self.publier("app/a.py", "1")
        subprocess.run(["git", "clone", "-q", self.amont, self.vm], check=True, env=self.env)
        for s in SERVICES:
            (d / "images" / f"img-{s}").write_text(f"v1-{s}\n")
            (d / "conteneurs" / s).write_text(f"v1-{s}\n")
        self.noter(self.v1)
        self.v2 = self.publier("app/claunote/migrations/0099_essai.sql", "SELECT 1;")

    def git(self, *a, depot=None) -> str:
        return subprocess.run(["git", *a], cwd=depot or self.amont, check=True, env=self.env, capture_output=True,
                              text=True).stdout.strip()

    def publier(self, fichier: str, texte: str) -> str:
        (self.amont / fichier).write_text(texte)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", fichier)
        return self.git("rev-parse", "HEAD")

    def noter(self, commit: str):
        for s in ("web", "worker", "lecture", "pronote", "caddy"):
            (self.maj / "construit" / s).write_text(commit + "\n")
            (self.maj / "construit" / f"{s}.image").write_text("")   # image construite à l'instant

    def panne(self, nom: str, oui: bool = True):
        (self.d / nom).write_text("") if oui else (self.d / nom).unlink()

    def pendant_la_construction(self, script: str):
        (self.d / "pendant").write_text(script)

    def lancer(self, action: str = "mettre_a_jour") -> dict:
        (self.d / "docker.log").write_text("")
        with open(self.d / "journal.log", "w") as j:   # un fichier, comme boucle.sh (un tube attendrait le battement)
            subprocess.run(["sh", str(self.vm / "infra/maj/action.sh"), action], cwd=self.vm, env=self.env, stdout=j,
                           stderr=subprocess.STDOUT, timeout=60)
        return json.loads((self.maj / "etat.json").read_text())

    def commandes(self) -> str:
        return (self.d / "docker.log").read_text()

    def copies(self) -> list[str]:
        return sorted(p.name for p in (self.maj / "sauvegardes").glob("*.dump"))

    def code(self) -> str:
        return self.git("rev-parse", "HEAD", depot=self.vm)


@pytest.fixture
def banc(tmp_path):
    return Banc(tmp_path)


def test_mise_a_jour_reussie(banc):
    e = banc.lancer()
    assert e["statut"] == "ok" and f"{banc.v1[:7]} → {banc.v2[:7]}" in e["message"] and e["retour"] is None
    assert banc.copies() == [f"avant-{banc.v2[:7]}.dump"] and banc.code() == banc.v2
    assert (banc.maj / "construit" / "web").read_text().strip() == banc.v2
    assert (banc.d / "conteneurs" / "web").read_text().strip() == "neuve-web"


def test_rien_de_neuf_aucune_copie_de_la_base(banc):
    banc.lancer()
    shutil.rmtree(banc.maj / "sauvegardes")
    e = banc.lancer()
    assert e["statut"] == "ok" and "rien de neuf" in e["message"]
    assert "pg_dump" not in banc.commandes() and "compose build" not in banc.commandes()


def test_base_copiee_meme_apres_un_premier_clic_rate(banc):
    """Le premier clic récupère le code puis échoue : au second, le code n'a plus rien de neuf, mais la base, si."""
    banc.panne("build_ko")
    e = banc.lancer()
    assert e["statut"] == "erreur" and "l'ancienne version tourne toujours" in e["message"] and banc.code() == banc.v2
    assert "pg_dump" not in banc.commandes()
    banc.panne("build_ko", False)
    e = banc.lancer()
    assert e["statut"] == "ok" and f"{banc.v1[:7]} → {banc.v2[:7]}" in e["message"]
    assert banc.copies() == [f"avant-{banc.v2[:7]}.dump"]


def test_retour_a_la_version_en_service_apres_un_premier_clic_rate(banc):
    banc.panne("build_ko")
    banc.lancer()
    banc.panne("build_ko", False)
    banc.panne("neuve_ko")
    e = banc.lancer()
    assert e["statut"] == "erreur" and f"La version {banc.v1[:7]} tourne de nouveau" in e["message"]
    assert (e["retour"]["de"], e["retour"]["vers"]) == (banc.v2[:7], banc.v1[:7])
    assert banc.code() == banc.v1 and (banc.d / "conteneurs" / "web").read_text().strip() == "v1-web"


def test_fichier_modifie_a_la_main_jamais_ecrase_par_le_retour(banc):
    banc.panne("neuve_ko")
    migration = banc.vm / "app/claunote/migrations/0099_essai.sql"
    banc.pendant_la_construction(f"echo 'à la main' >> {migration}")
    e = banc.lancer()
    assert "le code n'a pas pu revenir en arrière" in e["message"] and "à la main" in migration.read_text()
    assert (banc.d / "conteneurs" / "web").read_text().strip() == "v1-web"   # les anciennes images, elles, sont remises


def test_version_en_service_inconnue_base_copiee_par_prudence(banc):
    banc.git("pull", "-q", depot=banc.vm)   # code déjà là, et rien ne dit ce qui tourne
    (banc.maj / "construit" / "web").unlink()
    assert banc.lancer()["statut"] == "ok" and banc.copies() == [f"avant-{banc.v2[:7]}.dump"]


def test_version_en_service_hors_de_la_branche_jamais_reprise(banc):
    """Changée à la main vers une autre branche : y revenir déplacerait la branche courante vers un autre historique."""
    banc.git("checkout", "-q", "-b", "essai", depot=banc.vm)
    (banc.vm / "app/b.py").write_text("b")
    banc.git("add", "-A", depot=banc.vm)
    banc.git("commit", "-q", "-m", "essai", depot=banc.vm)
    banc.noter(banc.code())
    banc.git("checkout", "-q", "main", depot=banc.vm)
    banc.panne("neuve_ko")
    assert banc.lancer()["retour"]["vers"] == banc.v1[:7] and banc.code() == banc.v1


def test_copie_impossible_rien_n_est_redemarre(banc):
    banc.panne("pg_dump_ko")
    e = banc.lancer()
    assert e["statut"] == "erreur" and "Copie de la base impossible" in e["message"]
    assert "compose up" not in banc.commandes()


def test_conversion_de_la_base_ratee_retour_arriere_avec_la_raison(banc):
    """Passage à PostgreSQL 19 refusé (disque trop petit…) : « docker compose up » échoue, l'ancienne version repart, et la
    page Mise à jour dit pourquoi (le conteneur « conversion » et son journal, eux, partent avec le retour arrière)."""
    (banc.d / "conversion_ko").write_text("22/12 [0 s] ÉCHEC : pas assez de place : 2.0 Go libres, il en faut 7.0 Go.\n")
    e = banc.lancer()
    assert e["statut"] == "erreur" and "tourne de nouveau" in e["message"] and banc.code() == banc.v1
    assert "pas assez de place : 2.0 Go libres" in e["message"]
    assert (banc.d / "conteneurs" / "web").read_text().strip() == "v1-web"


def test_vieux_compte_rendu_de_conversion_ignore(banc):
    (banc.maj / "conversion.log").write_text("ÉCHEC : vieille histoire\n")
    os.utime(banc.maj / "conversion.log", (1, 1))
    banc.panne("up_ko")
    e = banc.lancer()
    assert "échec du redémarrage" in e["message"] and "vieille histoire" not in e["message"]


def test_pas_de_faux_retour_arriere_quand_rien_n_est_neuf(banc):
    banc.lancer()
    banc.panne("web_ko")
    e = banc.lancer()
    assert "Aucune version neuve installée" in e["message"] and not e["retour"]
    assert "rmi claunote-precedent/db:avant" in banc.commandes()   # rien ne reste mis de côté


@pytest.mark.parametrize("construction_ratee", [False, True])
def test_tunnel_coupe_pendant_la_mise_a_jour(banc, construction_ratee):
    (banc.maj / "tunnel_actif").write_text("oui")
    if construction_ratee:
        banc.panne("build_ko")
    banc.pendant_la_construction(f"rm -f {banc.maj}/tunnel_actif; echo oui > {banc.maj}/tunnel_relancer")
    e = banc.lancer()
    assert e["statut"] == ("erreur" if construction_ratee else "ok")
    assert not (banc.maj / "tunnel_relancer").exists()
    apres = banc.commandes().split("--profile tunnel stop cloudflared")
    assert len(apres) == 2 and "compose up" not in apres[1]   # arrêté, et rien ne le relance ensuite


def test_tunnel_allume_pendant_la_mise_a_jour(banc):
    banc.pendant_la_construction(f"echo oui > {banc.maj}/tunnel_actif; echo oui > {banc.maj}/tunnel_relancer")
    banc.lancer()
    # Le relais, dont dépend cloudflared, n'existe que dans ce profil
    assert "up -d --force-recreate cloudflared   [profils : tunnel]" in banc.commandes()


@pytest.mark.parametrize("construction_ratee", [False, True])
def test_modeles_locaux_eteints_pendant_la_mise_a_jour(banc, construction_ratee):
    """Mis en pause pour laisser la mémoire à la construction, ils ne doivent pas repartir à la fin."""
    (banc.d / "meminfo").write_text("MemAvailable: 1000000 kB\n")
    if construction_ratee:
        banc.panne("build_ko")
    banc.pendant_la_construction(f"echo oui > {banc.maj}/locaux_eteints")
    banc.lancer()
    assert banc.commandes().count("compose stop ollama lecture") == 2   # la pause, puis l'arrêt demandé
    assert "compose up -d ollama" not in banc.commandes()


def test_modeles_locaux_relances_apres_la_pause(banc):
    (banc.d / "meminfo").write_text("MemAvailable: 1000000 kB\n")
    banc.panne("build_ko")
    banc.lancer()
    assert "compose up -d ollama lecture" in banc.commandes()


def _downdetector(banc, image: bool = True):
    """Profil « downdetector » allumé dans le .env de la VM (lu par Docker ; le faux docker le prend dans l'environnement).
    Sans la ligne « profil_tunnel », qui efface cette variable pour laisser parler le .env."""
    action = banc.vm / "infra/maj/action.sh"
    action.write_text(action.read_text().replace("unset COMPOSE_PROFILES; return 0", "return 0"))
    banc.git("update-index", "--assume-unchanged", "infra/maj/action.sh", depot=banc.vm)
    banc.env["COMPOSE_PROFILES"] = "downdetector"
    if image:
        (banc.d / "images" / "img-flaresolverr").write_text("v1-flaresolverr\n")
        (banc.d / "conteneurs" / "flaresolverr").write_text("v1-flaresolverr\n")


def test_navigateur_de_downdetector_refait_chaque_semaine(banc):
    """Le Chromium de FlareSolverr prend les correctifs de Debian, puis n'est plus refait avant une semaine."""
    _downdetector(banc)
    e = banc.lancer()
    assert e["statut"] == "ok" and "flaresolverr" in e["message"]
    assert (banc.d / "conteneurs" / "flaresolverr").read_text().strip() == "neuve-flaresolverr"
    assert (banc.maj / "construit" / "flaresolverr.image").exists() and e["images_perimees"] == []
    banc.lancer()
    assert "compose build" not in banc.commandes()


def test_navigateur_de_downdetector_eteint_jamais_construit(banc):
    e = banc.lancer()
    assert e["statut"] == "ok" and "flaresolverr" not in banc.commandes()
    assert "flaresolverr" not in e["a_installer"] + e["images_perimees"]


def test_navigateur_de_downdetector_rate_la_mise_a_jour_continue(banc):
    """Service facultatif : Debian injoignable ne doit pas priver le site de sa mise à jour. Nouvel essai la fois d'après."""
    _downdetector(banc)
    banc.panne("build_ko_flaresolverr")
    e = banc.lancer()
    assert e["statut"] == "ok" and "flaresolverr" not in e["message"]
    assert (banc.d / "conteneurs" / "web").read_text().strip() == "neuve-web"
    assert (banc.d / "conteneurs" / "flaresolverr").read_text().strip() == "v1-flaresolverr"
    assert e["images_perimees"] == ["flaresolverr"]
    banc.panne("build_ko_flaresolverr", False)
    assert banc.lancer()["images_perimees"] == []
    assert (banc.d / "conteneurs" / "flaresolverr").read_text().strip() == "neuve-flaresolverr"


def test_navigateur_de_downdetector_rate_sans_image_d_avant(banc):
    """Rien à garder en service : « up » le construirait de nouveau et échouerait, donc on s'arrête avant."""
    _downdetector(banc, image=False)
    banc.panne("build_ko_flaresolverr")
    e = banc.lancer()
    assert e["statut"] == "erreur" and "construction de flaresolverr" in e["message"]


def test_claude_code_neuf_essaye_avant_le_redemarrage(banc):
    e = banc.lancer()
    c = banc.commandes()
    assert e["statut"] == "ok" and not e.get("claude") and "Claude Code" not in e["message"]
    assert c.count("essai_claude") == 1 and c.index("essai_claude") < c.index("compose up")
    assert (banc.d / "claude_en_service").read_text().strip() == "2.1.400"


def test_claude_code_qui_refuse_le_forfait_l_ancienne_version_est_gardee(banc):
    """Le reste est mis à jour quand même (correctifs de sécurité), worker compris, et la version suivante est réessayée."""
    (banc.d / "claude_ko").write_text("2.1.400")
    e = banc.lancer()
    assert e["statut"] == "ok" and "Claude Code reste en version 2.1.358" in e["message"] and banc.code() == banc.v2
    assert (e["claude"]["gardee"], e["claude"]["refusee"]) == ("2.1.358", "2.1.400") and "Not logged in" in e["claude"]["raison"]
    assert (banc.d / "conteneurs" / "web").read_text().strip() == "neuve-web"
    assert [(banc.d / f"claude_image_{s}").read_text().strip() for s in ("web", "worker")] == ["2.1.358"] * 2
    banc.noter(banc.v1)   # une nouvelle mise à jour, avec une version corrigée
    (banc.d / "claude_neuf").write_text("2.1.401")
    e = banc.lancer()
    assert e["statut"] == "ok" and e["claude"] is None and (banc.d / "claude_en_service").read_text().strip() == "2.1.401"


@pytest.mark.parametrize("panne, essais", [("toutes", 2), ("panne", 1)])
def test_claude_injoignable_ou_jeton_expire_la_mise_a_jour_continue(banc, panne, essais):
    """Aucune version ne répond : ce n'est pas la faute de la neuve, la mise à jour ne doit pas l'accuser ni s'arrêter."""
    (banc.d / "claude_ko").write_text(panne)
    e = banc.lancer()
    assert e["statut"] == "ok" and not e.get("claude") and banc.commandes().count("essai_claude") == essais
    assert (banc.d / "claude_en_service").read_text().strip() == "2.1.400"
    assert (banc.d / "claude_image_worker").read_text().strip() == "2.1.400"


def test_meme_version_de_claude_code_aucun_appel(banc):
    (banc.d / "claude_neuf").write_text("2.1.358")
    assert banc.lancer()["statut"] == "ok" and "essai_claude" not in banc.commandes()
