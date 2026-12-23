"""« Mes derniers dépôts » (page Ajouter) : où en est chaque fichier déposé sur le site, et où il est rangé.

    dépôt (depots.nom) ─► tri (import_fichiers.decision) ─► document (statut) ─► rangé dans « Réseaux · TP »
                             ├─ inutile, pages à regrouper, personnel ? ─► Import, attend ton avis
                             └─ PDF + Word, pages d'un scan ─► suit le document gardé

Rien de nouveau n'est écrit pendant l'analyse : l'état se déduit des tables que le worker tient déjà.
"""
import json

from claunote import db

MONTRES = 6          # à l'ouverture ; « Voir tout » donne le mois
A_CONFIRMER = {"inutile": "peut-être inutile, à confirmer", "sensible": "peut-être personnel, à confirmer"}


def recents(tous: bool = False) -> tuple[list[dict], bool]:
    """(dépôts du dernier mois, le plus récent d'abord ; y en a-t-il d'autres). Les pages d'un même scan : une ligne."""
    lignes, groupes, arrete = [], {}, _claude_arrete()
    for r in db.depots_recents(1000 if tous else 200):
        if (r["decision"] == "page" or r.get("reunie")) and r["groupe"]:
            if r["groupe"] in groupes:
                groupes[r["groupe"]]["pages"] += 1
                continue
            groupes[r["groupe"]] = r
        r["pages"] = 1
        lignes.append(r)
    montres = lignes if tous else lignes[:MONTRES]
    return [{"titre": (r["titre"] if r["statut"] in ("classe", "a_verifier", "hors_cours") else None) or r["nom"], "nom": r["nom"],
             "le": r["le"], "pages": r["pages"], "doc": r["doc"], **etat(r, arrete)} for r in montres], len(lignes) > len(montres)


def _claude_arrete() -> bool:
    """Claude en pause (limite du forfait, panne), d'après l'état publié par le worker : un document commencé attend."""
    try:
        return ((json.loads(db.etat_valeur("service") or "{}").get("claude") or {}).get("etat") or "ok") != "ok"
    except (ValueError, AttributeError):
        return False


def etat(r: dict, claude_arrete: bool = False) -> dict:
    """{etat, texte, vers} : etat ∈ range | attente | avis | erreur | fini ; vers ∈ None | verifier | import."""
    if r["decision"] in A_CONFIRMER:
        return {"etat": "avis", "texte": A_CONFIRMER[r["decision"]], "vers": "import"}
    statut = r["statut"]
    if statut == "classe":
        return {"etat": "range", "texte": " · ".join(filter(None, (r["matiere"], r["type"], r["niveau"]))), "vers": None}
    if statut == "a_verifier":
        return {"etat": "avis", "texte": "à vérifier", "vers": "verifier"}
    if statut == "erreur":
        return {"etat": "erreur", "texte": "lecture impossible", "vers": "verifier"}
    if statut == "hors_cours":
        return {"etat": "fini", "texte": "mis hors cours", "vers": None}
    if statut == "nouveau":
        if r["decision"] == "suspendu":
            return {"etat": "attente", "texte": "analyse mise en attente", "vers": None}
        return {"etat": "attente", "texte": "attend une lecture par Claude" if r["relire"] or claude_arrete else "lecture en cours…", "vers": None}
    if statut:   # reclasser
        return {"etat": "attente", "texte": "rangement en cours…", "vers": None}
    if r["decision"] == "page":
        return ({"etat": "attente", "texte": "pages à réunir en un PDF…", "vers": None} if r["sur"]
                else {"etat": "avis", "texte": "pages à regrouper", "vers": "import"})
    if r["decision"] == "decoupe":
        return {"etat": "fini", "texte": "découpé en plusieurs documents", "vers": "import"}
    if r["decision"] in ("supprimer", "garder", "fait"):
        return {"etat": "fini", "texte": "en cours de suppression" if r["decision"] == "supprimer" else "gardé à part, sans analyse", "vers": None}
    if r["personnel"]:
        return {"etat": "fini", "texte": "document personnel, mis à la corbeille sans être lu", "vers": "import"}
    if r["decision"] == "suspendu":
        return {"etat": "attente", "texte": "analyse mise en attente", "vers": None}
    return {"etat": "attente", "texte": "en attente d'analyse", "vers": None}
