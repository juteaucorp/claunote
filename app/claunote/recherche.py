"""Recherche globale : une seule barre (la loupe de l'en-tête) pour les cours, les notes, les révisions et les
Actualités, par les mots ET par le sens.

    « comment marche OSPF »
            │
            ├─► mots (index plein texte PostgreSQL) ──────┐
            │                                             ├─► fusion (le sens d'abord) ───► Cours · Notes · Révisions · Actualités
            └─► sens (modèle d'embeddings local, Ollama) ─┘          un résultat trouvé seulement par le sens : « proche par le sens »

Chacun voit ses éléments et ce que les autres comptes ont rendu public (cours, notes, révisions) ; les Actualités
restent celles de son propre fil. Sans modèle d'embeddings (éteint, VM saturée) : les mots seulement.
Rien ne passe par Claude : la recherche ne coûte rien sur le forfait.
"""
from claunote import comptes, db, index, modele_sens, ressources

# (clé de l'URL, libellé, droit du compte) : une rubrique sans le droit n'est pas cherchée
RUBRIQUES = [("cours", "Cours", "bibliotheque"), ("notes", "Notes", "notes"),
             ("revisions", "Révisions", "reviser"), ("actualites", "Actualités", "actualites")]
GENRE = {"notes": "note", "revisions": "revision", "actualites": "article"}
PAR_RUBRIQUE = 4      # résultats par rubrique dans « Tout »
MAX = 40              # résultats d'une rubrique ouverte (au-delà : préciser la recherche)
SENS_MAX = 12         # éléments trouvés seulement par le sens, par rubrique : les plus proches
DISTANCE_MAX = modele_sens.DISTANCE_COURTS   # au-delà, un élément trouvé par le sens n'a plus de rapport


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
    """Classement unique, comme les passages des cours (modele_sens.py) : le sens d'abord, les mots départagent.
    `sens` : (id, distance), ceux trouvés par les mots compris. Renvoie (id, trouvé seulement par le sens)."""
    distances = dict(sens)
    notes = {i: (modele_sens.SIMILITUDE_INCONNUE if i not in distances else 1 - distances[i])
             + modele_sens.POIDS_MOTS * (1 - rang / len(mots)) for rang, i in enumerate(mots)}
    par_mots = set(notes)
    seuls = [(d, i) for i, d in sens if d < distance_max and i not in par_mots]
    notes.update({i: 1 - d for d, i in sorted(seuls)[:sens_max]})
    return [(i, i not in par_mots) for i in sorted(notes, key=lambda i: -notes[i])]


def _mots(rubrique: str, q: str, limite: int) -> list[int]:
    if rubrique == "actualites":
        articles, _ = db.articles(vue="tout", q=q, limite=limite, tri="pertinence")
        return [a["id"] for a in articles]
    return db.global_mots(GENRE[rubrique], q, limite)


def chercher(rubrique: str, q: str, v: list | None, montrer: int = MAX) -> tuple[list[dict], int]:
    """(éléments à montrer, nombre trouvé) d'une rubrique autre que les cours. Les extraits ne sont calculés que pour
    ceux qu'on montre (un extrait surligné coûte, pas un identifiant)."""
    try:
        mots = _mots(rubrique, q, MAX)
        ordre = fusion(mots, db.global_sens(GENRE[rubrique], v, MAX, mots) if v is not None else [])
        ordre = ordre[:MAX]
        lignes = db.global_lignes(GENRE[rubrique], [i for i, _ in ordre[:montrer]], q)
    except Exception as e:   # une rubrique en panne ne casse pas les autres
        print(f"recherche globale {rubrique} impossible : {e}", flush=True)
        return [], 0
    return [{**lignes[i], "par_sens": seul} for i, seul in ordre[:montrer] if i in lignes], len(ordre)
