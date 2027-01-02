"""Index de tous les documents lus : chaque transcription est coupée en passages, pour que le chat,
les révisions et le classement local retrouvent le bon morceau du bon cours, même dans un long document.

    transcription ──► passages de ~1 200 caractères ──► PostgreSQL : recherche par les mots (toujours)
    (classé, à vérifier,   (coupés aux paragraphes,        + par le sens (pgvector + modèle d'embeddings
     hors cours)            avec un peu de recouvrement)     local d'Ollama, si présents)

Fait par le worker quand il n'a rien de plus urgent ; le sens est calculé sur la VM, sans Claude, et
seulement quand le processeur n'est pas saturé.
"""
import re

from psycopg.errors import DataException

from claunote import db, local, modele_sens, ressources

TAILLE = 1200        # caractères par passage
RECOUVREMENT = 150   # repris au début du passage suivant : une idée coupée en deux reste trouvable
LOT_VECTEURS = 32    # passages envoyés d'un coup au modèle d'embeddings


def decouper(texte: str, taille: int = TAILLE, recouvrement: int = RECOUVREMENT) -> list[str]:
    """Passages coupés aux paragraphes (ou aux phrases pour un paragraphe trop long)."""
    blocs = [b.strip() for b in re.split(r"\n\s*\n", texte or "") if b.strip()]
    morceaux: list[str] = []
    for b in blocs:
        if len(b) <= taille:
            morceaux.append(b)
            continue
        phrases, courant = re.split(r"(?<=[.!?;:])\s+|\n", b), ""
        for ph in phrases:
            if len(ph) > taille and courant:   # ce qui précède d'abord : le texte reste dans l'ordre
                morceaux.append(courant)
                courant = ""
            while len(ph) > taille:  # une « phrase » sans ponctuation (tableau, code) : coupe franche
                morceaux.append(ph[:taille])
                ph = ph[taille - recouvrement:]
            if courant and len(courant) + len(ph) + 1 > taille:
                morceaux.append(courant)
                courant = courant[-recouvrement:] + " " + ph
            else:
                courant = f"{courant} {ph}".strip()
        if courant:
            morceaux.append(courant)
    passages, courant = [], ""
    for m in morceaux:  # regroupe les petits paragraphes
        if courant and len(courant) + len(m) + 2 > taille:
            passages.append(courant)
            courant = m
        else:
            courant = f"{courant}\n\n{m}".strip()
    if courant:
        passages.append(courant)
    return passages


def pour_le_sens(doc: dict, passage: str) -> str:
    """Le passage avec le titre de son cours, comme le modèle l'attend : un passage se retrouve aussi par son sujet."""
    return modele_sens.document(doc.get("titre") or doc.get("nom"), passage)


# Vecteurs d'une autre taille que la colonne (OLLAMA_EMBED changé), refusés par la base (DataException) : on arrête
# d'en calculer jusqu'au redémarrage. Toute autre erreur (connexion perdue…) est passagère : le tour suivant réessaie.
_refus = {"dimension": False}


def indexer(limite: int = 20, arret=lambda: False) -> int:
    """Indexe les documents nouveaux ou modifiés ; renvoie combien. Le sens seulement si la VM le permet.

    Un document mis à jour sans que son texte change (rangé dans kDrive, reclassé) garde ses vecteurs :
    seuls les passages nouveaux passent par le modèle d'embeddings, le reste n'est pas recalculé.
    """
    n = 0
    for doc in db.a_indexer(limite):
        if arret():
            break
        passages = decouper(doc["transcription"])
        anciens = db.passages_existants(doc["id"])
        connus = {texte: v for texte, v in anciens if v is not None}
        if passages == [texte for texte, _ in anciens] and (len(connus) == len(set(passages)) or _refus["dimension"]):
            db.marquer_indexe(doc["id"])   # rien n'a changé dans le texte
            n += 1
            continue
        nouveaux = [p for p in dict.fromkeys(passages) if p not in connus]
        calcules = {}
        if nouveaux and not _refus["dimension"] and not ressources.sature():
            v = local.vecteurs([pour_le_sens(doc, p) for p in nouveaux])
            calcules = dict(zip(nouveaux, v)) if v else {}
        vecteurs = [connus.get(p) or calcules.get(p) for p in passages]
        try:
            db.remplacer_passages(doc["id"], passages, vecteurs if any(vecteurs) else None)
        except DataException:
            if not any(vecteurs):
                raise
            # les mots seulement, plutôt que rien
            _refus["dimension"] = True
            db.remplacer_passages(doc["id"], passages, None)
        n += 1
    return n


