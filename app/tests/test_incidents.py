"""Incidents suivis en direct, sans base : repérage du service en panne, lecture des pages de statut et de la
courbe Downdetector, décision (en cours, rétabli, clos), textes courts. Aucun appel à Claude nulle part."""
import datetime as dt
import json
import time

import httpx
import pytest

from claunote import comptes, incidents

UTC = dt.timezone.utc


@pytest.fixture(autouse=True)
def _sans_flaresolverr(monkeypatch):
    """Par défaut, pas de service FlareSolverr : Downdetector lu directement (client simulé des tests)."""
    monkeypatch.setattr(incidents, "FLARESOLVERR", "")


def _a(titre, evenement=None, pourquoi="", titre_ia=None):
    return {"titre": titre, "titre_ia": titre_ia, "evenement": evenement, "pourquoi": pourquoi}


@pytest.mark.parametrize("titre, evenement, attendu", [
    ("Panne Microsoft 365 : Outlook et Teams perturbés", "panne-microsoft-365", "microsoft-365"),
    ("Connexions à Microsoft 365 perturbées : erreurs 503", None, "microsoft-365"),
    ("Incident chez OVHcloud : des milliers de sites inaccessibles", "incident-ovhcloud-roubaix", "ovhcloud"),
    ("Outage at Cloudflare takes down half the web", "cloudflare-outage", "cloudflare"),
    ("Gmail en panne pour des millions d'utilisateurs", "panne-gmail", "google-workspace"),
])
def test_service_du_catalogue(titre, evenement, attendu):
    assert incidents.service_de(_a(titre, evenement))[0] == attendu


def test_le_nom_le_plus_precis_gagne():
    s = incidents.service_de(_a("Microsoft 365 en panne, pas Azure", "panne-microsoft-365"))
    assert s == ("microsoft-365", "Microsoft 365", True)


@pytest.mark.parametrize("titre, evenement", [
    ("Fuite de données chez Free : 19 millions de clients", "fuite-free"),
    ("Faille critique dans FortiOS, activement exploitée", "fortios-cve-2026-1"),
    ("Microsoft publie ses correctifs de décembre", "patch-tuesday-decembre"),
    ("Incident de sécurité chez Orange : données volées", "orange-incident-securite"),
    # Changement annoncé (retour d'Anto, 19/12) : pas une panne
    ("Exchange Online : coupure de l'authentification Basic en janvier 2027, SQL Server Database Mail ne pourra "
     "plus envoyer de mails", "fin-basic-auth-exchange"),
    ("Microsoft retire l'authentification de base : interruption prévue pour les vieux clients", "fin-basic-auth"),
])
def test_pas_une_panne(titre, evenement):
    assert incidents.service_de(_a(titre, evenement)) is None


def test_cyberattaque_qui_fait_tomber_le_service_reste_une_panne():
    assert incidents.service_de(_a("Cyberattaque : le site de la SNCF hors service", "panne-sncf-cyberattaque")) \
        == ("sncf", "SNCF", False)


def test_service_hors_catalogue_par_l_etiquette_et_le_titre():
    s = incidents.service_de(_a("Grosse panne chez Doctolib ce matin", "panne-doctolib"))
    assert s == ("doctolib", "Doctolib", False)
    assert incidents.service_de(_a("Panne géante ce matin", "panne-geante")) is None   # aucun nom propre


# --- Downdetector -------------------------------------------------------------------------------------------

def _page_dd(valeurs, base=5, debut=dt.datetime(2026, 12, 17, 0, 0, tzinfo=UTC)):
    xs = [(debut + dt.timedelta(minutes=15 * i)).isoformat() for i in range(len(valeurs))]
    lignes = [f"{{ x: '{x}', y: {y} }}," for x, y in zip(xs, valeurs)]
    lignes += [f"{{ x: '{x}', y: {base} }}," for x in xs]
    return "<script type='text/javascript'>\nvar data = [\n" + "\n".join(lignes) + "\n];</script>", xs


def test_courbe_downdetector_lue_et_comprise():
    valeurs = [4] * 50 + [120, 900, 3200, 2500, 1200, 400] + [60, 20, 8, 6]
    page, xs = _page_dd(valeurs)
    lu = incidents.lire_downdetector(page)
    assert len(lu["serie"]) == len(valeurs) and len(lu["base"]) == len(valeurs)
    t = incidents.tendance(lu)
    assert t["etat"] == "retombe" and t["pic"] == 3200 and t["pic_le"] == xs[52] and t["actuel"] == 6
    en_plein = incidents.tendance({"serie": lu["serie"][:54], "base": lu["base"][:54]})
    assert en_plein["etat"] == "pic"
    assert incidents.tendance({"serie": [[x, 5] for x in xs], "base": []})["etat"] == "normal"
    assert "pic de 3\u202f200 signalements" in incidents.texte_signalements(t)
    assert "retombés à 6" in incidents.texte_signalements(t)


def test_courbe_json_aussi_lue():
    page = 'window.__data = {"series":[{"x":"2026-12-17T10:00:00Z","y":3},{"x":"2026-12-17T10:15:00Z","y":5},' \
           '{"x":"2026-12-17T10:30:00Z","y":80},{"x":"2026-12-17T10:45:00Z","y":7}]}'
    lu = incidents.lire_downdetector(page)
    assert [y for _, y in lu["serie"]] == [3, 5, 80, 7] and lu["base"] == []


def _transport(routes):
    def gerer(request):
        r = routes.get(str(request.url))
        if r is None:
            return httpx.Response(404)
        statut, corps = r if isinstance(r, tuple) else (200, r)
        return httpx.Response(statut, text=corps if isinstance(corps, str) else json.dumps(corps))
    return httpx.Client(transport=httpx.MockTransport(gerer))


def test_downdetector_qui_refuse_le_robot():
    c = _transport({incidents.DD_URL.format("ovh"): (403, "<title>Just a moment...</title>")})
    with pytest.raises(incidents.Bloque):
        incidents.releve_downdetector("ovh", c)
    assert incidents.releve_downdetector("inconnu", c) is None   # 404 : pas de page de ce nom


VRAI_CLIENT = httpx.Client


def _flaresolverr(monkeypatch, repondre):
    """FlareSolverr simulé : `repondre(json reçu)` → (code HTTP, corps JSON) ou exception httpx."""
    vus = []

    def gerer(request):
        d = json.loads(request.content)
        vus.append(d)
        code, corps = repondre(d)
        return httpx.Response(code, json=corps)

    monkeypatch.setattr(incidents, "FLARESOLVERR", "http://flaresolverr:8191/v1")
    monkeypatch.setattr(incidents.httpx, "Client",
                        lambda **k: VRAI_CLIENT(transport=httpx.MockTransport(gerer), timeout=k.get("timeout")))
    return vus


def test_downdetector_lu_par_flaresolverr(monkeypatch):
    page = ("<script>var chart = {data: [" + ",".join(
        f"{{ x: '2026-12-17T{h:02d}:00:00+00:00', y: {v} }}" for h, v in [(7, 2), (8, 3), (9, 900), (10, 40)])
        + "]};</script>")
    vus = _flaresolverr(monkeypatch, lambda d: (200, {"status": "ok", "solution": {"status": 200, "response": page}}))
    direct = _transport({})   # jamais appelé : tout passe par FlareSolverr
    lu = incidents.releve_downdetector("ovh", direct)
    assert vus == [{"cmd": "request.get", "url": incidents.DD_URL.format("ovh"), "maxTimeout": 60000}]
    assert [y for _, y in lu["serie"]] == [2, 3, 900, 40]


def test_flaresolverr_qui_echoue_ou_page_absente(monkeypatch):
    direct = _transport({})
    _flaresolverr(monkeypatch, lambda d: (200, {"status": "error", "message": "Challenge not solved"}))
    with pytest.raises(incidents.Bloque):
        incidents.releve_downdetector("ovh", direct)
    _flaresolverr(monkeypatch, lambda d: (200, {"status": "ok", "solution": {"status": 404, "response": ""}}))
    assert incidents.releve_downdetector("inconnu", direct) is None


