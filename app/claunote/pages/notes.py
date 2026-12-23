"""Notes : liste, éditeur, versions, partage, import.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import datetime as dt
import tempfile
from collections import defaultdict
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit
from fastapi import File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import Markup
from starlette.concurrency import run_in_threadpool
from claunote import collage, comptes, configs, db, emploi_du_temps, notes, pdf, pronote, supprimes
from claunote.agent import NIVEAUX
from claunote.jsonrapide import ReponseJSON as JSONResponse

from claunote.main import (EXTRAIT_MAX, NOTES_PAR_GROUPE, _fait, _heure_fr, _instant, _rang_niveau, _sans_erreur, _suite_sure, _visibilite, apercu_en_cours, app, matiere_lisible, moi, rendu_note, templates)


def _matieres_note() -> list[dict]:
    """Matières proposées pour une note : celles de ses cours, des cours qu'il lit en partage, et de ses notes.
    L'année la plus récente d'abord."""
    vues: dict[tuple, dict] = {}
    sources = [db.niveaux_matieres_comptes(), db.matieres_notes()]
    if not comptes.est_admin(moi()):
        sources.append(db.bibliotheque_partagee())
    for liste in sources:
        for r in liste:
            if r.get("matiere"):
                vues.setdefault((r.get("niveau"), r["matiere"]), {"niveau": r.get("niveau"), "matiere": r["matiere"]})
    return sorted(vues.values(), key=lambda m: (-_rang_niveau(m["niveau"] or ""), m["niveau"] or "",
                                                 m["matiere"].lower()))


def _a_l_auteur(n: dict) -> bool:
    return bool(moi()) and n.get("compte_id") == moi()["id"]


def _lire_champs_note(f) -> dict:
    """Champs envoyés par l'éditeur (seulement ceux présents : l'enregistrement automatique peut n'envoyer que le texte)."""
    champs = {}
    if "titre" in f:
        champs["titre"] = (f.get("titre") or "").strip()[:notes.TITRE_MAX]
    if "contenu" in f:
        contenu = (f.get("contenu") or "").replace("\r\n", "\n")
        if len(contenu) > notes.CONTENU_MAX:
            raise HTTPException(413, "note trop longue : coupe-la en plusieurs notes")
        champs["contenu"] = contenu
    if "matiere" in f:
        valeur = f.get("matiere") or ""
        if valeur == "__autre__":
            valeur = f"{f.get('niveau_autre') or ''}|{(f.get('matiere_autre') or '').strip()}"
        champs["niveau"], champs["matiere"] = notes.matiere_choisie(valeur)
    if "document_id" in f:
        brut = str(f.get("document_id") or "")
        doc = db.cours_lisible(int(brut)) if brut.isdigit() else None
        champs["document_id"] = doc["id"] if doc else None
        if doc and not champs.get("matiere") and "matiere" not in f:
            champs["niveau"], champs["matiere"] = doc["niveau"], doc["matiere"]
    return champs


def _groupes_notes(liste: list[dict]) -> list[dict]:
    """Épinglées d'abord, puis une section par matière (l'année la plus récente d'abord), les libres à la fin."""
    epinglees = [n for n in liste if n["epinglee"]]
    par_matiere: dict[tuple, list] = defaultdict(list)
    for n in liste:
        if not n["epinglee"]:
            par_matiere[(n["niveau"], n["matiere"])].append(n)
    cles = sorted((k for k in par_matiere if k[1]), key=lambda k: (-_rang_niveau(k[0] or ""), k[1].lower()))
    groupes = [{"titre": "Épinglées", "notes": epinglees, "cle": "epinglees"}] if epinglees else []
    groupes += [{"titre": k[1], "niveau": k[0], "notes": par_matiere[k], "cle": f"{k[0] or ''}|{k[1]}"} for k in cles]
    if par_matiere.get((None, None)):
        groupes.append({"titre": "Sans matière", "notes": par_matiere[(None, None)], "cle": "libres"})
    return groupes


TRIS_NOTES = {"modifiee": "Tri : modifiées", "creee": "Tri : créées", "titre": "Tri : A → Z"}


