"""Page Résultats (/agenda/resultats) : statistiques des notes Pronote, période par période.

    pronote_periodes ─┐                       ┌─► onglets : Semestre 1 · Semestre 2 · Année
                      ├─► calculer(periode) ──┼─► moyenne générale, classe, écart, tuiles
    pronote_notes ────┘                       ├─► évolution (moyenne au fil des notes, toi et la classe)
                                              ├─► moyennes par matière (toi, classe, plus basse / plus haute)
                                              └─► d'une période à l'autre (Année)

Les moyennes officielles de Pronote passent avant tout calcul ; sans elles (vieille synchro, matière sans moyenne),
la moyenne est calculée sur 20 avec les coefficients, et marquée « calculée ».
Les périodes qui couvrent l'année (« Année continue ») ne sont pas un onglet de plus : l'onglet Année réunit les
semestres ou trimestres (et reprend les moyennes officielles de l'année quand Pronote les a données).
"""
import datetime as dt
import re

from claunote.emploi_du_temps import PARIS
from claunote.progression import sur_20

ANNEE = "annee"
JOURS_ANNEE = 250   # une période plus longue couvre l'année


def _num(v) -> float | None:
    """Valeur Pronote {genre, points} → nombre (None pour Absent, Non noté…)."""
    if isinstance(v, dict) and v.get("genre", 0) == 0 and isinstance(v.get("points"), (int, float)):
        return float(v["points"])
    return None


def _moy20(v, sur) -> float | None:
    x = _num(v)
    if x is None:
        return None
    s = _num(sur) or 20
    return round(x * 20 / s, 2) if s > 0 else None


def _moyenne(pairs: list[tuple[float, float]]) -> float | None:
    poids = sum(p for _, p in pairs)
    return round(sum(v * p for v, p in pairs) / poids, 2) if poids else None


def couvre_annee(p: dict) -> bool:
    if re.search(r"ann[ée]e", p.get("nom") or "", re.I):
        return True
    d, f = p.get("debut"), p.get("fin")
    return bool(d and f and (f - d).days > JOURS_ANNEE)


def _notes20(notes: list[dict]) -> list[dict]:
    """Notes chiffrées ramenées sur 20, dans l'ordre des dates."""
    sortie = []
    for n in notes:
        note = sur_20(n.get("valeur"), n.get("sur"))
        if note is None:
            continue
        sortie.append({
            "matiere": n["matiere"], "le": n.get("le"), "note": note, "coef": n.get("coefficient") or 1,
            "classe": sur_20(n.get("moyenne_classe"), n.get("sur")),
            "min": sur_20(n.get("note_min"), n.get("sur")), "max": sur_20(n.get("note_max"), n.get("sur")),
            "brut": n.get("valeur"), "sur": n.get("sur"), "commentaire": n.get("commentaire") or "",
            "periode": n.get("periode"), "bonus": bool(n.get("bonus")), "facultative": bool(n.get("facultative"))})
    sortie.sort(key=lambda x: (x["le"] is None, x["le"] or dt.datetime.min.replace(tzinfo=dt.timezone.utc)))
    return sortie


def _calculees(notes: list[dict], champ: str = "note") -> dict[str, float]:
    """Moyenne /20 de chaque matière avec les coefficients (les notes « bonus » et facultatives à part : elles
    comptent seulement si elles font monter la moyenne, comme sur Pronote)."""
    par: dict[str, list[dict]] = {}
    for n in notes:
        if n.get(champ) is not None:
            par.setdefault(n["matiere"], []).append(n)
    calculees = {m: _calculee(liste, champ) for m, liste in par.items()}
    return {m: moy for m, moy in calculees.items() if moy is not None}


def _calculee(liste: list[dict], champ: str) -> float | None:
    """Moyenne /20 d'une matière, d'après ses notes (toutes avec `champ`)."""
    base = [(n[champ], n["coef"]) for n in liste if not (n["bonus"] or n["facultative"])]
    moy = _moyenne(base)
    for n in liste:
        if n["bonus"] or n["facultative"]:
            essai = _moyenne(base + [(n[champ], n["coef"])])
            if moy is None or (essai is not None and essai > moy):
                base.append((n[champ], n["coef"]))
                moy = essai
    return moy


