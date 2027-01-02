"""Réviser : fiches, quiz, flashcards, campagnes, oral, duels, progression, hors ligne.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import contextvars
import datetime as dt
import json
import random
import re
import threading
import time
from collections import defaultdict
from contextlib import nullcontext
from pathlib import PurePosixPath
from urllib.parse import urlencode
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData
from claunote import points_faibles
from claunote import anki, archivage, autres_matieres, comptes, controle_pret, db, demande, duel, formules, hors_ligne, index, lecture, local, matieres, memoire, modeles, notes, notifications, pdf, points, profil, progression, pronote, question, rangement, ressources, revision, seance, supprimes, tags
from claunote.agent import ClaudeIndisponible, ErreurAgent, LimiteAtteinte, NIVEAUX
from claunote.jsonrapide import ReponseJSON as JSONResponse

from claunote.main import (MAX_PIECE, MAX_PIECES, _claude_en_pause, _sans_erreur, _fait, _heure_fr, _instant, _notes_citees, _page_carte_mentale, _pdf, _rang_niveau, _suite_sure, _visibilite, apercu_en_cours, app, avec_sources, etat_service, lien_source, matiere_lisible, moi, precharger_pastilles, rendu_markdown, templates)


HISTORIQUE_PAR_PAGE = 20
MAX_PIECES_TOTAL = 40 * 1024 * 1024


async def _pieces(f) -> list[tuple[str, bytes]]:
    """Fichiers joints au formulaire (emploi du temps, dates d'épreuves…), vérifiés : du contexte, pas des cours."""
    fichiers = [p for p in f.getlist("pieces") if getattr(p, "filename", "")]
    if len(fichiers) > MAX_PIECES:
        raise HTTPException(400, f"{MAX_PIECES} fichiers joints au maximum")
    pieces, total = [], 0
    for p in fichiers:
        nom = PurePosixPath(p.filename.replace("\\", "/")).name[:120]
        if PurePosixPath(nom).suffix.lower() not in revision.EXTENSIONS_PJ:
            raise HTTPException(400, f"« {nom} » : joins une image, un PDF, un Word, un Excel ou un texte")
        contenu = await p.read()
        if len(contenu) > MAX_PIECE:
            raise HTTPException(400, f"« {nom} » dépasse {MAX_PIECE // 1024 // 1024} Mo")
        total += len(contenu)
        if total > MAX_PIECES_TOTAL:
            raise HTTPException(400, f"{MAX_PIECES_TOTAL // 1024 // 1024} Mo de fichiers joints au maximum")
        if contenu:
            pieces.append((nom, contenu))
    return pieces


@app.get("/reviser", response_class=HTMLResponse)
def reviser(request: Request, sujet: str = "", matiere: str = "", date_eval: str = "", genre: str = "",
            filtre: str = "", m: str = "", q: str = "", page: int = 1):
    """Accueil des révisions : à faire maintenant, campagnes, historique filtrable."""
    if sujet or matiere or date_eval or genre:  # ancien lien prérempli (agenda, notifications)
        params = {k: v for k, v in {"sujet": sujet, "matiere": matiere, "date_eval": date_eval,
                                     "genre": genre}.items() if v}
        return RedirectResponse(f"/reviser/nouvelle?{urlencode(params)}", status_code=303)
    precharger_pastilles()   # la page demande aussi une partie des compteurs du menu
    page = max(page, 1)
    lignes, total = db.historique(filtre if filtre in revision.GENRES else "", m, q, HISTORIQUE_PAR_PAGE,
                                  (page - 1) * HISTORIQUE_PAR_PAGE)
    aujourdhui = dt.datetime.now(pronote.PARIS).date()
    contexte = {"genres": revision.GENRES, "courts": revision.COURTS, "lignes": lignes, "total": total,
                "page": page, "pages": max(1, -(-total // HISTORIQUE_PAR_PAGE)), "filtre": filtre, "m": m, "q": q,
                "matieres": db.matieres_revisions(), "aujourdhui": aujourdhui}
    if request.headers.get("HX-Request") and request.headers.get("HX-Target") == "historique":
        return templates.TemplateResponse(request, "_historique.html", contexte)
    campagnes = db.campagnes(None)   # toutes (non archivées) : avant, les 6 dernières seulement, les autres introuvables
    du_jour = db.campagne_du_jour(aujourdhui)
    jour = None
    if du_jour:
        jour = next((j for j in revision.jours_programme(du_jour["programme"], du_jour["faits"],
                                                          db.revisions_campagne(du_jour["id"]))
                     if j["date"] >= aujourdhui), None)
    # Les contrôles des 14 prochains jours : ce qu'il est le plus utile de réviser maintenant
    evaluations = _controles_proches()
    # Ce que les autres comptes ont rendu public (fiches, quiz, campagnes) : lisible ici, en lecture seule
    revisions_publiques = db.partages_revisions() if db.plusieurs_comptes() else []
    campagnes_publiques = db.partages_campagnes() if db.plusieurs_comptes() else []
    faibles = _sans_erreur(lambda: points_faibles.liste(moi()["id"], 5)) or []
    return templates.TemplateResponse(request, "reviser.html", {
        **contexte, "points_faibles": faibles, "seance": _sans_erreur(_seance_a_reprendre), "campagnes": campagnes, "du_jour": du_jour, "jour": jour, "compte": db.compte_revisions(),
        "revisions_publiques": revisions_publiques, "campagnes_publiques": campagnes_publiques,
        "evaluations": evaluations, "paris": pronote.PARIS,
        "a_choisir": bool(db.niveaux_matieres()) or _partages_utilisables(), "a_archiver": archivage.nb_propositions()})


def _controles_proches() -> list[dict]:
    """Avec le droit « Scolarité » seulement : ces contrôles viennent de là."""
    if not comptes.peut(moi(), "agenda"):
        return []
    noms = sorted({r["matiere"] for r in db.niveaux_matieres()})
    return [{**e, "cours": pronote.trouver_matiere(e["matiere"], noms)}
            for e in db.evenements_a_venir("evaluation", hors_ligne.JOURS_CONTROLES, a_faire=True)][:hors_ligne.NB_CONTROLES]


@app.get("/reviser/controle/{ev_id:path}", response_class=HTMLResponse)
def reviser_un_controle(request: Request, ev_id: str):
    """Ce qui est déjà prêt pour ce contrôle, tout de suite ; rien n'est créé en ouvrant la page."""
    if not comptes.peut(moi(), "agenda"):
        raise HTTPException(403, "Ton compte n'a pas le droit « Scolarité ».")
    ev = db.evenement(ev_id)
    if ev is None or ev["genre"] != "evaluation":
        raise HTTPException(404, "Ce contrôle n'existe plus.")
    pret = controle_pret.rassembler(ev)
    le = ev["le"].astimezone(pronote.PARIS)
    return templates.TemplateResponse(request, "reviser_controle.html", {
        "ev": ev, "le": le, "jours": (le.date() - dt.datetime.now(pronote.PARIS).date()).days, "pret": pret,
        "dues": db.nb_cartes_a_revoir(pret["cartes"]["id"], profil.nouvelles_max(moi()["id"])) if pret["cartes"] else 0,
        "sans_forfait": not comptes.peut_claude(moi()["id"])})


def _seance_a_reprendre() -> dict | None:
    """Session de 10 minutes laissée en route : où elle en est."""
    s = seance.en_cours(moi()["id"])
    return {"faites": len(s["faits"]), "total": len(s["etapes"])} if s and not seance.finie(s) else None


def _partages_utilisables() -> bool:
    """Un invité sans cours à lui peut réviser ceux qu'on lui partage."""
    return not comptes.est_admin(moi()) and bool(db.bibliotheque_partagee())


@app.get("/reviser/nouvelle", response_class=HTMLResponse)
def nouvelle_revision(request: Request, sujet: str = "", matiere: str = "", date_eval: str = "", genre: str = "",
                      doc: int | None = None, note: int | None = None, niveau: str = ""):
    """Formulaire d'une révision ; les paramètres le préremplissent (depuis l'agenda Pronote, un cours, une note)."""
    document = db.document(doc) if doc else None
    jointes = db.notes_choisies([note]) if note and comptes.peut(moi(), "notes") else []
    if document and comptes.peut(moi(), "notes"):   # ses notes sur ce cours et les publiques des autres
        jointes += [n for n in db.notes_du_document(document["id"]) + db.notes_publiques_du_document(document["id"])
                    if n["id"] != note]
    choix = db.niveaux_matieres_comptes()
    # Une seule année choisie d'avance : celle du lien, sinon la plus récente où la matière a des cours
    annees = sorted((c["niveau"] for c in choix if c["matiere"] == matiere), key=lambda n: (n == niveau, _rang_niveau(n)))
    return templates.TemplateResponse(request, "reviser_nouvelle.html", {
        "choix": choix, "genres": revision.GENRES, "document": document,
        "notes_jointes": jointes, "moi_id": (moi() or {}).get("id"),
        "demain": revision.jour_paris() + dt.timedelta(days=1),
        "pre": {"sujet": sujet, "matiere": f"{annees[-1]}|{matiere}" if annees else "", "date_eval": date_eval, "genre": genre or "fiche"}})


@app.get("/reviser/documents", response_class=HTMLResponse)
def choisir_documents(request: Request, niveau_matiere: str = "", nom: str = "doc_ids"):
    """Liste à cocher des cours d'une matière (chargée à la demande)."""
    niveau, _, matiere = niveau_matiere.partition("|")
    return templates.TemplateResponse(request, "_documents.html", {
        "docs": db.documents_matiere(niveau, matiere) if matiere else [], "nom": nom})


@app.post("/reviser")
async def demander_revision(request: Request):
    """Crée une demande de révision ; le worker la traite en priorité."""
    f = await request.form()
    genre, sujet, consigne = f.get("genre", ""), (f.get("sujet") or "").strip(), (f.get("consigne") or "").strip()
    date_eval, doc_id = f.get("date_eval") or "", f.get("doc_id")
    if genre not in revision.GENRES:
        raise HTTPException(400, "genre inconnu")
    try:
        eval_le = dt.date.fromisoformat(date_eval) if date_eval else None
    except ValueError:
        raise HTTPException(400, "date invalide")
    if genre == "plan" and (eval_le is None or eval_le <= revision.jour_paris()):
        raise HTTPException(400, "un plan de révision demande une date d'évaluation future")
    choisis = [int(i) for i in f.getlist("doc_ids") if str(i).isdigit()]
    if doc_id:
        doc = db.document(int(doc_id)) if str(doc_id).isdigit() else None
        if doc is None:
            raise HTTPException(404)
        ids, sujet = [int(doc_id)], sujet or doc["titre"] or doc["nom"]
    else:
        niveau, _, matiere = (f.get("niveau_matiere") or "").partition("|")
        if not matiere:
            raise HTTPException(400, "choisis un niveau et une matière")
        # Les cours cochés, sinon le sujet sert de recherche ; s'il ne trouve rien, toute la matière
        ids = choisis or db.choisir_documents(niveau, matiere, sujet) or db.choisir_documents(niveau, matiere)
        sujet = sujet or f"{matiere} ({niveau})"
    if not ids:
        raise HTTPException(400, "aucun document classé pour ce choix")
    pieces = await _pieces(f)
    if genre == "copie" and not pieces:
        raise HTTPException(400, "joins la photo de ta copie corrigée (étape 4)")
    note_ids, exclues = _choix_notes(f)
    rev_id = db.creer_revision(genre, sujet, ids, eval_le, consigne=consigne, strict=bool(f.get("strict")),
                               note_ids=note_ids, notes_exclues=exclues)
    if pieces:
        db.ajouter_pieces(pieces, revision_id=rev_id)
    db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


def _choix_notes(f) -> tuple[list[int], list[int]]:
    """(notes cochées : toujours lues, notes décochées : jamais). Les notes de la matière et des cours que le
    formulaire ne montrait pas sont choisies par le worker au moment d'écrire (worker.notes_de_revision).
    Le worker ne lit que les siennes et les publiques des autres, quels que soient les numéros envoyés."""
    if not comptes.peut(moi(), "notes"):
        return [], []
    cochees = list(dict.fromkeys(int(i) for i in f.getlist("note_ids") if str(i).isdigit()))
    vues = {int(i) for i in f.getlist("notes_vues") if str(i).isdigit()}
    return cochees, sorted(vues - set(cochees))


def descriptions_genres() -> dict:
    """Selon Mon profil : forme des fiches, taille des quiz et des paquets."""
    p = profil.lire((moi() or {}).get("id"))
    fiche = "explicative + questions" if p["fiche_forme"] == "explicative" else "synthèse dense + questions"
    return {"fiche": fiche, "quiz": f"{p['quiz_nb']} questions à choix", "cartes": f"{p['cartes_nb']} cartes à mémoriser",
            "examen": "sujet type examen + corrigé", "plan": "jour par jour jusqu'au contrôle",
            "oral": "questions du jury, réponses à la voix, note /20",
            "copie": "photo de ta copie rendue → erreurs expliquées + flashcards"}


@app.post("/reviser/demande", response_class=HTMLResponse)
def lire_demande(request: Request, texte: str = Form("")):
    """Réviser en une phrase : on montre ce qu'on a compris, avec une question là où ce n'est pas sûr."""
    if not texte.strip():
        return RedirectResponse("/reviser", status_code=303)
    choix = db.niveaux_matieres_comptes()
    aujourdhui = dt.datetime.now(pronote.PARIS).date()
    compris = demande.comprendre(texte[:1000], choix, db.evenements_a_venir("evaluation", 30, a_faire=True), aujourdhui,
                                 chercher=db.recherche)
    cochees = {f"{m['niveau']}|{m['matiere']}" for m in compris["matieres"]}
    niveaux = [n for n in reversed(NIVEAUX) if any(c["niveau"] == n for c in choix)]  # l'année en cours d'abord
    # Devant : ce qui est coché, les matières possibles d'après les cours, et sans piste toute l'année en cours
    devant = [c for c in choix if f"{c['niveau']}|{c['matiere']}" in cochees]
    if compris["incertain"]["matieres"]:
        for nom in compris["candidates"]:
            annees = [c for c in choix if c["matiere"] == nom and c["niveau"] in NIVEAUX]
            if annees:
                devant.append(max(annees, key=lambda c: NIVEAUX.index(c["niveau"])))
        if not devant and niveaux:
            devant = [c for c in choix if c["niveau"] == niveaux[0]]
    cles_devant = {f"{c['niveau']}|{c['matiere']}" for c in devant}
    autres = [(n, [c for c in choix if c["niveau"] == n and f"{n}|{c['matiere']}" not in cles_devant]) for n in niveaux]
    gabarit = "_demande.html" if request.headers.get("HX-Request") else "reviser_demande.html"
    return templates.TemplateResponse(request, gabarit, {
        "compris": compris, "phrase": demande.phrase(compris), "genres": revision.COURTS,
        "descriptions": descriptions_genres(), "cochees": cochees, "devant": devant,
        "autres": [(n, liste) for n, liste in autres if liste], "aucun_cours": not choix,
        "demain": aujourdhui + dt.timedelta(days=1)})


@app.post("/reviser/lancer")
async def lancer_demande(request: Request):
    """Crée ce qui a été compris (et corrigé à l'écran) : une révision par support, ou une campagne
    dès qu'il y a plusieurs matières."""
    f = await request.form()
    texte, sujet = (f.get("texte") or "").strip()[:1000], (f.get("sujet") or "").strip()
    genres = [g for g in revision.GENRES if g in f.getlist("genres")]
    choisies = [m for m in f.getlist("matieres") if "|" in m]
    if not genres or not choisies:
        raise HTTPException(400, "choisis au moins une matière et un support")
    try:
        eval_le = dt.date.fromisoformat(f.get("date_eval") or "") if f.get("date_eval") else None
    except ValueError:
        raise HTTPException(400, "date invalide")
    aujourdhui = dt.datetime.now(pronote.PARIS).date()
    if "plan" in genres and (eval_le is None or eval_le <= aujourdhui):
        raise HTTPException(400, "un plan de révision demande une date d'évaluation future")
    consigne = f"Demande de l'élève, dans ses mots : « {texte} »" if texte else ""
    choisies.sort(key=lambda nm: -_rang_niveau(nm.partition("|")[0]))  # l'année la plus récente d'abord
    concepts = {matieres.concept(nm.partition("|")[2]) for nm in choisies}
    if genres == ["copie"] and len(concepts) == 1:   # il manque la photo : le formulaire la demande
        niveau, _, matiere = choisies[0].partition("|")
        params = {"genre": "copie", "niveau": niveau, "matiere": matiere, "sujet": sujet, "date_eval": f.get("date_eval") or ""}
        return RedirectResponse(f"/reviser/nouvelle?{urlencode({k: v for k, v in params.items() if v})}", status_code=303)
    if "copie" in genres:
        raise HTTPException(400, "une copie corrigée a besoin de sa photo : décoche-la ici, puis demande-la seule")
    if "oral" in genres and len(concepts) > 1:
        raise HTTPException(400, "un oral blanc porte sur une seule matière : décoche l'oral, ou garde une seule matière")
    if len(concepts) > 1:
        # Plusieurs matières : une campagne (un jeu de supports par matière + un programme jour par jour)
        fin = eval_le if eval_le and eval_le > aujourdhui else aujourdhui + dt.timedelta(days=7)
        try:
            fin = max(fin, dt.date.fromisoformat(f.get("fin") or ""))
        except ValueError:
            pass
        champs = [("titre", (f.get("titre") or "").strip() or f"Révisions du {aujourdhui:%d/%m}"), ("consigne", consigne),
                  ("debut", aujourdhui.isoformat()), ("fin", min(fin, aujourdhui + dt.timedelta(days=60)).isoformat())]
        champs += [("genres", g) for g in genres if g in revision.GENRES_CAMPAGNE] or [("genres", "fiche")]
        champs += [("matieres", nm) for nm in choisies] + [(f"sujet:{nm}", sujet) for nm in choisies]
        return RedirectResponse(f"/campagne/{_creer_campagne(FormData(champs), [])}", status_code=303)
    ids, niveaux = [], []
    for nm in choisies:
        niveau, _, matiere = nm.partition("|")
        trouves = db.choisir_documents(niveau, matiere, sujet) or db.choisir_documents(niveau, matiere)
        ids += [i for i in trouves if i not in ids]
        niveaux.append(niveau)
    if not ids:
        raise HTTPException(400, "aucun cours classé pour ce choix")
    matiere = choisies[0].partition("|")[2]
    if len(niveaux) > 1:
        consigne += "\n\n" + _plusieurs_annees(matiere, niveaux)
    libelle = f"{matiere} : {sujet}" if sujet else f"{matiere} ({', '.join(niveaux)})"
    crees = [db.creer_revision(g, libelle, ids, eval_le, consigne=consigne.strip(), strict=bool(f.get("strict")))
             for g in genres]
    db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/revision/{crees[0]}" if len(crees) == 1 else "/reviser#deja", status_code=303)


def _plusieurs_annees(matiere: str, niveaux: list[str]) -> str:
    return (f"Ce support couvre {matiere} sur plusieurs années ({', '.join(reversed(niveaux))}) : reprends les notions "
            "de chacune de ces années, pas seulement la plus récente.")


def _sources(reperes: dict) -> dict[int, str]:
    """{id: titre} des cours et des notes (identifiant négatif) cités, pour le PDF."""
    ids = sorted(set((reperes or {}).values()))
    titres = {d["id"]: d["titre"] or d["nom"] for d in db.documents([i for i in ids if int(i) > 0])}
    titres.update({-n["id"]: f"Note : {notes.titre_affiche(n)}"
                   for n in db.notes_lisibles([-int(i) for i in ids if int(i) < 0])})
    return titres


@app.get("/revision/{rev_id}", response_class=HTMLResponse)
def voir_revision(request: Request, rev_id: int):
    rev = db.revision(rev_id)
    if rev is None:
        raise HTTPException(404)
    if rev["statut"] == "pret" and not request.headers.get(hors_ligne.ENTETE_PRECHARGE):
        db.noter_ouverture(rev_id)   # « pas ouverte depuis… » : base des propositions d'archivage
    reperes = rev["reperes"] or {}
    web = rev.get("sources_web") or []
    contenu, corrige, questions, cartes, oral = None, None, [], [], None
    if rev["statut"] == "pret" or (rev.get("retouche") and rev.get("contenu")):  # modification en cours : l'actuel reste lisible
        if rev["genre"] == "quiz":
            questions = json.loads(rev["contenu"])
        elif rev["genre"] == "cartes":
            cartes = db.cartes(rev_id)
        elif rev["genre"] == "oral":
            oral = json.loads(rev["contenu"])
        elif rev["genre"] == "examen":
            sujet, corr = revision.separer_corrige(rev["contenu"])
            contenu = avec_sources(rendu_markdown(sujet), reperes, web)
            corrige = avec_sources(rendu_markdown(corr), reperes, web) if corr else None
        else:
            contenu = avec_sources(rendu_markdown(rev["contenu"]), reperes, web)
            if rev["genre"] == "copie":   # les flashcards de ses erreurs
                cartes = db.cartes(rev_id)
    # Sources : ses cours, et ceux qu'on lui partage (un invité fait aussi ses fiches avec les cours de l'admin)
    with (nullcontext() if comptes.est_admin(moi()) else db.partages()):
        sources = db.documents([i for i in reperes.values() if int(i) > 0])
    par_id = {d["id"]: d for d in sources}
    notes_lues = _notes_citees(reperes)
    # Cours d'autres matières vraiment cités (lus avant le web, autres_matieres.py)
    ailleurs = set(autres_matieres.cites(reperes, rev.get("doc_ids"), rev.get("contenu") or ""))
    return templates.TemplateResponse(request, "revision.html", {
        "rev": rev, "genres": revision.GENRES, "contenu": contenu, "corrige": corrige, "questions": questions,
        "cartes": cartes, "reperes": reperes, "sources": sources or notes_lues, "notes_lues": notes_lues,
        "moi_id": (moi() or {}).get("id"),
        "cours": [(r, par_id[i]) for r, i in reperes.items() if i in par_id],
        "ailleurs": ailleurs,
        "matieres_ailleurs": list(dict.fromkeys(par_id[i]["matiere"] for r, i in reperes.items()
                                                if r in ailleurs and i in par_id and par_id[i].get("matiere"))),
        "pieces": db.pieces_jointes(rev_id, rev.get("campagne_id")),
        "web": {w["repere"]: w for w in web},
        # Ajouts de l'IA hors des cours ([IA] dans le texte, "source": "IA" dans un quiz ou des flashcards)
        "ajout_ia": rev["statut"] == "pret" and bool(re.search(r'\[IA\]|"source": "IA"', rev["contenu"] or "")),
        "sans_texte": revision.sans_texte(sources), "attente_opus": _attente_opus(rev),
        "nom_opus": modeles.NOMS["opus"],
        "oral": oral, "suivi_oral": rev.get("oral") or {}, "a_moi_rev": rev.get("compte_id") == (moi() or {}).get("id"),
        "points_fiche": db.points_fiche(rev_id) if rev["genre"] == "fiche" and rev["statut"] == "pret" else None,
        "points_aucun": request.query_params.get("points") == "aucun"})


def _attente_opus(rev: dict) -> str | None:
    """« 19 h 05 » si cette révision attend la reprise d'Opus (limite d'usage), sinon None."""
    if rev["statut"] != "en_attente" or not modeles.obligatoire(rev["genre"]):
        return None
    jusqu_a = _instant(((etat_service().get("modeles") or {}).get("opus") or {}).get("jusqu_a"))
    return _heure_fr(jusqu_a) if jusqu_a and jusqu_a > dt.datetime.now(pronote.PARIS) else None


@app.get("/revision/{rev_id}/carte-mentale", response_class=HTMLResponse)
def carte_mentale_revision(request: Request, rev_id: int):
    rev = db.revision(rev_id)
    if rev is None or rev["statut"] != "pret" or rev["genre"] not in revision.GENRES_TEXTE:
        raise HTTPException(404)
    texte = revision.separer_corrige(rev["contenu"])[0] if rev["genre"] == "examen" else rev["contenu"]
    texte = revision.separer_web(texte)[0]
    return _page_carte_mentale(request, texte, rev["sujet"], f"/revision/{rev_id}")


@app.get("/revision/{rev_id}/pdf")
def revision_pdf(rev_id: int, corrige: int = 1, telecharger: int = 0):
    rev = db.revision(rev_id)
    if rev is None or rev["statut"] != "pret":
        raise HTTPException(404, "révision pas encore prête")
    if rev["genre"] == "oral":
        raise HTTPException(404, "un oral blanc se passe sur le site, sans PDF")
    cartes = db.cartes(rev_id) if rev["genre"] == "cartes" else None
    contenu = pdf.revision_pdf(rev, _sources(rev["reperes"]), cartes, corrige=bool(corrige))
    suffixe = "" if corrige or rev["genre"] not in ("quiz", "examen") else " (sujet)"
    return _pdf(contenu, pdf.nom(f"{revision.COURTS[rev['genre']]} {rev['sujet']}{suffixe}"), bool(telecharger))


@app.post("/revision/{rev_id}/fait")
async def revision_faite(request: Request, rev_id: int):
    """Marque une révision comme faite (et garde le score d'un quiz)."""
    rev = db.revision(rev_id)
    if rev is None:
        raise HTTPException(404)
    f = await request.form()
    if f.get("bonnes") is not None and rev.get("compte_id") not in (None, (moi() or {}).get("id")):
        # Quiz d'un autre essayé en « Tout voir » : ni son score, ni la mémoire de l'admin ne changent
        return RedirectResponse(f"/revision/{rev_id}", status_code=303)
    fait = f.get("fait", "1") == "1"
    score = None
    if f.get("bonnes") is not None and f.get("total"):
        try:
            score = {"bonnes": int(f["bonnes"]), "total": int(f["total"])}
        except ValueError:
            raise HTTPException(400, "score invalide")
    db.marquer_fait(rev_id, fait, score)
    if score and f.get("ratees") is not None:   # quiz corrigé : questions ratées → sa mémoire (memoire.py)
        try:
            ratees = [int(x) for x in str(f["ratees"]).split(",") if x.strip()][:200]
        except ValueError:
            ratees = []
        rev = db.revision(rev_id)
        if rev and rev["genre"] == "quiz":
            memoire.essayer(memoire.apres_quiz, rev, ratees, (moi() or {}).get("id"))
            if not apercu_en_cours():   # points faibles par notion (points_faibles.py) : réponses question par question
                points_faibles.noter_quiz((moi() or {}).get("id"), rev, ratees, score["total"])
    if request.headers.get("HX-Request"):
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


@app.post("/reviser/points-faibles")
def quiz_points_faibles():
    """« Un quiz sur mes points faibles » : les notions les plus ratées, avec leurs cours (points_faibles.py)."""
    rev_id = points_faibles.creer_quiz(moi()["id"])
    if rev_id is None:
        return RedirectResponse("/reviser", status_code=303)
    db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


@app.post("/revision/{rev_id}/relancer")
def relancer_revision(rev_id: int):
    rev = db.revision(rev_id)
    if rev is None:
        raise HTTPException(404)
    if rev.get("a_la_main"):
        raise HTTPException(400, "ce paquet est écrit à la main : il n'y a rien à régénérer")
    db.relancer_revision(rev_id)
    db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


@app.post("/revision/{rev_id}/renommer")
async def renommer_revision(request: Request, rev_id: int):
    if db.revision(rev_id) is None:
        raise HTTPException(404)
    sujet = re.sub(r"\s+", " ", str((await request.form()).get("sujet") or "")).strip()[:120]
    if sujet:
        db.renommer_revision(rev_id, sujet)
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


@app.post("/revision/{rev_id}/modifier")
async def modifier_revision(request: Request, rev_id: int):
    """« Ajoute un exemple sur… », « plus court », « corrige la partie 3 » : Claunote refait le support en tenant
    compte de la demande (même cours, même format) ; l'actuel reste affiché pendant ce temps."""
    rev = db.revision(rev_id)
    if rev is None:
        raise HTTPException(404)
    if rev["genre"] not in revision.GENRES_TEXTE or rev["statut"] != "pret":
        raise HTTPException(400, "ce support ne peut pas être modifié maintenant")
    demande = str((await request.form()).get("demande") or "").strip()[:2000]
    if demande:
        db.demander_retouche(rev_id, demande)
        db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


@app.post("/revision/{rev_id}/annuler-modification")
def annuler_modification(rev_id: int):
    rev = db.revision(rev_id)
    if rev is None:
        raise HTTPException(404)
    if rev.get("retouche") and rev["statut"] == "en_attente":
        db.finir_retouche(rev_id)
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


@app.post("/revision/{rev_id}/supprimer")
def supprimer_revision(rev_id: int, annuler: str = Form("")):
    """`annuler` : bouton « Annuler » d'une demande. Déjà annulée ou finie (page pas à jour) : rien n'est supprimé."""
    rev = db.revision(rev_id)
    if rev is None:
        raise HTTPException(404)
    suite = f"/campagne/{rev['campagne_id']}" if rev["campagne_id"] else "/reviser"
    if rev["statut"] == "en_attente" and rev.get("contenu") and db.annuler_relance(rev_id):   # « Refaire » annulé : seule la nouvelle version est abandonnée
        return _fait(RedirectResponse(f"/revision/{rev_id}", status_code=303),
                     "Demande annulée, ta version d'avant est gardée")
    if rev["statut"] in ("en_attente", "en_cours"):   # « Annuler cette demande » : rien à garder
        db.supprimer_revision(rev_id)
        return _fait(RedirectResponse(suite, status_code=303), "Demande annulée")
    if annuler:
        return RedirectResponse(f"/revision/{rev_id}", status_code=303)
    sid = supprimes.mettre_de_cote("revision", rev.get("titre") or rev.get("sujet") or "", [("revisions", rev_id)])
    return _fait(RedirectResponse(suite, status_code=303), "Support supprimé", f"/supprimes/{sid}/restaurer")


@app.post("/revision/{rev_id}/archiver")
def archiver_revision(rev_id: int):
    rev = db.revision(rev_id)
    if rev is None:
        raise HTTPException(404)
    db.archiver(revisions=[rev_id])
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


# --- Archives : ménage proposé au fil du temps (archivage.py) --------------------

@app.get("/archives", response_class=HTMLResponse)
def page_archives(request: Request):
    campagnes, revisions = db.archives()
    return templates.TemplateResponse(request, "archives.html", {
        "propositions": archivage.propositions(), "campagnes": campagnes, "revisions": revisions,
        "genres": revision.GENRES, "courts": revision.COURTS, "garder_jours": archivage.GARDER_JOURS})


def _retour(retour: str) -> str:
    # Mêmes règles que _suite_sure : « /\\site.fr » ou une tabulation mèneraient hors du site
    return retour if retour and _suite_sure(retour) == retour else "/archives"


@app.post("/archives/{action}")
async def action_archives(request: Request, action: str):
    """Cases cochées (« revision:12 », « campagne:3 ») : archiver, garder, restaurer ou supprimer pour de bon."""
    f = await request.form()
    revs, camps = archivage.separer(f.getlist("cle"))
    if action == "archiver":
        db.archiver(revs, camps)
    elif action == "garder":
        db.garder(revs, camps, archivage.GARDER_JOURS)
    elif action == "restaurer":
        db.restaurer(revs, camps, archivage.GARDER_JOURS)
    elif action == "supprimer":
        db.supprimer_archives(revs, camps)
    else:
        raise HTTPException(404)
    return RedirectResponse(_retour(str(f.get("retour") or "")), status_code=303)


def _epreuves(f, groupes: dict[str, dict]) -> list[dict]:
    """Tableau « date et heure de chaque épreuve » : lignes remplies et matières choisies seulement."""
    epreuves = []
    for nom, jour, heure in zip(f.getlist("epreuve_matiere"), f.getlist("epreuve_date"), f.getlist("epreuve_heure")):
        cle = matieres.concept(nom)
        try:
            jour = dt.date.fromisoformat(jour).isoformat()
        except ValueError:
            continue
        if cle not in groupes or any(e["cle"] == cle for e in epreuves):
            continue
        heure = heure if re.fullmatch(r"\d{2}:\d{2}", heure or "") else ""
        epreuves.append({"cle": cle, "matiere": groupes[cle]["matiere"], "date": jour, "heure": heure})
    return sorted(epreuves, key=lambda e: (e["date"], e["heure"]))


@app.get("/campagne/nouvelle", response_class=HTMLResponse)
def nouvelle_campagne(request: Request):
    choix = db.niveaux_matieres_comptes()
    par_niveau = defaultdict(list)
    for c in choix:
        par_niveau[c["niveau"]].append({**c, "concept": matieres.concept(c["matiere"])})
    niveaux = [n for n in reversed(NIVEAUX) if n in par_niveau]  # l'année en cours d'abord
    aujourdhui = dt.datetime.now(pronote.PARIS).date()
    lundi = aujourdhui + dt.timedelta(days=7 - aujourdhui.weekday())
    return templates.TemplateResponse(request, "campagne_nouvelle.html", {
        "par_niveau": par_niveau, "niveaux": niveaux,
        "genres": {g: revision.GENRES[g] for g in revision.GENRES if g in revision.GENRES_CAMPAGNE},
        "debut": aujourdhui, "fin": lundi + dt.timedelta(days=4)})


@app.post("/campagne")
async def creer_campagne(request: Request):
    """Une révision par matière et par support coché, plus un programme jour par jour."""
    f = await request.form()
    return RedirectResponse(f"/campagne/{_creer_campagne(f, await _pieces(f))}", status_code=303)


def _creer_campagne(f, pieces: list[dict]) -> int:
    """Crée la campagne décrite par le formulaire `f` (page Campagne, ou demande en une phrase)."""
    titre = (f.get("titre") or "").strip() or "Campagne de révision"
    consigne = (f.get("consigne") or "").strip()
    try:
        debut, fin = dt.date.fromisoformat(f.get("debut") or ""), dt.date.fromisoformat(f.get("fin") or "")
    except ValueError:
        raise HTTPException(400, "dates invalides")
    if fin < debut or (fin - debut).days > 60:
        raise HTTPException(400, "la période doit aller de 1 à 60 jours")
    genres = [g for g in f.getlist("genres") if g in revision.GENRES_CAMPAGNE]
    choisies = [m for m in f.getlist("matieres") if "|" in m]
    if not genres or not choisies:
        raise HTTPException(400, "choisis au moins une matière et un type de support")
    # Même matière sur plusieurs années (ex. Maths en BTS1 et BTS2) : un seul jeu de supports
    # qui couvre les cours de toutes ces années, l'année la plus récente d'abord.
    groupes: dict[str, dict] = {}
    for nm in sorted(choisies, key=lambda nm: -_rang_niveau(nm.partition("|")[0])):
        niveau, _, matiere = nm.partition("|")
        sujet = (f.get(f"sujet:{nm}") or "").strip()
        choisis = [int(i) for i in f.getlist(f"docs:{nm}") if str(i).isdigit()]
        ids = choisis or db.choisir_documents(niveau, matiere, sujet) or db.choisir_documents(niveau, matiere)
        if not ids:
            raise HTTPException(400, f"aucun cours classé en {matiere} ({niveau})")
        g = groupes.setdefault(matieres.concept(matiere), {"matiere": matiere, "niveaux": [], "sujets": [], "ids": []})
        g["niveaux"].append(niveau)
        g["ids"] += [i for i in ids if i not in g["ids"]]
        if sujet and sujet not in g["sujets"]:
            g["sujets"].append(sujet)
    epreuves = _epreuves(f, groupes)
    campagne_id = db.creer_campagne(titre, consigne, debut, fin, epreuves)
    if pieces:
        db.ajouter_pieces(pieces, campagne_id=campagne_id)
    for cle, g in groupes.items():
        sujet = ", ".join(g["sujets"])
        consigne_rev = consigne
        if len(g["niveaux"]) > 1:
            consigne_rev = (f"{consigne}\n\n" if consigne else "") + _plusieurs_annees(g["matiere"], g["niveaux"])
        date_epreuve = next((dt.date.fromisoformat(e["date"]) for e in epreuves if e["cle"] == cle), fin)
        for genre in genres:
            db.creer_revision(genre, f"{g['matiere']} : {sujet}" if sujet else g["matiere"], g["ids"],
                              date_epreuve if genre == "examen" else None, consigne=consigne_rev, campagne_id=campagne_id)
    db.demander_scan(prioritaire=True)
    return campagne_id


@app.get("/campagne/{campagne_id}", response_class=HTMLResponse)
def voir_campagne(request: Request, campagne_id: int):
    campagne = db.campagne(campagne_id)
    if campagne is None:
        raise HTTPException(404)
    revs = db.revisions_campagne(campagne_id)
    par_matiere = defaultdict(list)
    for r in revs:
        par_matiere[r["matiere"] or "Autres"].append(r)
    jours = revision.jours_programme(campagne["programme"], campagne["faits"], revs)
    taches = [t for j in jours for t in j["taches"]]
    aujourdhui = dt.datetime.now(pronote.PARIS).date()
    return templates.TemplateResponse(request, "campagne.html", {
        "campagne": campagne, "par_matiere": dict(par_matiere), "revs": revs, "jours": jours,
        "genres": revision.GENRES, "courts": revision.COURTS, "aujourdhui": aujourdhui,
        "faites": sum(t["fait"] for t in taches), "nb_taches": len(taches),
        "en_attente": campagne["statut"] == "en_attente" or any(r["statut"] == "en_attente" for r in revs),
        "erreurs": [r for r in revs if r["statut"] == "erreur"], "pieces": db.pieces_jointes(campagne_id=campagne_id)})


@app.post("/campagne/{campagne_id}/tache", response_class=HTMLResponse)
def cocher_tache(request: Request, campagne_id: int, cle: str = Form(...), etat: str = Form(""), fait: str = Form("")):
    """`etat` : la page dit ce qu'elle veut (`fait` = 1 si la case est cochée), même ouverte sur deux appareils.
    Une page d'avant, gardée hors ligne, ne l'envoie pas : la case est inversée."""
    if db.campagne(campagne_id) is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}:\d{1,2}", cle):
        raise HTTPException(400)
    faite = db.basculer_tache(campagne_id, cle, bool(fait) if etat else None)
    if request.headers.get("HX-Request"):
        return HTMLResponse("", headers={"HX-Trigger": json.dumps({"tache": {"cle": cle, "fait": faite}})})
    return RedirectResponse(f"/campagne/{campagne_id}", status_code=303)


@app.post("/campagne/{campagne_id}/relancer")
def relancer_campagne(campagne_id: int):
    if db.campagne(campagne_id) is None:
        raise HTTPException(404)
    db.relancer_campagne(campagne_id)
    db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/campagne/{campagne_id}", status_code=303)


@app.post("/campagne/{campagne_id}/archiver")
def archiver_campagne(campagne_id: int):
    if db.campagne(campagne_id) is None:
        raise HTTPException(404)
    db.archiver(campagnes=[campagne_id])
    return RedirectResponse(f"/campagne/{campagne_id}", status_code=303)


@app.post("/campagne/{campagne_id}/supprimer")
def supprimer_campagne(campagne_id: int, garder: bool = Form(False)):
    campagne = db.campagne(campagne_id)
    if campagne is None:
        raise HTTPException(404)
    lignes = [("campagnes", campagne_id)]
    if not garder:
        lignes += [("revisions", r["id"]) for r in db.revisions_campagne(campagne_id)]
    sid = supprimes.mettre_de_cote("campagne", campagne.get("titre") or "", lignes)
    return _fait(RedirectResponse("/reviser", status_code=303),
                 "Programme supprimé" if garder else "Campagne supprimée", f"/supprimes/{sid}/restaurer")


@app.get("/campagne/{campagne_id}/pdf")
def campagne_pdf(campagne_id: int, corrige: int = 1, telecharger: int = 0, programme: int = 0):
    """Livret : tous les supports prêts (fiches, questions…) ; le programme jour par jour seulement sur demande."""
    campagne = db.campagne(campagne_id)
    if campagne is None:
        raise HTTPException(404)
    revs = [db.revision(r["id"]) for r in db.revisions_campagne(campagne_id) if r["statut"] == "pret"]
    reperes = {}
    for r in revs:
        reperes.update({f"{r['id']}:{k}": v for k, v in (r["reperes"] or {}).items()})
    contenu = pdf.campagne_pdf(campagne, revs, _sources(reperes), corrige=bool(corrige), programme=bool(programme))
    return _pdf(contenu, pdf.nom(campagne["titre"]), bool(telecharger))


# --- Demander : questions dans un chat (question.py) ---------------------------

def _portee(niveau: str | None, matiere: str | None) -> str:
    return f" de {matiere} ({niveau})" if matiere else ""


def _passages(q: str, conv: dict, limite: int = 10) -> list[dict]:
    """Passages de tous les documents lus (par les mots et par le sens), ou documents entiers si l'index
    n'est pas encore fait."""
    vecteur = index.vecteur_question(q) if not ressources.sature() else None
    # Deux fois plus de candidats, puis les meilleurs gardés après relecture (FlashRank, si le service tourne)
    passages = db.chercher_passages(question.requete(q), vecteur, conv["niveau"], conv["matiere"], limite * 2,
                                    tags=_tags_de_la_question(q, conv))
    if passages:
        passages = question.reordonner(q, passages, limite, sens=vecteur is not None)
    else:
        passages = [{**d, "document_id": d["id"], "texte": (d.get("transcription") or "")[:3000]}
                    for d in db.cours_pour_question(question.requete(q), conv["niveau"], conv["matiere"], 5,
                                                    avec_texte=True, statuts=db.STATUTS_UTILES)]
    return _notes_pour_question(q, conv, passages) + passages + _passages_ailleurs(q, conv, vecteur)


def _tags_de_la_question(q: str, conv: dict) -> list[str]:
    """Tags de ses cours nommés dans la question (« c'est quoi un VPN site à site ? » → VPN) : les passages des
    cours qui les portent remontent (tags.py)."""
    try:
        vocab = ([t["tag"] for t in db.tags_matiere(conv["niveau"], conv["matiere"])] if conv.get("matiere")
                 else db.tags_du_compte())
        return tags.dans_texte(q, vocab)
    except Exception as e:   # sans tags, la recherche marche comme avant
        print(f"tags de la question impossibles : {e}", flush=True)
        return []


def _passages_ailleurs(q: str, conv: dict, vecteur) -> list[dict]:
    """Chat limité à une matière : quelques passages de ses AUTRES matières qui en parlent vraiment, après les
    siens, pour que l'IA s'en serve avant le web (autres_matieres.py). Rien si le chat porte sur tout."""
    if not conv.get("matiere"):
        return []
    try:
        trouves = db.chercher_passages(question.requete(q), vecteur, limite=autres_matieres.CANDIDATS,
                                       sauf_matieres=[conv["matiere"]])
        return [{**p, "autre_matiere": True} for p in autres_matieres._utiles(q, trouves)[:question.AILLEURS_MAX]]
    except Exception as e:   # la recherche dans la matière suffit
        print(f"autres matières pour la question impossibles : {e}", flush=True)
        return []


def _notes_pour_question(q: str, conv: dict, passages: list[dict] | None = None) -> list[dict]:
    """Les notes qui en parlent (les siennes, puis les publiques des autres), et celles rattachées aux cours
    trouvés, en tête des passages : ce que l'élève a compris et noté lui-même."""
    if not comptes.peut(moi(), "notes"):
        return []
    try:
        trouvees = db.notes_pour_question(q, conv["niveau"], conv["matiere"], notes.NB_POUR_QUESTION)
        cours = list(dict.fromkeys(p["document_id"] for p in passages or [] if int(p.get("document_id") or 0) > 0))[:5]
        if cours:
            deja = {n["id"] for n in trouvees}
            trouvees += [n for n in db.notes_pour_revision(cours, [], None)
                         if n["document_id"] in cours and n["id"] not in deja][:notes.NB_POUR_QUESTION]
        return [notes.comme_passage(n, (moi() or {}).get("id")) for n in trouvees]
    except Exception as e:   # la recherche dans les cours suffit
        print(f"notes pour la question impossibles : {e}", flush=True)
        return []


def _agenda_texte(jours: int = 30) -> str:
    """Contrôles et devoirs à venir, pour les questions d'organisation (« qu'est-ce que je révise ce soir ? »)."""
    try:
        lignes = []
        for e in db.evenements_a_venir(None, jours)[:25]:
            le = e["le"].astimezone(pronote.PARIS)
            quoi = "évaluation" if e["genre"] == "evaluation" else "devoir"
            lignes.append(f"- {notifications.JOURS[le.weekday()]} {le:%d/%m} : {quoi} de {matiere_lisible(e['matiere'])}"
                          f" — {e['titre']}{' (fait)' if e.get('fait') else ''}")
        return "\n".join(lignes)
    except Exception:
        return ""


def _passages_avec(q: str, conv: dict, passage: dict | None) -> list[dict]:
    """Les passages utiles ; pour « Explique-moi ça », ce qui entoure le passage choisi d'abord ([D1])."""
    trouves = _passages(question.a_chercher(q, passage), conv)
    if not passage:
        return trouves
    doc = db.document(passage["doc"]) or db.document_partage(passage["doc"])
    if doc is None:   # supprimé ou redevenu privé entre-temps
        return trouves
    texte = question.autour(doc.get("transcription"), passage["texte"])
    # Sans les morceaux de ce cours déjà dedans
    return [{**{k: doc.get(k) for k in ("nom", "titre", "niveau", "matiere", "type", "statut", "compte_id")},
             "document_id": doc["id"], "texte": texte}] + [
                 p for p in trouves if p["document_id"] != doc["id"] or p["texte"][:200] not in texte]


def _repondre_localement(msg_id: int, q: str, conv: dict, pourquoi: str = "", passage: dict | None = None):
    q = question.a_chercher(q, passage)
    contenu, reperes = question.reponse_locale(q, _passages(q, conv, 8), _portee(conv["niveau"], conv["matiere"]))
    if pourquoi:
        contenu = f"*L'IA ne peut pas répondre maintenant ({pourquoi}) : voici ce que j'ai trouvé sans elle.*\n\n{contenu}"
    db.maj_message(msg_id, "pret", contenu, reperes, role="local")


def _local_libre() -> str | None:
    """Pourquoi le modèle local ne doit pas répondre au chat maintenant (pas installé, saturé, occupé), ou None."""
    pourquoi = local.disponible()
    if pourquoi:
        return pourquoi
    if any(e.startswith("Analyse locale") for e in etat_service().get("en_cours") or []):
        return "modèle local occupé par une analyse"
    return None


def _repondre_ia(msg_id: int, q: str, conv: dict, historique: list[dict], passage: dict | None = None):
    """Lancé dans un fil à part : la page interroge /demander/message/<id> jusqu'à la réponse.

    Selon le réglage (page Analyses) : le modèle local d'abord, Claude seulement s'il doute ou demande de
    l'aide (et 1 fois sur 10 pour contrôler) ; ou Claude d'abord, le local en secours.
    """
    portee = _portee(conv["niveau"], conv["matiere"]).strip()
    brouillon = None
    try:
        passages, agenda = _passages_avec(q, conv, passage), _agenda_texte()
        mode, pause = local.reglages()["mode"], _claude_en_pause()
        if mode in ("local", "toujours") or pause:
            if not _local_libre():
                try:
                    brouillon = question.repondre_local(q, historique, passages, agenda, portee, passage)
                except ErreurAgent as e:
                    print(f"modèle local indisponible pour Demander : {e}", flush=True)
            if brouillon and (mode == "toujours" or pause or (not brouillon["aide"]
                                                              and random.random() >= local.CONTROLE)):
                avertissement = ""
                if brouillon["aide"]:
                    raison = f"Claude n'est pas disponible ({pause})" if pause else "le réglage « local uniquement »"
                    avertissement = (f"*Réponse du modèle local, qui n'est pas sûr de lui ; {raison}.*\n\n")
                db.maj_message(msg_id, "pret", avertissement + brouillon["reponse"], brouillon["reperes"],
                               modele="local", detail=f"Modèle local · confiance {brouillon['confiance']:.0%}")
                return
            if pause:
                _repondre_localement(msg_id, q, conv, pause, passage)
                return
        contenu, reperes, web, modele, verdict = question.repondre_ia(q, historique, passages, portee, agenda,
                                                                      brouillon, passage)
        detail = None
        if brouillon:
            detail = ("Brouillon du modèle local, confirmé par Claude" if verdict
                      else "Brouillon du modèle local, corrigé et complété par Claude")
            if verdict is not None:
                db.noter_controle("question", verdict, q[:200])
        db.maj_message(msg_id, "pret", contenu, reperes, web, modele, detail=detail)
    except (LimiteAtteinte, ClaudeIndisponible) as e:
        pourquoi = ("limite de ton forfait Claude atteinte" if isinstance(e, LimiteAtteinte)
                    else f"Claude ne répond pas : {str(e)[:120]}")
        if brouillon:   # le modèle local avait répondu : sa réponse plutôt que des passages bruts
            doute = " Il n'était pas sûr de lui." if brouillon["aide"] else ""
            db.maj_message(msg_id, "pret", f"*Réponse du modèle local, non vérifiée par Claude ({pourquoi}).{doute}*\n\n"
                           + brouillon["reponse"], brouillon["reperes"], modele="local",
                           detail=f"Modèle local · confiance {brouillon['confiance']:.0%} · non vérifié")
        else:
            _repondre_localement(msg_id, q, conv, pourquoi, passage)
    except Exception as e:  # ErreurAgent, base momentanément injoignable…
        try:
            db.maj_message(msg_id, "erreur", erreur=str(e)[:300])
        except Exception:
            pass


def _lancer_reponse(conv: dict, q: str, mode: str, passage: dict | None = None) -> int:
    """Crée la réponse : tout de suite sans IA, sinon en attente pendant que l'IA travaille."""
    pause = _claude_en_pause() if mode == "ia" else None
    if mode == "ia" and (not pause or not _local_libre()):
        historique = [m for m in db.messages(conv["id"]) if m["statut"] == "pret"][:-1]  # sans la question
        msg_id = db.ajouter_message(conv["id"], "ia", statut="en_attente")
        # Le fil garde le compte de la requête : sa recherche ne voit que ses cours, et son droit au forfait
        threading.Thread(target=contextvars.copy_context().run, args=(_repondre_ia, msg_id, q, conv, historique, passage),
                         daemon=True, name=f"demander-{msg_id}").start()
        return msg_id
    msg_id = db.ajouter_message(conv["id"], "local", statut="en_attente")
    _repondre_localement(msg_id, q, conv, pause or "", passage)
    return msg_id


@app.get("/demander", response_class=HTMLResponse)
@app.get("/demander/{conv_id}", response_class=HTMLResponse)
def page_demander(request: Request, conv_id: int | None = None, matiere: str = "", niveau: str = ""):
    """Chat : une conversation, ou une nouvelle (préremplie avec une matière depuis un lien)."""
    conv = None
    if conv_id is not None:
        conv = db.conversation(conv_id)
        if conv is None:
            raise HTTPException(404)
    return templates.TemplateResponse(request, "demander.html", {
        "conv": conv, "messages": db.messages(conv_id) if conv else [], "conversations": db.conversations(15),
        "choix": db.niveaux_matieres_comptes(), "modes": question.MODES, "pause": _claude_en_pause(),
        "pre": f"{niveau}|{matiere}" if matiere else "", "formules_photo": lecture.etat().get("formules", False)})


@app.post("/formule")
async def lire_formule(image: UploadFile = File(...)):
    """Photo recadrée d'une formule → LaTeX (modèle formules de Docling, service lecture), à glisser dans une question."""
    contenu = await image.read(8_000_001)
    if len(contenu) > 8_000_000:
        return JSONResponse({"erreur": "Photo trop lourde (8 Mo au plus)."}, status_code=413)
    try:
        return {"latex": lecture.formule(contenu, image.filename or "formule.png")}
    except lecture.LectureIndisponible as e:
        return JSONResponse({"erreur": f"Formule non lue : {e}"}, status_code=503)


def _passage_choisi(doc: str, texte: str) -> dict | None:
    """Le passage d'un cours à expliquer : le cours doit être lisible par ce compte, le texte reste une donnée."""
    texte = texte.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()
    if not texte:
        return None
    if len(texte) > question.PASSAGE_MAX:
        raise HTTPException(400, f"passage trop long : {question.PASSAGE_MAX} caractères au plus")
    cours = _cours_a_lier(int(doc) if doc.isdecimal() else None)
    if cours is None:
        raise HTTPException(400, "de quel cours vient ce passage ?")
    return {"doc": cours["id"], "titre": cours["titre"] or cours["nom"] or "", "texte": texte,
            "ou": (cours["niveau"], cours["matiere"]) if cours["niveau"] and cours["matiere"] else ("", "")}


@app.post("/demander")
def poser_question(request: Request, question_: str = Form("", alias="question"), q: str = Form(""),
                   mode: str = Form("ia"), portee: str = Form(""), conversation: int | None = Form(None),
                   doc: str = Form(""), passage: str = Form("")):
    """`q` : la même question tapée dans une barre de recherche (« Demander à l'IA » de l'accueil).
    `doc` et `passage` : « Expliquer » un passage choisi dans un cours (static/expliquer.js)."""
    extrait = _passage_choisi(doc, passage)
    q = (question_ or q).strip()[:4000] or (question.EXPLIQUER if extrait else "")
    if not q:
        raise HTTPException(400, "pose une question")
    mode = mode if mode in question.MODES else "ia"
    conv = db.conversation(conversation) if conversation else None
    nouvelle = conv is None
    if nouvelle:
        niveau, _, matiere = portee.partition("|")
        if extrait:   # dans la matière du cours, comme « Poser une question » sur sa page
            niveau, matiere = extrait.pop("ou")
        titre = f"Explique : {formules.en_ligne_texte(extrait['texte'])}" if extrait and q == question.EXPLIQUER else q
        conv = db.conversation(db.creer_conversation(question.titre(titre), niveau, matiere))
    elif extrait:
        extrait.pop("ou")
    eleve_id = db.ajouter_message(conv["id"], "eleve", q, passage=extrait)
    memoire.essayer(memoire.apres_question, q, (moi() or {}).get("id"))   # « retiens que… », « plus simple »
    reponse_id = _lancer_reponse(conv, q, mode, extrait)
    if nouvelle or not request.headers.get("HX-Request"):
        url = f"/demander/{conv['id']}"
        if request.headers.get("HX-Request"):
            return Response(status_code=204, headers={"HX-Redirect": url})
        return RedirectResponse(url, status_code=303)
    return templates.TemplateResponse(request, "_messages.html", {
        "liste": [db.message(eleve_id), db.message(reponse_id)]})


@app.get("/demander/message/{msg_id}", response_class=HTMLResponse)
def voir_message(request: Request, msg_id: int):
    m = db.message(msg_id)
    if m is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "_messages.html", {"liste": [m]})


@app.post("/demander/message/{msg_id}/ia", response_class=HTMLResponse)
def demander_a_l_ia(request: Request, msg_id: int):
    """Sous une réponse sans IA (ou en erreur) : la même question, cette fois à Claude."""
    m = db.message(msg_id)
    if m is None:
        raise HTTPException(404)
    conv = db.conversation(m["conversation_id"])
    precedentes = [x for x in db.messages(conv["id"]) if x["role"] == "eleve" and x["id"] < msg_id]
    if not precedentes:
        raise HTTPException(400, "pas de question à reposer")
    q, extrait = precedentes[-1]["contenu"], precedentes[-1].get("passage")
    eleve_id = db.ajouter_message(conv["id"], "eleve", q, passage=extrait)
    reponse_id = _lancer_reponse(conv, q, "ia", extrait)
    return templates.TemplateResponse(request, "_messages.html", {
        "liste": [db.message(eleve_id), db.message(reponse_id)]})


@app.post("/demander/{conv_id}/supprimer")
def supprimer_conversation(conv_id: int):
    conv = db.conversation(conv_id)
    if conv is None:
        raise HTTPException(404)
    sid = supprimes.mettre_de_cote("conversation", conv.get("titre") or "", [("conversations", conv_id)])
    return _fait(RedirectResponse("/demander", status_code=303), "Conversation supprimée",
                 f"/supprimes/{sid}/restaurer")


# --- Flashcards --------------------------------------------------------------

@app.get("/cartes", response_class=HTMLResponse)
def page_cartes(request: Request):
    try:
        delaisses = [p for p in archivage.propositions() if p["genre"] == "cartes"]
    except Exception:
        delaisses = []
    return templates.TemplateResponse(request, "cartes.html", {"paquets": db.paquets(), "delaisses": delaisses})


# Flashcards à la main : créer, corriger, supprimer. Seulement les siennes, même pour l'admin en « Tout voir ».
CARTE_MAX = 4000   # caractères par face
templates.env.globals.update(carte_max=CARTE_MAX, passage_max=question.PASSAGE_MAX)


def _face(texte: str, nom: str) -> str:
    """Une face saisie : texte simple, sans caractère nul (refusé par la base), jamais coupée en silence."""
    texte = texte.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()
    if not texte:
        raise HTTPException(400, f"écris quelque chose au {nom}")
    if len(texte) > CARTE_MAX:
        raise HTTPException(400, f"{nom} trop long : {CARTE_MAX} caractères au plus")
    return texte


def _carte_a_moi(carte_id: int) -> dict:
    carte = db.carte(carte_id)
    if carte is None:
        raise HTTPException(404)
    if carte["compte_id"] != (moi() or {}).get("id"):
        raise HTTPException(403, "seulement sur tes cartes")
    return carte


def _cours_a_lier(doc_id: int | None) -> dict | None:
    """Le cours choisi pour une carte ou un passage : à soi ou public, et seulement avec le droit de lire les cours."""
    if not doc_id:
        return None
    cours = db.cours_lisible(doc_id) if comptes.peut(moi(), "bibliotheque") else None
    if cours is None:
        raise HTTPException(404, "cours introuvable")
    return cours


def _contexte_formulaire(matiere: str = "", doc: dict | None = None, paquet: dict | None = None) -> dict:
    """Ce qu'il faut à _carte_formulaire.html : où ira la carte, et les matières proposées."""
    from claunote.pages.notes import _matieres_note   # import ici : pages.notes est chargée après
    matieres = [] if doc or paquet else _matieres_note()
    if notes.matiere_choisie(matiere)[1] and matiere not in [f"{m['niveau'] or ''}|{m['matiere']}" for m in matieres]:
        niveau, nom = notes.matiere_choisie(matiere)   # « Autre matière » de la carte d'avant : reste choisie
        matieres.insert(0, {"niveau": niveau, "matiere": nom})
    return {"carte_doc": doc, "carte_paquet": paquet, "carte_matieres": matieres, "carte_matiere": matiere}


@app.get("/cartes/nouvelle", response_class=HTMLResponse)
def page_nouvelle_carte(request: Request, matiere: str = "", doc: int | None = None, paquet: int | None = None):
    rev = db.revision(paquet) if paquet else None
    if paquet and (rev is None or rev["genre"] != "cartes" or rev.get("compte_id") != (moi() or {}).get("id")):
        raise HTTPException(404)
    cours = _cours_a_lier(doc)
    niveau, nom = notes.matiere_choisie(matiere)
    return templates.TemplateResponse(request, "carte_nouvelle.html", {
        "cours_matiere": db.cours_pour_note(niveau, nom) if niveau and nom and not cours and not rev
        and comptes.peut(moi(), "bibliotheque") else [],
        **_contexte_formulaire(matiere, cours, rev)})


@app.get("/cartes/cours", response_class=HTMLResponse)
def cours_pour_carte(request: Request, matiere: str = ""):
    """Les cours de la matière choisie, pour en lier un à la carte (chargés quand la matière change)."""
    niveau, nom = notes.matiere_choisie(matiere)
    permis = niveau and nom and comptes.peut(moi(), "bibliotheque")
    return templates.TemplateResponse(request, "_carte_cours.html", {
        "cours_matiere": db.cours_pour_note(niveau, nom) if permis else []})


@app.post("/cartes/nouvelle")
def ajouter_carte(request: Request, recto: str = Form(""), verso: str = Form(""), matiere: str = Form(""),
                  matiere_autre: str = Form(""), doc: str = Form(""), paquet: str = Form("")):
    """Ajoute une carte. Avec `Accept: application/json` (static/cartes.js) : la carte, pour enchaîner sans recharger."""
    recto, verso = _face(recto, "recto"), _face(verso, "verso")
    if (doc and not doc.isdecimal()) or (paquet and not paquet.isdecimal()):
        raise HTTPException(400, "cours ou paquet invalide")
    cours = _cours_a_lier(int(doc) if doc else None)
    if matiere == "__autre__":
        matiere = "|" + matiere_autre
    niveau, nom = (cours["niveau"], cours["matiere"]) if cours else notes.matiere_choisie(matiere)
    try:
        carte = db.ajouter_carte(recto, verso, niveau if nom else None, nom, cours["id"] if cours else None,
                                 int(paquet) if paquet else None)
    except db.PaquetFerme:
        raise HTTPException(409, "ce paquet est archivé, en préparation ou n'est pas à toi : choisis-en un autre")
    texte = "Tu avais déjà cette carte" if carte["deja"] else "Carte ajoutée"
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"id": carte["id"], "paquet": carte["revision_id"], "sujet": carte["sujet"], "deja": carte["deja"],
                             "recto": carte["recto"], "texte": f"{texte} dans « {carte['sujet']} »"})
    suite = {"paquet": paquet} if paquet else {"doc": doc} if doc else {"matiere": matiere} if nom else {}
    return _fait(RedirectResponse("/cartes/nouvelle" + (f"?{urlencode(suite)}" if suite else ""), status_code=303), texte)