@app.get("/notes", response_class=HTMLResponse)
def page_notes(request: Request, q: str = "", m: str = "", vue: str = "", tri: str = "", genre: str = ""):
    archivees = vue == "archives"
    genre = "config" if genre == "config" else ""   # « Configs » : le carnet de configs SISR (configs.py)
    libres = m == "libres"
    niveau, matiere = (None, None) if libres else notes.matiere_choisie(m)
    # Le tri choisi est gardé sur l'appareil (cookie) : l'onglet Notes le reprend
    tri_choisi = tri if tri in TRIS_NOTES else request.cookies.get("notes_tri", "")
    tri_choisi = tri_choisi if tri_choisi in TRIS_NOTES else "modifiee"
    liste = db.notes(q[:200], niveau, matiere, libres, archivees, tri=tri_choisi, genre=genre or None)
    # Les notes publiques des autres comptes, ici aussi (lecture seule) ; « Tout voir » les a déjà dans la liste
    publiques = ([] if archivees or (moi() or {}).get("tout_voir")
                 else db.notes(q[:200], niveau, matiere, libres, publiques_des_autres=True, tri=tri_choisi,
                               genre=genre or None))
    contexte = {"liste": liste, "publiques": publiques, "groupes": [] if q.strip() or archivees else _groupes_notes(liste),
                "q": q, "m": m, "vue": "archives" if archivees else "", "genre": genre, "nb": db.nb_notes(), "tri": tri_choisi,
                "tris": TRIS_NOTES, "par_groupe": NOTES_PAR_GROUPE,
                "matieres": db.matieres_notes(), "moi_id": (moi() or {}).get("id")}
    if request.headers.get("HX-Request") and request.headers.get("HX-Target") == "resultats-notes":
        reponse = templates.TemplateResponse(request, "_notes_liste.html", contexte)
    else:
        reponse = templates.TemplateResponse(request, "notes.html", contexte)
    if tri in TRIS_NOTES:
        reponse.set_cookie("notes_tri", tri, max_age=400 * 86400, samesite="lax", httponly=True)
    return reponse


def _page_note(request: Request, n: dict | None, pre: dict | None = None, statut: int = 200) -> HTMLResponse:
    pre = pre or {}
    doc_id = (n or pre).get("document_id")
    cours = db.cours_lisible(doc_id) if doc_id else None
    niveau, matiere = (n or pre).get("niveau"), (n or pre).get("matiere")
    choix = _matieres_note()
    if matiere and not any(c["matiere"] == matiere and c["niveau"] == niveau for c in choix):
        choix.insert(0, {"niveau": niveau, "matiere": matiere})
    lecture = bool(n) and (not _a_l_auteur(n) or bool(apercu_en_cours()))
    return templates.TemplateResponse(request, "note.html", {
        "n": n, "pre": pre, "cours": cours, "choix": choix, "niveaux": NIVEAUX, "lecture": lecture,
        "rendu": rendu_note(n["contenu"]) if n else "",
        "cours_matiere": db.cours_pour_note(niveau, matiere) if matiere and niveau and not lecture else [],
        "a_moi_note": bool(n) and _a_l_auteur(n), "moi_id": (moi() or {}).get("id"),
        "choisi": cours["id"] if cours else None}, status_code=statut)


def _depuis_creneau(nom_pronote: str, jour: dt.date) -> dict:
    """Matière (celle des cours classés, l'année la plus récente) et titre d'une note prise pendant un cours."""
    nom = matiere_lisible(nom_pronote)
    de = "d'" if nom[:1].lower() in "aeéèêiouyh" else "de "
    pre = {"titre": f"Cours {de}{nom} du {jour:%d/%m}"[:notes.TITRE_MAX]}
    rangees = db.niveaux_matieres()
    trouvee = pronote.trouver_matiere(nom_pronote, sorted({r["matiere"] for r in rangees}))
    if trouvee:
        pre["niveau"] = max((r["niveau"] for r in rangees if r["matiere"] == trouvee), key=_rang_niveau)
        pre["matiere"] = trouvee
    return pre


