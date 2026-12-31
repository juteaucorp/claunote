"""Incidents suivis en direct : une panne repérée dans les Actualités, vérifiée à la source, jusqu'à sa clôture.

    articles triés ──► « panne / outage / perturbé… » + nom d'un service (Microsoft 365, OVHcloud…)
         │                (sans IA : mots + étiquette déjà donnée par le tri)
         ▼
    incident (un par service ouvert) ──► relevé toutes les 5 min (suivi ou en plein pic), 15 min sinon :
         ├─ page de statut officielle : connue (catalogue) ou cherchée une fois (liens des articles, status.<nom>.com…)
         │    lue sans IA : API Statuspage / Instatus, flux RSS, ou texte de la page
         ├─ Downdetector : courbe des signalements (pic, retombée), si le site se laisse lire
         └─ autres signaux (signaux.py) : réseau coupé (IODA, RIPEstat, Cloudflare Radar), messages Bluesky
         ▼
    journal de l'incident ──► page /actualites/incident/<id>, pastille « En direct » sur les articles et dans
                              « L'essentiel » (l'état vérifié corrige un résumé périmé : « pas encore clos »)
                          └─► notification SEULEMENT à qui a demandé « Me tenir informé » : au plus une par
                              30 min, sauf le rétablissement et la clôture

- Rien ne sonne de plus pour tout le monde : les incidents servent à corréler (pic Downdetector à 14 h, retombée
  à 16 h, page officielle « résolu »), pas à alerter.
- Zéro appel à Claude : le forfait n'est pas touché. Tout est lu et comparé par du code.
- Clos : rétabli depuis 2 h sans rechute, ou plus aucune nouvelle (ni article, ni page, ni signalements) depuis
  12 h, ou 3 jours au plus. Beaucoup d'entreprises n'écrivent jamais « résolu » : une page officielle figée ne tient
  donc pas la panne ouverte à elle seule. Correctif posé et plus rien depuis 6 h : clos ; tout autre état inchangé
  depuis 24 h, sans article depuis 12 h : clos. Jamais tant que les signalements, le réseau ou les gens disent non.
"""
import datetime as dt
import html as html_mod
import io
import os
import re
import statistics
import time
import unicodedata
from urllib.parse import urljoin, urlsplit

import feedparser
import httpx
from rapidfuzz import fuzz

from claunote import db, journal, notifications, reseau, signaux

DETECTION_HEURES = 48     # articles pris en compte pour ouvrir ou nourrir un incident
SCORE_MIN = 0.6           # importance (IA) qu'il faut pour ouvrir un incident d'un service connu
SCORE_INCONNU = 0.75      # … et d'un service hors catalogue (nom tiré du titre : plus de risque d'erreur)
OUVERTS_MAX = 8           # incidents suivis en même temps, au plus
RELEVE_VIF = 5 * 60       # secondes entre deux relevés : quelqu'un suit l'incident ou il bat son plein
RELEVE_CALME = 15 * 60
NOTIF_ECART = dt.timedelta(minutes=30)   # entre deux nouvelles du même incident (sauf rétabli / clos)
RETABLI_AVANT_CLOS = dt.timedelta(hours=2)
CALME_AVANT_RETABLI = dt.timedelta(hours=3)   # page officielle sans incident depuis le début : rétabli après 3 h
SANS_NOUVELLES = dt.timedelta(hours=12)
DUREE_MAX = dt.timedelta(days=3)
CORRECTIF_POSE = {"monitoring", "verifying"}      # la page dit : c'est réparé, on surveille
CORRECTIF_TIENT = dt.timedelta(hours=6)           # … et n'a plus rien ajouté depuis : la panne est finie
PAGE_FIGEE = dt.timedelta(hours=24)               # tout autre état jamais remis à jour : la page est oubliée
JOURNAL_MAX = 420                                 # caractères d'une ligne de « Ce qui a changé »
DD_FRAIS = dt.timedelta(hours=3)                  # courbe dont le dernier point est plus vieux : ne dit rien de maintenant
ACTIF_ANCIEN = dt.timedelta(days=7)               # incident encore ouvert sur la page, plus vieux que nos articles
PAGES_REESSAI = dt.timedelta(days=7)     # page de statut introuvable : recherchée à nouveau une semaine après
DD_PAUSE = 6 * 3600                      # Downdetector refuse le robot : on le laisse tranquille 6 h
DD_URL = "https://downdetector.fr/statut/{}/"
UA_NAVIGATEUR = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/131.0.0.0 Safari/537.36")
TAILLE_MAX = 2 * 1024 * 1024

# Pannes : mots du titre, du résumé ou de l'étiquette de l'IA. « incident » seul ne suffit pas pour une fuite de
# données (« incident de sécurité ») : voir SECURITE.
PANNE = re.compile(r"\b(pannes?|outages?|perturbations?|perturb[ée]e?s?|indisponib\w*|inaccessib\w*|dysfonctionn\w*|"
                   r"coupures?|interruptions?|incidents?|hors service|down|en rade|ne (?:fonctionne|marche)\w* plus|"
                   r"erreurs? 50\d|50[23])\b", re.I)
PANNE_FORTE = re.compile(r"\b(pannes?|outages?|perturb\w*|indisponib\w*|inaccessib\w*|coupures?|hors service|down|"
                         r"erreurs? 50\d)\b", re.I)
SECURITE = re.compile(r"\b(fuites?|piratag\w*|pirat[ée]s?|cyberattaques?|ran[cç]ongiciel\w*|ransomware|vol de donn|"
                      r"failles?|vuln[ée]rab\w*|cve-|s[ée]curit[ée]|donn[ée]es vol[ée]es)\b", re.I)
# Changement annoncé (fin d'un service, dépréciation, migration) : pas une panne, même s'il « coupera » quelque chose
CHANGEMENT = re.compile(r"\b(fin d[eu]s?|end of (?:life|support)|deprecat\w*|d[ée]pr[ée]ci\w*|retir\w*|retrait|"
                        r"abandonn\w*|sunset\w*|coupera|couperont|d[ée]sactivera|arr[êe]tera|cessera|supprimera|"
                        r"ne (?:pourra|pourront|sera|seront|fonctionnera|marchera) plus|à partir d[eu]|"
                        r"d'ici (?:le|la|fin)|en (?:janvier|f[ée]vrier|mars|avril|mai|juin|juillet|ao[uû]t|septembre|"
                        r"octobre|novembre|d[ée]cembre) 20\d\d|migr\w*|pr[ée]voir|will (?:be )?(?:retire|end|stop|disable)\w*)\b",
                        re.I)
# Ce qui dit qu'un service est tombé, là, maintenant (« coupure »/« interruption » peuvent être annoncées)
PANNE_EN_COURS = re.compile(r"\b(pannes?|outages?|perturb\w*|indisponib\w*|inaccessib\w*|hors service|down|"
                            r"en rade|erreurs? 50\d|ne (?:fonctionne|marche)\w* plus)\b", re.I)
# Même chose côté base (regex POSIX de PostgreSQL : \m début de mot) : un premier tri large, affiné en Python
MOTIF_SQL = (r"\m(panne|outage|perturb|indisponib|inaccessib|dysfonctionn|coupure|interruption|incident|"
             r"hors service|down|en rade|ne fonctionne|ne marche|erreur 50|50[23])")

