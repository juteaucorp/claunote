"""Tags des cours : quelques thèmes par document (« Réseau », « VPN », « Droit », « Management »…) pour distinguer
les cours d'une matière qui en a beaucoup, et viser juste dans les révisions, le chat et la recherche.

- Posés par l'IA (Haiku, tâche « tags ») matière par matière : elle reçoit les cours encore sans tags (titre,
  chapitre, mots-clés, résumé) et le vocabulaire déjà utilisé dans la matière, pour garder les mêmes mots.
  Le worker le fait tout seul pour les comptes qui ont le forfait Claude (voir worker.etiqueter_en_attente).
- Modifiables à la main sur la page du cours (ils ne sont alors plus jamais remplacés par l'IA), renommés,
  fusionnés ou retirés pour toute une matière depuis sa liste de cours.
- Servent ensuite : choisir les cours d'une révision quand le sujet nomme un tag (db.choisir_documents), mettre
  en avant les passages des cours du bon thème dans le chat (db.chercher_passages), dire à l'IA le thème de
  chaque cours ([D1] … · tags : VPN), filtrer une matière par tag (/liste), cocher tous les cours d'un tag.
"""
import json
import re
import tempfile
import unicodedata
from pathlib import Path

MAX_PAR_DOC = 4        # tags d'un cours
LONGUEUR_MAX = 30      # caractères d'un tag
LOT = 60               # cours envoyés à l'IA en un appel (une matière en plusieurs appels si besoin)

PROMPT = """Tu ranges les cours d'un élève par thèmes. Matière : « {matiere} » ({niveau}).
Sur l'entrée : la liste des cours de cette matière encore sans thème (id, titre, chapitre, mots-clés, résumé){vocab}

Donne à chaque cours 1 à 3 tags : des thèmes courts (1 à 3 mots) qui le distinguent des AUTRES cours de la même
matière, comme les rayons d'une bibliothèque. Exemples en informatique : Réseau, Cybersécurité, VPN, Routage,
Droit, Management, Base de données, Linux, Windows Server, Virtualisation. Exemples ailleurs : Probabilités,
Suites, Révolution française, Génétique.
Règles :
- un vocabulaire COURT pour toute la matière (4 à 15 tags au total), les mêmes mots d'un cours à l'autre ;
  reprends en priorité les tags déjà utilisés, avec la même orthographe ;
- un tag plus large d'abord (« Réseau »), puis au besoin un plus précis (« VPN ») ;
- jamais le nom de la matière elle-même, ni le type (cours, TP, exercices), ni une date ;
- sigles en majuscules (VPN, DNS, RGPD), sinon une majuscule au début seulement.
Réponds UNIQUEMENT avec un objet JSON, sans texte autour : {{"tags": {{"<id>": ["Tag", "Tag"], ...}}}}"""


def cle(tag: str) -> str:
    """Forme de comparaison : sans accents, minuscules, espaces simples (« Réseau » = « reseau »)."""
    t = unicodedata.normalize("NFKD", tag or "")
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", t).strip().lower()


DIESE = r"(?<!\b[A-Za-z])#"   # un « # » qui n'est pas celui de C# ou F#


def propre(tag) -> str | None:
    """Un tag lisible : sans # ni ponctuation autour, une majuscule au début (les sigles restent en majuscules)."""
    if not isinstance(tag, str):
        return None
    t = re.sub(r"\s+", " ", tag).strip().strip(",;.:!?\"'«»()[]{}").lstrip("# ")
    t = re.sub(rf"{DIESE}+$", "", t).strip(" ,;.:!?\"'«»()[]{}")
    if not t or len(t) > LONGUEUR_MAX or not re.search(r"\w", t):
        return None
    return t[0].upper() + t[1:]


def nettoyer(tags, vocab: list[str] | None = None, matiere: str | None = None, maximum: int = MAX_PAR_DOC) -> list[str]:
    """Tags sans doublons (même clé), au plus `maximum` ; un tag déjà connu garde l'orthographe du vocabulaire ;
    le nom de la matière n'est pas un tag (il ne distingue rien)."""
    connus = {cle(v): v for v in vocab or []}
    vus, sortie = {cle(matiere)} if matiere else set(), []
    for t in tags or []:
        t = propre(t)
        if t is None:
            continue
        k = cle(t)
        if k in vus:
            continue
        vus.add(k)
        sortie.append(connus.get(k, t))
        if len(sortie) >= maximum:
            break
    return sortie


