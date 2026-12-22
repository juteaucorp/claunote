"""Fonctionnalités du site, allumées ou coupées par l'admin pour toute l'installation.

    Réglages › Configuration du site › Fonctionnalités ──► etat « fonctions_coupees » (liste JSON, vide = tout allumé)
                                                        │
    comptes.peut(compte, droit) ◄───────────────────────┘  un droit d'une fonction coupée : refusé à TOUS, admin compris
        └─► onglets, menus, recherche, pastilles, notifications, IA, hors ligne, page d'accueil… (tout passe par peut)
    site : une adresse d'une fonction coupée répond 404 (comme si elle n'existait pas)
    worker : plus de relevé d'Actualités, plus de Pronote, plus d'analyse des dépôts, plus de révisions en file

Couper ne supprime RIEN : les données restent en base et sur kDrive, et les droits des comptes ne bougent pas.
On rallume : tout revient tel quel (les travaux en file repartent).

Les Révisions s'appuient sur les Cours (une fiche, un quiz, une campagne part toujours de cours classés) :
couper les Cours coupe aussi les Révisions.
"""
import json
import time

from claunote import db

# clé : (nom, ce que ça couvre, droits des comptes qu'elle porte)
FONCTIONS = {
    "actualites": ("Actualités", "Fil d'actualités, alertes, L'essentiel du jour", ("actualites", "essentiel")),
    "scolarite": ("Scolarité", "Contrôles et devoirs, Pronote : emploi du temps, notes, alertes de cours modifiés", ("agenda",)),
    "cours": ("Cours", "Déposer, ranger et lire ses cours", ("bibliotheque", "deposer", "organiser")),
    "notes": ("Notes", "Prise de notes par matière ou par cours", ("notes",)),
    "revisions": ("Révisions", "Fiches, quiz, campagnes, flashcards, oral, duels, questions à l'IA", ("reviser",)),
}
# Une fonction qui ne marche pas sans une autre : coupée avec elle
DEPEND_DE = {"revisions": "cours"}
CLE = "fonctions_coupees"
_DROIT_FONCTION = {d: f for f, (_, _, droits) in FONCTIONS.items() for d in droits}

_cache: dict = {"le": float("-inf"), "coupees": frozenset()}
CACHE_S = 2.0


def coupees_choisies() -> set[str]:
    """Ce que l'admin a coupé lui-même (sans les dépendances). Jamais d'erreur : base illisible = tout allumé."""
    try:
        brut = json.loads(db.etat_valeur(CLE) or "[]")
    except Exception:
        return set()
    return {f for f in brut if f in FONCTIONS} if isinstance(brut, list) else set()


def coupees() -> frozenset[str]:
    """Fonctions coupées, dépendances comprises (Cours coupé ⇒ Révisions coupées)."""
    if time.monotonic() - _cache["le"] < CACHE_S:
        return _cache["coupees"]
    choisies = coupees_choisies()
    tout = frozenset(choisies | {f for f, dep in DEPEND_DE.items() if dep in choisies})
    _cache.update(le=time.monotonic(), coupees=tout)
    return tout


def oublier():
    _cache["le"] = float("-inf")


def active(fonction: str) -> bool:
    return fonction not in coupees()


def droit_coupe(droit: str | None) -> bool:
    """Ce droit appartient-il à une fonction coupée ?"""
    f = _DROIT_FONCTION.get(droit or "")
    return f is not None and f in coupees()


def droits_coupes() -> set[str]:
    return {d for d, f in _DROIT_FONCTION.items() if f in coupees()}


def enregistrer(actives: list[str] | set[str]):
    """Les fonctions cochées restent allumées, les autres sont coupées. Aucune donnée touchée."""
    coupe = sorted(f for f in FONCTIONS if f not in set(actives))
    db.etat_ecrire(CLE, json.dumps(coupe))
    oublier()
    return coupe