@app.get("/cartes/{carte_id}/modifier", response_class=HTMLResponse)
def page_modifier_carte(request: Request, carte_id: int, retour: str = ""):
    carte = _carte_a_moi(carte_id)
    return templates.TemplateResponse(request, "carte_modifier.html", {
        "carte": carte, "rev": db.revision(carte["revision_id"]),
        "retour": _suite_sure(retour) if retour else f"/revision/{carte['revision_id']}#carte-{carte_id}"})


@app.post("/cartes/{carte_id}/modifier", response_class=HTMLResponse)
def modifier_carte(request: Request, carte_id: int, recto: str = Form(""), verso: str = Form(""), retour: str = Form("")):
    if db.carte(carte_id) is None:   # supprimée entre-temps (autre onglet) : le texte écrit reste, prêt à être ajouté
        return templates.TemplateResponse(request, "carte_nouvelle.html", {
            "recto": recto, "verso": verso, "souci": "Cette carte a été supprimée entre-temps. « Ajouter la carte » en crée une avec ce texte.",
            "cours_matiere": [], **_contexte_formulaire()}, status_code=404)
    carte = _carte_a_moi(carte_id)
    if not db.corriger_carte(carte_id, _face(recto, "recto"), _face(verso, "verso")):
        raise HTTPException(404)
    memoire.essayer(memoire.regle, (moi() or {}).get("id"), f"carte:{carte_id}")   # « oublie souvent… » citait l'ancien texte
    return _fait(RedirectResponse(_suite_sure(retour) if retour else f"/revision/{carte['revision_id']}#carte-{carte_id}",
                                  status_code=303), "Carte corrigée")


