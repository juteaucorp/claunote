"""Cours : bibliothèque, documents, recherche, partages, pièces jointes.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import httpx
import json
import mimetypes
from collections import defaultdict
from pathlib import PurePosixPath
from urllib.parse import quote, urlencode
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import Markup
from claunote import agent, anki, comptes, db, kdrive_seul, main, notes, notions, pdf, question, rangement, recherche as recherche_globale, revision, tags
from claunote.agent import NIVEAUX, TYPES
from claunote.kdrive import KDrive, ou_disparu

from claunote.main import (NOTES_PAR_GROUPE, _entier_ou_rien, _fait, _notes_citees, _page_carte_mentale, _pdf, _servir, _suite_sure, _supprimer, _visibilite, app, avec_sources, genre_apercu, message_visibilite, moi, rendu_markdown, rendu_note, precharger_pastilles, templates)


@app.get("/bibliotheque/carte", response_class=HTMLResponse)
def page_carte_notions(request: Request):
    """Carte des notions : tes cours reliés par le sens, d'une année à l'autre (notions.py, pgvector + d3)."""
    return templates.TemplateResponse(request, "carte_notions.html", {"carte": notions.carte()})


@app.get("/bibliotheque", response_class=HTMLResponse)
def bibliotheque(request: Request):
    precharger_pastilles()   # la page demande aussi une partie des compteurs du menu
    arbre = defaultdict(lambda: defaultdict(list))
    for r in db.bibliotheque():
        arbre[r["niveau"]][r["matiere"]].append(r)
    # « Tout voir » mélange les comptes : « Publique » ne se dit que de ses propres matières
    partage = db.plusieurs_comptes() and not (moi() or {}).get("tout_voir")
    # Chacun voit ici, en plus des siens, les cours publics des autres comptes (lecture seule), admin compris.
    # « Tout voir » montre déjà tout dans l'arbre : pas de doublon.
    autres = defaultdict(lambda: defaultdict(list))
    if not (moi() or {}).get("tout_voir"):
        for r in db.bibliotheque_partagee():
            autres[r["niveau"]][r["matiere"]].append(r)
    # Les notes de chaque matière (onglet Notes) : leur nombre sur sa ligne. Une matière qui n'a encore que des notes
    # a quand même sa ligne ; les notes publiques des autres sont comptées sur la ligne de leurs cours publics, ou sur
    # la sienne s'il a la même matière.
    notes_matiere: dict = {}
    if comptes.peut(moi(), "notes"):
        tout_voir = bool((moi() or {}).get("tout_voir"))
        for (niv, mat), n in db.notes_par_matiere().items():
            total = n["miennes"] + (0 if tout_voir else n["publiques"])
            if not total:
                continue
            notes_matiere[(niv, mat)] = total
            if n["miennes"] or mat in arbre[niv]:
                arbre[niv][mat]                       # ligne créée si elle n'a encore aucun cours
            elif mat not in autres[niv]:
                autres[niv][mat]
        arbre = {niv: dict(sorted(m.items(), key=lambda x: x[0].lower())) for niv, m in arbre.items() if m}
        autres = {niv: dict(sorted(m.items(), key=lambda x: x[0].lower())) for niv, m in autres.items() if m}
    niveaux = [n for n in reversed(NIVEAUX) if n in arbre]  # le plus récent (BTS2) en haut, le collège en bas
    niveaux_autres = [n for n in reversed(NIVEAUX) if n in autres] + sorted(n for n in autres if n and n not in NIVEAUX)
    publiques = db.matieres_publiques() if partage else set()

    def ligne(niveau: str, matiere: str, types: list[dict], a_moi: bool) -> dict:
        docs = sum(t["n"] for t in types)
        # Chez les autres : les notes seulement si la matière n'est pas déjà dans la sienne (elles y sont comptées)
        notes_ici = notes_matiere.get((niveau, matiere), 0) if a_moi or matiere not in arbre.get(niveau, {}) else 0
        return {"nom": matiere, "docs": docs, "notes": notes_ici, "publique": a_moi and (niveau, matiere) in publiques,
                "url": _adresse_liste(niveau, matiere, partages=not a_moi) if docs else _adresse_notes(niveau, matiere),
                "auteurs": sorted({a for t in types for a in t.get("auteurs") or []}, key=str.lower)}

    return templates.TemplateResponse(request, "bibliotheque.html", {
        "niveaux": [{"niveau": n, "matieres": [ligne(n, m, t, True) for m, t in arbre[n].items()]} for n in niveaux],
        "niveaux_autres": [{"niveau": n, "matieres": [ligne(n, m, t, False) for m, t in autres[n].items()]} for n in niveaux_autres],
        "nb_hors_cours": db.nb_hors_cours()})


def _adresse_notes(niveau: str | None, matiere: str) -> str:
    return "/bibliotheque/notes?" + urlencode({"niveau": niveau or "", "matiere": matiere})


def _tete_matiere(niveau: str | None, matiere: str, actif: str, partages: bool = False) -> dict:
    """En-tête d'une matière (_matiere_tete.html) : filtres « Tous · Cours · TP… · Notes » avec leurs nombres, et public
    ou privé. `actif` : le type affiché, "" (tous) ou "notes" ; `partages` : les cours publics des autres comptes."""
    compte, notes_ici = moi() or {}, {"miennes": 0, "publiques": 0}
    if comptes.peut(compte, "notes"):
        notes_ici = db.notes_par_matiere().get((niveau, matiere), notes_ici)

    def nombres(lignes: list[dict]) -> dict[str, int]:
        return {r["type"]: r["n"] for r in lignes if (r["niveau"], r["matiere"]) == (niveau, matiere)}

    par_type = nombres(db.bibliotheque_partagee() if partages else db.bibliotheque())
    a_moi = not partages and bool(par_type or notes_ici["miennes"])
    if actif == "notes" and not a_moi and not compte.get("tout_voir"):   # que des notes publiques : les cours aussi sont chez les autres
        par_type, partages = nombres(db.bibliotheque_partagee()), True
    filtres = []
    if par_type:
        filtres = [{"nom": "Tous", "n": sum(par_type.values()), "url": _adresse_liste(niveau, matiere, partages=partages),
                    "actif": not actif}]
        filtres += [{"nom": t, "n": par_type[t], "url": _adresse_liste(niveau, matiere, t, partages=partages), "actif": actif == t}
                    for t in sorted(filter(None, par_type), key=lambda t: (TYPES.index(t) if t in TYPES else len(TYPES), t))]
    total = notes_ici["miennes"] + (0 if compte.get("tout_voir") else notes_ici["publiques"])
    if total and not (partages and actif != "notes" and matiere in _matieres_a_moi(niveau)):
        filtres.append({"nom": "Notes", "n": total, "url": _adresse_notes(niveau, matiere), "actif": actif == "notes"})
    # « Tout voir » mélange les comptes : public ou privé reste sur ses propres données
    vis = None
    if a_moi and niveau and db.plusieurs_comptes() and not compte.get("tout_voir"):
        vis = "public" if (niveau, matiere) in db.matieres_publiques() else "prive"
    return {"filtres": filtres, "vis": vis}


def _matieres_a_moi(niveau: str | None) -> set[str]:
    return {r["matiere"] for r in db.bibliotheque() if r["niveau"] == niveau}


@app.get("/bibliotheque/notes", response_class=HTMLResponse)
def notes_de_la_matiere(request: Request, niveau: str = "", matiere: str = ""):
    """Onglet Cours › une matière › ses notes : les siennes (prises dans l'onglet Notes) et celles que les autres
    comptes ont rendues publiques, en lecture seule. Mêmes règles que l'onglet Notes (la base filtre par compte)."""
    if not comptes.peut(moi(), "notes"):
        raise HTTPException(403)
    niveau, matiere = niveau.strip()[:40] or None, matiere.strip()[:120]
    if not matiere:
        return RedirectResponse("/bibliotheque", status_code=303)
    liste = db.notes("", niveau, matiere)
    publiques = [] if (moi() or {}).get("tout_voir") else db.notes("", niveau, matiere, publiques_des_autres=True)
    return templates.TemplateResponse(request, "bibliotheque_notes.html", {
        "niveau": niveau, "matiere": matiere, "liste": liste, "publiques": publiques, "groupes": [], "q": "",
        "m": f"{niveau or ''}|{matiere}", "vue": "", "par_groupe": NOTES_PAR_GROUPE, "sans_matiere": True,
        "moi_id": (moi() or {}).get("id"), **_tete_matiere(niveau, matiere, "notes")})


@app.get("/liste", response_class=HTMLResponse)
def liste(request: Request, niveau: str = "", matiere: str = "", type: str = "", tag: str = ""):
    """Cours d'une matière : d'un type (« Cours », « TP »…) ou tous, filtrés par tag (tags.py)."""
    if not (niveau and matiere):   # adresse incomplète (lien tronqué, ancien favori) : retour à Cours, pas une erreur brute
        return RedirectResponse("/bibliotheque", status_code=303)
    tag = tag.strip()[:tags.LONGUEUR_MAX]
    return templates.TemplateResponse(request, "liste.html", {
        "niveau": niveau, "matiere": matiere, "type": type, "tag": tag, "docs": db.liste(niveau, matiere, type, tag),
        "tags_matiere": db.tags_matiere(niveau, matiere, type), "sans_tags": db.nb_sans_tags(niveau, matiere),
        "tags_ia": agent.forfait_autorise(), **_tete_matiere(niveau, matiere, type)})


@app.get("/doc/{doc_id}", response_class=HTMLResponse)
def document(request: Request, doc_id: int):
    doc = db.document(doc_id)
    if doc is None:
        if db.document_partage(doc_id):   # un cours public d'un autre compte (cité par le chat, une fiche) : sa page en lecture seule
            return RedirectResponse(f"/partages/doc/{doc_id}", status_code=303)
        raise HTTPException(404)
    # Aperçu : le fichier lui-même s'il s'affiche dans le navigateur, sinon son autre format (PDF d'un
    # PowerPoint), sinon rien (un .pptx dans une iframe fait planter Safari sur iPhone).
    apercu, variante = genre_apercu(doc["nom"]), 0
    if apercu is None and doc.get("variante_nom") and genre_apercu(doc["variante_nom"]):
        apercu, variante = genre_apercu(doc["variante_nom"]), 1
    return templates.TemplateResponse(request, "document.html", {
        "doc": doc, "transcription": rendu_markdown(doc["transcription"]), "apercu": apercu, "variante": variante,
        "format": PurePosixPath(doc["nom"]).suffix.lstrip(".").upper(),
        "niveaux": NIVEAUX, "types": TYPES, "matieres": db.matieres(),
        "tags_matiere": db.tags_matiere(doc["niveau"], doc["matiere"]) if doc["matiere"] else [],
        "matiere_publique": (doc["niveau"], doc["matiere"]) in db.matieres_publiques()
        if doc["statut"] == "classe" and db.plusieurs_comptes() else False,
        **_notes_du_cours(doc)})


def _notes_du_cours(doc: dict) -> dict:
    """Section « Notes » de la page d'un cours : ses notes rattachées, les notes publiques des autres sur ce
    cours, et ses notes de la matière pas encore liées (à lier en un appui)."""
    if not comptes.peut(moi(), "notes") or doc.get("statut") != "classe":
        return {"notes_cours": [], "notes_publiques_cours": [], "notes_a_lier": []}
    return {"notes_cours": db.notes_du_document(doc["id"]),
            "notes_publiques_cours": db.notes_publiques_du_document(doc["id"]),
            "notes_a_lier": db.notes_a_lier(doc.get("niveau"), doc.get("matiere"), doc["id"])}


@app.get("/doc/{doc_id}/carte-mentale", response_class=HTMLResponse)
def carte_mentale_document(request: Request, doc_id: int):
    doc = db.document(doc_id)
    if doc is None:
        raise HTTPException(404)
    return _page_carte_mentale(request, doc["transcription"] or "", doc["titre"] or doc["nom"], f"/doc/{doc_id}")


@app.get("/doc/{doc_id}/fichier")
def fichier(doc_id: int, variante: int = 0):
    """Sert le scan original (ou son autre format), récupéré à la volée depuis kDrive."""
    doc = db.document(doc_id)
    if doc is None or (variante and not doc.get("variante_kdrive_id")):
        raise HTTPException(404)
    if variante:
        return _servir(doc["variante_kdrive_id"], doc["variante_nom"])
    return _servir(doc["kdrive_id"], doc["nom"])


PAR_PAGE_RECHERCHE = 30


@app.get("/recherche", response_class=HTMLResponse)
def recherche(request: Request, q: str = "", page: str = "", dans: str = ""):
    """Recherche globale (recherche.py) : cours, notes, révisions et Actualités, par les mots et par le sens.
    « Tout » : les meilleurs de chaque rubrique ; une rubrique ouverte (`dans`) : tous ses résultats. Cours :
    résultats exacts (tous les mots) par pages de 30, sans limite, puis « aussi en rapport » (passages proches)."""
    rubriques = recherche_globale.rubriques(moi())
    if not rubriques:   # aucune rubrique ouverte à ce compte (droits, fonctionnalités coupées) : pas de recherche
        raise HTTPException(404)
    dans = dans if dans in dict(rubriques) else ""
    page = max(_entier_ou_rien(page) or 1, 1) if dans == "cours" else 1
    contexte = {"q": q, "dans": dans, "rubriques_recherche": rubriques, "trouves": {}, "sections": {}, "resultats": [],
                "proches": [], "total": 0, "page": page, "suivante": False, "debut": (page - 1) * PAR_PAGE_RECHERCHE,
                "genres": revision.COURTS, "moi_id": (moi() or {}).get("id")}
    if not q.strip():
        return templates.TemplateResponse(request, "recherche.html", contexte)
    vecteur = recherche_globale.vecteur(q)
    if "cours" in dict(rubriques) and dans in ("", "cours"):
        _recherche_cours(q, page, vecteur, dans == "cours", contexte)
    for cle, _ in rubriques:
        if cle != "cours" and dans in ("", cle):
            montrer = recherche_globale.MAX if dans else recherche_globale.PAR_RUBRIQUE
            contexte["sections"][cle], contexte["trouves"][cle] = recherche_globale.chercher(cle, q, vecteur, montrer)
    return templates.TemplateResponse(request, "recherche.html", contexte)


def _recherche_cours(q: str, page: int, vecteur, ouverte: bool, contexte: dict) -> None:
    """Cours de la recherche : les siens et les cours publics des autres (comme la Bibliothèque)."""
    par_page = PAR_PAGE_RECHERCHE if ouverte else recherche_globale.PAR_RUBRIQUE
    with db.partages():
        resultats = db.recherche(q, par_page + 1, (page - 1) * par_page)
        suivante = len(resultats) > par_page
        resultats = resultats[:par_page]
        total = len(resultats) + (page - 1) * par_page
        if suivante or page > 1:
            total = db.recherche_total(q)
        proches = []
        if page == 1:
            try:
                vus = {r["id"] for r in resultats}
                vises = tags.dans_texte(q, db.tags_du_compte())   # « vpn » : les cours du tag VPN remontent
                passages = db.chercher_passages(question.requete(q), vecteur, limite=20, tags=vises)
                for p in question.reordonner(q, passages, 20, sens=vecteur is not None):
                    if p["document_id"] not in vus:
                        vus.add(p["document_id"])
                        proches.append({**p, "id": p["document_id"], "par_sens": True})
            except Exception as e:  # index pas encore créé : la recherche exacte suffit
                print(f"recherche par passages impossible : {e}", flush=True)
    proches = proches[:8]
    contexte.update(resultats=resultats, proches=proches, total=total, suivante=suivante and ouverte)
    contexte["trouves"]["cours"] = total + len(proches)
    if not ouverte:   # « Tout » : les meilleurs cours, complétés par les plus proches
        contexte["resultats"] = (resultats + proches)[:recherche_globale.PAR_RUBRIQUE]
        contexte["proches"] = []


@app.post("/doc/{doc_id}/classer")
def classer(doc_id: int, niveau: str = Form(...), matiere: str = Form(...), type: str = Form(...),
            retour: str = Form("/a-verifier")):
    """Classement manuel. Le worker déplace ensuite le scan et sa transcription dans le bon dossier kDrive
    (comme pour Organiser) : la page répond tout de suite, même si kDrive est lent ou en panne."""
    doc = db.document(doc_id)
    if doc is None or niveau not in NIVEAUX or type not in TYPES or not matiere.strip():
        raise HTTPException(400, "classement invalide")
    db.maj(doc_id, statut="classe", niveau=niveau, matiere=matiere.strip()[:120], type=type, confiance=1.0, note=None,
           erreur=None, relire=False, a_ranger=True)
    db.demander_scan()  # réveille le worker : il déplace les fichiers dans kDrive
    return RedirectResponse(_suite_sure(retour), status_code=303)


@app.post("/doc/{doc_id}/tags")
def changer_tags(doc_id: int, tags_saisis: str = Form("", alias="tags")):
    """Tags du cours choisis à la main (« Réseau, VPN ») : l'IA ne les remplacera plus (tags.py)."""
    doc = db.document(doc_id)
    if doc is None:
        raise HTTPException(404)
    choisis = tags.depuis_saisie(tags_saisis)
    # Même orthographe que les tags déjà utilisés dans la matière (« reseau » → « Réseau »)
    choisis = tags.nettoyer(choisis, [t["tag"] for t in db.tags_matiere(doc["niveau"], doc["matiere"])] if doc["matiere"] else [],
                            maximum=8)
    if not db.poser_tags(doc_id, choisis):
        raise HTTPException(403, "ce cours n'est pas à toi")
    return _fait(RedirectResponse(f"/doc/{doc_id}", status_code=303), "Tags enregistrés" if choisis else "Tags retirés")


def _adresse_liste(niveau: str | None, matiere: str, type_: str = "", tag: str = "", partages: bool = False) -> str:
    return ("/partages" if partages else "") + "/liste?" + urlencode({k: v for k, v in (("niveau", niveau), ("matiere", matiere), ("type", type_), ("tag", tag)) if v})


@app.post("/liste/tags/renommer")
def renommer_un_tag(niveau: str = Form(...), matiere: str = Form(...), ancien: str = Form(...), nouveau: str = Form(""),
                    type: str = Form(""), retirer: str = Form("")):
    """Renommer un tag dans toute la matière, le fusionner avec un autre (même nom), ou le retirer (nom vide)."""
    if retirer:
        nouveau = ""
    propre = tags.propre(nouveau) if nouveau.strip() else None
    if nouveau.strip() and propre is None:
        raise HTTPException(400, "tag invalide (30 caractères au plus)")
    connus = {tags.cle(t["tag"]): t["tag"] for t in db.tags_matiere(niveau, matiere)}
    if propre:
        propre = connus.get(tags.cle(propre), propre) if tags.cle(propre) != tags.cle(ancien) else propre
    n = db.renommer_tag(niveau, matiere, ancien, propre)
    texte = (f"« {ancien} » retiré de {n} cours" if not propre else f"« {ancien} » → « {propre} » sur {n} cours")
    return _fait(RedirectResponse(_adresse_liste(niveau, matiere, type, propre or ""), status_code=303), texte)


@app.post("/liste/tags/reproposer")
def reproposer_les_tags(niveau: str = Form(...), matiere: str = Form(...), type: str = Form("")):
    """L'IA repasse sur les cours de la matière (sauf les tags choisis à la main), en gardant le vocabulaire."""
    if not agent.forfait_autorise():
        raise HTTPException(403, "les tags par l'IA demandent le forfait Claude : pose-les à la main sur chaque cours")
    n = db.reproposer_tags(niveau, matiere)
    db.demander_scan()
    return _fait(RedirectResponse(_adresse_liste(niveau, matiere, type), status_code=303),
                 f"{n} cours repassent par l'IA : les tags arrivent dans quelques minutes")


@app.post("/doc/{doc_id}/hors-cours")
def mettre_hors_cours(doc_id: int, retour: str = Form("/hors-cours")):
    """Document administratif ou sans intérêt pour réviser : rangé à part, hors de la bibliothèque."""
    doc = db.document(doc_id)
    if doc is None or doc["statut"] == "nouveau":
        raise HTTPException(400, "document en cours d'analyse")
    db.maj(doc_id, statut="hors_cours", note=None, erreur=None, a_ranger=True)
    db.demander_scan()  # le worker le range dans Etudes/hors-cours
    return RedirectResponse(_suite_sure(retour), status_code=303)


@app.get("/hors-cours", response_class=HTMLResponse)
def page_hors_cours(request: Request):
    return templates.TemplateResponse(request, "hors_cours.html", {
        "docs": db.hors_cours(None), "niveaux": NIVEAUX, "types": TYPES, "matieres": db.matieres()})


@app.post("/doc/{doc_id}/supprimer")
def supprimer_document(doc_id: int, retour: str = Form("/a-verifier")):
    if not _supprimer(doc_id):
        raise HTTPException(404)
    db.demander_scan()
    return RedirectResponse(_suite_sure(retour), status_code=303)


@app.post("/doc/{doc_id}/reessayer")
def reessayer(doc_id: int, retour: str = Form("/a-verifier")):
    """Relance l'analyse : le worker reprend le fichier dans l'inbox kDrive."""
    doc = db.document(doc_id)
    if doc is None:
        raise HTTPException(404)
    if doc["statut"] != "erreur":  # déjà rangé ailleurs : on le remet dans l'inbox
        kd = KDrive.from_env()
        try:
            kd.move(doc["kdrive_id"], main.INBOX_ID)
        except httpx.HTTPStatusError:
            with ou_disparu(doc["nom"]):   # le fichier a disparu, ou c'est l'inbox qui est introuvable ?
                kd.stat(doc["kdrive_id"])
            raise   # le fichier est là : l'inbox manque ou est mal réglée, une vraie panne
    db.maj(doc_id, statut="nouveau", erreur=None)
    db.demander_scan()
    return RedirectResponse(_suite_sure(retour), status_code=303)


@app.get("/piece/{piece_id}")
def voir_piece(piece_id: int):
    piece = db.piece_jointe(piece_id)
    if piece is None:
        raise HTTPException(404)
    nom = piece["nom"]
    media = mimetypes.guess_type(nom)[0] or "application/octet-stream"
    # Un SVG ouvert dans le navigateur peut contenir du JavaScript : téléchargé, jamais affiché
    lisible = media == "application/pdf" or (media.startswith("image/") and media != "image/svg+xml"
                                             and not nom.lower().endswith((".heic", ".heif")))
    try:   # « kDrive seul » : la pièce est sur kDrive (gardée ensuite dans le cache de la VM)
        contenu = kdrive_seul.contenu_piece(piece)
    except httpx.HTTPStatusError as e:   # kDrive en panne : KDriveIndisponible, page d'explication
        raise HTTPException(404 if e.response.status_code == 404 else 502)
    if contenu is None:
        raise HTTPException(404)
    return Response(contenu, media_type=media, headers={
        "Content-Disposition": f"{'inline' if lisible else 'attachment'}; filename*=UTF-8''{quote(nom)}",
        "Cache-Control": "private, max-age=3600"})


@app.get("/partages/note/{note_id}", response_class=HTMLResponse)
def partage_note(request: Request, note_id: int):
    n = db.note_partagee(note_id)
    if n is None:
        raise HTTPException(404)
    cours = db.cours_lisible(n["document_id"]) if n.get("document_id") else None
    return templates.TemplateResponse(request, "partage_note.html", {"n": n, "rendu": rendu_note(n["contenu"]),
                                                                     "cours": cours})


@app.post("/doc/{doc_id}/visibilite")
def visibilite_document(doc_id: int, valeur: str = Form(...)):
    return _visibilite("documents", doc_id, valeur, f"/doc/{doc_id}")


@app.post("/bibliotheque/visibilite")
def visibilite_matiere(niveau: str = Form(...), matiere: str = Form(...), valeur: str = Form(...), suite: str = Form("/bibliotheque")):
    if valeur not in ("public", "prive"):
        raise HTTPException(400)
    db.rendre_matiere(niveau, matiere, valeur == "public")
    return _fait(RedirectResponse(_suite_sure(suite), status_code=303),
                 message_visibilite(matiere.strip()[:80], valeur == "public"))


@app.get("/partages", response_class=HTMLResponse)
def page_partages(request: Request):
    docs = db.partages_documents()
    par_auteur = defaultdict(lambda: defaultdict(list))
    for d in docs:
        par_auteur[d["auteur"]][(d["niveau"], d["matiere"])].append(d)
    return templates.TemplateResponse(request, "partages.html", {
        "par_auteur": par_auteur, "nb_docs": len(docs), "revisions": db.partages_revisions(),
        "campagnes": db.partages_campagnes(), "genres": revision.GENRES,
        "notes_partagees": db.partages_notes() if comptes.peut(moi(), "notes") else []})


@app.get("/partages/liste", response_class=HTMLResponse)
def partage_liste(request: Request, niveau: str, matiere: str, type: str = ""):
    return templates.TemplateResponse(request, "liste.html", {
        "niveau": niveau, "matiere": matiere, "type": type, "docs": db.liste_partagee(niveau, matiere, type),
        "lecture_seule": True, **_tete_matiere(niveau, matiere, type, True)})


@app.get("/partages/doc/{doc_id}", response_class=HTMLResponse)
def partage_document(request: Request, doc_id: int):
    doc = db.document_partage(doc_id)
    if doc is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "partage_doc.html", {
        "doc": doc, "transcription": rendu_markdown(doc["transcription"]), **_notes_du_cours(doc)})


