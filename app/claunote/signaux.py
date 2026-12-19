"""Autres signaux d'une panne, en plus de la page officielle et de Downdetector (gratuits, sans IA) :

    réseau de l'opérateur / hébergeur (numéro d'AS du catalogue : Orange 3215, OVH 16276…)
      ├─ IODA (Georgia Tech)      alertes « coupure vue de l'extérieur » (BGP, ping, télescope)   sans clé
      ├─ RIPEstat (RIPE NCC)      part des routeurs du monde qui voient encore ce réseau           sans clé
      └─ Cloudflare Radar         pannes annoncées + anomalies de trafic                           jeton gratuit
    les gens
      └─ Bluesky                  messages « <service> panne » / « <service> down » de la dernière heure
                                  (compte facultatif : la recherche sans compte est souvent refusée)

Chaque source rend un signal {source, nom, etat (alerte | normal | inconnu), texte, url}. Une source injoignable
ne bloque jamais le relevé : elle rend « inconnu ».
"""
import datetime as dt
import os
import time
from urllib.parse import quote

import httpx

IODA = "https://api.ioda.inetintel.cc.gatech.edu/v2/outages/alerts"
RIPE = "https://stat.ripe.net/data/routing-status/data.json"
RADAR = "https://api.cloudflare.com/client/v4/radar"
BSKY_PUBLIC = "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts"
BSKY_PDS = "https://bsky.social/xrpc"

IODA_FENETRE = dt.timedelta(hours=2)    # alertes IODA prises en compte
RIPE_SEUIL = 0.7                        # moins de 70 % des routeurs RIS voient le réseau : il disparaît d'Internet
RADAR_RECENT = dt.timedelta(hours=2)    # panne Radar finie depuis moins de 2 h : encore signalée
BSKY_SEUIL = 10                         # messages par heure qui font une vague
NOMS = {"ioda": "IODA", "ripestat": "RIPEstat", "radar": "Cloudflare Radar", "bluesky": "Bluesky"}


_reglages: dict = {"le": 0.0, "v": {}}


def reglage(cle: str) -> str:
    """Réglage du site (relu toutes les 5 min : le worker ne recharge pas ses réglages tout seul), sinon le .env."""
    if time.time() - _reglages["le"] > 300:
        try:
            from claunote import reglages
            _reglages["v"] = reglages.valeurs()
        except Exception:
            pass
        _reglages["le"] = time.time()
    return (_reglages["v"].get(cle) or os.environ.get(cle) or "").strip()


def _signal(source: str, etat: str, texte: str, url: str = "") -> dict:
    return {"source": source, "nom": NOMS[source], "etat": etat, "texte": texte, "url": url}


def _date(v) -> dt.datetime | None:
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            return dt.datetime.fromtimestamp(v, dt.timezone.utc)
        d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _heure(d: dt.datetime) -> str:
    from claunote import incidents
    return incidents.heure(d)


# --- IODA -----------------------------------------------------------------------------------------------------

def ioda(asn: int, c: httpx.Client, maintenant: dt.datetime) -> dict:
    url_page = f"https://ioda.inetintel.cc.gatech.edu/asn/{asn}"
    try:
        r = c.get(IODA, params={"entityType": "asn", "entityCode": str(asn),
                                "from": int((maintenant - IODA_FENETRE).timestamp()),
                                "until": int(maintenant.timestamp())})
        r.raise_for_status()
        donnees = r.json()
    except (httpx.HTTPError, ValueError) as e:
        return _signal("ioda", "inconnu", f"injoignable ({e.__class__.__name__})", url_page)
    alertes = donnees.get("data") if isinstance(donnees, dict) else donnees
    if isinstance(alertes, dict):   # certaines versions rangent les alertes sous data.alerts
        alertes = alertes.get("alerts") or []
    alertes = [a for a in alertes or [] if isinstance(a, dict)]
    # Une source (BGP, ping…) est en alerte si sa DERNIÈRE alerte de la fenêtre n'est pas revenue à « normal »
    derniere: dict[str, dict] = {}
    for a in sorted(alertes, key=lambda a: a.get("time") or 0):
        derniere[str(a.get("datasource") or "?")] = a
    en_cours = {s: a for s, a in derniere.items() if str(a.get("level") or "").lower() in ("critical", "warning")}
    if en_cours:
        sources = ", ".join({"bgp": "routes BGP", "ping-slash24": "ping", "merit-nt": "télescope",
                             "gtr": "trafic Google"}.get(s, s) for s in sorted(en_cours))
        debut = _date(min(a.get("time") or 0 for a in en_cours.values()))
        quand = f" depuis {_heure(debut)}" if debut else ""
        return _signal("ioda", "alerte", f"coupure vue de l'extérieur ({sources}){quand}", url_page)
    return _signal("ioda", "normal", "aucune coupure détectée", url_page)