@app.post("/cartes/{carte_id}/supprimer")
def supprimer_carte(request: Request, carte_id: int, retour: str = Form("")):
    carte = _carte_a_moi(carte_id)
    db.retirer_point(carte_id)
    try:
        sid = supprimes.mettre_de_cote("carte", " ".join(carte["recto"].split()), [("cartes", carte_id)])
    except LookupError:   # déjà supprimée (double toucher, autre appareil)
        raise HTTPException(404)
    db.recopier_cartes(carte["revision_id"])
    memoire.essayer(memoire.regle, (moi() or {}).get("id"), f"carte:{carte_id}")
    annuler = f"/supprimes/{sid}/restaurer"
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"annuler": annuler})
    return _fait(RedirectResponse(_suite_sure(retour) if retour else f"/revision/{carte['revision_id']}", status_code=303),
                 "Carte supprimée", annuler)


@app.get("/cartes/{carte_id}/voir")
def voir_carte(carte_id: int):
    """La carte dans son paquet (lien de « Récemment supprimés » une fois remise)."""
    carte = db.carte(carte_id)
    if carte is None:
        raise HTTPException(404)
    return RedirectResponse(f"/revision/{carte['revision_id']}#carte-{carte_id}", status_code=303)


@app.get("/cartes/session", response_class=HTMLResponse)
def session_cartes(request: Request, paquet: int | None = None):
    """Une carte à la fois : recto, on retourne, on note de « À revoir » à « Facile ».

    `paquet` peut être une fiche (points.py) : on se teste alors sur tous ses points, sans limite de nouvelles."""
    fiche = db.revision(paquet) if paquet else None
    fiche = fiche if fiche and fiche["genre"] == "fiche" else None
    limite = None if fiche else profil.nouvelles_max((moi() or {}).get("id"))
    carte = db.prochaine_carte(paquet, nouvelles_max=limite)
    reperes = (carte["reperes"] or {}) if carte else {}
    return templates.TemplateResponse(request, "session_cartes.html", {
        "carte": carte, "vue": _vue_carte(carte) if carte else "", "paquet": paquet, "notes": revision.NOTES, "reperes": reperes, "fiche": fiche,
        "reste": db.nb_cartes_a_revoir(paquet, nouvelles_max=limite),
        # Quand la carte reviendra, pour chaque bouton (FSRS)
        "apercu": {n: revision.delai(carte, n) for n in revision.NOTES} if carte else {}})


