"""Assistant d'installation et Réglages → Installation : secrets chiffrés, jamais réaffichés, appliqués tout de suite."""
import os
import stat

import pytest

from claunote import agent, db, installation, main, maj, reglages
from tests.test_comptes import _creer, _inviter
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from tests.conftest import patcher_site

JETON_CLAUDE = "sk-ant-oat01-" + "x" * 40


@pytest.fixture
def base_reglages(monkeypatch, tmp_path):
    """Table reglages en mémoire, clé et jeton du tunnel dans un dossier jetable, variables remises à la fin."""
    lignes = {}
    monkeypatch.setattr(reglages, "CLE", tmp_path / "secrets" / "claunote.key")
    monkeypatch.setattr(reglages, "JETON_TUNNEL", tmp_path / "tunnel" / "token")
    monkeypatch.setattr(db, "reglages", lambda: [dict(cle=k, **v) for k, v in sorted(lignes.items())])
    monkeypatch.setattr(db, "reglage_ecrire", lambda cle, valeur, chiffre, compte_id: lignes.update(
        {cle: {"valeur": valeur, "chiffre": chiffre, "maj_le": None, "maj_par": compte_id}}))
    monkeypatch.setattr(db, "reglage_effacer", lambda cle: lignes.pop(cle, None))
    for r in reglages.CATALOGUE:
        monkeypatch.setenv(r.cle, "")   # posée puis retirée : sans ça, une variable absente au départ n'est pas remise à la fin
        monkeypatch.delenv(r.cle)
    patcher_site(monkeypatch, "INBOX_ID", main.INBOX_ID)
    monkeypatch.setattr(main, "ETUDES_ID", main.ETUDES_ID)
    monkeypatch.setattr(agent, "ENV_FORFAIT", agent.ENV_FORFAIT)
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    return lignes


def test_secret_chiffre_avec_une_cle_hors_de_la_base(base_reglages, tmp_path):
    reglages.ecrire("CLAUDE_CODE_OAUTH_TOKEN", JETON_CLAUDE, 1)
    ligne = base_reglages["CLAUDE_CODE_OAUTH_TOKEN"]
    assert ligne["chiffre"] and JETON_CLAUDE not in ligne["valeur"]
    assert stat.S_IMODE(os.stat(reglages.CLE).st_mode) == 0o600
    assert reglages.valeurs()["CLAUDE_CODE_OAUTH_TOKEN"] == JETON_CLAUDE
    assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == JETON_CLAUDE
    # Une copie de la base sans la clé ne suffit pas : autre clé, secret illisible (et signalé)
    reglages.CLE.unlink()
    assert reglages.valeurs() == {}
    assert reglages.etat()["CLAUDE_CODE_OAUTH_TOKEN"]["illisible"]
    # Jamais la valeur d'un secret pour une page ; les réglages ordinaires, si
    reglages.ecrire("KDRIVE_ID", "12345", 1)
    e = reglages.etat()
    assert e["CLAUDE_CODE_OAUTH_TOKEN"]["valeur"] is None and e["KDRIVE_ID"]["valeur"] == "12345"
    reglages.ecrire("KDRIVE_ID", "", 1)   # vide : retiré de la base, le .env reprend la main
    assert "KDRIVE_ID" not in base_reglages and "KDRIVE_ID" not in os.environ


def test_jeton_du_tunnel_dans_un_fichier_pour_cloudflared(base_reglages):
    reglages.ecrire("CLOUDFLARE_TUNNEL_TOKEN", "eyJ-tunnel", 1)
    assert reglages.JETON_TUNNEL.read_text() == "eyJ-tunnel"
    reglages.ecrire("CLOUDFLARE_TUNNEL_TOKEN", None, 1)
    assert not reglages.JETON_TUNNEL.exists()


def test_installation_existante_jamais_d_assistant(client):
    assert client.etat["installation"] == "faite"   # 8 documents : rien d'imposé
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] != "/installation"