def _matieres(notes: list[dict], officielles: list[dict]) -> list[dict]:
    """Une ligne par matière : toi, la classe, plus basse et plus haute moyenne de la classe, nombre de notes."""
    off = {o["matiere"]: o for o in officielles or [] if o.get("matiere")}
    calc, calc_classe = _calculees(notes), _calculees(notes, "classe")
    nb: dict[str, int] = {}
    for n in notes:
        nb[n["matiere"]] = nb.get(n["matiere"], 0) + 1
    lignes = []
    for m in sorted(set(calc) | {k for k, o in off.items() if _num(o.get("eleve")) is not None}):
        o = off.get(m) or {}
        eleve = _moy20(o.get("eleve"), o.get("sur"))
        lignes.append({
            "matiere": m, "eleve": eleve if eleve is not None else calc.get(m),
            "officielle": eleve is not None,
            "classe": _moy20(o.get("classe"), o.get("sur")) if _num(o.get("classe")) is not None else calc_classe.get(m),
            "min": _moy20(o.get("min"), o.get("sur")), "max": _moy20(o.get("max"), o.get("sur")),
            "n": nb.get(m, 0)})
    for l in lignes:
        l["ecart"] = round(l["eleve"] - l["classe"], 2) if l["eleve"] is not None and l["classe"] is not None else None
    return lignes