# Services connus : noms qui les désignent, pages de statut officielles (lues sans IA), page Downdetector.
# Les adresses suivent ce que publient les entreprises ; une adresse qui ne répond plus est simplement ignorée,
# et un service absent d'ici est cherché tout seul (voir trouver_pages).
CATALOGUE = {
    "microsoft-365": {"nom": "Microsoft 365", "alias": ["microsoft 365", "office 365", "m365", "exchange online",
                                                        "onedrive", "sharepoint", "microsoft"],
                      "pages": [["https://status.cloud.microsoft/api/posts/m365Consumer", "microsoft"],
                                ["https://status.cloud.microsoft/api/posts/mac", "microsoft"]],
                      "dd": "microsoft-365", "asn": [8075]},
    "teams": {"nom": "Microsoft Teams", "alias": ["microsoft teams", "teams"],
              "pages": [["https://status.cloud.microsoft/api/posts/m365Consumer", "microsoft"],
                        ["https://status.cloud.microsoft/api/posts/mac", "microsoft"]],
              "dd": "microsoft-teams", "asn": [8075], "plusieurs": True},
    "outlook": {"nom": "Outlook", "alias": ["outlook", "outlook.com", "hotmail"],
                "pages": [["https://status.cloud.microsoft/api/posts/m365Consumer", "microsoft"],
                          ["https://status.cloud.microsoft/api/posts/mac", "microsoft"]],
                "dd": "outlook", "asn": [8075], "plusieurs": True},
    "azure": {"nom": "Microsoft Azure", "alias": ["azure", "entra id"],
              "pages": [["https://status.cloud.microsoft/api/posts/azure", "microsoft"],
                        ["https://azure.status.microsoft/fr-fr/status/feed/", "rss"]], "dd": "windows-azure", "asn": [8075]},
    "windows": {"nom": "Windows Update", "alias": ["windows update"], "pages": [], "dd": None},
    "ovhcloud": {"nom": "OVHcloud", "alias": ["ovhcloud", "ovh"],
                 "pages": [["https://public-cloud.status-ovhcloud.com", "statuspage"],
                           ["https://web-cloud.status-ovhcloud.com", "statuspage"],
                           ["https://network.status-ovhcloud.com", "statuspage"],
                           ["https://bare-metal-servers.status-ovhcloud.com", "statuspage"]],
                 "dd": "ovh", "plusieurs": True, "asn": [16276]},
    "aws": {"nom": "Amazon Web Services", "alias": ["aws", "amazon web services"],
            "pages": [["https://status.aws.amazon.com/rss/all.rss", "rss"]], "dd": "aws-amazon-web-services",
            "plusieurs": True, "asn": [16509]},
    "amazon": {"nom": "Amazon", "alias": ["amazon.fr", "amazon"], "pages": [], "dd": "amazon", "asn": [16509]},
    "prime-video": {"nom": "Prime Video", "alias": ["prime video", "amazon prime video"], "pages": [],
                    "dd": "amazon-prime-video", "asn": [16509]},
    "google-cloud": {"nom": "Google Cloud", "alias": ["google cloud", "gcp"],
                     "pages": [["https://status.cloud.google.com/en/feed.atom", "rss"]], "dd": "google-cloud",
                     "plusieurs": True, "asn": [15169]},
    "google-workspace": {"nom": "Google Workspace", "alias": ["google workspace", "gmail", "google drive",
                                                              "google docs", "google meet"],
                         "pages": [["https://www.google.com/appsstatus/dashboard/en/feed.atom", "rss"]], "dd": "gmail",
                         "asn": [15169]},
    "youtube": {"nom": "YouTube", "alias": ["youtube"], "pages": [], "dd": "youtube"},
    "cloudflare": {"nom": "Cloudflare", "alias": ["cloudflare"],
                   "pages": [["https://www.cloudflarestatus.com", "statuspage"]], "dd": "cloudflare", "asn": [13335]},
    "github": {"nom": "GitHub", "alias": ["github"], "pages": [["https://www.githubstatus.com", "statuspage"]],
               "dd": "github", "asn": [36459]},
    "gitlab": {"nom": "GitLab", "alias": ["gitlab"], "pages": [["https://status.gitlab.com", "html"]], "dd": "gitlab"},
    "discord": {"nom": "Discord", "alias": ["discord"], "pages": [["https://discordstatus.com", "statuspage"]],
                "dd": "discord"},
    "slack": {"nom": "Slack", "alias": ["slack"], "pages": [["https://slack-status.com/feed/rss", "rss"]], "dd": "slack"},
    "zoom": {"nom": "Zoom", "alias": ["zoom"], "pages": [["https://www.zoomstatus.com", "statuspage"]], "dd": "zoom"},
    "dropbox": {"nom": "Dropbox", "alias": ["dropbox"], "pages": [["https://status.dropbox.com", "statuspage"]],
                "dd": "dropbox"},
    "atlassian": {"nom": "Atlassian", "alias": ["atlassian", "jira", "confluence", "bitbucket"],
                  "pages": [["https://status.atlassian.com", "statuspage"]], "dd": "atlassian", "plusieurs": True},
    "openai": {"nom": "ChatGPT", "alias": ["chatgpt", "openai"], "pages": [["https://status.openai.com", "html"]],
               "dd": "openai"},
    "claude": {"nom": "Claude", "alias": ["claude", "anthropic"], "pages": [["https://status.claude.com", "statuspage"]],
               "dd": None},
    "meta": {"nom": "Facebook", "alias": ["facebook", "messenger", "meta"],
             "pages": [["https://metastatus.com", "html"]], "dd": "facebook", "asn": [32934], "plusieurs": True},
    "instagram": {"nom": "Instagram", "alias": ["instagram"], "pages": [["https://metastatus.com", "html"]],
                  "dd": "instagram", "asn": [32934], "plusieurs": True},
    "whatsapp": {"nom": "WhatsApp", "alias": ["whatsapp"], "pages": [["https://metastatus.com", "html"]],
                 "dd": "whatsapp", "asn": [32934], "plusieurs": True},
    "x": {"nom": "X (Twitter)", "alias": ["twitter", "réseau social x"], "pages": [], "dd": "twitter"},
    "apple": {"nom": "Apple (iCloud, App Store)", "alias": ["icloud", "app store", "apple music", "imessage", "facetime"],
              "pages": [["https://www.apple.com/fr/support/systemstatus/", "html"]], "dd": "icloud", "asn": [714]},
    "playstation": {"nom": "PlayStation Network", "alias": ["playstation network", "psn"],
                    "pages": [["https://status.playstation.com", "html"]], "dd": "playstation-network"},
    "steam": {"nom": "Steam", "alias": ["steam"], "pages": [], "dd": "steam"},
    "netflix": {"nom": "Netflix", "alias": ["netflix"], "pages": [], "dd": "netflix", "asn": [2906]},
    "spotify": {"nom": "Spotify", "alias": ["spotify"], "pages": [], "dd": "spotify"},
    "fastly": {"nom": "Fastly", "alias": ["fastly"], "pages": [["https://www.fastlystatus.com", "html"]], "dd": None, "asn": [54113]},
    "akamai": {"nom": "Akamai", "alias": ["akamai"], "pages": [["https://www.akamaistatus.com", "statuspage"]], "dd": None,
               "asn": [20940]},
    "scaleway": {"nom": "Scaleway", "alias": ["scaleway"], "pages": [["https://status.scaleway.com", "html"]],
                 "dd": None, "asn": [12876]},
    "infomaniak": {"nom": "Infomaniak", "alias": ["infomaniak", "kdrive"], "pages": [], "dd": None, "asn": [29222]},
    "proton": {"nom": "Proton", "alias": ["proton mail", "protonmail", "proton vpn", "proton"],
               "pages": [["https://status.proton.me", "html"]], "dd": "protonmail"},
    "docker": {"nom": "Docker Hub", "alias": ["docker hub", "docker"], "pages": [["https://www.dockerstatus.com", "html"]],
               "dd": None},
    "orange": {"nom": "Orange", "alias": ["orange", "livebox", "orange business", "orange france", "sosh"], "pages": [],
               "dd": "orange", "asn": [3215], "operateur": True},
    "sfr": {"nom": "SFR", "alias": ["sfr", "red by sfr"], "pages": [], "dd": "sfr", "asn": [15557], "operateur": True},
    "bouygues": {"nom": "Bouygues Telecom", "alias": ["bouygues telecom", "bouygues", "bbox"], "pages": [],
                 "dd": "bouygues-telecom", "asn": [5410], "operateur": True},
    "free": {"nom": "Free", "alias": ["free mobile", "freebox", "free"], "pages": [], "dd": "free", "asn": [12322],
             "operateur": True},
    "crowdstrike": {"nom": "CrowdStrike", "alias": ["crowdstrike"], "pages": [], "dd": None},
    "pronote": {"nom": "Pronote", "alias": ["pronote", "ent "], "pages": [], "dd": "pronote"},
}

# Mots d'une étiquette ou d'un titre qui ne nomment pas le service (« panne-mondiale-de-xxx »)
GENERIQUES = set("""
panne pannes outage outages incident incidents perturbation perturbations perturbe perturbee perturbes perturbees
indisponible indisponibilite inaccessible dysfonctionnement dysfonctionnements coupure coupures interruption service
services reseau reseaux connexion connexions acces utilisateurs clients mondiale mondial geante massive massif globale
global generale general nouvelle nouveau grosse gros grave majeure majeur france europe monde francais europeenne
retabli retablie retablissement resolu resolue resolution cause causes origine explication suite retour normal encore
toujours jour hier matin soir down erreur erreurs touche touches touchee touchees plusieurs heures depuis plante
les des une aux chez sur pour par dans avec sans est sont son ses leur leurs qui que apres avant plus moins tres
tout tous the and for with from what why how 500 502 503 504 janvier fevrier mars avril mai juin juillet aout septembre
octobre novembre decembre lundi mardi mercredi jeudi vendredi samedi dimanche cyberattaque fuite
""".split())

ETATS = {"en_cours": "En cours", "retabli": "Rétabli", "clos": "Clos"}
STATUTS_OFFICIELS = {"investigating": "enquête en cours", "identified": "cause identifiée",
                     "monitoring": "correctif en surveillance", "resolved": "résolu", "postmortem": "résolu (bilan publié)",
                     "update": "mise à jour", "scheduled": "maintenance prévue", "in_progress": "maintenance en cours",
                     "verifying": "vérification", "completed": "maintenance terminée"}
FINIS = ("resolved", "postmortem", "completed")
RESOLU = re.compile(r"\b(resolved|r[ée]solu\w*|r[ée]tabli\w*|restored|mitigated|recovered|operational again|"
                    r"fully operational|completed|termin[ée]e?)\b", re.I)
PAGE_OK = re.compile(r"all systems operational|tous les (?:syst[èe]mes|services) (?:sont )?op[ée]rationnels|"
                     r"no (?:known )?(?:issues|incidents)|aucun incident|everything is working|"
                     r"all services (?:are )?(?:operating normally|online|available)", re.I)
PAGE_KO = re.compile(r"major outage|partial outage|degraded performance|service disruption|investigating|"
                     r"incident en cours|perturbation en cours|panne en cours|we are (?:currently )?(?:experiencing|"
                     r"aware|investigating)|nous (?:rencontrons|enqu[êe]tons)", re.I)


def log(msg: str):
    journal.ecrire("incidents", msg)


