"""Recherche globale : une seule barre (la loupe de l'en-tête) pour les cours, les notes, les révisions et les
Actualités, par les mots ET par le sens.

    « comment marche OSPF »
            │
            ├─► mots (index plein texte PostgreSQL) ──────┐
            │                                             ├─► fusion (rangs réciproques) ─► Cours · Notes · Révisions · Actualités
            └─► sens (modèle d'embeddings local, Ollama) ─┘          un résultat trouvé seulement par le sens : « proche par le sens »

Chacun voit ses éléments et ce que les autres comptes ont rendu public (cours, notes, révisions) ; les Actualités
restent celles de son propre fil. Sans modèle d'embeddings (éteint, VM saturée) : les mots seulement.
Rien ne passe par Claude : la recherche ne coûte rien sur le forfait.
"""
from claunote import comptes, db, index, ressources

# (clé de l'URL, libellé, droit du compte) : une rubrique sans le droit n'est pas cherchée
RUBRIQUES = [("cours", "Cours", "bibliotheque"), ("notes", "Notes", "notes"),
             ("revisions", "Révisions", "reviser"), ("actualites", "Actualités", "actualites")]
GENRE = {"notes": "note", "revisions": "revision", "actualites": "article"}
PAR_RUBRIQUE = 4      # résultats par rubrique dans « Tout »
MAX = 40              # résultats d'une rubrique ouverte (au-delà : préciser la recherche)
SENS_MAX = 12         # éléments trouvés seulement par le sens, par rubrique : les plus proches
# Distance cosinus au-delà de laquelle un élément n'a plus de rapport (plus strict que pour les passages des cours :
# une note ou un titre d'article est court, deux textes courts sans rapport restent « assez proches » pour le modèle)
DISTANCE_MAX = 0.5


def rubriques(compte: dict | None) -> list[tuple[str, str]]:
    """Les rubriques que ce compte peut chercher : (clé, libellé)."""
    return [(cle, nom) for cle, nom, droit in RUBRIQUES if comptes.peut(compte, droit)]


def vecteur(q: str) -> list[float] | None:
    """Le sens de la recherche, ou None (modèle absent, VM saturée, erreur) : les mots suffisent alors."""
    if not q.strip() or ressources.sature():
        return None
    try:
        return index.vecteur_question(q)
    except Exception as e:
        print(f"recherche globale : sens indisponible ({e})", flush=True)
        return None


def fusion(mots: list[int], sens: list[tuple[int, float]], distance_max: float = DISTANCE_MAX,
           sens_max: int = SENS_MAX) -> list[tuple[int, bool]]:
    """Classement unique (rangs réciproques, comme les passages des cours) : (id, trouvé seulement par le sens)."""
    scores: dict[int, float] = {}
    for rang, i in enumerate(mots):
        scores[i] = scores.get(i, 0) + 1 / (60 + rang)
    proches = [(i, d) for i, d in sens if d < distance_max]
    seuls = 0
    for rang, (i, _) in enumerate(proches):
        if i not in scores:
            if seuls >= sens_max:
                continue
            seuls += 1
        scores[i] = scores.get(i, 0) + 1 / (60 + rang)
    par_mots = set(mots)
    return [(i, i not in par_mots) for i in sorted(scores, key=lambda i: -scores[i])]


def _mots(rubrique: str, q: str, limite: int) -> list[int]:
    if rubrique == "actualites":
        articles, _ = db.articles(vue="tout", q=q, limite=limite, tri="pertinence")
        return [a["id"] for a in articles]
    return db.global_mots(GENRE[rubrique], q, limite)


def chercher(rubrique: str, q: str, v: list | None, montrer: int = MAX) -> tuple[list[dict], int]:
    """(éléments à montrer, nombre trouvé) d'une rubrique autre que les cours. Les extraits ne sont calculés que pour
    ceux qu'on montre (un extrait surligné coûte, pas un identifiant)."""
    try:
        ordre = fusion(_mots(rubrique, q, MAX), db.global_sens(GENRE[rubrique], v, MAX) if v is not None else [])
        ordre = ordre[:MAX]
        lignes = db.global_lignes(GENRE[rubrique], [i for i, _ in ordre[:montrer]], q)
    except Exception as e:   # une rubrique en panne ne casse pas les autres
        print(f"recherche globale {rubrique} impossible : {e}", flush=True)
        return [], 0
    return [{**lignes[i], "par_sens": seul} for i, seul in ordre[:montrer] if i in lignes], len(ordre)