@app.get("/partages/doc/{doc_id}/fichier")
def partage_fichier(doc_id: int):
    doc = db.document_partage(doc_id)
    if doc is None:
        raise HTTPException(404)
    return _servir(doc["kdrive_id"], doc["nom"])


@app.get("/partages/revision/{rev_id}", response_class=HTMLResponse)
def partage_revision(request: Request, rev_id: int):
    rev = db.revision_partagee(rev_id)
    if rev is None:
        raise HTTPException(404)
    reperes = rev["reperes"] or {}
    sources = db.documents_partages([i for i in reperes.values() if int(i) > 0])   # seulement les cours publics eux aussi
    visibles = {r: i for r, i in reperes.items() if i in {d["id"] for d in sources}}
    notes_lues = [(r, n) for r, n in _notes_citees(reperes) if n["public"]]   # notes publiques seulement
    visibles.update({r: -n["id"] for r, n in notes_lues})
    web = rev.get("sources_web") or []
    contenu, corrige, questions, cartes = None, None, [], []
    if rev["genre"] == "quiz":
        questions = json.loads(rev["contenu"] or "[]")
    elif rev["genre"] == "cartes":
        cartes = db.cartes_partagees(rev_id)
    else:
        def rendu(texte):
            return Markup(str(avec_sources(rendu_markdown(texte), visibles, web))
                          .replace('href="/doc/', 'href="/partages/doc/'))
        if rev["genre"] == "examen":
            sujet, corr = revision.separer_corrige(rev["contenu"])
            contenu, corrige = rendu(sujet), (rendu(corr) if corr else None)
        else:
            contenu = rendu(rev["contenu"])
    return templates.TemplateResponse(request, "partage_revision.html", {
        "rev": rev, "genres": revision.GENRES, "contenu": contenu, "corrige": corrige, "questions": questions,
        "cartes": cartes, "sources": sources, "reperes": visibles, "notes_lues": notes_lues})


