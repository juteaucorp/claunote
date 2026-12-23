"""Pronote : client du service interne `pronote` (Pawnote) et petites règles métier.

Chaque compte relie SON Pronote (le service garde un jeton par compte) : ses contrôles, ses notes, son emploi du
temps et ses alertes sont rangés chez lui (row-level security), ses réglages d'état sous des clés à lui (cle()).
L'admin d'origine (compte 1) garde les fichiers et les clés d'avant.

Le service Node fait la connexion ; ici on range ce qu'il renvoie et on relie
les matières Pronote (« CULTURE ECONOMIQUE, JURIDIQUE ET MANAGERIALE ») aux
matières des cours classés (« CEJM »).
"""
import base64
import datetime as dt
import functools
import hashlib
import html
import os
import re
import secrets
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from rapidfuzz import fuzz, process

from claunote import db, emploi_du_temps, rendus
from claunote.agent import NIVEAUX

URL = os.environ.get("PRONOTE_URL", "http://pronote:3000")
# Secret présenté au service Pronote à chaque appel (volume pronote-jeton) : créé ici au premier appel, le service
# refuse tout appel sans lui. Fichier absent du conteneur (développement, tests) : pas d'en-tête.
JETON_FICHIER = Path(os.environ.get("PRONOTE_JETON_FICHIER") or "/jeton/pronote")
ENTETE_JETON = "X-Claunote-Jeton"


def jeton_service() -> str | None:
    """Le jeton partagé avec le service Pronote, créé s'il manque (dossier du volume présent) ; None sans volume."""
    try:
        jeton = JETON_FICHIER.read_text().strip()
        if len(jeton) >= 32:
            return jeton
    except FileNotFoundError:
        pass
    except OSError:
        return None
    if not JETON_FICHIER.parent.is_dir():
        return None
    try:
        fd = os.open(JETON_FICHIER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32) + "\n")
    except FileExistsError:   # créé au même moment par l'autre service (web ou worker)
        pass
    except OSError:
        return None
    try:
        return JETON_FICHIER.read_text().strip() or None
    except OSError:
        return None
JOURS_SYNCHRO = 28
PREPARATION_AUTO = os.environ.get("PRONOTE_PREPARATION_AUTO", "0") == "1"
JOURS_AUTO = 10       # préparation auto des évaluations de moins de 10 jours
PARIS = ZoneInfo("Europe/Paris")

# Un devoir qui annonce une évaluation (le contrôle n'est pas toujours marqué dans l'emploi du temps)
MOTS_EVALUATION = re.compile(
    r"\b(controles?|dst?\d*|devoirs? surveilles?|devoirs? sur table|evaluations?|evals?|interro\w*|examens?|"
    r"partiels?|bacs? blancs?|bts blancs?|epreuves?|ccf|qcm)\b")

# Matières Pronote courantes → nom court utilisé par l'agent de classement
ALIAS = {
    "culture economique juridique et manageriale": "CEJM",
    "culture generale et expression": "Français",
    "expression et culture en langues vivantes etrangeres": "Anglais",
    "anglais lv1": "Anglais",
    "mathematiques pour l informatique": "Mathématiques",
    "mathematiques approfondies": "Mathématiques",
    "histoire geographie": "Histoire-Géographie",
    "sciences de la vie et de la terre": "SVT",
    "physique chimie": "Physique-Chimie",
    "cybersecurite des services informatiques": "Cybersécurité",
    "support et mise a disposition de services informatiques": "Systèmes",
    "administration des systemes et des reseaux": "Réseaux",
    "conception et developpement d applications": "Développement",
}

LIBELLES_NOTE = {1: "Abs", 2: "Disp", 3: "N.Not", 4: "Inapte", 5: "N.Rdu", 6: "Abs 0", 7: "N.Rdu 0", 8: "Félicitations"}


class ErreurPronote(Exception):
    """`bloque` : Pronote refuse Claunote (trop de connexions vues comme une attaque). `statut` : HTTP du service
    (502 = Pronote a mal répondu ; 401 = identifiants ou PIN refusés ; 409 = pas connecté ; 429 = limite de Claunote ;
    None = le service ne répond pas)."""
    def __init__(self, message: str, bloque: bool = False, statut: int | None = None):
        super().__init__(message)
        self.bloque, self.statut = bloque, statut


class PronoteEnPause(ErreurPronote):
    """Pronote est en pause pour ce compte : aucun appel tant qu'elle dure."""


