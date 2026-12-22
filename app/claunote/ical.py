"""Calendrier iCal exporté par Pronote : l'emploi du temps de secours quand Pronote bloque Claunote.

Pronote prend parfois les connexions répétées de Claunote pour une attaque et coupe l'accès. Plutôt que d'insister
(ce qui prolonge le blocage), Claunote se met en pause (pronote.pause) et lit à la place le lien iCal que Pronote
donne dans « Emploi du temps » → bouton iCal :

    Pronote joignable  ──►  synchro complète (contrôles, devoirs, notes, documents, emploi du temps)
    Pronote bloque     ──►  pause (2 h, puis 4 h, 8 h… jusqu'à 24 h)  +  emploi du temps lu dans le lien iCal

Le lien iCal est un simple fichier : pas de connexion, pas de jeton qui tourne. On n'y trouve que les cours
(ni notes, ni devoirs, ni documents), mais l'Agenda, les notifications calées sur les cours et les alertes de
cours modifiés continuent de marcher. Les alertes y ont leur propre relevé (« ical_cours ») : passer de Pronote
au lien iCal et retour ne fait jamais croire à des cours modifiés.

Chaque compte a son lien (clé d'état « pronote_ical » du compte).
"""
import datetime as dt
import re
from urllib.parse import urlsplit, urlunsplit

import httpx

from claunote import db, emploi_du_temps, reseau

PARIS = emploi_du_temps.PARIS
JOURS = 28                # comme la synchro Pronote
TAILLE_MAX = 5_000_000    # un emploi du temps d'une année fait quelques centaines de Ko
UA = "Mozilla/5.0 (compatible; Claunote/1.0; agenda personnel)"
CLE_RELEVE = "ical_cours"  # = alertes.CLE_ICAL ; relevé des alertes de cours modifiés, à part de celui de Pronote

ANNULE = re.compile(r"annul|prof\.? absent|absence (du |de l')?prof|supprim", re.I)
DISPENSE = re.compile(r"dispens", re.I)


class ErreurIcal(Exception):
    pass


# --- Lien du compte -------------------------------------------------------------------

def lien(compte_id: int | None = None) -> str | None:
    return db.etat_valeur(db.cle_du_compte("pronote_ical", compte_id)) or None


def valider(url: str) -> str:
    """Lien collé → lien https propre. « webcal:// » (ce que proposent souvent les agendas) devient https."""
    url = (url or "").strip().strip("<>\"'")
    if url.lower().startswith("webcal://"):
        url = "https://" + url[9:]
    try:
        p = urlsplit(url)
        p.port   # lève une erreur si le port n'est pas un nombre
    except ValueError:
        p = None
    if (not p or re.search(r"\s", url) or p.scheme.lower() != "https" or not p.hostname or len(url) > 2000
            or p.username or p.password):
        raise ErreurIcal("Colle le lien iCal donné par Pronote : il commence par https:// (ou webcal://).")
    return urlunsplit((p.scheme.lower(), p.netloc, p.path, p.query, ""))


def masque(url: str | None) -> str | None:
    """Lien affiché sans sa partie secrète (le jeton de l'export est dans les paramètres)."""
    if not url:
        return None
    p = urlsplit(url)
    return f"{p.hostname}{p.path}" + ("?…" if p.query else "")


def enregistrer(url: str | None, compte_id: int | None = None):
    i = int(compte_id or db.compte_actuel() or 1)
    db.etat_ecrire(db.cle_du_compte("pronote_ical", i), url or None)
    if not url:
        for nom in ("ical_maj", "ical_erreur", CLE_RELEVE):
            db.etat_ecrire(db.cle_du_compte(nom, i), None)


def etat(compte_id: int | None = None) -> dict:
    url = lien(compte_id)
    return {"lien": masque(url), "actif": bool(url),
            "maj": db.etat_valeur(db.cle_du_compte("ical_maj", compte_id)),
            "erreur": db.etat_valeur(db.cle_du_compte("ical_erreur", compte_id))}


# --- Téléchargement -------------------------------------------------------------------

def _seulement_internet(request: httpx.Request):
    from claunote.actualites import _hote_public
    if not _hote_public(str(request.url)):   # jamais la VM ni le réseau local, redirections comprises
        raise ErreurIcal("Ce lien mène au réseau local : seulement un lien Pronote sur Internet.")


def telecharger(url: str, client: httpx.Client | None = None) -> str:
    c = client or httpx.Client(timeout=20, follow_redirects=True, event_hooks={"request": [_seulement_internet]},
                               transport=reseau.transport(),
                               headers={"User-Agent": UA, "Accept": "text/calendar, */*;q=0.5"})
    try:
        with c.stream("GET", url) as r:
            if r.status_code != 200:
                raise ErreurIcal(f"Pronote a répondu HTTP {r.status_code} au lien iCal"
                                 + (" (lien périmé ? recopie-le depuis Pronote)" if r.status_code in (401, 403, 404)
                                    else "") + ".")
            donnees = bytearray()
            for morceau in r.iter_bytes():
                donnees += morceau
                if len(donnees) > TAILLE_MAX:
                    raise ErreurIcal("Le fichier iCal est trop gros pour un emploi du temps.")
    except httpx.HTTPError as e:
        raise ErreurIcal(f"Lien iCal injoignable ({e.__class__.__name__}).") from e
    except (httpx.InvalidURL, ValueError) as e:   # nom trop long, caractère interdit…
        raise ErreurIcal("Ce lien est mal écrit : recopie-le en entier depuis Pronote.") from e
    finally:
        if client is None:
            c.close()
    texte = bytes(donnees).decode("utf-8", errors="replace")
    if "BEGIN:VCALENDAR" not in texte[:2000]:
        raise ErreurIcal("Ce lien ne renvoie pas un calendrier iCal : recopie le lien du bouton iCal de Pronote.")
    return texte


