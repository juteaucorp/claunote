import json, os, socket, threading, time
from datetime import datetime, timedelta
import pytest
from playwright.sync_api import sync_playwright
from tests.test_site import anonyme, client, agenda, FauxPronote  # noqa
from tests.test_navigateur import IPHONE, _connecter, _BaseVide

OUT = os.environ.get("CAP_OUT", "/tmp/cap")
ETAT = os.environ.get("CAP_ETAT", "avant")

def test_captures(agenda, monkeypatch):
    import uvicorn
    from claunote import db, main, pronote, apparence
    monkeypatch.setattr(db, "connect", lambda *a, **k: _BaseVide())
    FauxPronote.etat_ = {"connecte": True, "nom": "JUTEAU Anto", "classe": "BTS SIO 2 SISR"}
    auj = datetime.now(pronote.PARIS).replace(hour=0, minute=0, second=0, microsecond=0)
    lundi = auj - timedelta(days=auj.weekday())
    cr = []
    def c(d, h, m, dur, mat, disp=False, salle="B12", prof="M. Martin"):
        deb = (lundi + timedelta(days=d)).replace(hour=h, minute=m)
        cr.append({"debut": deb.isoformat(), "fin": (deb + timedelta(minutes=dur)).isoformat(), "matiere": mat,
                   "dispense": disp, "genre": "lesson", "salle": salle, "prof": prof, "statut": ""})
    for sem in (0, 7):
        for d in (0, 1):      # lundi mardi en entreprise
            c(sem+d, 8, 0, 120, "SISR - RESEAUX", True); c(sem+d, 10, 15, 105, "CEJM", True); c(sem+d, 13, 30, 240, "SLAM", True)
        for d in (2, 3, 4):
            c(sem+d, 8, 0, 120, "SISR - RESEAUX", salle="B12"); c(sem+d, 10, 15, 105, "MATHEMATIQUES", salle="A04", prof="Mme Durand")
            c(sem+d, 13, 30, 110, "CEJM", salle="C21", prof="M. Leroy"); c(sem+d, 15, 30, 110, "ANGLAIS", salle="L03", prof="Mrs Smith")
    edt = {"du": (lundi - timedelta(days=1)).isoformat(), "au": (lundi + timedelta(days=21)).isoformat(), "creneaux": cr}
    valeurs = {"pronote_synchro": datetime.now(pronote.PARIS).isoformat(timespec="minutes"), "pronote_edt": json.dumps(edt)}
    monkeypatch.setattr(db, "etat_valeur", lambda k: valeurs.get(k))
    monkeypatch.setattr(db, "a_revoir_par_matiere", lambda: {"Réseaux": {"cartes": 5, "paquet": 7, "fiche": None},
        "Mathématiques": {"cartes": 0, "paquet": None, "fiche": {"id": 3, "sujet": "Suites numériques"}}})
    style = {}
    orig = apparence.lire
    monkeypatch.setattr(apparence, "lire", lambda *a, **k: {**orig(*a, **k), "theme": style.get("t", "clair"), "style": style.get("s", "claunote")})
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    serveur = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
    threading.Thread(target=serveur.run, daemon=True).start()
    while not serveur.started: time.sleep(0.02)
    site = f"http://127.0.0.1:{port}"
    p = sync_playwright().start(); nav = p.chromium.launch(executable_path=[x for x in __import__("glob").glob("/opt/pw-browsers/chromium*/chrome-linux*/chrome")][0])
    for nom, opts in [("iphone", {**IPHONE, "device_scale_factor": 2}), ("pc", {"viewport": {"width": 1280, "height": 900}, "device_scale_factor": 2})]:
        for t, s in [("clair", "claunote"), ("sombre", "claunote"), ("sombre", "vigie")]:
            style.update(t=t, s=s)
            ctx = nav.new_context(**opts, color_scheme="dark" if t == "sombre" else "light", reduced_motion="reduce")
            page, err = _connecter(ctx, site)
            page.goto(site + "/agenda"); page.wait_for_load_state("networkidle"); page.wait_for_timeout(900)
            page.screenshot(path=f"{OUT}/{ETAT}-{nom}-{t}-{s}.png", full_page=True)
            if page.locator(".edt-onglet").count() > 2:
                page.locator(".edt-onglet").nth(2).click(); page.wait_for_timeout(200)
                page.locator(".edt-jours").scroll_into_view_if_needed()
                page.screenshot(path=f"{OUT}/{ETAT}-{nom}-{t}-{s}-lycee.png", full_page=True)
                page.locator(".edt-onglet").nth(0).click()
            el = page.locator(".edt-jours")
            if el.count(): el.screenshot(path=f"{OUT}/{ETAT}-{nom}-{t}-{s}-onglets.png")
            assert not err, err
            ctx.close()
    nav.close(); p.stop(); serveur.should_exit = True
