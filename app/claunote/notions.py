"""Carte des notions : tes cours de la 6e au BTS reliés par le sens, pour voir d'où vient ce que tu apprends.

    passages vectorisés (index.py, pgvector) ──► 1 point par cours (moyenne de ses passages)
          └─► ses 4 cours les plus proches ──► liens ; ceux entre deux années = « ponts » (ex. base 2 en Seconde
              ──► sous-réseaux en BTS2) ──► graphe d3 (page /bibliotheque/carte) + liste des ponts les plus forts

Refaite seulement quand de nouveaux passages sont vectorisés (signature), sinon lue en cache (etat, par compte).
"""
from __future__ import annotations

import json

from claunote import db, modele_sens
from claunote.agent import NIVEAUX

CLE = "carte_notions"
SEUIL = modele_sens.SIMILITUDE_COURS   # en dessous, deux cours ne parlent pas vraiment de la même chose
PONTS_MAX = 15        # ponts entre années listés sous le graphe


def _rang(niveau: str | None) -> int:
    return NIVEAUX.index(niveau) if niveau in NIVEAUX else len(NIVEAUX)


def construire(noeuds: list[dict], liens: list[dict], seuil: float = SEUIL) -> dict:
    """{"noeuds", "liens", "ponts", "niveaux"} : liens sans doublon (le plus fort des deux sens), au-dessus du seuil."""
    par_id = {n["id"]: n for n in noeuds}
    garde: dict[tuple[int, int], float] = {}
    for l in liens:
        a, b, sim = l["de"], l["vers"], float(l["sim"] or 0)
        if a not in par_id or b not in par_id or sim < seuil:
            continue
        cle = (min(a, b), max(a, b))
        garde[cle] = max(garde.get(cle, 0.0), sim)
    sortie = []
    for (a, b), sim in sorted(garde.items(), key=lambda kv: -kv[1]):
        na, nb = par_id[a], par_id[b]
        sortie.append({"source": a, "target": b, "sim": round(sim, 3),
                       "pont": na.get("niveau") != nb.get("niveau")})
    degres: dict[int, int] = {}
    for l in sortie:
        degres[l["source"]] = degres.get(l["source"], 0) + 1
        degres[l["target"]] = degres.get(l["target"], 0) + 1
    ponts = []
    for l in (l for l in sortie if l["pont"]):
        a, b = sorted((par_id[l["source"]], par_id[l["target"]]), key=lambda n: _rang(n.get("niveau")))
        ponts.append({"avant": _court(a), "apres": _court(b), "sim": l["sim"]})
        if len(ponts) >= PONTS_MAX:
            break
    niveaux = sorted({n.get("niveau") for n in noeuds if n.get("niveau")}, key=_rang)
    return {"noeuds": [{**_court(n), "degre": degres.get(n["id"], 0)} for n in noeuds],
            "liens": sortie, "ponts": ponts, "niveaux": niveaux}


def _court(n: dict) -> dict:
    return {"id": n["id"], "titre": n.get("titre") or "", "niveau": n.get("niveau") or "", "matiere": n.get("matiere") or "",
            "mots": list(n.get("mots_cles") or [])[:5]}


def carte() -> dict:
    """La carte du compte en cours : depuis le cache si rien n'a changé, sinon recalculée (quelques secondes)."""
    signature = db.signature_carte_notions()
    cle = db.cle_du_compte(CLE)
    try:
        cache = json.loads(db.etat_valeur(cle) or "null")
    except ValueError:
        cache = None
    if cache and cache.get("signature") == signature:
        return cache["carte"]
    resultat = construire(*db.carte_notions())
    if signature:
        db.etat_ecrire(cle, json.dumps({"signature": signature, "carte": resultat}, ensure_ascii=False))
    return resultat
