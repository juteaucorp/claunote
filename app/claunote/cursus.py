"""Cursus de l'établissement : formations, années et options, définis par l'admin (Réglages › Administration › Cursus).

Claunote n'est pas réservé à un parcours : collège, lycée, bac pro, BTS, BUT, licence, master, prépa, école…
L'admin décrit les formations qu'on suit sur son installation ; tout le reste en découle.

    Admin › Cursus ──► etat « cursus » (JSON)
                           │
       formations ─────────┼──► NIVEAUX : années dans l'ordre (6e … Terminale, L1, L2, M1…), lues partout
       (nom, options,      │       (classement des documents, menus d'année, tri du plus ancien au plus récent)
        années : code,     ├──► suggestions() : « BTS SIO option SISR », « Licence Informatique »… pour chaque année
        libellé, autres    ├──► lisible() : « L2 » → « Licence Informatique, 2e année » (consignes de l'IA)
        noms)              └──► motifs() : reconnaître une année dans un nom de dossier ou une phrase (« deuxième année »)

Rien d'enregistré : DEFAUT (collège, lycée, BTS), le découpage d'avant cette page, pour ne rien casser.
Le code d'une année (« BTS1 », « L2 ») est ce qui est rangé sur chaque cours : une année qui a déjà des cours
garde son code (on peut changer son libellé) et ne peut pas être retirée.
"""
import json
import re
import time
import unicodedata
from collections.abc import Sequence

CLE = "cursus"
MAX_FORMATIONS = 30
MAX_ANNEES = 12          # par formation
MAX_OPTIONS = 40
CODE = re.compile(r"^[^\s/\\|<>\"'#?%][^/\\|<>\"'#?%]{0,19}$")   # dossier kDrive, « niveau|matière » des notes, URL


def _a(code: str, libelle: str, alias: list[str] | None = None) -> dict:
    return {"code": code, "libelle": libelle, "alias": alias or []}


# Modèles proposés à l'ajout d'une formation (l'admin peut tout changer ensuite)
MODELES = {
    "college": {"nom": "Collège", "options": [],
                "annees": [_a("6e", "6e", ["sixieme"]), _a("5e", "5e", ["cinquieme"]), _a("4e", "4e", ["quatrieme"]),
                           _a("3e", "3e", ["troisieme"])]},
    "lycee": {"nom": "Lycée général et technologique",
              "options": ["Générale", "STMG", "STI2D", "ST2S", "STL", "STD2A", "STHR", "S2TMD", "STAV"],
              "annees": [_a("Seconde", "Seconde", ["2nde"]), _a("Première", "Première", ["1ere"]),
                         _a("Terminale", "Terminale", ["tle"])]},
    "bac_pro": {"nom": "Bac professionnel", "options": [],
                "annees": [_a("2nde pro", "Seconde professionnelle"), _a("1re pro", "Première professionnelle"),
                           _a("Tle pro", "Terminale professionnelle")]},
    "cap": {"nom": "CAP", "options": [], "annees": [_a("CAP1", "1re année"), _a("CAP2", "2e année")]},
    "bts": {"nom": "BTS", "options": [], "annees": [_a("BTS1", "1re année"), _a("BTS2", "2e année")]},
    "but": {"nom": "BUT", "options": [], "annees": [_a("BUT1", "1re année"), _a("BUT2", "2e année"),
                                                   _a("BUT3", "3e année")]},
    "prepa": {"nom": "Classe préparatoire", "options": [], "annees": [_a("Prépa1", "1re année"), _a("Prépa2", "2e année")]},
    "licence": {"nom": "Licence", "options": [], "annees": [_a("L1", "1re année"), _a("L2", "2e année"),
                                                           _a("L3", "3e année")]},
    "licence_pro": {"nom": "Licence professionnelle", "options": [], "annees": [_a("LP", "Année unique")]},
    "master": {"nom": "Master", "options": [], "annees": [_a("M1", "1re année"), _a("M2", "2e année")]},
    "ingenieur": {"nom": "École d'ingénieurs", "options": [],
                  "annees": [_a("ING1", "1re année du cycle ingénieur"), _a("ING2", "2e année du cycle ingénieur"),
                             _a("ING3", "3e année du cycle ingénieur")]},
    "doctorat": {"nom": "Doctorat", "options": [], "annees": [_a("D1", "1re année"), _a("D2", "2e année"),
                                                             _a("D3", "3e année")]},
    "vide": {"nom": "", "options": [], "annees": []},
}
NOMS_MODELES = {"college": "Collège", "lycee": "Lycée général et techno", "bac_pro": "Bac pro", "cap": "CAP",
                "bts": "BTS", "but": "BUT", "prepa": "Prépa", "licence": "Licence", "licence_pro": "Licence pro",
                "master": "Master", "ingenieur": "École d'ingénieurs", "doctorat": "Doctorat", "vide": "Formation vide"}