def test_flaresolverr_eteint_lecture_directe(monkeypatch):
    def eteint(d):
        raise httpx.ConnectError("flaresolverr: Name or service not known")
    c = _transport({incidents.DD_URL.format("ovh"): (403, "<title>Just a moment...</title>")})
    _flaresolverr(monkeypatch, eteint)
    with pytest.raises(incidents.Bloque):   # repli direct : refusé comme avant
        incidents.releve_downdetector("ovh", c)


def test_nom_downdetector_invalide_jamais_envoye(monkeypatch):
    direct = _transport({})
    vus = _flaresolverr(monkeypatch, lambda d: (200, {"status": "ok", "solution": {"status": 200, "response": ""}}))
    for slug in ("../admin", "http://192.168.1.1", "", "a" * 80, "OVH Cloud"):
        assert incidents.releve_downdetector(slug, direct) is None
    assert vus == []


# --- Pages de statut ----------------------------------------------------------------------------------------

DEBUT = dt.datetime(2026, 12, 17, 9, 0, tzinfo=UTC)


def _statuspage(statut="investigating", nom="Degraded performance for Outlook", maj="2026-12-17T10:00:00Z"):
    return {"incidents": [{"name": nom, "status": statut, "created_at": "2026-12-17T09:05:00Z", "updated_at": maj,
                           "shortlink": "https://stspg.io/x",
                           "incident_updates": [{"body": "We are investigating <b>connection</b> errors."}]},
                          {"name": "Old thing", "status": "resolved", "created_at": "2026-11-01T09:00:00Z",
                           "updated_at": "2026-11-01T10:00:00Z", "incident_updates": []}]}


def test_statuspage_lue_et_incident_choisi():
    c = _transport({"https://www.githubstatus.com/api/v2/incidents.json": _statuspage(),
                    "https://www.githubstatus.com/api/v2/status.json": {"status": {"indicator": "minor",
                                                                                   "description": "Minor"}}})
    lu = incidents.lire_page("https://www.githubstatus.com", "statuspage", c)
    o = incidents.officiel([lu], DEBUT, {"github"}, plusieurs=False)
    assert o["etat"] == "incident" and o["statut"] == "investigating" and o["message"] == \
        "We are investigating connection errors."
    assert "enquête en cours" in incidents.texte_officiel(o)


def test_page_a_plusieurs_produits_garde_l_incident_qui_correspond():
    lu = {"url": "https://public-cloud.status-ovhcloud.com", "global": {"indicateur": "minor", "texte": "Minor"},
          "incidents": [{"nom": "Instances unreachable in GRA7", "statut": "investigating", "maj": DEBUT,
                         "debut": DEBUT, "message": "", "url": ""}]}
    # La page a toujours un petit incident quelque part : sans rapport avec la panne, il n'est pas pris
    assert incidents.officiel([lu], DEBUT, {"roubaix", "datacenter"}, plusieurs=True) is None
    o = incidents.officiel([lu], DEBUT, {"gra7", "instances"}, plusieurs=True)
    assert o["titre"] == "Instances unreachable in GRA7"


def test_flux_rss_de_statut_resolu():
    rss = """<?xml version="1.0"?><rss version="2.0"><channel><title>Status</title>
      <item><title>Resolved: Outlook connectivity issues</title><description>Service has been restored.</description>
      <pubDate>Wed, 17 Dec 2026 15:05:00 GMT</pubDate><link>https://x/1</link></item></channel></rss>"""
    c = _transport({"https://status.exemple.com/feed": rss})
    lu = incidents.lire_page("https://status.exemple.com/feed", "rss", c)
    o = incidents.officiel([lu], DEBUT, {"outlook"}, plusieurs=False)
    assert o["etat"] == "resolu" and "résolu" in incidents.texte_officiel(o)


@pytest.mark.parametrize("motif", ["\n", "<script ", "<link ", "<title ", "[a](https://x", "challenge-platform/",
                                   '<path class="recharts-area-curve'])