def _sans_accents(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn")


def _texte(a: dict) -> str:
    return " ".join(str(a.get(k) or "") for k in ("titre_ia", "titre", "pourquoi", "evenement")).replace("-", " ")


def _mots(texte: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _sans_accents(texte).lower())


# --- Repérage : quel service est en panne ? -------------------------------------------------------------------

def est_une_panne(a: dict) -> bool:
    t = _texte(a)
    if not PANNE.search(t):
        return False
    # Fin de Basic Auth, retrait d'une fonction… : un changement annoncé, pas une panne (retour d'Anto, 19/12)
    if CHANGEMENT.search(t) and not PANNE_EN_COURS.search(t):
        return False
    # « incident de sécurité », fuite, faille : pas une panne, sauf si le service est vraiment tombé
    return not SECURITE.search(t) or bool(PANNE_FORTE.search(t))


def _alias_trouve(texte_bas: str, alias: str) -> bool:
    a = _sans_accents(alias).lower().strip()
    return re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", texte_bas) is not None


def service_de(a: dict) -> tuple[str, str, bool] | None:
    """(identifiant, nom affiché, connu) du service en panne dont parle l'article, ou None.
    D'abord le catalogue (le plus long nom trouvé gagne : « Microsoft 365 » avant « Microsoft ») ; sinon le nom
    propre que l'étiquette de l'IA (« panne-proton-mail ») et le titre ont en commun."""
    if not est_une_panne(a):
        return None
    texte_bas = _sans_accents(_texte(a)).lower()
    meilleur = None
    for service, info in CATALOGUE.items():
        for alias in info["alias"]:
            if _alias_trouve(texte_bas, alias) and (meilleur is None or len(alias) > meilleur[1]):
                meilleur = (service, len(alias))
    if meilleur:
        return meilleur[0], CATALOGUE[meilleur[0]]["nom"], True
    return _service_inconnu(a)


def _service_inconnu(a: dict) -> tuple[str, str, bool] | None:
    etiquette = [m for m in _mots(a.get("evenement") or "") if m not in GENERIQUES and not m.isdigit()]
    titre = a.get("titre_ia") or a.get("titre") or ""
    # Mots du titre écrits avec une majuscule (hors début de phrase) : des noms propres
    propres = {}
    for i, m in enumerate(re.finditer(r"[A-Za-zÀ-ÿ0-9][\wÀ-ÿ'.&+-]*", titre)):
        mot = m.group(0).strip(".'")
        cle = _sans_accents(mot).lower()
        if (mot[:1].isupper() or any(ch.isdigit() for ch in mot[1:])) and (i > 0 or cle in etiquette) and cle not in GENERIQUES:
            propres.setdefault(cle, mot)
    garde = [m for m in etiquette if m in propres][:3]
    if not garde:
        return None
    return "-".join(garde)[:60], " ".join(propres[m] for m in garde)[:60], False


def detecter() -> int:
    """Rattache les articles de panne du fil du compte en cours aux incidents (en ouvre au besoin). Sans IA.
    Renvoie le nombre d'incidents ouverts."""
    ouverts = None
    nouveaux = 0
    articles = [a for a in db.articles_incidents(DETECTION_HEURES, MOTIF_SQL) if a["cle"] not in _RATTACHES]
    # Après un redémarrage, la mémoire est vide : un article déjà rattaché ne rouvre pas sa panne close
    deja = des_cles([a["cle"] for a in articles])
    for a in articles:
        if a["cle"] in deja:
            _RATTACHES.add(a["cle"])
            continue
        s = service_de(a)
        if not s:
            _RATTACHES.add(a["cle"])
            continue
        service, nom, connu = s
        score = a["score"]
        if not (a["alerte"] or (score or 0) >= (SCORE_MIN if connu else SCORE_INCONNU)
                or (connu and score is None and a.get("pourquoi"))):
            continue   # peut-être plus tard (trié à nouveau, repris par d'autres sites) : pas noté comme vu
        if ouverts is None:
            ouverts = {i["service"] for i in db.incidents_ouverts()}
        if service not in ouverts and len(ouverts) >= OUVERTS_MAX:
            continue
        i, neuf = db.incident_rattacher(service, nom, a["cle"], a.get("evenement"), a["publie_le"])
        _RATTACHES.add(a["cle"])
        if neuf:
            ouverts.add(service)
            nouveaux += 1
            log(f"incident ouvert : {nom} (#{i}) d'après « {a['titre'][:80]} »")
    if len(_RATTACHES) > 20000:
        _RATTACHES.clear()
    return nouveaux


_RATTACHES: set[str] = set()   # articles déjà vus par detecter() (dans ce worker) : rien à refaire à chaque tour


def des_cles(cles: list[str]) -> dict[str, dict]:
    """{clé d'article: incident}. Une base sans les tables (ou qui ne répond pas) ne casse ni les alertes ni la page."""
    if not cles:
        return {}
    try:
        return db.incidents_des_cles(cles)
    except Exception as e:
        log(f"incidents illisibles : {e}")
        return {}


# --- Lecture des pages de statut (sans IA) ----------------------------------------------------------------------

class Bloque(Exception):
    """Le site refuse le robot (protection anti-robots, 403, 429)."""


def _seulement_internet(request: httpx.Request):
    from claunote import actualites   # même garde que les flux RSS : jamais le réseau local
    actualites._seulement_internet(request)


def client(navigateur: bool = False) -> httpx.Client:
    return httpx.Client(timeout=12, follow_redirects=True, transport=reseau.transport(),
                        event_hooks={"request": [_seulement_internet]},
                        headers={"User-Agent": UA_NAVIGATEUR if navigateur else
                                 "Mozilla/5.0 (compatible; Claunote/1.0; suivi d'incidents)",
                                 "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
                                 "Accept": "application/json, application/rss+xml, application/atom+xml, "
                                           "text/html;q=0.9, */*;q=0.5"})


def _get(c: httpx.Client, url: str) -> httpx.Response:
    with c.stream("GET", url) as r:
        morceaux, taille = [], 0
        for m in r.iter_bytes():
            taille += len(m)
            if taille > TAILLE_MAX:
                break
            morceaux.append(m)
        r._content = b"".join(morceaux)
    return r


def _date(v) -> dt.datetime | None:
    if not v:
        return None
    if isinstance(v, time.struct_time):
        return dt.datetime(*v[:6], tzinfo=dt.timezone.utc)
    try:
        d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _couper(texte: str, longueur: int) -> str:
    """`texte` en `longueur` caractères au plus, coupé entre deux mots, avec « … » s'il en manque."""
    if len(texte) <= longueur:
        return texte
    debut = texte[:longueur - 1]
    if not texte[longueur - 1].isspace() and " " in debut:
        debut = debut[:debut.rindex(" ")]
    return debut.rstrip(" ,;:.([«-") + "…"


def _propre(texte, longueur: int = 400) -> str:
    """Texte d'une page de statut sans balises ni mise en forme Markdown (« *sauf* », « [suite](https://…) »)."""
    t = re.sub(r"<[^>]+>", " ", html_mod.unescape(str(texte or "")))
    t = re.sub(r"\[([^\]\[]+)\]\(https?://[^)\s]+\)", r"\1", t)
    t = re.sub(r"\*+|`+|(?m:^\s*#+\s)", "", t)
    return _couper(re.sub(r"\s+", " ", t).strip(), longueur)


def lire_statuspage(base: str, c: httpx.Client) -> dict:
    """Page Atlassian Statuspage (GitHub, Cloudflare, Discord, OVHcloud…) : état global + incidents récents."""
    base = base.rstrip("/")
    r = _get(c, f"{base}/api/v2/incidents.json")
    r.raise_for_status()
    donnees = r.json()
    incidents = []
    for i in donnees.get("incidents") or []:
        maj = (i.get("incident_updates") or [{}])[0]
        incidents.append({"nom": _propre(i.get("name"), 160), "statut": str(i.get("status") or ""),
                          "maj": _date(i.get("updated_at") or i.get("created_at")),
                          "debut": _date(i.get("created_at")),
                          "message": _propre(maj.get("body")),
                          # Jamais le lien court (stspg.io/…) : c'est le site de l'entreprise qu'on nomme
                          "url": f"{base}/incidents/{i['id']}" if i.get("id") else base})
    etat = None
    try:
        s = _get(c, f"{base}/api/v2/status.json").json().get("status") or {}
        etat = {"indicateur": s.get("indicator"), "texte": _propre(s.get("description"), 120)}
    except (httpx.HTTPError, ValueError):
        pass
    return {"url": base, "incidents": incidents, "global": etat}


def lire_instatus(base: str, c: httpx.Client) -> dict:
    base = base.rstrip("/")
    r = _get(c, f"{base}/summary.json")
    r.raise_for_status()
    d = r.json()
    if not isinstance(d.get("page"), dict):
        raise ValueError("pas une page Instatus")
    incidents = [{"nom": _propre(i.get("name"), 160), "statut": str(i.get("status") or "").lower(),
                  "maj": _date(i.get("updated") or i.get("started")), "debut": _date(i.get("started")),
                  "message": "", "url": i.get("url") or base} for i in d.get("activeIncidents") or []]
    st = str(d["page"].get("status") or "")
    return {"url": base, "incidents": incidents,
            "global": {"indicateur": "none" if st == "UP" else "minor", "texte": st.title()}}


def lire_rss(url: str, c: httpx.Client) -> dict:
    r = _get(c, url)
    r.raise_for_status()
    f = feedparser.parse(io.BytesIO(r.content))   # jamais les octets seuls : pris pour un nom de fichier du serveur
    if not f.entries and f.bozo:
        raise ValueError("flux illisible")
    incidents = []
    for e in f.entries[:30]:
        texte = f"{e.get('title', '')} {_propre(e.get('summary', ''), 600)}"
        incidents.append({"nom": _propre(e.get("title"), 160),
                          "statut": "resolved" if RESOLU.search(texte) else "investigating",
                          "maj": _date(e.get("updated_parsed") or e.get("published_parsed")),
                          "debut": _date(e.get("published_parsed") or e.get("updated_parsed")),
                          "message": _propre(e.get("summary")), "url": e.get("link") or url})
    return {"url": url, "incidents": incidents, "global": None}


NOMS_MS = ("servicedisplayname", "workloaddisplayname", "displayname", "service", "name", "workload", "title")
PAGES_MS = {"m365consumer": "Microsoft 365", "mac": "Centre d'administration Microsoft 365", "azure": "Azure",
            "ppac": "Power Platform"}
MS_OK = {"operational", "serviceoperational", "available", "healthy", "ok", "normal", "noissues"}
MS_FINI = {"servicerestored", "restored", "resolved", "falsepositive", "postincidentreviewpublished",
           "postincidentreportpublished", "serviceoperationalafterincident"}


def _cle_ms(d: dict, *noms) -> object:
    """Valeur d'une de ces clés, sans tenir compte de la casse (Status, status, STATUS…)."""
    bas = {str(k).lower(): v for k, v in d.items()}
    return next((bas[n] for n in noms if bas.get(n) not in (None, "")), None)


def _services_ms(donnees, profondeur: int = 0) -> list[dict]:
    """Les objets « service » d'un document de status.cloud.microsoft : ceux qui ont un état (Status) et un nom."""
    if profondeur > 5:
        return []
    if isinstance(donnees, list):
        return [x for d in donnees for x in _services_ms(d, profondeur + 1)]
    if not isinstance(donnees, dict):
        return []
    statut = _cle_ms(donnees, "status", "state", "servicestatus", "health")
    nom = _cle_ms(donnees, *NOMS_MS)
    # Un document d'un seul bloc (/mac, /azure) n'a pas de nom : c'est l'état de toute la page
    trouves = [donnees] if isinstance(statut, str) and (isinstance(nom, str) or profondeur == 0) else []
    for v in donnees.values():
        if isinstance(v, (list, dict)):
            trouves += _services_ms(v, profondeur + 1)
    return trouves


def lire_microsoft(url: str, c: httpx.Client) -> dict:
    """Page publique de Microsoft (status.cloud.microsoft) : la page elle-même est une appli JavaScript, mais ses
    données sont des documents JSON (/api/posts/m365Consumer, /mac, /azure) : un état par service (Outlook.com,
    Teams…). Lu sans connaître exactement leur forme : tout objet qui a un nom et un état compte."""
    r = _get(c, url)
    r.raise_for_status()
    document = r.json()
    services = _services_ms(document)
    if not services:
        raise ValueError("aucun service dans le document Microsoft")
    incidents_l, tous_ok = [], True
    for d in services:
        service, titre = _cle_ms(d, *NOMS_MS[:-1]), _cle_ms(d, "title")
        if not service and d is document:   # document d'un seul bloc (/mac, /azure) : le nom de la page
            service = PAGES_MS.get(url.rstrip("/").rsplit("/", 1)[-1].lower(), "Microsoft")
        nom = f"{service} : {titre}" if service and titre and titre != service else str(service or titre)
        brut = str(_cle_ms(d, "status", "state", "servicestatus", "health"))
        cle = re.sub(r"[^a-z]", "", brut.lower())
        maj = _date(_cle_ms(d, "lastupdatedtime", "lastmodifieddatetime", "updatedtime", "updated", "lastupdated",
                            "starttime", "startdatetime"))
        message = _propre(_cle_ms(d, "message", "description", "impactdescription", "details", "summary", "text"))
        if cle in MS_OK:
            continue
        fini = cle in MS_FINI
        tous_ok = tous_ok and fini
        incidents_l.append({"nom": nom[:160], "statut": "resolved" if fini else "investigating",
                            "etat_brut": brut[:60], "maj": maj, "debut": maj,
                            "message": message or brut, "url": "https://status.cloud.microsoft"})
    return {"url": "https://status.cloud.microsoft", "incidents": incidents_l,
            "global": {"indicateur": "none" if tous_ok else "minor",
                       "texte": "Tous les services Microsoft sont opérationnels" if tous_ok else "Incident en cours"}}


def lire_html(url: str, c: httpx.Client) -> dict:
    """Page de statut ordinaire : son texte, sans IA (« All Systems Operational », « Partial outage »…)."""
    r = _get(c, url)
    r.raise_for_status()
    page = r.text
    rss = _rss_de(page, str(r.url))
    if rss:
        try:
            return {**lire_rss(rss, c), "url": url}
        except (httpx.HTTPError, ValueError):
            pass
    texte = _propre(re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", page), 20000)
    ko = PAGE_KO.search(texte)
    ok = PAGE_OK.search(texte)
    if ko:
        phrase = texte[max(0, ko.start() - 80): ko.end() + 160]
        indicateur, resume = "minor", _propre(phrase, 240)
    elif ok:
        indicateur, resume = "none", ok.group(0)
    else:
        indicateur, resume = None, ""
    return {"url": url, "incidents": [], "global": {"indicateur": indicateur, "texte": resume} if indicateur else None}


def _rss_de(page: str, base: str) -> str | None:
    for m in re.finditer(r"<link\b[^>]*>", page, re.I):
        balise = m.group(0)
        if re.search(r"application/(rss|atom)\+xml", balise, re.I):
            h = re.search(r"href=[\"']([^\"']+)", balise, re.I)
            if h:
                return urljoin(base, html_mod.unescape(h.group(1)))
    return None


LECTEURS = {"statuspage": lire_statuspage, "instatus": lire_instatus, "rss": lire_rss, "html": lire_html,
            "microsoft": lire_microsoft}


def lire_page(url: str, genre: str, c: httpx.Client) -> dict:
    return LECTEURS[genre](url, c)


# --- Trouver la page de statut d'une entreprise -----------------------------------------------------------------

LIEN_STATUT = re.compile(r"""href=["'](https?://[^"'\s<>]*status[^"'\s<>]*)["']""", re.I)


def _candidats(service: str, nom: str, liens_articles: list[str], c: httpx.Client) -> list[str]:
    """Adresses à essayer : liens « status » cités par les articles, puis status.<nom>.com et voisines."""
    racines = [r for r in dict.fromkeys([service.replace("-", ""), service.split("-")[0],
                                         _sans_accents(nom).lower().replace(" ", "")]) if len(r) >= 2]
    vus = []
    for lien in liens_articles[:2]:
        try:
            page = _get(c, lien).text
        except (httpx.HTTPError, ValueError):
            continue
        for m in LIEN_STATUT.finditer(page):
            u = html_mod.unescape(m.group(1))
            hote = (urlsplit(u).hostname or "").lower()
            if any(r in hote.replace("-", "") for r in racines) and u not in vus:
                vus.append(u.split("#")[0])
    for r in racines[:2]:
        vus += [f"https://status.{r}.com", f"https://status.{r}.fr", f"https://status.{r}.io",
                f"https://www.{r}status.com", f"https://status.{r}.net"]
    return list(dict.fromkeys(vus))[:10]


def _essayer(url: str, c: httpx.Client) -> list | None:
    """[url, genre] si `url` est une page de statut lisible, sinon None."""
    base = f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
    for genre, adresse in (("statuspage", base), ("instatus", base)):
        try:
            lire_page(adresse, genre, c)
            return [adresse, genre]
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
            continue
    try:
        lu = lire_html(url, c)
    except (httpx.HTTPError, ValueError):
        return None
    if lu["incidents"]:
        return [url, "html"]
    if lu["global"] and re.search(r"status|statut", url, re.I):
        return [url, "html"]
    return None


def trouver_pages(service: str, nom: str, liens_articles: list[str], c: httpx.Client,
                  maintenant: dt.datetime | None = None) -> list:
    """Pages de statut du service : catalogue, ou déjà trouvées, ou cherchées (une fois par semaine au plus)."""
    if service in CATALOGUE and CATALOGUE[service]["pages"]:
        return CATALOGUE[service]["pages"]
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    connue = db.page_statut_connue(service)
    if connue and (connue["pages"] or connue["cherche_le"] > maintenant - PAGES_REESSAI):
        return connue["pages"]
    pages = []
    for u in _candidats(service, nom, liens_articles, c):
        trouve = _essayer(u, c)
        if trouve:
            pages = [trouve]
            break
    db.page_statut_noter(service, pages)
    log(f"page de statut de {nom} : {pages[0][0] if pages else 'introuvable'}")
    return pages


# --- Ce que dit la page officielle de CET incident --------------------------------------------------------------

def _pertinence(inc: dict, mots_incident: set[str], plusieurs: bool) -> int:
    texte = _sans_accents(f"{inc['nom']} {inc['message']}").lower()
    if not plusieurs:
        return 100
    communs = sum(1 for m in mots_incident if re.search(rf"\b{re.escape(m)}\b", texte))
    return min(100, communs * 40 + int(fuzz.partial_ratio(" ".join(sorted(mots_incident)), texte) / 4))


def officiel(lus: list[dict], debut: dt.datetime, mots_incident: set[str], plusieurs: bool) -> dict | None:
    """L'incident de la page officielle qui correspond, ou l'état global de la page.
    {etat: incident|resolu|ok|inconnu, titre, statut, message, maj, url}."""
    fenetre = debut - dt.timedelta(hours=6)
    candidats = []
    for lu in lus:
        for i in lu["incidents"]:
            quand = i["maj"] or i["debut"]
            if quand is None and i["statut"] not in FINIS:
                quand = debut   # état actuel sans date (page Microsoft) : vaut pour maintenant
            if not quand or quand < fenetre:
                continue
            p = _pertinence(i, mots_incident, plusieurs)
            if p >= 60:
                candidats.append((i["statut"] not in FINIS, p, quand, i))
    if candidats:
        actif, _, quand, i = max(candidats, key=lambda x: (x[0], x[1], x[2]))
        return {"etat": "incident" if actif else "resolu", "titre": i["nom"], "statut": i["statut"],
                "message": i["message"], "maj": quand.isoformat(), "url": i["url"]}
    for lu in lus:
        g = lu.get("global")
        if g and g.get("indicateur"):
            if g["indicateur"] == "none":
                return {"etat": "ok", "titre": g["texte"] or "Tout fonctionne", "statut": "", "message": "",
                        "maj": None, "url": lu["url"]}
            if not plusieurs:
                # Page en rouge à cause d'un incident ouvert avant nos articles : c'est lui, avec son vrai état
                anciens = [(i["maj"] or i["debut"], i) for i in lu["incidents"] if i["statut"] not in FINIS
                           and (i["maj"] or i["debut"]) and (i["maj"] or i["debut"]) >= debut - ACTIF_ANCIEN]
                if anciens:
                    quand, i = max(anciens, key=lambda x: x[0])
                    return {"etat": "incident", "titre": i["nom"], "statut": i["statut"], "message": i["message"],
                            "maj": quand.isoformat(), "url": i["url"]}
                return {"etat": "incident", "titre": g["texte"] or "Incident en cours", "statut": "", "message": "",
                        "maj": None, "url": lu["url"]}
    return None


# --- Downdetector : la courbe des signalements ----------------------------------------------------------------

POINT_DD = re.compile(r"""\{\s*["']?x["']?\s*:\s*["']([^"']+)["']\s*,\s*["']?y["']?\s*:\s*(-?\d+(?:\.\d+)?)\s*\}""")


CHEMIN_DD = re.compile(r"""<path\b[^>]*\bclass="[^"]*recharts-(?:area|line)-curve[^"]*"[^>]*>""")
D_SVG = re.compile(r'\bd="([^"]+)"')
CLASSE_SVG = re.compile(r'\bclass="([^"]+)"')
TICK_Y = re.compile(r"""<text\b[^>]*?\by="(-?[\d.]+)"[^>]*>\s*(?:<tspan[^>]*>)?\s*([\d\s\u202f\u00a0.,]+?)\s*<""")
GENERE_DD = re.compile(r'<meta\s+name="generated"\s+content="([^"]+)"')


def _points_svg(d: str) -> list[tuple[float, float]]:
    """Points d'un tracé SVG (M, L, et la fin de chaque segment C/Q/S/T)."""
    pts = []
    for cmd, args in re.findall(r"([MLCSQT])([^MLCSQTZHVA]*)", d, re.I):
        nombres = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?(?:e-?\d+)?", args)]
        pas = {"M": 2, "L": 2, "T": 2, "C": 6, "S": 4, "Q": 4}[cmd.upper()]
        for i in range(0, len(nombres) - pas + 1, pas):
            pts.append((nombres[i + pas - 2], nombres[i + pas - 1]))
    return pts


def _lire_recharts(page: str) -> dict | None:
    """Downdetector (fin 2026) dessine la courbe en SVG avec Recharts, sans les données en clair : on relit le tracé
    (24 h, un point par quart d'heure) et on remet les pixels à l'échelle des graduations de l'axe vertical."""
    courbes = []
    for m in CHEMIN_DD.finditer(page):
        d = D_SVG.search(m.group(0))
        if d:
            pts = _points_svg(d.group(1))
            if len(pts) >= 4:
                courbes.append((CLASSE_SVG.search(m.group(0)).group(1), pts))
    if not courbes:
        return None
    graduations = []   # libellés de l'axe vertical : <text orientation="left" y="…"><tspan>150</tspan></text>
    for m in TICK_Y.finditer(page):
        balise = m.group(0)[:m.group(0).find(">")]
        if 'orientation="left"' not in balise and "tick-value" not in balise:
            continue
        if 'orientation="bottom"' in balise or 'orientation="top"' in balise:
            continue
        v = re.sub(r"[\s\u202f\u00a0.,]", "", m.group(2))
        if v.isdigit():
            graduations.append((float(m.group(1)), int(v)))
    graduations = sorted(set(graduations))
    if len({v for _, v in graduations}) < 2:
        return None
    (y0, v0), (y1, v1) = graduations[0], graduations[-1]
    if y0 == y1 or v0 == v1:
        return None
    echelle = (v1 - v0) / (y1 - y0)
    g = GENERE_DD.search(page)
    fin = _date(g.group(1)) if g else None
    fin = fin or dt.datetime.now(dt.timezone.utc)
    fin = fin.replace(minute=fin.minute - fin.minute % 15, second=0, microsecond=0)

    def serie(pts):
        pts = sorted(dict(pts).items())   # un point par abscisse (aire = courbe + retour sur l'axe)
        n = len(pts)
        return [[(fin - dt.timedelta(minutes=15 * (n - 1 - k))).isoformat(), max(0, round(v0 + (y - y0) * echelle))]
                for k, (_, y) in enumerate(pts)]
    aires = [p for c, p in courbes if "area-curve" in c]
    lignes = [p for c, p in courbes if "line-curve" in c]
    principale = aires[0] if aires else lignes[0]
    base = next((p for p in lignes if p is not principale), None)
    return {"serie": serie(principale), "base": serie(base) if base else []}


# Page actuelle (Next.js) : les points sont dans le bloc de données, en JSON échappé (\"…\")
POINT_JSON_DD = re.compile(r'timestampUtc\\?"\s*:\s*\\?"([^"\\]+)\\?"\s*,\s*\\?"reportsValue\\?"\s*:\s*(\d+)'
                           r'\s*,\s*\\?"baselineValue\\?"\s*:\s*(\d+)')
INDICATEUR_DD = re.compile(r'LastIndicatorType\\?"\s*,\s*\\?"localizedName\\?"\s*:\s*\\?"((?:[^"\\]|\\u[0-9a-fA-F]{4}){1,60})\\?"\s*,'
                           r'\s*\\?"count\\?"\s*:\s*(\d+)\s*,\s*\\?"percentage\\?"\s*:\s*([\d.]+)')


def _lire_donnees_next(page: str) -> dict | None:
    vus, serie, base = set(), [], []
    for quand, n, ref in POINT_JSON_DD.findall(page):
        d = _date(quand)
        if not d or quand in vus:
            continue
        vus.add(quand)
        serie.append([d.isoformat(), int(n)])
        base.append([d.isoformat(), int(ref)])
    if len(serie) < 4:
        return None
    serie.sort()
    base.sort()
    problemes, noms = [], set()
    for nom, n, pct in INDICATEUR_DD.findall(page):
        if nom not in noms and len(problemes) < 3:
            noms.add(nom)
            problemes.append({"nom": re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), nom),
                              "part": round(float(pct))})
    return {"serie": serie, "base": base, "problemes": problemes}


