"""Répétition espacée des fiches : les points d'une fiche deviennent des « cartes » suivies par FSRS.

Sans IA : la fiche synthèse a déjà la bonne forme (revision.PROMPTS["fiche"]).

    fiche prête ──► extraire() ──► points
        « - **Externalité** : effet … sans compensation [D2] »  ──► recto « Externalité », verso « effet … »
        « ## n. QUESTIONS » 1. 2. … + « ## RÉPONSES » 1. 2. …     ──► recto = question, verso = réponse
    « Me tester sur cette fiche » ──► /cartes/session?paquet=<fiche> : chaque point, « À revoir » … « Facile »
    les points vus reviennent quand FSRS le dit (ceux qu'on oublie très vite) ──► rappel du jour, pastille

Les points sont rangés dans la table `cartes` (origine 'fiche', revision_id = la fiche) : même planificateur,
mêmes boutons, même session que les flashcards. Un point jamais testé ne revient pas tout seul : seuls ceux
que l'élève a déjà vus sont dans « à revoir » (db.ACTIVE). Une fiche modifiée garde la progression des points
qui n'ont pas changé (même recto), les points disparus partent (db.synchroniser_points).
"""
import re

RE_TITRE = re.compile(r"^\s{0,3}(#{2,3})\s+(.*?)\s*#*\s*$")
RE_PUCE = re.compile(r"^ {0,3}[-*+]\s+(.*)$")
RE_NUMERO = re.compile(r"^ {0,3}(\d{1,2})\s*[.)]\s+(.*)$")
# « **Mot-clé** : définition » (ou « = », « → », « — ») en début de puce
RE_TERME = re.compile(r"^\*\*(.+?)\*\*\s*(?::|=|→|—|–|-)\s*(.+)$")
RE_REPERE = re.compile(r"\s*\[(D\d+|W\d+|IA)\]")
RE_PARTIE = re.compile(r"^(?:\d+\s*[.)]\s*)?(.*)$")
SPECIALES = re.compile(r"(?:pi[eè]ges?|questions?|r[ée]ponses?|pour s'entra[iî]ner|sources? web)\b", re.I)
TERME_MAX = 90       # au-delà, ce n'est pas un mot-clé mais une phrase en gras
VERSO_MIN = 3


def _propre(texte: str) -> str:
    return re.sub(r"\s+", " ", texte).strip()


def _source(*textes: str) -> str:
    """Premier repère trouvé ([D2], [W1] ou [IA]) : il mène au cours d'origine."""
    for t in textes:
        m = RE_REPERE.search(t or "")
        if m:
            return m.group(1)
    return ""


def _sans_reperes(texte: str) -> str:
    """Texte d'un point : sans repères ni gras Markdown (le recto et le verso s'affichent en texte simple)."""
    return _propre(RE_REPERE.sub("", texte).replace("**", ""))


def _section(titre: str) -> str:
    return _propre(RE_PARTIE.match(titre.replace("**", "")).group(1))


def _zone(partie: str) -> str:
    """Partie spéciale de la fiche : 'questions', 'reponses', 'pieges', 'web' ; '' pour une partie de contenu."""
    m = SPECIALES.match(partie)
    if not m:
        return ""
    mot = m.group(0).lower()
    if mot.startswith("pi"):
        return "pieges"
    if mot.startswith("r"):
        return "reponses"
    if mot.startswith("source"):
        return "web"
    return "questions"


def extraire(contenu: str) -> list[dict]:
    """Points d'une fiche (Markdown) : [{"recto", "verso", "source"}], sans doublon de recto, dans l'ordre."""
    points, questions, reponses = [], {}, {}
    partie, sous_titre, zone, source_titre = "", "", "", ""
    dans_code = False
    dernier = None   # le dernier point ou numéro, pour coller les lignes de suite (« 1. … 2. … » sur deux lignes)
    for ligne in (contenu or "").splitlines():
        if ligne.lstrip().startswith("```"):
            dans_code = not dans_code
            dernier = None
            continue
        if dans_code:
            continue
        t = RE_TITRE.match(ligne)
        if t:
            dernier = None
            nom = _sans_reperes(_section(t.group(2)))
            if t.group(1) == "##":
                partie, sous_titre, source_titre = nom, "", _source(t.group(2))
                zone = _zone(nom)
            else:
                sous_titre, source_titre = nom, _source(t.group(2))
            continue
        if zone in ("questions", "reponses"):
            n = RE_NUMERO.match(ligne)
            cible = questions if zone == "questions" else reponses
            if n:
                cible[int(n.group(1))] = n.group(2).strip()
                dernier = (cible, int(n.group(1)))
            elif ligne.strip() and dernier and ligne.startswith((" ", "\t")):
                dernier[0][dernier[1]] += " " + ligne.strip()
            elif not ligne.strip():
                pass
            continue
        if zone in ("pieges", "web"):
            continue
        p = RE_PUCE.match(ligne)
        if p:
            m = RE_TERME.match(p.group(1).strip())
            dernier = None
            if m and len(_sans_reperes(m.group(1))) <= TERME_MAX:
                terme = _sans_reperes(m.group(1))
                verso = _sans_reperes(m.group(2))
                if len(verso) >= VERSO_MIN:
                    contexte = sous_titre or partie
                    recto = f"{terme} ({contexte})" if contexte and contexte.lower() not in terme.lower() else terme
                    points.append({"recto": recto, "verso": verso,
                                   "source": _source(m.group(2), m.group(1)) or source_titre})
                    dernier = points[-1]
        elif ligne.strip() and dernier is not None and ligne.startswith(("  ", "\t")):
            dernier["verso"] = _propre(dernier["verso"] + " " + _sans_reperes(ligne))
            if _source(ligne) and dernier["source"] in ("", source_titre):   # repère en fin de puce, ligne suivante
                dernier["source"] = _source(ligne)
        elif not ligne.strip():
            pass
        else:
            dernier = None
    for n, q in sorted(questions.items()):
        r = reponses.get(n)
        if r and _sans_reperes(q) and _sans_reperes(r):
            points.append({"recto": _sans_reperes(q), "verso": _sans_reperes(r), "source": _source(r, q)})
    vus, uniques = set(), []
    for p in points:
        cle = p["recto"].lower()
        if cle not in vus:
            vus.add(cle)
            uniques.append(p)
    return uniques