def test_page_piegee_lue_vite(motif):
    """Une page de 2 Mo faite de lignes vides ou de balises jamais refermées occupait le worker (ou le site) des heures :
    le temps grandissait avec le carré de la taille. Ici 80 Ko : 26 s avant pour les lignes vides."""
    page = motif * (80_000 // len(motif))
    c = _transport({"https://statut.exemple/": page})
    debut = time.perf_counter()
    for genre in ("site", "html"):
        incidents.lire_page("https://statut.exemple/", genre, c)
    incidents.lire_downdetector(page)
    assert time.perf_counter() - debut < 2


def test_blocs_retires_meme_imbriques():
    page = "<head><title>x</title></head>Avant<svg><style>a{}</style></svg> milieu <SCRIPT a=1>1<2</script> après <style>jamais fermé"
    assert incidents._propre(incidents._sans_blocs(page, "script", "style", "noscript", "svg", "head")) == "Avant milieu après jamais fermé"


def test_page_html_ordinaire():
    c = _transport({"https://status.exemple.com": "<html><body><h1>All Systems Operational</h1></body></html>",
                    "https://status.autre.com": "<p>Partial outage: we are investigating login failures.</p>"})
    ok = incidents.lire_page("https://status.exemple.com", "html", c)
    assert incidents.officiel([ok], DEBUT, set(), plusieurs=False)["etat"] == "ok"
    ko = incidents.lire_page("https://status.autre.com", "html", c)
    assert incidents.officiel([ko], DEBUT, set(), plusieurs=False)["etat"] == "incident"


def test_page_de_statut_trouvee_par_les_liens_de_l_article(monkeypatch):
    notees = {}
    monkeypatch.setattr(incidents.db, "page_statut_connue", lambda s: None)
    monkeypatch.setattr(incidents.db, "page_statut_noter", lambda s, p: notees.update({s: p}))
    c = _transport({
        "https://journal.fr/article": '<a href="https://status.doctolib.fr/incidents/1">statut</a>'
                                      '<a href="https://status.ailleurs.com">pub</a>',
        "https://status.doctolib.fr/incidents/1": "<p>Investigating: appointments unavailable</p>",
    })
    pages = incidents.trouver_pages("doctolib", "Doctolib", ["https://journal.fr/article"], c)
    assert pages == [["https://status.doctolib.fr/incidents/1", "html"]] == notees["doctolib"]


def test_catalogue_sans_recherche(monkeypatch):
    monkeypatch.setattr(incidents.db, "page_statut_connue", lambda s: pytest.fail("pas de recherche"))
    assert incidents.trouver_pages("github", "GitHub", [], None) == incidents.CATALOGUE["github"]["pages"]


# --- Décision et textes -------------------------------------------------------------------------------------

def _inc(**k):
    base = {"id": 7, "service": "github", "nom": "GitHub", "statut": "en_cours", "debut": DEBUT, "retabli_le": None,
            "clos_le": None, "fin_raison": None, "pages": [["https://www.githubstatus.com", "statuspage"]],
            "pages_le": DEBUT, "officiel": None, "signalements": None, "downdetector": None, "evenements": [],
            "articles": ["k"], "dernier_article": DEBUT, "journal": [], "suivi": False}
    return {**base, **k}


@pytest.fixture
def ecrit(monkeypatch):
    champs = {}
    monkeypatch.setattr(incidents.db, "incident_maj", lambda i, **c: champs.update(c))
    monkeypatch.setattr(incidents.db, "etat_valeur", lambda cle: None)
    monkeypatch.setattr(incidents.db, "etat_ecrire", lambda cle, v: champs.update({"_pause": v}))
    monkeypatch.setattr(incidents.db, "incident_clos_avant", lambda service, i: None)
    return champs


def _pages(statut):
    return _transport({"https://www.githubstatus.com/api/v2/incidents.json": _statuspage(statut, nom="GitHub Actions down"),
                       incidents.DD_URL.format("github"): _page_dd([4] * 20 + [500, 50, 6])[0]})


def test_cycle_en_cours_retabli_clos(ecrit):
    m = DEBUT + dt.timedelta(hours=1)
    incidents.relever(_inc(), _pages("investigating"), maintenant=m)
    assert ecrit.get("statut") is None and ecrit["officiel"]["etat"] == "incident"
    assert [j["genre"] for j in ecrit["journal"]] == ["officiel", "signalements"]
    assert ecrit["prochain_le"] == m + dt.timedelta(seconds=incidents.RELEVE_VIF)   # incident confirmé : relevé serré
    etape1 = {**_inc(), **ecrit}
    ecrit.clear()
    incidents.relever(etape1, _pages("resolved"), maintenant=m + dt.timedelta(minutes=30))
    assert ecrit["statut"] == "retabli" and ecrit["fin_raison"] == "selon la page officielle"
    etape2 = {**etape1, **ecrit}
    ecrit.clear()
    incidents.relever(etape2, _pages("resolved"), maintenant=m + dt.timedelta(hours=3))
    assert ecrit["statut"] == "clos" and ecrit["journal"][-1]["genre"] == "clos"


def test_rechute_apres_retabli(ecrit):
    m = DEBUT + dt.timedelta(hours=1)
    incidents.relever(_inc(statut="retabli", retabli_le=m, officiel={"etat": "resolu"}), _pages("identified"),
                      maintenant=m + dt.timedelta(minutes=20))
    assert ecrit["statut"] == "en_cours" and ecrit["journal"][-1]["genre"] == "reprise"


# --- Page officielle jamais passée à « résolu » (Blackboard, « En direct » trois jours après) ------------------------

MESSAGE = ("At this time all Blackboard LMS instances have been restored across all environments *except for the small "
           "number of customers impacted and notified regarding the recent security incident*. If you continue to have "
           "problems with Single Sign On please review the instructions in the [support portal](https://support.exemple.com/x) "
           "before you open a case, and share the details of your configuration with the team.")
TITRE = "Blackboard LMS Service Interruption - Global"
OUVERT = dt.datetime(2026, 12, 28, 9, 4, tzinfo=UTC)     # premier article
CORRIGE = dt.datetime(2026, 12, 28, 13, 35, tzinfo=UTC)  # dernier message de la page officielle


def _blackboard(statut="monitoring", maj=CORRIGE, dd=None, message=MESSAGE):
    pages = {"https://status.blackboard.com/api/v2/incidents.json": {"incidents": [
                 {"id": "c35y", "name": TITRE, "status": statut, "created_at": "2026-12-26T08:00:00Z",
                  "updated_at": maj.isoformat(), "shortlink": "https://stspg.io/9x", "incident_updates": [{"body": message}]}]},
             "https://status.blackboard.com/api/v2/status.json": {"status": {"indicator": "critical",
                                                                             "description": "Partial System Outage"}}}
    if dd:
        pages[incidents.DD_URL.format("blackboard")] = dd
    return _transport(pages)


def _inc_blackboard(**k):
    # Tel que gardé par la version d'avant : lien court, message coupé en plein mot, mise en forme laissée
    return _inc(**{"service": "blackboard", "nom": "Blackboard", "debut": OUVERT, "pages_le": OUVERT, "downdetector": "",
                   "pages": [["https://status.blackboard.com", "statuspage"]], "dernier_article": OUVERT + dt.timedelta(hours=20),
                   "officiel": {"etat": "incident", "statut": "monitoring", "titre": TITRE, "message": MESSAGE[:280],
                                "maj": CORRIGE.isoformat(), "url": "https://stspg.io/9x"},
                   "journal": [{"le": "2026-12-28T13:39:00+00:00", "genre": "officiel", "source": "page officielle",
                                "texte": f"Page officielle (stspg.io) : correctif en surveillance à 14 h 35, « {TITRE} » : "
                                         + MESSAGE[:150]}], **k})


def test_correctif_en_surveillance_oublie_clos(ecrit):
    """La panne déjà bloquée se clôt au premier relevé après la mise à jour, et ses textes sont réécrits proprement."""
    incidents.relever(_inc_blackboard(), _blackboard(), maintenant=dt.datetime(2026, 12, 31, 9, 0, tzinfo=UTC))
    assert ecrit["statut"] == "clos" and "correctif en place" in ecrit["fin_raison"]
    officiel, clos = ecrit["journal"]   # même nouvelle, mieux lue : la ligne est réécrite, pas doublée
    assert officiel["le"].startswith("2026-12-28") and clos["genre"] == "clos"
    assert officiel["texte"].startswith(f"Page officielle (status.blackboard.com) : correctif en surveillance, « {TITRE} » : At this")
    assert "recent security incident. If you" in officiel["texte"] and "*" not in officiel["texte"]
    assert ecrit["officiel"]["url"] == "https://status.blackboard.com/incidents/c35y"


@pytest.mark.parametrize("apres, statut", [(5, None), (7, "clos")])
def test_correctif_en_surveillance_6_h_sans_rechute(ecrit, apres, statut):
    incidents.relever(_inc_blackboard(), _blackboard(), maintenant=CORRIGE + dt.timedelta(hours=apres))
    assert ecrit.get("statut") == statut


def test_vraie_panne_jamais_close_trop_tot(ecrit):
    tard = CORRIGE + dt.timedelta(hours=8)
    # Correctif en place, mais les signalements remontent : toujours en cours
    pic = _page_dd([4] * 20 + [500, 600], debut=tard - dt.timedelta(hours=5, minutes=30))[0]
    incidents.relever(_inc_blackboard(downdetector="blackboard"), _blackboard(dd=pic), maintenant=tard)
    assert "statut" not in ecrit and ecrit["signalements"]["tendance"]["etat"] == "pic"
    # La page officielle dit encore quelque chose de neuf : en cours, même après plus de 3 jours
    ecrit.clear()
    jour4 = OUVERT + dt.timedelta(days=4)
    incidents.relever(_inc_blackboard(), _blackboard("identified", maj=jour4 - dt.timedelta(hours=5), message="New fix."),
                      maintenant=jour4)
    assert "statut" not in ecrit and ecrit["journal"][-1]["genre"] == "officiel"
    # Cause trouvée mais pas de correctif : 7 h de silence ne suffisent pas
    ecrit.clear()
    enquete = _inc_blackboard(officiel=None, journal=[])
    incidents.relever(enquete, _blackboard("identified"), maintenant=CORRIGE + dt.timedelta(hours=7))
    assert "statut" not in ecrit


def test_page_officielle_figee_sans_correctif_close_apres_24_h(ecrit):
    enquete = _inc_blackboard(officiel=None, journal=[])
    # La presse en parle encore : on attend. Plus d'article depuis 12 h : clos. Et 3 jours au plus dans tous les cas
    incidents.relever({**enquete, "dernier_article": CORRIGE + dt.timedelta(hours=22)}, _blackboard("identified"),
                      maintenant=CORRIGE + dt.timedelta(hours=25))
    assert "statut" not in ecrit
    relu = {**enquete, "officiel": ecrit["officiel"], "journal": [{**ecrit["journal"][0], "le": CORRIGE.isoformat()}]}
    for fin in (dict(), {"dernier_article": OUVERT + dt.timedelta(days=3)}):
        ecrit.clear()
        incidents.relever({**relu, **fin}, _blackboard("identified"),
                          maintenant=OUVERT + (dt.timedelta(days=3, hours=1) if fin else dt.timedelta(hours=33)))
        assert ecrit["statut"] == "clos" and "inchangée" in ecrit["fin_raison"]


def test_pic_de_la_veille_ne_garde_pas_la_panne_ouverte(ecrit):
    """Downdetector refuse le robot depuis la veille : la dernière courbe lue ne dit plus rien de maintenant."""
    veille = {"etat": "pic", "pic": 900, "pic_le": OUVERT.isoformat(), "actuel": 700, "actuel_le": OUVERT.isoformat()}
    incidents.relever(_inc_blackboard(signalements={"tendance": veille}), _blackboard(), maintenant=OUVERT + dt.timedelta(days=1))
    assert ecrit["statut"] == "clos"


def test_article_d_apres_coup_ne_relance_pas_le_direct(ecrit, monkeypatch):
    """Panne close, page officielle toujours pas à « résolu » : un article de bilan n'en rouvre pas une nouvelle."""
    clos_le = dt.datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(incidents.db, "incident_clos_avant", lambda service, i: {
        "id": 6, "clos_le": clos_le, "officiel": {"titre": TITRE}})
    neuf = _inc_blackboard(debut=clos_le + dt.timedelta(hours=5), dernier_article=clos_le + dt.timedelta(hours=5),
                           officiel=None, journal=[])
    m = clos_le + dt.timedelta(hours=5, minutes=10)
    incidents.relever(neuf, _blackboard(), maintenant=m)
    assert ecrit["statut"] == "clos" and "déjà close" in ecrit["fin_raison"]
    ecrit.clear()   # la page a bougé depuis la clôture : c'est reparti, on suit
    incidents.relever(neuf, _blackboard("investigating", maj=m, message="We are investigating again."), maintenant=m)
    assert "statut" not in ecrit and ecrit["officiel"]["statut"] == "investigating"


def test_textes_de_la_page_officielle():
    lu = incidents.lire_page("https://status.blackboard.com", "statuspage", _blackboard())
    m = lu["incidents"][0]["message"]
    assert "environments except for the small" in m and "in the support portal before" in m
    assert incidents._couper("regarding the recent security incident", 34) == "regarding the recent security…"
    assert incidents._couper("court", 34) == "court"
    o = incidents.officiel([lu], OUVERT, {"blackboard"}, plusieurs=False)
    assert incidents.texte_officiel(o) == (f"Page officielle (status.blackboard.com) : correctif en surveillance, « {TITRE} » "
                                           "(dernier point le 28/12 à 14\u00a0h\u00a035)")
    maintenant = dt.datetime.now(dt.timezone.utc)
    assert incidents.a_heure(maintenant).startswith("à ") and incidents.a_heure(maintenant - dt.timedelta(days=1)).startswith("hier à ")
    r = incidents.resume(_inc_blackboard())   # la pastille dit déjà « En cours »
    assert r["texte"] == "En cours : correctif en surveillance" and r["detail"] == "correctif en surveillance"


def test_sans_page_ni_signalements_clos_apres_12_h(ecrit):
    c = _transport({})
    inc = _inc(pages=[], pages_le=DEBUT + dt.timedelta(hours=12), service="doctolib", nom="Doctolib", downdetector="")
    incidents.relever(inc, c, maintenant=DEBUT + dt.timedelta(hours=2))
    assert ecrit.get("statut") is None
    incidents.relever(inc, c, maintenant=DEBUT + dt.timedelta(hours=13))
    assert ecrit["statut"] == "clos" and "12 h" in ecrit["fin_raison"]


def test_downdetector_bloque_mis_en_pause(ecrit):
    c = _transport({"https://www.githubstatus.com/api/v2/incidents.json": {"incidents": []},
                    incidents.DD_URL.format("github"): (403, "Just a moment")})
    incidents.relever(_inc(), c, maintenant=DEBUT)
    assert ecrit["_pause"] == f"{DEBUT.timestamp() + incidents.DD_PAUSE}:direct"
    assert ecrit["signalements"]["bloque"] is True


def test_resume_et_courbe():
    r = incidents.resume(_inc(statut="retabli", retabli_le=DEBUT, fin_raison="selon la page officielle"))
    assert r["libelle"] == "Rétabli" and "selon la page officielle" in r["texte"]
    page, _ = _page_dd([4] * 10 + [300, 20])
    lu = incidents.lire_downdetector(page)
    r = incidents.resume(_inc(signalements={"tendance": incidents.tendance(lu)},
                              officiel={"etat": "incident", "statut": "identified"}))
    assert r["texte"].startswith("En cours : cause identifiée · pic de 300 signalements")
    courbe = incidents.courbe_svg(lu)
    assert courbe["pic"]["n"] == 300 and courbe["serie"].startswith("M0.0,")


def test_un_suiveur_prevenu_au_plus_toutes_les_30_min(monkeypatch):
    envois, vus = [], {}
    suiveurs = [{"compte_id": 1, "vu": 0, "notifie_le": None},
                {"compte_id": 5, "vu": 1, "notifie_le": DEBUT}]
    monkeypatch.setattr(incidents.db, "incident_suiveurs", lambda i: suiveurs)
    monkeypatch.setattr(incidents.db, "notifier_compte", lambda *a: envois.append(a) or True)
    monkeypatch.setattr(incidents.db, "incident_suiveur_maj", lambda i, c, vu, n: vus.update({c: vu}))
    monkeypatch.setattr(incidents.notifications, "preferences", lambda c=None: {"actualites": True})
    inc = _inc(journal=[{"le": "", "genre": "officiel", "texte": "A", "source": ""},
                        {"le": "", "genre": "signalements", "texte": "B", "source": ""}])
    assert incidents.prevenir(inc, maintenant=DEBUT + dt.timedelta(minutes=10)) == 1
    assert envois[0][0] is None and envois[0][1] == "actu-incident:7:2@1" and envois[0][4] == "/actualites/incident/7"
    assert vus == {1: 2}   # le compte 5 a eu une nouvelle il y a 10 min : la suivante attend
    inc["journal"].append({"le": "", "genre": "retabli", "texte": "Rétabli", "source": ""})
    envois.clear()
    assert incidents.prevenir(inc, maintenant=DEBUT + dt.timedelta(minutes=12)) == 2   # rétabli : tout de suite
    assert envois[1][0] == 5 and "Rétabli" in envois[1][3]


def test_page_de_statut_jamais_prise_pour_un_fichier(tmp_path):
    fichier = tmp_path / "prive.xml"
    fichier.write_text('<rss version="2.0"><channel><title>S</title><item><title>lu sur le disque</title></item></channel></rss>')
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=str(fichier).encode())))
    with pytest.raises(ValueError):
        incidents.lire_rss("https://statut.fr/rss", c)


