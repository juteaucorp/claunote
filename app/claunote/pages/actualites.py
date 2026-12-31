"""Actualités : fil, sources, sujets, lecteur, alertes.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import datetime as dt
import re
import time
from urllib.parse import quote, urlencode, urlsplit
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import Markup
from claunote import actualites, apparence, article_complet, comptes, cve, db, fuites, incidents, notifications, pronote, securite

from claunote.main import (_entier_ou_rien, _navigation_interne, app, moi, rendu_markdown, templates)


# --- Actualités (flux RSS, sujets suivis) ----------------------------------------

VUES_ACTU = {"pour_toi": "Pour toi", "tout": "Tout", "favoris": "Favoris"}
PAR_PAGE_ACTU = 30


def _jour_actu(d: dt.datetime, aujourdhui: dt.date) -> str:
    jour = d.astimezone(pronote.PARIS).date()
    ecart = (aujourdhui - jour).days
    if ecart <= 0:
        return "Aujourd'hui"
    if ecart == 1:
        return "Hier"
    mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
            "novembre", "décembre"]
    jours = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
    return f"{jours[jour.weekday()]} {jour.day} {mois[jour.month - 1]}"


def _quand_actu(d: dt.datetime) -> str:
    """« à 18:40 », « hier à 18:40 », « lundi à 18:40 » ou « il y a 9 jours »."""
    d = d.astimezone(pronote.PARIS)
    ecart = (dt.datetime.now(pronote.PARIS).date() - d.date()).days
    heure = d.strftime("%H:%M")
    if ecart <= 0:
        return f"de {heure}"
    if ecart == 1:
        return f"d'hier à {heure}"
    if ecart < 7:
        return f"de {['lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche'][d.weekday()]} à {heure}"
    return f"d'il y a {ecart} jours"


def _categories_actu(flux_l: list) -> list[dict]:
    """Les catégories (dossiers) des sources, avec leurs articles non lus, comme dans un lecteur RSS."""
    par: dict[str, dict] = {}
    for f in flux_l:
        if f.get("categorie") and not f.get("sujet_id"):
            c = par.setdefault(f["categorie"], {"nom": f["categorie"], "non_lus": 0})
            c["non_lus"] += f.get("non_lus") or 0
    return sorted(par.values(), key=lambda c: c["nom"].lower())


TYPES_ACTU = {"article": ("", "Articles"), "audio": ("audio", "Podcasts"), "video": ("video", "Vidéos")}
PERIODES_ACTU = {"24h": (1, "24 heures"), "7j": (7, "7 jours"), "30j": (30, "30 jours")}


def _un_par_source(articles: list[dict]) -> list[dict]:
    """Le premier article de chaque site, dans l'ordre."""
    vus: dict[str, dict] = {}
    for a in articles:
        vus.setdefault(a["source"], a)
    return list(vus.values())


def _total_actu(total: int, page: int) -> str:
    """Le total d'articles, ou « plus de 1 000 » quand il a été plafonné (voir db.articles)."""
    if total >= page * PAR_PAGE_ACTU + db.PLAFOND_TOTAL:
        return "plus de " + f"{total // 100 * 100:,}".replace(",", "\u202f")
    return str(total)