def _cours_en_ce_moment() -> dict | None:
    """Le cours de l'emploi du temps qui a lieu maintenant (ni annulé, ni en entreprise) ; deux à la fois : le dernier
    commencé. Droit ou fonctionnalité Scolarité coupés : rien."""
    if not comptes.peut(moi(), "agenda"):
        return None
    maintenant = dt.datetime.now(pronote.PARIS)
    jours = _sans_erreur(lambda: emploi_du_temps.jours(maintenant.date(), 1)) or []
    en_cours = [c for j in jours for c in j["creneaux"] if c["debut"] <= maintenant < c["fin"] and c.get("matiere")
                and not c.get("dispense") and not c.get("annule") and "annul" not in (c.get("statut") or "").lower()
                and c.get("genre", "lesson") == "lesson"]
    return max(en_cours, key=lambda c: c["debut"], default=None)


@app.get("/notes/nouvelle", response_class=HTMLResponse)
def nouvelle_note(request: Request, matiere: str = "", doc: int | None = None, pronote_: str = Query("", alias="pronote"),
                  jour: str = "", titre: str = "", genre: str = "", vide: str = ""):
    """Éditeur vide, prérempli depuis une matière, un cours (doc) ou un créneau de l'Agenda (pronote) ; sans rien de
    demandé, depuis le cours en ce moment dans l'emploi du temps (`vide=1` : non merci).
    genre=config : une config d'équipement (carnet de configs SISR), avec un modèle à remplacer."""
    pre = {"titre": titre.strip()[:notes.TITRE_MAX], "contenu": ""}
    if genre == "config":
        pre.update(genre="config", contenu=configs.MODELE)
    pre["niveau"], pre["matiere"] = notes.matiere_choisie(matiere)
    if doc:
        cours = db.cours_lisible(doc)
        if cours:
            pre.update(document_id=cours["id"], niveau=cours["niveau"], matiere=cours["matiere"])
    elif pronote_:
        try:
            quand = dt.date.fromisoformat(jour) if jour else dt.datetime.now(pronote.PARIS).date()
        except ValueError:
            quand = dt.datetime.now(pronote.PARIS).date()
        pre.update({k: v for k, v in _depuis_creneau(pronote_, quand).items() if k != "titre" or not pre["titre"]})
    elif not (matiere or pre["titre"] or genre or vide) and (cours := _cours_en_ce_moment()):
        pre.update(_depuis_creneau(cours["matiere"], cours["debut"].date()), du_moment=True)
    return _page_note(request, None, pre)


def _reponse_auto(request: Request) -> bool:
    return request.headers.get("X-Claunote-Auto") == "1"


@app.post("/notes")
async def creer_note(request: Request):
    f = await request.form()
    champs = _lire_champs_note(f)
    cree = db.creer_note(**{k: champs.get(k) for k in ("titre", "contenu", "niveau", "matiere", "document_id")
                            if champs.get(k) is not None}, genre="config" if f.get("genre") == "config" else "note")
    if _reponse_auto(request):
        return JSONResponse({"id": cree["id"], "maj_le": cree["maj_le"].isoformat(), "url": f"/notes/{cree['id']}"})
    return RedirectResponse(f"/notes/{cree['id']}", status_code=303)


@app.post("/notes/apercu", response_class=HTMLResponse)
def apercu_note(contenu: str = Form("")):
    """Aperçu dans l'éditeur : le même rendu que la note enregistrée (formules, schémas, cases à cocher)."""
    rendu = rendu_note(contenu[:notes.CONTENU_MAX], cochables=True) if contenu.strip() else Markup('<p class="doux">Rien à afficher pour l’instant.</p>')
    return HTMLResponse(str(rendu))


NOTE_EXTRAITS = "Extraits d'articles"


@app.post("/notes/extrait")
def extrait_vers_note(article: int = Form(...), texte: str = Form("")):
    """Passage surligné dans le mode lecture d'Actualités → ajouté à sa note « Extraits d'articles », avec la source."""
    a = db.article(article)   # sous RLS : un article de son propre fil
    passage = " ".join(texte.split())[:EXTRAIT_MAX]
    if not a or not passage:
        raise HTTPException(404 if not a else 400)
    titre = (a.get("titre_ia") or a.get("titre") or "Article").replace("[", "(").replace("]", ")")
    site = (urlsplit(a.get("lien") or "").hostname or "").removeprefix("www.")
    quand = dt.datetime.now(pronote.PARIS)
    lien = (a.get("lien") or "").replace(")", "%29").replace(" ", "%20")
    source = f"[{titre}]({lien})" if lien.startswith(("http://", "https://")) else titre
    morceau = f"> {passage}\n\n— {source}{' · ' + site if site else ''} · {quand:%d/%m/%Y}"
    note_id = db.ajouter_a_note_titree(NOTE_EXTRAITS, morceau)
    return JSONResponse({"id": note_id, "url": f"/notes/{note_id}"})