# --- Pages du site ------------------------------------------------------------------------------------------

from claunote import db  # noqa: E402
from tests.test_actualites import SUJETS, article  # noqa: E402
from tests.test_site import anonyme, client  # noqa: E402,F401  (fixtures du site)


def _inc_page():
    page, _ = _page_dd([4] * 30 + [900, 3200, 400, 20])
    lu = incidents.lire_downdetector(page)
    return _inc(nom="Microsoft 365", service="microsoft-365", statut="retabli", retabli_le=DEBUT,
                fin_raison="selon la page officielle", downdetector="microsoft-365",
                officiel={"etat": "resolu", "titre": "Outlook errors", "statut": "resolved", "message": "Fixed.",
                          "maj": DEBUT.isoformat(), "url": "https://status.cloud.microsoft"},
                signalements={**lu, "tendance": incidents.tendance(lu), "url": incidents.DD_URL.format("microsoft-365")},
                journal=[{"le": DEBUT.isoformat(), "genre": "retabli", "texte": "Rétabli (selon la page officielle)",
                          "source": "suivi"}])


def test_page_incident_et_me_tenir_informe(client, monkeypatch):  # noqa: F811
    suivis = set()
    monkeypatch.setattr(db, "incident", lambda i: _inc_page() if i == 7 else None)
    monkeypatch.setattr(db, "articles_des_cles", lambda cles: [{**article(3, "Panne Microsoft 365"), "lu": False}])
    monkeypatch.setattr(db, "incident_suivi_par", lambda i, c: i in suivis)
    monkeypatch.setattr(db, "incident_suivre", lambda i, c, s=True: suivis.add(i) if s else suivis.discard(i))
    r = client.get("/actualites/incident/7")
    assert r.status_code == 200
    assert "Microsoft 365" in r.text and "Rétabli" in r.text and "Me tenir informé" in r.text
    assert 'class="courbe-dd"' in r.text and "pic 3200" in r.text and "Panne Microsoft 365" in r.text
    assert "status.cloud.microsoft" in r.text
    assert client.post("/actualites/incident/7/suivre", data={"suivre": "true"}, follow_redirects=False).status_code == 303
    assert 7 in suivis and "Ne plus suivre" in client.get("/actualites/incident/7").text
    client.post("/actualites/incident/7/suivre", data={"suivre": "false"})
    assert not suivis
    assert client.get("/actualites/incident/8").status_code == 404