# --- RIPEstat --------------------------------------------------------------------------------------------------

def ripestat(asn: int, c: httpx.Client) -> dict:
    url_page = f"https://stat.ripe.net/AS{asn}"
    try:
        r = c.get(RIPE, params={"resource": f"AS{asn}", "sourceapp": "claunote"})
        r.raise_for_status()
        vis = ((r.json().get("data") or {}).get("visibility") or {})
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        return _signal("ripestat", "inconnu", f"injoignable ({e.__class__.__name__})", url_page)
    parts = []
    for famille in ("v4", "v6"):
        v = vis.get(famille) or {}
        total, voient = v.get("total_ris_peers") or 0, v.get("ris_peers_seeing") or 0
        if total:
            parts.append(voient / total)
    if not parts:
        return _signal("ripestat", "inconnu", "visibilité du réseau non publiée", url_page)
    part = max(parts)   # un réseau sans IPv6 est « vu à 0 % » en v6 : seule la meilleure famille compte
    pct = round(part * 100)
    if part < RIPE_SEUIL:
        return _signal("ripestat", "alerte", f"réseau vu par seulement {pct} % des routeurs du monde", url_page)
    return _signal("ripestat", "normal", f"réseau visible ({pct} % des routeurs)", url_page)


# --- Cloudflare Radar ------------------------------------------------------------------------------------------

def jeton_radar() -> str:
    return reglage("CLOUDFLARE_RADAR_TOKEN") or reglage("CLOUDFLARE_API_TOKEN")


def radar(asn: int, c: httpx.Client, maintenant: dt.datetime) -> dict:
    url_page = f"https://radar.cloudflare.com/as{asn}"
    jeton = jeton_radar()
    if not jeton:
        return _signal("radar", "inconnu", "pas de jeton (Réglages → Configuration du site → Suivi des pannes)", url_page)
    entetes = {"Authorization": f"Bearer {jeton}"}
    try:
        r = c.get(f"{RADAR}/annotations/outages", headers=entetes,
                  params={"asn": asn, "dateRange": "1d", "limit": 20, "format": "json"})
        if r.status_code in (401, 403):
            return _signal("radar", "inconnu", "jeton refusé (droit « Radar · Lecture » manquant ?)", url_page)
        r.raise_for_status()
        pannes = ((r.json().get("result") or {}).get("annotations")) or []
        r2 = c.get(f"{RADAR}/traffic_anomalies", headers=entetes,
                   params={"asn": asn, "dateRange": "1d", "limit": 20, "format": "json"})
        anomalies = ((r2.json().get("result") or {}).get("trafficAnomalies")) or [] if r2.status_code == 200 else []
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        return _signal("radar", "inconnu", f"injoignable ({e.__class__.__name__})", url_page)

    def actuelle(x: dict) -> bool:
        fin = _date(x.get("endDate"))
        return fin is None or maintenant - fin <= RADAR_RECENT

    pannes = [p for p in pannes if isinstance(p, dict) and actuelle(p)]
    anomalies = [a for a in anomalies if isinstance(a, dict) and actuelle(a)]
    if pannes:
        p = pannes[0]
        cause = ((p.get("outage") or {}).get("outageCause") or "").replace("_", " ").lower()
        debut = _date(p.get("startDate"))
        texte = "panne annoncée" + (f" ({cause})" if cause else "") + (f" depuis {_heure(debut)}" if debut else "")
        return _signal("radar", "alerte", texte, url_page)
    if anomalies:
        debut = _date(anomalies[0].get("startDate"))
        return _signal("radar", "alerte", "trafic anormal" + (f" depuis {_heure(debut)}" if debut else ""), url_page)
    return _signal("radar", "normal", "ni panne ni trafic anormal", url_page)