def lire_downdetector(page: str) -> dict | None:
    """Les points du graphique de la page (signalements par quart d'heure sur 24 h, puis la ligne de base, la
    même longueur). {serie: [[iso, n]], base: [[iso, n]]} ou None. Données en clair (ancienne page) ou, à
    défaut, tracé SVG Recharts (page actuelle)."""
    lu = _lire_donnees_next(page)
    if lu:
        return lu
    if "recharts-" in page and not POINT_DD.search(page):
        return _lire_recharts(page)
    points = [(x, float(y)) for x, y in POINT_DD.findall(page)]
    points = [(x, y) for x, y in points if _date(x)]
    if len(points) < 4:
        return None
    moitie = len(points) // 2
    if len(points) % 2 == 0 and points[0][0] == points[moitie][0]:
        serie, base = points[:moitie], points[moitie:]
    else:
        serie, base = points, []
    return {"serie": [[x, int(y)] for x, y in serie], "base": [[x, int(y)] for x, y in base]}


# FlareSolverr (service optionnel « downdetector » de docker-compose.yml) : un vrai navigateur qui passe la protection
# anti-robots de Downdetector. Sans lui (profil non activé), le worker essaie directement, souvent refusé.
FLARESOLVERR = os.environ.get("FLARESOLVERR_URL", "http://flaresolverr:8191/v1")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")