def test_installation_neuve_ouvre_l_assistant(client, base_reglages, monkeypatch):
    client.etat.pop("installation")
    monkeypatch.setattr(db, "nb_documents", lambda: 0)
    installation.detecter()
    assert client.etat["installation"] == "a_faire"
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/installation"
    page = client.get("/installation/disque").text
    assert "Espace disque" in page and "Je règlerai plus tard" in page
    r = client.post("/installation/disque", data={"action": "enregistrer"}, follow_redirects=False)
    assert r.headers["location"] == "/installation/compte"
    r = client.post("/installation/fin", data={"action": "quitter"}, follow_redirects=False)
    assert r.headers["location"] == "/" and client.etat["installation"] == "faite"


def test_compte_admin_mot_de_passe_obligatoire_si_par_defaut(client, base_reglages, faux_comptes):
    faux_comptes.comptes[1]["mdp_defaut"] = True
    r = client.post("/installation/compte", data={"identifiant": "anto", "mot_de_passe": "", "contact": ""})
    assert r.status_code == 400 and "au moins 12" in r.text
    r = client.post("/installation/compte", data={"identifiant": "anto", "mot_de_passe": "un-vrai-mot-de-passe",
                                                  "confirmation": "un-vrai-mot-de-passe", "contact": "moi@exemple.fr"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/installation/stockage"
    assert faux_comptes.comptes[1]["identifiant"] == "anto" and not faux_comptes.comptes[1]["mdp_defaut"]
    assert os.environ["CLAUNOTE_CONTACT"] == "moi@exemple.fr"
    assert client.get("/installation/stockage").status_code == 200   # toujours connecté sur cet appareil


def test_claude_enregistre_chiffre_et_jamais_reaffiche(client, base_reglages):
    r = client.post("/installation/claude", data={"claude_token": "pas-un-jeton"})
    assert r.status_code == 400 and "sk-ant-" in r.text
    r = client.post("/installation/claude", data={"claude_token": JETON_CLAUDE}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/installation/cloudflare"
    assert base_reglages["CLAUDE_CODE_OAUTH_TOKEN"]["chiffre"]
    assert agent.ENV_FORFAIT["CLAUDE_CODE_OAUTH_TOKEN"] == JETON_CLAUDE   # utilisé dès le prochain appel
    for page in ("/installation/claude", "/reglages/installation"):
        texte = client.get(page).text
        assert JETON_CLAUDE not in texte and "laisse vide pour le garder" in texte
    # Laissé vide : le jeton enregistré est gardé
    client.post("/installation/claude", data={"claude_token": "", "retour": "reglages"})
    assert reglages.valeurs()["CLAUDE_CODE_OAUTH_TOKEN"] == JETON_CLAUDE


def test_sans_claude_passe_en_local(client, base_reglages):
    r = client.post("/installation/claude", data={"action": "sans_claude"})
    assert r.status_code == 200 and "modèles locaux" in r.text and client.etat["analyse_locale"] == "toujours"


def test_kdrive_teste_avant_d_enregistrer(client, base_reglages, monkeypatch):
    essais = []
    monkeypatch.setattr(reglages, "tester_kdrive", lambda jeton, drive, *ids: essais.append((jeton, drive, ids)) or (
        (False, "kDrive refuse : 401", []) if jeton == "faux" else (True, "Connexion à kDrive réussie.", [])))
    monkeypatch.setattr(reglages, "creer_dossiers_kdrive", lambda jeton, drive: (501, 502))
    donnees = {"stockage": "kdrive", "kdrive_token": "faux", "kdrive_id": "42", "kdrive_etudes_id": "7",
               "kdrive_inbox_id": "8"}
    r = client.post("/installation/stockage", data=donnees)
    assert r.status_code == 400 and "été enregistré" in r.text and "KDRIVE_TOKEN" not in base_reglages
    assert client.post("/installation/stockage", data={**donnees, "kdrive_id": "abc"}).status_code == 400
    r = client.post("/installation/stockage", data={**donnees, "kdrive_token": "bon-jeton", "kdrive_etudes_id": "",
                                                    "kdrive_inbox_id": "", "action": "creer_dossiers"})
    assert r.status_code == 200 and "Claunote/Etudes" in r.text
    assert main.INBOX_ID == 502 and main.ETUDES_ID == 501 and reglages.kdrive_configure()
    assert base_reglages["KDRIVE_TOKEN"]["chiffre"] and "bon-jeton" not in r.text
    # Déjà des documents (8) : changer de stockage les rendrait introuvables
    r = client.post("/installation/stockage", data={**donnees, "stockage": "local", "kdrive_token": ""})
    assert r.status_code == 400 and "introuvables" in r.text


def test_fichiers_sur_la_vm(client, base_reglages, monkeypatch, tmp_path):
    monkeypatch.setattr(db, "nb_documents", lambda: 0)
    monkeypatch.setenv("FICHIERS_DIR", str(tmp_path / "fichiers"))
    ids = {}
    monkeypatch.setattr(db, "fichier_local_id", lambda chemin: ids.setdefault(chemin, 10**12 + len(ids)))
    r = client.post("/installation/stockage", data={"stockage": "local"}, follow_redirects=False)
    assert r.status_code == 303 and os.environ["STOCKAGE"] == "local" and reglages.stockage_pret()
    assert (tmp_path / "fichiers" / "Inbox").is_dir() and main.INBOX_ID == ids["Inbox"]
    # Les deux : la VM + une copie sur kDrive, sans dossier inbox kDrive
    monkeypatch.setattr(reglages, "tester_kdrive", lambda jeton, drive, *ids_: (True, "Connexion à kDrive réussie.", []))
    r = client.post("/installation/stockage", data={"stockage": "les_deux", "kdrive_token": "jeton", "kdrive_id": "42",
                                                    "kdrive_etudes_id": "7", "retour": "reglages"})
    assert r.status_code == 200 and "copie de sauvegarde" in r.text and reglages.stockage_pret()
    assert "KDRIVE_INBOX_ID" not in base_reglages and base_reglages["KDRIVE_ETUDES_ID"]["valeur"] == "7"


def test_cloudflare_allume_le_tunnel_par_le_service_maj(client, base_reglages, monkeypatch):
    assert client.post("/installation/cloudflare", data={"pays": "France"}).status_code == 400
    assert client.post("/installation/cloudflare", data={"pays": "FR", "tunnel": "1"}).status_code == 400   # sans jeton
    demandes = []
    monkeypatch.setattr(maj, "present", lambda: True)
    monkeypatch.setattr(maj, "demander", demandes.append)
    r = client.post("/installation/cloudflare", data={"pays": "fr, be", "tunnel": "1", "tunnel_token": "eyJ-t",
                                                      "retour": "reglages"})
    assert r.status_code == 200 and "Le tunnel démarre" in r.text and demandes == ["verifier"]
    assert maj.tunnel_actif() and (maj.DOSSIER / maj.TUNNEL_RELANCER).exists()
    assert os.environ["CLAUNOTE_PAYS"] == "FR,BE" and reglages.JETON_TUNNEL.read_text() == "eyJ-t"
    assert any(j["type"] == "reglage" for j in client.journal)   # noté au journal de sécurité, avec alerte


def test_reserve_a_l_admin(client, base_reglages):
    invite, _ = _creer(_inviter(client))
    for page in ("/installation/claude", "/reglages/installation"):
        assert invite.get(page).status_code == 403
    assert invite.post("/installation/claude", data={"claude_token": JETON_CLAUDE}).status_code == 403
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in base_reglages


def test_tunnel_du_env_affiche_et_jamais_eteint_a_moitie(client, base_reglages, monkeypatch):
    monkeypatch.setenv("COMPOSE_PROFILES", "tunnel")
    monkeypatch.setenv("CLOUDFLARE_TUNNEL_TOKEN", "eyJ-env")
    page = client.get("/reglages/installation").text
    assert 'name="tunnel" value="1" checked' in page and "c'est là qu'il s'éteint" in page
    r = client.post("/installation/cloudflare", data={"pays": "BE", "retour": "reglages"})
    assert r.status_code == 400 and "docker compose --profile tunnel stop cloudflared" in r.text and not base_reglages
    r = client.post("/installation/cloudflare", data={"pays": "BE", "tunnel": "1", "retour": "reglages"})
    assert r.status_code == 200 and base_reglages["CLAUNOTE_PAYS"]["valeur"] == "BE"
    assert not (maj.DOSSIER / maj.TUNNEL_RELANCER).exists()   # rien à relancer


def test_acces_par_internet_tout_ou_rien(client, base_reglages, monkeypatch):
    """Une erreur sur une partie du formulaire : rien n'est enregistré, pas même les parties justes."""
    from claunote import cloudflare, turnstile
    monkeypatch.setattr(cloudflare, "tester", lambda *a: ("ok", "Supervision en marche."))
    monkeypatch.setattr(turnstile, "tester", lambda *a: ("ok", "Clé acceptée."))
    cle = "0x4AAAAAAAabcdefghijklmn"
    donnees = {"pays": "FR", "cf_jeton": "a" * 40, "cf_zone": "b" * 32, "turnstile_site": cle, "turnstile_secret": cle,
               "tunnel": "1", "retour": "reglages"}
    r = client.post("/installation/cloudflare", data=donnees)
    assert r.status_code == 400 and "Pour allumer le tunnel" in r.text and not base_reglages
    r = client.post("/installation/cloudflare", data={**donnees, "tunnel": ""})
    assert r.status_code == 200 and "Supervision en marche." in r.text and "Clé acceptée." in r.text
    assert set(base_reglages) == {"CLAUNOTE_PAYS", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ZONE_ID", "TURNSTILE_SITE_KEY",
                                  "TURNSTILE_SECRET_KEY"}


def test_reglage_vide_la_valeur_du_env_revient_tout_de_suite(client, base_reglages, monkeypatch):
    """Avant : retiré du site jusqu'au redémarrage, puis de retour. Le captcha du .env reste allumé, et la page le dit."""
    monkeypatch.setattr(reglages, "_DU_ENV", {"TURNSTILE_SITE_KEY": "0xDuEnv", "TURNSTILE_SECRET_KEY": "0xSecretDuEnv"})
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "0xSecretDuEnv")
    reglages.ecrire("TURNSTILE_SITE_KEY", "0xDuSite", 1)
    r = client.post("/installation/cloudflare", data={"pays": "FR", "turnstile_site": "", "retour": "reglages"})
    assert os.environ["TURNSTILE_SITE_KEY"] == "0xDuEnv" and "TURNSTILE_SITE_KEY" not in base_reglages
    assert "Le captcha reste allumé" in r.text
    # Le worker se relance avec le .env seul : un réglage effacé sur le site ne survit pas dans son environnement
    monkeypatch.setenv("BLUESKY_IDENTIFIANT", "efface.bsky.social")
    env = reglages.env_d_origine()
    assert "BLUESKY_IDENTIFIANT" not in env and env["TURNSTILE_SITE_KEY"] == "0xDuEnv" and env["PATH"] == os.environ["PATH"]


@pytest.mark.parametrize("tout_vider", [False, True])
def test_demarrage_avec_le_env_d_exemple(tout_vider, tmp_path):
    """Un .env copié de .env.example (kDrive vide, à régler sur le site), ou dont une valeur a été vidée : tout démarre."""
    import subprocess
    import sys
    from pathlib import Path
    app = Path(__file__).resolve().parents[1]
    lignes = [l for l in (app.parent / ".env.example").read_text().splitlines() if l and not l.startswith("#")]
    env = {k: "" if tout_vider else v for k, _, v in (l.partition("=") for l in lignes)}
    assert env["KDRIVE_INBOX_ID"] == "" and len(env) > 40
    r = subprocess.run([sys.executable, "-c", "import claunote.main, claunote.worker"], cwd=app, capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CACHE_DIR": str(tmp_path), **env})
    assert r.returncode == 0, r.stderr[-2000:]