def _generale(lignes: list[dict], champ: str) -> float | None:
    vals = [l[champ] for l in lignes if l[champ] is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def evolution(notes: list[dict]) -> list[dict]:
    """Moyenne générale au fil des notes : après chaque jour de notes, moyenne des moyennes de matière connues ce
    jour-là (toi, et la classe d'après les moyennes de classe de chaque devoir)."""
    points = []
    # Seules les matières notées ce jour-là sont recalculées (sinon toute l'année l'était, à chaque jour de notes)
    connues: dict[str, dict[str, list[dict]]] = {"note": {}, "classe": {}}
    moyennes: dict[str, dict[str, float | None]] = {"note": {}, "classe": {}}
    jours: dict = {}
    for n in notes:
        if n["le"] is None:
            continue
        # Heure de Paris : la base rend de l'UTC, où une note du 10 (minuit à Paris) est encore du 9
        jours.setdefault(n["le"].astimezone(PARIS).date(), []).append(n)
    for jour in sorted(jours):
        generales = {}
        for champ in ("note", "classe"):
            for n in jours[jour]:
                if n.get(champ) is not None:
                    connues[champ].setdefault(n["matiere"], []).append(n)
            for m in {n["matiere"]: None for n in jours[jour] if n.get(champ) is not None}:
                moyennes[champ][m] = _calculee(connues[champ][m], champ)
            valeurs = [v for v in moyennes[champ].values() if v is not None]
            generales[champ] = round(sum(valeurs) / len(valeurs), 2) if valeurs else None
        points.append({
            "jour": jour, "moi": generales["note"], "classe": generales["classe"],
            "notes": [{"matiere": n["matiere"], "note": n["note"], "classe": n["classe"]} for n in jours[jour]]})
    return points


def _bornes(valeurs: list[float]) -> tuple[int, int]:
    """Échelle de l'axe : resserrée autour des notes (pas toujours 0-20), en nombres pairs, 10 toujours visible."""
    if not valeurs:
        return 0, 20
    bas = min(10, int(min(valeurs)) - 1)
    haut = max(12, int(max(valeurs) + 0.999) + 1)
    bas, haut = max(0, bas - bas % 2), min(20, haut + haut % 2)
    return bas, haut


def graphe_evolution(points: list[dict], largeur: int = 640, hauteur: int = 300) -> dict | None:
    """Géométrie SVG de la courbe (calculée ici : le modèle ne fait que dessiner)."""
    pts = [p for p in points if p["moi"] is not None]
    if len(pts) < 2:
        return None
    gauche, droite, haut_m, bas_m = 34, 14, 14, 30
    toutes = [p["moi"] for p in pts] + [p["classe"] for p in pts if p["classe"] is not None] + \
             [n["note"] for p in pts for n in p["notes"]]
    vmin, vmax = _bornes(toutes)
    d0, d1 = pts[0]["jour"], pts[-1]["jour"]
    etendue = max((d1 - d0).days, 1)
    x = lambda j: round(gauche + (largeur - gauche - droite) * (j - d0).days / etendue, 1)
    y = lambda v: round(haut_m + (hauteur - haut_m - bas_m) * (vmax - v) / (vmax - vmin), 1)
    pas = 2 if vmax - vmin <= 12 else 4
    grille = [{"v": v, "y": y(v), "moitie": v == 10} for v in range(vmin, vmax + 1, pas)]
    if not any(g["moitie"] for g in grille) and vmin <= 10 <= vmax:
        grille.append({"v": 10, "y": y(10), "moitie": True})
    mois, vus = [], set()
    j = d0.replace(day=1)
    while j <= d1:
        if j >= d0 and (j.year, j.month) not in vus:
            vus.add((j.year, j.month))
            mois.append({"x": x(j), "nom": MOIS_COURTS[j.month - 1]})
        j = (j + dt.timedelta(days=32)).replace(day=1)
    if not mois or mois[0]["x"] - gauche > 90:   # place pour « 20 sept. » avant le premier mois
        mois.insert(0, {"x": x(d0), "nom": f"{d0.day} {MOIS_COURTS[d0.month - 1]}"})
    return {
        "largeur": largeur, "hauteur": hauteur, "gauche": gauche, "droite": largeur - droite, "bas": hauteur - bas_m,
        "grille": grille, "mois": mois,
        "moi": " ".join(f"{x(p['jour'])},{y(p['moi'])}" for p in pts),
        "classe": " ".join(f"{x(p['jour'])},{y(p['classe'])}" for p in pts if p["classe"] is not None),
        "notes": [{"x": x(p["jour"]), "y": y(n["note"]), "matiere": n["matiere"], "note": n["note"]}
                  for p in pts for n in p["notes"]],
        "dernier": {"x": x(pts[-1]["jour"]), "y": y(pts[-1]["moi"])},
        "points": [{"x": x(p["jour"]), "y": y(p["moi"]), "yc": y(p["classe"]) if p["classe"] is not None else None,
                    "jour": f"{p['jour'].day} {MOIS_COURTS[p['jour'].month - 1]}", "moi": p["moi"],
                    "classe": p["classe"], "notes": p["notes"]} for p in pts],
    }


MOIS_COURTS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def repartition(notes: list[dict]) -> list[dict]:
    """Combien de notes dans chaque tranche (sur 20)."""
    tranches = [(0, 8, "< 8"), (8, 10, "8-10"), (10, 12, "10-12"), (12, 14, "12-14"), (14, 16, "14-16"),
                (16, 20.01, "16+")]
    return [{"nom": nom, "n": sum(1 for n in notes if a <= n["note"] < b), "bas": a < 10}
            for a, b, nom in tranches]


def onglets(periodes: list[dict], notes: list[dict]) -> list[dict]:
    """Périodes affichées en onglets (semestres ou trimestres), puis Année s'il y a des notes."""
    avec_notes = {n.get("periode") for n in notes}
    regulieres = [p for p in periodes if not couvre_annee(p)]
    # Pronote propose parfois trimestres ET semestres : on garde le découpage qui a des notes (sinon le premier)
    familles: dict[str, list[dict]] = {}
    for p in regulieres:
        cle = "trimestre" if re.search(r"trimestre", p["nom"], re.I) else \
              "semestre" if re.search(r"semestre", p["nom"], re.I) else "autre"
        familles.setdefault(cle, []).append(p)
    if len(familles) > 1:
        choix = max(familles.values(), key=lambda ps: (sum(p["nom"] in avec_notes for p in ps), -periodes.index(ps[0])))
        regulieres = choix
    liste = [{"cle": p["nom"], "nom": p["nom"], "debut": p.get("debut"), "fin": p.get("fin"), "lu_le": p.get("lu_le"),
              "a_notes": p["nom"] in avec_notes} for p in regulieres]
    # Notes rangées sous une période qui n'est pas (ou plus) dans la liste : un onglet quand même
    connues = {p["nom"] for p in periodes}
    for nom in sorted(x for x in avec_notes if x and x not in connues):
        liste.append({"cle": nom, "nom": nom, "debut": None, "fin": None, "lu_le": None, "a_notes": True})
    if any(o["a_notes"] for o in liste) or any(p["nom"] in avec_notes for p in periodes if couvre_annee(p)):
        liste.append({"cle": ANNEE, "nom": "Année", "debut": None, "fin": None, "lu_le": None, "a_notes": True})
    return liste


def periode_actuelle(liste: list[dict], maintenant: dt.datetime) -> str | None:
    # La dernière commencée des périodes en cours (semestres qui se chevauchent : S2 dès décembre)
    en_cours = sorted((o for o in liste if o["debut"] and o["fin"] and o["cle"] != ANNEE
                       and o["debut"] <= maintenant < o["fin"] + dt.timedelta(days=1)),
                      key=lambda o: o["debut"], reverse=True)
    if en_cours and en_cours[0]["a_notes"]:
        return en_cours[0]["cle"]
    avec = [o for o in liste if o["a_notes"] and o["cle"] != ANNEE]
    if avec:
        return avec[-1]["cle"]
    return en_cours[0]["cle"] if en_cours else (liste[0]["cle"] if liste else None)


def calculer(d: dict, choix: str | None, maintenant: dt.datetime) -> dict:
    periodes, toutes = d["periodes"], _notes20(d["notes"])
    liste = onglets(periodes, d["notes"])
    cles = [o["cle"] for o in liste]
    cle = choix if choix in cles else periode_actuelle(liste, maintenant)
    par_nom = {p["nom"]: p for p in periodes}
    regulieres = [o["cle"] for o in liste if o["cle"] != ANNEE]

    comparaison = None
    if cle == ANNEE:
        officielle = next((p for p in periodes if couvre_annee(p) and p.get("lu_le") and p.get("moyennes")), None)
        notes = [n for n in toutes if n["periode"] in regulieres] or \
                [n for n in toutes if officielle and n["periode"] == officielle["nom"]]
        if officielle:
            lignes = _matieres(notes, officielle["moyennes"])
            moyenne, classe = _num(officielle.get("moyenne")), _num(officielle.get("moyenne_classe"))
        else:
            # Moyenne de l'année = moyenne des périodes (comme la plupart des bulletins), matière par matière
            lignes = _annee(toutes, regulieres, par_nom)
            moyenne = classe = None
        comparaison = _comparaison(toutes, regulieres, par_nom)
    else:
        p = par_nom.get(cle) or {}
        notes = [n for n in toutes if n["periode"] == cle]
        lignes = _matieres(notes, p.get("moyennes") or [])
        moyenne, classe = _num(p.get("moyenne")), _num(p.get("moyenne_classe"))
    officielle_gen = moyenne is not None
    if moyenne is None:
        moyenne = _generale(lignes, "eleve")
    if classe is None:
        classe = _generale(lignes, "classe")

    # Écart avec la période d'avant (onglet d'une période seulement)
    avant = None
    if cle in regulieres and regulieres.index(cle) > 0:
        prec = regulieres[regulieres.index(cle) - 1]
        p = par_nom.get(prec) or {}
        lp = _matieres([n for n in toutes if n["periode"] == prec], p.get("moyennes") or [])
        mp = _num(p.get("moyenne"))
        mp = mp if mp is not None else _generale(lp, "eleve")
        precedentes = {l["matiere"]: l["eleve"] for l in lp}
        for l in lignes:
            v = precedentes.get(l["matiere"])
            l["avant"] = round(l["eleve"] - v, 2) if v is not None and l["eleve"] is not None else None
        if mp is not None and moyenne is not None:
            avant = {"nom": prec, "ecart": round(moyenne - mp, 2)}

    lignes.sort(key=lambda l: (l["eleve"] is None, -(l["eleve"] or 0)))
    au_dessus = [n for n in notes if n["classe"] is not None]
    classees = [l for l in lignes if l["ecart"] is not None]
    points = evolution(notes)
    onglet = next((o for o in liste if o["cle"] == cle), None) or {}
    statut = None
    if onglet.get("debut") and onglet["debut"] > maintenant:
        statut = "a_venir"
    elif onglet.get("fin") and onglet["fin"] + dt.timedelta(days=1) <= maintenant and not onglet.get("lu_le"):
        statut = "a_lire"
    return {
        "onglets": liste, "cle": cle, "nom": onglet.get("nom", cle), "onglet": onglet, "statut": statut,
        "moyenne": moyenne, "classe": classe, "officielle": officielle_gen,
        "ecart": round(moyenne - classe, 2) if moyenne is not None and classe is not None else None,
        "avant": avant, "nb": len(notes), "matieres": lignes,
        "meilleure": max(notes, key=lambda n: n["note"]) if notes else None,
        "sur_10": round(100 * sum(1 for n in notes if n["note"] >= 10) / len(notes)) if notes else None,
        "au_dessus": sum(1 for n in au_dessus if n["note"] > n["classe"]), "comparables": len(au_dessus),
        "forts": sorted(classees, key=lambda l: -l["ecart"])[:2] if len(classees) >= 3 else [],
        "faibles": [l for l in sorted(classees, key=lambda l: l["ecart"])[:2] if l["ecart"] < 0]
        if len(classees) >= 3 else [],
        "graphe": graphe_evolution(points), "repartition": repartition(notes),
        "max_tranche": max([t["n"] for t in repartition(notes)] + [1]),
        "comparaison": comparaison,
        "par_matiere": {m: [n for n in notes if n["matiere"] == m] for m in {n["matiere"] for n in notes}},
    }


def _par_periode(toutes, regulieres, par_nom) -> dict[str, dict[str, float]]:
    sortie = {}
    for nom in regulieres:
        p = par_nom.get(nom) or {}
        lignes = _matieres([n for n in toutes if n["periode"] == nom], p.get("moyennes") or [])
        sortie[nom] = {l["matiere"]: l for l in lignes}
    return sortie


def _annee(toutes, regulieres, par_nom) -> list[dict]:
    pp = _par_periode(toutes, regulieres, par_nom)
    matieres = sorted({m for v in pp.values() for m in v})
    nb: dict[str, int] = {}
    for n in toutes:
        if n["periode"] in regulieres:
            nb[n["matiere"]] = nb.get(n["matiere"], 0) + 1
    lignes = []
    for m in matieres:
        ls = [pp[p][m] for p in regulieres if m in pp[p]]
        moi = [l["eleve"] for l in ls if l["eleve"] is not None]
        cl = [l["classe"] for l in ls if l["classe"] is not None]
        e = round(sum(moi) / len(moi), 2) if moi else None
        c = round(sum(cl) / len(cl), 2) if cl else None
        lignes.append({"matiere": m, "eleve": e, "officielle": False, "classe": c, "min": None, "max": None,
                       "n": nb.get(m, 0), "ecart": round(e - c, 2) if e is not None and c is not None else None})
    return lignes


def _comparaison(toutes, regulieres, par_nom) -> dict | None:
    """Chaque matière, période par période (au moins 2 périodes avec des moyennes)."""
    pp = _par_periode(toutes, regulieres, par_nom)
    remplies = [p for p in regulieres if any(l["eleve"] is not None for l in pp[p].values())]
    if len(remplies) < 2:
        return None
    lignes = []
    for m in sorted({m for p in remplies for m in pp[p]}):
        vals = [pp[p][m]["eleve"] if m in pp[p] else None for p in remplies]
        connues = [v for v in vals if v is not None]
        lignes.append({"matiere": m, "valeurs": vals,
                       "ecart": round(connues[-1] - connues[0], 2) if len(connues) >= 2 else None})
    lignes.sort(key=lambda l: (l["ecart"] is None, -(l["ecart"] or 0)))
    return {"periodes": remplies, "lignes": lignes}