class SansFlareSolverr(Exception):
    """Service FlareSolverr absent ou injoignable : on lit Downdetector directement."""


def via_flaresolverr(url: str, delai: int = 60) -> tuple[int, str]:
    """(code HTTP, page) de `url` lue par FlareSolverr. Adresse interne (réseau Docker « services ») : client à part,
    sans la garde « Internet seulement » ; seule une adresse Downdetector construite ici lui est envoyée."""
    if not FLARESOLVERR:
        raise SansFlareSolverr("non réglé")
    try:
        with httpx.Client(timeout=delai + 15, trust_env=False) as c:   # nom Docker interne : jamais par un proxy
            r = c.post(FLARESOLVERR, json={"cmd": "request.get", "url": url, "maxTimeout": delai * 1000})
            d = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise SansFlareSolverr(e.__class__.__name__) from e
    if d.get("status") != "ok" or not isinstance(d.get("solution"), dict):
        raise Bloque(f"FlareSolverr : {str(d.get('message') or d.get('status'))[:120]}")
    sol = d["solution"]
    return int(sol.get("status") or 0), str(sol.get("response") or "")[:TAILLE_MAX]


def releve_downdetector(slug: str, c: httpx.Client) -> dict | None:
    """Courbe de la page Downdetector ; None : pas de page de ce nom ; Bloque : le site refuse le robot.
    Par FlareSolverr s'il tourne, sinon directement."""
    if not SLUG.match(slug or ""):
        return None
    url = DD_URL.format(slug)
    par_fs = True
    try:
        code, corps = via_flaresolverr(url)
    except SansFlareSolverr as e:
        par_fs = False
        log(f"Downdetector « {slug} » : FlareSolverr absent ({e}), lecture directe")
        r = _get(c, url)
        code, corps = r.status_code, r.text
    except Bloque as e:
        e.flaresolverr = True
        log(f"Downdetector « {slug} » par FlareSolverr : échec ({e})")
        raise
    par = "par FlareSolverr" if par_fs else "en direct"
    try:
        lu = _courbe_dd(url, code, corps)
    except Bloque as e:
        e.flaresolverr = par_fs
        log(f"Downdetector « {slug} » {par} : refusé ({e}, page de {len(corps)} caractères)")
        raise
    except httpx.HTTPError as e:
        log(f"Downdetector « {slug} » {par} : {e}")
        raise
    log(f"Downdetector « {slug} » {par} : " + ("pas de page de ce nom (404)" if lu is None
                                                else f"courbe lue ({len(lu['serie'])} points)"))
    return lu


def _courbe_dd(url: str, code: int, corps: str) -> dict | None:
    if code == 404:
        return None
    if code in (403, 429, 503) or "challenge-platform" in corps or "Just a moment" in corps[:4000]:
        raise Bloque(f"Downdetector refuse le robot ({code})")
    if code >= 400:
        raise httpx.HTTPStatusError(f"Downdetector répond {code}", request=httpx.Request("GET", url),
                                    response=httpx.Response(code))
    lu = lire_downdetector(corps)
    if lu is None:
        raise Bloque("Downdetector : courbe introuvable dans la page")
    return lu