@app.post("/revision/{rev_id}/points")
def tester_fiche(rev_id: int):
    """« Me tester sur cette fiche » : ses points (points.py) deviennent des cartes, puis la session commence.
    Ceux qu'on oublie reviennent ensuite dans le rappel du jour, comme des flashcards."""
    rev = db.revision(rev_id)
    if rev is None or rev["genre"] != "fiche" or not rev.get("contenu"):
        raise HTTPException(404)
    if rev.get("compte_id") != (moi() or {}).get("id"):
        raise HTTPException(403, "seulement sur tes fiches")
    if not db.synchroniser_points(rev_id, points.extraire(rev["contenu"])):
        return RedirectResponse(f"/revision/{rev_id}?points=aucun#memoriser", status_code=303)
    return RedirectResponse(f"/cartes/session?paquet={rev_id}", status_code=303)


@app.post("/revision/{rev_id}/schema")
def schema_a_trous(rev_id: int, ratees: int = Form(...), total: int = Form(...)):
    """Schéma à trous (static/schema_trous.js) : légendes ratées et total d'un tour complet → points faibles."""
    rev = db.revision(rev_id)
    if rev is None or rev["genre"] not in revision.GENRES_TEXTE:
        raise HTTPException(404)
    if rev.get("compte_id") != (moi() or {}).get("id"):
        raise HTTPException(403, "seulement sur tes supports")
    if not 1 <= total <= 200 or not 0 <= ratees <= total:
        raise HTTPException(400, "résultat invalide")
    points_faibles.noter_schema(moi()["id"], rev, ratees, total)
    return Response(status_code=204)