# --- Lecture du fichier ---------------------------------------------------------------

def _lignes(texte: str) -> list[str]:
    """Lignes logiques (RFC 5545 : une ligne qui commence par un espace continue la précédente)."""
    res: list[str] = []
    for ligne in texte.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if ligne[:1] in (" ", "\t") and res:
            res[-1] += ligne[1:]
        elif ligne:
            res.append(ligne)
    return res


def _valeur(v: str) -> str:
    return (v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";")
            .replace("\\\\", "\\").strip())


def _quand(valeur: str, params: dict) -> dt.datetime | None:
    """DTSTART/DTEND → heure de Paris. Journée entière (vacances, jours fériés) : None, ce n'est pas un cours."""
    if params.get("VALUE") == "DATE" or len(valeur) == 8:
        return None
    try:
        d = dt.datetime.strptime(valeur.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    if valeur.endswith("Z"):
        return d.replace(tzinfo=dt.timezone.utc).astimezone(PARIS)
    try:
        from zoneinfo import ZoneInfo
        fuseau = ZoneInfo(params["TZID"]) if params.get("TZID") else PARIS
    except Exception:
        fuseau = PARIS
    return d.replace(tzinfo=fuseau).astimezone(PARIS)


def _evenements(texte: str) -> list[dict]:
    evs, ev = [], None
    for ligne in _lignes(texte):
        if ligne == "BEGIN:VEVENT":
            ev = {}
            continue
        if ligne == "END:VEVENT":
            if ev is not None:
                evs.append(ev)
            ev = None
            continue
        if ev is None or ":" not in ligne:
            continue
        tete, valeur = ligne.split(":", 1)
        nom, *params = tete.split(";")
        ev[nom.upper()] = (valeur, dict(p.split("=", 1) for p in params if "=" in p))
    return evs


def _champ(description: str, *noms: str) -> str:
    """« Matière : RESEAUX » dans la description Pronote."""
    for nom in noms:
        m = re.search(rf"^\s*{nom}s?\s*:\s*(.+)$", description, re.I | re.M)
        if m:
            return m.group(1).strip()
    return ""


def lire(texte: str, du: dt.datetime, au: dt.datetime) -> list[dict]:
    """Cours entre `du` et `au`, au même format que ceux du service Pronote (pour l'Agenda et les alertes)."""
    cours = []
    for ev in _evenements(texte):
        debut = _quand(*ev["DTSTART"]) if "DTSTART" in ev else None
        fin = _quand(*ev["DTEND"]) if "DTEND" in ev else None
        if not debut or not fin or fin <= debut or not (du <= debut < au):
            continue
        resume = _valeur(ev.get("SUMMARY", ("", {}))[0])
        description = _valeur(ev.get("DESCRIPTION", ("", {}))[0])
        morceaux = [m.strip() for m in resume.split(" - ") if m.strip()]
        matiere = _champ(description, "Mati[eè]re") or (morceaux[0] if morceaux else "")
        salle = _champ(description, "Salle") or _valeur(ev.get("LOCATION", ("", {}))[0])
        prof = _champ(description, "Professeur", "Enseignant")
        statut = _champ(description, "Statut", "[EÉ]tat")
        if not statut:   # Pronote met parfois l'état du cours dans le titre : « … - Prof. absent »
            statut = next((m for m in morceaux[1:] if ANNULE.search(m) or DISPENSE.search(m)
                           or re.search(r"modifi|d[ée]plac|exceptionnel|changement", m, re.I)), "")
        annule = (ev.get("STATUS", ("", {}))[0].upper() == "CANCELLED") or bool(ANNULE.search(statut))
        cours.append({"debut": debut.isoformat(), "fin": fin.isoformat(), "matiere": matiere, "salle": salle,
                      "prof": prof, "statut": statut, "annule": annule, "genre": "lesson",
                      "dispense": bool(DISPENSE.search(statut) or DISPENSE.search(resume))})
    return sorted(cours, key=lambda c: c["debut"])


# --- Relevé ---------------------------------------------------------------------------

def synchroniser(compte_id: int | None = None, maintenant: dt.datetime | None = None,
                 client: httpx.Client | None = None) -> int | None:
    """Emploi du temps du compte lu dans son lien iCal → Agenda, notifications et alertes. None sans lien.
    Une erreur est gardée pour l'Agenda puis relancée."""
    from claunote import alertes
    i = int(compte_id or db.compte_actuel() or 1)
    with db.pour_compte(i):
        url = lien(i)
        if not url:
            return None
        maintenant = (maintenant or dt.datetime.now(PARIS)).astimezone(PARIS)
        du = maintenant.replace(hour=0, minute=0, second=0, microsecond=0)
        au = du + dt.timedelta(days=JOURS)
        try:
            cours = lire(telecharger(url, client), du, au)
        except ErreurIcal as e:
            db.etat_ecrire(db.cle_du_compte("ical_erreur", i), str(e))
            raise
        creneaux = [c for c in cours if not c["annule"]]
        emploi_du_temps.enregistrer(creneaux, du.isoformat(), au.isoformat())
        alertes.suivre_cours(cours, du.isoformat(), au.isoformat(), maintenant, cle=CLE_RELEVE)
        db.etat_ecrire(db.cle_du_compte("ical_maj", i), maintenant.isoformat(timespec="minutes"))
        db.etat_ecrire(db.cle_du_compte("ical_erreur", i), None)
        return len(creneaux)