class PronoteLimite(PronoteEnPause):
    """Le service Pronote a refusé de se connecter : la limite de connexions commune à tous les comptes est
    atteinte (voir pronote/limiteur.mjs). Pronote n'a pas été contacté : ce n'est pas un échec."""
    def __init__(self, message: str, attendre: int | None = None):
        super().__init__(message, statut=429)
        self.attendre = attendre


def compte_courant() -> int:
    """Compte de la requête ou du worker (sans compte : l'admin d'origine)."""
    return db.compte_actuel() or 1


def cle(nom: str, compte_id: int | None = None) -> str:
    """Clé d'état Pronote d'un compte : celle d'avant pour l'admin d'origine, « nom:<id> » pour les autres."""
    return db.cle_du_compte(nom, compte_id)


def comptes_relies() -> list[int]:
    """Comptes dont le worker suit le Pronote : l'admin d'origine, et chaque compte actif qui a le droit Agenda
    (un compte qui n'a pas relié le sien est vite passé : le service répond « pas connecté »)."""
    from claunote import comptes, fonctions
    if not fonctions.active("scolarite"):   # coupée par l'admin : plus aucune connexion à Pronote ni au lien iCal
        return []
    autres = [k["id"] for k in db.comptes() if k["id"] != 1 and comptes.utilisable(k) and comptes.peut(k, "agenda")]
    return [1, *autres]


@functools.lru_cache(maxsize=1)
def _autorites():
    """Autorités de certification, lues une fois : httpx les relisait (~8 ms) à chaque ouverture de Scolarité."""
    return httpx.create_ssl_context()


class Client:
    def __init__(self, url: str = URL, transport=None, compte_id: int | None = None):
        self.compte = int(compte_id or compte_courant())
        params = {"compte": str(self.compte)} if self.compte != 1 else None
        self.http = httpx.Client(base_url=url, timeout=httpx.Timeout(120, connect=5), transport=transport,
                                 params=params, verify=_autorites())

    def _appel(self, methode: str, chemin: str, corps=None, timeout=None) -> dict:
        try:
            jeton = jeton_service()
            r = self.http.request(methode, chemin, json=corps, headers={ENTETE_JETON: jeton} if jeton else None,
                                  **({"timeout": timeout} if timeout else {}))
        except httpx.HTTPError as e:
            raise ErreurPronote(f"Le service Pronote ne répond pas ({e.__class__.__name__}).") from e
        donnees = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code >= 400 and donnees.get("limite"):
            raise PronoteLimite(donnees.get("erreur") or "Limite de connexions à Pronote atteinte.",
                                donnees.get("attendre"))
        if r.status_code >= 400:
            raise ErreurPronote(donnees.get("erreur") or f"Erreur {r.status_code} du service Pronote.",
                                bool(donnees.get("bloque")), r.status_code)
        return donnees

    def etat(self) -> dict:
        # Affiché sur la page Agenda : ne doit jamais la faire attendre
        return self._appel("GET", "/etat", timeout=5)

    def connexion_qr(self, qr: str, pin: str) -> dict:
        return self._appel("POST", "/connexion/qr", {"qr": qr, "pin": pin})

    def connexion_identifiants(self, url: str, identifiant: str, mot_de_passe: str) -> dict:
        return self._appel("POST", "/connexion/identifiants",
                           {"url": url, "username": identifiant, "password": mot_de_passe})

    def deconnexion(self):
        self._appel("POST", "/deconnexion")

    def synchro(self, jours: int = 28, periodes: list[str] | None = None) -> dict:
        return self._appel("POST", "/synchro", {"jours": jours, "periodes": periodes or []})

    def verification(self, jours: int = 8) -> dict:
        """Emploi du temps des prochains jours et notes, sans le reste : la vérification fréquente."""
        return self._appel("POST", "/verification", {"jours": jours})

    def documents(self, deja: list[str]) -> dict:
        """Documents des profs pas encore récupérés (contenu en base64), par lots de 40 Mo ou de 5 min."""
        return self._appel("POST", "/documents", {"deja": deja}, timeout=600)


# --- Pause quand Pronote bloque ------------------------------------------------------
#
# Pronote voit UNE adresse IP pour tout Claunote (celle de la box). Trop de connexions, et il la suspend : Claunote,
# mais aussi le téléphone et l'ordinateur de la maison. Donc :
#
#   Pronote bloque (IP suspendue, trop de requêtes, HTTP 403/429)   →  pause de TOUS les comptes : 2 h, puis 4 h,
#                                                                       8 h… (24 h au plus)
#   3 échecs de suite sans raison claire (un compte)                 →  pause de ce compte : 1 h, 2 h, 4 h…
#   une connexion qui marche                                         →  fin de la pause, mais le niveau reste
#                                                                       3 jours (un nouveau blocage repart plus long)
#                                                                       et les vérifications ralentissent 2 jours
#
# Pendant la pause, plus aucun appel à Pronote : l'emploi du temps vient du lien iCal (ical.py). En plus, le
# service Pronote limite lui-même les connexions de tous les comptes (pronote/limiteur.mjs) et réutilise la
# session ouverte au lieu de se reconnecter à chaque appel.