def tendance(sig: dict, debut: dt.datetime | None = None) -> dict:
    """Lecture de la courbe : {etat: pic|baisse|retombe|normal, pic, pic_le, actuel, actuel_le, base}."""
    serie = [(_date(x), y) for x, y in sig.get("serie") or [] if _date(x)]
    if not serie:
        return {"etat": "inconnu"}
    bases = [y for _, y in sig.get("base") or []]
    base = statistics.median(bases) if bases else statistics.median(y for _, y in serie)
    seuil = max(3 * base, 15)
    depuis = (debut - dt.timedelta(hours=3)) if debut else None
    fenetre = [(d, y) for d, y in serie if not depuis or d >= depuis] or serie
    pic_le, pic = max(fenetre, key=lambda p: p[1])
    actuel_le, actuel = serie[-1]
    if pic < seuil:
        etat = "normal"
    elif actuel >= seuil:
        etat = "pic"
    elif actuel <= max(1.5 * base, pic * 0.15, 5):
        etat = "retombe"
    else:
        etat = "baisse"
    return {"etat": etat, "pic": int(pic), "pic_le": pic_le.isoformat(), "actuel": int(actuel),
            "actuel_le": actuel_le.isoformat(), "base": round(base, 1)}


# --- Texte court de l'état, pour la page, les cartes et « L'essentiel » ----------------------------------------

def heure(iso) -> str:
    from claunote import pronote
    d = _date(iso) if not isinstance(iso, dt.datetime) else iso
    if not d:
        return ""
    d = d.astimezone(pronote.PARIS)
    aujourd_hui = dt.datetime.now(pronote.PARIS).date()
    h = f"{d.hour}\u00a0h\u00a0{d.minute:02d}"   # jamais « 10 » en fin de ligne et « h 04 » à la suivante
    if d.date() == aujourd_hui:
        return h
    if d.date() == aujourd_hui - dt.timedelta(days=1):
        return f"hier à {h}"
    return f"le {d.day:02d}/{d.month:02d} à {h}"


def a_heure(iso) -> str:
    """« à 14 h 35 », « hier à 14 h 35 », « le 28/12 à 14 h 35 » (jamais « à le 28/12 »)."""
    h = heure(iso)
    return f"à {h}" if h[:1].isdigit() else h


def _frais(quand: dt.datetime | None, maintenant: dt.datetime | None = None) -> bool:
    """Ce point de la courbe parle-t-il encore de maintenant ? (Downdetector refuse parfois le robot des heures.)"""
    return quand is not None and (maintenant or dt.datetime.now(dt.timezone.utc)) - quand <= DD_FRAIS


def _nombre(n: int) -> str:
    return f"{n:,}".replace(",", "\u202f")


