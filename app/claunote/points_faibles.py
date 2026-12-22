"""Points faibles par notion (B4) : là où tu te trompes le plus, d'après tes quiz et tes flashcards.

    quiz corrigé ──question par question──▶ reponses_quiz ┐
    flashcard « À revoir » ─────────────────▶ revues_cartes ┴──▶ par notion (tag du cours cité, sinon son titre)
                                                                  └─▶ Réviser › « Tes points faibles »
                                                                      ├─ « Un quiz sur mes points faibles » (Opus)
                                                                      └─ rappel du jour, quand rien de plus urgent

Sans IA pour trouver les points faibles : seulement des comptes en base. L'IA ne sert qu'au quiz ciblé.
"""
import json

from claunote import db
from claunote.agent import NIVEAUX

TAUX_RAPPEL = 0.5       # le rappel du jour n'en parle qu'à partir d'une réponse sur deux ratée
NOTIONS_QUIZ = 3        # le quiz ciblé porte sur les 3 pires notions
COURS_QUIZ = 12


def lire_questions(rev: dict) -> list:
    try:
        q = json.loads(rev.get("contenu") or "[]")
    except ValueError:
        return []
    return q if isinstance(q, list) else []


def reponses_du_quiz(rev: dict, ratees: list[int], total: int) -> list[dict]:
    """Chaque question du passage : juste ou non, et le cours qu'elle cite (« source » D1 → repères de la révision)."""
    questions, reperes = lire_questions(rev), rev.get("reperes") or {}
    ratees_ = set(ratees)
    lignes = []
    for i in range(min(total, len(questions))):
        q = questions[i] if isinstance(questions[i], dict) else {}
        doc = reperes.get(str(q.get("source") or ""))
        try:
            doc_id = int(doc) if doc is not None else None
        except (TypeError, ValueError):
            doc_id = None
        lignes.append({"question": i, "juste": i not in ratees_, "doc_id": doc_id if doc_id and doc_id > 0 else None,
                       "matiere": rev.get("matiere"), "notion": rev.get("sujet") or ""})
    return lignes


def noter_quiz(compte_id: int | None, rev: dict, ratees: list[int], total: int):
    # Le quiz d'un autre compte (admin en « Tout voir ») : ce n'est pas un point faible de celui qui regarde
    if compte_id and rev.get("genre") == "quiz" and rev.get("compte_id") in (None, compte_id):
        db.reponses_quiz_noter(compte_id, rev["id"], reponses_du_quiz(rev, ratees, total))


def liste(compte_id: int, limite: int = 8) -> list[dict]:
    return [{**p, "taux": round(100 * p["ratees"] / p["reponses"])} for p in db.points_faibles(compte_id, limite=limite)]


def noter_question(compte_id: int, rev: dict, i: int, juste: bool):
    """Une seule question du quiz (session de 10 minutes), notée comme dans un passage entier."""
    db.reponses_quiz_noter(compte_id, rev["id"],
                           [l for l in reponses_du_quiz(rev, [] if juste else [i], i + 1) if l["question"] == i])


def noter_schema(compte_id: int, rev: dict, ratees: int, total: int):
    """Schéma à trous d'une fiche : chaque légende compte comme une réponse sur le sujet de la fiche (sur son cours,
    quand elle n'en a qu'un)."""
    doc_ids = rev.get("doc_ids") or []
    db.reponses_quiz_noter(compte_id, rev["id"], [
        {"question": i, "juste": i >= ratees, "doc_id": doc_ids[0] if len(doc_ids) == 1 else None,
         "matiere": rev.get("matiere"), "notion": rev.get("sujet") or ""} for i in range(total)])


def questions_a_refaire(compte_id: int, limite: int = 15) -> list[dict]:
    """Questions ratées la dernière fois, celles des points faibles d'abord (dans l'ordre des pires notions)."""
    rang = {d: r for r, p in reversed(list(enumerate(liste(compte_id)))) for d in p["doc_ids"]}
    return sorted(db.questions_ratees(compte_id), key=lambda q: rang.get(q["doc_id"], len(rang)))[:limite]


def pour_rappel(compte_id: int) -> tuple[str, str, str] | None:
    """(titre, texte, page) pour le rappel du jour, si un point faible net ressort."""
    pires = [p for p in liste(compte_id, 1) if p["taux"] >= TAUX_RAPPEL * 100]
    if not pires:
        return None
    p = pires[0]
    ou = f" en {p['matiere']}" if p["matiere"] else ""
    return (f"Point faible : {p['notion']}",
            f"{p['ratees']} réponse{'s' if p['ratees'] > 1 else ''} ratée{'s' if p['ratees'] > 1 else ''} sur "
            f"{p['reponses']}{ou} ces dernières semaines : un petit quiz ciblé ?", "/reviser#points-faibles")


def _cours_des_matieres(pires: list[dict]) -> list[int]:
    """Cours qui parlent de ces notions, sinon les derniers de leur matière (année la plus récente)."""
    annees = {}
    for c in db.niveaux_matieres_comptes():
        if c["niveau"] in NIVEAUX and NIVEAUX.index(c["niveau"]) >= NIVEAUX.index(annees.get(c["matiere"], c["niveau"])):
            annees[c["matiere"]] = c["niveau"]
    ids = [i for p in pires if p["matiere"] in annees
           for i in db.choisir_documents(annees[p["matiere"]], p["matiere"], p["notion"])
           or db.choisir_documents(annees[p["matiere"]], p["matiere"])]
    return list(dict.fromkeys(ids))[:COURS_QUIZ]


def creer_quiz(compte_id: int) -> int | None:
    """Un quiz sur les pires notions, avec leurs cours ; None s'il n'y a pas de point faible."""
    pires = liste(compte_id, NOTIONS_QUIZ)
    if not pires:
        return None
    doc_ids = list(dict.fromkeys(d for p in pires for d in p["doc_ids"]))[:COURS_QUIZ]
    if not doc_ids:   # ratées sur des questions sans cours cité (complément de l'IA, web, note) : ceux de la matière
        doc_ids = _cours_des_matieres(pires)
    if not doc_ids:
        return None
    notions = ", ".join(p["notion"] for p in pires)
    consigne = ("Quiz ciblé sur les points faibles de l'élève (questions qu'il rate le plus souvent) : "
                + "; ".join(f"« {p['notion']} »" + (f" ({p['matiere']})" if p["matiere"] else "")
                            + f", {p['ratees']} ratée(s) sur {p['reponses']}" for p in pires)
                + ". Pose des questions variées sur ces notions précises, de la plus simple à la plus piégeuse, "
                  "avec une explication claire pour chacune.")
    return db.creer_revision("quiz", f"Points faibles : {notions}", doc_ids, consigne=consigne)