PAUSE_BLOCAGE = dt.timedelta(hours=2)
PAUSE_ECHECS = dt.timedelta(hours=1)
PAUSE_MAX = dt.timedelta(hours=24)
ECHECS_AVANT_PAUSE = 3
OUBLI_NIVEAU = dt.timedelta(days=3)       # sans nouveau blocage pendant 3 jours : on repart de 2 h
PRUDENCE = dt.timedelta(days=2)           # après un blocage : vérifications espacées d'1 h au moins
CLE_IP = "pronote_pause_ip"               # pause commune à tous les comptes (même adresse IP)


def _garde(i: int, faire):
    """Appel à Pronote sous la pause du compte : refusé pendant la pause, échec compté, succès qui la lève."""
    p = pause(i)
    if p:
        raise PronoteEnPause(("Pronote bloque les connexions de Claunote" if p["bloque"] else "Pronote répond mal")
                             + f" : pause jusqu'à {p['jusqu']:%H:%M}"
                             + (f" le {p['jusqu']:%d/%m}" if p["jusqu"].date() != dt.datetime.now(PARIS).date() else "")
                             + ", l'emploi du temps vient du lien iCal en attendant.")
    if _pause_lue(i).get("jusqu") or _pause_lue(None, CLE_IP).get("jusqu"):
        # Retour après une pause : le relevé des cours d'avant est périmé, les changements vus entre-temps par le
        # lien iCal ne doivent pas être annoncés une deuxième fois
        db.etat_ecrire(cle("pronote_cours", i), None)
    try:
        r = faire()
    except PronoteEnPause:
        raise   # limite de Claunote : Pronote n'a pas été contacté, rien à compter
    except ErreurPronote as e:
        pose = noter_echec(e, i)
        if pose and pose["premiere"]:
            from claunote import notifications
            notifications.pronote_bloque(i, pose["jusqu"], bool(pose["bloque"]))
        raise
    if r is not None and r.get("connecte", True):
        noter_succes(i, releve_frais=True)
    return r


def _pause_lue(compte_id: int | None = None, nom: str = "pronote_pause") -> dict:
    import json
    try:
        d = json.loads(db.etat_valeur(nom if nom == CLE_IP else cle(nom, compte_id)) or "{}")
    except Exception:   # valeur abîmée ou base injoignable un instant : pas de pause plutôt que tout bloquer
        return {}
    return d if isinstance(d, dict) else {}


def _ecrire_pause(d: dict, compte_id: int | None = None, nom: str = "pronote_pause"):
    import json
    db.etat_ecrire(nom if nom == CLE_IP else cle(nom, compte_id), json.dumps(d) if d else None)


def _pause_de(d: dict, maintenant: dt.datetime) -> dict | None:
    jusqu = date_locale(d.get("jusqu"))
    if not jusqu or jusqu <= maintenant:
        return None
    return {"jusqu": jusqu, "raison": d.get("raison") or "", "bloque": bool(d.get("bloque"))}


def pause(compte_id: int | None = None, maintenant: dt.datetime | None = None) -> dict | None:
    """Pause en cours (la plus longue de celle du compte et de celle de l'adresse IP) : {jusqu (datetime), raison,
    bloque}, ou None si Claunote peut appeler Pronote."""
    maintenant = maintenant or dt.datetime.now(PARIS)
    pauses = [p for p in (_pause_de(_pause_lue(compte_id), maintenant), _pause_de(_pause_lue(None, CLE_IP), maintenant))
              if p]
    return max(pauses, key=lambda p: p["jusqu"]) if pauses else None


def _niveau(d: dict, maintenant: dt.datetime) -> int:
    """Niveau de la dernière pause, oublié 3 jours après le dernier blocage."""
    dernier = date_locale(d.get("dernier_blocage"))
    if dernier and maintenant - dernier >= OUBLI_NIVEAU:
        return 0
    return int(d.get("niveau") or 0)


