"""Avant le web : ce que l'élève a déjà vu sur le sujet dans ses AUTRES matières.

Une notion se retrouve souvent ailleurs (le binaire en maths et en réseau, le RGPD en droit et en cybersécurité,
les requêtes SQL en SLAM et en maths…). Quand une fiche, un quiz ou le chat manquent de matière, l'IA lit
d'abord ces passages, puis seulement le web, puis ses propres connaissances [IA] :

    sujet ──► cours choisis (la matière) ───────────────────────────────┐
          └─► passages des autres matières (mots + sens, relus) ──► 4 docs ├─► fiche : [Dn] « vu en Maths »
                                                                       │
                                  rien d'utile ? ─► web [Wn] ─► [IA] ──┘

La recherche passe par la base au nom du compte (row-level security) : ses cours, et ceux des autres comptes
seulement s'ils sont publics et qu'il y a droit (db.partages). Rien de privé d'un autre ne sort d'ici.
Une erreur ici ne bloque jamais la fiche : elle est faite comme avant.
"""
from claunote import coherence, db

DOCS_MAX = 4             # documents d'autres matières lus en plus des cours choisis
PASSAGES_PAR_DOC = 3     # extraits de chacun (les plus proches du sujet)
CARACTERES_DOC = 4_000   # par document : la fiche reste faite d'abord avec les cours de la matière
CANDIDATS = 24           # passages cherchés avant relecture
SCORE_MIN = 0.15         # FlashRank : en dessous, le passage n'a pas vraiment de rapport avec le sujet
TYPE = "autre matière"   # dans l'en-tête du document : « (BTS1, Maths, cours — autre matière) »

CONSIGNE = """- Ses autres matières, AVANT le web : les documents dont l'en-tête finit par « autre matière » sont
  des extraits de ses cours d'AUTRES matières qui parlent du sujet (une même notion vue ailleurs, ex. le binaire
  en maths et en réseau). Si les cours de la matière ne suffisent pas, sers-t'en en priorité : avant de
  chercher sur le web, et avant de compléter avec tes connaissances [IA]. Cite-les avec leur repère [Dn] et
  dis une fois d'où ça vient (« vu en Maths [D7] »). Garde le point de vue de la matière demandée et ne
  traite pas leurs autres notions. S'ils n'apportent rien au sujet, ignore-les.
"""


def _matieres(docs: list[dict], rev: dict) -> list[str]:
    """Matières déjà lues : celle de la révision et celles des cours choisis (les notes n'en comptent pas)."""
    return list(dict.fromkeys(m for m in [rev.get("matiere")] + [d.get("matiere") for d in docs
                                                                 if int(d.get("id") or 0) > 0] if m))


def _utiles(sujet: str, passages: list[dict]) -> list[dict]:
    """Passages qui parlent vraiment du sujet, les meilleurs d'abord : relus par FlashRank (service lecture),
    sinon au moins deux mots du sujet en commun (un seul s'il n'en a qu'un) : la recherche par mots
    « a | b | c » ramène aussi ce qui n'en partage qu'un, souvent hors sujet dans une autre matière."""
    from claunote import lecture   # chargé ici : lecture tire requests et la configuration du service
    if not passages:
        return []
    try:
        scores = lecture.classer(sujet, [p.get("texte") or "" for p in passages])
    except Exception:
        scores = None
    if scores is not None:
        ordre = sorted(range(len(passages)), key=lambda i: -scores[i])
        return [passages[i] for i in ordre if scores[i] >= SCORE_MIN]
    attendus = coherence.mots(sujet)
    besoin = min(2, len(attendus))
    return [p for p in passages if besoin and len(attendus & coherence.mots(p.get("texte") or "")) >= besoin]


def _comme_documents(passages: list[dict], limite: int = DOCS_MAX) -> list[dict]:
    """Passages regroupés par document (dans l'ordre de pertinence), lus comme des cours à part entière."""
    docs: dict[int, dict] = {}
    for p in passages:
        d = docs.get(p["document_id"])
        if d is None:
            if len(docs) >= limite:
                continue
            d = docs[p["document_id"]] = {
                "id": p["document_id"], "nom": p.get("nom"), "titre": p.get("titre"), "niveau": p.get("niveau"),
                "matiere": p.get("matiere"), "type": " — ".join(x for x in (p.get("type"), TYPE) if x),
                "autre_matiere": True, "compte_id": p.get("compte_id"), "_extraits": []}
        if len(d["_extraits"]) < PASSAGES_PAR_DOC:
            d["_extraits"].append(((p.get("rang") or 0), (p.get("texte") or "").strip()))
    for d in docs.values():
        d["transcription"] = "\n[…]\n".join(t for _, t in sorted(d.pop("_extraits")) if t)[:CARACTERES_DOC]
    return [d for d in docs.values() if d["transcription"]]


def chercher(rev: dict, docs: list[dict], limite: int = DOCS_MAX) -> list[dict]:
    """Extraits de ses autres matières sur le sujet de la révision, comme des documents [Dn] en plus.

    Rien si le sujet n'a pas de mot utile, si rien d'ailleurs n'en parle vraiment, ou en cas d'erreur."""
    from claunote import index, question  # chargés ici : question importe revision
    sujet = (rev.get("sujet") or "").strip()
    requete = question.requete(sujet)
    if not requete:
        return []
    try:
        try:
            vecteur = index.vecteur_question(sujet)
        except Exception:
            vecteur = None
        deja = {int(d["id"]) for d in docs if d.get("id") is not None}
        passages = [p for p in db.chercher_passages(requete, vecteur, limite=CANDIDATS,
                                                    sauf_matieres=_matieres(docs, rev))
                    if p["document_id"] not in deja]
        return _comme_documents(_utiles(sujet, passages), limite)
    except Exception as e:
        print(f"autres matières pour « {sujet[:60]} » : {e}", flush=True)
        return []


def depuis_reperes(rev: dict) -> list[dict]:
    """Pour une modification : les cours d'autres matières déjà cités (dans les repères mais pas dans les cours
    choisis), dans l'ordre des repères, pour garder les mêmes [Dn]. Leur début, faute des extraits d'origine."""
    choisis = {int(i) for i in rev.get("doc_ids") or []}
    reperes = rev.get("reperes") or {}
    ordre = sorted((int(r[1:]), int(i)) for r, i in reperes.items()
                   if r[1:].isdigit() and int(i) > 0 and int(i) not in choisis)
    if not ordre:
        return []
    try:
        trouves = {d["id"]: d for d in db.documents([i for _, i in ordre])}
    except Exception as e:
        print(f"autres matières de la révision {rev.get('id')} illisibles : {e}", flush=True)
        return []
    return [{**trouves[i], "type": " — ".join(x for x in (trouves[i].get("type"), TYPE) if x), "autre_matiere": True,
             "transcription": (trouves[i].get("transcription") or "")[:CARACTERES_DOC]}
            for _, i in ordre if i in trouves]


def consigne(docs: list[dict]) -> str:
    """La règle « autres matières avant le web », seulement s'il y en a parmi les documents lus."""
    return CONSIGNE if any(d.get("autre_matiere") for d in docs) else ""


def cites(reperes: dict | None, doc_ids: list[int] | None, contenu: str) -> list[str]:
    """Repères [Dn] d'autres matières vraiment cités dans le support (pas seulement fournis à l'IA)."""
    choisis = {int(i) for i in doc_ids or []}
    contenu = contenu or ""
    return [r for r, i in (reperes or {}).items()
            if int(i) > 0 and int(i) not in choisis and (f"[{r}]" in contenu or f'"source": "{r}"' in contenu)]