@app.post("/notes/coller")
def coller_dans_note(html_: str = Form("", alias="html")):
    """Collage depuis Word, Google Docs, une page web… : le HTML du presse-papiers en Markdown (collage.py)."""
    if len(html_) > collage.HTML_MAX:
        raise HTTPException(413, "collage trop gros : colle-le en plusieurs fois")
    return JSONResponse({"markdown": collage.html_en_markdown(html_)})


DOCX_MAX = 30 * 1024 * 1024


@app.post("/notes/importer")
async def importer_dans_note(fichier: UploadFile = File(...)):
    """Un .docx choisi dans l'éditeur : son texte mis en forme (titres, listes, gras, tableaux), à insérer."""
    nom = PurePosixPath((fichier.filename or "document.docx").replace("\\", "/")).name
    if PurePosixPath(nom).suffix.lower() != ".docx":
        raise HTTPException(400, "choisis un document Word (.docx) ; un vieux .doc : ouvre-le et enregistre-le en .docx")
    contenu = await fichier.read(DOCX_MAX + 1)
    if len(contenu) > DOCX_MAX:
        raise HTTPException(413, f"document trop gros ({DOCX_MAX // 1024 // 1024} Mo au maximum)")
    with tempfile.TemporaryDirectory() as dossier:
        chemin = Path(dossier) / "document.docx"
        chemin.write_bytes(contenu)
        try:
            texte = await run_in_threadpool(collage.docx_en_markdown, chemin)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    if len(texte) > notes.CONTENU_MAX:
        raise HTTPException(413, "document trop long pour une note")
    return JSONResponse({"markdown": texte, "titre": PurePosixPath(nom).stem[:notes.TITRE_MAX]})


@app.get("/notes/pour-reviser", response_class=HTMLResponse)
def notes_pour_reviser(request: Request, niveau_matiere: str = "", deja_: str = Query("", alias="deja")):
    """Formulaire d'une fiche ou d'un quiz : ses notes de la matière choisie, à cocher pour les joindre."""
    niveau, matiere = notes.matiere_choisie(niveau_matiere)
    deja = {int(i) for i in deja_.split(",") if i.strip().isdigit()}
    liste = (db.notes_matiere(niveau, matiere) + db.notes(niveau=niveau, matiere=matiere, publiques_des_autres=True)
             if matiere else [])
    liste = [n for n in liste if n["id"] not in deja]
    return templates.TemplateResponse(request, "_notes_reviser.html", {"liste": liste, "matiere": matiere,
                                                                        "moi_id": (moi() or {}).get("id")})


@app.get("/notes/cours", response_class=HTMLResponse)
def cours_de_la_matiere(request: Request, matiere: str = "", choisi: int | None = None):
    """Les cours de la matière choisie, pour y rattacher la note (chargés quand la matière change)."""
    niveau, nom = notes.matiere_choisie(matiere)
    return templates.TemplateResponse(request, "_notes_cours.html", {
        "cours_matiere": db.cours_pour_note(niveau, nom) if nom and niveau else [], "choisi": choisi,
        "moi_id": (moi() or {}).get("id")})


def _note_a_moi(note_id: int) -> dict:
    n = db.note(note_id)
    if n is None:
        raise HTTPException(404)
    if not _a_l_auteur(n):
        raise HTTPException(403, "seul l'auteur modifie sa note")
    return n


@app.get("/notes/{note_id}", response_class=HTMLResponse)
def voir_note(request: Request, note_id: int):
    n = db.note(note_id)
    if n is None:
        if db.note_partagee(note_id):   # la note publique d'un autre compte : sa page en lecture seule
            return RedirectResponse(f"/partages/note/{note_id}", status_code=303)
        raise HTTPException(404)
    return _page_note(request, n)


