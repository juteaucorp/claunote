"""Claunote sans réseau (iPhone dans le métro, VPN coupé) : fiches, flashcards et notes restent lisibles.

    page ouverte ──► sw.js la garde (cache « claunote-pages »)    seulement les pages de PAGES ci-dessous :
    appli ouverte ──► /hors-ligne/paquet.json ──► sw.js télécharge  jamais Réglages, Comptes, Sécurité…
                      les fiches, campagnes et notes changées
    flashcards ──► /cartes/hors-ligne.json (toutes les cartes) ──► /cartes/hors-ligne révise sans réseau
                   réponses gardées sur l'iPhone ──► /cartes/synchro au retour du réseau (FSRS calculé ici,
                   à l'heure de chaque réponse)

Chaque réponse du site porte l'empreinte du compte (X-Claunote-Compte) : sw.js vide tout ce qu'il garde quand le
compte change, à la déconnexion, et quand la session a expiré (renvoi vers /connexion). « Voir en tant que » :
rien n'est gardé (X-Claunote-Hors-Ligne absent), l'iPhone de l'admin ne garde pas les pages d'un autre compte.
"""
import datetime as dt
import hashlib
import hmac
import re
from urllib.parse import quote

from claunote import comptes, db, memoire, revision

# Pages qu'on peut lire sans réseau : du contenu d'études, jamais un réglage, un journal ou un jeton
# (« / » renvoie vers le premier onglet : sans réseau, sw.js montre /hors-ligne et ce qui est gardé)
PAGES = re.compile(r"^/(actualites|bibliotheque|doc/\d+|doc/\d+/carte-mentale|reviser|reviser/controle/.+|revision/\d+"
                   r"|revision/\d+/carte-mentale|campagne/\d+|cartes|cartes/hors-ligne|notes|notes/\d+|agenda|agenda/resultats"
                   r"|progression|partages/(revision|campagne|note|doc)/\d+|partages/revision/\d+/carte-mentale)$")
ENTETE_COMPTE = "X-Claunote-Compte"
ENTETE_GARDER = "X-Claunote-Hors-Ligne"
ENTETE_PRECHARGE = "X-Claunote-Prechargement"   # téléchargement par sw.js : pas une vraie ouverture de la page
# Une réponse donnée hors ligne il y a plus longtemps que ça (horloge fausse…) : comptée maintenant
ANCIENNETE_MAX = dt.timedelta(days=30)
JOURS_CONTROLES, NB_CONTROLES = 14, 4   # « À faire maintenant » de Réviser, gardé aussi sur le téléphone


def gardable(chemin: str) -> bool:
    return bool(PAGES.match(chemin))


def empreinte_compte(secret: str, compte_id: int) -> str:
    """Identifie le compte auprès de sw.js sans donner son numéro (ni rien qui serve à se connecter).
    Les fonctionnalités coupées par l'admin en font partie : en couper une change l'empreinte, et sw.js vide ce
    qu'il gardait (une fiche hors ligne ne reste pas sur le téléphone quand les Révisions sont coupées)."""
    from claunote import fonctions
    coupees = ",".join(sorted(fonctions.coupees()))
    return hmac.new(f"{secret}|hors-ligne".encode(), f"{compte_id}|{coupees}".encode() if coupees else str(compte_id).encode(),
                    hashlib.sha256).hexdigest()[:20]