def noter_echec(e: Exception, compte_id: int | None = None, maintenant: dt.datetime | None = None) -> dict | None:
    """Un appel à Pronote a échoué : pause s'il bloque (tous les comptes : même IP) ou après 3 échecs (ce compte).
    Renvoie la pause posée (ou None). Le service Pronote arrêté, un compte pas connecté ou la limite de Claunote
    ne comptent pas : Pronote n'y est pour rien."""
    if not isinstance(e, ErreurPronote) or isinstance(e, PronoteEnPause) or not (e.bloque or e.statut == 502):
        return None
    maintenant = maintenant or dt.datetime.now(PARIS)
    commun = bool(e.bloque)
    d = _pause_lue(None, CLE_IP) if commun else _pause_lue(compte_id)
    echecs = int(d.get("echecs") or 0) + 1
    niveau = _niveau(d, maintenant)
    pose = None
    if e.bloque or echecs >= ECHECS_AVANT_PAUSE:
        niveau += 1
        duree = min((PAUSE_BLOCAGE if e.bloque else PAUSE_ECHECS) * 2 ** (niveau - 1), PAUSE_MAX)
        pose = {"jusqu": (maintenant + duree).isoformat(timespec="minutes"), "raison": str(e)[:300],
                "bloque": e.bloque, "dernier_blocage": maintenant.isoformat(timespec="minutes")}
        echecs = 0
    _ecrire_pause({**d, **(pose or {}), "echecs": echecs, "niveau": niveau},
                  compte_id, CLE_IP if commun else "pronote_pause")
    if pose:
        return {**pose, "jusqu": date_locale(pose["jusqu"]), "premiere": niveau == 1}
    return None


def noter_succes(compte_id: int | None = None, maintenant: dt.datetime | None = None, releve_frais: bool = False):
    """Pronote a répondu (il ne bloque donc plus l'IP) : fin de la pause du compte et de celle de l'IP. Le niveau
    reste 3 jours (un nouveau blocage repart plus long).

    Les relevés de cours d'avant la pause sont oubliés (celui de Pronote et celui du lien iCal), sinon des
    changements déjà annoncés sonneraient une deuxième fois. La pause de l'IP est commune : ceux de tous les comptes,
    car elle n'existera plus quand leur tour viendra. `releve_frais` : ce compte vient d'être relevé, le sien reste."""
    maintenant = maintenant or dt.datetime.now(PARIS)
    i = int(compte_id or compte_courant())
    revenus = set()
    for nom in ("pronote_pause", CLE_IP):
        d = _pause_lue(compte_id, nom)
        if not d:
            continue
        if d.get("jusqu"):
            revenus |= {i, *comptes_relies()} if nom == CLE_IP else {i}
        garde = {k: d[k] for k in ("niveau", "dernier_blocage") if d.get(k)} if _niveau(d, maintenant) else {}
        _ecrire_pause(garde, compte_id, nom)
    for j in revenus:
        db.etat_ecrire(cle("ical_cours", j), None)
        if j != i or not releve_frais:
            db.etat_ecrire(cle("pronote_cours", j), None)


def prudence(maintenant: dt.datetime | None = None) -> bool:
    """Pronote a bloqué Claunote il y a moins de 2 jours : vérifications espacées d'1 h au moins."""
    maintenant = maintenant or dt.datetime.now(PARIS)
    dernier = date_locale(_pause_lue(None, CLE_IP).get("dernier_blocage"))
    return bool(dernier and maintenant - dernier < PRUDENCE)


def synchro_recente(compte_id: int | None = None, maintenant: dt.datetime | None = None) -> dt.timedelta | None:
    """Temps depuis la dernière synchro complète réussie du compte (None : jamais)."""
    le = date_locale(db.etat_valeur(cle("pronote_synchro", compte_id)))
    return ((maintenant or dt.datetime.now(PARIS)) - le) if le else None


@rendus.garde(2 * 1024 * 1024)   # les mêmes noms de matières, des dizaines de fois par page de Scolarité
def normaliser(texte: str) -> str:
    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def texte(fragment_html: str) -> str:
    """Description Pronote (HTML) → texte simple."""
    t = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", fragment_html or "", flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t\xa0]+", " ", t)).strip()


def annonce_evaluation(description: str) -> bool:
    return MOTS_EVALUATION.search(normaliser(description)) is not None


def date_locale(iso: str | None) -> dt.datetime | None:
    if not iso:
        return None
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(PARIS)


def _sigle(nom_normalise: str) -> str:
    return "".join(m[0] for m in nom_normalise.split() if len(m) > 2)