@app.post("/notes/{note_id}")
async def enregistrer_note(request: Request, note_id: int):
    """Enregistrement (automatique pendant la frappe, ou bouton). `base` : la version sur laquelle l'éditeur
    travaillait ; si la note a changé ailleurs entre-temps, rien n'est écrasé (409), sauf `forcer`."""
    _note_a_moi(note_id)
    f = await request.form()
    champs = _lire_champs_note(f)
    if not champs:
        raise HTTPException(400, "rien à enregistrer")
    base = None if f.get("forcer") else (_instant(str(f.get("base") or "")) or None)
    statut, valeur = db.maj_note(note_id, base, **champs)
    if statut == "absente":
        raise HTTPException(404)
    if statut == "conflit":
        if _reponse_auto(request):
            return JSONResponse({"conflit": True, "maj_le": valeur["maj_le"].isoformat(), "titre": valeur["titre"],
                                 "contenu": valeur["contenu"]}, status_code=409)
        raise HTTPException(409, "cette note a été modifiée ailleurs entre-temps : recharge la page")
    if _reponse_auto(request):
        return JSONResponse({"maj_le": valeur.isoformat(), "heure": _heure_fr(valeur)})
    return RedirectResponse(f"/notes/{note_id}", status_code=303)


@app.post("/notes/{note_id}/visibilite")
def visibilite_note(note_id: int, valeur: str = Form(...)):
    return _visibilite("notes", note_id, valeur, f"/notes/{note_id}")


@app.post("/notes/{note_id}/lier")
def lier_note(note_id: int, document_id: str = Form(""), suite: str = Form("")):
    """Rattache sa note à un cours qu'il peut lire (depuis la page du cours), ou la détache (vide)."""
    _note_a_moi(note_id)
    cours = db.cours_lisible(int(document_id)) if document_id.isdigit() else None
    if document_id and cours is None:
        raise HTTPException(404, "cours introuvable")
    db.lier_note(note_id, cours["id"] if cours else None, *((cours["niveau"], cours["matiere"]) if cours else ()))
    return RedirectResponse(_suite_sure(suite) if suite else f"/notes/{note_id}", status_code=303)


def _note_lisible_historique(note_id: int) -> dict:
    """L'historique se lit comme la note elle-même (son auteur, l'admin en « Tout voir ») ; jamais partagé."""
    n = db.note(note_id)
    if n is None:
        raise HTTPException(404)
    return n


@app.get("/notes/{note_id}/historique", response_class=HTMLResponse)
def historique_note(request: Request, note_id: int):
    """Les versions gardées d'une note (fin de chaque séance d'écriture, avant un gros changement…)."""
    n = _note_lisible_historique(note_id)
    lignes = notes.avec_ecarts(db.versions_note(note_id), n)
    modifiable = _a_l_auteur(n) and not apercu_en_cours()
    return templates.TemplateResponse(request, "note_historique.html", {"n": n, "lignes": lignes,
                                                                        "modifiable": modifiable})


@app.get("/notes/{note_id}/historique/{version_id}", response_class=HTMLResponse)
def version_de_note(request: Request, note_id: int, version_id: int, vue: str = "changements"):
    """Une version : ce qui a changé depuis (par rapport à la note actuelle), ou son texte mis en forme."""
    n = _note_lisible_historique(note_id)
    v = db.version_note(note_id, version_id)
    if v is None:
        raise HTTPException(404)
    toutes = db.versions_note(note_id)
    rang = next((i for i, x in enumerate(toutes) if x["id"] == v["id"]), 0)
    plus_recente = toutes[rang - 1] if rang > 0 else None
    plus_ancienne = toutes[rang + 1] if rang + 1 < len(toutes) else None
    identique = v["contenu"] == n["contenu"] and (v["titre"] or "") == (n["titre"] or "")
    return templates.TemplateResponse(request, "note_version.html", {
        "n": n, "v": v, "vue": "texte" if vue == "texte" else "changements",
        # Lu comme « si je reviens à cette version » : de la note actuelle vers la version
        "blocs": notes.differences(n["contenu"], v["contenu"]), "identique": identique,
        "ecart": notes.ecart_mots(n["contenu"], v["contenu"]),
        "rendu": rendu_note(v["contenu"]), "plus_recente": plus_recente, "plus_ancienne": plus_ancienne,
        "modifiable": _a_l_auteur(n) and not apercu_en_cours()})


