"""Résumé d'une journée pour Siri et le widget de l'écran d'accueil (raccourcis iOS, jeton du compte).

    « Dis Siri, ma journée Claunote » ──► GET /raccourci/jour            ──► phrase lue par Siri
    Widget Scriptable (écran d'accueil)  ──► GET /raccourci/jour?format=json ──► cours, contrôles, devoirs, à revoir
    « Dis Siri, note dans Claunote »   ──► POST /raccourci/note          ──► note « Notes dictées »

Avant 18 h : la journée en cours ; après : celle du lendemain (le soir, on veut savoir ce qui attend demain).
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from claunote import alertes, db, emploi_du_temps, fonctions, profil, saisie

PARIS = ZoneInfo("Europe/Paris")
BASCULE = dt.time(18, 0)          # à partir de 18 h, « ma journée » = demain
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
        "novembre", "décembre"]
NOTE_DICTEE = "Notes dictées"


def jour_vise(maintenant: dt.datetime, quand: str = "auto") -> dt.date:
    aujourd_hui = maintenant.astimezone(PARIS).date()
    if quand == "demain" or (quand == "auto" and maintenant.astimezone(PARIS).time() >= BASCULE):
        return aujourd_hui + dt.timedelta(days=1)
    return aujourd_hui


def _h(d: dt.datetime) -> str:
    """« 8 h 10 », « 14 h » : comme on le dit à voix haute."""
    return f"{d.hour} h {d:%M}".replace(" h 00", " h")


def _pluriel(n: int, mot: str) -> str:
    return f"{n} {mot}{'s' if n > 1 and not mot.endswith('s') else ''}"


def resume(maintenant: dt.datetime, quand: str = "auto", matiere=lambda m: m or "", compte_id: int | None = None) -> dict:
    """Tout ce qu'il faut savoir sur la journée visée, plus `phrase` (à lire par Siri) et `lignes` (widget)."""
    jour = jour_vise(maintenant, quand)
    delta = (jour - maintenant.astimezone(PARIS).date()).days
    libelle = "Aujourd'hui" if delta == 0 else "Demain" if delta == 1 else f"{JOURS[jour.weekday()].capitalize()}"
    date_longue = f"{JOURS[jour.weekday()]} {jour.day} {MOIS[jour.month - 1]}"

    # Scolarité ou Révisions coupées par l'admin (fonctions.py) : Siri et le widget n'en parlent plus
    scolarite = fonctions.active("scolarite")
    edt = next((j for j in emploi_du_temps.jours(jour, 1) if j["date"] == jour), None) if scolarite else None
    creneaux = edt["creneaux"] if edt else []
    if scolarite:   # l'emploi du temps gardé n'a que les cours maintenus : les annulés viennent du relevé des alertes
        creneaux = sorted([*creneaux, *alertes.cours_annules(jour)], key=lambda c: c["debut"])
    cours = [c for c in creneaux if not c.get("dispense") and (c.get("statut") or "").lower() not in ("annulé", "cours annulé")]
    annules = [c for c in creneaux if (c.get("statut") or "").lower() in ("annulé", "cours annulé")]
    entreprise = any(c.get("dispense") for c in creneaux) and not cours

    def du_jour(genre: str) -> list[dict]:
        if not scolarite:
            return []
        return [e for e in db.evenements_a_venir(genre, delta + 2, meme_passes=True, a_faire=True)
                if e["le"].astimezone(PARIS).date() == jour]

    evals, devoirs = du_jour("evaluation"), [d for d in du_jour("devoir") if not d.get("fait")]
    a_revoir = 0
    if fonctions.active("revisions"):
        detail = db.a_revoir_detail(nouvelles_max=profil.nouvelles_max(compte_id))
        a_revoir = (detail.get("cartes") or 0) + (detail.get("points") or 0)

    bouts: list[str] = []
    if entreprise:
        bouts.append("tu es en entreprise")
    elif cours:
        premier, dernier = cours[0], cours[-1]
        salle = f" en salle {premier['salle']}" if premier.get("salle") else ""
        bouts.append(f"{_pluriel(len(cours), 'cours')} de {_h(premier['debut'])} à {_h(dernier['fin'])}, "
                     f"en commençant par {matiere(premier.get('matiere'))}{salle}")
    elif scolarite and emploi_du_temps.connu(jour):
        bouts.append("pas de cours")
    if annules:
        bouts.append(f"{matiere(annules[0].get('matiere'))} est annulé" if len(annules) == 1
                     else f"{len(annules)} cours annulés")
    if evals:
        bouts.append("contrôle de " + " et de ".join(dict.fromkeys(matiere(e.get("matiere")) for e in evals)))
    if devoirs:
        bouts.append(f"{_pluriel(len(devoirs), 'devoir')} à rendre en "
                     + ", ".join(dict.fromkeys(matiere(e.get("matiere")) for e in devoirs)))
    if a_revoir:
        bouts.append(f"{a_revoir} carte{'s' if a_revoir > 1 else ''} à revoir, environ {max(1, round(a_revoir * 12 / 60))} minutes")
    phrase = f"{libelle}, {date_longue} : " + (" ; ".join(bouts) if bouts else "rien de prévu") + "."

    lignes, controles = [], saisie.creneaux_de_controle(evals, creneaux)
    for i, c in enumerate(creneaux):
        if c.get("dispense"):
            lignes.append({"heure": f"{c['debut']:%H:%M}", "texte": "En entreprise", "genre": "entreprise"})
        else:
            statut = (c.get("statut") or "").strip()
            lignes.append({"heure": f"{c['debut']:%H:%M}", "texte": matiere(c.get("matiere")) or "Cours",
                           "detail": " · ".join(x for x in (c.get("salle"), statut) if x),
                           "genre": "annule" if c in annules else "controle" if c.get("controle")
                           or i in controles else "cours"})
    return {
        "date": jour.isoformat(), "libelle": libelle, "date_longue": date_longue, "entreprise": entreprise,
        "lignes": lignes,
        "controles": [matiere(e.get("matiere")) for e in evals],
        "devoirs": [{"matiere": matiere(e.get("matiere")), "titre": e.get("titre") or ""} for e in devoirs],
        "a_revoir": a_revoir, "phrase": phrase,
    }


def morceau_dicte(texte: str, maintenant: dt.datetime) -> str:
    """Une ligne de la note « Notes dictées » : « - lun. 07/12 19:20 : texte »."""
    t = " ".join((texte or "").split())
    m = maintenant.astimezone(PARIS)
    return f"- {JOURS[m.weekday()][:3]}. {m:%d/%m %H:%M} : {t}"
