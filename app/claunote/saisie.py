"""Contrôles et devoirs ajoutés à la main dans Scolarité, avec ou sans Pronote.

    Scolarité › Ajouter ──► pronote_evenements, id « main:<uuid> »
    synchro Pronote     ──► pronote_evenements, id « cours:… » ou « devoir:… » (elle n'efface que ces préfixes)
                                     │
             db.evenements_a_venir, evenements_entre… ──► fondre() ──► agenda, Réviser, rappel, Siri, programme

Même contrôle des deux côtés (même matière, même jour) : une seule ligne, celle de la personne, avec l'heure de Pronote,
son texte (clé « pronote ») et la fiche déjà préparée. La fusion se fait à la lecture, rien n'est réécrit : si
Pronote retire le sien, ou si la personne supprime sa saisie, l'autre reste intact.
"""
import datetime as dt
import re
import uuid

from rapidfuzz import fuzz

from claunote import db, pronote
from claunote import matieres as matieres_

PREFIXE = "main:"
GENRES = {"evaluation": "Contrôle", "devoir": "Devoir"}
JOURS_MAX = 400           # au-delà, c'est une faute de frappe dans l'année
TAILLES = {"matiere": 80, "titre": 120, "description": 2000}
IDENT = re.compile(r"[0-9a-f]{32}")


class SaisieInvalide(Exception):
    """Champ à corriger : message pour la personne, et nom du champ."""
    def __init__(self, message: str, champ: str):
        super().__init__(message)
        self.champ = champ


def a_la_main(e: dict) -> bool:
    return str(e.get("id") or "").startswith(PREFIXE)


def finie(e: dict) -> bool:
    """Saisie marquée faite : elle ne compte plus nulle part (elle reste barrée dans Scolarité). Un contrôle de Pronote
    dont le travail est coché « fait » a quand même lieu : il compte toujours."""
    return a_la_main(e) and bool(e.get("fait"))


def jour(e: dict) -> dt.date:
    return e["le"].astimezone(pronote.PARIS).date()


def _sans_heure(e: dict) -> bool:
    return e["le"].astimezone(pronote.PARIS).time() == dt.time(0)


def passee(e: dict, maintenant: dt.datetime) -> bool:
    """L'heure est passée ; sans heure (minuit), l'événement reste à venir jusqu'au soir."""
    return e["le"] < maintenant and not (_sans_heure(e) and jour(e) == maintenant.astimezone(pronote.PARIS).date())


# --- Rapprocher une saisie de Pronote ----------------------------------------------------------------------

def _abrege(court: str, long: str) -> bool:
    """« maths » / « mathematiques », « philo » / « philosophie » : un seul mot, début de l'autre."""
    racine = court.removesuffix("s")
    return " " not in court and len(racine) >= 4 and long.split(" ")[0].startswith(racine)


def meme_matiere(a: str, b: str, matieres: list[str] = ()) -> bool:
    """`matieres` : celles des cours classés. Deux noms qui en désignent deux différentes ne sont pas la même."""
    na, nb = pronote.normaliser(a), pronote.normaliser(b)
    if na == nb:
        return True
    va, vb = pronote.trouver_matiere(a, list(matieres)), pronote.trouver_matiere(b, list(matieres))
    if va and vb:
        return va == vb
    return bool(pronote.trouver_matiere(a, [b]) or pronote.trouver_matiere(b, [a]) or _abrege(na, nb) or _abrege(nb, na))


def nom_connu(ecrit: str, matieres: list[str]) -> str:
    """Le nom déjà connu que la personne a voulu écrire (« maths » → « Mathématiques »), sinon ce qu'elle a écrit."""
    n = pronote.normaliser(ecrit)
    exacts = [m for m in matieres if pronote.normaliser(m) == n]
    proches = exacts or [m for m in matieres if n and _abrege(n, pronote.normaliser(m))]
    return proches[0] if len(proches) == 1 else ecrit


def _meme_travail(saisi: dict, autre: dict) -> bool:
    """Deux devoirs du même jour dans la même matière : le même seulement si le texte se ressemble et que les numéros
    (exercice, page) saisis sont dans celui de Pronote. Dans le doute : non, on montre les deux."""
    t = [pronote.normaliser(f"{e.get('titre') or ''} {e.get('description') or ''}") for e in (saisi, autre)]
    nombres = [set(re.findall(r"\d+", x)) for x in t]
    return nombres[0] <= nombres[1] and fuzz.token_set_ratio(*t) >= 85


def _la_plus_proche(saisi: dict, jumeaux: list[dict]) -> str:
    """« Maths » saisi, « MATHEMATIQUES » et « MATHS EXPERTES » le même jour chez Pronote : deux contrôles. La saisie n'en
    prend qu'un, sinon l'autre disparaîtrait de la liste et des rappels."""
    m = saisi["matiere"]
    proche = lambda n: (pronote.normaliser(n) == pronote.normaliser(m), matieres_.concept(n) == matieres_.concept(m), fuzz.ratio(  # noqa: E731
        pronote.normaliser(n), pronote.normaliser(m)))
    return max(dict.fromkeys(j["matiere"] for j in jumeaux), key=proche)