@app.post("/notes/{note_id}/historique/{version_id}/retour")
def revenir_a_version(note_id: int, version_id: int):
    """Remet la note comme dans cette version ; l'état actuel est gardé dans l'historique avant (réversible)."""
    _note_a_moi(note_id)
    if db.revenir_version_note(note_id, version_id) is None:
        raise HTTPException(404)
    return RedirectResponse(f"/notes/{note_id}?retour=1", status_code=303)


@app.post("/notes/{note_id}/historique/{version_id}/copie")
def copie_de_version(note_id: int, version_id: int):
    """Une nouvelle note avec le texte de cette version, sans toucher à la note actuelle."""
    n = _note_a_moi(note_id)
    v = db.version_note(note_id, version_id)
    if v is None:
        raise HTTPException(404)
    titre = f"{v['titre'] or notes.titre_affiche(n)} (version du {v['le'].astimezone(pronote.PARIS):%d/%m})"
    copie = db.creer_note(titre[:notes.TITRE_MAX], v["contenu"], n["niveau"], n["matiere"], n["document_id"],
                          n.get("genre") or "note")   # une config garde « Expliquer » et « Flashcards »
    return RedirectResponse(f"/notes/{copie['id']}", status_code=303)


@app.post("/notes/{note_id}/expliquer")
@app.post("/notes/{note_id}/commandes")
def config_vers_revision(request: Request, note_id: int):
    """Carnet de configs : « Explique cette config » (fiche) ou « Flashcards des commandes » (paquet), créés par
    l'IA comme toute révision (forfait, demande à l'admin…), avec la config comme seule source."""
    n = _note_a_moi(note_id)
    if n.get("genre") != "config":
        raise HTTPException(404)
    if not comptes.peut(moi(), "reviser"):
        raise HTTPException(403, "il faut le droit Réviser")
    faire = configs.expliquer if request.url.path.endswith("/expliquer") else configs.flashcards
    rev_id = faire(n)
    db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


@app.post("/notes/{note_id}/{action}")
def action_note(note_id: int, action: str, suite: str = Form("")):
    n = _note_a_moi(note_id)
    if action == "dupliquer":   # même texte, même matière et même cours ; privée, pas épinglée
        titre = f"{notes.titre_affiche(n)} (copie)"[:notes.TITRE_MAX]
        copie = db.creer_note(titre, n["contenu"], n["niveau"], n["matiere"], n["document_id"], n.get("genre") or "note")
        return RedirectResponse(f"/notes/{copie['id']}", status_code=303)
    if action == "supprimer":
        sid = supprimes.mettre_de_cote("note", notes.titre_affiche(n), [("notes", note_id)])
        return _fait(RedirectResponse(_suite_sure(suite) if suite else "/notes", status_code=303),
                     "Note supprimée", f"/supprimes/{sid}/restaurer")
    actions = {"epingler": {"epinglee": True}, "detacher": {"epinglee": False},
               "archiver": {"archive_le": dt.datetime.now(dt.timezone.utc), "epinglee": False},
               "restaurer": {"archive_le": None}}
    if action not in actions:
        raise HTTPException(404)
    db.changer_note(note_id, **actions[action])
    return RedirectResponse(_suite_sure(suite) if suite else f"/notes/{note_id}", status_code=303)


@app.get("/notes/{note_id}/telecharger")
def telecharger_note(note_id: int):
    n = db.note(note_id) or db.note_partagee(note_id)
    if n is None:
        raise HTTPException(404)
    return Response(notes.markdown_complet(n), media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(notes.nom_fichier(n))}"})


@app.get("/notes/{note_id}/pdf")
async def note_en_pdf(note_id: int):
    """La note mise en page (titres, tableaux, formules, schémas), à imprimer ou envoyer."""
    n = db.note(note_id) or db.note_partagee(note_id)
    if n is None:
        raise HTTPException(404)
    contenu = await run_in_threadpool(pdf.note_pdf, n)
    nom = notes.nom_fichier(n).removesuffix(".md") + ".pdf"
    return Response(contenu, media_type="application/pdf", headers={
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(nom)}"})
