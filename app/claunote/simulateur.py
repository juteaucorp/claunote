"""Simulateur de moyenne (Scolarité › Résultats) : quelle note me faut-il, et que devient ma moyenne si j'ai telle note ?

    notes de la matière ──► moyenne() ──► même chiffre que Pronote ? ──non──► on dit pourquoi, aucune projection
                                                  │ oui
                              + une note (coefficient, barème) ──► il_faut() · si_jai()

Règle de Pronote : somme(note × coef) / somme(barème × coef) × 20. Une note « ramenée sur 20 » est convertie d'abord ;
sinon une note sur 10 pèse deux fois moins qu'une note sur 20. Facultative : compte si elle fait monter la moyenne.
Bonus : les points au-dessus de la moitié du barème s'ajoutent. Absent, dispensé, non noté : ne comptent pas ;
« Abs 0 » et « N.Rdu 0 » : zéro. Un établissement peut régler Pronote autrement (sous-matières, note la plus basse
retirée…) : d'où la vérification avant tout chiffre. Lecture seule, rien n'est enregistré, aucune IA.
"""
import datetime as dt
import re

from claunote import resultats

ZEROS = {6, 7}              # « Abs 0 », « N.Rdu 0 » (pronote.LIBELLES_NOTE)
ECART = 0.0101              # Pronote arrondit ou coupe au centième
NOMBRE = re.compile(r"\d{1,3}([.,]\d{1,2})?")


class Impossible(Exception):
    """Pas de projection fiable : message pour la personne."""


def _centieme(v: float) -> float:
    return round(v + 1e-9, 2)


def fr(v: float) -> str:
    """12.5 → « 12,5 », 14.0 → « 14 », 13.125 → « 13,13 » (round() de Python rendrait 13,12)."""
    return f"{_centieme(v):.2f}".rstrip("0").rstrip(".").replace(".", ",")


# --- La moyenne comme Pronote la calcule --------------------------------------------------------------------

def comptees(notes: list[dict]) -> list[dict]:
    """Notes de pronote_notes qui entrent dans la moyenne. `ramenee` : None si Pronote ne l'avait pas encore dit."""
    sortie = []
    for n in notes:
        valeur, sur = n.get("valeur"), n.get("sur")
        genre = valeur.get("genre", 0) if isinstance(valeur, dict) else None
        v = 0.0 if genre in ZEROS else resultats._num(valeur)
        if v is None:
            continue
        if n.get("coefficient") is None:
            raise Impossible("Pronote ne donne pas le coefficient d'une de tes notes dans cette matière.")
        bareme = resultats._num(sur) or 20.0
        if n["coefficient"] <= 0 or bareme <= 0:
            continue
        sortie.append({"v": v, "b": bareme, "c": float(n["coefficient"]), "bonus": bool(n.get("bonus")),
                       "facultative": bool(n.get("facultative")),
                       "ramenee": sur.get("ramenee") if isinstance(sur, dict) else None})
    return sortie


def moyenne(notes: list[dict], sinon_ramenee: bool = False) -> float | None:
    """Moyenne sur 20. `sinon_ramenee` : ce qu'on suppose des notes dont Pronote n'a pas dit si elles sont ramenées."""
    points = poids = 0.0
    facultatives = []
    for n in notes:
        ramenee = sinon_ramenee if n["ramenee"] is None else n["ramenee"]
        c = n["c"] * (20 / n["b"] if ramenee else 1)
        if n["bonus"]:
            points += max(0.0, n["v"] - n["b"] / 2) * c
        elif n["facultative"]:
            facultatives.append((n["v"] * c, n["b"] * c))
        else:
            points, poids = points + n["v"] * c, poids + n["b"] * c
    for p, q in sorted(facultatives, key=lambda x: x[0] / x[1], reverse=True):
        if not poids or p * poids > points * q:   # p / q dépasse la moyenne : elle la fait monter
            points, poids = points + p, poids + q
    return min(20.0, 20 * points / poids) if poids else None