def fondre(lignes: list[dict], matieres=lambda: ()) -> list[dict]:
    """Une ligne par contrôle ou devoir, dans l'ordre des dates. `matieres` : appelée seulement s'il y a un doute."""
    saisies = [e for e in lignes if a_la_main(e)]
    if not saisies or len(saisies) == len(lignes):
        return lignes
    noms, pris, sortie = None, {}, []
    for e in lignes:
        if a_la_main(e):
            continue
        candidates = [s for s in saisies if s["genre"] == e["genre"] and jour(s) == jour(e)
                      and s.get("compte_id") == e.get("compte_id")]
        if candidates and noms is None:
            noms = list(matieres())
        s = next((s for s in candidates if meme_matiere(s["matiere"], e["matiere"], noms)
                  and (e["genre"] == "evaluation" or _meme_travail(s, e))), None)
        if s is None:
            sortie.append(e)
        else:
            pris.setdefault(s["id"], []).append(e)
    for s in saisies:
        jumeaux = pris.get(s["id"])
        if jumeaux:
            nom = _la_plus_proche(s, jumeaux)
            sortie += [j for j in jumeaux if j["matiere"] != nom]
            jumeaux = [j for j in jumeaux if j["matiere"] == nom]
            s = {**s, "pronote": jumeaux}
            s["le"] = min((j["le"] for j in jumeaux if not _sans_heure(j)), default=s["le"])
            fiche = next((j for j in jumeaux if j.get("revision_id")), None)
            if fiche and not s.get("revision_id"):
                s |= {k: fiche.get(k) for k in ("revision_id", "revision_statut", "revision_genre") if k in fiche}
            if s["genre"] == "devoir":
                s["fait_pronote"] = all(j.get("fait") for j in jumeaux)   # coché là-bas : rien à décocher ici
                s["fait"] = bool(s.get("fait") or s["fait_pronote"])
        sortie.append(s)
    return sorted(sortie, key=lambda e: e["le"])


def creneaux_de_controle(evaluations: list[dict], creneaux: list[dict]) -> set[int]:
    """Rangs des cours de l'emploi du temps où tombe un contrôle : celui que Pronote désigne par son heure ; pour une
    saisie seule, le premier cours de la matière ce jour-là."""
    minute = lambda d: d.astimezone(pronote.PARIS).replace(second=0, microsecond=0)   # noqa: E731
    exacts = {(x.get("matiere"), minute(x["le"])) for e in evaluations for x in e.get("pronote") or [e]
              if not a_la_main(x) and not str(x.get("id") or "").startswith("devoir:")}
    rangs = {i for i, c in enumerate(creneaux) if (c.get("matiere"), minute(c["debut"])) in exacts}
    for e in evaluations:
        if a_la_main(e) and _sans_heure(e) and not e.get("fait"):
            rang = next((i for i, c in enumerate(creneaux) if not c.get("dispense") and c.get("matiere")
                         and c["debut"].astimezone(pronote.PARIS).date() == jour(e)
                         and meme_matiere(e["matiere"], c["matiere"])), None)
            if rang is not None:
                rangs.add(rang)
    return rangs


# --- Saisir, modifier, supprimer ---------------------------------------------------------------------------

def nouvel_ident() -> str:
    return uuid.uuid4().hex


def valider(genre: str, matiere: str, date: str, titre: str, description: str, aujourd_hui: dt.date) -> dict:
    """Formulaire → colonnes de pronote_evenements, ou SaisieInvalide."""
    propre = lambda t: " ".join((t or "").replace("\x00", "").split())   # noqa: E731
    matiere, titre = propre(matiere), propre(titre)
    description = (description or "").replace("\x00", "").replace("\r\n", "\n").strip()
    if genre not in GENRES:
        raise SaisieInvalide("Choisis contrôle ou devoir.", "genre")
    if not matiere:
        raise SaisieInvalide("Indique la matière.", "matiere")
    if not titre:
        raise SaisieInvalide("Donne un titre, même court.", "titre")
    try:
        le = dt.date.fromisoformat((date or "").strip())
    except ValueError:
        raise SaisieInvalide("Indique une date valable.", "date") from None
    if le < aujourd_hui:
        raise SaisieInvalide("Cette date est déjà passée.", "date")
    if (le - aujourd_hui).days > JOURS_MAX:
        raise SaisieInvalide("Cette date est dans plus d'un an : vérifie l'année.", "date")
    for champ, texte in (("matiere", matiere), ("titre", titre), ("description", description)):
        if len(texte) > TAILLES[champ]:
            raise SaisieInvalide(f"Trop long : {TAILLES[champ]} caractères au plus.", champ)
    return {"genre": genre, "matiere": matiere, "titre": titre, "description": description,
            "le": dt.datetime.combine(le, dt.time(0), pronote.PARIS)}


def ajouter(ident: str, champs: dict) -> str:
    """`ident` : posé dans le formulaire à son ouverture. Le même envoi deux fois (double toucher, réseau qui répète)
    n'ajoute qu'une ligne ; un formulaire repris avec « Retour » pour en saisir un autre en ajoute bien une deuxième."""
    if not IDENT.fullmatch(ident or ""):
        ident = nouvel_ident()
    if db.creer_saisie(PREFIXE + ident, champs):
        db.partager_fiche(PREFIXE + ident)
        return ident
    deja = db.saisie(PREFIXE + ident)
    if deja and all(deja[k] == v for k, v in champs.items()):
        return ident
    ident = nouvel_ident()
    db.creer_saisie(PREFIXE + ident, champs)
    db.partager_fiche(PREFIXE + ident)
    return ident


def modifier(avant: dict, champs: dict):
    """Autre matière : la fiche déjà préparée n'est plus la bonne, « Préparer » revient."""
    if avant.get("revision_id") and not meme_matiere(avant["matiere"], champs["matiere"], db.matieres()):
        champs = {**champs, "revision_id": None}
    db.maj_saisie(avant["id"], **champs)
    db.partager_fiche(avant["id"])