def _oral_a_moi(rev_id: int) -> dict:
    rev = db.revision(rev_id)
    if rev is None or rev["genre"] != "oral" or rev["statut"] != "pret":
        raise HTTPException(404)
    if rev.get("compte_id") != (moi() or {}).get("id"):
        raise HTTPException(403, "seulement sur tes oraux")
    return rev


def _reponse_orale(texte, relance, duree) -> dict:
    try:
        secondes = max(0, min(int(float(duree or 0)), 3 * 3600))
    except (TypeError, ValueError, OverflowError):   # OverflowError : « inf »
        secondes = 0
    return {"texte": str(texte or "")[:ORAL_MAX].strip(), "relance": str(relance or "")[:ORAL_MAX].strip(),
            "duree": secondes}


ORAL_MAX = 8000   # caractères d'une réponse dictée (environ 10 minutes de parole)


@app.post("/revision/{rev_id}/oral/reponse")
def oral_reponse(rev_id: int, i: int = Form(...), texte: str = Form(""), relance: str = Form(""),
                 duree: str = Form("0")):
    """Enregistrement au fil de l'eau d'une réponse (rien n'est perdu si l'appli se ferme)."""
    rev = _oral_a_moi(rev_id)
    if not 0 <= i < len(json.loads(rev["contenu"])["questions"]):
        raise HTTPException(400, "question inconnue")
    if not db.oral_reponse(rev_id, i, _reponse_orale(texte, relance, duree)):
        raise HTTPException(409, "oral déjà rendu")
    return Response(status_code=204)


