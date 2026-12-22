"""Réglages de l'installation choisis sur le site (assistant d'installation, puis Réglages → Configuration du site).

    page web (admin) ──► reglages.ecrire() ──► table reglages (secrets chiffrés, jamais réaffichés)
    démarrage du site et du worker ──► charger_dans_env() : la base passe avant le .env

Les secrets (jeton Claude, jeton kDrive, jeton du tunnel Cloudflare, clé secrète Turnstile,
jeton de supervision Cloudflare) sont chiffrés (Fernet : AES + HMAC) avec
une clé gardée HORS de la base, dans le volume Docker `secrets` (fichier /secrets/claunote.key) : une copie de
la base seule ne suffit pas à les lire. Un secret enregistré n'est jamais renvoyé au navigateur.

Ce qui est déjà dans le .env continue de marcher : un réglage absent de la base garde sa valeur du .env.
"""
import datetime as dt
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from claunote import modeles

CLE = Path(os.environ.get("CLAUNOTE_CLE") or "/secrets/claunote.key")
JETON_TUNNEL = Path(os.environ.get("CLAUNOTE_JETON_TUNNEL") or "/tunnel/token")   # lu par cloudflared


@dataclass(frozen=True)
class Reglage:
    cle: str
    libelle: str
    groupe: str
    secret: bool = False
    aide: str = ""


CATALOGUE = [
    Reglage("STOCKAGE", "Où sont les fichiers", "stockage", aide="kdrive, local ou les_deux"),
    Reglage("KDRIVE_TOKEN", "Jeton API Infomaniak (scope « drive »)", "stockage", secret=True,
            aide="manager.infomaniak.com → Mon profil → Jetons API → Créer un jeton, scope « drive »"),
    Reglage("KDRIVE_ID", "Numéro du kDrive", "stockage", aide="le nombre après /drive/ dans l'adresse de kDrive"),
    Reglage("KDRIVE_ETUDES_ID", "Dossier des cours rangés", "stockage"),
    Reglage("KDRIVE_INBOX_ID", "Dossier inbox (scans à analyser)", "stockage"),
    Reglage("CLAUDE_CODE_OAUTH_TOKEN", "Jeton du forfait Claude", "claude", secret=True,
            aide="sur un ordinateur avec Claude Code : claude setup-token (valable 1 an)"),
    Reglage("CLOUDFLARE_TUNNEL_TOKEN", "Jeton du tunnel Cloudflare", "cloudflare", secret=True,
            aide="Zero Trust → Réseaux → Tunnels → ton tunnel → jeton"),
    Reglage("TURNSTILE_SITE_KEY", "Captcha Turnstile : clé du site", "cloudflare",
            aide="dash.cloudflare.com → Turnstile → Ajouter un widget → « Clé du site » (vide = pas de captcha)"),
    Reglage("TURNSTILE_SECRET_KEY", "Captcha Turnstile : clé secrète", "cloudflare", secret=True,
            aide="même widget → « Clé secrète »"),
    Reglage("CLOUDFLARE_API_TOKEN", "Supervision : jeton API Cloudflare (lecture seule)", "cloudflare", secret=True,
            aide="dash.cloudflare.com → Mon profil → Jetons API → Créer un jeton personnalisé : "
                 "Zone · Analytics · Lecture (+ Compte · Account Analytics · Lecture pour Turnstile)"),
    Reglage("CLOUDFLARE_ZONE_ID", "Supervision : identifiant de zone", "cloudflare",
            aide="ton domaine → Vue d'ensemble → colonne de droite « API » → ID de zone (32 caractères)"),
    Reglage("CLOUDFLARE_ACCOUNT_ID", "Supervision : identifiant de compte (facultatif, pour Turnstile)", "cloudflare",
            aide="même endroit → ID de compte ; vide = pas de chiffres Turnstile"),
    Reglage("CLOUDFLARE_RADAR_TOKEN", "Cloudflare Radar : jeton (lecture seule)", "pannes", secret=True,
            aide="dash.cloudflare.com → Mon profil → Jetons API → Créer un jeton personnalisé : "
                 "Compte · Radar · Lecture (vide = le jeton de supervision s'il a ce droit)"),
    Reglage("BLUESKY_IDENTIFIANT", "Bluesky : identifiant du compte", "pannes",
            aide="ton pseudo (ex. moi.bsky.social) ; vide = recherche sans compte, souvent refusée"),
    Reglage("BLUESKY_MOT_DE_PASSE", "Bluesky : mot de passe d'application", "pannes", secret=True,
            aide="bsky.app → Réglages → Confidentialité et sécurité → Mots de passe d'application → Ajouter "
                 "(jamais ton vrai mot de passe)"),
    Reglage("CLAUNOTE_PAYS", "Pays acceptés par Internet", "cloudflare", aide="codes à 2 lettres séparés par des virgules (FR,BE), ou * pour tous"),
    Reglage("CLAUNOTE_CONTACT", "Contact affiché dans les mentions légales", "compte"),
]
PAR_CLE = {r.cle: r for r in CATALOGUE}
# Valeurs du .env, retenues avant que charger_dans_env() ne les recouvre : un réglage vidé sur le site y revient
_DU_ENV = {cle: os.environ[cle] for cle in PAR_CLE if cle in os.environ}
STOCKAGES = {"kdrive": "kDrive (Infomaniak)", "local": "Sur la VM", "les_deux": "Les deux (VM + copie kDrive)"}
# L'adresse du site (CLAUNOTE_HOTE) reste dans le .env : Caddy la lit au démarrage pour son certificat HTTPS.