def trouver_matiere(nom_pronote: str, matieres: list[str]) -> str | None:
    """Matière des cours classés qui correspond au nom Pronote, ou None."""
    if not matieres:
        return None
    n = normaliser(nom_pronote)
    par_norme = {normaliser(m): m for m in matieres}
    # « SISR - RESEAUX » : on essaie aussi chaque morceau séparé par un tiret
    candidats = [n] + [normaliser(p) for p in re.split(r"\s[-/]\s|:", nom_pronote) if p.strip()]
    for c in candidats:
        if c in par_norme:
            return par_norme[c]
        alias = ALIAS.get(c)
        if alias and normaliser(alias) in par_norme:
            return par_norme[normaliser(alias)]
        for norme, m in par_norme.items():
            if norme.replace(" ", "") == _sigle(c) or (len(norme) >= 4 and re.search(rf"\b{norme}\b", c)):
                return m
    proche = process.extractOne(n, list(par_norme), scorer=fuzz.ratio, score_cutoff=75)
    return par_norme[proche[0]] if proche else None


def niveau_actuel(niveaux_matieres: list[dict], matiere: str, ordre: list[str]) -> str | None:
    """Le niveau le plus avancé qui a des cours dans cette matière (une année retirée du cursus passe après)."""
    niveaux = [r["niveau"] for r in niveaux_matieres if r["matiere"] == matiere]
    return max(niveaux, key=lambda n: ordre.index(n) if n in ordre else -1) if niveaux else None


def libelle_note(valeur: dict | None, sur: dict | None = None) -> str:
    if not valeur or not isinstance(valeur, dict):
        return "–"
    if valeur.get("genre", 0) != 0:
        return LIBELLES_NOTE.get(valeur["genre"], "?")
    if not isinstance(valeur.get("points"), (int, float)):  # format inattendu : pas de plantage de la page
        return "?"
    points = f"{valeur['points']:g}".replace(".", ",")
    if sur and sur.get("genre") == 0 and isinstance(sur.get("points"), (int, float)):
        return f"{points}/{sur['points']:g}"
    return points


def id_stable(prefixe: str, matiere: str, le: dt.datetime, description: str = "") -> str:
    """Id tiré du contenu : les ids Pronote changent à chaque connexion. Avec eux, chaque synchro
    voyait des contrôles « nouveaux » (re-notifiés) et perdait le lien vers leur fiche (refaite)."""
    cle = f"{prefixe}{matiere}:{le.isoformat(timespec='minutes')}"
    if description:
        cle += ":" + hashlib.sha1(description.encode(), usedforsecurity=False).hexdigest()[:10]
    return cle


def evenements(donnees: dict) -> list[dict]:
    """Synchro brute → lignes de la table pronote_evenements."""
    lignes, vus = [], set()
    for c in donnees.get("controles") or []:
        le = date_locale(c["debut"])
        lignes.append({
            "id": id_stable("cours:", c["matiere"], le), "genre": "evaluation", "matiere": c["matiere"],
            "titre": "Contrôle prévu à l'emploi du temps", "description": texte(c.get("notes", "")),
            "le": le, "fait": False})
    for d in donnees.get("devoirs") or []:
        description = texte(d["description"])
        eval_ = annonce_evaluation(description)
        le = date_locale(d["pour_le"])
        lignes.append({
            "id": id_stable("devoir:", d["matiere"], le, description or str(d.get("themes"))),
            "genre": "evaluation" if eval_ else "devoir", "matiere": d["matiere"],
            "titre": (", ".join(d.get("themes") or []) or description.split("\n")[0])[:120],
            "description": description, "le": le, "fait": d["fait"]})
    uniques = []  # deux cours identiques (même matière, même heure) = un seul contrôle
    for e in lignes:
        if e["id"] not in vus:
            vus.add(e["id"])
            uniques.append(e)
    return uniques


def peut_reviser(compte_id: int | None = None) -> bool:
    """Seul un compte qui a le droit « Réviser » reçoit des révisions préparées : sinon il ne pourrait pas les ouvrir,
    et elles passeraient par le forfait ou les demandes de l'admin pour rien."""
    from claunote import comptes
    return comptes.peut(db.compte(int(compte_id or compte_courant())), "reviser")


def sujet_evaluation(ev: dict) -> str:
    """Ce sur quoi porte l'évaluation, ou "" si le titre ne le dit pas (« Contrôle prévu à l'emploi du temps »,
    « DS n° 2 »). Saisi à la main : « Contrôle sur les VLAN » → « VLAN », ce que la recherche dans les cours trouve."""
    if ev["id"].startswith("devoir:"):
        return ev["titre"]
    if not ev["id"].startswith("main:"):
        return ""
    creux = {"sur", "de", "du", "des", "d", "l", "la", "le", "les", "un", "une", "en", "et", "a", "au", "aux", "n", "no", "table"}
    creux |= set(normaliser(ev["matiere"]).split())
    mots = re.findall(r"[^\W_]+(?:[-./][^\W_]+)*", ev["titre"])
    utiles = [i for i, m in enumerate(mots) if (n := normaliser(m)) and n not in creux and not n.isdigit()
              and not MOTS_EVALUATION.search(n)]
    return " ".join(mots[utiles[0]:]) if utiles else ""