def _duree(d: dt.timedelta) -> str:
    m = int(d.total_seconds() // 60)
    return f"{m // 60} h {m % 60:02d}" if m >= 60 and m % 60 else (f"{m // 60} h" if m >= 60 else f"{m} min")


def indicateur(inc: dict, maintenant: dt.datetime | None = None) -> dict | None:
    """Signalements Downdetector du moment, pour le bandeau : {n, texte, niveau (pic|baisse|normal), titre}.
    None si la dernière lecture est trop vieille : pas de chiffre de la veille à côté de « En direct »."""
    sig = inc.get("signalements") or {}
    serie = [(_date(x), y) for x, y in sig.get("serie") or [] if _date(x)]
    if not serie or not _frais(serie[-1][0], maintenant):
        return None
    t = tendance(sig, inc.get("debut"))
    quand, n = serie[-1]
    niveau = "pic" if t.get("etat") == "pic" else "baisse" if t.get("etat") == "baisse" else "normal"
    mot = {"pic": "en hausse", "baisse": "en baisse", "normal": "normal"}[niveau]
    titre = f"Downdetector, {heure(quand)} : {_nombre(n)} signalements (habituellement {_nombre(round(t.get('base') or 0))})"
    if t.get("pic") and t["etat"] in ("pic", "baisse", "retombe"):
        titre += f", pic de {_nombre(t['pic'])} {a_heure(t['pic_le'])}"
    return {"n": n, "nombre": _nombre(n), "texte": f"{_nombre(n)} signalement{'s' if n > 1 else ''} · {mot}",
            "mot": f" signalement{'s' if n > 1 else ''} · {mot}", "niveau": niveau, "titre": titre}


def analyse(inc: dict) -> str:
    """Ce que disent la courbe Downdetector et la page officielle, en une phrase (sans IA) :
    « Pic de 1 240 signalements à 4 h 45 (300× la normale), vague de 5 h, revenue à la normale depuis 9 h 30 ·
    surtout connexion (63 %) · rien sur la page officielle »."""
    sig = inc.get("signalements") or {}
    serie = [(_date(x), y) for x, y in sig.get("serie") or [] if _date(x)]
    morceaux = []
    if len(serie) >= 4:
        bases = [y for _, y in sig.get("base") or []]
        base = statistics.median(bases) if bases else statistics.median(y for _, y in serie)
        seuil = max(3 * base, 15)
        pic_le, pic = max(serie, key=lambda p: p[1])
        actuel_le, actuel = serie[-1]
        if pic < seuil:
            morceaux.append(f"signalements normaux sur 24 h ({_nombre(actuel)} {a_heure(actuel_le)})" if _frais(actuel_le)
                            else f"signalements normaux à la dernière lecture ({heure(actuel_le)})")
        else:
            hauts = [d for d, y in serie if y >= seuil]
            fois = f", {round(pic / base)}× la normale" if base >= 1 and pic / base >= 3 else ""
            texte = f"pic de {_nombre(pic)} signalements {a_heure(pic_le)}{fois}"
            if actuel >= seuil:
                texte += f", encore {_nombre(actuel)} {a_heure(actuel_le)}"
            else:
                fin = hauts[-1] + dt.timedelta(minutes=15)
                texte += f", vague de {_duree(fin - hauts[0])} revenue à la normale depuis {heure(fin)}"
            morceaux.append(texte)
        problemes = sig.get("problemes") or []
        if problemes:
            morceaux.append("surtout " + ", ".join(f"{p['nom'].lower()} ({p['part']} %)" for p in problemes[:2]))
    for s in signaux.reseau_en_alerte(sig.get("autres")) + signaux.gens_en_alerte(sig.get("autres")):
        morceaux.append(f"{s['texte']} ({s['nom']})")
    o = inc.get("officiel") or {}
    morceaux.append({"ok": "rien sur la page officielle", "rien": "rien sur la page officielle",
                     "incident": "confirmé par la page officielle",
                     "resolu": "résolu selon la page officielle"}.get(o.get("etat"), ""))
    texte = " · ".join(m for m in morceaux if m)
    return (texte[:1].upper() + texte[1:])[:320]


def texte_signalements(t: dict) -> str:
    if not t or t.get("etat") in (None, "inconnu"):
        return ""
    if t["etat"] == "normal":
        return f"Downdetector : signalements normaux ({_nombre(t['actuel'])} {a_heure(t['actuel_le'])})"
    pic = f"pic de {_nombre(t['pic'])} signalements {a_heure(t['pic_le'])}"
    if t["etat"] == "pic":
        return f"Downdetector : {pic}, encore {_nombre(t['actuel'])} {a_heure(t['actuel_le'])}"
    if t["etat"] == "retombe":
        return f"Downdetector : {pic}, retombés à {_nombre(t['actuel'])} {a_heure(t['actuel_le'])}"
    return f"Downdetector : {pic}, en baisse ({_nombre(t['actuel'])} {a_heure(t['actuel_le'])})"


def texte_officiel(o: dict | None, dater: bool = True) -> str:
    """`dater=False` pour le journal : l'entrée porte déjà son heure, et « hier » n'y serait plus vrai le lendemain."""
    if not o:
        return ""
    hote = (urlsplit(o.get("url") or "").hostname or "").removeprefix("www.")
    if o["etat"] == "ok":
        return f"Page officielle ({hote}) : aucun incident en cours"
    if o["etat"] == "rien":
        return f"Page officielle ({hote}) : aucun incident publié sur ce sujet pour l'instant"
    statut = STATUTS_OFFICIELS.get(o.get("statut") or "", "")
    quand = a_heure(o["maj"]) if dater and o.get("maj") else ""
    titre = o.get("titre") or ""
    if o["etat"] == "resolu":
        return f"Page officielle ({hote}) : résolu" + (f" {quand}" if quand else "") + (f" ({titre})" if titre else "")
    return (f"Page officielle ({hote}) : {statut or 'incident en cours'}" + (f", « {titre} »" if titre else "")
            + (f" (dernier point {quand})" if quand else ""))


def resume(inc: dict) -> dict:
    """{libelle, classe, texte, detail} : l'état vérifié en une ligne (« Rétabli à 16 h 05 (selon la page officielle) »).
    `detail` est le même texte sans le mot de l'état, à écrire à côté de la pastille qui le dit déjà."""
    statut = inc["statut"]
    sig = (inc.get("signalements") or {}).get("tendance") or {}
    o = inc.get("officiel")
    fin = inc.get("fin_raison")
    libelle = ETATS.get(statut, statut)
    if statut == "clos":
        detail = a_heure(inc.get("clos_le")) + (f" : {fin}" if fin else "")
        texte = f"{libelle} {detail}"
    elif statut == "retabli":
        detail = a_heure(inc.get("retabli_le")) + (f" ({fin})" if fin else "")
        texte = f"{libelle} {detail}"
    else:
        morceaux = []
        if o and o["etat"] == "incident":
            morceaux.append(STATUTS_OFFICIELS.get(o.get("statut") or "", "") or "incident confirmé par la page officielle")
        if sig.get("etat") in ("pic", "baisse", "retombe"):
            morceaux.append(texte_signalements(sig).removeprefix("Downdetector : ") + " (Downdetector)")
        detail = " · ".join(morceaux) or f"depuis {heure(inc['debut'])}"
        texte = f"{libelle} : {detail}" if morceaux else f"{libelle} {detail}"
    return {"libelle": libelle, "classe": statut, "texte": _couper(texte, 220), "detail": _couper(detail, 220)}


def courbe_svg(sig: dict, largeur: int = 320, hauteur: int = 90) -> dict | None:
    """La courbe Downdetector en chemins SVG (tracés par la page, rien de chargé chez Downdetector) :
    {largeur, hauteur, serie, base, pic: {x, y, n, heure}, max}."""
    serie = [(_date(x), y) for x, y in (sig or {}).get("serie") or [] if _date(x)]
    if len(serie) < 2:
        return None
    base = [(_date(x), y) for x, y in sig.get("base") or [] if _date(x)]
    t0, t1 = serie[0][0], serie[-1][0]
    duree = max((t1 - t0).total_seconds(), 1)
    haut = max(max(y for _, y in serie), max((y for _, y in base), default=0), 1)

    def chemin(points):
        return " ".join(f"{'M' if i == 0 else 'L'}{(d - t0).total_seconds() / duree * largeur:.1f},"
                        f"{hauteur - y / haut * (hauteur - 6):.1f}" for i, (d, y) in enumerate(points) if t0 <= d <= t1)
    pd, py = max(serie, key=lambda p: p[1])
    return {"largeur": largeur, "hauteur": hauteur, "serie": chemin(serie), "base": chemin(base) if base else "",
            "aire": chemin(serie) + f" L{largeur},{hauteur} L0,{hauteur} Z", "max": int(haut),
            "pic": {"x": round((pd - t0).total_seconds() / duree * largeur, 1),
                    "y": round(hauteur - py / haut * (hauteur - 6), 1), "n": int(py), "heure": a_heure(pd)},
            "debut": heure(t0), "fin": heure(t1)}


# --- Relevé périodique ------------------------------------------------------------------------------------------

def _mots_incident(inc: dict) -> set[str]:
    mots = set(_mots(inc["nom"])) | set(_mots(inc["service"].replace("-", " ")))
    for e in inc.get("evenements") or []:
        mots |= set(_mots(e.replace("-", " ")))
    return {m for m in mots if m not in GENERIQUES and len(m) >= 3}


def _ajouter(journal_l: list, genre: str, texte: str, source: str, maintenant: dt.datetime):
    if journal_l and journal_l[-1]["texte"] == texte:
        return
    journal_l.append({"le": maintenant.isoformat(), "genre": genre, "texte": _couper(texte, JOURNAL_MAX), "source": source})


def _meme_nouvelle(avant: dict, o: dict) -> bool:
    """La page officielle dit-elle la même chose qu'au relevé d'avant ? Un message gardé plus court, ou avec sa mise en
    forme (versions d'avant), n'est pas une nouvelle : ni ligne au journal, ni notification."""
    if any((avant.get(k) or "") != (o.get(k) or "") for k in ("etat", "statut", "titre")):
        return False
    a, b = ("".join(_mots(x.get("message") or "")) for x in (avant, o))
    return a == b or (min(len(a), len(b)) >= 150 and (a.startswith(b) or b.startswith(a)))


def _page_inchangee(inc: dict, o: dict, journal_l: list, maintenant: dt.datetime) -> dt.timedelta:
    """Depuis combien de temps la page officielle n'a rien dit de neuf (jamais plus que l'âge de l'incident) : la date
    qu'elle affiche, et le dernier changement vu ici (la première lecture n'en est un que sur une page sans date)."""
    maj = _date(o.get("maj"))
    vus = [_date(j["le"]) for j in journal_l if j["genre"] == "officiel"]
    return maintenant - max(d for d in (inc["debut"], maj, *(vus[1:] if maj else vus)[-1:]) if d)


DD_PAUSE_FS = 3600   # refus malgré FlareSolverr : nouvel essai dans 1 h


def flaresolverr_pret() -> bool:
    """FlareSolverr répond-il ? (sa page d'accueil : « FlareSolverr is ready! »)"""
    if not FLARESOLVERR:
        return False
    try:
        with httpx.Client(timeout=3, trust_env=False) as c:
            return c.get(FLARESOLVERR.rsplit("/v1", 1)[0] + "/").status_code == 200
    except httpx.HTTPError:
        return False


def liens_pages(pages: list) -> list[list[str]]:
    """Liens à montrer pour les pages de statut : un par site, vers sa page d'accueil (les adresses lues sont
    souvent des API, ex. status.cloud.microsoft/api/posts/m365Consumer et /mac)."""
    vus, liens = set(), []
    for p in pages:
        u = httpx.URL(p[0])
        if u.host and u.host not in vus:
            vus.add(u.host)
            liens.append([f"{u.scheme}://{u.host}/", u.host])
    return liens


def _dd_en_pause(maintenant: float) -> bool:
    """Pause après un refus. Une pause prise en lecture directe saute dès que FlareSolverr répond (profil activé
    après coup) : inutile d'attendre 6 h."""
    v = str(db.etat_valeur("incidents_dd_pause") or "0")
    fin, _, mode = v.partition(":")
    if float(fin or 0) <= maintenant:
        return False
    if mode != "flaresolverr" and flaresolverr_pret():
        db.etat_ecrire("incidents_dd_pause", "0")
        return False
    return True


def relever(inc: dict, c: httpx.Client, cn: httpx.Client | None = None,
            maintenant: dt.datetime | None = None) -> dict:
    """Un relevé de l'incident : page officielle, Downdetector, décision (en cours, rétabli, clos). Écrit en base,
    renvoie les champs changés."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    journal_l = list(inc.get("journal") or [])
    info = CATALOGUE.get(inc["service"], {})
    champs: dict = {"releve_le": maintenant}
    # Repéré avant que le tri sache écarter les changements annoncés : plus aucun article ne parle d'une panne
    try:
        arts = _liens_articles(inc)
    except Exception:
        arts = []
    if arts and not any(est_une_panne(a) for a in arts):
        journal_l = list(inc.get("journal") or [])
        _ajouter(journal_l, "clos", "Incident clos : pas une panne (changement annoncé)", "suivi", maintenant)
        champs.update(statut="clos", clos_le=maintenant, fin_raison="pas une panne", journal=journal_l)
        db.incident_maj(inc["id"], **champs)
        return champs
    # 1. Pages de statut (cherchées une fois)
    pages = info.get("pages") or inc.get("pages") or []   # catalogue d'abord : ses adresses suivent les mises à jour
    if pages != (inc.get("pages") or []) and info.get("pages"):
        champs["pages"] = pages
    if not pages and (not inc.get("pages_le") or inc["pages_le"] < maintenant - dt.timedelta(hours=6)):
        liens = [a["lien"] for a in _liens_articles(inc)]
        try:
            pages = trouver_pages(inc["service"], inc["nom"], liens, c, maintenant)
        except Exception as e:   # une recherche ratée ne bloque pas le reste du relevé
            log(f"{inc['nom']} : recherche de la page de statut impossible : {e}")
            pages = []
        champs.update(pages=pages, pages_le=maintenant)
    lus = []
    for url, genre in pages:
        try:
            lus.append(lire_page(url, genre, c))
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError) as e:
            log(f"{inc['nom']} : page {url} illisible ({e.__class__.__name__})")
    o = officiel(lus, inc["debut"], _mots_incident(inc), bool(info.get("plusieurs"))) if lus else inc.get("officiel")
    if lus and o is None:   # pages lues, mais rien qui parle de cette panne
        o = {"etat": "rien", "titre": "", "statut": "", "message": "", "maj": None, "url": lus[0]["url"]}
    avant = inc.get("officiel") or {}
    if o and o != avant:
        champs["officiel"] = o
        texte = texte_officiel(o, dater=False) + (f" : {o['message']}" if o.get("message") and o["etat"] != "ok" else "")
        if not _meme_nouvelle(avant, o):
            if o["etat"] != "rien":
                _ajouter(journal_l, "officiel", texte, "page officielle", maintenant)
        elif journal_l and journal_l[-1]["genre"] == "officiel":   # même nouvelle, mieux lue : la ligne est réécrite
            journal_l[-1] = {**journal_l[-1], "texte": _couper(texte, JOURNAL_MAX)}
    # 2. Downdetector
    sig = dict(inc.get("signalements") or {})
    slug = inc.get("downdetector")
    if slug is None:
        slug = info.get("dd", inc["service"]) if "dd" in info else inc["service"]
    if slug and _dd_en_pause(maintenant.timestamp()):
        log(f"{inc['nom']} : Downdetector en pause après un refus")
    elif slug:
        sig["essai_le"] = maintenant.isoformat()
        try:
            lu = releve_downdetector(slug, cn or c)
            if lu is None:
                log(f"{inc['nom']} : pas de page Downdetector « {slug} »")
                slug = ""
            else:
                t = tendance(lu, inc["debut"])
                ancien = (sig.get("tendance") or {}).get("etat")
                sig = {**lu, "tendance": t, "releve_le": maintenant.isoformat(), "url": DD_URL.format(slug),
                       "essai_le": maintenant.isoformat()}
                if t["etat"] != ancien and t["etat"] in ("pic", "retombe") or (t["etat"] == "baisse" and ancien == "pic"):
                    _ajouter(journal_l, "signalements", texte_signalements(t), "Downdetector", maintenant)
        except Bloque as e:
            fs = getattr(e, "flaresolverr", False)
            db.etat_ecrire("incidents_dd_pause", f"{maintenant.timestamp() + (DD_PAUSE_FS if fs else DD_PAUSE)}"
                                                 f":{'flaresolverr' if fs else 'direct'}")
            log(f"{inc['nom']} : {e} : nouvel essai dans {'1' if fs else '6'} h")
            sig.update(bloque=True, par="flaresolverr" if fs else "direct",
                       reessai_le=(maintenant + dt.timedelta(seconds=DD_PAUSE_FS if fs else DD_PAUSE)).isoformat())
        except (httpx.HTTPError, ValueError) as e:
            log(f"{inc['nom']} : Downdetector injoignable ({e.__class__.__name__})")
    # 2 bis. Autres signaux : réseau (IODA, RIPEstat, Cloudflare Radar) et messages Bluesky
    anciens = {s["source"]: s.get("etat") for s in (inc.get("signalements") or {}).get("autres") or []}
    try:
        autres = signaux.relever(info, inc["nom"], c, maintenant)
    except Exception as e:   # jamais bloquant
        log(f"{inc['nom']} : autres signaux illisibles : {e}")
        autres = (inc.get("signalements") or {}).get("autres") or []
    for s in autres:
        if s["etat"] == "alerte" and anciens.get(s["source"]) != "alerte":
            _ajouter(journal_l, "signalements", f"{s['nom']} : {s['texte']}", s["nom"], maintenant)
    if autres:
        sig["autres"] = autres
    reseau_ko, gens_ko = signaux.reseau_en_alerte(autres), signaux.gens_en_alerte(autres)
    champs["signalements"] = sig or None
    if slug != inc.get("downdetector"):
        champs["downdetector"] = slug
    # 3. Décision
    statut, nouveau = inc["statut"], inc["statut"]
    t = sig.get("tendance") or {}
    if not _frais(_date(t.get("actuel_le")), maintenant):
        t = {}   # plus lue depuis des heures : un pic de la veille ne garde pas la panne ouverte
    o_etat = (o or {}).get("etat")
    raison = None
    if o_etat == "resolu" or (o_etat == "ok" and avant.get("etat") == "incident"):
        nouveau, raison = "retabli", "selon la page officielle"
    elif o_etat == "incident" or reseau_ko:   # réseau coupé vu de l'extérieur : la panne n'est pas finie
        nouveau = "en_cours"
    elif t.get("etat") == "retombe":
        nouveau, raison = "retabli", "signalements Downdetector revenus à la normale"
    elif t.get("etat") == "pic":
        nouveau = "en_cours"
    elif (lus and o_etat in ("ok", "rien") and t.get("etat") != "baisse" and not gens_ko
          and maintenant - inc["debut"] >= CALME_AVANT_RETABLI):
        # Page officielle lue, plus rien d'ouvert, pas de vague de signalements : la panne n'est plus d'actualité
        # (sinon un incident jamais publié restait « En direct » tant que la presse en reparlait)
        nouveau, raison = "retabli", "la page officielle n'affiche plus d'incident"
    if statut == "retabli" and nouveau == "en_cours":
        _ajouter(journal_l, "reprise", "Rechute : le problème est de retour", "suivi", maintenant)
        champs.update(statut="en_cours", retabli_le=None, fin_raison=None)
    elif statut == "en_cours" and nouveau == "retabli":
        _ajouter(journal_l, "retabli", f"Rétabli ({raison})", "suivi", maintenant)
        champs.update(statut="retabli", retabli_le=maintenant, fin_raison=raison)
    statut = champs.get("statut", statut)
    retabli_le = champs.get("retabli_le", inc.get("retabli_le"))
    dernier = max(filter(None, [inc.get("dernier_article"), inc["debut"]]))
    clos = None
    if statut == "retabli" and retabli_le and maintenant - retabli_le >= RETABLI_AVANT_CLOS:
        clos = f"rétabli depuis {int(RETABLI_AVANT_CLOS.total_seconds() // 3600)} h sans rechute"
    elif statut == "en_cours" and t.get("etat") not in ("pic", "baisse") and not reseau_ko and not gens_ko:
        muet = maintenant - dernier >= SANS_NOUVELLES   # plus d'article
        if o_etat != "incident":
            clos = "plus aucune nouvelle depuis 12 h" if muet else None
        elif _suite_d_une_panne_close(inc, o):
            clos = "suite d'une panne déjà close, rien de neuf sur la page officielle"
        else:
            fige = _page_inchangee(inc, o, journal_l, maintenant)
            if o.get("statut") in CORRECTIF_POSE and fige >= CORRECTIF_TIENT:
                clos = "correctif en place, aucune rechute depuis plus de 6 h"
            elif fige >= PAGE_FIGEE and (muet or maintenant - inc["debut"] >= DUREE_MAX):
                clos = "page officielle inchangée depuis plus de 24 h"
    if not clos and maintenant - inc["debut"] >= DUREE_MAX and o_etat != "incident":
        clos = "plus suivi après 3 jours"
    if clos:
        _ajouter(journal_l, "clos", f"Incident clos : {clos}", "suivi", maintenant)
        champs.update(statut="clos", clos_le=maintenant, fin_raison=champs.get("fin_raison") or inc.get("fin_raison") or clos)
    vif = inc.get("suivi") or o_etat == "incident" or t.get("etat") in ("pic", "baisse") or reseau_ko
    champs["prochain_le"] = maintenant + dt.timedelta(seconds=RELEVE_VIF if vif and statut == "en_cours" else RELEVE_CALME)
    champs["journal"] = journal_l
    db.incident_maj(inc["id"], **champs)
    return champs


def _suite_d_une_panne_close(inc: dict, o: dict) -> bool:
    """Un article raconte après coup une panne déjà close, dont la page officielle affiche toujours l'incident (jamais
    passé à « résolu ») : rien n'est retombé en panne. Seulement si la page n'a pas bougé depuis la clôture."""
    maj = _date(o.get("maj"))
    if not maj or maj > inc["debut"]:
        return False
    p = db.incident_clos_avant(inc["service"], inc["id"])
    return bool(p) and (p["officiel"] or {}).get("titre") == o.get("titre") and maj <= p["clos_le"]


def _liens_articles(inc: dict) -> list[dict]:
    with db.sans_compte():
        return [a for a in db.articles_des_cles(list(inc.get("articles") or [])[:5]) if a.get("lien")]


def prevenir(inc: dict, maintenant: dt.datetime | None = None) -> int:
    """Nouvelles de l'incident pour ceux qui le suivent : une notification par compte, au plus toutes les 30 min
    (le rétablissement, la rechute et la clôture partent tout de suite)."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    journal_l = inc.get("journal") or []
    envoyees = 0
    for s in db.incident_suiveurs(inc["id"]):
        nouvelles = journal_l[s["vu"]:]
        if not nouvelles:
            continue
        important = any(n["genre"] in ("retabli", "clos", "reprise") for n in nouvelles)
        if not important and s["notifie_le"] and maintenant - s["notifie_le"] < NOTIF_ECART:
            continue
        compte = s["compte_id"]
        destinataire = None if compte == 1 else compte
        if not notifications.preferences(destinataire).get("actualites", True):
            db.incident_suiveur_maj(inc["id"], compte, len(journal_l), False)
            continue
        etat = resume(inc)
        titre = f"🔎 {inc['nom']} : {etat['libelle'].lower()}"
        corps = " · ".join(n["texte"] for n in nouvelles[-2:])
        cle = f"actu-incident:{inc['id']}:{len(journal_l)}@{compte}"
        if db.notifier_compte(destinataire, cle, titre[:120], _couper(corps, 300), f"/actualites/incident/{inc['id']}"):
            envoyees += 1
        db.incident_suiveur_maj(inc["id"], compte, len(journal_l), True)
    return envoyees