# --- Chiffrement ----------------------------------------------------------------------

class CleIndisponible(RuntimeError):
    pass


def _fernet() -> Fernet:
    try:
        if not CLE.exists():
            CLE.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(CLE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
        return Fernet(CLE.read_bytes().strip())
    except FileExistsError:   # créée au même moment par l'autre service
        return Fernet(CLE.read_bytes().strip())
    except (OSError, ValueError) as e:
        raise CleIndisponible(f"clé de chiffrement illisible ({CLE}) : volume « secrets » monté ? ({e})") from e


def chiffrer(texte: str) -> str:
    return _fernet().encrypt(texte.encode()).decode()


def dechiffrer(texte: str) -> str | None:
    try:
        return _fernet().decrypt(texte.encode()).decode()
    except (InvalidToken, CleIndisponible):
        return None


# --- Lecture, écriture ----------------------------------------------------------------

# --- Fichiers chiffrés (sauvegarde nocturne de la base sur kDrive) -------------------------------------------
# Même clé que les jetons (volume secrets, jamais sur kDrive), lue par morceaux : une base de plusieurs centaines
# de Mo ne passe jamais entière en mémoire. Format : ENTETE_CHIFFRE, sel (16 octets), puis des blocs
# [longueur 4 octets][nonce 12 octets][données AES-256-GCM + étiquette 16 octets] ; la clé AES vient de la clé du
# site et du sel (HKDF-SHA256). Le numéro de bloc et « dernier bloc » sont authentifiés : un bloc retiré, déplacé
# ou un fichier tronqué est refusé.
ENTETE_CHIFFRE = b"CLAUNOTE-CHIFFRE-1\n"
_BLOC = 4 * 1024 * 1024


def _cle_fichier(sel: bytes, cle_site: bytes | None = None) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    if cle_site is None:
        _fernet()   # crée la clé si besoin, message clair si le volume manque
        cle_site = CLE.read_bytes().strip()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=sel, info=b"claunote sauvegarde").derive(cle_site)


def _associe(n: int, dernier: bool) -> bytes:
    return n.to_bytes(8, "big") + (b"\x01" if dernier else b"\x00")


def chiffrer_fichier(source: Path, dest: Path, cle_site: bytes | None = None) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    sel = os.urandom(16)
    aes = AESGCM(_cle_fichier(sel, cle_site))
    with open(source, "rb") as e, open(dest, "wb") as s:
        s.write(ENTETE_CHIFFRE + sel)
        bloc, n = e.read(_BLOC), 0
        while True:
            suivant = e.read(_BLOC) if bloc else b""
            nonce = os.urandom(12)
            donnees = aes.encrypt(nonce, bloc, _associe(n, not suivant))
            s.write(len(donnees).to_bytes(4, "big") + nonce + donnees)
            if not suivant:
                return
            bloc, n = suivant, n + 1