# Ce qui existait avant cette page : mêmes codes, pour que rien ne bouge sur une installation existante
DEFAUT = {"formations": [
    {**MODELES["college"]},
    {**MODELES["lycee"], "options": ["Générale", "STMG", "STI2D", "Professionnelle"]},
    {**MODELES["bts"], "annees": [_a("BTS1", "1re année", ["bts 1", "1ere annee de bts"]),
                                  _a("BTS2", "2e année", ["bts 2", "2e annee de bts"])]},
]}


# --- Lecture (cache : la valeur brute de l'état, relue au plus toutes les 2 s par db.etat_valeur) ----------------

_cache = {"brut": object(), "cursus": None, "erreur_le": float("-inf")}   # -inf : l'horloge part de l'allumage de la VM


def _brut() -> str | None:
    if time.monotonic() - _cache["erreur_le"] < 30:   # pas de base (tests, démarrage) : DEFAUT sans réessayer
        return None
    try:
        from claunote import db
        return db.etat_valeur(CLE)
    except Exception:
        _cache["erreur_le"] = time.monotonic()
        return None


def lire() -> dict:
    brut = _brut()
    if brut == _cache["brut"] and _cache["cursus"] is not None:
        return _cache["cursus"]
    try:
        c = nettoyer(json.loads(brut)) if brut else None
    except (ValueError, TypeError):
        c = None
    c = c if c and c["formations"] else nettoyer(DEFAUT)
    _cache.update(brut=brut, cursus=c)
    return c


def enregistrer(cursus: dict) -> dict:
    from claunote import db
    c = nettoyer(cursus)
    db.etat_ecrire(CLE, json.dumps(c, ensure_ascii=False))
    _cache["brut"] = object()
    return c


def personnalise() -> bool:
    """L'admin a déjà enregistré son cursus (sinon : DEFAUT)."""
    try:
        from claunote import db
        return bool(db.etat_valeur(CLE))
    except Exception:
        return False


# --- Nettoyage ---------------------------------------------------------------------------------------------------

