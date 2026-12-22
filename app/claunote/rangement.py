"""Où ranger un document dans kDrive, et sous quel nom."""
import re
import unicodedata
from pathlib import PurePosixPath

from claunote.agent import SEUIL_CONFIANCE, Analyse
A_VERIFIER = ["a-verifier"]
HORS_COURS = ["hors-cours"]


def est_classe(a: Analyse) -> bool:
    return a.confiance >= SEUIL_CONFIANCE and bool(a.niveau and a.matiere and a.type)


def dossier(niveau: str, matiere: str, type_: str) -> list[str]:
    """Chemin sous Etudes/ : archives/<niveau>/<matière>/<type>."""
    return ["archives", niveau, matiere, type_]


def dossier_doc(doc: dict) -> list[str]:
    """Dossier kDrive d'un document d'après son statut et son classement."""
    if doc["statut"] == "hors_cours":
        return HORS_COURS
    if doc["statut"] == "classe" and doc["niveau"] and doc["matiere"] and doc["type"]:
        return dossier(doc["niveau"], doc["matiere"], doc["type"])
    return A_VERIFIER


def slug(texte: str) -> str:
    t = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:60]


def nouveau_nom(a: Analyse, nom_actuel: str) -> str:
    """`2025-11-04_suites-geometriques.pdf` ; garde le nom actuel si pas de titre."""
    ext = PurePosixPath(nom_actuel).suffix.lower()
    base = slug(a.titre or "") or slug(PurePosixPath(nom_actuel).stem) or "document"
    return f"{a.date.isoformat()}_{base}{ext}" if a.date else f"{base}{ext}"


# Écritures courantes des années du découpage d'origine (comparées sans accents ni majuscules), en plus de
# celles tirées du cursus ; seulement pour les années que le cursus contient
_NIVEAUX_DOSSIER = [
    (r"bts\D{0,8}1(?!\d)|\b1\s*(ere|re)?\s*annee\s*(de\s*)?bts|sio\s*1(?!\d)", "BTS1"),
    (r"bts\D{0,8}2(?!\d)|\b2\s*(eme|e)?\s*annee\s*(de\s*)?bts|sio\s*2(?!\d)", "BTS2"),
    (r"terminale|\btle\b|\bterm\b", "Terminale"),
    (r"premiere|\b1\s*(ere|re)\b", "Première"),
    (r"seconde|\b2\s*(nde|de)\b", "Seconde"),
    (r"\b3\s*(e|eme)\b|troisieme", "3e"),
    (r"\b4\s*(e|eme)\b|quatrieme", "4e"),
    (r"\b5\s*(e|eme)\b|cinquieme", "5e"),
    (r"\b6\s*(e|eme)\b|sixieme", "6e"),
]
# « Première guerre mondiale », « 3e trimestre » : un rang dans le cours, pas une année d'étude
_RANG = re.compile(r"\b(premiere|seconde|(deux|trois|quatr|cinqu|six)ieme|\d+\s*(ere|re|nde|de|eme|e))\s+"
                   r"(guerres?|trimestres?|semestres?|periodes?|parties?|sessions?|seances?|semaines?|chapitres?|lecons?|"
                   r"themes?|sequences?|republiques?|revolutions?)\b")


def niveau_depuis_dossier(dossiers: list[str]) -> str | None:
    """Année d'étude lue dans les noms de dossiers : l'année choisie au dépôt (premier dossier, exactement un code du
    cursus), sinon le plus profond d'abord : codes, libellés et autres noms des années du cursus (cursus.py), puis les
    écritures courantes ci-dessus pour les années qui y sont."""
    from claunote import cursus
    codes = set(cursus.codes())
    if dossiers and dossiers[0] in codes:
        return dossiers[0]
    motifs = cursus.motifs() + [(m, n) for m, n in _NIVEAUX_DOSSIER if n in codes]
    for nom in reversed(dossiers):
        texte = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().lower()
        texte = _RANG.sub(" ", re.sub(r"[_\-.]+", " ", texte))
        # L'écriture la plus longue gagne : « 1ère année BTS » est BTS1, pas Première (« 1ère »)
        trouves = [(len(m.group(0)), -i, niveau) for i, (motif, niveau) in enumerate(motifs)
                   if (m := re.search(motif, texte))]
        if trouves:
            return max(trouves)[2]
    return None