def dechiffrer_fichier(source: Path, dest: Path, cle_site: bytes | None = None) -> None:
    """ValueError si le fichier n'est pas une sauvegarde chiffrée de ce site ou s'il a été modifié."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    with open(source, "rb") as e, open(dest, "wb") as s:
        if e.read(len(ENTETE_CHIFFRE)) != ENTETE_CHIFFRE:
            raise ValueError("pas une sauvegarde chiffrée par Claunote")
        aes = AESGCM(_cle_fichier(e.read(16), cle_site))
        n = 0
        while True:
            longueur = e.read(4)
            if len(longueur) < 4:
                raise ValueError("sauvegarde tronquée (dernier morceau manquant)")
            nonce, donnees = e.read(12), e.read(int.from_bytes(longueur, "big"))
            for dernier in (False, True):
                try:
                    s.write(aes.decrypt(nonce, donnees, _associe(n, dernier)))
                    break
                except InvalidTag:
                    continue
            else:
                raise ValueError("mauvaise clé (volume secrets d'une autre installation ?) ou fichier modifié")
            if dernier:
                if e.read(1):
                    raise ValueError("données en trop après la fin de la sauvegarde")
                return
            n += 1


def _db():
    from claunote import db   # import tardif : claunote/__init__ charge les réglages avant tout le reste
    return db


def ecrire(cle: str, valeur: str | None, compte_id: int | None = None):
    """None ou vide : le réglage est retiré de la base (le .env reprend la main)."""
    r = PAR_CLE[cle]
    valeur = (valeur or "").strip()
    if not valeur:
        _db().reglage_effacer(cle)
    else:
        _db().reglage_ecrire(cle, chiffrer(valeur) if r.secret else valeur, r.secret, compte_id)
    if valeur or cle in _DU_ENV:   # vidé : la valeur du .env tout de suite, comme après un redémarrage
        os.environ[cle] = valeur or _DU_ENV[cle]
    else:
        os.environ.pop(cle, None)
    if cle == "CLOUDFLARE_TUNNEL_TOKEN":
        ecrire_jeton_tunnel(valeur)


def valeurs() -> dict[str, str]:
    """Réglages de la base, déchiffrés (pour le serveur seulement, jamais pour une page)."""
    sortie = {}
    for ligne in _db().reglages():
        v = dechiffrer(ligne["valeur"]) if ligne["chiffre"] else ligne["valeur"]
        if v is not None:
            sortie[ligne["cle"]] = v
    return sortie


def etat() -> dict[str, dict]:
    """Pour les pages : d'où vient chaque réglage et quand il a changé, sans jamais la valeur d'un secret."""
    en_base = {ligne["cle"]: ligne for ligne in _db().reglages()}
    sortie = {}
    for r in CATALOGUE:
        ligne = en_base.get(r.cle)
        present = bool(ligne) or bool(os.environ.get(r.cle))
        sortie[r.cle] = {
            "reglage": r, "present": present, "source": "site" if ligne else ("env" if present else None),
            "maj_le": ligne["maj_le"] if ligne else None,
            "valeur": None if r.secret else ((ligne or {}).get("valeur") or os.environ.get(r.cle) or ""),
            "illisible": bool(ligne and ligne["chiffre"] and dechiffrer(ligne["valeur"]) is None)}
    return sortie


def charger_dans_env() -> int:
    """Au démarrage : les réglages du site remplacent ceux du .env. Renvoie combien ont été chargés."""
    v = valeurs()
    os.environ.update(v)
    return len(v)


def env_d_origine() -> dict[str, str]:
    """L'environnement sans les réglages du site : le worker qui se relance ne garde pas un réglage effacé depuis."""
    return {k: v for k, v in os.environ.items() if k not in PAR_CLE} | _DU_ENV


def stockage() -> str:
    s = (os.environ.get("STOCKAGE") or "").strip()
    return s if s in STOCKAGES else "kdrive"


def kdrive_configure() -> bool:
    return all(os.environ.get(k) for k in ("KDRIVE_TOKEN", "KDRIVE_ID", "KDRIVE_ETUDES_ID", "KDRIVE_INBOX_ID"))


def copie_kdrive_configuree() -> bool:
    """« Les deux » : la copie de sauvegarde n'a besoin que du jeton, du kDrive et d'un dossier."""
    return all(os.environ.get(k) for k in ("KDRIVE_TOKEN", "KDRIVE_ID", "KDRIVE_ETUDES_ID"))


def stockage_pret() -> bool:
    """Le worker peut-il travailler ? Sur la VM : toujours ; avec kDrive : une fois kDrive réglé."""
    s = stockage()
    return True if s == "local" else copie_kdrive_configuree() if s == "les_deux" else kdrive_configure()