def paquet(compte: dict) -> dict:
    """Pages à garder sur l'appareil : {url, v, titre, genre} ; v change quand la page change."""
    pages = []
    jour = dt.date.today().isoformat()
    peut = lambda d: comptes.peut(compte, d)   # noqa: E731
    # Pages de départ : refaites au moins une fois par jour (compteurs, à revoir…)
    for url, titre, droit in (("/reviser", "Réviser", "reviser"),
                              ("/cartes", "Flashcards", "reviser"), ("/cartes/hors-ligne", "Réviser les flashcards", "reviser"),
                              ("/notes", "Notes", "notes")):
        if peut(droit):
            pages.append({"url": url, "v": jour, "titre": titre, "genre": "page"})
    if peut("reviser") and peut("agenda"):   # « Réviser » d'un contrôle proche mène à ses fiches, gardées elles aussi
        for e in db.evenements_a_venir("evaluation", JOURS_CONTROLES, a_faire=True)[:NB_CONTROLES]:
            pages.append({"url": "/reviser/controle/" + quote(e["id"], safe=":/"), "v": f"{jour}:{e.get('revision_id') or ''}",
                          "titre": f"Contrôle : {e['matiere']}", "genre": "page"})
    if peut("reviser"):
        for r in db.revisions_hors_ligne():
            pages.append({"url": f"/revision/{r['id']}", "v": r["v"], "titre": r["sujet"], "genre": r["genre"]})
        for k in db.campagnes_hors_ligne():
            pages.append({"url": f"/campagne/{k['id']}", "v": k["v"], "titre": k["titre"], "genre": "campagne"})
    if peut("notes"):
        for n in db.notes_hors_ligne():
            titre = n["titre"] or (f"Note de {n['matiere']}" if n["matiere"] else "Note sans titre")
            pages.append({"url": f"/notes/{n['id']}", "v": n["v"], "titre": titre, "genre": "note"})
    return {"pages": pages, "cartes": "/cartes/hors-ligne.json" if peut("reviser") else None}


def cartes(rendu, lien, maintenant: dt.datetime | None = None, nouvelles_max: int | None = None) -> dict:
    """Toutes les cartes des paquets actifs du compte, prêtes à afficher sans le serveur.

    `rendu` : texte → HTML (formules comprises, filtre « maths ») ; `lien` : repère → adresse du cours/de la note."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    res, neuve = [], {}
    for k in db.cartes_hors_ligne():
        echeance = k.get("echeance") or dt.datetime.combine(k["prochaine"], dt.time(), revision.PARIS)
        reperes = k.get("reperes") or {}
        source = k.get("source") or ""
        res.append({
            "id": k["id"], "paquet": k["revision_id"], "sujet": k["sujet"],
            "recto": str(rendu(k["recto"])), "verso": str(rendu(k["verso"])),
            "echeance": echeance.astimezone(dt.timezone.utc).isoformat(), "nouvelle": k.get("vue_le") is None,
            "source": ({"repere": source, "url": lien(reperes[source]),
                        "quoi": "la note" if int(reperes[source]) < 0 else "le cours"} if source in reperes and lien(reperes[source]) else None),
            "apercu": {str(n): d for n, d in revision.delais(k, maintenant, neuve).items()}})
    return {"cartes": res, "notes": {str(n): l for n, l in revision.NOTES.items()},
            "nouvelles_max": nouvelles_max or 0,
            "nouvelles_vues": db.nouvelles_vues_aujourdhui() if nouvelles_max else 0,
            "jour": maintenant.astimezone(revision.PARIS).date().isoformat(), "le": maintenant.isoformat()}


def _instant(valeur, maintenant: dt.datetime) -> dt.datetime:
    try:
        quand = dt.datetime.fromtimestamp(float(valeur) / 1000, dt.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return maintenant
    return quand if maintenant - ANCIENNETE_MAX <= quand <= maintenant else maintenant


def synchroniser(revues: list, maintenant: dt.datetime | None = None) -> dict:
    """Applique, dans l'ordre où elles ont été données, les réponses faites sans réseau.

    Chaque réponse est recalculée par FSRS à son heure à elle. Ignorées : carte supprimée ou d'un autre compte,
    note inconnue, et réponse plus ancienne que la dernière déjà enregistrée (revue entre-temps sur un autre appareil)."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    lues = []
    for r in revues if isinstance(revues, list) else []:
        if not isinstance(r, dict):
            continue
        try:
            carte_id, note = int(r.get("carte")), int(r.get("note"))
        except (TypeError, ValueError):
            continue
        lues.append((_instant(r.get("le"), maintenant), carte_id, note))
    appliquees = ignorees = 0
    for quand, carte_id, note in sorted(lues, key=lambda x: x[0]):
        carte = db.carte(carte_id)
        vue = carte and carte.get("vue_le")
        if carte is None or note not in revision.NOTES or (vue and vue >= quand):
            ignorees += 1
            continue
        db.maj_carte(carte_id, note, revision.repetition(carte, note, quand), quand)
        memoire.essayer(memoire.apres_carte, carte_id)
        appliquees += 1
    return {"appliquees": appliquees, "ignorees": ignorees}