# --- Bluesky ---------------------------------------------------------------------------------------------------

_session: dict = {}


def _jeton_bluesky(c: httpx.Client) -> str | None:
    """Session d'un compte Bluesky (mot de passe d'application) si réglé : la recherche sans compte est souvent
    refusée (403). Gardée 1 h."""
    ident, mdp = reglage("BLUESKY_IDENTIFIANT"), reglage("BLUESKY_MOT_DE_PASSE")
    if not ident or not mdp:
        return None
    if _session.get("ident") == ident and _session.get("expire", 0) > time.time():
        return _session["jeton"]
    r = c.post(f"{BSKY_PDS}/com.atproto.server.createSession", json={"identifier": ident, "password": mdp})
    r.raise_for_status()
    _session.update(ident=ident, jeton=r.json()["accessJwt"], expire=time.time() + 3600)
    return _session["jeton"]


def bluesky(nom: str, c: httpx.Client, maintenant: dt.datetime) -> dict:
    url_page = "https://bsky.app/search?q=" + quote(f"{nom} panne")
    depuis = (maintenant - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        jeton = _jeton_bluesky(c)
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return _signal("bluesky", "inconnu", f"connexion au compte refusée ({e.__class__.__name__})", url_page)
    url = f"{BSKY_PDS}/app.bsky.feed.searchPosts" if jeton else BSKY_PUBLIC
    entetes = {"Authorization": f"Bearer {jeton}"} if jeton else {}
    vus: set[str] = set()
    for q in (f"{nom} panne", f"{nom} down"):
        try:
            r = c.get(url, headers=entetes, params={"q": q, "since": depuis, "limit": 100, "sort": "latest"})
            if r.status_code in (401, 403):
                return _signal("bluesky", "inconnu", "recherche refusée sans compte (Réglages → Configuration du site → Suivi des pannes)"
                               if not jeton else "recherche refusée", url_page)
            r.raise_for_status()
            for p in r.json().get("posts") or []:
                if isinstance(p, dict) and p.get("uri"):
                    vus.add(p["uri"])
        except (httpx.HTTPError, ValueError) as e:
            return _signal("bluesky", "inconnu", f"injoignable ({e.__class__.__name__})", url_page)
    n = len(vus)
    texte = f"{n}{'+' if n >= 200 else ''} message{'s' if n > 1 else ''} sur la dernière heure"
    return _signal("bluesky", "alerte" if n >= BSKY_SEUIL else "normal", texte, url_page)


# --- Ensemble --------------------------------------------------------------------------------------------------

def relever(info: dict, nom: str, c: httpx.Client, maintenant: dt.datetime | None = None) -> list[dict]:
    """Tous les signaux d'un service : réseau (si le catalogue connaît son AS) et Bluesky (toujours)."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    signaux = []
    asn = (info.get("asn") or [None])[0]
    if asn:
        signaux += [ioda(asn, c, maintenant), ripestat(asn, c), radar(asn, c, maintenant)]
    signaux.append(bluesky(info.get("bluesky") or nom, c, maintenant))
    return signaux


def reseau_en_alerte(signaux: list[dict]) -> list[dict]:
    return [s for s in signaux or [] if s.get("etat") == "alerte" and s.get("source") != "bluesky"]


def gens_en_alerte(signaux: list[dict]) -> list[dict]:
    return [s for s in signaux or [] if s.get("etat") == "alerte" and s.get("source") == "bluesky"]