def preparer(ev: dict) -> int | None:
    """Crée la révision d'une évaluation Pronote à partir des cours classés ; None si pas de cours."""
    choix = db.niveaux_matieres()
    matiere = trouver_matiere(ev["matiere"], sorted({r["matiere"] for r in choix}))
    if matiere is None:
        return None
    niveau = niveau_actuel(choix, matiere, NIVEAUX)
    sujet = sujet_evaluation(ev)
    ids = db.choisir_documents(niveau, matiere, sujet) or db.choisir_documents(niveau, matiere)
    if not ids:
        return None
    le = ev["le"].astimezone(PARIS).date()
    libelle = f"{matiere} : {sujet}" if sujet else f"{matiere} : évaluation du {le:%d/%m}"
    # Toujours une fiche synthèse (avec ses questions) : un plan jour par jour ne se fait qu'à la demande
    rev_id = db.creer_revision("fiche", libelle, ids, le)
    db.lier_revision(ev["id"], rev_id)
    db.demander_scan()  # réveille le worker
    return rev_id


def preparer_a_venir() -> list[int]:
    """Préparation auto : une révision par évaluation proche (même matière, même jour = une seule)."""
    faits, crees = set(), []
    evaluations = db.evenements_a_venir("evaluation", JOURS_AUTO, a_faire=True)
    for ev in evaluations:
        if ev["revision_id"]:
            faits.add((ev["matiere"], ev["le"].astimezone(PARIS).date()))
    for ev in evaluations:
        cle = (ev["matiere"], ev["le"].astimezone(PARIS).date())
        if ev["revision_id"] or cle in faits:
            continue
        rev_id = preparer(ev)
        if rev_id:
            faits.add(cle)
            crees.append(rev_id)
    return crees


def synchroniser(client: Client | None = None, compte_id: int | None = None) -> dict:
    """Récupère le Pronote d'un compte (celui de la requête ou du worker) et l'enregistre chez lui.
    Renvoie le résumé affiché sur le site."""
    i = int(compte_id or compte_courant())
    with db.pour_compte(i):
        return _garde(i, lambda: _synchroniser(client or Client(compte_id=i)))


def _synchroniser(client: Client) -> dict:
    etat = client.etat()
    if not etat.get("connecte"):
        return {"connecte": False, "expire": bool(etat.get("expire"))}
    d = client.synchro(JOURS_SYNCHRO, periodes_a_lire())
    sources = [p for p, cle in (("cours:", "controles"), ("devoir:", "devoirs")) if d.get(cle) is not None]
    notes = d.get("notes")
    evs = evenements(d)
    db.enregistrer_pronote(evs, date_locale(d["du"]), sources, None, None)
    ranger_notes(notes)
    emploi_du_temps.enregistrer(d.get("emploi_du_temps"), d.get("du"), d.get("au"))  # pour caler les notifications
    _alertes(d)
    db.etat_ecrire(cle("pronote_synchro"), dt.datetime.now(PARIS).isoformat(timespec="minutes"))
    db.etat_ecrire(cle("pronote_erreurs"), " ; ".join(d.get("erreurs") or []) or None)
    preparees = preparer_a_venir() if PREPARATION_AUTO and peut_reviser() else []
    return {"connecte": True, "evenements": len(evs), "preparees": preparees, "erreurs": d.get("erreurs") or []}


# --- Rythme des vérifications (réglage de l'admin) ----------------------------------------------------------

VERIF_CHOIX = (30, 45, 60, 90, 120, 180)   # minutes ; jamais moins de 30 (Pronote bloque au-delà)
CLE_VERIF = "pronote_verif_min"            # réglage du site (commun à tous les comptes)


def intervalle_verification(defaut: int = 30) -> int:
    """Minutes entre deux vérifications rapides de chaque compte : le réglage du site, sinon `defaut` (.env)."""
    try:
        v = int(db.etat_valeur(CLE_VERIF) or 0)
    except (TypeError, ValueError):
        v = 0
    return max(v or defaut, 30)


