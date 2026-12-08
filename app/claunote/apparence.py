"""Apparence de chaque compte : thème (auto, clair, sombre) et style (Claunote, ou Vigie une fois l'easter egg trouvé).

Le style Vigie (débloqué par 10 appuis rapides sur l'onglet Actualités ; hommage à https://vigie.dix-neuf.ovh, l'outil de veille d'un ami) ne change que les couleurs
d'accent, les titres et le logo (toujours le papillon), et il est toujours en sombre (fond sombre de Claunote).
"""
import datetime as dt
import json

from claunote import db

MODES = {"auto": "Auto", "clair": "Clair", "sombre": "Sombre"}
STYLES = {"claunote": "Claunote", "vigie": "Vigie"}
# Thèmes de saison : une petite touche (pastille sur le papillon de l'en-tête, teinte légère du fond d'ambiance),
# jamais les couleurs, les cartes ni les boutons : la DA de Claunote reste la même. « auto » suit la date.
SAISONS = {"aucune": "Aucun", "auto": "Selon la date", "hiver": "Hiver", "printemps": "Printemps", "ete": "Été",
           "automne": "Automne", "noel": "Noël", "halloween": "Halloween"}
# Icône de l'appli sur l'écran d'accueil : (nom, préfixe des PNG dans static/). iOS ne la relit qu'à l'ajout sur
# l'écran d'accueil (comme status-bar-style dans base.html) : il faut retirer l'appli et la rajouter.
ICONES = {"claunote": ("Classique", "icone"), "orange": ("Orange", "icones/orange"),
          "sombre": ("Sombre", "icones/sombre"), "vigie": ("Vigie", "icones/vigie")}
# Rubriques des onglets : (nom, adresse, droit, icône, aide dans Plus). Chaque compte choisit l'ordre, celles
# qu'il garde en onglets (les autres passent dans Plus) et sa page d'accueil.
RUBRIQUES = {
    "actualites": ("Actualités", "/actualites", "actualites", "actualites", "ton fil, les alertes"),
    "cours": ("Cours", "/bibliotheque", "bibliotheque", "cours", "tes cours classés"),
    "reviser": ("Réviser", "/reviser", "reviser", "reviser", "fiches, quiz, flashcards"),
    "agenda": ("Agenda", "/agenda", "agenda", "agenda", "Pronote, contrôles"),
    "notes": ("Notes", "/notes", "notes", "notes", "tes notes par matière"),
}
ORDRE = list(RUBRIQUES)
# Onglets du téléphone : quatre (la barre du bas garde de la place) ; Notes à la place d'Agenda, qui passe dans
# Plus. Sur PC, la barre du haut montre toutes les rubriques (base.html) : Agenda y reste.
ONGLETS_DEFAUT = ["actualites", "cours", "reviser", "notes"]
NAV = 2   # version des onglets : 2 = Notes à la place d'Agenda (choix déjà enregistrés repris une fois)
DEFAUT = {"mode": "auto", "style": "claunote", "vigie": False,   # vigie : easter egg trouvé
          "saison": "aucune", "icone": "claunote",
          "onglets": ONGLETS_DEFAUT, "accueil": "", "nav": NAV}                       # accueil vide : Actualités, sinon la 1re permise


def _cle(compte_id: int) -> str:
    return f"apparence:{int(compte_id)}"


