"""Actualités : flux RSS que tu choisis, résumés et triés par l'IA selon tes sujets, alertes pour le rare et le grave.

    flux RSS / Atom ──┐                          ┌─► page Actualités : résumé en une phrase (« Pour toi », tout…)
    (sites ajoutés)   ├─► relevé toutes les ─► articles ─► tri par l'IA (Haiku, par lots de 40) ─┤
    Google Actualités ┘   30 min (ETag)      (dédup par lien)  sinon mots-clés                    ├─► notification si
    (recherche d'un sujet)                                                                        │   ALERTE (rare, grave)
                                                                                                  └─► « L'essentiel » :
                                                                         le point du jour en 2 à 7 points (Opus)
                                                                         + une notification par jour, à l'heure
                                                                           où tu lis d'habitude tes actualités

- Plus intéressant à lire : l'IA donne à chaque article une étiquette d'événement (la même info chez trois sites
  = une seule carte « aussi chez… ») et la notion de ta formation qu'il illustre (VLAN, RGPD…), reliée à ton
  cours sur ce sujet s'il y en a un ; l'image de l'article passe par le site (vignette réduite, jamais de
  chargement direct depuis un site tiers).
- Pour toutes les formations : rien n'est propre au BTS dans les consignes de l'IA ; elle s'appuie sur la formation
  renseignée (page Matières, formations.py) et sur tes sujets suivis.

- Dédup : un article = son lien nettoyé (sans utm_…, sans #) ; le même dans deux flux n'apparaît qu'une fois.
- Pas de spam : à son premier relevé, un flux n'annonce rien ; seule une « alerte » (jugée par l'IA : grosse
  fuite, faille critique exploitée dans un produit répandu, panne majeure) d'un sujet « à notifier » sonne, une
  seule fois par événement (étiquette commune aux articles qui en parlent) ; ou chaque nouveauté d'un flux
  « tout m'intéresse » ; puis la file commune (notifications.py) : silence, même texte < 20 h, plus de 3 = résumé.
- Sans Claude (limite, panne, réglage) : repérage par mots-clés (rien ne sonne), refait par l'IA à son retour.
- À chaque compte son fil : ses sources, ses sujets, ses articles lus ou favoris, son « Essentiel », ses réglages
  et ses notifications, sur ses appareils, selon ses heures de silence (le worker fait le tour compte par compte,
  sous la séparation de la base). Un compte sans forfait Claude reprend ce que l'IA a dit du même article chez
  un autre compte (résumé, alerte) et le range dans ses sujets par mots-clés : ses alertes sonnent quand même.
- Fil par défaut : tant qu'un compte n'a rien changé, son fil suit celui que l'admin a choisi pour tout le monde
  (sinon la sélection de départ), alertes activées sur chaque sujet. Il change une source ou un sujet : son fil
  devient le sien (« personnalisé ») ; un bouton le remet sur le fil par défaut.
"""
import contextvars
import datetime as dt
import functools
import hashlib
import html
import io
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import httpx
from rapidfuzz import fuzz, process

from claunote import agent, cve, db, fuites, incidents, journal, local, notifications, reseau

RELEVE = 30 * 60          # secondes entre deux relevés des flux
LOT = 40                  # articles par appel à l'IA
FRAIS = 14                # jours : au-delà, un article n'est pas envoyé à l'IA (mots-clés seulement)
SANS_IA_APRES = 3 * 3600  # Claude absent plus longtemps : tri par mots-clés pour ne pas bloquer
REPRISE_HEURES = 36       # articles rangés sans l'IA depuis moins longtemps : retriés quand Claude revient
REPRISE_TOUTES = 3 * 3600
SEUIL_ALERTE = 0.8        # une alerte que l'IA elle-même ne note pas au moins 0,8 n'en est pas une (trop de 🚨 noyaient les vraies)
SEUIL_IMPORTANT = 0.75   # badge « Important » sur la page (les notifications, elles, ne partent que pour une alerte)
AGE_NOTIF = 2             # jours : un article plus vieux ne sonne jamais (flux qui republie ses archives)
POINT_TOUTES = 3 * 3600   # « L'essentiel » refait au plus toutes les 3 h (ou tout de suite pour une alerte)
POINT_FENETRE = 24        # heures d'actualité prises en compte pour le point du jour
POINT_SEUIL = 0.6         # importance minimale d'un article pour entrer dans le point
POINT_MAX = 80            # articles importants lus au plus (regroupés ensuite par histoire)
POINT_HISTOIRES = 24      # histoires distinctes proposées à l'IA
UA = "Mozilla/5.0 (compatible; Claunote/1.0; lecteur RSS personnel)"
DEFAUT = {"ia": True, "quotidien": "auto"}   # quotidien : "auto" (ton heure de lecture), "HH:MM" ou "non"
QUOTIDIEN_DEFAUT = dt.time(7, 30)   # heure de la notification du jour tant qu'on ne sait pas quand tu lis
QUOTIDIEN_JOURS = 28                # jours d'habitudes de lecture gardés
QUOTIDIEN_MIN = 5                   # jours de lecture qu'il faut pour choisir l'heure toute seule

# (adresse, nom, catégorie, page d'accueil du site). Une adresse « podcast:Nom » ou « youtube:Nom » est retrouvée au
# premier relevé (annuaire Apple Podcasts, page de la chaîne) ; un flux qui ne répond plus est recherché sur la page
# d'accueil du site (la plupart l'annoncent), il se répare tout seul.
FLUX_DEFAUT = [
    # Sécurité
    ("https://www.cert.ssi.gouv.fr/alerte/feed/", "CERT-FR : alertes de sécurité", "Sécurité", "https://www.cert.ssi.gouv.fr/"),
    ("https://www.cert.ssi.gouv.fr/actualite/feed/", "CERT-FR : actualités", "Sécurité", "https://www.cert.ssi.gouv.fr/"),
    ("https://www.bleepingcomputer.com/feed/", "BleepingComputer", "Sécurité", "https://www.bleepingcomputer.com/"),
    ("https://cyberguerre.numerama.com/feed/", "Cyberguerre", "Sécurité", "https://cyberguerre.numerama.com/"),
    ("https://feeds.feedburner.com/TheHackersNews", "The Hacker News", "Sécurité", "https://thehackernews.com/"),
    ("https://www.undernews.fr/feed", "UnderNews", "Sécurité", "https://www.undernews.fr/"),
    ("https://www.welivesecurity.com/fr/rss/feed/", "WeLiveSecurity", "Sécurité", "https://www.welivesecurity.com/fr/"),
    # Références cyber ajoutées en décembre 2026 : fuites françaises (ZATAZ, LeMagIT), failles et attaques (SecurityWeek,
    # The Record, Krebs), conseils officiels aux particuliers et entreprises (Cybermalveillance.gouv.fr)
    ("https://www.zataz.com/feed/", "ZATAZ", "Sécurité", "https://www.zataz.com/"),
    ("https://www.lemagit.fr/rss/ContentSyndication.xml", "LeMagIT", "Sécurité", "https://www.lemagit.fr/"),
    ("https://www.securityweek.com/feed/", "SecurityWeek", "Sécurité", "https://www.securityweek.com/"),
    ("https://therecord.media/feed", "The Record", "Sécurité", "https://therecord.media/"),
    ("https://krebsonsecurity.com/feed/", "Krebs on Security", "Sécurité", "https://krebsonsecurity.com/"),
    ("https://www.cybermalveillance.gouv.fr/feed/atom-flux-actualites", "Cybermalveillance.gouv.fr", "Sécurité",
     "https://www.cybermalveillance.gouv.fr/"),
    # Liste des fuites de données françaises : flux réécrit en articles lisibles par fuites.py
    (fuites.FLUX, fuites.NOM, "Sécurité", fuites.SITE),
    # Tech généraliste
    ("https://next.ink/feed/", "Next", "Tech généraliste", "https://next.ink/"),
    ("https://korben.info/feed", "Korben", "Tech généraliste", "https://korben.info/"),
    ("https://www.numerama.com/feed/", "Numerama", "Tech généraliste", "https://www.numerama.com/"),
    ("https://www.ginjfo.com/feed", "GinjFo", "Tech généraliste", "https://www.ginjfo.com/"),
    ("https://www.tomshardware.fr/feed/", "Tom's Hardware", "Tech généraliste", "https://www.tomshardware.fr/"),
    ("https://www.lemondeinformatique.fr/flux-rss/thematique/toutes-les-actualites/rss.xml", "Le Monde Informatique",
     "Tech généraliste", "https://www.lemondeinformatique.fr/"),
    ("https://www.01net.com/feed/", "01net", "Tech généraliste", "https://www.01net.com/"),
    ("https://www.clubic.com/feed/news.rss", "Clubic", "Tech généraliste", "https://www.clubic.com/"),
    # IT (admin systèmes et réseaux)
    ("https://www.it-connect.fr/feed/", "IT-Connect", "IT", "https://www.it-connect.fr/"),
    ("https://4sysops.com/feed/", "4sysops", "IT", "https://4sysops.com/"),
    ("https://blogmotion.fr/feed", "Blogmotion", "IT", "https://blogmotion.fr/"),
    ("https://lecrabeinfo.net/feed", "Le Crabe Info", "IT", "https://lecrabeinfo.net/"),
    ("https://www.malekal.com/feed/", "malekal.com", "IT", "https://www.malekal.com/"),
    ("https://www.tech2tech.fr/feed/", "Tech2Tech", "IT", "https://www.tech2tech.fr/"),
    # Linux
    ("https://www.linuxtricks.fr/rss.xml", "Linuxtricks", "Linux", "https://www.linuxtricks.fr/"),
    # Microsoft
    ("https://www.monwindows.com/feed", "MonWindows", "Microsoft", "https://www.monwindows.com/"),
    ("https://www.nextofwindows.com/feed", "Next of Windows", "Microsoft", "https://www.nextofwindows.com/"),
    ("https://www.windowscentral.com/feeds/all", "Windows Central", "Microsoft", "https://www.windowscentral.com/"),
    # NAS
    ("https://www.cachem.fr/feed/", "Cachem", "NAS", "https://www.cachem.fr/"),
    ("https://nascompares.com/feed/", "NAS Compares", "NAS", "https://nascompares.com/"),
    # Podcast (épisodes écoutables sur la page)
    ("podcast:De quoi j'me mail", "De quoi j'me mail", "Podcast", ""),
    ("podcast:Le rendez-vous Tech", "Le rendez-vous Tech", "Podcast", ""),
    ("podcast:Tech Café", "Tech Café", "Podcast", ""),
    # YouTube (une chaîne = un flux de ses vidéos)
    ("youtube:Tech2Tech Mikaël", "Tech2Tech (YouTube)", "YouTube", ""),
]
FLUX_CYBER_2026_12 = ["ZATAZ", "LeMagIT", "SecurityWeek", "The Record", "Krebs on Security", "Cybermalveillance.gouv.fr"]
# Ajoutés après coup aux installations existantes (une fois), par nom
FLUX_AJOUTES = {"actualites_flux_2": ["Numerama", "01net"], "actualites_flux_3": ["Clubic"],
                # les sources de ton lecteur RSS (2026-11), rangées par catégories comme chez toi
                "actualites_flux_4": [t for _, t, _, _ in FLUX_DEFAUT
                                      if not t.startswith("CERT-FR") and t not in ("Le Monde Informatique", "01net", "Clubic")
                                      and t not in (*FLUX_CYBER_2026_12, fuites.NOM)],
                "actualites_flux_5": FLUX_CYBER_2026_12, "actualites_flux_6": [fuites.NOM]}
SUJETS_DEFAUT = [   # sélection de départ (informatique), à changer sur la page Sources selon ta formation
    ("Cybersécurité", "Failles critiques à corriger, cyberattaques marquantes, rançongiciels, fuites de données, "
     "recommandations de l'ANSSI.",
     ["faille", "vulnérabilité", "CVE", "rançongiciel", "ransomware", "cyberattaque", "phishing", "hameçonnage",
      "ANSSI", "CERT-FR", "fuite de données", "zero-day", "correctif"]),
    ("Réseaux", "Équipements et protocoles réseau (Cisco, Fortinet, pfSense, routage, VLAN, Wi-Fi, IPv6, VPN, "
     "pare-feu) : nouveautés et failles qui comptent.",
     ["Cisco", "Fortinet", "FortiGate", "pfSense", "VLAN", "routeur", "commutateur", "switch", "Wi-Fi", "IPv6",
      "VPN", "pare-feu", "firewall", "BGP", "DNS", "DHCP"]),
    ("Systèmes et virtualisation", "Administration Windows Server, Linux, Active Directory, virtualisation "
     "(Proxmox, VMware, Hyper-V), conteneurs, sauvegarde, supervision et cloud : ce qui sert à un admin "
     "système.",
     ["Windows Server", "Linux", "Debian", "Ubuntu", "Active Directory", "Proxmox", "VMware", "Hyper-V", "Docker",
      "Kubernetes", "Veeam", "sauvegarde", "Zabbix", "GLPI", "Ansible", "Azure", "Microsoft 365"]),
]
# Descriptions de départ qui parlaient du BTS SIO (PR #53) : rendues neutres si elles n'ont pas été modifiées
DESCRIPTIONS_BTS = {
    "Réseaux": "Équipements et protocoles réseau (Cisco, Fortinet, pfSense, routage, VLAN, Wi-Fi, IPv6, VPN, "
               "pare-feu) : nouveautés et failles utiles à un étudiant en BTS SIO option SISR.",
    "Systèmes et virtualisation": "Administration Windows Server, Linux, Active Directory, virtualisation "
                                  "(Proxmox, VMware, Hyper-V), conteneurs, sauvegarde, supervision et cloud : ce qui "
                                  "sert à un admin système débutant (BTS SIO option SISR).",
}
# Sujets de départ d'avant (PR #52) : remplacés par ceux de l'option SISR s'ils n'ont pas été modifiés
ANCIENS_DEFAUT = {
    "Réseaux et systèmes": "Administration Windows Server, Linux, Active Directory, réseau (Cisco, VLAN, Wi-Fi), "
                           "virtualisation et cloud : nouveautés utiles à un étudiant de BTS SIO.",
    "Développement": "Langages, frameworks et outils de développement (Python, PHP, Java, JavaScript, SQL, Git), "
                     "IA pour développer.",
}