# --- Périodes de notes (page Résultats) ----------------------------------------------------
#
# Autonome pour n'importe quel établissement : semestres, trimestres, périodes qui se chevauchent (S2 dès décembre)
# ou décalées. Aucune date n'est supposée, tout vient de la liste des périodes de Pronote.
#
#   vérification fréquente (30 min)   →  la période du moment seulement (la dernière commencée) : 1 requête
#   synchro complète (toutes les 3 h) →  + chaque autre période EN COURS (chevauchement)
#                                         + les périodes FINIES pas encore relues depuis leur fin (une seule fois)
#                                         + les périodes À VENIR, une fois par jour (des notes y tombent parfois avant)
#   première synchro (périodes encore inconnues) → « * » : le service lit toutes les autres
#
# Un essai raté n'est retenté que 20 h plus tard (périodes finies ou à venir) : Pronote bloque quand on insiste.

ESSAI_PERIODE = dt.timedelta(hours=20)
JOURS_ANNEE = 250


def _couvre_annee(p: dict) -> bool:
    d, f = p.get("debut"), p.get("fin")
    return bool(re.search(r"ann[ée]e", p.get("nom") or "", re.I)) or bool(d and f and (f - d).days > JOURS_ANNEE)


def periodes_a_lire(maintenant: dt.datetime | None = None) -> list[str]:
    import json
    maintenant = maintenant or dt.datetime.now(PARIS)
    try:
        essais = json.loads(db.etat_valeur(cle("pronote_periodes_essais")) or "{}")
    except (ValueError, TypeError):
        essais = {}
    connues = db.periodes_notes()
    if not connues:
        # Première synchro avec les périodes : Claunote ne les connaît pas encore → le service lit lui-même les
        # autres périodes, sinon elles attendraient la synchro suivante (3 h)
        if _essai(essais, "*", maintenant) < ESSAI_PERIODE:
            return []
        essais["*"] = maintenant.isoformat(timespec="minutes")
        db.etat_ecrire(cle("pronote_periodes_essais"), json.dumps(essais))
        return ["*"]
    fin_incluse = lambda p: p["fin"] + dt.timedelta(days=1)
    en_cours = [p for p in connues if p.get("debut") and p.get("fin") and p["debut"] <= maintenant < fin_incluse(p)
                and not _couvre_annee(p)]
    du_moment = max(en_cours, key=lambda p: p["debut"])["nom"] if en_cours else None   # lue de toute façon
    voulues, essayees = [], []
    for p in connues:
        debut, fin = p.get("debut"), p.get("fin")
        if p["nom"] == du_moment or not debut or not fin:
            continue
        if debut > maintenant:                    # à venir : un coup d'œil par jour
            if _essai(essais, p["nom"], maintenant) >= ESSAI_PERIODE:
                voulues.append(p["nom"])
                essayees.append(p["nom"])
        elif maintenant < fin_incluse(p):         # en cours aussi (chevauchement) : à chaque synchro complète
            if not _couvre_annee(p):
                voulues.append(p["nom"])
        elif not (p.get("lu_le") and p["lu_le"] >= fin_incluse(p)):   # finie, pas encore relue depuis sa fin
            if _essai(essais, p["nom"], maintenant) >= ESSAI_PERIODE:
                voulues.append(p["nom"])
                essayees.append(p["nom"])
    voulues = voulues[:4]
    essayees = [n for n in essayees if n in voulues]
    if essayees:
        essais.update({n: maintenant.isoformat(timespec="minutes") for n in essayees})
        db.etat_ecrire(cle("pronote_periodes_essais"), json.dumps(essais))
    return voulues


def _essai(essais: dict, nom: str, maintenant: dt.datetime) -> dt.timedelta:
    """Temps depuis le dernier essai de lecture de cette période (très grand si jamais essayée)."""
    try:
        return maintenant - dt.datetime.fromisoformat(essais.get(nom, ""))
    except (ValueError, TypeError):
        return dt.timedelta.max


JOURS_ALERTE_AUTRES = 10


def notes_a_suivre(notes: dict | None) -> dict | None:
    """Notes pour les alertes « nouvelle note » : celles de la période du moment, plus les RÉCENTES (10 jours) des
    autres périodes lues (semestres qui se chevauchent). Les vieilles notes d'un semestre lu pour la première fois
    ne sonnent pas."""
    if not notes or not notes.get("autres"):
        return notes
    limite = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=JOURS_ALERTE_AUTRES)).isoformat()
    recentes = [n for a in notes["autres"] for n in a.get("notes") or [] if (n.get("date") or "") >= limite]
    return {**notes, "notes": [*(notes.get("notes") or []), *recentes]}