def lectures(notes: list[dict], officielle: float) -> list[bool]:
    """Façons de lire les notes qui redonnent la moyenne de Pronote. Aucune : on ne sait pas la refaire, donc pas la prévoir."""
    essais = [False, True] if any(n["ramenee"] is None and n["b"] != 20 for n in notes) else [False]
    calculs = [(e, moyenne(notes, e)) for e in essais]
    justes = [e for e, m in calculs if m is not None and abs(m - officielle) <= ECART]
    if justes:
        return justes
    if calculs[0][1] is None:
        raise Impossible(f"Pronote affiche {fr(officielle)} de moyenne, mais aucune note chiffrée ne l'explique.")
    raise Impossible(f"Avec tes notes, Claunote trouve {' ou '.join(dict.fromkeys(fr(m) for _, m in calculs))} et Pronote affiche {fr(officielle)}. "
                     "Ton prof a sûrement un réglage que Claunote ne voit pas (sous-matières, note retirée…) : "
                     "une prévision serait fausse.")


# --- Projeter -------------------------------------------------------------------------------------------------

def _hypotheses(notes: list[dict], justes: list[bool], coef: float, bareme: float) -> list[tuple]:
    """(ramenée sur 20 ?, fonction note → moyenne) : deux si on ignore comment le prof comptera un autre barème que 20."""
    def apres(lecture, ramenee):
        return lambda v: moyenne([*notes, {"v": v, "b": bareme, "c": coef, "bonus": False, "facultative": False,
                                           "ramenee": ramenee}], lecture)
    return [(r, apres(l, r)) for r in ([False] if bareme == 20 else [False, True]) for l in justes]


def _entre(valeurs: list[float]) -> str:
    bas, haut = fr(min(valeurs)), fr(max(valeurs))
    return bas if bas == haut else f"entre {bas} et {haut}"


def _minimum(f, vise: float, bareme: float) -> float | None:
    """La plus petite note, au centième, qui donne au moins `vise`. La moyenne monte avec la note : on coupe en deux."""
    assez = lambda i: f(i / 100) >= vise - 1e-9   # noqa: E731
    bas, haut = 0, round(bareme * 100)
    if not assez(haut):
        return None
    while bas < haut:
        milieu = (bas + haut) // 2
        bas, haut = (bas, milieu) if assez(milieu) else (milieu + 1, haut)
    return bas / 100


def il_faut(hypotheses: list[tuple], vise: float, bareme: float) -> dict:
    minima = [(r, _minimum(f, vise, bareme)) for r, f in hypotheses]
    b = fr(bareme)
    if all(m is None for _, m in minima):
        mieux = _entre([f(bareme) for _, f in hypotheses])
        return {"ton": "non", "chiffre": "Impossible en un seul contrôle",
                "texte": f"Même avec {b}/{b}, ta moyenne serait {'de ' if not mieux.startswith('entre') else ''}{mieux}."}
    possibles = [m for _, m in minima if m is not None]
    if len(possibles) < len(minima):
        return {"ton": "non", "chiffre": "Pas sûr d'y arriver",
                "texte": f"Il faudrait {fr(max(possibles))}/{b}, et seulement si ton prof {_condition(minima)}. "
                         f"Sinon, même {b}/{b} ne suffit pas."}
    if max(possibles) == 0:
        return {"ton": "oui", "chiffre": "C'est déjà assuré", "texte": f"Même avec 0/{b}, tu gardes au moins {fr(vise)}."}
    texte = f"pour avoir {fr(vise)} de moyenne."
    if min(possibles) != max(possibles):
        texte += f" Peut-être seulement {fr(min(possibles))}/{b}, selon la façon dont ton prof compte cette note."
    return {"ton": "oui", "chiffre": f"Au moins {fr(max(possibles))}/{b}", "texte": texte}


def _condition(minima: list[tuple]) -> str:
    """Ce qui sépare les cas possibles des autres : la note ramenée sur 20 ou non (ou, plus rare, les anciennes)."""
    oui = {r for r, m in minima if m is not None} - {r for r, m in minima if m is None}
    return "la ramène sur 20" if oui == {True} else "ne la ramène pas sur 20" if oui == {False} else "compte tes notes de la façon la plus favorable"


def si_jai(hypotheses: list[tuple], note: float, bareme: float, officielle: float) -> dict:
    moyennes, avec = [f(note) for _, f in hypotheses], f"Avec {fr(note)}/{fr(bareme)}"
    texte = _entre(moyennes)
    if texte.startswith("entre"):
        return {"ton": "oui", "chiffre": f"Ta moyenne serait {texte}",
                "texte": f"{avec}, selon que ton prof ramène la note sur 20 ou non." if len({r for r, _ in hypotheses}) > 1
                else f"{avec}, selon la façon dont ton prof compte tes notes."}
    ecart = _centieme(moyennes[0]) - _centieme(officielle)
    sens = "elle ne bouge pas." if abs(ecart) < 0.005 else f"{fr(abs(ecart))} de {'plus' if ecart > 0 else 'moins'} que maintenant."
    return {"ton": "oui", "chiffre": f"Ta moyenne devient {texte}", "texte": f"{avec} : {sens}"}