def depuis_saisie(texte: str) -> list[str]:
    """« Réseau, VPN ; #Droit » → ['Réseau', 'VPN', 'Droit'] (champ de la page du cours)."""
    return nettoyer(re.split(rf"(?:[,;\n]|{DIESE})+", texte or ""), maximum=8)


def _mots(texte: str) -> str:
    """Les mots d'un texte, « C++ » et « C# » entiers, sans l'article élidé (« c'est » ne parle pas de C)."""
    return " " + " ".join(re.findall(r"\w+(?:(?:\+\+|#)(?!\w))?", re.sub(r"\b\w['’]", " ", cle(texte)))) + " "


def dans_texte(texte: str, vocab) -> list[str]:
    """Tags du vocabulaire écrits dans un texte (sujet d'une révision, question du chat), mots entiers, sans
    tenir compte des accents ni des majuscules. Les plus longs d'abord (« Windows Server » avant « Windows »)."""
    t = _mots(texte)
    trouves = []
    for v in sorted({v for v in vocab if v}, key=lambda v: -len(v)):
        k = _mots(v)
        if k.strip() and k in t:
            trouves.append(v)
    return trouves


def entree(docs: list[dict]) -> str:
    """Les cours à étiqueter, une ligne chacun (l'IA n'a pas besoin des transcriptions)."""
    lignes = []
    for d in docs:
        morceaux = [f"id {d['id']}", d.get("titre") or d.get("nom") or ""]
        if d.get("chapitre") and d["chapitre"] != d.get("titre"):
            morceaux.append(f"chapitre : {d['chapitre']}")
        if d.get("type"):
            morceaux.append(d["type"])
        if d.get("mots_cles"):
            morceaux.append("mots-clés : " + ", ".join(list(d["mots_cles"])[:8]))
        if d.get("resume"):
            morceaux.append("résumé : " + re.sub(r"\s+", " ", d["resume"])[:300])
        lignes.append(" · ".join(m for m in morceaux if m))
    return "\n".join(lignes)


def prompt(niveau: str | None, matiere: str, vocab: list[tuple[str, int]]) -> str:
    deja = ("\net, ci-dessous, les tags déjà utilisés dans cette matière (avec leur nombre de cours) :\n"
            + ", ".join(f"{t} ({n})" for t, n in vocab[:40])) if vocab else "."
    return PROMPT.format(matiere=matiere, niveau=niveau or "année inconnue", vocab=deja)


def lire(texte: str, ids: list[int], vocab: list[str], matiere: str | None = None) -> dict[int, list[str]]:
    """{id: tags} pour les cours demandés seulement ; une réponse sans JSON lève ErreurAgent (modèle au-dessus)."""
    from claunote.agent import ErreurAgent
    debut, fin = texte.find("{"), texte.rfind("}")
    try:
        d = json.loads(texte[debut:fin + 1]) if debut >= 0 else None
    except (json.JSONDecodeError, ValueError) as e:
        raise ErreurAgent(f"JSON invalide : {e}") from e
    if not isinstance(d, dict) or not isinstance(d.get("tags"), dict):
        raise ErreurAgent("réponse sans tags")
    attendus, sortie = set(ids), {}
    vocab = list(vocab)
    for k, v in d["tags"].items():
        try:
            i = int(str(k).strip().removeprefix("id").strip())
        except ValueError:
            continue
        if i in attendus and isinstance(v, list):
            sortie[i] = nettoyer(v, vocab, matiere, maximum=3)
            vocab += sortie[i]   # un tag inventé pour un cours garde la même orthographe pour les suivants
    return sortie


def proposer(niveau: str | None, matiere: str, docs: list[dict], vocab: list[tuple[str, int]]) -> dict[int, list[str]]:
    """Un appel à Claude (forfait du compte en cours) pour un lot de cours d'une matière."""
    from claunote.agent import demander
    noms = [t for t, _ in vocab]
    with tempfile.TemporaryDirectory() as vide:
        tags, _ = demander("tags", prompt(niveau, matiere, vocab), Path(vide),
                           lire=lambda t: lire(t, [d["id"] for d in docs], noms, matiere),
                           entree=entree(docs)[:40_000], timeout=300)
    return tags