def ranger_notes(notes: dict | None):
    """Notes reçues du service : liste des périodes, période en cours (avec moyennes officielles), autres périodes."""
    if not notes or not notes.get("periode"):
        return
    if notes.get("periodes"):
        db.enregistrer_periodes(notes["periodes"])
    db.enregistrer_periode_notes(notes)
    for autre in notes.get("autres") or []:
        if autre.get("periode"):
            db.enregistrer_periode_notes(autre)


def _alertes(d: dict):
    """Cours modifiés et nouvelles notes, comparés au relevé d'avant (alertes.py)."""
    from claunote import alertes
    alertes.suivre_cours(d.get("cours"), d.get("du"), d.get("au"))
    alertes.suivre_notes(notes_a_suivre(d.get("notes")))


JOURS_VERIFICATION = 8   # la semaine qui vient, plus le jour même


def verifier(client: Client | None = None, compte_id: int | None = None) -> dict:
    """Vérification rapide (toutes les 30 min en journée, et vers 7 h 10 pour les notes) : emploi du temps et
    notes seulement. Prévient d'un cours modifié dans la semaine ou d'une nouvelle note."""
    i = int(compte_id or compte_courant())
    with db.pour_compte(i):
        return _garde(i, lambda: _verifier(client or Client(compte_id=i)))


def _verifier(client: Client) -> dict:
    if not client.etat().get("connecte"):
        return {"connecte": False}
    d = client.verification(JOURS_VERIFICATION)
    emploi_du_temps.enregistrer(d.get("emploi_du_temps"), d.get("du"), d.get("au"))
    notes = d.get("notes")
    ranger_notes(notes)   # notes à jour sur l'Agenda et dans Résultats aussi
    from claunote import alertes
    cours = alertes.suivre_cours(d.get("cours"), d.get("du"), d.get("au"))
    nouvelles = alertes.suivre_notes(notes_a_suivre(notes))
    return {"connecte": True, "changements": len(cours), "notes": len(nouvelles), "erreurs": d.get("erreurs") or []}


LOTS_DOCUMENTS = 5  # lots de 40 Mo (ou 5 min) au plus par passage


def nom_sur(nom: str) -> str:
    """Nom utilisable comme fichier ou dossier kDrive."""
    return re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "-", nom).strip(" .-")[:120] or "sans-nom"


def importer_documents(kd, inbox_id: int, client: Client | None = None, compte_id: int | None = None) -> dict | None:
    """Documents des profs → inbox kDrive (<classe>/Pronote/<matière>/), analysés ensuite comme un scan.

    Le dossier de classe (« BTS SIO 2 ») donne l'année d'étude au classement. Chaque fichier est noté comme
    déposé par le compte : il le range, et le cours est à lui.
    """
    i = int(compte_id or compte_courant())
    with db.pour_compte(i):
        return _garde(i, lambda: _importer_documents(kd, inbox_id, client or Client(compte_id=i), i))


def _importer_documents(kd, inbox_id: int, client: Client, compte_id: int) -> dict | None:
    etat = client.etat()
    if not etat.get("connecte"):
        return None
    classe = nom_sur(etat.get("classe") or "Pronote")
    dossiers: dict[str, int] = {}
    bilan = {"deposes": 0, "liens": 0, "erreurs": [], "restant": 0}
    rates: list[str] = []   # pas redemandés dans ce passage : une panne d'une minute userait les 3 essais d'un coup
    for _ in range(LOTS_DOCUMENTS):
        r = client.documents(db.cles_documents_pronote() + rates)
        bilan["erreurs"] += r.get("erreurs") or []
        for d in r["documents"]:
            if d.get("contenu") is not None:
                matiere = nom_sur(d["matiere"] or "Divers")
                if matiere not in dossiers:
                    dossiers[matiere] = kd.ensure_path(inbox_id, [classe, "Pronote", matiere])
                envoi = kd.upload(dossiers[matiere], nom_sur(d["nom"]), base64.b64decode(d["contenu"]),
                                  conflict="rename")
                db.enregistrer_document_pronote(d, "depose", kdrive_id=envoi.get("id"))
                if compte_id != 1 and envoi.get("id"):
                    db.noter_depot(envoi["id"], compte_id)
                bilan["deposes"] += 1
            elif d.get("url"):
                db.enregistrer_document_pronote(d, "lien")
                bilan["liens"] += 1
            else:
                db.enregistrer_document_pronote(d, "erreur", erreur=d.get("erreur"))
                rates.append(d["cle"])
                bilan["erreurs"].append(f"{d['nom']} : {d.get('erreur')}")
        bilan["restant"] = r.get("restant", 0)
        if not bilan["restant"]:
            break
    if bilan["deposes"]:
        db.demander_scan()
    return bilan