# Révision publique d'un autre compte : PDF, carte mentale, export Anki, comme pour la sienne (rien ne s'écrit)

def _revision_partagee(rev_id: int) -> dict:
    rev = db.revision_partagee(rev_id)
    if rev is None:
        raise HTTPException(404)
    return rev


def _sources_partagees(reperes: dict) -> dict[int, str]:
    """{id: titre} des sources d'une révision partagée, pour le PDF : seulement les cours et notes publics."""
    ids = [int(i) for i in (reperes or {}).values()]
    titres = {d["id"]: d["titre"] or d["nom"] for d in db.documents_partages([i for i in ids if i > 0])}
    titres.update({-n["id"]: f"Note : {notes.titre_affiche(n)}"
                   for _, n in _notes_citees(reperes or {}) if n["public"]})
    return titres


@app.get("/partages/revision/{rev_id}/pdf")
def partage_revision_pdf(rev_id: int, corrige: int = 1, telecharger: int = 0):
    rev = _revision_partagee(rev_id)
    cartes = db.cartes_partagees(rev_id) if rev["genre"] == "cartes" else None
    contenu = pdf.revision_pdf(rev, _sources_partagees(rev["reperes"]), cartes, corrige=bool(corrige))
    suffixe = "" if corrige or rev["genre"] not in ("quiz", "examen") else " (sujet)"
    return _pdf(contenu, pdf.nom(f"{revision.COURTS[rev['genre']]} {rev['sujet']}{suffixe}"), bool(telecharger))