@app.post("/revision/{rev_id}/oral/rendre")
async def oral_rendre(request: Request, rev_id: int):
    """Fin de l'oral : toutes les réponses partent au jury (le worker les note, voir worker.corriger_oraux)."""
    rev = _oral_a_moi(rev_id)
    f = await request.form()
    n = len(json.loads(rev["contenu"])["questions"])
    oral = dict(rev.get("oral") or {})
    if oral.get("statut") in ("a_corriger", "corrige"):
        return RedirectResponse(f"/revision/{rev_id}#jury", status_code=303)
    reponses = dict(oral.get("reponses") or {})
    for i in range(n):
        if f.get(f"texte_{i}") is not None:
            reponses[str(i)] = _reponse_orale(f.get(f"texte_{i}"), f.get(f"relance_{i}"), f.get(f"duree_{i}"))
    if not any((r.get("texte") or "").strip() for r in reponses.values()):
        raise HTTPException(400, "réponds au moins à une question avant de rendre ton oral")
    db.maj_oral(rev_id, {**oral, "reponses": reponses, "statut": "a_corriger", "erreur": None,
                         "rendu_le": dt.datetime.now(dt.timezone.utc).isoformat()})
    db.demander_scan(prioritaire=True)
    return RedirectResponse(f"/revision/{rev_id}#jury", status_code=303)