PROMPT = """Tu fais la veille d'actualités d'un élève ou d'un étudiant, en France. Il veut du condensé, rapide à
lire, et n'être alerté que pour le rare et le grave.
{formation}Ses sujets suivis :
{sujets}
{deja}
Sur l'entrée : des articles, un par ligne en JSON (id, source, titre, extrait, et parfois "faits" : les données
officielles des failles citées : note CVSS, exploitation confirmée par la CISA, probabilité d'exploitation EPSS).
Les "faits" priment sur le ton de l'article : une faille « exploitée » et critique dans un produit répandu de ses
sujets mérite un score haut ; une faille sans exploitation et de note moyenne reste modeste, même racoleuse.
Pour chaque article :
- "sujets" : les codes des sujets qu'il concerne VRAIMENT (pas un simple mot en commun ; [] si aucun) ;
- "score" : son importance pour lui, d'après ses sujets et sa formation, de 0 à 1 (0,9 : événement majeur ;
  0,6 : intéressant ; 0,3 : anecdotique ; 0 : hors sujet, pub, promo, bon plan, test de produit) ;
- "titre" : un titre neutre et informatif en français, 12 mots au plus, qui dit le fait (« Fuite chez France
  Travail : 43 millions de personnes touchées ») : pas de racolage, pas de question, pas de « vous ne devinerez
  jamais » ; le titre d'origine s'il est déjà clair ; vide si hors sujet ;
- "resume" : en français, style dépêche, 20 mots au plus : ce qui s'est passé, qui est touché, l'ampleur, et
  s'il y a quelque chose à faire (« Mettre à jour FortiOS en 7.4.5 »). Chiffres concrets, pas de « cet article »
  ni de formule creuse. Vide si hors sujet ;
- "alerte" : true SEULEMENT pour un événement rare et grave, dans ses sujets, qu'il doit connaître le jour même :
  par exemple piratage ou fuite massive d'une grande organisation (des millions de personnes), fuite ou
  cyberattaque CONFIRMÉE (par l'organisme, la CNIL, l'ANSSI ou des médias reconnus) chez une banque, un assureur,
  un opérateur télécom, un grand service public ou organisme français (CAF, France Travail, Assurance maladie,
  impôts, OPCO, Éducation nationale…) ou une grande enseigne française, MÊME SANS CHIFFRE (ses comptes, ceux de
  sa famille ou de son entreprise peuvent être touchés, risque d'hameçonnage ciblé), faille critique activement
  exploitée dans un produit très répandu, panne mondiale majeure, avis officiel d'une grande agence de sécurité
  (ANSSI, CERT-FR, NSA, CISA, NCSC…) qui demande d'agir tout de suite sur une technologie que tout le monde
  utilise (chiffrement, TLS, VPN, Wi-Fi, Windows…) ou qui remet en cause leur sécurité (« passer au chiffrement
  post-quantique immédiatement »), décision officielle qui change ses examens.
  Une alerte a toujours un score de 0,8 au moins. Pas de quota : une semaine calme n'en a aucune, un jour chargé
  peut en compter plusieurs. Si l'événement remplit un des critères ci-dessus, c'est true ; si sa gravité ou sa
  réalité est douteuse, false. La source « Bonjour la fuite » recense les fuites de données françaises : « Fuite
  confirmée » y vaut confirmation par l'organisme ou la presse ; true pour une grande enseigne, une banque, un
  opérateur ou un service public connu de tous, false pour une petite boutique ou un petit site.
  La suite d'une information déjà en alerte (nouveau site, nouveau détail) garde l'étiquette de cette alerte. Un
  tutoriel, une mise à jour courante, une faille non exploitée, une revendication de pirates non confirmée, une
  petite structure locale : false ;
- "evenement" : une étiquette courte de l'information en minuscules avec tirets (« fuite-france-travail »,
  « fortios-cve-2026-24858 », « windows-server-2025-maj-novembre »), LA MÊME pour tous les articles qui
  racontent la même information (même sur des sites différents) ; "" si hors sujet. Un service en panne, coupé ou
  fermé par précaution : « panne- » puis le nom du service, rien d'autre (« panne-impots », « panne-france-titres »,
  « panne-ovhcloud ») ; s'il y en a plusieurs, le principal ;
- "notion" : la notion de cours que l'article illustre, en 1 à 4 mots, comme dans un cours de sa formation
  (« VLAN », « chiffrement TLS », « RGPD », « inflation », « photosynthèse ») ; "" si aucune.
Réponds seulement en JSON, un objet par article, tous les articles :
[{{"id": 12, "sujets": ["S1"], "score": 0.9, "titre": "...", "resume": "...", "alerte": true, "evenement": "...", "notion": "..."}}]"""

PROMPT_POINT = """Tu fais « L'essentiel » de la veille d'un élève ou d'un étudiant : les 3 à 7 informations des
dernières 24 heures qu'il doit vraiment connaître, en 30 secondes, d'un seul coup d'œil.
{formation}Sur l'entrée : les histoires du jour, une par ligne en JSON (id, source, titre, resume, alerte, notion,
sources = nombre de sites qui en parlent). Les articles qui racontent la même chose sont déjà regroupés.
{precedent}Choisis comme un rédacteur en chef exigeant, pas comme un fil d'actualité :
- PERTINENCE : ce qui compte pour LUI, d'après sa formation et son futur métier (les systèmes, réseaux et outils
  qu'il apprend ou administre), avant ce qui fait du bruit. Un produit de niche qu'il n'utilise pas ne passe
  que s'il est massivement exploité ou très repris ;
- VARIÉTÉ : pas plus de 3 points du même genre (fuites de données, failles, pannes, IA, réglementation…).
  Plusieurs failles ou fuites de moindre ampleur = UN seul point qui les regroupe (« Failles du jour : NFS
  Linux, WP Rocket »), cite alors tous leurs ids. Mais une fuite CONFIRMÉE chez une banque, un assureur, un
  opérateur ou un grand organisme français n'est jamais noyée dans un point groupé : elle a son propre point,
  en tête (« Fuite à la BRED »). S'il y a mieux ailleurs (réseau, système, cloud, métier,
  examens, droit du numérique), fais-lui de la place ;
- FIABILITÉ : une rumeur, une affirmation non vérifiée, une annonce sans preuve n'est PAS un point
  (« confirme » : false si tu en gardes une malgré tout, elle sera retirée) ;
- À LA MESURE DU JOUR : un jour chargé (plusieurs alertes, fuites, failles ou pannes) mérite 5 à 7 points, un jour
  calme 2 ou 3. Une histoire en alerte a toujours sa place, seule ou regroupée avec celles du même genre. Pas de
  point faible pour remplir ; jamais deux points sur la même histoire ;
Écris :
- "en_bref" : UNE phrase de 20 mots au plus, le fait le plus important de la journée et pourquoi il compte
  (pas deux faits collés par un point-virgule) ; « Journée calme : … » seulement
  si aucune histoire de l'entrée n'est en alerte et qu'il n'y a rien de marquant ;
- "points" : de 2 à 7 points, du plus important au moins important :
  - "titre" : 2 à 5 mots qui disent de quoi il s'agit (« Fuite France Travail », « Faille FortiOS ») ;
  - "texte" : 25 mots au plus, en français, style dépêche : le fait, qui est touché, l'ampleur, et en quoi ça
    le concerne ; pas d'introduction, pas de « cet article » ;
  - "urgent" : true SEULEMENT si l'info doit être connue ou traitée aujourd'hui (faille critique activement
    exploitée dans un produit très répandu, fuite massive ou fuite confirmée chez une banque, un assureur, un
    opérateur ou un grand organisme français qui touche peut-être ses comptes, surtout si plusieurs sites en
    parlent, panne majeure en cours, avis officiel d'une grande agence de sécurité (ANSSI, NSA, CISA…) qui
    demande d'agir tout de suite sur le chiffrement, TLS, les VPN ou un produit que tout le monde utilise ; une
    « suite » reste urgente si l'histoire l'est). 1 point urgent au plus, 2 les jours exceptionnels ; la plupart des jours :
    aucun ;
  - "explication" : UNE phrase de 15 mots au plus qui explique simplement le sujet à quelqu'un qui n'en a
    jamais entendu parler : ce qu'est la chose (produit, technique, service, entreprise) et ce qui lui arrive,
    sans sigle laissé sans explication (« ASA et FTD sont les pare-feu Cisco ; un trou y ouvre le VPN sans mot
    de passe », « NemesIIS est un ver qui infecte les serveurs web Windows (IIS) ») ; pas de conseil ni
    d'action à faire, pas une copie du texte ;
  - "suite" : true si c'est la suite d'un point de l'essentiel précédent (du nouveau sur la même histoire) ;
    une suite sans fait nouveau n'a pas sa place ;
  - "confirme" : false pour une information non vérifiée, sinon true ;
  - "ids" : les histoires dont vient le point (au moins une, uniquement celles de l'entrée) ;
- "a_retenir" : la meilleure occasion de réviser : une info qui illustre une notion de cours de sa formation
  (de préférence une notion technique de son programme), {{"notion": "1 à 4 mots", "texte": "20 mots au plus :
  le lien entre l'info et la notion, pour réviser"}} ; sinon null.
Réponds seulement en JSON :
{{"en_bref": "...", "points": [{{"titre": "...", "texte": "...", "urgent": false, "explication": "...", "suite": false,
  "confirme": true, "ids": [12, 15]}}], "a_retenir": {{"notion": "...", "texte": "..."}}}}"""


def formation_texte() -> str:
    """La formation suivie cette année (page Matières), pour que l'IA juge l'importance ; rien si non renseignée."""
    try:
        noms = db.formations_actuelles()
    except Exception as e:   # base d'avant les formations, panne : l'IA se fie aux sujets suivis
        log(f"formation illisible : {e}")
        noms = []
    if not noms:
        return ""
    return f"Sa formation : {' ; '.join(noms[:3])}.\n"


def log(msg: str):
    journal.ecrire("actualites", msg)   # le compte est ajouté tout seul (journal.py)


def _origine() -> bool:
    """Le fil de l'admin d'origine (ou le travail interne) : ses clés d'avant les comptes restent les mêmes."""
    return db.compte_actuel() in (None, 1)


def cle(nom: str) -> str:
    """Clé d'état propre au compte en cours (réglages, point du jour, heures de lecture…)."""
    return nom if _origine() else f"{nom}:{int(db.compte_actuel())}"


def destinataire() -> int | None:
    """À qui vont les notifications du fil en cours : ce compte, ou les admins (None) pour l'admin d'origine,
    comme les autres notifications du worker (ses appareils d'avant les comptes compris)."""
    return None if _origine() else db.compte_actuel()


def _cle_notif(base: str) -> str:
    return base if _origine() else f"{base}@{int(db.compte_actuel())}"[:400]


def notifier(base: str, titre: str, corps: str, url: str, statut: str = "attente") -> bool:
    """Dans la file du compte du fil, avec une clé à lui : la même alerte sonne chez chacun, une fois.
    statut « ignore » : notée sans sonner (la suite d'une histoire déjà annoncée)."""
    cle_n = _cle_notif(base)
    with db.pour_compte(destinataire()):
        if statut != "attente":
            return db.notifier(cle_n, titre, corps, url, statut=statut)
        return db.notifier(cle_n, titre, corps, url)


def reglages() -> dict:
    try:
        return {**DEFAUT, **json.loads(db.etat_valeur(cle("actualites")) or "{}")}
    except ValueError:
        return dict(DEFAUT)


def enregistrer_reglages(r: dict):
    db.etat_ecrire(cle("actualites"), json.dumps({k: r[k] for k in DEFAUT if k in r}))


def descriptions_neutres():
    """Une fois : les descriptions de départ qui citaient le BTS SIO, si elles sont intactes, deviennent neutres."""
    if db.etat_valeur("actualites_neutre"):
        return
    db.etat_ecrire("actualites_neutre", "1")
    nouvelles = {nom: d for nom, d, _ in SUJETS_DEFAUT}
    for s in db.sujets(comptes=False):
        if DESCRIPTIONS_BTS.get(s["nom"]) == s["description"]:
            db.sujet_maj(s["id"], description=nouvelles[s["nom"]])


def passer_en_sisr():
    """Une seule fois : les anciens sujets de départ, s'ils sont intacts, laissent place à ceux de l'option SISR."""
    if db.etat_valeur("actualites_sisr"):
        return
    db.etat_ecrire("actualites_sisr", "1")
    remplaces = [s for s in db.sujets(comptes=False) if ANCIENS_DEFAUT.get(s["nom"]) == s["description"]]
    if not remplaces:
        return
    for s in remplaces:
        db.sujet_supprimer(s["id"])
    for nom, description, mots in SUJETS_DEFAUT:
        db.sujet_ajouter(nom, description, mots)   # ignoré s'il existe déjà
    db.articles_retrier()
    log(f"sujets de départ passés en option SISR ({', '.join(s['nom'] for s in remplaces)} remplacés)")