def vectoriser(limite: int = 128, arret=lambda: False) -> int:
    """Calcule le sens des passages indexés sans le modèle d'embeddings, ou avec l'ancien ; renvoie combien."""
    n = 0
    while n < limite and not arret() and not _refus["dimension"] and not ressources.sature():
        lot = db.passages_sans_vecteur(LOT_VECTEURS)
        if not lot:
            break
        vecteurs = local.vecteurs([pour_le_sens(p, p["texte"]) for p in lot])   # même texte que dans indexer
        if vecteurs is None:
            break
        try:
            db.poser_vecteurs([p["id"] for p in lot], vecteurs)
        except DataException:   # on garde les mots, et on ne recalcule plus ce lot à chaque tour
            _refus["dimension"] = True
            break
        n += len(lot)
    return n


_questions: dict[str, list[float]] = {}   # sens des dernières questions : une question reposée ne coûte rien
QUESTIONS_GARDEES = 256


def vecteur_question(question: str) -> list[float] | None:
    """Sens d'une question (pour chercher les passages proches) ; None sans modèle d'embeddings."""
    cle = " ".join(question.lower().split())
    if cle in _questions:
        _questions[cle] = _questions.pop(cle)   # la plus récente passe en dernier
        return _questions[cle]
    v = local.vecteurs([modele_sens.question(question)])
    if not v:
        return None
    _questions[cle] = v[0]
    while len(_questions) > QUESTIONS_GARDEES:
        _questions.pop(next(iter(_questions)))
    return v[0]


# --- Recherche globale : le sens des notes, des révisions et des articles récents --------------------------------
#
#     notes (2 min après la dernière frappe) ─┐
#     révisions prêtes                         ├─► modèle d'embeddings local ─► sens_notes / sens_revisions / sens_articles
#     articles du dernier mois ────────────────┘   (même article dans un fil en miroir : vecteur recopié, pas recalculé)

GENRES_SENS = ("note", "revision", "article")
_articles = {"apres": None, "purge": 0.0}   # dernier article vu depuis le démarrage, dernier ménage des vieux vecteurs


def vectoriser_global(limite: int = 96, arret=lambda: False) -> int:
    """Calcule le sens qui manque pour la recherche globale ; renvoie combien d'éléments ont été traités.
    Comme les passages : seulement si la VM n'est pas saturée et si le modèle d'embeddings est là."""
    import time
    if _refus["dimension"] or not db.vecteurs_possibles() or not db.sens_global_possible():
        return 0
    if time.monotonic() - _articles["purge"] > 6 * 3600:
        _articles["purge"] = time.monotonic()
        db.sens_articles_purger()
    n = 0
    for genre in GENRES_SENS:
        while n < limite and not arret() and not ressources.sature():
            if genre == "article" and _articles["apres"] is None:
                _articles["apres"] = db.sens_articles_debut()
            lot = db.sens_a_calculer(genre, LOT_VECTEURS, _articles["apres"] or 0)
            if not lot:
                break
            connus = db.sens_articles_connus([l["empreinte"] for l in lot]) if genre == "article" else {}
            # Un texte une seule fois, même présent plusieurs fois dans le lot (articles en miroir)
            a_calculer = list({l["empreinte"]: l for l in lot if l["empreinte"] not in connus}.values())
            calcules = local.vecteurs([modele_sens.document_titre_en_tete(l["texte"]) for l in a_calculer]) if a_calculer else []
            if calcules is None:          # modèle absent ou éteint : on reprendra plus tard
                return n
            par_empreinte = {**connus, **{l["empreinte"]: v for l, v in zip(a_calculer, calcules)}}
            try:
                db.sens_poser(genre, lot, [par_empreinte[l["empreinte"]] for l in lot])
            except DataException:
                _refus["dimension"] = True   # les mots seulement
                return n
            if genre == "article":
                _articles["apres"] = lot[-1]["id"]
            n += len(lot)
    return n
