"""Fiches des failles : les CVE citées dans les Actualités, avec leurs données officielles, sans IA.

```
relevé des flux (actualites.tour)
  └─ enrichir()                       une fois par tour, pour tous les comptes
       ├─ catalogue KEV de la CISA     toutes les 6 h : failles dont l'exploitation est confirmée
       ├─ fiche CVE.org (cvelistV5)    gravité CVSS, produit, avis SSVC de la CISA (« Exploitation: active »)
       └─ EPSS (FIRST)                 probabilité d'exploitation dans les 30 jours
  ├─ tri par l'IA                     reçoit ces faits (« CVSS 9,8, exploitée ») pour juger la gravité
  ├─ cartes d'articles                une ligne discrète : CVE · 9,8 critique · exploitée
  ├─ page Failles                     les CVE de la semaine, ton parc et les exploitées d'abord
  └─ annoncer_parc()                  une faille EXPLOITÉE dans un produit de ton parc : une notification
```

Les données viennent des sources officielles, gratuites et sans clé : rien ne passe par le forfait Claude.
"""
import datetime as dt
import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import httpx

from claunote import db

KEV_URLS = ("https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json",
            # copie officielle de la CISA sur GitHub, si le site refuse le robot
            "https://raw.githubusercontent.com/cisagov/kev-data/main/known_exploited_vulnerabilities.json")
FICHE_URL = "https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/{annee}/{dossier}xxx/{cve}.json"
EPSS_URL = "https://api.first.org/data/v1/epss"
KEV_TOUTES = 6 * 3600          # secondes entre deux lectures du catalogue KEV
FICHES_PAR_TOUR = 40           # fiches CVE.org lues au plus par tour (les plus récemment citées d'abord)
FICHE_ABSENTE_REESSAI = dt.timedelta(hours=6)    # CVE annoncée avant d'être publiée : on repasse plus tard
FICHE_MAJ = dt.timedelta(hours=24)               # une fiche récente change encore (note CVSS ajoutée par la CISA…)
FICHE_FIGEE = dt.timedelta(days=30)              # au-delà, une fiche lue n'est plus relue
EPSS_MAJ = dt.timedelta(hours=24)                # l'EPSS est recalculé une fois par jour
CITEES_JOURS = 3               # articles regardés pour trouver les CVE à enrichir
FAILLES_JOURS = 7              # page Failles : CVE citées ou entrées au catalogue KEV depuis 7 jours
PARC_JOURS = 3                 # une faille exploitée de ton parc sonne si elle est fraîche (entrée KEV ou citée)
PARC_PAR_TOUR = 3              # au-delà, un seul résumé
CVE = re.compile(r"\bCVE-(\d{4})-(\d{4,7})\b", re.I)

GRAVITES = [(9.0, "critique"), (7.0, "haute"), (4.0, "moyenne"), (0.1, "basse")]


def log(msg: str):
    print(f"failles : {msg}", flush=True)


def extraire(texte) -> list[str]:
    """Les CVE citées, sans doublon, dans l'ordre."""
    vues: dict[str, None] = {}
    for annee, num in CVE.findall(str(texte or "")):
        vues.setdefault(f"CVE-{annee}-{num}", None)
    return list(vues)


def gravite(cvss) -> str | None:
    if cvss is None:
        return None
    return next((nom for seuil, nom in GRAVITES if cvss >= seuil), None)


def _client() -> httpx.Client:
    from claunote import actualites   # même garde-fou réseau que les flux (adresses publiques seulement)
    return actualites._client()


# --- Lecture des sources officielles ------------------------------------------------------

def _date(texte) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(texte)[:10])
    except (TypeError, ValueError):
        return None


def lire_kev(donnees: dict) -> list[dict]:
    """Entrées du catalogue KEV (JSON de la CISA) prêtes pour la base."""
    entrees = []
    for v in donnees.get("vulnerabilities") or []:
        if not isinstance(v, dict):
            continue
        cves = extraire(v.get("cveID"))
        if not cves:
            continue
        entrees.append({"cve": cves[0], "vendeur": (v.get("vendorProject") or "")[:120] or None,
                        "produit": (v.get("product") or "")[:160] or None,
                        "nom": (v.get("vulnerabilityName") or "")[:240] or None,
                        "description": (v.get("shortDescription") or "")[:1200] or None,
                        "kev_le": _date(v.get("dateAdded")), "kev_echeance": _date(v.get("dueDate")),
                        "rancongiciel": str(v.get("knownRansomwareCampaignUse") or "").lower() == "known"})
    return entrees