@app.get("/partages/campagne/{campagne_id}/pdf")
def partage_campagne_pdf(campagne_id: int, corrige: int = 1, telecharger: int = 0):
    """Livret d'une campagne publique : ses supports prêts, comme le sien."""
    campagne, revs = db.campagne_partagee(campagne_id)
    if campagne is None:
        raise HTTPException(404)
    revs = [r for r in (db.revision_partagee(x["id"]) for x in revs) if r]
    reperes = {}
    for r in revs:
        reperes.update({f"{r['id']}:{k}": v for k, v in (r["reperes"] or {}).items()})
    contenu = pdf.campagne_pdf(campagne, revs, _sources_partagees(reperes), corrige=bool(corrige))
    return _pdf(contenu, pdf.nom(campagne["titre"]), bool(telecharger))


@app.get("/partages/revision/{rev_id}/carte-mentale", response_class=HTMLResponse)
def partage_revision_carte_mentale(request: Request, rev_id: int):
    rev = _revision_partagee(rev_id)
    if rev["genre"] not in revision.GENRES_TEXTE:
        raise HTTPException(404)
    texte = revision.separer_corrige(rev["contenu"])[0] if rev["genre"] == "examen" else rev["contenu"]
    return _page_carte_mentale(request, revision.separer_web(texte)[0], rev["sujet"], f"/partages/revision/{rev_id}")


@app.get("/partages/revision/{rev_id}/anki")
def partage_revision_anki(rev_id: int):
    rev = _revision_partagee(rev_id)
    cartes = db.cartes_partagees(rev_id) if rev["genre"] == "cartes" else []
    if not cartes:
        raise HTTPException(404, "aucune flashcard")
    titres = _sources_partagees(rev["reperes"])
    contenu = anki.fichier([(rev_id, rev["sujet"], cartes,
                             {r: titres.get(int(i), "") for r, i in (rev["reperes"] or {}).items()})])
    nom = f"claunote-{rangement.slug(rev['sujet'])[:40]}.apkg"
    return Response(contenu, media_type="application/apkg",
                    headers={"Content-Disposition": f'attachment; filename="{nom}"'})


@app.get("/partages/campagne/{campagne_id}", response_class=HTMLResponse)
def partage_campagne(request: Request, campagne_id: int):
    campagne, revs = db.campagne_partagee(campagne_id)
    if campagne is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "partage_campagne.html", {
        "campagne": campagne, "revs": revs, "genres": revision.GENRES})