def _texte(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def code_valide(code: str) -> bool:
    return bool(CODE.match(code or ""))


def nettoyer(cursus: dict | None) -> dict:
    """Formations sans doublon de code d'année (le premier gagne), textes bornés, rien d'exécutable."""
    sortie, vus = [], set()
    for f in (cursus or {}).get("formations") or []:
        if not isinstance(f, dict) or len(sortie) >= MAX_FORMATIONS:
            continue
        options = list(dict.fromkeys(o for o in (_texte(o, 60) for o in f.get("options") or []) if o))[:MAX_OPTIONS]
        annees = []
        for a in f.get("annees") or []:
            if not isinstance(a, dict):
                continue
            code = _texte(a.get("code"), 20)
            if not code_valide(code) or code.casefold() in vus or len(annees) >= MAX_ANNEES:
                continue
            vus.add(code.casefold())
            alias = list(dict.fromkeys(x for x in (_texte(x, 40) for x in a.get("alias") or []) if x))[:8]
            annees.append({"code": code, "libelle": _texte(a.get("libelle"), 60) or code, "alias": alias})
        nom = _texte(f.get("nom"), 80)
        if nom or annees:
            sortie.append({"nom": nom or "Formation", "options": options, "annees": annees})
    return {"formations": sortie}


# --- Ce que le reste de Claunote lit -----------------------------------------------------------------------------

def annees() -> list[dict]:
    """Toutes les années, dans l'ordre du cursus, avec leur formation : {code, libelle, alias, formation, options}."""
    return [{**a, "formation": f["nom"], "options": f["options"]}
            for f in lire()["formations"] for a in f["annees"]]


def codes() -> list[str]:
    return [a["code"] for a in annees()]


def annee(code: str | None) -> dict | None:
    return next((a for a in annees() if a["code"] == code), None)


def lisible(code: str | None) -> str:
    """« L2 » → « Licence Informatique, 2e année » ; une année inconnue reste telle quelle."""
    a = annee(code)
    if not a:
        return code or ""
    f, l = a["formation"], a["libelle"]
    return l if not f or f.casefold() in l.casefold() else f"{f}, {l}"


def _ordinal(libelle: str) -> bool:
    """« 1re année », « 2e année du cycle ingénieur » : ne dit pas de quelle formation."""
    return bool(re.match(r"\d+\s*(re|ere|e|eme|nde)?\s+annee|annee unique", sans_accents(libelle)))


def _avec_option(base: str, option: str) -> str:
    """« Terminale » + « STMG » → « Terminale STMG » ; « BTS SIO » + « SISR » → « BTS SIO option SISR » ;
    « Licence » + « Informatique » → « Licence Informatique »."""
    if option in ("Générale", "Professionnelle", "Technologique"):
        return f"{base} {option.lower()}"
    if option.isupper() and " " in base:
        return f"{base} option {option}"
    return f"{base} {option}"


def _suggestions_annee(a: dict) -> list[str]:
    f, l = a["formation"], a["libelle"]
    # « 1re année », « Master 1 » (nomme déjà la formation) → le nom de la formation ; « Terminale » → l'année
    premier = sans_accents(f).split()[0] if sans_accents(f).split() else ""
    base = f if f and (not l or _ordinal(l) or (premier and premier in sans_accents(l).split())) else l
    if not a["options"]:
        return [base if base == f or not f or f.casefold() in base.casefold() else f"{base} ({f})"]
    return [_avec_option(base, o) for o in a["options"]]


def suggestions(code: str | None = None) -> list[str] | dict[str, list[str]]:
    """Noms de formation proposés pour une année (référentiel cherché par l'IA) : un par option.
    Sans code : {code: [...]} pour toutes les années."""
    if code is None:
        return {a["code"]: _suggestions_annee(a) for a in annees()}
    a = annee(code)
    return _suggestions_annee(a) if a else []


def toutes_les_formations() -> list[str]:
    """Pour le profil : chaque formation proposée, sans doublon, dans l'ordre du cursus."""
    return list(dict.fromkeys(s for a in annees() for s in _suggestions_annee(a)))


def pour_prompt() -> str:
    """Années possibles pour l'IA, avec ce qu'elles veulent dire : « 6e, …, L1 (Licence, 1re année), … »."""
    morceaux = []
    for a in annees():
        sens = lisible(a["code"])
        morceaux.append(a["code"] if sens in (a["code"], "") else f"{a['code']} ({sens})")
    return ", ".join(morceaux)


# --- Reconnaître une année dans un texte (dossiers, phrases) ------------------------------------------------------

def sans_accents(texte: str) -> str:
    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[_\-.]+", " ", t)


def _motif_mot(mot: str) -> str:
    """« BTS1 » → « bts ?1 » ; « Tle pro » → « tle pro » ; bornes de mot partout."""
    t = sans_accents(mot).strip()
    if not t:
        return ""
    t = re.sub(r"([a-z])(\d)", r"\1 \2", t)
    t = re.sub(r"(\d)([a-z])", r"\1 \2", t)
    morceaux = [re.escape(m) for m in t.split()]
    return r"(?<![a-z0-9])" + r"\s*".join(morceaux) + r"(?![a-z0-9])"


def motifs() -> list[tuple[str, str]]:
    """(motif, code) pour chaque année, du plus long au plus court (« 1re pro » avant « Première »)."""
    sortie = []
    for a in annees():
        mots = [a["code"], *a["alias"]]
        if a["libelle"] != a["code"] and not re.fullmatch(r"\d+\s*(re|ere|e|eme|nde)?\s*annee.*", sans_accents(a["libelle"])):
            mots.append(a["libelle"])   # « 1re année » seul ne dit pas de quelle formation
        for m in mots:
            if (motif := _motif_mot(m)):
                sortie.append((len(sans_accents(m)), motif, a["code"]))
    return [(m, c) for _, m, c in sorted(sortie, key=lambda x: -x[0])]


def trouver(texte: str) -> list[str]:
    """Codes des années nommées dans un texte, dans l'ordre du cursus."""
    t = sans_accents(texte)
    vus = {c for m, c in motifs() if re.search(m, t)}
    return [c for c in codes() if c in vus]


# --- Liste ordonnée, lue partout comme l'ancienne constante NIVEAUX ----------------------------------------------

class _Niveaux(Sequence):
    """Se comporte comme une liste (in, index, for, reversed, len, join) mais suit le cursus enregistré."""

    def _l(self) -> list[str]:
        return codes()

    def __getitem__(self, i):
        return self._l()[i]

    def __len__(self):
        return len(self._l())

    def __iter__(self):
        return iter(self._l())

    def __contains__(self, x):
        return x in self._l()

    def index(self, x, *args):
        return self._l().index(x, *args)

    def __repr__(self):
        return repr(self._l())


NIVEAUX = _Niveaux()


def rang(code: str | None) -> int:
    """Position dans le cursus ; une année inconnue (ancienne, retirée) passe avant les autres."""
    l = codes()
    return l.index(code) if code in l else -1


# --- Modifier le cursus (page Administration › Cursus) -----------------------------------------------------------

class Refus(ValueError):
    """Modification refusée : le message est montré tel quel à l'admin."""


def texte_annees(f: dict) -> str:
    """Une ligne par année : « L1 = 1re année ; première année, licence 1 »."""
    lignes = []
    for a in f["annees"]:
        ligne = a["code"] + (f" = {a['libelle']}" if a["libelle"] != a["code"] else "")
        if a["alias"]:
            ligne += " ; " + ", ".join(a["alias"])
        lignes.append(ligne)
    return "\n".join(lignes)


def lire_annees(texte: str) -> list[dict]:
    annees = []
    for n, ligne in enumerate((texte or "").splitlines(), 1):
        if not ligne.strip():
            continue
        ligne, _, alias = ligne.partition(";")
        code, _, libelle = ligne.partition("=")
        code = _texte(code, 40)
        if not code_valide(code) or len(code) > 20:
            raise Refus(f"Ligne {n} : « {code[:40]} » ne peut pas servir de code d'année (20 caractères au plus, "
                        "sans / \\ | # ? % < > ni guillemets).")
        annees.append({"code": code, "libelle": _texte(libelle, 60) or code,
                       "alias": [x for x in (_texte(x, 40) for x in alias.split(",")) if x]})
    if len(annees) > MAX_ANNEES:
        raise Refus(f"{MAX_ANNEES} années au plus par formation.")
    return annees


def _options(texte: str) -> list[str]:
    return list(dict.fromkeys(o for o in (_texte(o, 60) for o in re.split(r"[\n,]", texte or "")) if o))[:MAX_OPTIONS]


def _verifier(formations: list[dict], avant: list[dict], utilises: dict[str, int]):
    """Codes uniques ; une année qui a des données ne disparaît pas."""
    vus = {}
    for f in formations:
        for a in f["annees"]:
            cle = a["code"].casefold()
            if cle in vus:
                raise Refus(f"L'année « {a['code']} » existe déjà dans « {vus[cle]} » : chaque année a son code.")
            vus[cle] = f["nom"]
    restants = {a["code"] for f in formations for a in f["annees"]}
    perdus = sorted(a["code"] for f in avant for a in f["annees"]
                    if a["code"] not in restants and utilises.get(a["code"]))
    if perdus:
        details = ", ".join(f"{c} ({utilises[c]} élément{'s' if utilises[c] > 1 else ''})" for c in perdus)
        raise Refus(f"Impossible de retirer ou de recoder {details} : des cours, notes ou fiches y sont rangés. "
                    "Tu peux changer son libellé, pas son code.")


def _avec(formations: list[dict], utilises: dict[str, int]) -> dict:
    avant = lire()["formations"]
    _verifier(formations, avant, utilises)
    return enregistrer({"formations": formations})


def repere(f: dict) -> str:
    """Ce qui distingue une formation des autres : son nom et ses codes d'année (uniques dans le cursus)."""
    return " · ".join([f["nom"], *(a["code"] for a in f["annees"])])


def verifier_repere(i: int | None, attendu: str | None):
    """La page désigne une formation par sa position : après un double envoi ou dans un autre onglet, ce n'est plus la
    même. Sans repère (page ouverte avant cette version) : rien à comparer."""
    fs = lire()["formations"]
    if attendu is not None and not (0 <= i < len(fs) and repere(fs[i]) == attendu):
        raise Refus("Le cursus a changé entre-temps (double clic ou autre onglet) : vérifie-le ci-dessous, puis recommence.")


def modifier(i: int, nom: str, options: str, annees_texte: str, utilises: dict[str, int]) -> dict:
    fs = [dict(f) for f in lire()["formations"]]
    if not 0 <= i < len(fs):
        raise Refus("Cette formation n'existe plus : recharge la page.")
    if not _texte(nom, 80):
        raise Refus("Donne un nom à la formation.")
    fs[i] = {"nom": _texte(nom, 80), "options": _options(options), "annees": lire_annees(annees_texte)}
    return _avec(fs, utilises)


def _code_libre(code: str, pris: set[str]) -> str:
    if code.casefold() not in pris:
        return code
    n = 2
    while f"{code}-{n}".casefold() in pris:
        n += 1
    return f"{code}-{n}"


def ajouter(modele: str, utilises: dict[str, int]) -> dict:
    if modele not in MODELES:
        raise Refus("Modèle inconnu.")
    fs = lire()["formations"]
    if len(fs) >= MAX_FORMATIONS:
        raise Refus(f"{MAX_FORMATIONS} formations au plus.")
    pris = {a["code"].casefold() for f in fs for a in f["annees"]}
    m = MODELES[modele]
    annees = []
    for a in m["annees"]:   # deux BTS : « BTS1 » puis « BTS1-2 », à renommer
        code = _code_libre(a["code"], pris)
        pris.add(code.casefold())
        annees.append({**a, "code": code})
    nouvelle = {"nom": m["nom"] or "Nouvelle formation", "options": list(m["options"]), "annees": annees}
    return _avec([*fs, nouvelle], utilises)


def deplacer(i: int, sens: int, utilises: dict[str, int]) -> dict:
    fs = list(lire()["formations"])
    j = i + (1 if sens > 0 else -1)
    if not (0 <= i < len(fs) and 0 <= j < len(fs)):
        return lire()
    fs[i], fs[j] = fs[j], fs[i]
    return _avec(fs, utilises)


def supprimer(i: int, utilises: dict[str, int]) -> dict:
    fs = list(lire()["formations"])
    if not 0 <= i < len(fs):
        raise Refus("Cette formation n'existe plus : recharge la page.")
    if len(fs) == 1:
        raise Refus("Garde au moins une formation.")
    del fs[i]
    return _avec(fs, utilises)