def relever_kev(client: httpx.Client) -> int:
    for url in KEV_URLS:
        try:
            r = client.get(url, timeout=30)
            r.raise_for_status()
            entrees = lire_kev(r.json())
        except (httpx.HTTPError, ValueError) as e:
            log(f"catalogue KEV illisible sur {url} : {e}")
            continue
        if entrees:
            db.cve_kev_remplacer(entrees)
            return len(entrees)
    return 0


def _note(metriques: list) -> tuple[float | None, str | None, str | None]:
    """(note, sévérité, vecteur) : CVSS 3.1 de préférence (le plus repris par les éditeurs), sinon 4.0, sinon 3.0."""
    trouvees = {}
    for m in metriques or []:
        if not isinstance(m, dict):
            continue
        for cle in ("cvssV3_1", "cvssV4_0", "cvssV3_0"):
            x = m.get(cle)
            if isinstance(x, dict) and isinstance(x.get("baseScore"), (int, float)):
                trouvees.setdefault(cle, (float(x["baseScore"]), x.get("baseSeverity"), x.get("vectorString")))
    for cle in ("cvssV3_1", "cvssV4_0", "cvssV3_0"):
        if cle in trouvees:
            return trouvees[cle]
    return None, None, None


def lire_fiche(donnees: dict) -> dict:
    """Ce qui compte d'une fiche CVE 5 (CVE.org) : note, produit, description, exploitation selon la CISA."""
    meta = donnees.get("cveMetadata") or {}
    conteneurs = donnees.get("containers") or {}
    cna = conteneurs.get("cna") or {}
    adp = [a for a in conteneurs.get("adp") or [] if isinstance(a, dict)]
    fiche = {"fiche_trouvee": True, "rejetee": meta.get("state") == "REJECTED"}
    cvss, severite, vecteur = _note(cna.get("metrics"))
    if cvss is None:   # pas de note de l'éditeur : celle de la CISA (Vulnrichment), s'il y en a une
        for a in adp:
            cvss, severite, vecteur = _note(a.get("metrics"))
            if cvss is not None:
                break
    fiche.update(cvss=cvss, severite=(severite or "").upper() or None, vecteur=(vecteur or "")[:200] or None)
    touches = [x for x in cna.get("affected") or [] if isinstance(x, dict)]
    if touches:
        v, p = touches[0].get("vendor"), touches[0].get("product")
        if v and str(v).lower() not in ("n/a", "unknown"):
            fiche["vendeur"] = str(v)[:120]
        if p and str(p).lower() not in ("n/a", "unknown"):
            fiche["produit"] = str(p)[:160]
    desc = next((d.get("value") for d in cna.get("descriptions") or []
                 if isinstance(d, dict) and str(d.get("lang", "")).startswith("en")), None)
    if desc:
        fiche["description"] = str(desc)[:1200]
    if cna.get("title"):
        fiche["nom"] = str(cna["title"])[:240]
    for a in adp:   # avis SSVC de la CISA : « Exploitation: active / poc / none »
        for m in a.get("metrics") or []:
            autre = (m or {}).get("other") or {}
            if autre.get("type") == "ssvc":
                for o in (autre.get("content") or {}).get("options") or []:
                    e = str((o or {}).get("Exploitation") or "").lower()
                    if e in ("active", "poc"):
                        fiche["exploitee"] = e
            elif autre.get("type") == "kev":
                fiche["exploitee"] = "kev"
                fiche["kev_le"] = _date((autre.get("content") or {}).get("dateAdded"))
    publie = meta.get("datePublished")
    if publie:
        try:
            fiche["publie_le"] = dt.datetime.fromisoformat(str(publie).replace("Z", "+00:00"))
            if fiche["publie_le"].tzinfo is None:
                fiche["publie_le"] = fiche["publie_le"].replace(tzinfo=dt.timezone.utc)
        except ValueError:
            pass
    return fiche