def dossiers() -> tuple[int, int]:
    """(cours rangés, inbox) du stockage choisi : numéros kDrive, ou ceux des dossiers de la VM."""
    if stockage() in ("local", "les_deux"):
        from claunote.stockage_local import Local
        return Local.from_env().racines()
    return int(os.environ.get("KDRIVE_ETUDES_ID") or 0), int(os.environ.get("KDRIVE_INBOX_ID") or 0)


# --- Cloudflare : le jeton dans un fichier lu par cloudflared (--token-file) --------------

def ecrire_jeton_tunnel(jeton: str):
    try:
        JETON_TUNNEL.parent.mkdir(parents=True, exist_ok=True)
        if jeton:
            tmp = JETON_TUNNEL.with_suffix(".tmp")
            tmp.write_text(jeton)
            os.chmod(tmp, 0o644)   # cloudflared tourne sans être root ; le volume n'est monté que chez lui et ici
            tmp.replace(JETON_TUNNEL)
        else:
            JETON_TUNNEL.unlink(missing_ok=True)
    except OSError as e:
        raise CleIndisponible(f"jeton du tunnel non écrit ({JETON_TUNNEL}) : volume « tunnel » monté ? ({e})") from e


# --- Tests de connexion (boutons « Tester ») -------------------------------------------

def tester_kdrive(jeton: str, drive_id: str, *ids: int) -> tuple[bool, str, list[dict]]:
    """(ok, message, dossiers à la racine du kDrive) ; vérifie aussi que les dossiers donnés existent."""
    from claunote.kdrive import KDrive
    try:
        kd = KDrive(jeton, drive_id)
        racine = [i for i in kd.list_dir(1) if i.get("type") == "dir"]
        noms = [kd.stat(i).get("name", "?") for i in ids if i]
    except Exception as e:   # jeton refusé, numéro faux, réseau
        return False, f"kDrive refuse : {str(e)[:200]}", []
    dossiers = f" Dossiers : {', '.join(noms)}." if noms else ""
    return True, f"Connexion à kDrive réussie.{dossiers}", racine


def creer_dossiers_kdrive(jeton: str, drive_id: str) -> tuple[int, int]:
    """Crée Claunote/Etudes et Claunote/Inbox à la racine du kDrive (ou les retrouve) : (études, inbox)."""
    from claunote.kdrive import KDrive
    kd = KDrive(jeton, drive_id)
    return kd.ensure_path(1, ["Claunote", "Etudes"]), kd.ensure_path(1, ["Claunote", "Inbox"])


def tester_claude(jeton: str) -> tuple[bool, str]:
    """Le plus petit appel possible (Haiku, une ligne) avec ce jeton. Aucun crédit acheté, jamais de clé API."""
    from claunote.agent import env_claude   # import tardif : agent lit les réglages
    env = {**env_claude(), "CLAUDE_CODE_OAUTH_TOKEN": jeton}   # jamais les autres secrets de .env
    try:
        p = subprocess.run(["claude", "-p", "Réponds seulement : OK", "--model", modeles.identifiant("haiku"),
                            "--output-format", "text"],
                           cwd=tempfile.gettempdir(), env=env, capture_output=True, text=True, timeout=90)
    except FileNotFoundError:
        return False, "Claude Code n'est pas installé dans le conteneur (image à reconstruire)."
    except subprocess.TimeoutExpired:
        return False, "Claude ne répond pas (90 s)."
    if p.returncode == 0 and p.stdout.strip():
        return True, "Claude répond : le jeton marche."
    return False, f"Claude refuse : {(p.stdout + p.stderr).strip()[:200] or f'code {p.returncode}'}"


def maintenant() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


if __name__ == "__main__":
    # Restaurer une sauvegarde kDrive : python -m claunote.reglages dechiffrer claunote-AAAA-MM-JJ.dump.chiffre b.dump
    import sys
    if len(sys.argv) == 4 and sys.argv[1] == "dechiffrer":
        dechiffrer_fichier(Path(sys.argv[2]), Path(sys.argv[3]))
        print(f"déchiffré : {sys.argv[3]}")
    else:
        sys.exit("usage : python -m claunote.reglages dechiffrer <sauvegarde.dump.chiffre> <sortie.dump>")