@app.get("/actualites", response_class=HTMLResponse)
def page_actualites(request: Request, vue: str = "pour_toi", sujet: str = "", flux: str = "",
                    page: str = "", article: str = "", q: str = "", categorie: str | None = None,
                    type: str = "", periode: str = "", non_lus: str = "", tri: str = ""):
    sujet, flux, article = _entier_ou_rien(sujet), _entier_ou_rien(flux), _entier_ou_rien(article)
    page = min(_entier_ou_rien(page) or 1, 1_000_000)   # un numéro géant dépasserait ce que la base sait compter
    non_lus = non_lus.strip().lower() in ("1", "true", "on", "oui", "yes")
    vue = vue if vue in VUES_ACTU else "pour_toi"
    q = q.strip()[:200]
    categorie = (categorie or "").strip() or None
    type = type if type in TYPES_ACTU else ""
    periode = periode if periode in PERIODES_ACTU else ""
    filtres = bool(q or categorie is not None or type or periode or non_lus)
    if sujet or flux or (filtres and vue != "favoris"):
        vue = "tout"   # une recherche ou un filtre porte sur tous les articles (ou sur les favoris)
    if q:
        tri = "pertinence" if tri == "pertinence" else "recents"
    elif vue == "pour_toi" and not sujet:
        tri = "recents" if tri == "recents" else "importance"   # « Pour toi » : le plus important d'abord, jour par jour
    else:
        tri = "recents"
    page = max(page, 1)
    vraie_visite = not request.headers.get("x-rafraichir")   # pas le rafraîchissement automatique de la page
    if vraie_visite:   # ton heure de lecture
        try:
            actualites.noter_lecture()
        except Exception as e:
            print(f"actualités : heure de lecture non notée : {e}", flush=True)
    precedente = actualites.visite(noter=vraie_visite and not db.en_lecture_seule())
    if vraie_visite and _navigation_interne(request):   # tu es sur Actualités : les alertes sont sous tes yeux
        try:
            db.alertes_vues()
        except Exception as e:
            print(f"actualités : alertes non marquées vues : {e}", flush=True)
    liste, total = db.articles(vue, sujet, flux, PAR_PAGE_ACTU, (page - 1) * PAR_PAGE_ACTU, q=q, categorie=categorie,
                               media=TYPES_ACTU[type][0] if type else None,
                               jours=PERIODES_ACTU[periode][0] if periode else None, non_lus=non_lus, tri=tri)
    if not q:   # une recherche montre chaque article trouvé (pas de regroupement « aussi chez »)
        liste = actualites.regrouper(liste, precedente)
    else:
        liste = [{**a, "aussi": [], "image_id": a["id"], "ids": [a["id"]], "sources": 1,
                  "nouveau": bool(precedente and a["cree_le"] > precedente)} for a in liste]
    accueil = page == 1 and not sujet and not flux and not filtres and vue != "favoris"
    # « Depuis ta visite » (Inoreader, Feedly) et ce qui monte (tendances), en haut de la première page
    depuis = None
    if accueil and vue == "pour_toi" and precedente:
        depuis = {**db.actualites_depuis(precedente), "le": precedente,
                  "le_txt": _quand_actu(precedente), "absent": time.time() - precedente.timestamp() > 20 * 3600}
    tendances = db.tendances() if accueil else []
    avec_cours = actualites.cours_permis()   # sans le droit « Cours » : ni « Pour tes cours », ni notions de cours
    cours = actualites.cours_lies([a.get("notion") for a in liste]) if avec_cours and comptes.peut(moi(), "bibliotheque") else {}
    aujourdhui = dt.datetime.now(pronote.PARIS).date()
    # « L'essentiel » : en haut de « Pour toi », première page seulement
    essentiel = None
    if vue == "pour_toi" and page == 1 and not sujet and not flux and not filtres:
        p = actualites.point()
        maintenant = time.time()
        frais = bool(p) and maintenant - float(p.get("le") or 0) < actualites.POINT_AFFICHE
        if p and p.get("points"):   # points gardés (pas encore lus) : 48 h au plus après leur arrivée
            p = {**p, "points": [x for x in p["points"] if (frais and not x.get("garde")) or (
                x.get("garde") and maintenant - float(x.get("ajoute_le") or 0) < actualites.GARDE_MAX)]}
        if p and p.get("points"):
            if not frais:   # seuls des points gardés restent : la phrase et la notion du jour, elles, sont périmées
                p = {**p, "en_bref": "", "a_retenir": None}
            sources = {a["id"]: a for a in db.articles_par_ids(sorted({i for x in p["points"] for i in x["ids"]}))}
            essentiel = {**p, "le_txt": dt.datetime.fromtimestamp(float(p["le"]), pronote.PARIS).strftime("%H:%M"),
                         "points": [{**x, "articles": [sources[i] for i in x["ids"] if i in sources]}
                                    for x in p["points"]]}
            essentiel["points"] = [{**x, "lu": (any if x.get("garde") else all)(a["lu"] for a in x["articles"]),
                                    # Un lien par site (le même nom répété quatre fois n'apprenait rien)
                                    "liens": _un_par_source(x["articles"]),
                                    "sources": len({a["source"] for a in x["articles"]}),
                                    "nouveau": bool(precedente and any(a["cree_le"] > precedente for a in x["articles"]))}
                                   for x in essentiel["points"] if x["articles"]]
            # Un point gardé parce qu'il n'était pas lu part dès qu'il l'est
            essentiel["points"] = [{**x, "garde_txt": _quand_actu(dt.datetime.fromtimestamp(
                                        float(x["ajoute_le"]), dt.timezone.utc)) if x.get("garde") else ""}
                                   for x in essentiel["points"] if not (x.get("garde") and x["lu"])]
            essentiel = essentiel if essentiel["points"] else None
        if essentiel:
            # Ceux du jour en haut ; les gardés (pas encore lus) dessous, repliés
            essentiel["anciens"] = [x for x in essentiel["points"] if x.get("garde")]
            essentiel["du_jour"] = [x for x in essentiel["points"] if not x.get("garde")]
            essentiel["nouveau"] = bool(precedente and float(p["le"]) > precedente.timestamp())
            for x in essentiel["points"]:   # icône de genre à la place du numéro (forme seulement)
                x["genre"], x["genre_nom"] = actualites.genre_point(x)
            essentiel["lecture"] = actualites.secondes_de_lecture(
                [essentiel.get("en_bref")] + [f"{x.get('titre') or ''} {x['texte']} {x.get('explication') or ''}"
                                              for x in essentiel["du_jour"]])
            r = essentiel.pop("a_retenir", None)
            if avec_cours and isinstance(r, dict) and r.get("notion") and r.get("texte"):
                essentiel["a_retenir"] = {**r, "cours": actualites.cours_lies([r["notion"]]).get(r["notion"]) if comptes.peut(moi(), "bibliotheque") else None}
    if depuis and essentiel:   # « Pendant ton absence » : seulement ce que « L'essentiel » ne dit pas déjà
        vus = {a["id"] for x in essentiel["points"] for a in x["articles"]}
        vus_ev = {a.get("evenement") for x in essentiel["points"] for a in x["articles"]} - {None}
        depuis["a_la_une"] = [a for a in depuis["a_la_une"] if a["id"] not in vus and a.get("evenement") not in vus_ev]
    # Pannes suivies en direct (page de statut, Downdetector) : pastille d'état sur les cartes et dans « L'essentiel »
    cles = [a["cle"] for a in liste if a.get("cle")] + [a["cle"] for x in (essentiel or {}).get("points", [])
                                                       for a in x["articles"] if a.get("cle")]
    pannes = _pannes(cles)
    if essentiel:
        for x in essentiel["points"]:
            suivies = {pannes[a["cle"]]["id"]: pannes[a["cle"]] for a in x["articles"] if a.get("cle") in pannes}
            # Un point peut parler de deux pannes (« France Titres, impôts coupés ») : chacune a sa ligne, en cours d'abord
            x["incidents"] = sorted(suivies.values(), key=lambda i: i["statut"] != "en_cours")[:3]
            x["incident"] = next(iter(x["incidents"]), None)
            graves = [a for a in x["articles"] if a.get("alerte")] or x["articles"]
            if suivies and all(pannes.get(a.get("cle"), {}).get("statut", "en_cours") != "en_cours" for a in graves):
                x["urgent"] = False   # tout ce qui était grave est rétabli : plus de « ! »
    en_direct = _en_direct() if accueil else []
    # « Pour toi » : ce qui était déjà lu en arrivant se replie en bas. Restent à leur place une alerte, un favori,
    # l'article visé par une notification et, à la mise à jour automatique, ce qui est déjà affiché (static/site.js)
    lus: list[dict] = []
    if accueil and vue == "pour_toi":
        en_place = {i for i in map(_entier_ou_rien, request.headers.get("x-en-place", "")[:4000].split(",")) if i} | {article}
        lus = [a for a in liste if a["lu"] and not a.get("alerte") and not a.get("favori") and not en_place & set(a["ids"])]
    ranges = {a["id"] for a in lus}
    groupes: list[tuple[str, list]] = []
    for a in liste:
        a["jour"] = jour = _jour_actu(a["publie_le"], aujourdhui)
        if a["id"] in ranges:
            continue
        if not groupes or groupes[-1][0] != jour:
            groupes.append((jour, []))
        groupes[-1][1].append(a)
    sujets = db.sujets(comptes=False)   # noms et liens seulement : compter les articles de chacun coûtait cher
    flux_l = db.flux_liste(comptes=False)

    recherche = {"q": q, "categorie": categorie, "type": type, "periode": periode, "non_lus": "1" if non_lus else "",
                 "tri": "pertinence" if tri == "pertinence" else ""}
    # Dans le lien : la pertinence d'une recherche, ou « par heure » choisi à la place de l'importance de « Pour toi »
    tri_lien = recherche["tri"] or ("recents" if tri == "recents" and vue == "pour_toi" and not sujet else "")

    def lien_page(n: int) -> str:
        return "/actualites?" + urlencode({k: v for k, v in {"vue": vue, "sujet": sujet, "flux": flux, **recherche,
                                                              "tri": tri_lien, "page": n}.items() if v})
    return templates.TemplateResponse(request, "actualites.html", {
        "recherche": recherche, "filtres": filtres, "types": TYPES_ACTU, "periodes": PERIODES_ACTU,
        "categories": _categories_actu(flux_l),
        "vue": vue, "vues": VUES_ACTU, "sujet": sujet, "flux": flux, "groupes": groupes, "lus": lus,
        "groupes_ou_lus": bool(groupes or lus), "total": total,
        "page": page, "pages": -(-total // PAR_PAGE_ACTU),
        "total_txt": _total_actu(total, page), "par": PAR_PAGE_ACTU, "lien_page": lien_page,
        "sujets": sujets, "flux_liste": flux_l, "article": article, "paris": pronote.PARIS,
        "sujet_nom": next((s["nom"] for s in sujets if s["id"] == sujet), None),
        "flux_nom": next((f["titre"] or f["url"] for f in flux_l if f["id"] == flux), None),
        "en_attente": sum(1 for f in flux_l if f["releve_le"] is None),
        "reglages": actualites.reglages(), "essentiel": essentiel, "cours": cours, "avec_cours": avec_cours, "tri": tri,
        "depuis": depuis, "tendances": tendances, "accueil": accueil, "pannes": pannes, "en_direct": en_direct,
        "failles": cve.pour_articles(liste)})


# --- Failles : les CVE de la semaine avec leurs données officielles (cve.py) ---------------------

@app.get("/actualites/failles", response_class=HTMLResponse)
def page_failles(request: Request, filtre: str = "", message: str = ""):
    filtre = filtre if filtre in ("exploitees", "critiques", "parc") else ""
    try:
        liste = cve.failles()
    except Exception as e:
        print(f"actualités : failles illisibles : {e}", flush=True)
        liste = []
    compte = {"tout": len(liste), "exploitees": sum(1 for f in liste if f["exploitee"]),
              "critiques": sum(1 for f in liste if (f["cvss"] or 0) >= 9), "parc": sum(1 for f in liste if f["parc"])}
    if filtre == "exploitees":
        liste = [f for f in liste if f["exploitee"]]
    elif filtre == "critiques":
        liste = [f for f in liste if (f["cvss"] or 0) >= 9]
    elif filtre == "parc":
        liste = [f for f in liste if f["parc"]]
    return templates.TemplateResponse(request, "actualites_failles.html", {
        "failles": liste, "filtre": filtre, "compte": compte, "parc": cve.parc(), "jours": cve.FAILLES_JOURS,
        "lecture_seule": db.en_lecture_seule(), "message": message[:80]})


@app.post("/actualites/parc")
def regler_parc(request: Request, produits: str = Form("")):
    liste = cve.lire_parc(produits[:4000])
    cve.enregistrer_parc(liste)
    return RedirectResponse("/actualites/failles?message=Parc+enregistré", status_code=303)


def _pannes(cles: list[str]) -> dict[str, dict]:
    """{clé d'article: incident + son état en une ligne}. Une base qui ne répond pas n'empêche pas la page."""
    return {k: {**i, "etat": incidents.resume(i)} for k, i in incidents.des_cles(cles).items()}


def _en_direct() -> list[dict]:
    """Pannes ouvertes dont parle le fil de ce compte (bandeau « En direct » en haut de la page)."""
    try:
        ouverts = db.incidents_ouverts()
        if not ouverts:
            return []
        miens = db.cles_du_fil([k for i in ouverts for k in i["articles"]])
        ouverts = [i for i in ouverts if miens & set(i["articles"])]
        # En cours d'abord, la plus récente en tête : les suivantes sont repliées (voir actualites.html)
        ouverts.sort(key=lambda i: (i["statut"] != "en_cours", -(i.get("dernier_article") or i["debut"]).timestamp()))
        return [{**i, "etat": incidents.resume(i), "indicateur": incidents.indicateur(i)} for i in ouverts]
    except Exception as e:
        print(f"actualités : incidents en direct illisibles : {e}", flush=True)
        return []


@app.get("/actualites/incident/{incident_id}", response_class=HTMLResponse)
def page_incident(request: Request, incident_id: int, releve: str = ""):
    """Suivi d'une panne : état vérifié (page de statut officielle, signalements Downdetector), journal, articles,
    et « Me tenir informé » (une notification à chaque vraie nouvelle, jusqu'à la clôture)."""
    inc = db.incident(incident_id)
    if not inc:
        raise HTTPException(404)
    if inc.get("remplace_par"):   # suivi ouvert à tort : le bon a pris sa place
        return RedirectResponse("/actualites/incident/" + str(int(inc["remplace_par"])), status_code=303)
    compte = moi()
    articles_l = db.articles_des_cles(list(inc["articles"]))
    sig = inc.get("signalements") or {}
    officiel = inc.get("officiel") or {}
    pages = inc.get("pages") or []
    return templates.TemplateResponse(request, "incident.html", {
        "inc": inc, "etat": incidents.resume(inc), "articles": articles_l, "paris": pronote.PARIS,
        "suivi": bool(compte) and db.incident_suivi_par(incident_id, compte["id"]),
        # Ce qui se passe, dit par le dernier article résumé : sans ça, la page n'expliquait rien
        "explication": next((a for a in articles_l if a.get("pourquoi")), None),
        # « Site officiel » est déjà le titre au-dessus : pas répété
        "officiel": re.sub(r"^Site officiel \([^)]*\) : ", "", incidents.texte_officiel(officiel)),
        "officiel_detail": officiel.get("message") or "",
        "site_direct": bool(officiel.get("site") or (pages and all(p[1] == "site" for p in pages))),
        "signalements": incidents.texte_signalements(sig.get("tendance") or {}),
        "courbe": incidents.courbe_svg(sig), "dd_url": sig.get("url"), "dd_bloque": sig.get("bloque"),
        "dd_essai": incidents.a_heure(sig["essai_le"]) if sig.get("essai_le") else "",
        "dd_reessai": incidents.vers(incidents.prochain_essai_dd(inc)) if sig.get("bloque") else "",
        "dd_sans_courbe": inc.get("downdetector") == "" or bool(sig.get("sans_courbe_le")),
        "autres": sig.get("autres") or [],
        "dd_problemes": ", ".join(f"{x['nom']} {x['part']} %" for x in sig.get("problemes") or []),
        "journal": [{**j, "heure": incidents.heure(j["le"])} for j in reversed(inc.get("journal") or [])],
        "analyse": incidents.analyse(inc), "admin": comptes.est_admin(compte) if compte else False,
        "releve_demande": releve == "1",
        # « commencée à 10 h 04 » une fois close, « depuis 10 h 04 » tant qu'elle dure
        "debut": (incidents.a_heure if inc["statut"] == "clos" else incidents.heure)(inc["debut"]),
        "pages": incidents.liens_pages(pages)})


@app.post("/actualites/incident/{incident_id}/suivre", response_class=HTMLResponse)
def suivre_incident(incident_id: int, suivre: bool = Form(True)):
    compte = moi()
    inc = db.incident(incident_id)
    if not compte or not inc:
        raise HTTPException(404)
    if db.en_lecture_seule():
        raise HTTPException(403)
    db.incident_suivre(inc["id"], compte["id"], suivre)
    # Retour vers la page de l'incident lu en base (jamais une adresse venue de la requête)
    return RedirectResponse("/actualites/incident/" + str(int(inc["id"])), status_code=303)


@app.post("/actualites/incident/{incident_id}/relever")
def relever_incident(request: Request, incident_id: int):
    """Admin : relevé tout de suite (page officielle + Downdetector, pause levée). Le worker relève, à son prochain
    passage (≤ 30 s) : la page n'attend pas les sites.
    Exprès sans le cadenas de l'administration (exception à la règle de main._sous_verrou) : rien n'est montré ni
    changé, un relevé est seulement avancé."""
    compte = moi()
    inc = db.incident(incident_id)
    if not inc:
        raise HTTPException(404)
    if not compte or not comptes.est_admin(compte) or db.en_lecture_seule():
        raise HTTPException(403)
    db.incident_maj(inc["id"], prochain_le=dt.datetime.now(dt.timezone.utc))
    sig = dict(inc.get("signalements") or {})
    if sig.pop("sans_courbe_le", None):   # Downdetector n'avait pas de courbe pour ce service : revu aussi
        db.incident_maj(inc["id"], signalements=sig or None)
    db.etat_ecrire("incidents_dd_pause", "0")
    securite.noter("incident_releve", request, f"relevé demandé : {inc['nom']}")
    return RedirectResponse("/actualites/incident/" + str(int(inc["id"])) + "?releve=1", status_code=303)


@app.get("/actualites/{article_id}/image")
def actualite_image(article_id: int):
    """L'illustration de l'article, réduite et passée par le site (la page ne charge rien d'un site tiers)."""
    a = db.article(article_id)
    image = actualites.vignette(a["image"]) if a and a.get("image") else None
    if not image:
        return Response(status_code=404, headers={"Cache-Control": f"private, max-age={actualites.VIGNETTE_ECHEC}"})
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


@app.get("/actualites/{article_id}/lire", response_class=HTMLResponse)
def actualite_lire_ici(request: Request, article_id: int):
    """« Lire ici » : le texte complet de l'article, sans pub ni menus (Trafilatura, voir article_complet.py)."""
    a = db.article(article_id)   # sous RLS : seulement un article de son propre fil
    if not a or not a.get("lien"):
        raise HTTPException(404)
    if fuites.est_article(a):   # une seule page pour toutes les fuites depuis des années : le résumé dit tout
        lu = {"titre": a["titre"], "texte": a["extrait"], "site": fuites.HOTE}
    else:
        lu = article_complet.lire(a["lien"])
    return templates.TemplateResponse(request, "lire_article.html", {
        "a": a, "lu": lu, "texte": Markup(rendu_markdown(lu["texte"])) if lu else None,
        "minutes": article_complet.minutes_de_lecture(lu["texte"]) if lu else 0,
        "site": (lu or {}).get("site") or (urlsplit(a["lien"]).hostname or "").removeprefix("www.")})


@app.post("/actualites/{article_id}/favori", response_class=HTMLResponse)
def actualite_favori(article_id: int):
    a = db.article(article_id)
    if not a:
        raise HTTPException(404)
    db.article_maj(article_id, favori=not a["favori"])
    return templates.get_template("_actualite_favori.html").render(a={**a, "favori": not a["favori"]})


@app.post("/actualites/{article_id}/lu")
def actualite_lue(article_id: int):
    db.article_maj(article_id, lu=True)
    actualites.noter_lecture()
    return {"ok": True}


@app.post("/actualites/alertes/vues")
def actualites_alertes_vues(ids: str = Form("")):
    """Le pop-up d'alerte vient d'être montré : ces alertes (et leurs reprises) ne surgiront plus, sur aucun appareil."""
    liste = [int(i) for i in ids.split(",") if i.strip().isdecimal()][:30]
    return {"ok": True, "vues": db.alertes_vues(liste)}


@app.get("/actualites/vigie", response_class=HTMLResponse)
def page_vigie(request: Request):
    """Page cachée (easter egg : 10 appuis rapides sur l'onglet Actualités, voir base.html) : Vigie, l'outil de veille d'un ami.
    Pas d'iframe : Vigie demande une connexion et la CSP (frame-src 'self') reste fermée ; une carte et un lien.
    La trouver débloque le style Vigie dans Réglages → Apparence."""
    # « Voir en tant que » : l'admin qui regarde ne débloque rien à la place du compte (et la base refuse d'écrire)
    nouveau = False if db.en_lecture_seule() else apparence.debloquer_vigie(moi())
    ap = apparence.lire(moi())
    # La page cachée est toujours en Vigie sombre (aperçu) ; comme partout, Vigie gagne sur la saison (sinon le fond
    # d'hiver, ses flocons et ses couleurs passaient par-dessus)
    return templates.TemplateResponse(request, "vigie.html", {
        "url": VIGIE_URL, "nouveau": nouveau, "style": ap["style"],
        "apparence_forcee": {**ap, "style": "vigie", "theme": "sombre", "saison_active": ""}})


VIGIE_URL = "https://vigie.dix-neuf.ovh"


@app.post("/actualites/{article_id}/histoire-lue")
def actualite_histoire_lue(article_id: int):
    """« Lu » sur une carte : l'article et ses reprises chez les autres sites (la même histoire)."""
    return {"ok": True, "ids": db.histoire_lue(article_id)}


@app.post("/actualites/tout-lu")
def actualites_tout_lu(vue: str = Form("pour_toi")):
    db.articles_tout_lu(vue)
    return RedirectResponse(f"/actualites?vue={quote(vue)}", status_code=303)


@app.post("/actualites/relever", response_class=HTMLResponse)
def actualites_relever():
    db.etat_ecrire("actualites_relever", "oui")
    return "C'est demandé : les nouveaux articles arrivent d'ici une minute."


def _page_sources(request: Request, message: str = "", erreur: str = "", saisie: dict | None = None):
    flux_l = db.flux_liste()
    dossiers: dict[str, list] = {}
    for f in sorted(flux_l, key=lambda f: (f["sujet_id"] is not None, not f.get("categorie"), (f.get("categorie") or "").lower())):
        nom = "Recherches Google Actualités" if f["sujet_id"] else (f.get("categorie") or "Sans catégorie")
        dossiers.setdefault(nom, []).append(f)
    return templates.TemplateResponse(request, "actualites_sources.html", {
        "dossiers": dossiers, "noms_categories": sorted({f["categorie"] for f in flux_l if f.get("categorie")}, key=str.lower)
                                                 or [c for c in dict.fromkeys(c for _, _, c, _ in actualites.FLUX_DEFAUT)],
        "sujets": db.sujets(), "flux_liste": flux_l, "message": message, "erreur": erreur,
        "saisie": saisie or {}, "reglages": actualites.reglages(), "paris": pronote.PARIS,
        "notifs": notifications.preferences().get("actualites", True),
        "quotidien": actualites.heure_quotidienne(), "personnalise": actualites.personnalise(),
        "defaut": (defaut := actualites.profil_defaut()), "permanent": actualites.defaut_en_permanence(),
        "defaut_le": dt.datetime.fromtimestamp(float(defaut["le"]), pronote.PARIS).strftime("%d/%m à %H:%M")
                     if defaut.get("le") else "",
        "suivi": actualites.comptes_suivant_defaut() if comptes.est_admin(moi()) else None})


@app.get("/actualites/sources", response_class=HTMLResponse)
def page_actualites_page_sources(request: Request, message: str = ""):
    return _page_sources(request, message)


def _categorie(texte: str) -> str:
    return re.sub(r"\s+", " ", texte or "").strip()[:40]


@app.post("/actualites/flux", response_class=HTMLResponse)
def ajouter_flux(request: Request, url: str = Form(...), notifier: bool = Form(False), categorie: str = Form("")):
    try:
        adresse, infos, items = actualites.decouvrir(url)
    except actualites.FluxIllisible as e:
        return _page_sources(request, erreur=f"Flux non ajouté : {e}.", saisie={"url": url, "categorie": categorie})
    actualites.marquer_personnalise()
    categorie = _categorie(categorie) or actualites.categorie_connue(adresse, infos["site"] or "") \
        or ("Podcast" if items and all(i["media"] == "audio" for i in items) else "") \
        or ("YouTube" if items and all(i["media"] == "video" for i in items) else "")
    flux_id = db.flux_ajouter(adresse, infos["titre"], infos["site"] or urlsplit(adresse).hostname or "", notifier=notifier,
                              categorie=categorie)
    sujets = db.sujets()
    for i in items:  # déjà en ligne : rangés sans notification, triés par l'IA au prochain passage
        i["cle"] = actualites.cle_article(i["lien"], i["titre"], flux_id)
        i["sujets"] = actualites.par_mots_cles(sujets, i)
        if not sujets:
            i["tri"] = "mots_cles"
    n = db.articles_ajouter(flux_id, items, annonce=True)
    db.flux_maj(flux_id, releve_le=dt.datetime.now(dt.timezone.utc), erreur=None, echecs=0)
    return RedirectResponse("/actualites/sources?" + urlencode(
        {"message": f"« {infos['titre'] or adresse} » ajouté : {n} article{'s' if n > 1 else ''}."}) + "#flux", status_code=303)


@app.post("/actualites/flux/{flux_id}/notifier")
def flux_notifier(flux_id: int, notifier: bool = Form(False)):
    actualites.marquer_personnalise()
    db.flux_maj(flux_id, notifier=notifier)
    return RedirectResponse("/actualites/sources#flux", status_code=303)


@app.post("/actualites/flux/{flux_id}/categorie")
def flux_categorie(flux_id: int, categorie: str = Form("")):
    """Ranger une source dans une catégorie (dossier), comme dans un lecteur RSS."""
    actualites.marquer_personnalise()
    db.flux_maj(flux_id, categorie=_categorie(categorie))
    return RedirectResponse(f"/actualites/sources#f{flux_id}", status_code=303)


@app.post("/actualites/flux/{flux_id}/supprimer")
def supprimer_flux(flux_id: int):
    actualites.marquer_personnalise()
    db.flux_supprimer(flux_id)
    return RedirectResponse("/actualites/sources?message=Flux+retiré#flux", status_code=303)


def _mots(texte: str) -> list[str]:
    vus, mots = set(), []
    for m in re.split(r"[,;\n]", texte or ""):
        m = m.strip()
        if m and m.lower() not in vus:
            vus.add(m.lower())
            mots.append(m[:60])
    return mots


def _recherche_sujet(sujet_id: int, recherche: bool):
    """Case « chercher aussi sur Google Actualités » : un flux de recherche lié au sujet."""
    sujet = next((s for s in db.sujets() if s["id"] == sujet_id), None)
    if not sujet:
        return
    if recherche and not sujet["recherche_id"]:
        actualites.ajouter_recherche(sujet)
    elif not recherche and sujet["recherche_id"]:
        db.flux_supprimer(sujet["recherche_id"])
    db.etat_ecrire("actualites_relever", "oui")


@app.post("/actualites/sujets", response_class=HTMLResponse)
def ajouter_sujet(request: Request, nom: str = Form(...), description: str = Form(""), mots_cles: str = Form(""),
                  notifier: bool = Form(False), recherche: bool = Form(False)):
    nom = nom.strip()[:80]
    if not nom:
        return _page_sources(request, erreur="Donne un nom au sujet.")
    actualites.marquer_personnalise()
    sujet_id = db.sujet_ajouter(nom, description.strip()[:500], _mots(mots_cles), notifier)
    if sujet_id is None:
        return _page_sources(request, erreur=f"Le sujet « {nom} » existe déjà.",
                        saisie={"nom": nom, "description": description, "mots_cles": mots_cles})
    _recherche_sujet(sujet_id, recherche)
    db.articles_retrier()   # les articles de la semaine sont relus avec ce nouveau sujet (sans renotifier)
    return RedirectResponse("/actualites/sources?" + urlencode(
        {"message": f"Sujet « {nom} » ajouté : les articles de la semaine sont relus avec lui."}) + "#sujets", status_code=303)


@app.post("/actualites/sujets/{sujet_id}")
def modifier_sujet(request: Request, sujet_id: int, nom: str = Form(...), description: str = Form(""), mots_cles: str = Form(""),
                   notifier: bool = Form(False), recherche: bool = Form(False)):
    sujets = db.sujets()
    avant = next((s for s in sujets if s["id"] == sujet_id), None)
    if not avant:
        raise HTTPException(404)
    champs = {"nom": nom.strip()[:80] or avant["nom"], "description": description.strip()[:500],
              "mots_cles": _mots(mots_cles), "notifier": notifier}
    if any(s["nom"] == champs["nom"] and s["id"] != sujet_id for s in sujets):
        return _page_sources(request, erreur=f"Le sujet « {champs['nom']} » existe déjà.")
    actualites.marquer_personnalise()
    db.sujet_maj(sujet_id, **champs)
    _recherche_sujet(sujet_id, recherche)
    if (champs["description"], champs["mots_cles"], champs["nom"]) != (avant["description"], avant["mots_cles"],
                                                                     avant["nom"]):
        db.articles_retrier()
    return RedirectResponse("/actualites/sources?message=Sujet+enregistré#sujets", status_code=303)


@app.post("/actualites/sujets/{sujet_id}/supprimer")
def supprimer_sujet(sujet_id: int):
    actualites.marquer_personnalise()
    db.sujet_supprimer(sujet_id)
    return RedirectResponse("/actualites/sources?message=Sujet+retiré#sujets", status_code=303)


@app.post("/actualites/suivre-defaut")
def actualites_suivre_defaut():
    """Revenir au fil par défaut (ses changements sont remplacés)."""
    actualites.suivre_defaut()
    db.etat_ecrire("actualites_relever", "oui")
    return RedirectResponse("/actualites/sources?" + urlencode(
        {"message": "Ton fil suit de nouveau le fil par défaut."}), status_code=303)


@app.post("/actualites/defaut")
def actualites_defaut(request: Request, depuis: str = Form("mon-fil")):
    """Admin : son fil (ou la sélection de départ) devient le fil par défaut de tous les comptes non personnalisés."""
    if depuis == "depart":   # la sélection de départ : son fil ne la remplace plus tout seul
        db.etat_ecrire("actualites_defaut_permanent", "non")
    p = actualites.definir_defaut(depuis_mon_fil=depuis != "depart")
    securite.noter("actualites_defaut", request, f"{'sélection de départ' if p['depart'] else 'fil de l’admin'} : "
                   f"{len(p['sujets'])} sujets, {len(p['flux'])} flux")
    db.etat_ecrire("actualites_relever", "oui")
    return RedirectResponse("/actualites/sources?" + urlencode(
        {"message": ("La sélection de départ" if p["depart"] else "Ton fil") + " est maintenant le fil par défaut : "
                    "les comptes qui n'ont rien changé le reçoivent d'ici une minute."}) + "#defaut", status_code=303)


@app.post("/actualites/defaut/permanent")
def actualites_defaut_permanent(request: Request, permanent: bool = Form(False)):
    """Admin : son fil est-il le fil par défaut en permanence (chaque changement suivi par les autres comptes) ?"""
    db.etat_ecrire("actualites_defaut_permanent", "oui" if permanent else "non")
    if permanent:
        actualites.definir_defaut()
        db.etat_ecrire("actualites_relever", "oui")
    securite.noter("actualites_defaut", request, f"fil de l’admin par défaut en permanence : {'oui' if permanent else 'non'}")
    return RedirectResponse("/actualites/sources#defaut", status_code=303)


@app.post("/actualites/reglages")
def regler_actualites(ia: bool = Form(False), notifs: bool = Form(False), quotidien: str = Form("auto"),
                      heure: str = Form("")):
    if quotidien == "heure":
        try:
            quotidien = dt.time.fromisoformat(heure).strftime("%H:%M")
        except ValueError:
            quotidien = "auto"
    actualites.enregistrer_reglages({"ia": ia, "quotidien": quotidien if quotidien in ("auto", "non") or ":" in quotidien
                                     else "auto"})
    notifications.enregistrer_preferences({**notifications.preferences(), "actualites": notifs})
    return RedirectResponse("/actualites/sources?message=Réglages+enregistrés#reglages", status_code=303)