# --- Le formulaire --------------------------------------------------------------------------------------------

def _nombre(texte: str, nom: str, bas: float, haut: float, erreurs: dict, *, strict: bool = False) -> float | None:
    texte = (texte or "").strip()
    if not texte:
        return None
    v = float(texte.replace(",", ".")) if NOMBRE.fullmatch(texte) else None
    if v is None:
        erreurs[nom] = "Écris un nombre, par exemple 12,5."
    elif v > haut:
        erreurs[nom] = f"{fr(haut)} au plus."
    elif v < bas or (strict and v == bas):
        erreurs[nom] = f"Plus de {fr(bas)}." if strict else f"{fr(bas)} au moins."
    return None if nom in erreurs else v


def preparer(d: dict, cle: str | None, champs: dict, maintenant: dt.datetime, proposee=lambda matieres: None) -> dict | None:
    """Tout ce qu'affiche la carte, ou None s'il n'y a rien à simuler (période finie ou sans note). `d` : voir
    db.resultats_donnees ; `cle` : l'onglet ouvert (« Année » : la période en cours) ; `proposee` : matière choisie
    d'avance (celle du prochain contrôle)."""
    liste = resultats.onglets(d["periodes"], d["notes"])
    if cle in (None, resultats.ANNEE):
        cle = resultats.periode_actuelle(liste, maintenant)
    onglet = next((o for o in liste if o["cle"] == cle), None)
    if onglet is None or (onglet["fin"] and onglet["fin"] + dt.timedelta(days=1) <= maintenant):
        return None
    periode = next((p for p in d["periodes"] if p["nom"] == cle), {})
    officielles: dict[str, list[float]] = {}
    for m in periode.get("moyennes") or []:
        o = resultats._num(m.get("eleve"))
        if m.get("matiere") and o is not None:
            officielles.setdefault(m["matiere"], []).append(o * 20 / (resultats._num(m.get("sur")) or 20))
    notes: dict[str, list[dict]] = {}
    for n in d["notes"]:
        if n.get("periode") == cle:
            notes.setdefault(n["matiere"], []).append(n)
    matieres = sorted({*officielles, *notes})
    if not matieres:
        return None
    matiere = champs.get("matiere")
    if matiere not in matieres:
        matiere = proposee(matieres) or matieres[0]
    erreurs: dict[str, str] = {}
    coef = _nombre(champs.get("coef") or "1", "coef", 0, 100, erreurs, strict=True)
    bareme = _nombre(champs.get("sur") or "20", "sur", 0, 200, erreurs, strict=True)
    vise = _nombre(champs.get("vise"), "vise", 0, 20, erreurs)
    note = _nombre(champs.get("note"), "note", 0, bareme or 200, erreurs)
    sortie = {"periode": onglet["nom"], "cle": cle, "matieres": matieres, "matiere": matiere, "erreurs": erreurs,
              "v": {"coef": champs.get("coef") or "1", "sur": champs.get("sur") or "20",
                    "vise": champs.get("vise") or "", "note": champs.get("note") or ""}}
    try:
        connues = officielles.get(matiere) or []
        if not connues:
            raise Impossible("Pronote ne donne pas encore ta moyenne dans cette matière : Claunote ne peut pas vérifier son calcul.")
        if len(connues) > 1:
            raise Impossible("Pronote donne plusieurs moyennes pour cette matière : Claunote ne sait pas laquelle prévoir.")
        retenues = comptees(notes.get(matiere) or [])
        justes = lectures(retenues, connues[0])
    except Impossible as e:
        return sortie | {"refus": str(e)}
    sortie |= {"actuelle": fr(connues[0])}
    if coef and bareme:
        hypotheses = _hypotheses(retenues, justes, coef, bareme)
        if vise is not None:
            sortie["il_faut"] = il_faut(hypotheses, vise, bareme)
        if note is not None:
            sortie["si_jai"] = si_jai(hypotheses, note, bareme, connues[0])
    return sortie