@app.post("/revision/{rev_id}/oral/recommencer")
def oral_recommencer(rev_id: int):
    """Repasser l'oral : réponses effacées, les notes des passages précédents restent (progression)."""
    rev = _oral_a_moi(rev_id)
    oral = dict(rev.get("oral") or {})
    if oral.get("statut") == "a_corriger":
        raise HTTPException(409, "le jury est en train de noter")
    db.maj_oral(rev_id, {"passages": oral.get("passages") or []})
    return RedirectResponse(f"/revision/{rev_id}", status_code=303)


def _vue_carte(carte: dict) -> str:
    return carte["vue_le"].isoformat() if carte.get("vue_le") else "jamais"


def _noter_une_carte(carte: dict, note: int, vue: str):
    if (not vue or vue == _vue_carte(carte)) and db.maj_carte(carte["id"], note, revision.repetition(carte, note), lue=carte):
        memoire.essayer(memoire.apres_carte, carte["id"], (moi() or {}).get("id"))   # oubliée souvent : sa mémoire le retient


@app.post("/cartes/{carte_id}/noter")
def noter_carte(carte_id: int, note: int = Form(...), paquet: int | None = Form(None), vue: str = Form("")):
    """`vue` : quand la carte affichée avait été vue. Notée depuis (double toucher, autre appareil) : pas comptée deux fois."""
    carte, suite = db.carte(carte_id), "/cartes/session" + (f"?paquet={paquet}" if paquet else "")
    if note not in revision.NOTES:
        raise HTTPException(400, "note invalide")
    if carte is None:   # supprimée pendant la révision (autre onglet, autre appareil) : on continue avec la suivante
        return _fait(RedirectResponse(suite, status_code=303), "Cette carte a été supprimée, voici la suite")
    if carte.get("compte_id") not in (None, (moi() or {}).get("id")):   # « Tout voir » : le calendrier de l'élève reste le sien
        raise HTTPException(403, "seulement sur tes cartes")
    _noter_une_carte(carte, note, vue)
    return RedirectResponse(suite, status_code=303)


# --- Session de 10 minutes (seance.py) ------------------------------------------

@app.get("/reviser/seance", response_class=HTMLResponse)
def page_seance(request: Request, vu: int | None = None, rien: int = 0):
    """Une carte ou une question à la fois ; `vu` : la correction d'une question déjà répondue ; `rien` : « Commencer »
    n'a rien trouvé à réviser."""
    compte = moi()
    s = seance.en_cours(compte["id"], frais=True)
    contexte = {"s": s, "notes": revision.NOTES, "etape": None, "correction": None, "bilan": None, "vide": None, "depasse": False}
    etape = seance.etape(compte["id"], s) if s else None
    if s is None or (rien and not etape):
        if rien:
            contexte.update(s=None, vide=seance.propositions(compte, lambda d: comptes.peut(compte, d), db.plusieurs_comptes()))
        return templates.TemplateResponse(request, "seance.html", contexte)
    if vu is not None:
        contexte["correction"] = seance.correction(compte["id"], s, vu)
    contexte["reste"] = etape["reste"] if etape else 0
    contexte["depasse"] = s["secondes"] >= seance.DUREE
    montree = contexte["correction"] or etape
    if etape and not s.get("arret") or contexte["correction"]:
        rev = montree.get("rev") or montree.get("carte") or {}
        contexte.update(etape=montree, reperes=rev.get("reperes") or {}, web={w["repere"]: w for w in rev.get("sources_web") or []})
        if montree.get("carte"):
            contexte.update(carte=montree["carte"], vue=_vue_carte(montree["carte"]),
                            apercu={n: revision.delai(montree["carte"], n) for n in revision.NOTES})
    else:
        contexte["bilan"] = seance.bilan(compte["id"], s)
    return templates.TemplateResponse(request, "seance.html", contexte)


@app.post("/reviser/seance")
def commencer_seance():
    """« Commencer » ou « Reprendre » : rien à choisir."""
    return RedirectResponse("/reviser/seance" + ("" if seance.commencer(moi()["id"]) else "?rien=1"), status_code=303)


@app.post("/reviser/seance/repondre")
def repondre_seance(seance_: str = Form(..., alias="seance"), n: int = Form(...), note: int | None = Form(None),
                    choix: int | None = Form(None), vue: str = Form("")):
    """Réponse à l'étape n. Double toucher, page d'avant, carte disparue : ignorée, la session montre la suite."""
    seance.repondre(moi()["id"], seance_, n, note=note, choix=choix, vue=vue, noter_carte=_noter_une_carte)
    return RedirectResponse("/reviser/seance" + (f"?vu={n}" if choix is not None else ""), status_code=303)


@app.post("/reviser/seance/arreter")
def arreter_seance():
    """« Arrêter » : le bilan de ce qui est fait, avec « Reprendre »."""
    seance.arreter(moi()["id"])
    return RedirectResponse("/reviser/seance", status_code=303)


@app.post("/reviser/seance/tache")
def tache_faite_seance(campagne: int = Form(...), cle: str = Form(...)):
    """Bilan : cocher une tâche du programme du jour, sans quitter le bilan."""
    with db.pour_compte(moi()["id"]):   # son programme, même en « Tout voir »
        if db.campagne(campagne) is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}:\d{1,2}", cle):
            raise HTTPException(400)
        db.basculer_tache(campagne, cle, True)
    return _fait(RedirectResponse("/reviser/seance", status_code=303), "Tâche cochée dans ton programme")


@app.get("/progression", response_class=HTMLResponse)
def page_progression(request: Request):
    """Régularité, mémoire des flashcards, réussite par matière et notes Pronote."""
    maintenant = dt.datetime.now(pronote.PARIS)
    p = progression.calculer(db.progression_donnees(), maintenant.date(), maintenant)
    return templates.TemplateResponse(request, "progression.html", {"p": p})


@app.get("/cartes/anki")
def export_anki(paquet: int | None = None):
    """Paquet .apkg à ouvrir dans Anki / AnkiDroid ; sans `paquet`, toutes les flashcards."""
    par_rev = defaultdict(list)
    for k in db.cartes(paquet):
        par_rev[(k["revision_id"], k["sujet"])].append(k)
    if not par_rev:
        raise HTTPException(404, "aucune flashcard")
    reperes = {rev_id: ks[0]["reperes"] or {} for (rev_id, _), ks in par_rev.items()}
    titres = _sources({f"{rev_id}:{r}": i for rev_id, rs in reperes.items() for r, i in rs.items()})   # cours et notes
    contenu = anki.fichier([(rev_id, sujet, ks, {r: titres.get(i, "") for r, i in reperes[rev_id].items()})
                            for (rev_id, sujet), ks in par_rev.items()])
    nom = (f"claunote-{rangement.slug(next(iter(par_rev))[1])[:40]}" if paquet else "claunote") + ".apkg"
    return Response(contenu, media_type="application/apkg",
                    headers={"Content-Disposition": f'attachment; filename="{nom}"'})


@app.get("/hors-ligne", response_class=HTMLResponse)
def page_hors_ligne(request: Request):
    """Page montrée par sw.js quand une page n'est pas gardée et que le réseau manque : ce qu'on peut lire quand même."""
    return templates.TemplateResponse(request, "hors_ligne.html", {"sans_nav": True})


@app.get("/hors-ligne/paquet.json")
def paquet_hors_ligne(request: Request):
    """Liste des pages que sw.js garde sur l'appareil (rien pendant « Voir en tant que »)."""
    compte = moi()
    if not compte or apercu_en_cours():
        return JSONResponse({"pages": [], "cartes": None}, headers={"Cache-Control": "no-store"})
    return JSONResponse(hors_ligne.paquet(compte), headers={"Cache-Control": "no-store"})


@app.get("/cartes/hors-ligne", response_class=HTMLResponse)
def cartes_hors_ligne(request: Request):
    """Réviser les flashcards sans réseau : la page lit /cartes/hors-ligne.json gardé par sw.js."""
    return templates.TemplateResponse(request, "cartes_hors_ligne.html", {"notes": revision.NOTES})


@app.get("/cartes/hors-ligne.json")
def cartes_hors_ligne_donnees(request: Request):
    donnees = hors_ligne.cartes(formules.en_ligne, lien_source,
                                nouvelles_max=profil.nouvelles_max((moi() or {}).get("id")))
    r = JSONResponse(donnees, headers={"Cache-Control": "no-store"})
    if not apercu_en_cours():
        r.headers[hors_ligne.ENTETE_GARDER] = "1"
    return r


@app.post("/cartes/synchro")
async def cartes_synchro(request: Request):
    """Réponses données sans réseau, envoyées au retour du réseau : {"revues": [{"carte", "note", "le" (ms)}]}."""
    try:
        corps = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON attendu")
    revues = corps.get("revues") if isinstance(corps, dict) else None
    if not isinstance(revues, list) or len(revues) > 5000:
        raise HTTPException(400, "revues attendues")
    return JSONResponse(hors_ligne.synchroniser(revues))


@app.post("/revision/{rev_id}/visibilite")
def visibilite_revision(rev_id: int, valeur: str = Form(...)):
    rev = db.revision(rev_id) if valeur == "public" else None
    if rev and rev["genre"] == "oral":
        raise HTTPException(400, "un oral blanc reste privé : ce sont tes réponses")
    return _visibilite("revisions", rev_id, valeur, f"/revision/{rev_id}")


@app.post("/campagne/{campagne_id}/visibilite")
def visibilite_campagne(campagne_id: int, valeur: str = Form(...)):
    return _visibilite("campagnes", campagne_id, valeur, f"/campagne/{campagne_id}")


# --- Mode duel : quiz en temps réel contre un autre compte, sans IA (duel.py) ---

def _maintenant_ms() -> int:
    return int(time.time() * 1000)


def _adversaires_possibles(moi_: dict) -> list[dict]:
    """Comptes actifs qui ont le droit Réviser, sauf soi."""
    return [k for k in db.comptes() if k["id"] != moi_["id"] and comptes.utilisable(k) and not k.get("supprime_le")
            and comptes.peut(k, "reviser")]