def test_admin_demande_un_releve(client, monkeypatch):  # noqa: F811
    maj, etat = {}, {}
    monkeypatch.setattr(db, "incident", lambda i: _inc_page() if i == 7 else None)
    monkeypatch.setattr(db, "articles_des_cles", lambda cles: [])
    monkeypatch.setattr(db, "incident_suivi_par", lambda i, c: False)
    monkeypatch.setattr(db, "incident_maj", lambda i, **c: maj.update(c))
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: etat.update({k: v}))
    assert "Relever maintenant" in client.get("/actualites/incident/7").text
    r = client.post("/actualites/incident/7/relever", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/actualites/incident/7?releve=1"
    assert maj["prochain_le"] and etat["incidents_dd_pause"] == "0"
    assert "Relevé demandé" in client.get("/actualites/incident/7?releve=1").text
    monkeypatch.setattr(comptes, "est_admin", lambda c: False)   # un invité : ni bouton ni relevé
    assert "Relever maintenant" not in client.get("/actualites/incident/7").text
    assert client.post("/actualites/incident/7/relever").status_code == 403


def test_pastille_en_direct_sur_la_carte(client, monkeypatch):  # noqa: F811
    a = {**article(1, "Panne Microsoft 365", tri="ia", sujets=[7], score=0.9, pourquoi="Pas encore clos"),
         "cle": "k1", "lu": False, "favori": False, "noms_sujets": [], "total": 1}
    monkeypatch.setattr(db, "articles", lambda *x, **k: ([a], 1))
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[0], "n": 1, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    monkeypatch.setattr(incidents, "des_cles", lambda cles: {"k1": _inc_page()} if "k1" in cles else {})
    r = client.get("/actualites?vue=tout")
    assert 'class="en-direct retabli" href="/actualites/incident/7"' in r.text


@pytest.mark.parametrize("document", [
    # Liste d'objets à la Microsoft (Title, Status, LastUpdatedTime)
    [{"Id": "1", "Title": "Outlook.com", "Status": "Service degradation", "LastUpdatedTime": "2026-12-17T10:00:00Z",
      "Message": "Some users can't sign in."},
     {"Id": "2", "Title": "Teams", "Status": "Operational"}],
    # Enveloppe et casse différentes
    {"value": [{"service": "Outlook.com", "status": "Investigating", "message": "Some users can't sign in."},
               {"service": "OneDrive", "status": "operational"}]},
])
def test_page_microsoft_lue_quelle_que_soit_sa_forme(document):
    c = _transport({"https://status.cloud.microsoft/api/posts/m365Consumer": document})
    lu = incidents.lire_page("https://status.cloud.microsoft/api/posts/m365Consumer", "microsoft", c)
    assert [i["nom"] for i in lu["incidents"]] == ["Outlook.com"]
    o = incidents.officiel([lu], DEBUT, {"microsoft", "outlook"}, plusieurs=False)
    assert o["etat"] == "incident" and o["message"] == "Some users can't sign in."


def test_page_microsoft_tout_va_bien_puis_retabli():
    c = _transport({"https://m/ok": [{"Title": "Outlook.com", "Status": "Operational"}],
                    "https://m/fini": [{"Title": "Outlook.com", "Status": "Service restored",
                                        "LastUpdatedTime": "2026-12-17T12:00:00Z"}]})
    ok = incidents.lire_page("https://m/ok", "microsoft", c)
    assert ok["incidents"] == [] and incidents.officiel([ok], DEBUT, set(), plusieurs=False)["etat"] == "ok"
    fini = incidents.lire_page("https://m/fini", "microsoft", c)
    assert incidents.officiel([fini], DEBUT, set(), plusieurs=False)["etat"] == "resolu"
    with pytest.raises(ValueError):
        incidents.lire_page("https://m/ok", "microsoft", _transport({"https://m/ok": {"rien": 1}}))


def test_pages_lues_sans_rien_sur_la_panne(ecrit):
    c = _transport({"https://www.githubstatus.com/api/v2/incidents.json": {"incidents": []},
                    "https://www.githubstatus.com/api/v2/status.json": {"status": {}}})
    incidents.relever(_inc(downdetector=""), c, maintenant=DEBUT)
    assert ecrit["officiel"]["etat"] == "rien" and ecrit["journal"] == []
    assert "aucun incident publié" in incidents.texte_officiel(ecrit["officiel"])
    assert "statut" not in ecrit   # trop tôt pour conclure


def test_page_officielle_calme_retabli_apres_3_h(ecrit):
    """Microsoft 365 « En direct » depuis la veille alors que sa page ne montre rien : rétabli, puis clos 2 h après."""
    c = _transport({"https://www.githubstatus.com/api/v2/incidents.json": {"incidents": []},
                    "https://www.githubstatus.com/api/v2/status.json": {"status": {"indicator": "none"}}})
    plus_tard = DEBUT + dt.timedelta(hours=11)
    incidents.relever(_inc(downdetector="", dernier_article=plus_tard), c, maintenant=plus_tard)
    assert ecrit["statut"] == "retabli" and "plus d'incident" in ecrit["fin_raison"]


def test_vrais_documents_microsoft():
    """Formes relevées le 2026-12-17 sur status.cloud.microsoft (m365Consumer : une liste ; mac, azure : un bloc)."""
    conso = [{"ServiceDisplayName": "Microsoft 365 (Consumer)", "ServiceWorkloadName": "M365Consumer", "Id": None,
              "LastUpdatedTime": "2026-12-17T15:01:00.2673796+00:00", "Title": "", "Message": "", "Status": "Operational"},
             {"ServiceDisplayName": "Outlook.com", "ServiceWorkloadName": "OutlookConsumer", "Id": "EX1",
              "LastUpdatedTime": "2026-12-17T15:01:00+00:00", "Title": "Users can't sign in",
              "Message": "<div>We're <b>investigating</b>.</div>", "Status": "Investigating"}]
    azure = {"Id": None, "LastUpdatedTime": "2026-12-17T15:01:00.38+00:00", "Title": None,
             "Message": "No Azure issues detected at this time.", "Status": "Available"}
    c = _transport({"https://status.cloud.microsoft/api/posts/m365Consumer": conso,
                    "https://status.cloud.microsoft/api/posts/azure": azure,
                    "https://status.cloud.microsoft/api/posts/mac": {**azure, "Status": "Degraded", "Title": "Admin center down"}})
    lu = incidents.lire_page("https://status.cloud.microsoft/api/posts/m365Consumer", "microsoft", c)
    assert [(i["nom"], i["message"]) for i in lu["incidents"]] == [("Outlook.com : Users can't sign in", "We're investigating .")]
    ok = incidents.lire_page("https://status.cloud.microsoft/api/posts/azure", "microsoft", c)
    assert ok["incidents"] == [] and ok["global"]["indicateur"] == "none"
    mac = incidents.lire_page("https://status.cloud.microsoft/api/posts/mac", "microsoft", c)
    assert mac["incidents"][0]["nom"] == "Centre d'administration Microsoft 365 : Admin center down"


def test_pause_levee_quand_flaresolverr_arrive(monkeypatch):
    etat = {"incidents_dd_pause": f"{DEBUT.timestamp() + 3600}:direct"}
    monkeypatch.setattr(incidents.db, "etat_valeur", etat.get)
    monkeypatch.setattr(incidents.db, "etat_ecrire", etat.__setitem__)
    monkeypatch.setattr(incidents, "flaresolverr_pret", lambda: False)
    assert incidents._dd_en_pause(DEBUT.timestamp())
    monkeypatch.setattr(incidents, "flaresolverr_pret", lambda: True)   # profil activé : on réessaie tout de suite
    assert not incidents._dd_en_pause(DEBUT.timestamp()) and etat["incidents_dd_pause"] == "0"
    etat["incidents_dd_pause"] = f"{DEBUT.timestamp() + 3600}:flaresolverr"   # refus malgré lui : la pause tient
    assert incidents._dd_en_pause(DEBUT.timestamp())
    etat["incidents_dd_pause"] = str(DEBUT.timestamp() + 3600)            # ancienne forme (sans mode) = directe
    assert not incidents._dd_en_pause(DEBUT.timestamp())


def test_refus_par_flaresolverr_pause_d_une_heure(ecrit, monkeypatch):
    c = _transport({"https://www.githubstatus.com/api/v2/incidents.json": {"incidents": []}})
    _flaresolverr(monkeypatch, lambda d: (200, {"status": "error", "message": "Challenge not solved"}))
    incidents.relever(_inc(), c, maintenant=DEBUT)
    assert ecrit["_pause"] == f"{DEBUT.timestamp() + incidents.DD_PAUSE_FS}:flaresolverr"


def test_un_lien_par_site_de_statut():
    assert incidents.liens_pages([["https://status.cloud.microsoft/api/posts/m365Consumer", "microsoft"],
                                  ["https://status.cloud.microsoft/api/posts/mac", "microsoft"],
                                  ["https://azure.status.microsoft/en-us/status/feed/", "rss"]]) == [
        ["https://status.cloud.microsoft/", "status.cloud.microsoft"],
        ["https://azure.status.microsoft/", "azure.status.microsoft"]]


def test_essai_et_reessai_notes_pour_la_page(ecrit, monkeypatch):
    c = _transport({"https://www.githubstatus.com/api/v2/incidents.json": {"incidents": []}})
    _flaresolverr(monkeypatch, lambda d: (200, {"status": "ok", "solution": {"status": 403, "response": "Just a moment"}}))
    incidents.relever(_inc(), c, maintenant=DEBUT)
    sig = ecrit["signalements"]
    assert sig["bloque"] and sig["essai_le"] == DEBUT.isoformat()
    # L'heure du prochain essai vient de la pause en cours, commune à toutes les pannes : jamais une heure déjà passée
    monkeypatch.setattr(incidents.db, "etat_valeur", lambda k: ecrit["_pause"])
    prochain = incidents.prochain_essai_dd(ecrit, DEBUT + dt.timedelta(minutes=5))
    assert prochain == DEBUT + dt.timedelta(hours=1)
    assert incidents.prochain_essai_dd(ecrit, DEBUT + dt.timedelta(hours=2)) is None


def test_releve_de_tout_au_demarrage(monkeypatch):
    appels = []
    monkeypatch.setattr(incidents, "_demarre", False)
    monkeypatch.setattr(incidents.db, "incidents_relever_maintenant", lambda: appels.append("tout"))
    monkeypatch.setattr(incidents.db, "etat_ecrire", lambda cle, v: appels.append((cle, v)))
    monkeypatch.setattr(incidents.db, "incidents_a_relever", lambda: [])
    incidents.surveiller()
    incidents.surveiller()
    assert appels == ["tout", ("incidents_dd_pause", "0")]   # une pause d'avant la mise à jour ne bloque plus


def _page_recharts(valeurs, ticks=((292, 0), (224, 50), (156, 100), (88, 150), (20, 200))):
    """Page Downdetector actuelle (Recharts) : courbe en SVG, graduations sur l'axe vertical."""
    haut, bas = 20, 292
    pas = 810 / (len(valeurs) - 1)
    d = "".join(f"{'M' if k == 0 else 'L'}{49 + k * pas:.3f},{bas - v * (bas - haut) / 200:.3f}" for k, v in enumerate(valeurs))
    graduations = "".join(
        f'<g class="recharts-layer recharts-cartesian-axis-tick"><text orientation="left" width="60" height="272" '
        f'x="41" y="{y}" class="recharts-text recharts-cartesian-axis-tick-value" text-anchor="end">'
        f'<tspan x="41" dy="0.355em">{v}</tspan></text></g>' for y, v in ticks)
    return ('<html><head><meta name="generated" content="2026-12-17T16:00:30.854Z"></head><body>'
            '<div class="recharts-wrapper"><svg><g class="recharts-cartesian-grid"></g>'
            f'<path stroke-width="1" fill="url(#g)" class="recharts-curve recharts-area-area" d="{d}L859,292L49,292Z"></path>'
            f'<path fill="none" class="recharts-curve recharts-area-curve" stroke="var(--color-dd-yellow)" d="{d}"></path>'
            f'<g class="recharts-layer recharts-cartesian-axis recharts-yAxis yAxis">{graduations}</g>'
            '<g class="recharts-layer recharts-cartesian-axis recharts-xAxis xAxis"></g></svg></div></body></html>')


def test_courbe_recharts_lue_depuis_le_svg():
    valeurs = [4] * 60 + [180, 150, 90, 40] + [6] * 32
    lu = incidents.lire_downdetector(_page_recharts(valeurs))
    assert [y for _, y in lu["serie"]] == valeurs and lu["base"] == []
    assert lu["serie"][-1][0] == "2026-12-17T16:00:00+00:00"
    assert lu["serie"][0][0] == "2026-12-16T16:15:00+00:00"   # 96 quarts d'heure = 24 h
    t = incidents.tendance(lu)
    assert t["pic"] == 180 and t["etat"] == "retombe"


def test_courbe_recharts_sans_graduations_illisible():
    assert incidents.lire_downdetector(_page_recharts([1, 2, 3, 4, 5], ticks=())) is None


def test_courbe_lue_dans_les_donnees_next():
    """Page actuelle : points en JSON échappé dans le bloc de données Next.js (vu sur la VM le 17/12)."""
    pt = ('{\\"__typename\\":\\"ChartDataPointType\\",\\"timestampUtc\\":\\"2026-12-17T{h}:{m}:18+00:00\\",'
          '\\"reportsValue\\":{n},\\"baselineValue\\":{b}}}')
    valeurs = [(f"{8 + k // 4:02d}", f"{k % 4 * 15:02d}", v) for k, v in enumerate([4, 5, 3, 6, 220, 180, 60, 9])]
    points = ",".join(pt.replace("{h}", h).replace("{m}", m).replace("{n}", str(v)).replace("{b}", "4").replace("}}", "}")
                      for h, m, v in valeurs)
    indic = ('{\\"__typename\\":\\"LastIndicatorType\\",\\"localizedName\\":\\"Connexion\\",\\"count\\":65,'
             '\\"percentage\\":64.35643564356435,\\"id\\":31},{\\"__typename\\":\\"LastIndicatorType\\",'
             '\\"localizedName\\":\\"Messagerie \\u00e9lectronique\\",\\"count\\":20,\\"percentage\\":19.8,\\"id\\":2}')
    page = (f'<script>self.__next_f.push([1,"9f:{{\\"dataPoints\\":[{points}],\\"lastIndicators\\":[{indic}]}}"])</script>'
            '<div class="recharts-responsive-container"></div>')
    lu = incidents.lire_downdetector(page)
    assert [y for _, y in lu["serie"]] == [4, 5, 3, 6, 220, 180, 60, 9]
    assert lu["base"][0][1] == 4 and lu["serie"][0][0] == "2026-12-17T08:00:18+00:00"
    assert lu["problemes"] == [{"nom": "Connexion", "part": 64}, {"nom": "Messagerie électronique", "part": 20}]
    assert incidents.tendance(lu)["pic"] == 220


def test_analyse_de_la_courbe_en_une_phrase():
    serie = [[(DEBUT + dt.timedelta(minutes=15 * k)).isoformat(), v]
             for k, v in enumerate([4, 5, 4, 300, 1240, 900, 200, 6, 5, 4])]
    base = [[x, 4] for x, _ in serie]
    inc = _inc(signalements={"serie": serie, "base": base, "problemes": [{"nom": "Connexion", "part": 63},
                                                                          {"nom": "Application", "part": 26}]},
               officiel={"etat": "ok"})
    a = incidents.analyse(inc)
    assert a.startswith("Pic de 1\u202f240 signalements le 17/12 à ") and "310× la normale" in a
    assert "vague de 1 h revenue à la normale depuis" in a
    assert "surtout connexion (63 %), application (26 %)" in a and a.endswith("rien sur la page officielle")
    calme = _inc(signalements={"serie": [[x, 4] for x, _ in serie], "base": base}, officiel=None)
    assert incidents.analyse(calme).startswith("Signalements normaux à la dernière lecture (le 17/12 à ")
    assert incidents.analyse(_inc()) == ""
    ind = incidents.indicateur(inc, DEBUT + dt.timedelta(hours=3))
    assert ind["texte"] == "4 signalements · normal" and ind["niveau"] == "normal" and "pic de 1\u202f240" in ind["titre"]
    assert incidents.indicateur(_inc()) is None
    assert incidents.indicateur(inc, DEBUT + dt.timedelta(hours=14)) is None   # lue la veille : pas de chiffre périmé


def test_vraie_panne_meme_avec_une_date():
    assert incidents.est_une_panne(_a("Panne d'Outlook : la messagerie ne fonctionne plus à partir de 9 h", "panne-outlook"))


def test_changement_annonce_deja_suivi_clos(ecrit, monkeypatch):
    monkeypatch.setattr(incidents.db, "incident_remplacer", lambda ancien, nouveau: ecrit.update(_remplace=(ancien, nouveau)))
    monkeypatch.setattr(incidents, "_articles", lambda inc: [
        {**_a("Fin de Basic Auth Exchange", "fin-basic-auth-exchange",
              "Exchange Online coupera l'authentification Basic en janvier 2027 : prévoir une alternative."),
         "lien": "https://4sysops.com/x"}])
    incidents.relever(_inc(service="microsoft-365", nom="Microsoft 365"), _transport({}), maintenant=DEBUT)
    assert ecrit["statut"] == "clos" and ecrit["fin_raison"] == "pas une panne"
    assert ecrit["_remplace"] == (7, None)   # ses articles perdent leur pastille


def test_verification_du_catalogue(monkeypatch):
    monkeypatch.setattr(incidents, "lire_page", lambda url, genre, c: {"incidents": [], "global": {"indicateur": "none"}})
    monkeypatch.setattr(incidents, "releve_downdetector", lambda slug, c: {"serie": [["x", 3]] * 96})
    (l,) = incidents.verifier_catalogue(["cloudflare"])
    assert l["pages"] == ["✓ www.cloudflarestatus.com (0 incident(s), global none)"]
    assert l["dd"] == "✓ cloudflare (96 points, dernier 3)"


# --- Services publics coupés exprès après les cyberattaques (retour d'Anto, 31/12 : « beaucoup de soucis encore ») -----

@pytest.fixture
def mots(monkeypatch):
    """Mots que les articles récents écrivent aussi en minuscules : pas des noms propres."""
    courants = {"cyberattaques", "vague", "coupures", "alerte", "sites", "permis", "impôts", "piratage"}
    monkeypatch.setattr(incidents, "_COURANTS", {})
    monkeypatch.setattr(incidents.db, "mot_courant", lambda m: m in courants)


@pytest.mark.parametrize("titre, evenement, pourquoi, attendu", [
    ("Cyberattaques : le site des impôts suspendu à titre préventif jusqu'au lundi 4 janvier",
     "cyberattaques-coupures-services-publics", "Les services de la DGFiP coupés par précaution.", "impots"),
    ("Le fisc ferme le site des impôts jusqu'au 4 janvier par crainte d'une cyberattaque", "fermeture-impots-gouv", "", "impots"),
    ("Impots, PayFiP, Ensap… la DGFiP coupe plusieurs services en ligne", "dgfip-coupure-services",
     "Impots.gouv, PayFiP et Ensap inaccessibles jusqu'au 4 janvier.", "impots"),
    ("ANTS : une nouvelle cyberattaque confirmée, les demandes de permis de conduire suspendues", "cyberattaque-france-titres",
     "", "france-titres"),
    ("Le site de traitement des permis de conduire suspendu par prévention après une suspicion de cyberattaque",
     "france-titres-cyberattaque", "", "france-titres"),
    # « - Orange » est le site qui publie, pas le service en panne
    ("Cyberattaque : après le site de l'Assemblée nationale, Parcoursup à son tour victime d'un piratage : Actualités - Orange",
     "piratage-parcoursup", "Parcoursup toujours indisponible.", "parcoursup"),
    ("DossierFacile suspendu jusqu'au 7 janvier après une attaque", "dossierfacile-suspension",
     "Le service DossierFacile est suspendu.", "dossierfacile"),
])
def test_service_coupe_expres(mots, titre, evenement, pourquoi, attendu):
    assert incidents.service_de(_a(titre, evenement, pourquoi))[0] == attendu


@pytest.mark.parametrize("titre, evenement, pourquoi", [
    ("Cyberattaques : Lecornu annonce des coupures préventives de services de l'État", "cyberattaques-lecornu-coupures", ""),
    ("Vague de cyberattaques : plusieurs académies suspendent leurs services numériques", "academies-suspension", ""),
    ("Netflix ferme son service de jeux mobiles", "netflix-fin-jeux", ""),                        # pour de bon
    ("La police ferme BreachForums, site de vente de données volées", "breachforums-fermeture", "Site hors ligne après une saisie."),
    ("Microsoft suspend temporairement le déploiement de KB5031 après des bugs", "microsoft-kb5031", ""),
    ("Fuite chez Free : le pirate met en vente 19 millions de comptes", "fuite-free", "Free a coupé l'accès au serveur."),
    ("Faille Cisco : le portail VPN bloqué par les attaquants", "cisco-asa-faille", ""),
    ("Le service client de Free fermé jusqu'au 2 janvier", "free-service-client", ""),
])
def test_ni_panne_ni_service_coupe(mots, titre, evenement, pourquoi):
    assert incidents.service_de(_a(titre, evenement, pourquoi)) is None


def test_mot_du_titre_pas_un_service_si_la_base_ne_repond_pas(monkeypatch):
    monkeypatch.setattr(incidents, "_COURANTS", {})
    monkeypatch.setattr(incidents.db, "mot_courant", lambda m: 1 / 0)
    assert incidents.service_de(_a("Intempéries : panne géante", "panne-intemperies")) is None


JOUR = dt.datetime(2026, 12, 31, 11, 32, tzinfo=UTC)
COUPE = {**_a("Cyberattaques : le site des impôts suspendu à titre préventif jusqu'au lundi 4 janvier", "coupure-impots"),
         "cle": "i1", "lien": "https://ex.fr/i1", "extrait": "", "publie_le": JOUR}


@pytest.mark.parametrize("texte, attendu", [
    ("Le site des impôts suspendu jusqu'au lundi 4 janvier", dt.date(2027, 1, 4)),
    ("Le site des impôts est coupé par précaution jusqu'au matin du lundi 4 janvier 2027", dt.date(2027, 1, 4)),
    ("Site hors ligne après un piratage ; il devrait le rester jusqu'au début de la semaine du 4 janvier", dt.date(2027, 1, 4)),
    ("Site fermé par précaution. Il rouvre le 1er février", dt.date(2027, 2, 1)),
    ("Site suspendu par précaution, un mois offert jusqu'au 31 juillet", None),      # trop loin pour une coupure
    ("Le site des impôts suspendu par précaution depuis le 30 décembre", None),
    ("Outlook en panne jusqu'au 4 janvier", None),                                   # une panne n'a pas de date de fin
])
def test_retour_annonce(texte, attendu):
    assert incidents.retour_annonce([{**_a(texte), "publie_le": JOUR}]) == attendu


def _impots(**k):
    return _inc(service="impots", nom="Impôts", debut=JOUR, dernier_article=JOUR, **k)


def test_coupure_annoncee_gardee_jusqu_a_sa_date(ecrit, monkeypatch):
    """Coupé jusqu'au 4 janvier : ni le silence de la presse, ni une page d'accueil qui répond ne la font clore avant."""
    monkeypatch.setattr(incidents, "_articles", lambda inc: [COUPE])
    c = _transport({"https://www.impots.gouv.fr/": "<html><body>" + "Bienvenue sur impots.gouv.fr. " * 20 + "</body></html>"})
    inc = _impots()
    inc = {**inc, **incidents.relever(inc, c, maintenant=JOUR)}
    assert inc["statut"] == "en_cours" and inc["fin_prevue"] == dt.date(2027, 1, 4)
    assert [j["texte"] for j in inc["journal"]][0] == "Retour annoncé le 4\u00a0janvier"
    for heures in (20, 60, 90, 104):   # 104 h : le 4 janvier à 20 h 30, à Paris
        inc = {**inc, **incidents.relever(inc, c, maintenant=JOUR + dt.timedelta(hours=heures))}
        assert inc["statut"] == "en_cours", heures
    inc = {**inc, **incidents.relever(inc, c, maintenant=JOUR + dt.timedelta(hours=109))}   # le 5
    assert inc["statut"] == "clos" and inc["fin_raison"] == "retour annoncé le 4\u00a0janvier, rien de neuf depuis"


def test_site_ferme_puis_rouvert(ecrit, monkeypatch):
    monkeypatch.setattr(incidents, "_articles", lambda inc: [COUPE])
    ferme = _transport({"https://www.impots.gouv.fr/": "<html><head><title>Maintenance</title></head><body><h1>Oups</h1><p>"
                        "Le site impots.gouv.fr est actuellement en maintenance. Merci de revenir plus tard.</p></body></html>"})
    inc = _impots()
    inc = {**inc, **incidents.relever(inc, ferme, maintenant=JOUR)}
    assert incidents.texte_officiel(inc["officiel"]).endswith("« Oups Le site impots.gouv.fr est actuellement en maintenance. »")
    monkeypatch.setattr(incidents, "_aujourdhui", lambda m: dt.date(2026, 12, 31))
    assert incidents.resume(inc)["texte"] == "En cours : retour annoncé le 4\u00a0janvier" and incidents.resume(inc)["bref"] == "retour le 4\u00a0janvier"
    ouvert = _transport({"https://www.impots.gouv.fr/": "<html><body>" + "Bienvenue sur impots.gouv.fr. " * 20 + "</body></html>"})
    inc = {**inc, **incidents.relever(inc, ouvert, maintenant=JOUR + dt.timedelta(days=3))}
    assert inc["statut"] == "retabli" and inc["fin_raison"] == "le site répond de nouveau"
    inc = {**inc, **incidents.relever(inc, ouvert, maintenant=JOUR + dt.timedelta(days=3, hours=2))}
    assert inc["statut"] == "clos"


def test_site_officiel_lu():
    def lire(page):
        return incidents.lire_site("https://ex.fr/", _transport({"https://ex.fr/": page}))["global"]
    assert lire("<p>Le site d'information est momentanément indisponible. Merci.</p>")["texte"] \
        == "Le site d'information est momentanément indisponible."
    long = "Une actualité parmi d'autres sur le site. " * 90
    assert lire(f"<p>{long} Le service paiement sera en maintenance dimanche.</p>")["indicateur"] == "none"
    assert lire("<p>Vérification en cours. Activez JavaScript et les cookies pour continuer sur ce site, merci de patienter.</p>") is None
    assert lire("<p>Court</p>") is None


def test_presse_dit_que_c_est_revenu(ecrit, monkeypatch):
    revenu = {**_a("Impots.gouv : le site des impôts de nouveau accessible", "retour-impots"), "cle": "i2", "extrait": "",
              "publie_le": JOUR + dt.timedelta(days=2)}
    monkeypatch.setattr(incidents, "_articles", lambda inc: [COUPE, revenu])
    incidents.relever(_impots(), _transport({}), maintenant=JOUR + dt.timedelta(days=2))
    assert ecrit["statut"] == "retabli" and ecrit["fin_raison"] == "selon la presse"
    assert not incidents._dit_revenu(_a("Impots.gouv sera rétabli lundi"))
    assert not incidents._dit_revenu(_a("Services en partie rétablis"))


def test_un_article_sur_une_coupure_ne_fige_pas_une_vraie_panne(ecrit, monkeypatch):
    """Panne ordinaire dont un article sur trois parle de service coupé par précaution : la courbe retombée la rétablit."""
    pannes = [{**_a("GitHub en panne", "panne-github"), "cle": f"g{k}", "extrait": "", "publie_le": DEBUT} for k in range(2)]
    pannes.append({**_a("GitHub coupe temporairement un service après la panne", "panne-github"), "cle": "g9", "extrait": "",
                   "publie_le": DEBUT})
    monkeypatch.setattr(incidents, "_articles", lambda inc: pannes)
    page, _ = _page_dd([4] * 8 + [900, 1200, 700] + [5] * 5, debut=DEBUT - dt.timedelta(hours=2))
    c = _transport({"https://downdetector.fr/statut/github/": page})
    incidents.relever(_inc(), c, maintenant=DEBUT + dt.timedelta(hours=2))
    assert ecrit["statut"] == "retabli"


def test_page_downdetector_sans_courbe_ne_bloque_pas_les_autres(ecrit, monkeypatch):
    """FlareSolverr répond toujours 200 : la page « introuvable » d'un service passait pour un refus, et toutes les autres
    pannes étaient mises en pause avec elle."""
    demandes = []

    def fs(d):
        demandes.append(d["url"])
        return 200, {"status": "ok", "solution": {"status": 200, "response": "<title>Page introuvable</title>"
                                                  "<script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script>"}}
    _flaresolverr(monkeypatch, fs)
    inc = _inc(service="parcours", nom="Parcours", pages_le=DEBUT)
    inc = {**inc, **incidents.relever(inc, _transport({}), maintenant=DEBUT)}
    assert "_pause" not in ecrit and not inc["signalements"].get("bloque")
    inc = {**inc, **incidents.relever(inc, _transport({}), maintenant=DEBUT + dt.timedelta(minutes=30))}
    assert len(demandes) == 1   # revue dans 6 h, pas à chaque passage
    incidents.relever(inc, _transport({}), maintenant=DEBUT + dt.timedelta(hours=7))
    assert len(demandes) == 2


def test_courbe_lue_meme_avec_un_script_cloudflare(monkeypatch):
    page, _ = _page_dd([4] * 8)
    page += "<script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script>"
    assert len(incidents._courbe_dd("https://downdetector.fr/statut/x/", 200, page)["serie"]) == 8
    for refus in ("<title>Just a moment...</title>", "<script>window._cf_chl_opt={}</script>"):
        with pytest.raises(incidents.Bloque):
            incidents._courbe_dd("https://downdetector.fr/statut/x/", 200, refus)


def test_page_incident_explique_et_ne_se_repete_pas(client, monkeypatch):  # noqa: F811
    inc = {**_inc_page(), "officiel": None, "downdetector": "parcoursup", "statut": "en_cours", "clos_le": None,
           "retabli_le": None, "fin_raison": None,
           "signalements": {"bloque": True, "essai_le": DEBUT.isoformat()}}
    monkeypatch.setattr(db, "incident", lambda i: inc)
    monkeypatch.setattr(db, "incident_suivi_par", lambda i, c: False)
    monkeypatch.setattr(incidents, "prochain_essai_dd", lambda inc: None)
    monkeypatch.setattr(db, "articles_des_cles", lambda cles: [
        {"id": 3, "cle": "a", "titre": "x", "titre_ia": "Parcoursup : site piraté", "pourquoi": "Le site est hors ligne : retour le 4.",
         "lu": False, "source": "Ex", "publie_le": DEBUT}])
    t = client.get("/actualites/incident/7").text
    assert t.count("depuis") == 1 and "FlareSolverr" not in t
    assert "Le site est hors ligne\u00a0: retour le 4." in t and "Parcoursup\u00a0: site piraté" in t
    assert "Nouvel essai dans quelques minutes." in t
    monkeypatch.setattr(db, "incident", lambda i: {**inc, "remplace_par": 12})
    r = client.get("/actualites/incident/7", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/actualites/incident/12"
