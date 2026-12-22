"""Contrôle qui approche : ce qui est déjà prêt pour le réviser, avant de proposer une nouvelle fiche.

    Réviser, Scolarité › « Réviser » ──► /reviser/controle/<id> ──► la fiche, le quiz, les flashcards et les cours de la matière
                                                              └──► « Nouvelle fiche » (POST /agenda/preparer), seulement si on la demande

La recherche se fait par matière : le support proposé peut porter sur un autre chapitre. Celui du sujet du contrôle passe
d'abord, puis celui de l'année en cours, puis le plus récent ; la page montre toujours son titre.
"""
from rapidfuzz import fuzz

from claunote import db, pronote
from claunote.agent import NIVEAUX

GENRES = ("fiche", "quiz", "cartes")


def _du_sujet(sujet: str, titre: str) -> bool:
    """« VLAN » et « Réseaux : VLAN et trunk » : oui ; sans sujet connu (« DS n° 2 »), jamais."""
    s = pronote.normaliser(sujet)
    return bool(s) and fuzz.token_set_ratio(s, pronote.normaliser(titre)) >= 85


def rassembler(ev: dict) -> dict:
    """{matiere, niveau, nb_cours, prevue (celle préparée pour ce contrôle), fiche, quiz, cartes} ; None là où rien n'existe."""
    cours = db.niveaux_matieres()
    matiere = pronote.trouver_matiere(ev["matiere"], sorted({r["matiere"] for r in cours}))
    niveau = pronote.niveau_actuel(cours, matiere, NIVEAUX) if matiere else None
    # Sans cours classé, il peut quand même avoir des supports de cette matière (cours publics d'un autre, cartes à la main)
    nom = matiere or pronote.trouver_matiere(ev["matiere"], db.matieres_revisions())
    sujet = pronote.sujet_evaluation(ev)
    lignes = db.supports_prets(nom, GENRES) if nom else []
    choix = {g: max((r for r in lignes if r["genre"] == g), default=None,
                    key=lambda r: (_du_sujet(sujet, r["sujet"]), r["niveau"] == niveau, r["cree_le"], r["id"])) for g in GENRES}
    prevue = db.revision(ev["revision_id"]) if ev.get("revision_id") else None
    if prevue and prevue["archive_le"]:
        prevue = None
    if prevue and prevue["statut"] == "pret" and prevue["genre"] in GENRES:   # celle de ce contrôle passe devant les autres
        choix[prevue["genre"]] = next((r for r in lignes if r["id"] == prevue["id"]), {**prevue, "nb_cartes": 0})
    return {"matiere": matiere, "nom": nom, "niveau": niveau, "prevue": prevue,
            "nb_cours": db.nb_cours_matiere(niveau, matiere) if matiere else 0, **choix}