_demarre = False


def surveiller() -> int:
    """Relève les incidents dont c'est le tour (au plus 10 par passage). Renvoie le nombre relevé."""
    global _demarre
    if not _demarre:   # démarrage du worker (mise à jour, FlareSolverr activé…) : tout est relevé tout de suite
        _demarre = True
        try:
            db.incidents_relever_maintenant()
            db.etat_ecrire("incidents_dd_pause", "0")   # nouvelle version, FlareSolverr arrivé… : on retente
        except Exception as e:
            log(f"relevé au démarrage impossible : {e}")
    a_faire = db.incidents_a_relever()
    if not a_faire:
        return 0
    with client() as c, client(navigateur=True) as cn:
        for inc in a_faire:
            try:
                champs = relever(inc, c, cn)
                prevenir({**inc, **champs})
            except Exception as e:
                log(f"incident #{inc['id']} ({inc['nom']}) : relevé raté : {e}")
                db.incident_maj(inc["id"], prochain_le=dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=RELEVE_CALME))
    return len(a_faire)


# --- Vérification des sources du catalogue (à la main, sur la VM) ---------------------------------------------
#   docker compose exec worker python -m claunote.incidents            (tous les services)
#   docker compose exec worker python -m claunote.incidents ovhcloud   (un seul)

def verifier_catalogue(services: list[str] | None = None) -> list[dict]:
    """Chaque page de statut et la page Downdetector de chaque service : lisible ou pas, et ce qu'on en tire."""
    lignes = []
    with client() as c, client(navigateur=True) as cn:
        for cle, info in CATALOGUE.items():
            if services and cle not in services:
                continue
            pages = []
            for url, genre in info.get("pages") or []:
                try:
                    lu = lire_page(url, genre, c)
                    g = (lu.get("global") or {}).get("indicateur") or "?"
                    pages.append(f"✓ {urlsplit(url).hostname} ({len(lu['incidents'])} incident(s), global {g})")
                except Exception as e:
                    pages.append(f"✗ {urlsplit(url).hostname} ({e.__class__.__name__})")
            slug, dd = info.get("dd"), "—"
            if slug:
                try:
                    lu = releve_downdetector(slug, cn)
                    dd = (f"✓ {slug} ({len(lu['serie'])} points, dernier {lu['serie'][-1][1]})" if lu
                          else f"✗ {slug} (pas de page de ce nom)")
                except Exception as e:
                    dd = f"✗ {slug} ({e.__class__.__name__}: {str(e)[:60]})"
            try:
                autres = [f"{'✓' if s['etat'] != 'inconnu' else '✗'} {s['nom']} : {s['texte']}"
                          for s in signaux.relever(info, info["nom"], c)]
            except Exception as e:
                autres = [f"✗ autres signaux ({e.__class__.__name__})"]
            lignes.append({"service": cle, "nom": info["nom"], "pages": pages or ["— aucune page connue"], "dd": dd,
                           "autres": autres})
    return lignes


if __name__ == "__main__":
    import sys
    for ligne in verifier_catalogue(sys.argv[1:] or None):
        print(f"\n{ligne['nom']} [{ligne['service']}]")
        for p in ligne["pages"]:
            print(f"  statut       {p}")
        print(f"  downdetector {ligne['dd']}")
        for a in ligne["autres"]:
            print(f"  signal       {a}")