def _hote(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.") if url.startswith("http") else ""


def ajouter_nouveaux_flux():
    """Flux ajoutés à la sélection de départ après coup : proposés une fois aux installations existantes
    (un site que tu suis déjà, même sous une autre adresse, n'est pas ajouté deux fois)."""
    par_titre = {t: (u, c, site) for u, t, c, site in FLUX_DEFAUT}
    for cle, titres in FLUX_AJOUTES.items():
        if db.etat_valeur(cle):
            continue
        db.etat_ecrire(cle, "1")
        flux = db.flux_liste(comptes=False)
        deja = {_hote(f["url"]) for f in flux} | {_hote(f["site"] or "") for f in flux}
        ajoutes = []
        for t in titres:
            u, c, site = par_titre[t]
            if _hote(u) and _hote(u) in deja - {"feeds.feedburner.com"}:
                continue
            db.flux_ajouter(u, t, site, categorie=c)
            ajoutes.append(t)
        if ajoutes:
            log(f"flux ajoutés : {', '.join(ajoutes)}")
    ranger_par_categories()


def categorie_connue(url: str, site: str = "") -> str:
    """La catégorie de départ d'un site connu (même adresse de flux ou même site), sinon ""."""
    for u, _, c, s in FLUX_DEFAUT:
        if url == u or (_hote(url) and _hote(url) in {_hote(u), _hote(s)} - {"feeds.feedburner.com"}) \
                or (_hote(site) and _hote(site) in {_hote(u), _hote(s)} - {"feeds.feedburner.com"}):
            return c
    return ""


def ranger_par_categories():
    """Une fois : les sources déjà suivies prennent la catégorie de départ de leur site (Sécurité, IT…)."""
    if db.etat_valeur(cle("actualites_categories")):
        return
    db.etat_ecrire(cle("actualites_categories"), "1")
    for f in db.flux_liste(comptes=False):
        if not f["sujet_id"] and not f["categorie"] and (c := categorie_connue(f["url"], f["site"] or "")):
            db.flux_maj(f["id"], categorie=c)


def resumes_condenses():
    """Une fois : les articles de la semaine sont relus pour avoir le résumé condensé (sans renotifier)."""
    if not db.etat_valeur("actualites_resumes"):
        db.etat_ecrire("actualites_resumes", "1")
        db.articles_retrier()


# --- Fil par défaut : celui que reçoit tout compte qui n'a rien changé -------------------------

def _depart() -> dict:
    return {"sujets": [{"nom": n, "description": d, "mots_cles": list(m), "notifier": True, "recherche": False}
                       for n, d, m in SUJETS_DEFAUT],
            "flux": [{"url": u, "titre": t, "site": site, "notifier": False, "categorie": c} for u, t, c, site in FLUX_DEFAUT]}


def _empreinte_depart() -> str:
    """Change quand la sélection de départ change : les comptes qui la suivent reçoivent les nouvelles sources."""
    return hashlib.sha1(json.dumps([FLUX_DEFAUT, SUJETS_DEFAUT], ensure_ascii=False).encode(), usedforsecurity=False).hexdigest()[:8]


def profil_defaut() -> dict:
    """{version, depart (sélection de départ ?), le, sujets: [...], flux: [...]} : le fil des comptes non personnalisés."""
    try:
        p = json.loads(db.etat_valeur("actualites_defaut") or "null")
    except ValueError:
        p = None
    if not isinstance(p, dict) or p.get("depart") or not isinstance(p.get("sujets"), list):
        return {**_depart(), "version": f"{(p or {}).get('version') or 'depart'}:{_empreinte_depart()}", "depart": True,
                "le": (p or {}).get("le")}
    return p


def profil_du_fil() -> dict:
    """Le fil du compte en cours, tel qu'on le copierait (les recherches Google sont une case du sujet)."""
    sujets, flux = db.sujets(comptes=False), db.flux_liste(comptes=False)
    return {"sujets": [{"nom": s["nom"], "description": s["description"], "mots_cles": list(s["mots_cles"]),
                        "notifier": bool(s["notifier"]), "recherche": bool(s["recherche_id"])} for s in sujets],
            "flux": [{"url": f["url"], "titre": f["titre"], "site": f["site"], "notifier": bool(f["notifier"]),
                      "categorie": f.get("categorie") or ""} for f in flux if not f["sujet_id"]]}


def definir_defaut(depuis_mon_fil: bool = True) -> dict:
    """L'admin : son fil (ou la sélection de départ) devient celui de tous les comptes non personnalisés, au
    prochain tour du worker. Les alertes y sont activées sur chaque sujet : un nouveau compte est prévenu du grave."""
    version = f"{time.time():.3f}"
    if depuis_mon_fil:
        p = profil_du_fil()
        p["sujets"] = [{**x, "notifier": True} for x in p["sujets"]]
        p.update(version=version, depart=False, le=time.time())
    else:
        p = {"version": version, "depart": True, "le": time.time()}
    db.etat_ecrire("actualites_defaut", json.dumps(p, ensure_ascii=False))
    return profil_defaut()


def personnalise() -> bool:
    """Le compte en cours a-t-il changé son fil ? L'admin d'origine : toujours (son fil ne bouge jamais tout seul)."""
    return _origine() or db.etat_valeur(cle("actualites_perso")) == "1"


def marquer_personnalise():
    """Une source ou un sujet changé par le compte : son fil n'est plus remplacé par le fil par défaut."""
    if not _origine():
        db.etat_ecrire(cle("actualites_perso"), "1")


def _cle_fil(p: dict):
    return (sorted((x["nom"], x["description"], tuple(x["mots_cles"]), bool(x.get("recherche"))) for x in p["sujets"]),
            sorted(x["url"] for x in p["flux"]))


def appliquer_defaut() -> bool:
    """Met le fil du compte en cours sur le fil par défaut (sujets, flux, alertes). Ses articles des sources
    gardées restent (lus, favoris) ; ceux des sources retirées partent avec elles. Vrai si quelque chose a changé."""
    p = profil_defaut()
    sujets = {s["nom"]: s for s in db.sujets(comptes=False)}
    change = False
    for nom, s in sujets.items():
        if nom not in {x["nom"] for x in p["sujets"]}:
            db.sujet_supprimer(s["id"])
            change = True
    for x in p["sujets"]:
        s = sujets.get(x["nom"])
        if s is None:
            sujet_id = db.sujet_ajouter(x["nom"], x["description"], x["mots_cles"], x["notifier"])
            change = True
        else:
            sujet_id = s["id"]
            if (s["description"], list(s["mots_cles"]), bool(s["notifier"])) != (x["description"], x["mots_cles"], x["notifier"]):
                db.sujet_maj(sujet_id, description=x["description"], mots_cles=x["mots_cles"], notifier=x["notifier"])
                change = True
        s = next((y for y in db.sujets(comptes=False) if y["id"] == sujet_id), None)
        if s and x.get("recherche") and not s["recherche_id"]:
            ajouter_recherche(s)
        elif s and not x.get("recherche") and s["recherche_id"]:
            db.flux_supprimer(s["recherche_id"])
    voulus = {x["url"]: x for x in p["flux"]}
    adresses = {**_adresses_changees("actualites_adresses"), **_adresses_changees(cle("actualites_adresses"))}
    flux = db.flux_liste(comptes=False)
    miennes = {f["url"] for f in flux}
    for f in flux:
        if f["sujet_id"]:
            continue
        if f["url"] not in voulus:
            # La même source sous une autre adresse (flux réparé, podcast retrouvé) : elle suit, avec ses favoris
            autre = next((u for u in voulus if u not in miennes and (adresses.get(f["url"]) == u or adresses.get(u) == f["url"])), None)
            if autre is None:
                db.flux_supprimer(f["id"])
                continue
            db.flux_maj(f["id"], url=autre, etag=None, modifie=None)
            f = {**f, "url": autre}
        x = voulus.pop(f["url"])
        if bool(f["notifier"]) != x["notifier"]:
            db.flux_maj(f["id"], notifier=not f["notifier"])
        if f["categorie"] != x.get("categorie", ""):
            db.flux_maj(f["id"], categorie=x.get("categorie", ""))
    for x in voulus.values():   # nouveaux : leur premier relevé ne sonne pas (articles déjà en ligne)
        db.flux_ajouter(x["url"], x["titre"], x["site"], notifier=x["notifier"], categorie=x.get("categorie", ""))
    synchroniser_recherches(db.sujets(comptes=False))   # mots-clés changés : sans relevé à lui, personne d'autre ne le fait
    if change:
        db.articles_retrier()
    db.etat_ecrire(cle("actualites_defaut_vu"), p["version"])
    return change


def comptes_suivant_defaut() -> tuple[list[dict], list[dict]]:
    """(comptes qui suivent le fil par défaut, comptes qui l'ont personnalisé), hors admin d'origine."""
    suivent, perso = [], []
    for compte_id in db.comptes_actualites():
        if compte_id == 1:
            continue
        k = db.compte(compte_id)
        (perso if db.etat_valeur(f"actualites_perso:{compte_id}") == "1" else suivent).append(
            {"id": compte_id, "nom": k["nom"] or k["identifiant"]})
    return suivent, perso


def suivre_defaut():
    """Le compte revient au fil par défaut (bouton de la page Sources) : tout de suite, puis à chaque changement."""
    if not _origine():
        db.etat_ecrire(cle("actualites_perso"), "")
        appliquer_defaut()


def initialiser():
    """Au démarrage de chaque compte puis à chaque tour : un compte qui n'a rien changé suit le fil par défaut.
    Les mises à jour de la sélection d'avant ne concernent que l'installation d'origine (admin)."""
    if not _origine():
        if personnalise():
            return
        vu = db.etat_valeur(cle("actualites_defaut_vu"))
        if (not vu and (db.sujets(comptes=False) or db.flux_liste(comptes=False))
                and _cle_fil(profil_du_fil()) != _cle_fil(_depart())):
            marquer_personnalise()   # fil d'avant le fil par défaut, déjà changé par lui : on n'y touche pas
            return
        if vu != profil_defaut()["version"]:
            appliquer_defaut()
            log("fil mis sur le fil par défaut")
        return
    if db.etat_valeur("actualites_init"):
        passer_en_sisr()
        descriptions_neutres()
        ajouter_nouveaux_flux()
        resumes_condenses()
        return
    db.etat_ecrire("actualites_sisr", "1")
    db.etat_ecrire("actualites_neutre", "1")
    db.etat_ecrire("actualites_resumes", "1")
    for k in FLUX_AJOUTES:
        db.etat_ecrire(k, "1")
    db.etat_ecrire("actualites_init", "1")
    for nom, description, mots in SUJETS_DEFAUT:
        db.sujet_ajouter(nom, description, mots)
    db.etat_ecrire(cle("actualites_categories"), "1")
    for url, titre, categorie, site in FLUX_DEFAUT:
        db.flux_ajouter(url, titre, site, categorie=categorie)
    log(f"sélection de départ : {len(FLUX_DEFAUT)} flux, {len(SUJETS_DEFAUT)} sujets")


# --- Texte et liens -------------------------------------------------------------

TEXTE_BRUT_MAX = 20_000   # on n'en garde que quelques lignes


def texte_simple(brut: str | None, longueur: int = 400) -> str:
    """HTML d'un flux → texte court (balises retirées, entités décodées)."""
    # Balise jamais refermée : coupée jusqu'au bout, et texte borné (sinon la recherche repart de chaque « < » : très lent)
    t = re.sub(r"<(script|style)\b.*?(?:</\1>|\Z)", " ", brut or "", flags=re.S | re.I)[:TEXTE_BRUT_MAX]
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= longueur else t[:longueur].rsplit(" ", 1)[0] + "…"


def lien_sur(url: str | None) -> str:
    """Seulement http(s) : jamais un « javascript: » venu d'un flux, ni une adresse mal formée (« http://[… »)."""
    url = (url or "").strip()
    try:
        return url if urlsplit(url).scheme in ("http", "https") else ""
    except ValueError:
        return ""


def cle_article(lien: str, titre: str, flux_id: int) -> str:
    """Le lien sans traceurs ni ancre (le même article relayé par deux flux = une seule clé)."""
    if lien:
        u = urlsplit(lien)
        requete = urlencode([(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                             if not k.lower().startswith(("utm_", "xtor", "at_", "fbclid", "gclid"))])
        return urlunsplit(("", (u.hostname or "").removeprefix("www."), u.path.rstrip("/"), requete, ""))[2:]
    return "sans-lien:" + hashlib.sha256(f"{flux_id}:{titre}".encode()).hexdigest()[:32]


def _sans_accents(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def correspond(mots_cles: list[str], texte: str) -> bool:
    """Un mot-clé présent comme mot entier (début de mot : « faille » trouve « failles »), sans accents ni casse."""
    t = _sans_accents(texte)
    return any(re.search(r"(?<![a-z0-9])" + re.escape(_sans_accents(m.strip())), t) for m in mots_cles if m.strip())


def par_mots_cles(sujets: list[dict], article: dict) -> list[int]:
    texte = f"{article['titre']} {article.get('extrait') or ''}"
    return [s["id"] for s in sujets if correspond(s["mots_cles"] or [s["nom"]], texte)]


def recherche_google(sujet: dict) -> str:
    """Flux Google Actualités d'un sujet : ses mots-clés (ou son nom), en français, la dernière semaine."""
    mots = sujet["mots_cles"][:6] or [sujet["nom"]]
    q = " OR ".join(f'"{m}"' if " " in m else m for m in mots) + " when:7d"
    return f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=fr&gl=FR&ceid=FR:fr"


# --- Relevé des flux --------------------------------------------------------------

FLUX_MAX = 20 * 1024 * 1024   # octets d'un flux au plus (un podcast de plusieurs années pèse quelques Mo)


class FluxIllisible(Exception):
    pass


class AdresseLocale(httpx.RequestError):
    """Flux qui mène au réseau local (la VM, ses services Docker, le routeur…) : jamais relevé."""


def _seulement_internet(request: httpx.Request):
    # Vérifié à chaque requête, redirections comprises : un flux public ne peut pas renvoyer vers le réseau local
    if not _hote_public(str(request.url)):
        raise AdresseLocale("adresse du réseau local refusée : seulement des sites sur Internet", request=request)


def _client() -> httpx.Client:
    return httpx.Client(timeout=20, follow_redirects=True, event_hooks={"request": [_seulement_internet]},
                        transport=reseau.transport(),
                        headers={"User-Agent": UA, "Accept":
                        "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.8, */*;q=0.5"})


def _telecharger(c: httpx.Client, url: str, headers: dict | None = None) -> httpx.Response:
    """GET dont la réponse est bornée : un flux sans fin ne remplit pas la mémoire du site ou du worker."""
    with c.stream("GET", url, headers=headers) as r:
        donnees = bytearray()
        for morceau in r.iter_bytes():
            donnees += morceau
            if len(donnees) > FLUX_MAX:
                raise FluxIllisible(f"réponse trop lourde (plus de {FLUX_MAX // 1024 ** 2} Mo)")
        r._content = bytes(donnees)
    return r


# Adresse que httpx, urlsplit ou la recherche du nom de domaine refusent (« http://a..b », « http://[x », port « abc »)
ADRESSE_INVALIDE = (httpx.InvalidURL, ValueError)


def _injoignable(e: Exception) -> str:
    if isinstance(e, ADRESSE_INVALIDE):
        return "adresse invalide"
    return str(e) if isinstance(e, AdresseLocale) else f"site injoignable ({e.__class__.__name__})"


def _date(entree) -> dt.datetime:
    t = entree.get("published_parsed") or entree.get("updated_parsed")
    maintenant = dt.datetime.now(dt.timezone.utc)
    if not t:
        return maintenant
    try:
        return min(dt.datetime(*t[:6], tzinfo=dt.timezone.utc), maintenant)  # date future (fuseau mal donné)
    except (ValueError, TypeError):
        return maintenant


IMG = re.compile(r"<img\b[^<>]*?\bsrc=[\"']([^\"']+)", re.I)


def image_article(e, lien: str = "") -> str:
    """L'illustration d'un article : media:thumbnail / media:content, pièce jointe image, ou 1re <img> du texte."""
    candidats = []
    for m in list(e.get("media_thumbnail") or []) + list(e.get("media_content") or []):
        genre = (m.get("type") or "").lower()
        if m.get("medium") in (None, "", "image") and not genre.startswith(("video", "audio")):
            candidats.append(m.get("url"))
    for l in e.get("links") or []:
        if l.get("rel") == "enclosure" and (l.get("type") or "").lower().startswith("image/"):
            candidats.append(l.get("href"))
    for brut in [e.get("summary") or ""] + [c.get("value", "") for c in (e.get("content") or [])]:
        candidats += IMG.findall(brut)
    for c in candidats:
        try:
            url = lien_sur(urljoin(lien, html.unescape(c or "").strip())) if c else ""
        except ValueError:   # adresse mal formée : l'image suivante, s'il y en a une
            continue
        # pas les pixels espions ni les émojis : un nom de fichier qui ressemble à une vraie image
        if url and len(url) <= 1000 and not re.search(r"(pixel|tracking|feedburner|emoji|gravatar|1x1)", url, re.I):
            return url
    return ""


def duree(texte) -> int | None:
    """itunes:duration (« 3600 », « 59:07 », « 1:02:03 ») → secondes."""
    try:
        parts = [int(float(x)) for x in str(texte or "").strip().split(":")]
    except ValueError:
        return None
    if not parts or len(parts) > 3:
        return None
    total = 0
    for x in parts:
        total = total * 60 + x
    return total if 0 < total < 24 * 3600 else None


def media_article(e, lien: str = "") -> dict:
    """Épisode de podcast (pièce jointe audio : écoutable sur la page) ou vidéo YouTube."""
    for l in e.get("links") or []:
        if l.get("rel") == "enclosure" and (l.get("type") or "").lower().startswith("audio/") and lien_sur(l.get("href")):
            return {"media": "audio", "media_url": lien_sur(l.get("href"))[:1000],
                    "duree": duree(e.get("itunes_duration"))}
    hote = (urlsplit(lien).hostname or "").removeprefix("www.").removeprefix("m.")
    if e.get("yt_videoid") or hote in ("youtube.com", "youtu.be"):
        return {"media": "video", "media_url": "", "duree": None}
    return {"media": "", "media_url": "", "duree": None}


LIGNE = re.compile(r"<li>([^<]*)</li>", re.I)


def lire_flux(contenu: bytes, flux_id: int = 0) -> tuple[dict, list[dict]]:
    """Contenu d'un flux → (infos du flux, articles prêts pour la base)."""
    # Jamais les octets seuls : feedparser les prendrait d'abord pour un nom de fichier du serveur et l'ouvrirait
    f = feedparser.parse(io.BytesIO(contenu))
    if not f.entries and (f.bozo or not f.feed.get("title")):
        raise FluxIllisible("ce n'est pas un flux RSS ou Atom")
    items, vus = [], set()
    for e in f.entries:
        titre = texte_simple(e.get("title"), 300)
        lien = lien_sur(e.get("link"))
        if not titre and not lien:
            continue
        resume = e.get("summary") or ""
        if not resume and e.get("content"):
            resume = e.content[0].get("value", "")
        item = {"cle": cle_article(lien, titre, flux_id), "lien": lien, "titre": titre or lien,
                "extrait": texte_simple(resume), "publie_le": _date(e), "image": image_article(e, lien),
                **media_article(e, lien)}
        if fuites.est(lien):   # une ancre par fuite sur la même page, titre réduit au nom de l'organisme
            item = fuites.article(item, [d for x in LIGNE.findall(resume) if (d := texte_simple(x, 80))]) or item
        if item["cle"] in vus:
            continue
        vus.add(item["cle"])
        items.append(item)
    infos = {"titre": texte_simple(f.feed.get("title"), 120), "site": lien_sur(f.feed.get("link"))}
    return infos, items


ALTERNATE = re.compile(r"<link\b[^<>]*>", re.I)


YOUTUBE_FLUX = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
CHAINE = re.compile(r'(?:"channelId"|"externalId"|"browseId")\s*:\s*"(UC[\w-]{22})"|youtube\.com/channel/(UC[\w-]{22})')
YOUTUBE_COOKIES = {"Cookie": "SOCS=CAI; CONSENT=YES+"}   # sans la page « Avant d'accéder à YouTube » (Europe)


def _est_youtube(url: str) -> bool:
    return (urlsplit(url).hostname or "").removeprefix("www.").removeprefix("m.") in ("youtube.com", "youtu.be")


def _chaine_youtube(page: str) -> str | None:
    m = CHAINE.search(page)
    return (m.group(1) or m.group(2)) if m else None


def flux_youtube(entree: str, c: httpx.Client) -> str:
    """Une chaîne YouTube (lien de la chaîne, @pseudo, ou son nom) → l'adresse du flux de ses vidéos."""
    entree = entree.strip()
    if m := re.search(r"youtube\.com/channel/(UC[\w-]{22})", entree):
        return YOUTUBE_FLUX.format(m.group(1))
    if entree.startswith("@"):
        page = f"https://www.youtube.com/{entree}"
    elif _est_youtube(entree if "://" in entree else "https://" + entree):
        u = urlsplit(entree if "://" in entree else "https://" + entree)
        page = urlunsplit(("https", "www.youtube.com", u.path, u.query, ""))
    else:   # un nom : la première chaîne trouvée par la recherche YouTube (filtre « Chaînes »)
        page = "https://www.youtube.com/results?" + urlencode({"search_query": entree, "sp": "EgIQAg=="})
    r = c.get(page, headers=YOUTUBE_COOKIES)
    r.raise_for_status()
    chaine = _chaine_youtube(r.text)
    if not chaine:
        raise FluxIllisible("chaîne YouTube introuvable : colle le lien de la chaîne (youtube.com/@…)")
    return YOUTUBE_FLUX.format(chaine)


def flux_podcast(entree: str, c: httpx.Client) -> str:
    """Un podcast (lien Apple Podcasts ou son nom) → l'adresse de son flux RSS, par l'annuaire d'Apple."""
    if m := re.search(r"podcasts\.apple\.com/.*?id(\d+)", entree):
        r = c.get("https://itunes.apple.com/lookup", params={"id": m.group(1), "entity": "podcast"})
    else:
        r = c.get("https://itunes.apple.com/search", params={"term": entree.strip(), "media": "podcast", "country": "fr",
                                                            "limit": 5})
    r.raise_for_status()
    try:
        resultats = r.json().get("results") or []
    except ValueError:
        resultats = []
    if not m:   # recherche par nom : le plus ressemblant d'abord (tous les mots du nom), sinon le premier
        voulu = _sans_accents(re.sub(r"[^\w ]", " ", entree)).split()
        resultats.sort(key=lambda x: not all(v in _sans_accents(x.get("collectionName") or "") for v in voulu))
    for x in resultats:
        if lien_sur(x.get("feedUrl")):
            return x["feedUrl"]
    raise FluxIllisible("podcast introuvable dans l'annuaire Apple Podcasts : colle l'adresse de son flux RSS")


def _source_speciale(url: str) -> tuple[str, str] | None:
    """« podcast:Nom », « youtube:Nom », un lien Apple Podcasts ou une chaîne YouTube → (genre, ce qu'on cherche)."""
    if m := re.match(r"(podcast|youtube)\s*:\s*(.+)", url, re.I):
        return m.group(1).lower(), m.group(2)
    if re.search(r"podcasts\.apple\.com/", url):
        return "podcast", url
    if _est_youtube(url if "://" in url else "https://" + url) and "/feeds/videos.xml" not in url and "watch?" not in url:
        return "youtube", url
    if url.startswith("@") and " " not in url:
        return "youtube", url
    return None


def resoudre(url: str, c: httpx.Client) -> str:
    """Adresse d'un flux telle quelle, ou celle d'un podcast / d'une chaîne YouTube retrouvée."""
    special = _source_speciale(url.strip())
    if not special:
        return url
    genre, quoi = special
    return flux_podcast(quoi, c) if genre == "podcast" else flux_youtube(quoi, c)


def decouvrir(url: str, client: httpx.Client | None = None) -> tuple[str, dict, list[dict]]:
    """Adresse d'un flux, d'un site qui en annonce un (<link rel="alternate">), d'une chaîne YouTube, d'un podcast
    (lien Apple Podcasts ou « podcast:Nom ») → (url du flux, infos, articles)."""
    url = url.strip()
    c = client or _client()
    try:
        try:
            url = resoudre(url, c)
        except httpx.HTTPStatusError as e:
            raise FluxIllisible(f"le site répond {e.response.status_code}") from e
        except (httpx.HTTPError, *ADRESSE_INVALIDE) as e:
            raise FluxIllisible(_injoignable(e)) from e
        if not re.match(r"https?://", url, re.I):
            url = "https://" + url
        if not lien_sur(url):
            raise FluxIllisible("adresse invalide")
        r = _telecharger(c, url, YOUTUBE_COOKIES if _est_youtube(url) else None)
        r.raise_for_status()
        try:
            infos, items = lire_flux(r.content)
            return str(r.url), infos, items
        except FluxIllisible:
            pass
        for balise in ALTERNATE.findall(r.text[:300_000]):
            if re.search(r"rel=[\"']?alternate", balise, re.I) and re.search(r"(rss|atom)\+xml", balise, re.I):
                href = re.search(r"href=[\"']([^\"']+)", balise, re.I)
                if href:
                    lien = urljoin(str(r.url), html.unescape(href.group(1)))
                    r2 = _telecharger(c, lien)
                    r2.raise_for_status()
                    infos, items = lire_flux(r2.content)
                    return str(r2.url), infos, items
        if _est_youtube(str(r.url)) and (chaine := _chaine_youtube(r.text)):   # page d'une vidéo : sa chaîne
            r2 = _telecharger(c, YOUTUBE_FLUX.format(chaine))
            r2.raise_for_status()
            infos, items = lire_flux(r2.content)
            return str(r2.url), infos, items
        raise FluxIllisible("aucun flux RSS trouvé sur cette page : colle l'adresse du flux lui-même")
    except httpx.HTTPStatusError as e:
        raise FluxIllisible(f"le site répond {e.response.status_code}") from e
    except (httpx.HTTPError, *ADRESSE_INVALIDE) as e:
        raise FluxIllisible(_injoignable(e)) from e
    finally:
        if client is None:
            c.close()


def relever_un(flux: dict, sujets: list[dict], client: httpx.Client) -> int:
    """Nouveaux articles d'un flux ; une erreur est notée sur le flux (page Sources), jamais levée."""
    entetes = {}
    if flux["etag"]:
        entetes["If-None-Match"] = flux["etag"]
    if flux["modifie"]:
        entetes["If-Modified-Since"] = flux["modifie"]
    maintenant = dt.datetime.now(dt.timezone.utc)
    try:
        if _source_speciale(flux["url"]):   # « podcast:Nom », « youtube:Nom » : l'adresse du flux est retrouvée une fois
            adresse = resoudre(flux["url"], client)
            flux = {**flux, "url": adresse}
            if not _changer_adresse(flux["id"], adresse):
                raise FluxIllisible("ce flux est déjà dans ta liste")
        r = _telecharger(client, flux["url"], entetes)
        if r.status_code == 304:
            db.flux_maj(flux["id"], releve_le=maintenant, erreur=None, echecs=0)
            return 0
        r.raise_for_status()
        infos, items = lire_flux(r.content, flux["id"])
    except (httpx.HTTPError, FluxIllisible, *ADRESSE_INVALIDE) as e:
        message = (f"le site répond {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError)
                   else str(e) if isinstance(e, FluxIllisible) else _injoignable(e))
        reparation = _reparer(flux, e, client)
        if reparation is None:
            db.flux_maj(flux["id"], releve_le=maintenant, erreur=message, echecs=flux["echecs"] + 1)
            return 0
        r, infos, items = reparation
    premier = flux["releve_le"] is None
    if fuites.est(flux["url"]) and not premier:
        fuites.dater_arrivee(items)
    for i in items:
        i["sujets"] = par_mots_cles(sujets, i)
        if not sujets:
            i["tri"] = "mots_cles"   # rien à trier : l'IA n'est pas appelée
    # Premier relevé : les articles déjà en ligne sont rangés sans notification
    n = db.articles_ajouter(flux["id"], items, annonce=premier)
    db.flux_maj(flux["id"], releve_le=maintenant, erreur=None, echecs=0,
                etag=r.headers.get("etag"), modifie=r.headers.get("last-modified"),
                **({"titre": infos["titre"]} if infos["titre"] and not flux["titre"] else {}),
                **({"site": infos["site"]} if infos["site"] and not flux["site"] else {}))
    return n


def _changer_adresse(flux_id: int, adresse: str) -> bool:
    """Nouvelle adresse d'un flux (retrouvée ou réparée) ; faux si tu suis déjà cette adresse dans un autre flux."""
    flux = db.flux_liste(comptes=False)
    if any(f["url"] == adresse and f["id"] != flux_id for f in flux):
        return False
    db.flux_maj(flux_id, url=adresse, etag=None, modifie=None)
    if ancienne := next((f["url"] for f in flux if f["id"] == flux_id), None):
        with _adresses_verrou:   # plusieurs flux relevés en même temps
            connues = _adresses_changees(cle("actualites_adresses"))
            db.etat_ecrire(cle("actualites_adresses"), json.dumps(
                {**{k: adresse if v == ancienne else v for k, v in connues.items()}, ancienne: adresse}))
    return True


_adresses_verrou = threading.Lock()


def _adresses_changees(cle_etat: str) -> dict[str, str]:
    """{ancienne adresse: nouvelle} des flux réparés ou retrouvés : le fil par défaut reconnaît la même source."""
    try:
        d = json.loads(db.etat_valeur(cle_etat) or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _reparer(flux: dict, erreur: Exception, client: httpx.Client):
    """Flux disparu (404, page qui n'est plus un flux) : son site annonce peut-être sa nouvelle adresse. Essayé au
    premier échec puis tous les 6 relevés (3 h), jamais pour une recherche Google ni un site injoignable.
    → (réponse, infos, articles) avec la nouvelle adresse déjà enregistrée, ou None."""
    if flux.get("sujet_id") or not flux.get("site") or flux["echecs"] % 6:
        return None
    if not (isinstance(erreur, FluxIllisible) or (isinstance(erreur, httpx.HTTPStatusError)
                                                  and erreur.response.status_code in (404, 410, 403))):
        return None
    try:
        adresse, infos, items = decouvrir(flux["site"], client)
    except FluxIllisible:
        return None
    if adresse == flux["url"] or not _changer_adresse(flux["id"], adresse):
        return None
    log(f"flux « {flux['titre'] or flux['url']} » réparé : {flux['url']} → {adresse}")
    for i in items:
        i["cle"] = cle_article(i["lien"], i["titre"], flux["id"])
    return httpx.Response(200, request=httpx.Request("GET", adresse)), infos, items


def _recherche_a_part(sujet: dict) -> str:
    """La même recherche, avec le nom du sujet après « # » (jamais envoyé à Google) : une adresse à lui dans la base,
    qui n'accepte pas deux flux à la même adresse."""
    return f"{recherche_google(sujet)}#{quote_plus(sujet['nom'])}"


def ajouter_recherche(sujet: dict):
    """Case « Google Actualités » d'un sujet : son flux de recherche (adresse simplifiée au relevé si elle est libre)."""
    db.flux_ajouter(_recherche_a_part(sujet), f"Google Actualités : {sujet['nom']}", "news.google.com", sujet_id=sujet["id"])


def synchroniser_recherches(sujets: list[dict]):
    """Un flux Google Actualités par sujet qui le demande (mots-clés changés = nouvelle adresse). Deux sujets aux
    mêmes mots-clés : le premier par ordre alphabétique garde l'adresse simple, les autres l'ont à part ; toujours le
    même choix, pour que les comptes qui suivent le fil de l'admin aient les mêmes adresses que lui."""
    flux = db.flux_liste(comptes=False)
    par_sujet = {f["sujet_id"]: f for f in flux if f["sujet_id"]}
    adresses, vues = {f["id"]: f["url"] for f in flux}, {f["url"] for f in flux if not f["sujet_id"]}
    voulues = {}
    for s in sorted(sujets, key=lambda s: s["nom"]):
        if f := par_sujet.get(s["id"]):
            url = recherche_google(s) if recherche_google(s) not in vues else _recherche_a_part(s)
            vues.add(url)
            voulues[f["id"]] = url
    for _ in range(2):   # une adresse encore prise par un autre sujet se libère au premier passage
        for flux_id, url in voulues.items():
            if adresses[flux_id] != url and url not in adresses.values():
                db.flux_maj(flux_id, url=url, etag=None, modifie=None)
                adresses[flux_id] = url


def relever() -> int:
    sujets = db.sujets(comptes=False)
    synchroniser_recherches(sujets)
    flux = db.flux_liste(comptes=False)
    if not flux:
        return 0
    with _client() as client, ThreadPoolExecutor(4, thread_name_prefix="rss") as ex:
        # Chaque fil garde le compte en cours : sinon il verrait (et comparerait) les flux de tous les comptes
        n = sum(ex.map(lambda f, ctx=contextvars.copy_context(): ctx.copy().run(relever_un, f, sujets, client), flux))
    db.articles_nettoyer()
    if n:
        log(f"{n} nouvel(s) article(s) sur {len(flux)} flux")
    return n


# --- Tri par l'IA --------------------------------------------------------------------

def _codes(sujets: list[dict]) -> dict[str, int]:
    return {f"S{i + 1}": s["id"] for i, s in enumerate(sujets)}


def prompt(sujets: list[dict], deja: list[str] | None = None) -> str:
    lignes = [f"{code} — {s['nom']} : {s['description'] or s['nom']}"
              + (f" (mots-clés : {', '.join(s['mots_cles'])})" if s["mots_cles"] else "")
              for code, s in zip(_codes(sujets), sujets)]
    connus = (f"\nÉtiquettes déjà données ces derniers jours (réutilise la même si c'est la même information) : "
              f"{', '.join(deja)}\n" if deja else "")
    return PROMPT.format(sujets="\n".join(lignes), deja=connus, formation=formation_texte())


def _etiquette(texte) -> str | None:
    e = re.sub(r"[^a-z0-9]+", "-", _sans_accents(str(texte or ""))).strip("-")[:80]
    return e or None


def lire_reponse(texte: str, ids: set[int], codes: dict[str, int]) -> dict[int, dict]:
    debut, fin = texte.find("["), texte.rfind("]")
    try:
        donnees = json.loads(texte[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        donnees = None
    if not isinstance(donnees, list):
        raise agent.ErreurAgent("réponse illisible (pas de liste JSON)")
    resultats = {}
    for d in donnees:
        if not isinstance(d, dict):
            continue
        try:
            i, score = int(d.get("id")), float(d.get("score") or 0)
        except (TypeError, ValueError):
            continue
        if i not in ids:
            continue
        sujets = [codes[c] for c in (d.get("sujets") or []) if isinstance(c, str) and c in codes]
        alerte = d.get("alerte") is True and bool(sujets) and score >= SEUIL_ALERTE
        hors_sujet = not sujets and score < 0.3
        notion = re.sub(r"\s+", " ", str(d.get("notion") or "")).strip(" .«»\"'")[:60]
        titre = re.sub(r"\s+", " ", str(d.get("titre") or "")).strip(" «»\"'")[:140]
        resultats[i] = {"id": i, "tri": "ia", "sujets": sujets, "score": max(0.0, min(score, 1.0)),
                        "titre_ia": None if hors_sujet else titre or None,
                        "pourquoi": str(d.get("resume") or d.get("pourquoi") or "").strip()[:220] or None,
                        "alerte": alerte, "evenement": None if hors_sujet else _etiquette(d.get("evenement")),
                        "notion": None if hors_sujet else notion or None}
    if not resultats:
        raise agent.ErreurAgent("réponse sans aucun article reconnu")
    return resultats


def _sans_ia(a: dict, sujets: list[dict], verdict: dict | None = None) -> dict:
    """Rangé par mots-clés. `verdict` : ce que l'IA a dit du même article chez un autre compte (compte sans
    forfait) : son résumé et son alerte, si l'article tombe dans un de ses sujets."""
    r = {"id": a["id"], "tri": "mots_cles", "sujets": par_mots_cles(sujets, a), "score": None, "pourquoi": None,
         "alerte": False, "evenement": None, "notion": None, "titre_ia": None}
    if verdict:
        r.update(pourquoi=verdict["pourquoi"], evenement=verdict["evenement"], notion=verdict["notion"],
                 titre_ia=verdict.get("titre_ia"),
                 alerte=bool(verdict["alerte"]) and bool(r["sujets"]))
    return r


def _trier_sans_forfait(a_ia: list[dict], sujets: list[dict], vieux_attente: float) -> int:
    """Compte sans forfait Claude : l'IA n'est pas appelée pour lui. Le verdict du même article chez un autre
    compte (l'admin le trie à chaque tour, avant lui) est repris ; sans verdict, l'article attend un peu, puis
    les mots-clés seuls."""
    verdicts = db.verdicts_ia([a["cle"] for a in a_ia], db.compte_actuel())
    faits = [_sans_ia(a, sujets, verdicts.get(a["cle"])) for a in a_ia
             if a["cle"] in verdicts or a["cree_le"].timestamp() < vieux_attente]
    db.articles_trier(faits)
    return len(faits)


def _reprendre_sans_ia(sujets: list[dict], claude_ok) -> int:
    """Claude revenu après une longue pause (limite du forfait), ou un lot dont la réponse était illisible : les
    articles récents rangés par mots-clés repassent au tri. Sans cela ils ne pouvaient plus jamais sonner ni entrer
    dans « L'essentiel ». Au plus une fois toutes les REPRISE_TOUTES, pour ne pas insister sur un lot qui échoue."""
    if not sujets or not reglages()["ia"] or local.reglages()["mode"] == "toujours" or not agent.forfait_autorise():
        return 0
    if time.time() - float(db.etat_valeur(cle("actualites_reprise")) or 0) < REPRISE_TOUTES or not claude_ok():
        return 0
    db.etat_ecrire(cle("actualites_reprise"), str(time.time()))
    n = db.articles_reprendre(REPRISE_HEURES)
    if n:
        log(f"{n} article(s) rangé(s) sans l'IA repassent au tri")
    return n


def _fuite_recensee(a: dict, verdict: dict, sujets: list[dict]) -> dict:
    """Une fuite de Bonjour la fuite est un fait établi : confirmée, elle compte toujours assez pour « L'essentiel »
    (les petites y sont regroupées, voir `histoires`) ; seulement revendiquée, elle ne sonne jamais."""
    if not fuites.est_article(a):
        return verdict
    if not fuites.confirmee(a):
        return {**verdict, "alerte": False}
    return {**verdict, "score": max(verdict["score"], POINT_SEUIL),
            "sujets": verdict["sujets"] or par_mots_cles(sujets, a)}


def trier(claude_ok) -> int:
    """Trie les articles en attente ; lève LimiteAtteinte/ClaudeIndisponible (le worker met Claude en pause)."""
    sujets = db.sujets(comptes=False)
    _reprendre_sans_ia(sujets, claude_ok)
    attente = db.articles_a_trier(LOT * 5)
    if not attente:
        return 0
    limite_fraicheur = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=FRAIS)
    vieux_attente = time.time() - SANS_IA_APRES
    ia_possible = bool(sujets) and reglages()["ia"] and local.reglages()["mode"] != "toujours"
    a_ia, sans = [], []
    for a in attente:
        if ia_possible and a["publie_le"] >= limite_fraicheur:
            a_ia.append(a)
        else:
            sans.append(_sans_ia(a, sujets))
    if sans:
        db.articles_trier(sans)
    if not a_ia:
        return len(sans)
    if not agent.forfait_autorise():
        return len(sans) + _trier_sans_forfait(a_ia, sujets, vieux_attente)
    if not claude_ok():
        # Claude en pause : on attend un peu, puis les mots-clés prennent le relais
        trop_vieux = [_sans_ia(a, sujets) for a in a_ia if a["cree_le"].timestamp() < vieux_attente]
        db.articles_trier(trop_vieux)
        return len(sans) + len(trop_vieux)
    codes = _codes(sujets)
    alertes = db.alertes_recentes()
    consigne = prompt(sujets, alertes + [e for e in db.evenements_recents() if e not in alertes])
    faits = len(sans)
    # Même article déjà trié avec exactement les mêmes sujets et la même formation (un autre compte qui suit la
    # même veille) : son verdict est repris tel quel, Claude n'est pas rappelé pour rien
    empreinte = hashlib.sha256(prompt(sujets).encode()).hexdigest()
    repris = {a["id"]: v for a in a_ia if (v := _verdict_repris(a, empreinte, codes))}
    if repris:
        db.articles_trier(list(repris.values()))
        faits += len(repris)
        a_ia = [a for a in a_ia if a["id"] not in repris]
    code_de = {i: c for c, i in codes.items()}
    try:   # faits officiels sur les CVE citées (cve.py) : la gravité ne repose plus sur l'avis de l'IA seule
        fiches = db.cve_infos(sorted({c for a in a_ia for c in cve.extraire(f"{a['titre']} {a['extrait']}")}))
    except Exception as e:
        log(f"fiches des failles illisibles : {e}")
        fiches = {}
    for debut in range(0, len(a_ia), LOT):
        lot = a_ia[debut:debut + LOT]
        entree = "\n".join(json.dumps({"id": a["id"], "source": a["source"], "titre": a["titre"],
                                       "extrait": a["extrait"][:300],
                                       **({"faits": f} if (f := cve.faits_texte(f"{a['titre']} {a['extrait']}", fiches)) else {})},
                                      ensure_ascii=False) for a in lot)
        ids = {a["id"] for a in lot}
        try:
            resultats, _ = agent.demander("actualites", consigne, Path(tempfile.gettempdir()), entree=entree,
                                          timeout=300, lire=lambda t: lire_reponse(t, ids, codes))
        except agent.ErreurAgent as e:
            log(f"tri par l'IA impossible pour {len(lot)} articles ({e}) : mots-clés")
            resultats = {}
        for a in lot:
            if a["id"] in resultats:
                resultats[a["id"]] = _fuite_recensee(a, resultats[a["id"]], sujets)
        db.articles_trier([resultats.get(a["id"]) or _sans_ia(a, sujets) for a in lot])
        for a in lot:
            if a["id"] in resultats:
                _retenir(empreinte, a["cle"], {**resultats[a["id"]], "sujets": [code_de[i] for i in resultats[a["id"]]["sujets"]]})
        faits += len(lot)
    return faits


# Verdicts récents de l'IA, par (empreinte de la consigne, article) : en mémoire du worker, 2 jours au plus
_VERDICTS: dict[tuple[str, str], tuple[float, dict]] = {}
VERDICTS_MAX, VERDICTS_DUREE = 5000, 2 * 86400


def _retenir(empreinte: str, cle_article: str, verdict: dict, maintenant: float | None = None):
    maintenant = maintenant or time.time()
    if len(_VERDICTS) >= VERDICTS_MAX:
        for k in [k for k, (le, _) in _VERDICTS.items() if maintenant - le > VERDICTS_DUREE] or list(_VERDICTS)[:VERDICTS_MAX // 5]:
            del _VERDICTS[k]
    _VERDICTS[(empreinte, cle_article)] = (maintenant, verdict)


def _verdict_repris(a: dict, empreinte: str, codes: dict[str, int], maintenant: float | None = None) -> dict | None:
    """Le verdict déjà donné pour cet article et cette consigne, avec les sujets de ce compte, ou None."""
    le, v = _VERDICTS.get((empreinte, a["cle"]), (0.0, None))
    if v is None or (maintenant or time.time()) - le > VERDICTS_DUREE:
        return None
    return {**v, "id": a["id"], "sujets": [codes[c] for c in v["sujets"] if c in codes]}


# --- « L'essentiel » : le point du jour -------------------------------------------------

def point() -> dict | None:
    """Le dernier point du jour : {le, ids, points: [{texte, ids}], modele} (points vide : rien à montrer)."""
    try:
        p = json.loads(db.etat_valeur(cle("actualites_point")) or "null")
    except ValueError:
        return None
    return p if isinstance(p, dict) else None


# « Explication » qui n'en est pas une : un conseil (« Mettre à jour… ») au lieu de dire ce qu'est le sujet
EXPLICATION_CONSEIL = re.compile(r"^(mettre|installer|v[ée]rifier|appliquer|changer|consulter|r[ée]importer|"
                                 r"d[ée]sactiver|activer|rester|surveiller|penser|il faut|pensez|faites)\b", re.I)
URGENTS_MAX = 2
POINTS_MAX = 7            # points au plus, un jour chargé
# Une histoire reprise par autant de sites, que l'IA du point juge urgente, devient une alerte même si le tri
# article par article ne l'avait pas vue (fuite à la BRED : chaque article seul n'avait pas l'air « massif »)
SOURCES_URGENT = 3


def lire_point(texte: str, ids: set[int], groupes: dict[int, list[int]] | None = None,
               alertes: set[int] | None = None, sources: dict[int, int] | None = None) -> dict:
    """Le JSON de l'IA en points sûrs : ids de l'entrée seulement (une histoire citée = tous ses articles),
    rumeurs et doublons retirés, « ! » réservé à une alerte jugée urgente ou à une histoire reprise par
    SOURCES_URGENT sites (2 au plus), explications qui sont des conseils vidées. "escalade" : les articles de l'histoire la plus
    reprise d'un point urgent sans alerte, à passer en alerte (notification, pop-up)."""
    debut, fin = texte.find("{"), texte.rfind("}")
    try:
        d = json.loads(texte[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or not isinstance(d.get("points"), list):
        raise agent.ErreurAgent("point du jour illisible")
    groupes, sources = groupes or {}, sources or {}
    points, urgents, escalade = [], 0, []
    for p in d["points"][:POINTS_MAX + 3]:
        if not isinstance(p, dict) or not str(p.get("texte") or "").strip():
            continue
        cites, tetes = [], []
        for i in p.get("ids") or []:
            if str(i).isdigit() and int(i) in ids:
                tetes.append(int(i))
                cites += [j for j in groupes.get(int(i), [int(i)]) if j not in cites]
        if not cites or p.get("confirme") is False:   # une rumeur n'est pas « l'essentiel »
            continue
        titre = _ligne(p.get("titre"), 60)
        double = next((x for x in points if (titre and titre.casefold() == x["titre"].casefold())
                       or len(set(cites) & set(x["ids"])) * 2 >= min(len(cites), len(x["ids"]))), None)
        if double:   # la même histoire racontée deux fois : un seul point, avec toutes ses sources
            double["ids"] = list(dict.fromkeys(double["ids"] + cites))[:8]
            continue
        if len(points) >= POINTS_MAX:
            continue
        explication = _ligne(p.get("explication"), 140)
        if EXPLICATION_CONSEIL.search(explication) or explication.casefold() == _ligne(p["texte"], 240).casefold():
            explication = ""
        alerte = alertes is None or bool(alertes & set(cites))
        reprise = max(tetes, key=lambda t: sources.get(t, 1), default=None)
        tres_reprise = reprise is not None and sources.get(reprise, 1) >= SOURCES_URGENT
        urgent = p.get("urgent") is True and urgents < URGENTS_MAX and (alerte or tres_reprise)
        urgents += urgent
        if urgent and not alerte:
            escalade += [j for j in groupes.get(reprise, [reprise]) if j not in escalade]
        points.append({"texte": _ligne(p["texte"], 240), "ids": cites[:8], "titre": titre,
                       "explication": explication,
                       "suite": p.get("suite") is True, "urgent": urgent})
    if not points:
        raise agent.ErreurAgent("point du jour sans aucun point relié aux articles")
    r = d.get("a_retenir")
    a_retenir = None
    if isinstance(r, dict) and _ligne(r.get("notion"), 60) and _ligne(r.get("texte"), 200):
        a_retenir = {"notion": _ligne(r.get("notion"), 60).strip(" .«»"), "texte": _ligne(r.get("texte"), 200)}
    return {"points": points, "en_bref": _ligne(d.get("en_bref"), 200), "a_retenir": a_retenir,
            "escalade": escalade}


def _pannes_par_article(articles: list[dict]) -> dict[int, dict]:
    """{id d'article: incident suivi en direct qui en parle} (pannes vérifiées sur la page de statut)."""
    par_cle = incidents.des_cles([a["cle"] for a in articles if a.get("cle")])
    return {a["id"]: par_cle[a["cle"]] for a in articles if a.get("cle") in par_cle}


def histoires(candidats: list[dict], limite: int) -> list[dict]:
    """Les articles du point regroupés par information (même « evenement ») : l'IA voit des histoires distinctes,
    pas cinq fois la même fuite, avec le nombre de sites qui en parlent."""
    par_ev, liste = {}, []
    presse = {a.get("evenement") for a in candidats if not fuites.est_article(a)} - {None, ""}
    petites = [a for a in candidats if fuites.confirmee(a) and not a["alerte"] and a.get("evenement") not in presse]
    if len(petites) > 1:   # dix petites fuites le même jour : une seule histoire, pas dix places prises
        noms = list(dict.fromkeys(fuites.organisme(a) for a in petites))
        mises = {a["id"] for a in petites}
        candidats = [a for a in candidats if a["id"] not in mises]
        liste.append({"id": petites[0]["id"], "ids": [a["id"] for a in petites], "noms": [petites[0]["source"]],
                      "titre": f"{len(noms)} autres fuites de données confirmées",
                      "resume": f"Organismes touchés : {', '.join(noms)}"[:400], "alerte": False,
                      "notion": next((a["notion"] for a in petites if a.get("notion")), ""), "sources": 1})
    for a in candidats:
        ev = a.get("evenement")
        h = par_ev.get(ev) if ev else None
        if h:
            h["ids"].append(a["id"])
            h["alerte"] = h["alerte"] or bool(a["alerte"])
            if a["source"] not in h["noms"]:
                h["noms"].append(a["source"])
            h["sources"] = max(h["sources"], a.get("sources") or 1, len(h["noms"]))
            h["notion"] = h["notion"] or a.get("notion") or ""
            continue
        if len(liste) >= limite:
            continue
        h = {"id": a["id"], "ids": [a["id"]], "noms": [a["source"]], "titre": a.get("titre_ia") or a["titre"],
             "resume": a["pourquoi"] or a["extrait"][:200], "alerte": bool(a["alerte"]),
             "notion": a.get("notion") or "", "sources": a.get("sources") or 1}
        liste.append(h)
        if ev:
            par_ev[ev] = h
    return liste


# Genre d'un point de « L'essentiel », pour son icône (forme seulement : le point lui-même ne change pas). Lu dans
# son titre et son texte, sans IA ; le premier genre reconnu gagne (une fuite qui cite une faille reste une fuite).
GENRES_POINT = [
    ("fuite", "Fuite ou cyberattaque", re.compile(
        r"\bfuites?\b|(?:donn[ée]es|comptes|clients|identifiants|ibans?|mots de passe)\b.{0,20}\b(?:vol[ée]|expos|d[ée]rob)|"
        r"\bvols? d(?:e|')\s?(?:donn|iban|identifiant|compte)|piratag|pirat[ée]|cyberattaq|intrusion|ran[çc]ongic|"
        r"ransomware|\bbreach|\bleak", re.I)),
    ("faille", "Faille", re.compile(r"\bfailles?\b|vuln[ée]rab|\bcve-|correctif|\bpatch|zero-?day|0-?day|exploit", re.I)),
    ("panne", "Panne", re.compile(r"\bpannes?\b|outage|perturb|indisponib|coupure|hors service|hors ligne|inaccessib|"
                                  r"\b(?:coup[ée]|ferm[ée]|suspendu)e?s?\b", re.I)),
    ("securite", "Sécurité", re.compile(r"chiffre(?:r|ment)|cryptograph|post-?quantique|diffie|\btls\b|\bnsa\b|\banssi\b|"
                                        r"\bcert-fr\b|\bcisa\b|(?:cyber|\b)s[ée]curit[ée]|hame[çc]onnag|phishing|malware|"
                                        r"espionnag|\bmfa\b|authentification", re.I)),
    ("ia", "Intelligence artificielle", re.compile(r"\bia\b|\bai\b|intelligence artificielle|\bllm|chatgpt|\bgpt|"
                                                   r"openai|anthropic|claude|gemini|mistral|copilot", re.I)),
    ("loi", "Loi, règles, justice", re.compile(r"\blois?\b|r[èe]glement|\brgpd|\bcnil|directive|\bnis ?2|d[ée]cret|"
                                               r"justice|amende|tribunal|sanction|r[ée]gulat|\bdma\b|\bdsa\b", re.I)),
    ("reseau", "Réseau", re.compile(r"r[ée]seau|wi-?fi|\b5g|fibre|routeur|\bdns|\bbgp|switch|vlan|cisco|fortinet|"
                                    r"pare-feu|firewall|\bvpn", re.I)),
    ("systeme", "Système, cloud", re.compile(r"windows|linux|serveur|macos|android|\bios\b|mise à jour|cloud|"
                                             r"vmware|kubernetes|docker|active directory", re.I)),
]


EVENEMENTS_POINT = ("fuite", "faille", "panne")   # ce qui s'est passé, avant le thème dont ça parle


def genre_point(p: dict) -> tuple[str, str]:
    """(genre, libellé) d'un point de « L'essentiel » : fuite, faille, panne, securite, ia, loi, reseau, systeme ou info.
    Le titre d'abord : « NSA : fin du Diffie-Hellman » parle de sécurité, même si son texte cite une IA."""
    titre, texte = str(p.get("titre") or ""), str(p.get("texte") or "")
    for t, genres in ((titre, (*EVENEMENTS_POINT, "securite")), (texte, EVENEMENTS_POINT), (titre, None), (texte, None)):
        for g, nom, motif in GENRES_POINT:
            if (genres is None or g in genres) and motif.search(t):
                return g, nom
    return "info", "Actualité"


def secondes_de_lecture(textes: list[str], mots_minute: int = 230) -> int:
    """Temps pour tout lire, arrondi à la dizaine de secondes (10 s au moins)."""
    mots = sum(len(str(t or "").split()) for t in textes)
    return max(10, round(mots * 60 / mots_minute / 10) * 10)


def _ligne(texte, longueur: int) -> str:
    return re.sub(r"\s+", " ", str(texte or "")).strip()[:longueur]


POINT_AFFICHE = 36 * 3600   # au-delà, « L'essentiel » n'est plus montré (ni copié)
GARDE_MAX = 48 * 3600       # un point pas encore lu reste dans le suivant, au plus 48 h après son arrivée


def garder_non_lus(ancien: dict, nouveaux: list[dict], maintenant: float) -> list[dict]:
    """Points de l'essentiel d'avant pas encore lus (aucun de leurs articles ouvert) et absents du nouveau : ils
    restent, signalés « Pas encore lu », même au-delà de POINTS_MAX points. Ils partent dès la lecture (page) ou 48 h après
    leur arrivée, quoi qu'il arrive."""
    pris = {i for x in nouveaux for i in x.get("ids") or []}
    debut = float(ancien.get("le") or 0)
    vieux = [x for x in ancien.get("points") or []
             if maintenant - float(x.get("ajoute_le") or debut) < GARDE_MAX and not set(x.get("ids") or []) & pris]
    if not vieux:
        return []
    lus = {a["id"]: a["lu"] for a in db.articles_par_ids(sorted({i for x in vieux for i in x["ids"]}))}
    return [{**x, "ajoute_le": float(x.get("ajoute_le") or debut), "garde": True, "suite": False}
            for x in vieux if any(i in lus for i in x["ids"]) and not any(lus.get(i) for i in x["ids"])]


def _dater(points: list[dict], maintenant: float) -> list[dict]:
    return [{**x, "ajoute_le": maintenant} if not x.get("garde") else x for x in points]


def essentiel_permis() -> bool:
    """« L'essentiel du jour » pour le compte en cours : l'admin, ou le droit « essentiel » (forfait de l'admin
    pour ce seul point, même sans autonomie)."""
    if _origine():
        return True
    from claunote import comptes
    return comptes.peut(comptes.trouver(db.compte_actuel()), "essentiel")


def cours_permis() -> bool:
    """Le compte en cours a-t-il ses cours (droit « Cours ») ? Sans lui, « Pour tes cours » et les notions
    reliées aux cours n'ont pas de sens : ni montrés, ni demandés à l'IA."""
    if _origine():
        return True
    from claunote import comptes
    return comptes.peut(comptes.trouver(db.compte_actuel()), "bibliotheque")


def _signature_fil():
    return _cle_fil(profil_du_fil())


def copier_point_admin(maintenant: float | None = None) -> bool | None:
    """Même fil que l'admin (le fil par défaut, le plus souvent) : son « Essentiel » est repris, relié aux mêmes
    articles de ce compte ; Claude n'est pas rappelé. None : rien à reprendre (fil différent, pas de point frais)."""
    maintenant = maintenant or time.time()
    mien = _signature_fil()
    with db.pour_compte(1):
        if _signature_fil() != mien:
            return None
        p = point()
    if not p or not p.get("points") or maintenant - float(p.get("le") or 0) > POINT_AFFICHE:
        return None
    if (point() or {}).get("source_le") == p["le"]:
        return False
    cles = db.cles_articles(sorted({i for x in p["points"] for i in x["ids"]}))
    miens = db.ids_par_cles(list(cles.values()))
    points = [{**x, "ids": ids} for x in p["points"]
              if (ids := [miens[cles[i]] for i in x["ids"] if cles.get(i) in miens])]
    if not points:
        return None
    points = _dater(points, float(p["le"]))
    points += garder_non_lus(point() or {}, points, maintenant)
    db.etat_ecrire(cle("actualites_point"), json.dumps(
        {"points": points, "le": p["le"], "ids": sorted({i for x in points for i in x["ids"]}),
         "en_bref": p.get("en_bref") or "", "a_retenir": p.get("a_retenir") if cours_permis() else None,
         "modele": p.get("modele"), "source_le": p["le"], "copie": True}, ensure_ascii=False))
    log(f"« L'essentiel » de l'admin repris ({len(points)} points)")
    return True


def faire_point(claude_ok, maintenant: float | None = None) -> bool:
    """Refait « L'essentiel » quand de nouveaux articles importants sont arrivés (au plus toutes les 3 h,
    tout de suite pour une alerte). Sans Claude, l'ancien point reste affiché : rien n'est inventé.
    Un autre compte : seulement avec le droit « essentiel » ; même fil que l'admin = son point repris."""
    if not reglages()["ia"] or local.reglages()["mode"] == "toujours":
        return False
    if _origine():
        return _faire_point(claude_ok, maintenant)
    if not essentiel_permis():
        return False   # la notification du jour compte alors les articles pour toi
    copie = copier_point_admin(maintenant)
    if copie is not None:
        return copie
    with agent.forfait(True):   # le droit « essentiel » : ce point passe par le forfait de l'admin
        return _faire_point(claude_ok, maintenant)


def _faire_point(claude_ok, maintenant: float | None = None) -> bool:
    maintenant = maintenant or time.time()
    candidats = db.articles_pour_point(POINT_FENETRE, POINT_SEUIL, POINT_MAX)
    if len(candidats) < 2:
        return False
    ancien = point() or {}
    ids = sorted(a["id"] for a in candidats)
    nouveaux = set(ids) - set(ancien.get("ids") or [])
    if not nouveaux:
        return False
    alerte_neuve = any(a["alerte"] for a in candidats if a["id"] in nouveaux)
    age = maintenant - max(float(ancien.get("le") or 0), float(ancien.get("essai_le") or 0))
    if not alerte_neuve and age < POINT_TOUTES and not (age > MATIN_FRAIS and quotidien_proche(maintenant)):
        return False
    if not claude_ok():
        return False
    lot = histoires(candidats, POINT_HISTOIRES)
    pannes = _pannes_par_article(candidats)
    entree = "\n".join(json.dumps({"id": h["id"], "source": " · ".join(h["noms"][:3]), "titre": h["titre"],
                                   "resume": h["resume"], "alerte": h["alerte"], "notion": h["notion"],
                                   "sources": h["sources"]}, ensure_ascii=False) for h in lot)
    groupes = {h["id"]: h["ids"] for h in lot}
    nb_sources = {h["id"]: h["sources"] for h in lot}
    alertes = {a["id"] for a in candidats if a["alerte"]}
    avant = [x.get("titre") or x["texte"] for x in (ancien.get("points") or [])
             if maintenant - float(ancien.get("le") or 0) < POINT_AFFICHE]
    precedent = ("L'essentiel précédent disait : " + " ; ".join(avant) + ".\n") if avant else ""
    try:
        consigne = PROMPT_POINT.format(formation=formation_texte(), precedent=precedent)
        sans_cours = not cours_permis()
        if sans_cours:   # pas de cours sur ce compte : pas de « Pour tes cours » à écrire
            consigne += '\nCe compte n\'a pas accès aux cours : "a_retenir" vaut toujours null.'
        lu, modele = agent.demander("actualites_point", consigne, Path(tempfile.gettempdir()), entree=entree,
                                    timeout=300, lire=lambda t: lire_point(t, set(groupes), groupes, alertes, nb_sources))
    except agent.ErreurAgent as e:
        log(f"point du jour impossible ({e}) : l'ancien reste affiché")
        # pas de nouvel essai à chaque tour : on attend la prochaine fenêtre de 3 h. L'ancien garde son heure à lui :
        # il ne passe pas pour « L'essentiel » du jour
        db.etat_ecrire(cle("actualites_point"), json.dumps({**ancien, "essai_le": maintenant}, ensure_ascii=False))
        return False
    if sans_cours:
        lu["a_retenir"] = None
    finies = {i for i, p in pannes.items() if p["statut"] in ("retabli", "clos")}
    for p in lu["points"]:   # une panne déjà rétablie n'est plus « ! », quoi qu'en dise l'IA
        if p.get("urgent") and set(p["ids"]) <= finies:
            p["urgent"] = False
    escalade = [i for i in lu.pop("escalade", []) if i not in finies]
    if escalade:   # avant d'écrire le point : le « ! » et la notification arrivent ensemble
        db.articles_alerter(escalade)
        log(f"alerte : histoire urgente reprise par {SOURCES_URGENT}+ sites ({len(escalade)} articles)")
    lu["points"] = _dater(lu["points"], maintenant)
    gardes = garder_non_lus(ancien, lu["points"], maintenant)
    lu["points"] += gardes
    db.etat_ecrire(cle("actualites_point"), json.dumps({**lu, "le": maintenant, "ids": ids, "modele": modele},
                                                  ensure_ascii=False))
    if gardes:
        log(f"« L'essentiel » : {len(gardes)} point(s) pas encore lu(s) gardé(s)")
    log(f"point du jour refait ({len(lu['points'])} points, {modele})")
    return True


# --- Affichage : même info regroupée, lien avec les cours ---------------------------------

def regrouper(liste: list[dict], depuis: dt.datetime | None = None) -> list[dict]:
    """La même information chez plusieurs sites = une seule carte (la première : la plus récente, ou la plus
    importante en tri par importance), les autres en « aussi chez » ; « nouveau » : arrivé depuis ta visite."""
    cartes, par_evenement, titres = [], {}, {}
    for a in liste:
        a = {**a, "aussi": [], "image_id": a["id"], "ids": [a["id"]],
             "nouveau": bool(depuis and a.get("cree_le") and a["cree_le"] > depuis)}
        a["sources"] = 1
        cle = _meme_histoire(a, par_evenement, titres)
        if cle and cle in par_evenement:
            tete = par_evenement[cle]
            tete["aussi"].append({"id": a["id"], "source": a["source"], "lien": a["lien"], "titre": a["titre"]})
            tete["ids"].append(a["id"])
            tete["sources"] = len({tete["source"], *(x["source"] for x in tete["aussi"])})
            tete["nouveau"] = tete["nouveau"] or a["nouveau"]
            tete["lu"] = tete["lu"] and a["lu"]
            tete["alerte"] = bool(tete.get("alerte") or a.get("alerte"))
            tete["score"] = max(tete.get("score") or 0, a.get("score") or 0) if tete.get("tri") == "ia" else tete["score"]
            tete["noms_sujets"] = list(dict.fromkeys([*(tete.get("noms_sujets") or []), *(a.get("noms_sujets") or [])]))
            tete["notion"] = tete.get("notion") or a.get("notion")
            if not tete.get("image") and a.get("image"):
                tete["image"], tete["image_id"] = a["image"], a["id"]
            continue
        if cle:
            par_evenement[cle] = a
        titres[_titre_comparable(a.get("titre"))] = cle or f"titre:{a['id']}"
        par_evenement.setdefault(titres[_titre_comparable(a.get("titre"))], a)
        cartes.append(a)
    return cartes


# Même histoire sous deux étiquettes (l'IA les écrit lot par lot : « fuite-free-mobile » puis
# « free-mobile-fuite-donnees ») ou sans étiquette (tri sans IA) mais avec presque le même titre : regroupées aussi.
# Seuils hauts exprès : mieux vaut deux cartes que deux informations différentes cachées sous une seule.
ETIQUETTE_PROCHE = 88   # rapidfuzz token_sort_ratio, sur 100 : mêmes mots, ordre libre
TITRE_PROCHE = 92


@functools.lru_cache(maxsize=4096)   # un fil compare et recompare les mêmes titres à chaque affichage
def _titre_comparable(titre) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _sans_accents(str(titre or ""))).strip()


def _meme_histoire(a: dict, par_evenement: dict, titres: dict) -> str | None:
    cle = a.get("evenement")
    if cle and cle in par_evenement:
        return cle
    if cle:
        etiquettes = [k for k in par_evenement if not k.startswith("titre:")]
        proche = process.extractOne(cle.replace("-", " "), [k.replace("-", " ") for k in etiquettes],
                                    scorer=fuzz.token_sort_ratio, score_cutoff=ETIQUETTE_PROCHE)
        if proche:
            return etiquettes[proche[2]]
    titre = _titre_comparable(a.get("titre"))
    if len(titre) >= 25 and titres:
        proche = process.extractOne(titre, list(titres), scorer=fuzz.token_sort_ratio, score_cutoff=TITRE_PROCHE)
        if proche and par_evenement.get(titres[proche[0]], {}).get("source") != a.get("source"):
            return titres[proche[0]]
    return cle


# « Revoir ton cours » : chaque recherche classe TOUS les cours qui contiennent la notion (ts_rank lit leur texte
# entier) : ~30 à 300 ms par notion avec quelques milliers de cours, jusqu'à 12 par page, à chaque affichage et à
# chaque rafraîchissement invisible (20 s). Gardé en mémoire par compte : frais 10 min ; plus vieux (jusqu'à 1 jour),
# montré tout de suite et refait en arrière-plan. Les cours changent rarement, le lien suit au plus tard 10 min après.
COURS_FRAIS = 600
COURS_GARDE = 86400
_COURS: dict[tuple, tuple[float, dict | None]] = {}
_cours_en_cours: set[tuple] = set()
_cours_verrou = threading.Lock()


def _chercher_cours(cle: tuple, notion: str) -> dict | None:
    try:
        r = db.recherche(notion, 1)
    except Exception as e:   # recherche impossible : la page s'affiche sans le lien
        log(f"cours lié à « {notion} » introuvable : {e}")
        raise
    finally:
        with _cours_verrou:
            _cours_en_cours.discard(cle)
    trouve = r[0] if r else None
    with _cours_verrou:
        if len(_COURS) > 5000:
            _COURS.clear()
        _COURS[cle] = (time.monotonic(), trouve)
    return trouve


def cours_lies(notions: list[str], limite: int = 12) -> dict[str, dict]:
    """Notion de cours → ton cours le plus proche (recherche plein texte), pour « Revoir ton cours »."""
    trouves = {}
    # Le compte (et ses partages) : chacun ne voit que ses cours
    contexte = (db._compte.get(), db._partages.get())
    for n in list(dict.fromkeys(n for n in notions if n))[:limite]:
        cle = (contexte, n)
        garde = _COURS.get(cle)
        age = time.monotonic() - garde[0] if garde else None
        if garde and age < COURS_GARDE:
            if age >= COURS_FRAIS:
                with _cours_verrou:
                    relancer = cle not in _cours_en_cours
                    _cours_en_cours.add(cle)
                if relancer:   # dans le même contexte de compte que la page, sans la faire attendre
                    tache = contextvars.copy_context()
                    threading.Thread(target=lambda: tache.run(_cours_silencieux, cle, n), daemon=True).start()
            r = garde[1]
        else:
            try:
                r = _chercher_cours(cle, n)
            except Exception:
                continue
        if r:
            trouves[n] = r
    return trouves


def _cours_silencieux(cle: tuple, notion: str):
    try:
        _chercher_cours(cle, notion)
    except Exception:
        pass


# --- Vignettes : l'image de l'article, passée par le site ---------------------------------

VIGNETTE_MAX = 4 * 1024 * 1024   # octets téléchargés au plus
VIGNETTE_ECHEC = 3600            # secondes avant de retenter une image qui n'est pas venue
VIGNETTE_COTE = 480              # pixels (côté le plus long) de la vignette gardée
# Dans le cache partagé du site et du worker (volume « cache ») : gardées d'une mise à jour à l'autre, et préparées
# par le worker dès le relevé (la page ne les télécharge plus elle-même). Sans CACHE_DIR (tests) : dossier temporaire.
VIGNETTES = (Path(os.environ["CACHE_DIR"]) / "vignettes" if os.environ.get("CACHE_DIR")
             else Path(tempfile.gettempdir()) / "claunote-vignettes")
PRECHAUFFE = 120   # vignettes préparées au plus par relevé (les plus récentes d'abord)
VIGNETTES_MAX = 300 * 1024 * 1024   # cache des vignettes borné : les plus anciennes effacées (retéléchargées au besoin)
_vignettes_ecrites = {"n": 0}


def elaguer_vignettes(maximum: int = VIGNETTES_MAX, dossier: Path | None = None) -> int:
    """Cache des vignettes (ou `dossier`) au-delà de `maximum` : les plus anciens fichiers effacés jusqu'à 80 %.
    Renvoie le nombre effacé."""
    try:
        fichiers = sorted(((f.stat().st_mtime, f.stat().st_size, f) for f in (dossier or VIGNETTES).iterdir()),
                          key=lambda x: x[0])
    except OSError:
        return 0
    total, effaces = sum(t for _, t, _ in fichiers), 0
    for _, taille, f in fichiers:
        if total <= maximum * 0.8 or (effaces == 0 and total <= maximum):
            break
        f.unlink(missing_ok=True)
        total -= taille
        effaces += 1
    return effaces


def _hote_public(url: str) -> bool:
    """Jamais une adresse du réseau local (la VM, le routeur…) : seulement des sites sur Internet."""
    import socket
    hote = urlsplit(url).hostname
    if not hote:
        return False
    try:
        adresses = {i[4][0] for i in socket.getaddrinfo(hote, None)}
    except OSError:
        return False
    return bool(adresses) and all(reseau.adresse_publique(a) for a in adresses)


def telecharger_image(url: str, client: httpx.Client | None = None, verifier_hote=_hote_public) -> bytes | None:
    """Image d'un site tiers → vignette JPEG réduite (ou None) : redirections vérifiées une à une, taille bornée,
    contenu décodé par Pillow (un SVG, une page HTML ou un fichier piégé ne passent pas)."""
    from io import BytesIO

    from PIL import Image
    c = client or httpx.Client(timeout=10, follow_redirects=False, transport=reseau.transport(),
                               headers={"User-Agent": UA, "Accept": "image/*"})
    try:
        for _ in range(4):
            if not lien_sur(url) or not verifier_hote(url):
                return None
            with c.stream("GET", url) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers.get("location", ""))
                    continue
                if r.status_code != 200 or not r.headers.get("content-type", "").lower().startswith("image/"):
                    return None
                donnees = bytearray()
                for morceau in r.iter_bytes():
                    donnees += morceau
                    if len(donnees) > VIGNETTE_MAX:
                        return None
            break
        else:
            return None
        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(BytesIO(bytes(donnees))) as im:
            if im.format not in ("JPEG", "PNG", "WEBP", "GIF", "AVIF"):
                return None
            im.seek(0)
            im = im.convert("RGB")
            if min(im.size) < 40:          # pixel espion, icône
                return None
            im.thumbnail((VIGNETTE_COTE, VIGNETTE_COTE))
            sortie = BytesIO()
            im.save(sortie, "JPEG", quality=78, optimize=True)
            return sortie.getvalue()
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, Image.DecompressionBombError):
        return None
    finally:
        if client is None:
            c.close()


def _fichier_vignette(url: str) -> Path:
    return VIGNETTES / (hashlib.sha256(url.encode()).hexdigest() + ".jpg")


def vignette(url: str) -> bytes | None:
    """Vignette en cache (fichier vide = image refusée ou site coupé, réessayée au bout d'une heure)."""
    fichier = _fichier_vignette(url)
    if fichier.exists():
        if image := fichier.read_bytes():
            return image
        if time.time() - fichier.stat().st_mtime < VIGNETTE_ECHEC:
            return None
    image = telecharger_image(url)
    try:
        VIGNETTES.mkdir(parents=True, exist_ok=True)
        fichier.write_bytes(image or b"")
        _vignettes_ecrites["n"] += 1
        if _vignettes_ecrites["n"] % 200 == 0:
            elaguer_vignettes()
    except OSError:
        pass
    return image


# --- Notification du jour : à l'heure où tu lis tes actualités ------------------------------

def _paris(maintenant: dt.datetime | None = None) -> dt.datetime:
    return (maintenant or dt.datetime.now(dt.timezone.utc)).astimezone(notifications.PARIS)


def _habitudes() -> dict[str, list[int]]:
    try:
        h = json.loads(db.etat_valeur(cle("actualites_lectures")) or "{}")
    except ValueError:
        return {}
    return h if isinstance(h, dict) else {}


def noter_lecture(maintenant: dt.datetime | None = None):
    """Tu ouvres les Actualités (ou un article) : l'heure est notée, une fois par heure et par jour, 28 jours."""
    m = _paris(maintenant)
    h = _habitudes()
    jour = m.date().isoformat()
    if m.hour in h.get(jour, []):
        return
    h[jour] = sorted({*h.get(jour, []), m.hour})
    limite = (m.date() - dt.timedelta(days=QUOTIDIEN_JOURS)).isoformat()
    db.etat_ecrire(cle("actualites_lectures"), json.dumps({j: v for j, v in h.items() if j > limite}))


VISITE_PAUSE = 20 * 60   # secondes sans venir : la visite suivante est une nouvelle visite
VISITE_NOTEE = 30        # la même visite n'est pas réécrite en base à chaque page ouverte (à 30 s près sur 20 min)


def visite(noter: bool = True, maintenant: float | None = None) -> dt.datetime | None:
    """L'heure de ta visite précédente (avant celle-ci), pour « Depuis ta visite » et les pastilles « Nouveau ».
    Plusieurs pages vues à moins de 20 minutes d'écart = la même visite : ce qui était nouveau le reste.
    noter=False (rafraîchissement automatique de la page) : rien n'est changé."""
    maintenant = maintenant or time.time()
    try:
        v = json.loads(db.etat_valeur(cle("actualites_visite")) or "{}")
    except ValueError:
        v = {}
    derniere, precedente = float(v.get("derniere") or 0), v.get("precedente")
    if noter:
        if derniere and maintenant - derniere > VISITE_PAUSE:
            precedente = derniere
        if 0 <= maintenant - derniere < VISITE_NOTEE:
            return dt.datetime.fromtimestamp(float(precedente), dt.timezone.utc) if precedente else None
        try:
            db.etat_ecrire(cle("actualites_visite"), json.dumps({"derniere": maintenant, "precedente": precedente}))
        except Exception as e:   # « Voir en tant que » (base en lecture seule), panne : la page s'affiche quand même
            log(f"visite non notée : {e}")
    return dt.datetime.fromtimestamp(float(precedente), dt.timezone.utc) if precedente else None


def heure_quotidienne() -> tuple[dt.time | None, str]:
    """(heure de la notification du jour, pourquoi) ; None : réglée sur « non »."""
    choix = reglages().get("quotidien") or "auto"
    if choix == "non":
        return None, "désactivée"
    if choix != "auto":
        try:
            return dt.time.fromisoformat(choix), "heure choisie"
        except ValueError:
            pass
    h = _habitudes()
    if len(h) < QUOTIDIEN_MIN:
        return QUOTIDIEN_DEFAUT, f"le temps d'apprendre quand tu lis : {len(h)}/{QUOTIDIEN_MIN} jours"
    # L'heure où tu lis le plus souvent (en nombre de jours) ; à égalité, la plus tôt : prévenu avant de lire
    compte = {}
    for heures in h.values():
        for x in heures:
            compte[x] = compte.get(x, 0) + 1
    meilleure = min(compte, key=lambda x: (-compte[x], x))
    return dt.time(meilleure, 0), f"tu lis tes actualités vers {meilleure} h ({compte[meilleure]} jours sur {len(h)})"


MATIN_AVANCE = 30 * 60   # « L'essentiel » refait dans la demi-heure avant la notification du jour…
MATIN_FRAIS = 3600       # … s'il a plus d'une heure : le matin, il ne racontait parfois que la veille au soir


def quotidien_proche(maintenant: float) -> bool:
    """La notification du jour part bientôt (ou est due) et n'est pas encore partie aujourd'hui."""
    heure, _ = heure_quotidienne()
    m = _paris(dt.datetime.fromtimestamp(maintenant, dt.timezone.utc))
    if heure is None or db.etat_valeur(cle("actualites_quotidien")) == f"actu-jour:{m.date().isoformat()}":
        return False
    prevue = m.replace(hour=heure.hour, minute=heure.minute, second=0, microsecond=0)
    return -MATIN_AVANCE <= (m - prevue).total_seconds() <= 3 * 3600


def quotidien(maintenant: dt.datetime | None = None) -> bool:
    """Une fois par jour, à l'heure choisie : « L'essentiel » (ou les articles pour toi pas encore lus).
    Rien à dire : rien n'est envoyé. S'ajoute aux alertes, qui partent toujours tout de suite."""
    heure, _ = heure_quotidienne()
    m = _paris(maintenant)
    if heure is None or m.time() < heure or not notifications.preferences().get("actualites", True):
        return False
    jour = f"actu-jour:{m.date().isoformat()}"
    if db.etat_valeur(cle("actualites_quotidien")) == jour:
        return False
    db.etat_ecrire(cle("actualites_quotidien"), jour)
    if m - m.replace(hour=heure.hour, minute=heure.minute, second=0, microsecond=0) > dt.timedelta(hours=3):
        return False   # worker arrêté pendant l'heure prévue : pas de notification « du matin » le soir
    p = point() or {}
    frais = p.get("points") and m.timestamp() - float(p.get("le") or 0) < 20 * 3600
    if frais:
        neufs = [x for x in p["points"] if not x.get("garde")] or p["points"]   # les points gardés datent d'hier
        titre = f"📰 L'essentiel : {len(neufs)} info{'s' if len(neufs) > 1 else ''} du jour"
        corps = p.get("en_bref") or " · ".join(x["texte"] for x in neufs[:2])
    else:
        n = db.nb_actualites_nouvelles()
        if not n:
            return False
        titre = f"📰 {n} article{'s' if n > 1 else ''} pour toi"
        corps = "Les nouveautés de tes sujets suivis t'attendent."
    return notifier(jour, titre[:120], corps[:300], "/actualites")


# --- Notifications ------------------------------------------------------------------

CVE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.I)


def _cles_alerte(a: dict) -> tuple[list[str], list[str]]:
    """(clés de notification, CVE citées) d'une alerte. Une CVE identifie mieux la faille que l'étiquette de
    l'IA : deux sites qui donnent deux étiquettes à la même CVE ne sonnent qu'une fois, et une étiquette
    réutilisée pour une autre faille (« cisco-faille-critique ») ne bloque pas la nouvelle."""
    texte = " ".join(str(a.get(k) or "") for k in ("titre", "pourquoi", "extrait", "evenement"))
    cves = sorted({c.upper() for c in CVE.findall(texte)})
    if cves:
        return [f"actu-alerte:{c.lower()}" for c in cves], cves
    return [f"actu-alerte:{a.get('evenement') or a['cle']}"[:400]], []


# Une histoire = une seule alerte. L'IA étiquette les articles lot par lot : la même fuite reprise par quatre sites
# pouvait recevoir quatre étiquettes (« fuite-free », « free-cyberattaque »…) et sonner quatre fois. Avant de
# sonner, l'alerte est comparée à celles des derniers jours : même CVE, ou mêmes mots distinctifs dans l'étiquette
# ou le titre. La même histoire est notée sans sonner ; elle ne resonne qu'une fois, en « Suite », si elle apporte
# vraiment du neuf (fuite confirmée, faille exploitée, correctif, ampleur chiffrée) au moins une heure après.
HISTOIRE_HEURES = 72
SUITE_APRES = dt.timedelta(hours=1)
ALERTES_JOUR = 5          # histoires qui sonnent une par une par 24 h ; au-delà, seules les plus graves
LOT_TOUTES = 3 * 3600     # les suivantes sonnent ensemble, en une notification au plus toutes les 3 h
SCORE_TRES_GRAVE = 0.9
MOTS_GENERIQUES = set("""
fuite fuites donnee donnees faille failles critique critiques cyberattaque cyberattaques attaque attaques piratage
pirate pirates pirate hack hacker hackers panne pannes mondiale mondial alerte alertes vulnerabilite vulnerabilites
exploitee exploitees exploite exploitation exploit mise mises jour maj correctif correctifs patch patchs urgent urgente
urgence france francais francaise millions million milliards milliard clients client comptes compte personnes
utilisateurs usagers massive massif grave graves securite cve avis agence officiel officielle confirme confirmee
confirmation touche touches touchee touchees victime victimes nouvelle nouveau nouvelles grande grand
les des une aux chez sur pour par dans avec sans est sont son ses leur leurs qui que quoi apres avant plus moins
tres tout tous toute toutes the and for with from new data breach leak attack critical
""".split())
FAITS_NEUFS = {
    "confirmée": re.compile(r"\bconfirm", re.I),
    "exploitée": re.compile(r"\bexploit[ée]e?s?\b|activement|in the wild", re.I),
    "correctif": re.compile(r"\bcorrectif|\bpatch|\bcorrig|mise à jour (?:disponible|de sécurité)", re.I),
    "ampleur": re.compile(r"\b\d[\d\s.,]*\s*(?:millions?|milliards?|%|personnes|clients|comptes|utilisateurs)", re.I),
}


DOUTE = re.compile(r"pr[ée]sum|suppos|possibl|probabl|revendiqu|rumeur|soup[çc]on|\b(?:non|pas|sans) confirm|"
                   r"\b(?:aurai|serai|pourrai)(?:en)?t\b|unconfirmed|alleged|claim", re.I)
SUITES_JOUR = 1           # « Suite » qui sonnent par 24 h, toutes histoires confondues ; les autres restent sur la page


def _mots(texte) -> set[str]:
    mots = re.findall(r"[a-z0-9]+", _sans_accents(str(texte or "")).lower())
    return {m for m in mots if len(m) >= 3 and m not in MOTS_GENERIQUES and not m.isdigit()}


def _proches(a: set[str], b: set[str], inclus: bool = False) -> bool:
    """Mêmes mots distinctifs : au moins 2 en commun couvrant les 2/3 du plus court, ou exactement les mêmes.
    `inclus` (étiquettes, courtes) : aussi quand tous les mots de l'une sont dans l'autre (« free » et
    « free-mobile-piratage »)."""
    if not a or not b:
        return False
    communs = len(a & b)
    return (communs >= 2 and communs >= 2 * min(len(a), len(b)) / 3) or a == b or (inclus and communs == min(len(a), len(b)))


def _etiquette_de(cle: str) -> str:
    e = cle.split(":", 1)[1] if ":" in cle else cle
    e = e.removeprefix("suite:")
    return e.rsplit("@", 1)[0]


def _histoires_de(a: dict, cves: list[str], deja: list[dict]) -> list[dict]:
    """Les alertes des derniers jours (`deja` : notifications actu-alerte, les plus anciennes d'abord) qui racontent
    la même histoire que l'article `a`, celles qui ont sonné d'abord : la suite se rattache à l'alerte annoncée
    plutôt qu'à un article noté en silence."""
    ev = _mots((a.get("evenement") or "").replace("-", " "))
    titre = _mots(a.get("titre_ia") or a.get("titre"))
    trouvees = []
    for n in sorted(deja, key=lambda x: x["statut"] == "ignore"):
        texte = f"{n['titre']} {n.get('corps') or ''}"
        etiquette = _etiquette_de(n["cle"])
        siennes = {c.upper() for c in CVE.findall(texte)} | ({etiquette.upper()} if etiquette.startswith("cve-") else set())
        if cves and siennes & set(cves):
            trouvees.append(n)
        elif cves and siennes:
            continue   # deux failles aux CVE différentes : deux histoires, même chez le même éditeur
        elif ((a.get("evenement") and a["evenement"] == etiquette)
              or (not etiquette.startswith("cve-") and _proches(ev, _mots(etiquette.replace("-", " ")), inclus=True))
              or _proches(titre, _mots(n["titre"]))):
            trouvees.append(n)
    return trouvees


def _meme_histoire_que(a: dict, cves: list[str], deja: list[dict]) -> dict | None:
    """La première alerte des derniers jours qui raconte la même histoire que l'article `a`, ou None."""
    trouvees = _histoires_de(a, cves, deja)
    return trouvees[0] if trouvees else None


def _du_neuf(a: dict, deja_dit: str) -> str | None:
    """Le fait vraiment nouveau qu'apporte cet article à ce qui a déjà sonné, ou None.
    « Confirmée » ne compte que si ce qui a sonné en doutait (« présumée », « revendiquée »…) : « Bercy confirme
    une cyberattaque » n'apprend rien quand la cyberattaque était déjà annoncée comme un fait."""
    texte = " ".join(str(a.get(k) or "") for k in ("titre_ia", "titre", "pourquoi"))
    for nom, motif in FAITS_NEUFS.items():
        if nom == "confirmée":
            if motif.search(texte) and not DOUTE.search(texte) and DOUTE.search(deja_dit):
                return nom
        elif motif.search(texte) and not motif.search(deja_dit):
            return nom
    return None


def annoncer(maintenant: dt.datetime | None = None) -> int:
    """Décide, pour chaque article trié, s'il sonne.

    Sonne : une alerte (rare et grave, jugée par l'IA) d'un sujet « à notifier », une seule fois par histoire
    même si plusieurs sites en parlent sous des étiquettes différentes (au plus une « Suite » si l'information
    change vraiment) ; ou chaque nouveauté d'un flux marqué « tout m'intéresse ». Au-delà de ALERTES_JOUR
    histoires en 24 h, seule une alerte très grave sonne encore à part : les autres sonnent ensemble (_annoncer_lot).
    Une alerte de moins de 2 jours reste candidate même déjà décidée (relue après un changement de sujet,
    venue d'un flux à son premier relevé) : seule une notification déjà partie pour elle l'arrête.
    Sans l'IA, rien ne sonne pour les sujets : les mots-clés ne savent pas juger de la gravité.
    """
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    articles = db.articles_a_annoncer()
    if not articles:
        return _annoncer_lot([], maintenant)
    pref = notifications.preferences().get("actualites", True)   # les réglages du compte du fil
    appareils = bool(db.abonnements_de(destinataire()))
    actif = pref and appareils
    sujets = {s["id"]: s for s in db.sujets(comptes=False)}
    notifiants = {i for i, s in sujets.items() if s["notifier"]}
    n, vus, deja, en_plus = 0, set(), None, []
    pannes = incidents.des_cles([a["cle"] for a in articles if a.get("alerte")])   # suivies en direct
    for a in sorted(articles, key=lambda a: -(a["score"] or 0)):
        neuf = not a.get("annonce")
        recent = a["publie_le"] >= maintenant - dt.timedelta(days=AGE_NOTIF)
        resume = a["pourquoi"] or a["extrait"][:200]
        url = f"/actualites?article={a['id']}#a{a['id']}"
        if a.get("alerte") and a["sujets"]:
            panne = pannes.get(a["cle"])
            if panne:   # une panne suivie en direct : la notification mène à son suivi (et à « Me tenir informé »)
                url = f"/actualites/incident/{panne['id']}"
            pourquoi_pas = ("notifications Actualités coupées" if not pref else "aucun appareil abonné" if not appareils
                            else "trop ancienne" if not recent
                            else "sujet sans « Me notifier »" if not any(s in notifiants for s in a["sujets"]) else None)
            if pourquoi_pas:
                if neuf:
                    log(f"alerte non notifiée ({pourquoi_pas}) : {a['titre'][:80]}")
                continue
            cles, cves = _cles_alerte(a)
            if vus & set(cles):
                continue
            vus.update(cles)
            if deja is None:
                deja = list(db.notifications_par_prefixe("actu-alerte:", HISTOIRE_HEURES, compte_id=destinataire()))
            titre = f"🚨 {a.get('titre_ia') or a['titre']}"[:120]
            corps = f"{resume} ({a['source']})"[:300]
            note = {"cle": _cle_notif(cles[0]), "base": cles[0], "titre": titre, "corps": corps, "statut": "ignore", "cree_le": maintenant}
            histoire = _meme_histoire_que(a, cves, deja)
            if histoire:
                n += _suite(a, histoire, deja, note, url, maintenant, cves)
                continue
            if db.alerte_deja_envoyee([_cle_notif(k) for k in cles], cves, compte_id=destinataire()):
                continue   # annoncée il y a plus de HISTOIRE_HEURES
            sonnees = {x["cle"] for x in deja if x["statut"] != "ignore" and not x["cle"].startswith("actu-alerte:suite:")
                       and x["cree_le"] > maintenant - dt.timedelta(hours=24)}
            if len(sonnees) >= ALERTES_JOUR and (a["score"] or 0) < SCORE_TRES_GRAVE:
                notifier(cles[0], titre, corps, url, statut="ignore")
                deja.append(note)
                en_plus.append({"titre": titre.removeprefix("🚨 "), "corps": corps, "url": url})
                log(f"alerte regroupée avec les suivantes ({len(sonnees)} déjà en 24 h) : {a['titre'][:80]}")
                continue
            if notifier(cles[0], titre, corps, url):
                n += 1
                deja.append({**note, "statut": "attente"})
                log(f"alerte notifiée : {a['titre'][:80]}")
        elif neuf and actif and recent and a["flux_notifier"] and (
                a["tri"] != "ia" or (a["score"] or 0) >= 0.3 or not a["sujets"]):
            n += notifier(f"actu:{a['cle']}"[:380], a["titre"][:120],
                             (f"{a['source']} : {resume}" if resume else a["source"])[:300], url)
    db.articles_annonces([a["id"] for a in articles if not a.get("annonce")])
    return n + _annoncer_lot(en_plus, maintenant)


def _annoncer_lot(en_plus: list[dict], maintenant: dt.datetime) -> int:
    """Les alertes au-delà de ALERTES_JOUR : une seule notification qui les nomme, au plus toutes les LOT_TOUTES.
    Celles arrivées entre-temps attendent la suivante : aucune ne passe sous silence."""
    try:
        etat = json.loads(db.etat_valeur(cle("actualites_lot")) or "{}")
    except ValueError:
        etat = {}
    attente = (etat.get("attente") or []) + en_plus
    if not attente:
        return 0
    le, envoyees = float(etat.get("le") or 0), 0
    if maintenant.timestamp() - le >= LOT_TOUTES:
        le = maintenant.timestamp()
        if len(attente) == 1:
            titre, corps, url = f"🚨 {attente[0]['titre']}", attente[0]["corps"], attente[0]["url"]
        else:
            titre, corps, url = f"🚨 {len(attente)} autres alertes", " · ".join(x["titre"] for x in attente), "/actualites"
        envoyees = int(notifier(f"actu-lot:{int(le)}", titre[:120], corps[:300], url))
        attente = []
    elif not en_plus:
        return 0   # rien n'a changé : pas d'écriture à chaque tour
    db.etat_ecrire(cle("actualites_lot"), json.dumps({"le": le, "attente": attente[-20:]}, ensure_ascii=False))
    return envoyees


def _suite(a: dict, histoire: dict, deja: list[dict], note: dict, url: str, maintenant: dt.datetime,
           cves: list[str] | None = None) -> int:
    """`a` raconte une histoire déjà annoncée : noté sans sonner, sauf une seule « Suite » si l'information change
    vraiment (et pas dans l'heure qui suit la première alerte). Une histoire éclatée en plusieurs alertes (sites
    étiquetés autrement) n'a toujours droit qu'à une suite, et au plus SUITES_JOUR suites sonnent par 24 h
    (Anto, 2026-12-14 : quatre « Suite » pour la même cyberattaque de Bercy). Renvoie 1 si la suite sonne."""
    racine = _etiquette_de(histoire["cle"])
    racines = {racine} | {_etiquette_de(x["cle"]) for x in _histoires_de(a, cves or [], deja)}
    meme = [x for x in deja if x is histoire or _etiquette_de(x["cle"]) in racines or x.get("racine") in racines]
    dit = " ".join(f"{x['titre']} {x.get('corps') or ''}" for x in meme if x["statut"] != "ignore")
    fait = _du_neuf(a, dit)
    suite = f"actu-alerte:suite:{racine}"[:400]
    suite_faite = any(x["cle"].startswith("actu-alerte:suite:") for x in meme)
    suites_jour = [x for x in deja if x["cle"].startswith("actu-alerte:suite:") and x["statut"] != "ignore"
                   and x.get("cree_le") and x["cree_le"] > maintenant - dt.timedelta(hours=24)]
    if (fait and histoire["statut"] != "ignore" and not suite_faite and len(suites_jour) < SUITES_JOUR
            and maintenant - (histoire.get("cree_le") or maintenant) >= SUITE_APRES):
        titre = f"🚨 Suite : {a.get('titre_ia') or a['titre']}"[:120]
        if notifier(suite, titre, note["corps"], url):
            deja.append({**note, "cle": _cle_notif(suite), "titre": titre, "statut": "attente", "racine": racine})
            log(f"alerte : suite de « {racine} » ({fait}) : {a['titre'][:80]}")
            return 1
    if not any(x["cle"] == note["cle"] for x in deja):   # déjà noté à un tour précédent : rien à refaire
        notifier(note["base"], note["titre"], note["corps"], url, statut="ignore")
        deja.append({**note, "racine": racine})
        pourquoi = ("une suite a déjà sonné" if suite_faite else f"{len(suites_jour)} suite(s) déjà en 24 h"
                    if fait and len(suites_jour) >= SUITES_JOUR else "rien de neuf" if not fait else "trop tôt")
        log(f"alerte regroupée avec « {racine} » (sans notification, {pourquoi}) : {a['titre'][:80]}")
    return 0


# --- Boucle du worker -----------------------------------------------------------------

def _chaque_compte(faire, comptes_ids: list[int]) -> list[int]:
    """`faire()` dans le fil de chaque compte (sa partie de la base, son droit au forfait Claude). La panne d'un
    fil ne bloque pas les autres ; une limite ou une panne de Claude remonte au worker (pause pour tous).
    Renvoie les comptes pour lesquels tout s'est bien passé."""
    from claunote import comptes   # comptes → agent, db : pas d'import circulaire au chargement
    reussis = []
    for compte_id in comptes_ids:
        try:
            with comptes.pour(compte_id):
                faire()
            reussis.append(compte_id)
        except (agent.LimiteAtteinte, agent.ClaudeIndisponible) as e:
            if isinstance(e, agent.SansForfait):
                continue
            raise
        except Exception as e:
            log(f"compte {compte_id} : {e}")
    return reussis


def suit_l_admin() -> bool:
    """Ce compte a exactement le fil de l'admin (le fil par défaut, sans rien changé) : il reprend ses articles,
    son tri et son « Essentiel » au lieu de tout refaire ; seules ses notifications et ses lectures sont à lui."""
    if _origine() or personnalise():
        return False
    mien = _signature_fil()
    with db.pour_compte(1):
        return _signature_fil() == mien


def miroir() -> int:
    """Recopie les articles triés de l'admin dans le fil du compte (voir db.articles_miroir)."""
    depuis = db.etat_valeur(cle("actualites_miroir_le"))
    maintenant = dt.datetime.now(dt.timezone.utc)
    # Articles que l'admin n'a pas encore triés (Claude en pause) : ils passeront plus tard et doivent sonner ici aussi,
    # même arrivés bien avant ce passage
    attente = db.miroir_attente_depuis()
    n = db.articles_miroir(db.compte_actuel(), dt.datetime.fromisoformat(depuis) if depuis else None)
    repere = maintenant - dt.timedelta(minutes=5)
    db.etat_ecrire(cle("actualites_miroir_le"), (min(repere, attente) if attente else repere).isoformat())
    db.articles_nettoyer()
    return n


def defaut_en_permanence() -> bool:
    """Réglage de l'admin : son fil est le fil par défaut, toujours à jour (activé tant qu'il ne l'a pas coupé)."""
    return db.etat_valeur("actualites_defaut_permanent") != "non"


def suivre_le_fil_admin():
    """Fil par défaut « en permanence » : un changement du fil de l'admin devient tout de suite le fil par défaut."""
    if not defaut_en_permanence():
        return
    p = profil_defaut()
    mien = profil_du_fil()
    mien["sujets"] = [{**x, "notifier": True} for x in mien["sujets"]]
    reglages_flux = lambda q: sorted((x["url"], x["notifier"], x.get("categorie", "")) for x in q["flux"])  # noqa: E731
    if p.get("depart") or _cle_fil(p) != _cle_fil(mien) or reglages_flux(p) != reglages_flux(mien):
        definir_defaut()
        log("fil par défaut mis à jour (le fil de l'admin, en permanence)")


def _tour_compte(claude_ok):
    if _origine():
        suivre_le_fil_admin()
    elif suit_l_admin():
        miroir()   # articles, tri et alertes de l'admin : ni relevé ni IA pour ce compte
    # Une limite ou une panne de Claude ne fait plus sauter les alertes ni la notification du jour de ce tour :
    # elle remonte au worker (pause de Claude) une fois qu'elles sont passées
    erreur = None
    try:
        trier(claude_ok)
    except (agent.LimiteAtteinte, agent.ClaudeIndisponible) as e:
        erreur = e
    try:   # pannes de ce fil rattachées aux incidents suivis en direct (sans IA), avant les alertes : leur lien y mène
        incidents.detecter()
    except Exception as e:
        log(f"incidents non repérés : {e}")
    annoncer()
    try:   # faille exploitée dans un produit de ton parc (données officielles, sans IA)
        cve.annoncer_parc()
    except Exception as e:
        log(f"parc non vérifié : {e}")
    if erreur is None:
        try:
            if faire_point(claude_ok):
                annoncer()   # une histoire très reprise jugée urgente vient peut-être de passer en alerte
        except (agent.LimiteAtteinte, agent.ClaudeIndisponible) as e:
            erreur = e
    quotidien()
    if erreur is not None:
        raise erreur


def prechauffer_vignettes(limite: int = PRECHAUFFE, fils: int = 4) -> int:
    """Après un relevé : les vignettes des nouveaux articles (de tous les comptes) téléchargées et réduites tout de
    suite, pour que la page Actualités les serve depuis le cache au lieu d'attendre les sites. Renvoie le nombre fait."""
    with db.sans_compte():
        urls = [u for u in db.images_recentes(limite * 3) if not _fichier_vignette(u).exists()][:limite]
    if urls:
        with ThreadPoolExecutor(max_workers=fils) as pool:
            list(pool.map(vignette, urls))
    return len(urls)


def tour(claude_ok, maintenant: float | None = None):
    """Relevé de tous les fils (sans Claude), puis tri, alertes et point du jour de chacun, l'admin d'abord."""
    maintenant = maintenant or time.time()
    comptes_ids = db.comptes_actualites()
    _chaque_compte(initialiser, [c for c in comptes_ids if c != 1])   # l'admin d'origine : au démarrage du worker
    demande = db.etat_consommer("actualites_relever")
    dernier = float(db.etat_valeur("actualites_releve") or 0)
    if demande or maintenant - dernier >= RELEVE:
        db.etat_ecrire("actualites_releve", str(maintenant))
        _chaque_compte(lambda: None if suit_l_admin() else relever(), comptes_ids)
        # Fiches officielles des failles citées (gravité, exploitation confirmée, EPSS) : avant le tri, l'IA s'en sert
        cve.enrichir()
    _chaque_compte(lambda: _tour_compte(claude_ok), comptes_ids)
    try:   # pages de statut et signalements des pannes en cours (toutes les 5 à 15 min, sans IA)
        incidents.surveiller()
    except Exception as e:
        print(f"actualités : incidents non relevés : {e}", flush=True)
    if demande or maintenant - dernier >= RELEVE:   # après le tri et les alertes : jamais en retard à cause des images
        try:
            prechauffer_vignettes()
        except Exception as e:
            print(f"actualités : vignettes non préparées : {e}", flush=True)