def _quiz_pour_duel(rev_id: int, moi_: dict) -> dict | None:
    """Un quiz prêt à soi, ou un quiz public d'un autre compte."""
    rev = db.revision(rev_id)
    if not rev or rev.get("compte_id") != moi_["id"]:
        rev = db.revision_partagee(rev_id)
    if not rev or rev["genre"] != "quiz" or rev["statut"] != "pret":
        return None
    return rev


def _nom(k: dict) -> str:
    return k.get("nom") or k["identifiant"]


def _duel_ou_404(duel_id: int) -> dict:
    d = db.duel(duel_id, moi()["id"])
    if d is None:
        raise HTTPException(404)
    return d


def _bilan_duels(lignes: list[dict], moi_id: int) -> dict:
    bilan = {"victoires": 0, "defaites": 0, "nuls": 0}
    for d in lignes:
        if d["statut"] == "fini":
            g = duel.gagnant(d, d["debut_ms"] + 10**12)
            bilan["nuls" if g is None else "victoires" if g == moi_id else "defaites"] += 1
    return bilan


@app.get("/duels", response_class=HTMLResponse)
def page_duels(request: Request, quiz: int | None = None):
    moi_ = moi()
    db.expirer_duels(duel.EXPIRE_INVITATION)
    lignes = db.duels_du_compte(moi_["id"])
    for d in lignes:
        if d["statut"] == "en_cours" and duel.phase(d, _maintenant_ms())["etape"] == "fini":
            d["statut"] = "fini"   # temps écoulé, personne ne l'a rouvert : plus « À jouer »
            if not apercu_en_cours():
                db.changer_statut_duel(d["id"], ("en_cours",), "fini")
        if d["statut"] == "fini":
            s = duel.scores(d, d["debut_ms"] + 10**12)
            d["mes_points"], d["ses_points"] = s[moi_["id"]]["points"], s[duel.adversaire_de(d, moi_["id"])]["points"]
    mes_quiz = [r for r in db.historique(genre="quiz", limite=100)[0] if r["statut"] == "pret"]
    publics = [r for r in (db.partages_revisions() if db.plusieurs_comptes() else []) if r["genre"] == "quiz"]
    return templates.TemplateResponse(request, "duels.html", {
        "lignes": lignes, "bilan": _bilan_duels(lignes, moi_["id"]), "moi_id": moi_["id"],
        "mes_quiz": mes_quiz, "publics": publics, "choisi": quiz, "adversaires": _adversaires_possibles(moi_),
        "durees": duel.DUREES, "duree_defaut": duel.DUREE_DEFAUT, "nombres": duel.NOMBRES,
        "nombre_defaut": duel.NOMBRE_DEFAUT})


@app.post("/duels")
def creer_duel(quiz: int = Form(...), adversaire: int = Form(...), nombre: int = Form(duel.NOMBRE_DEFAUT),
               duree: int = Form(duel.DUREE_DEFAUT)):
    moi_ = moi()
    rev = _quiz_pour_duel(quiz, moi_)
    if rev is None:
        raise HTTPException(404, "quiz introuvable")
    adv = next((k for k in _adversaires_possibles(moi_) if k["id"] == adversaire), None)
    if adv is None:
        raise HTTPException(400, "ce compte ne peut pas être défié")
    if duree not in duel.DUREES or (nombre and nombre not in duel.NOMBRES):
        raise HTTPException(400, "réglage invalide")
    questions = duel.tirer_questions(json.loads(rev["contenu"] or "[]"), nombre)
    if not questions:
        raise HTTPException(400, "ce quiz n'a pas de question")
    duel_id = db.creer_duel(moi_["id"], adv["id"], rev["id"], rev["sujet"], questions, duree)
    db.notifier_compte(adv["id"], f"duel:{duel_id}", f"⚔️ {_nom(moi_)} te défie en duel",
                       f"{rev['sujet']} · {len(questions)} questions. Ouvre le duel pour accepter.", f"/duel/{duel_id}")
    return RedirectResponse(f"/duel/{duel_id}", status_code=303)


def _recap_duel(d: dict, moi_id: int) -> list[dict]:
    lui = duel.adversaire_de(d, moi_id)
    recap = []
    for e in duel.deroule(d):
        q = d["questions"][e["i"]]
        mien, sien = duel._reponse(d, moi_id, e["i"]), duel._reponse(d, lui, e["i"])
        recap.append({"q": q, "mon_choix": mien["choix"] if mien else None, "son_choix": sien["choix"] if sien else None,
                      "mes_points": duel.points(d, moi_id, e["i"], e["ouvre"]),
                      "ses_points": duel.points(d, lui, e["i"], e["ouvre"])})
    return recap


@app.get("/duel/{duel_id}", response_class=HTMLResponse)
def page_duel(request: Request, duel_id: int):
    d = _duel_ou_404(duel_id)
    moi_id = moi()["id"]
    lui = duel.adversaire_de(d, moi_id)
    contexte = {"d": d, "moi_id": moi_id, "lui_nom": d["createur_nom"] if lui == d["createur_id"] else d["adversaire_nom"],
                "je_defie": d["createur_id"] == moi_id, "duel_expire": duel.EXPIRE_INVITATION // 60}
    if d["statut"] == "fini":
        fin = d["debut_ms"] + 10**12
        s = duel.scores(d, fin)
        contexte.update(recap=_recap_duel(d, moi_id), mes=s[moi_id], siens=s[lui], gagnant=duel.gagnant(d, fin))
    return templates.TemplateResponse(request, "duel.html", contexte)


@app.get("/duel/{duel_id}/etat")
def etat_duel(duel_id: int, q: int = -1):
    """Interrogé chaque seconde par la page du duel : étape, temps restant, scores, question en cours."""
    moi_id = moi()["id"]
    d = _duel_ou_404(duel_id)
    maintenant = _maintenant_ms()
    if not apercu_en_cours():   # « Voir en tant que » : l'admin regarde sans être « là » à la place du joueur
        if d["statut"] in ("invite", "pret", "en_cours") and maintenant - int((d["presence"] or {}).get(str(moi_id), 0)) > 2000:
            db.noter_presence_duel(duel_id, moi_id, maintenant)
            d["presence"] = {**(d["presence"] or {}), str(moi_id): maintenant}
        if d["statut"] in ("invite", "pret") and d["cree_le"].timestamp() * 1000 < maintenant - duel.EXPIRE_INVITATION * 1000:
            db.expirer_duels(duel.EXPIRE_INVITATION)
            d = _duel_ou_404(duel_id)
        if d["statut"] == "pret" and all(maintenant - int((d["presence"] or {}).get(str(j), 0)) <= duel.PRESENT * 1000
                                         for j in duel.joueurs(d)):
            if db.changer_statut_duel(duel_id, ("pret",), "en_cours", debut_ms=maintenant):
                d = _duel_ou_404(duel_id)
            else:
                d = _duel_ou_404(duel_id)   # l'autre page l'a lancé au même moment : son heure de départ
        if d["statut"] == "en_cours" and duel.phase(d, maintenant)["etape"] == "fini":
            db.changer_statut_duel(duel_id, ("en_cours",), "fini")
            d["statut"] = "fini"
    lui = duel.adversaire_de(d, moi_id)
    p = duel.phase(d, maintenant) if d["statut"] in ("en_cours", "fini") else {"etape": "attente"}
    s = duel.scores(d, maintenant) if d.get("debut_ms") is not None else {moi_id: {"points": 0, "bonnes": 0}, lui: {"points": 0, "bonnes": 0}}
    present = maintenant - int((d["presence"] or {}).get(str(lui), 0)) <= duel.PRESENT * 1000
    rep = {"statut": d["statut"], "etape": p["etape"], "n": len(d["questions"]),
           "reste": max(0, p["fin"] - maintenant) if "fin" in p else None, "duree": d["duree"] * 1000,
           "moi": s[moi_id], "lui": {**s[lui], "present": present}}
    if "i" in p:
        i = p["i"]
        rep["i"] = i
        mien, sien = duel._reponse(d, moi_id, i), duel._reponse(d, lui, i)
        rep["mon_choix"] = mien["choix"] if mien else None
        rep["lui"]["a_repondu"] = sien is not None
        if q != i:
            rep["html"] = templates.env.get_template("_duel_question.html").render(q=d["questions"][i], i=i, n=len(d["questions"]))
        if p["etape"] == "revelation":
            question = d["questions"][i]
            rep["revelation"] = {
                "bonne": question["reponse"], "son_choix": sien["choix"] if sien else None,
                "mes_points": duel.points(d, moi_id, i, p["ouvre"]), "ses_points": duel.points(d, lui, i, p["ouvre"]),
                "explication": str(templates.env.filters["maths"](question.get("explication") or ""))}
    return JSONResponse(rep, headers={"Cache-Control": "no-store"})


@app.post("/duel/{duel_id}/repondre")
def repondre_duel(duel_id: int, i: int = Form(...), choix: int = Form(...)):
    moi_id = moi()["id"]
    d = _duel_ou_404(duel_id)
    maintenant = _maintenant_ms()
    if not 0 <= i < len(d["questions"]) or not 0 <= choix < len(d["questions"][i]["choix"]):
        raise HTTPException(400)
    if not duel.peut_repondre(d, moi_id, i, maintenant) or not db.repondre_duel(duel_id, moi_id, i, choix, maintenant):
        return JSONResponse({"ok": False}, status_code=409)
    return JSONResponse({"ok": True})


@app.post("/duel/{duel_id}/accepter")
def accepter_duel(duel_id: int):
    d = _duel_ou_404(duel_id)
    if d["adversaire_id"] != moi()["id"]:
        raise HTTPException(403)
    if db.changer_statut_duel(duel_id, ("invite",), "pret"):
        db.notifier_compte(d["createur_id"], f"duel:{duel_id}:accepte", f"⚔️ {d['adversaire_nom']} accepte ton duel",
                           f"{d['sujet']} : ouvre le duel, il commence dès que vous êtes là tous les deux.",
                           f"/duel/{duel_id}")
    return RedirectResponse(f"/duel/{duel_id}", status_code=303)


@app.post("/duel/{duel_id}/refuser")
def refuser_duel(duel_id: int):
    d = _duel_ou_404(duel_id)
    moi_id = moi()["id"]
    if d["adversaire_id"] == moi_id:
        db.changer_statut_duel(duel_id, ("invite", "pret"), "refuse")
    else:
        db.changer_statut_duel(duel_id, ("invite", "pret"), "annule")
    return RedirectResponse("/duels", status_code=303)


@app.post("/duel/{duel_id}/revanche")
def revanche_duel(duel_id: int):
    """Mêmes questions dans un autre ordre, contre le même compte (c'est soi qui défie cette fois)."""
    d = _duel_ou_404(duel_id)
    moi_ = moi()
    lui = duel.adversaire_de(d, moi_["id"])
    if d["statut"] != "fini" or not any(k["id"] == lui for k in _adversaires_possibles(moi_)):
        raise HTTPException(400)
    questions = duel.tirer_questions(d["questions"], 0)
    nouveau = db.creer_duel(moi_["id"], lui, d["revision_id"], d["sujet"], questions, d["duree"])
    db.notifier_compte(lui, f"duel:{nouveau}", f"⚔️ {_nom(moi_)} veut sa revanche",
                       f"{d['sujet']} · {len(questions)} questions. Ouvre le duel pour accepter.", f"/duel/{nouveau}")
    return RedirectResponse(f"/duel/{nouveau}", status_code=303)