def url_fiche(cve: str) -> str:
    _, annee, num = cve.split("-")
    return FICHE_URL.format(annee=annee, dossier=int(num) // 1000, cve=cve)


def lire_une_fiche(cve: str, client: httpx.Client) -> dict:
    maintenant = dt.datetime.now(dt.timezone.utc)
    try:
        r = client.get(url_fiche(cve), timeout=15)
        if r.status_code == 404:
            return {"cve": cve, "fiche_le": maintenant, "fiche_trouvee": False}
        r.raise_for_status()
        fiche = lire_fiche(r.json())
    except (httpx.HTTPError, ValueError) as e:
        log(f"fiche {cve} illisible : {e}")
        return {"cve": cve, "fiche_le": maintenant, "fiche_trouvee": False}
    if fiche.get("exploitee") not in ("kev", "active"):
        fiche.pop("exploitee", None)   # une preuve de concept seule n'est pas une exploitation confirmée
    return {"cve": cve, "fiche_le": maintenant, **fiche}


def lire_epss(donnees: dict) -> list[dict]:
    maintenant = dt.datetime.now(dt.timezone.utc)
    lignes = []
    for d in donnees.get("data") or []:
        try:
            cves = extraire(d.get("cve"))
            if cves:
                lignes.append({"cve": cves[0], "epss": float(d["epss"]), "epss_centile": float(d.get("percentile") or 0),
                               "epss_le": maintenant})
        except (KeyError, TypeError, ValueError):
            continue
    return lignes


def relever_epss(cves: list[str], client: httpx.Client) -> int:
    n = 0
    for debut in range(0, len(cves), 100):
        lot = cves[debut:debut + 100]
        try:
            r = client.get(EPSS_URL, params={"cve": ",".join(lot)}, timeout=20)
            r.raise_for_status()
            lignes = lire_epss(r.json())
        except (httpx.HTTPError, ValueError) as e:
            log(f"EPSS illisible : {e}")
            continue
        trouvees = {x["cve"] for x in lignes}
        maintenant = dt.datetime.now(dt.timezone.utc)
        # Sans score (CVE trop récente pour FIRST) : noté quand même, on repasse demain
        db.cve_enregistrer(lignes + [{"cve": c, "epss_le": maintenant} for c in lot if c not in trouvees])
        n += len(lignes)
    return n


def _a_relire(info: dict | None, maintenant: dt.datetime) -> bool:
    if not info or not info.get("fiche_le"):
        return True
    age = maintenant - info["fiche_le"]
    if not info.get("fiche_trouvee"):
        return age >= FICHE_ABSENTE_REESSAI
    publie = info.get("publie_le")
    return age >= FICHE_MAJ and (publie is None or maintenant - publie < FICHE_FIGEE)


def enrichir(maintenant: dt.datetime | None = None, client: httpx.Client | None = None) -> int:
    """Catalogue KEV (toutes les 6 h), fiches et EPSS des CVE citées par les articles récents. Renvoie le
    nombre de fiches lues. Ne lève rien : une source muette n'empêche pas le reste du tour."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    propre = client is None
    client = client or _client()
    try:
        dernier = float(db.etat_valeur("cve_kev_le") or 0)
        if maintenant.timestamp() - dernier >= KEV_TOUTES:
            n = relever_kev(client)
            if n:   # échec : l'heure n'est pas notée, nouvel essai au relevé suivant (30 min) et pas 6 h après
                db.etat_ecrire("cve_kev_le", str(maintenant.timestamp()))
                log(f"catalogue KEV : {n} failles exploitées connues")
        citees: dict[str, None] = {}
        for t in db.textes_avec_cve(CITEES_JOURS):
            for c in extraire(t):
                citees.setdefault(c, None)
        if not citees:
            return 0
        cves = list(citees)
        db.cve_vues(cves)
        infos = db.cve_infos(cves)
        a_lire = [c for c in cves if _a_relire(infos.get(c), maintenant)][:FICHES_PAR_TOUR]
        if a_lire:
            with ThreadPoolExecutor(max_workers=4) as pool:
                fiches = list(pool.map(lambda c: lire_une_fiche(c, client), a_lire))
            db.cve_enregistrer(fiches)
        epss = [c for c in cves if not (infos.get(c) or {}).get("epss_le")
                or maintenant - infos[c]["epss_le"] >= EPSS_MAJ]
        if epss:
            relever_epss(epss, client)
        return len(a_lire)
    except Exception as e:
        log(f"enrichissement impossible : {e}")
        return 0
    finally:
        if propre:
            client.close()


# --- Ce que montrent la page et l'IA ----------------------------------------------------------

def resume(info: dict, aujourdhui: dt.date | None = None) -> dict:
    """Une fiche en quelques mots pour l'affichage."""
    aujourdhui = aujourdhui or dt.date.today()
    cvss = info.get("cvss")
    exploitee = info.get("exploitee") in ("kev", "active")
    epss = info.get("epss")
    produit = _produit(info.get("vendeur"), info.get("produit"))
    echeance = info.get("kev_echeance")
    annee = annee_de(info)
    return {"cve": info["cve"], "cvss": cvss, "cvss_txt": f"{cvss:.1f}".replace(".", ",") if cvss is not None else "",
            "gravite": gravite(cvss), "exploitee": exploitee, "kev": info.get("exploitee") == "kev",
            "rancongiciel": bool(info.get("rancongiciel")),
            "epss": epss, "epss_txt": _pourcent(epss) if epss is not None else "",
            "produit": produit, "type": type_de_faille(info),
            "nom": info.get("nom"), "description": info.get("description"),
            "kev_le": info.get("kev_le"),
            # Échéance de la CISA : seulement à venir (celle d'une faille de 2017 est passée depuis des années)
            "echeance_txt": date_txt(echeance, aujourdhui) if echeance and echeance >= aujourdhui else "",
            "annee": annee, "ancienne": bool(annee and annee <= aujourdhui.year - 2),
            "recente": recente(info, aujourdhui),
            "lien": f"https://www.cve.org/CVERecord?id={info['cve']}", "rejetee": bool(info.get("rejetee"))}


MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def date_txt(d: dt.date, aujourdhui: dt.date) -> str:
    """« 3 janv. », avec l'année si ce n'est pas celle en cours (« 10 août 2022 »)."""
    return f"{d.day} {MOIS[d.month - 1]}" + (f" {d.year}" if d.year != aujourdhui.year else "")


def annee_de(info: dict) -> int | None:
    """Année de publication de la faille (fiche, sinon numéro de la CVE)."""
    if info.get("publie_le"):
        return info["publie_le"].year
    m = CVE.search(info.get("cve") or "")
    return int(m.group(1)) if m else None


def recente(info: dict, aujourdhui: dt.date | None = None) -> bool:
    """Une faille nouvelle : publiée depuis 60 jours, ou entrée au catalogue KEV depuis 14 jours. Une vieille
    faille citée par un article (fuite chez HMRC par une faille WebLogic de 2017) ne l'est pas."""
    aujourdhui = aujourdhui or dt.date.today()
    if info.get("kev_le") and info["kev_le"] >= aujourdhui - dt.timedelta(days=14):
        return True
    if info.get("publie_le"):
        return info["publie_le"].date() >= aujourdhui - dt.timedelta(days=60)
    annee = annee_de(info)
    return bool(annee and annee >= aujourdhui.year - (1 if aujourdhui.month <= 2 else 0))


# Le genre de faille en français, d'après son nom (catalogue KEV) ou sa description : « exécution de code à
# distance » plutôt que « Remote Code Execution Vulnerability ». Le premier motif trouvé l'emporte.
TYPES = [
    (r"remote code execution|\brce\b|code execution", "exécution de code à distance"),
    (r"os command injection|command injection", "injection de commandes"),
    (r"sql injection", "injection SQL"),
    (r"code injection", "injection de code"),
    (r"authentication bypass|bypass(es)? authentication|improper authentication|missing authentication",
     "contournement d'authentification"),
    (r"privilege escalation|elevation of privilege|escalate privileges", "élévation de privilèges"),
    (r"deserialization", "désérialisation de données non fiables"),
    (r"path traversal|directory traversal", "accès à des fichiers hors du dossier prévu"),
    (r"arbitrary file (upload|write|creation)|unrestricted upload", "dépôt de fichiers arbitraires"),
    (r"server-side request forgery|\bssrf\b", "requêtes forgées côté serveur (SSRF)"),
    (r"cross-site scripting|\bxss\b", "injection de script (XSS)"),
    (r"hard-?coded (credentials|password)", "mot de passe codé en dur"),
    (r"use-after-free|out-of-bounds|buffer overflow|memory corruption|heap|type confusion",
     "corruption de mémoire"),
    (r"improper authorization|incorrect authorization|missing authorization|access control",
     "contrôle d'accès insuffisant"),
    (r"information disclosure|exposure of sensitive", "fuite d'informations"),
    (r"denial[- ]of[- ]service", "déni de service"),
    (r"improper input validation", "validation des entrées insuffisante"),
]


def type_de_faille(info: dict) -> str | None:
    texte = f"{info.get('nom') or ''} {info.get('description') or ''}".lower()
    return next((nom for motif, nom in TYPES if re.search(motif, texte)), None)


def _produit(vendeur, produit) -> str | None:
    """« Fortinet FortiOS », mais « Acronis Backup » (pas « Acronis Acronis Backup »)."""
    if vendeur and produit and _norme(produit).startswith(_norme(vendeur)):
        return produit
    return " ".join(x for x in (vendeur, produit) if x) or None


def _pourcent(x: float) -> str:
    p = x * 100
    if p >= 10:
        return f"{p:.0f} %"
    if p >= 1:
        return f"{p:.1f} %".replace(".", ",")
    return "< 1 %"


def rang(r: dict, parc: str | None = None) -> tuple:
    """Ordre : les nouvelles d'abord (ton parc, puis exploitées, rançongiciels, note, EPSS), puis les anciennes
    que cite un article dans le même ordre. Une faille de 2017 de ton parc ne passe plus devant une faille
    critique de la semaine."""
    return (r["recente"], bool(parc), r["exploitee"], r["rancongiciel"], r["cvss"] or 0, r["epss"] or 0)


def pour_articles(articles: list[dict]) -> dict[int, dict]:
    """{id d'article: {pire, autres}} : la faille la plus grave citée par chaque article, et combien d'autres."""
    par_article = {a["id"]: extraire(" ".join(str(a.get(k) or "") for k in ("titre", "titre_ia", "pourquoi", "extrait")))
                   for a in articles}
    toutes = sorted({c for cves in par_article.values() for c in cves})
    try:
        infos = db.cve_infos(toutes)
    except Exception as e:
        log(f"fiches illisibles : {e}")
        return {}
    parc_l = parc()
    sortie = {}
    for i, cves in par_article.items():
        fiches = [resume(infos[c]) for c in cves if c in infos and not infos[c].get("rejetee")]
        fiches = [f for f in fiches if f["cvss"] is not None or f["exploitee"] or f["epss"] is not None]
        if fiches:
            pire = max(fiches, key=lambda r: rang(r))
            sortie[i] = {"pire": pire, "autres": len(cves) - 1, "parc": dans_parc(infos[pire["cve"]], parc_l)}
    return sortie


def faits_texte(texte, infos: dict[str, dict]) -> str:
    """Les faits officiels sur les CVE d'un article, en une ligne pour l'IA du tri (vide s'il n'y en a pas)."""
    morceaux = []
    for c in extraire(texte)[:3]:
        i = infos.get(c)
        if not i:
            continue
        r = resume(i)
        d = [f"CVSS {r['cvss']:.1f} {r['gravite']}"] if r["cvss"] is not None else []
        if r["kev"]:
            d.append("exploitée (catalogue KEV de la CISA)")
        elif r["exploitee"]:
            d.append("exploitée (CISA)")
        if r["rancongiciel"]:
            d.append("utilisée par des rançongiciels")
        if r["epss"] is not None:
            d.append(f"EPSS {r['epss_txt']}")
        if r["ancienne"]:
            d.append(f"faille ancienne ({r['annee']}), pas une nouveauté")
        if d:
            morceaux.append(f"{c} : {', '.join(d)}")
    return " ; ".join(morceaux)


# --- Ton parc : les produits que tu utilises ou administres -----------------------------------

def _norme(t) -> str:
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def parc() -> list[str]:
    from claunote import actualites
    try:
        valeur = json.loads(db.etat_valeur(actualites.cle("actualites_parc")) or "[]")
    except ValueError:
        return []
    return [str(x) for x in valeur if str(x).strip()] if isinstance(valeur, list) else []


def _parle_de(a: dict, cve: str, info: dict) -> bool:
    """L'article parle surtout de cette faille : son titre cite la CVE ou le produit touché."""
    titre = f"{a.get('titre_ia') or ''} {a.get('titre') or ''}"
    if cve.lower() in titre.lower():
        return True
    noms = [x for x in (info.get("produit"), info.get("vendeur")) if x]
    t = f" {_norme(titre)} "
    return any(f" {_norme(n).split(' ')[0]} " in t for n in noms if _norme(n))


def _produit_court(info: dict) -> str:
    """« Oracle WebLogic Server » plutôt que « Oracle Corporation WebLogic Server », « Cisco ASA » plutôt que
    « Cisco Secure Firewall Adaptive Security Appliance (ASA) Software »."""
    vendeur = re.sub(r",?\s+(corporation|corp\.?|inc\.?|incorporated|ltd\.?|llc|co\.?|gmbh|s\.?a\.?)$", "",
                     str(info.get("vendeur") or ""), flags=re.I).strip()
    produit = str(info.get("produit") or "").strip()
    sigle = re.search(r"\(([A-Z][A-Za-z0-9-]{1,12})\)", produit)
    if sigle:
        produit = sigle.group(1)
    produit = re.sub(r"\s+software$", "", produit, flags=re.I).strip()
    return _produit(vendeur or None, produit or None) or ""


def lire_parc(texte: str) -> list[str]:
    """Saisie libre (une ligne ou des virgules) → liste propre, sans doublon, 60 produits au plus."""
    vus: dict[str, str] = {}
    for morceau in re.split(r"[,;\n]+", texte or ""):
        m = re.sub(r"\s+", " ", morceau).strip()[:60]
        if len(_norme(m)) >= 2:
            vus.setdefault(_norme(m), m)
    return list(vus.values())[:60]


def enregistrer_parc(produits: list[str]):
    from claunote import actualites
    db.etat_ecrire(actualites.cle("actualites_parc"), json.dumps(produits, ensure_ascii=False))


def dans_parc(info: dict | str, produits: list[str]) -> str | None:
    """Le produit de ton parc que touche cette faille (fiche ou texte d'article), ou None. Mot entier, sans
    accents ni majuscules : « Fortinet » trouve « Fortinet FortiOS », pas « fortinetwork »."""
    if not produits:
        return None
    if isinstance(info, dict):
        texte = " ".join(str(info.get(k) or "") for k in ("vendeur", "produit", "nom"))
    else:
        texte = info
    t = f" {_norme(texte)} "
    for p in produits:
        n = _norme(p)
        if n and f" {n} " in t:
            return p
    return None


# --- Page Failles -----------------------------------------------------------------------------

def failles(jours: int = FAILLES_JOURS) -> list[dict]:
    """Les failles de la semaine pour le compte en cours : CVE citées par ses articles et entrées récentes du
    catalogue KEV (même sans article), les plus graves pour lui d'abord."""
    articles = db.articles_avec_cve(jours)
    par_cve: dict[str, list[dict]] = {}
    for a in articles:
        for c in extraire(" ".join(str(a.get(k) or "") for k in ("titre", "titre_ia", "pourquoi", "extrait"))):
            par_cve.setdefault(c, []).append(a)
    infos = db.cve_infos(list(par_cve))
    for k in db.kev_recents(jours):
        infos.setdefault(k["cve"], k)
    produits = parc()
    sortie = []
    for c, info in infos.items():
        if info.get("rejetee"):
            continue
        r = resume(info)
        liste = par_cve.get(c, [])
        r["articles"] = liste[:4]
        r["sources"] = len({a["source"] for a in liste})
        # Ton parc : d'après le produit de la fiche. Le texte de l'article ne sert que sans fiche : un article qui
        # parle de Cisco ASA et de Fortinet ne met pas « Fortinet » sur la faille Cisco
        r["parc"] = dans_parc(info, produits) if (info.get("vendeur") or info.get("produit")) else next(
            (p for a in liste if (p := dans_parc(f"{a.get('titre')} {a.get('extrait')}", produits))), None)
        # Le titre décrit LA FAILLE (produit + genre), pas l'article : « HMRC : 8,5 millions de personnes… » était
        # le titre d'une fuite qui cite la faille au passage
        propres = [a for a in liste if _parle_de(a, c, info)]
        if r["produit"] and r["type"]:
            r["titre"] = f"{_produit_court(info)} : {r['type']}"
        else:
            r["titre"] = next((a.get("titre_ia") or a["titre"] for a in propres), None) or r["nom"] or r["produit"] or c
        r["resume"] = next((a["pourquoi"] for a in propres if a.get("pourquoi")), None)
        sortie.append(r)
    sortie.sort(key=lambda r: rang(r, r["parc"]), reverse=True)
    return sortie


# --- Alerte « ton parc » ------------------------------------------------------------------------

def annoncer_parc(maintenant: dt.datetime | None = None) -> int:
    """Une faille EXPLOITÉE (catalogue KEV ou avis de la CISA) dans un produit de ton parc, fraîche (entrée au
    catalogue ou citée ces derniers jours) : une notification, une seule fois par CVE. Le reste reste sur la page.
    Respecte le réglage « Actualités » des notifications et les heures de silence (file commune)."""
    from claunote import actualites, notifications
    produits = parc()
    if not produits:
        return 0
    if not notifications.preferences().get("actualites", True) or not db.abonnements_de(actualites.destinataire()):
        return 0
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    limite = maintenant - dt.timedelta(days=PARC_JOURS)
    candidates = []
    for f in failles(PARC_JOURS):
        if not f["exploitee"] or not f["parc"] or not f["recente"]:
            continue   # une vieille faille citée par un article ne sonne pas
        frais = (f["kev_le"] and f["kev_le"] >= limite.date()) or any(a["publie_le"] >= limite for a in f["articles"])
        if not frais:
            continue
        base = f"actu-alerte:{f['cve'].lower()}"
        if db.alerte_deja_envoyee([actualites._cle_notif(base), actualites._cle_notif(f"actu-parc:{f['cve'].lower()}")],
                                  [f["cve"]], compte_id=actualites.destinataire(), sonnees=True):
            continue
        candidates.append(f)
    n = 0
    for f in candidates[:PARC_PAR_TOUR]:
        quoi = f["produit"] or f["parc"]
        details = ", ".join(x for x in (f"CVSS {f['cvss_txt']}" if f["cvss_txt"] else "",
                                        "rançongiciels" if f["rancongiciel"] else "") if x)
        titre = f"🚨 Ton parc : faille exploitée dans {quoi}"[:120]
        corps = f"{f['cve']}{' (' + details + ')' if details else ''} : {f['resume'] or f['nom'] or 'corriger au plus vite.'}"[:300]
        if actualites.notifier(f"actu-parc:{f['cve'].lower()}", titre, corps, f"/actualites/failles#{f['cve']}"):
            n += 1
            log(f"ton parc ({f['parc']}) : {f['cve']} notifiée")
    reste = candidates[PARC_PAR_TOUR:]
    if reste:
        cves = ", ".join(f["cve"] for f in reste[:6])
        cle_resume = f"actu-parc:lot:{reste[0]['cve'].lower()}"
        if actualites.notifier(cle_resume, f"🚨 Ton parc : {len(reste)} autres failles exploitées"[:120],
                               f"{cves} : à voir sur la page Failles."[:300], "/actualites/failles"):
            n += 1
        for f in reste:   # notées sans sonner : ne reviennent pas au tour suivant
            actualites.notifier(f"actu-parc:{f['cve'].lower()}", f"Ton parc : {f['cve']}", f["nom"] or "",
                                f"/actualites/failles#{f['cve']}", statut="ignore")
    return n