def lire(compte: dict | None, frais: bool = False) -> dict:
    """Jamais d'erreur (la page doit s'afficher) ; sans compte (pages publiques) : l'apparence par défaut.
    `frais` : lu en base à l'instant (avant de modifier et réécrire), pas dans le cache de 2 s."""
    if not compte or not compte.get("id"):
        return {**DEFAUT, "onglets": list(ONGLETS_DEFAUT), "caches": [k for k in ORDRE if k not in ONGLETS_DEFAUT],
                "saison_active": ""}
    try:
        enregistre = json.loads((db.etat_frais if frais else db.etat_valeur)(_cle(compte["id"])) or "{}")
        p = {**DEFAUT, **enregistre, "nav": enregistre.get("nav", 1) if enregistre.get("onglets") else NAV}
    except Exception:
        return {**DEFAUT, "onglets": list(ONGLETS_DEFAUT), "caches": [k for k in ORDRE if k not in ONGLETS_DEFAUT],
                "saison_active": ""}
    if p["mode"] not in MODES:
        p["mode"] = "auto"
    if p["style"] not in STYLES or (p["style"] == "vigie" and not p["vigie"]):
        p["style"] = "claunote"
    p["onglets"] = _onglets(p.get("onglets"))
    if (p.get("nav") or 1) < NAV:
        # Choix d'avant les Notes : Notes prend la place d'Agenda (une fois ; le compte peut remettre Agenda)
        if "agenda" in p["onglets"] and "notes" not in p["onglets"]:
            p["onglets"][p["onglets"].index("agenda")] = "notes"
        p["nav"] = NAV
    p["caches"] = [k for k in ORDRE if k not in p["onglets"]]
    if p["accueil"] not in RUBRIQUES:
        p["accueil"] = ""
    if p["saison"] not in SAISONS:
        p["saison"] = "aucune"
    if p["icone"] not in ICONES or (p["icone"] == "vigie" and not p["vigie"]):
        p["icone"] = "claunote"
    p["saison_active"] = saison_du_jour() if p["saison"] == "auto" else ("" if p["saison"] == "aucune" else p["saison"])
    p["theme"] = "sombre" if p["style"] == "vigie" else p["mode"]   # thème affiché ; Vigie : sombre uniquement
    return p


def saison_du_jour(jour: dt.date | None = None) -> str:
    """« Selon la date » : Halloween du 24 au 31 octobre, Noël du 1er au 26 décembre, sinon la saison (par mois)."""
    jour = jour or dt.date.today()
    if jour.month == 10 and jour.day >= 24:
        return "halloween"
    if jour.month == 12 and jour.day <= 26:
        return "noel"
    return {12: "hiver", 1: "hiver", 2: "hiver", 3: "printemps", 4: "printemps", 5: "printemps",
            6: "ete", 7: "ete", 8: "ete"}.get(jour.month, "automne")


def icone_png(p: dict, taille: int) -> str:
    """Adresse du PNG de l'icône choisie (180 : iPhone, 192/512 : manifeste)."""
    return f"/static/{ICONES.get(p.get('icone'), ICONES['claunote'])[1]}-{int(taille)}.png"


def _onglets(valeur) -> list[str]:
    """Rubriques gardées en onglets, dans l'ordre choisi ; sans doublon ni inconnue. Aucune : celles d'origine."""
    if not isinstance(valeur, list):
        return list(ONGLETS_DEFAUT)
    vus = list(dict.fromkeys(k for k in valeur if k in RUBRIQUES))
    return vus or list(ONGLETS_DEFAUT)


def _ecrire(compte_id: int, p: dict):
    db.etat_ecrire(_cle(compte_id), json.dumps({k: p[k] for k in DEFAUT}))


def enregistrer(compte: dict, mode: str, style: str, saison: str | None = None, icone: str | None = None) -> dict:
    """saison / icone à None : inchangées (anciens formulaires, page cachée de Vigie)."""
    p = lire(compte, frais=True)
    p["mode"] = mode if mode in MODES else "auto"
    p["style"] = style if style in STYLES and (style != "vigie" or p["vigie"]) else "claunote"
    if saison is not None:
        p["saison"] = saison if saison in SAISONS else "aucune"
    if icone is not None:
        p["icone"] = icone if icone in ICONES and (icone != "vigie" or p["vigie"]) else "claunote"
    _ecrire(compte["id"], p)
    return lire(compte)


def enregistrer_navigation(compte: dict, onglets: list[str], accueil: str) -> dict:
    """Onglets gardés (dans l'ordre) et page d'accueil du compte."""
    p = lire(compte, frais=True)
    p["onglets"], p["accueil"] = _onglets(onglets), accueil if accueil in RUBRIQUES else ""
    _ecrire(compte["id"], p)
    return lire(compte)


def accueil(compte: dict | None, peut) -> str | None:
    """Adresse de la page d'accueil choisie, si le compte y a droit (sinon None : le choix d'origine)."""
    cle = lire(compte)["accueil"]
    if cle and peut(compte, RUBRIQUES[cle][2]):
        return RUBRIQUES[cle][1]
    return None


def debloquer_vigie(compte: dict | None) -> bool:
    """Easter egg trouvé : le style Vigie apparaît dans Réglages → Apparence. True la première fois."""
    if not compte or not compte.get("id"):
        return False
    p = lire(compte, frais=True)
    if p["vigie"]:
        return False
    p["vigie"] = True
    _ecrire(compte["id"], p)
    return True
