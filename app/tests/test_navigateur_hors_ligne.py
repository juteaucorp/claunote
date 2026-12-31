"""Claunote sans réseau, dans un vrai navigateur (Chromium) avec le vrai service worker (static/sw.js) :

    site de test ──► sw.js garde les pages ──► réseau coupé (set_offline) ──► ce que la personne voit vraiment

Mêmes fausses données et même site que test_navigateur.py ; sauté si Chromium n'est pas installé.
"""
import datetime as dt

import pytest

from claunote import db, hors_ligne, main
from tests.test_navigateur import IPHONE, _attendre, _connecter, anonyme, navigateur, site  # noqa: F401  (fixtures)
from tests.test_site import CARTE

FICHE = {"id": 9, "genre": "fiche", "statut": "pret", "sujet": "DNS", "contenu": "# DNS\n\nLe résolveur interroge la racine.",
         "reperes": {}, "sources_web": [], "doc_ids": [], "campagne_id": None, "cree_le": dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc),
         "public": False, "compte_id": 1, "campagne_titre": None, "retouches": [], "retouche": None, "archive_le": None,
         "date_eval": None, "niveau": None, "matiere": None, "fait_le": None, "score": None, "consigne": "", "strict": False,
         "note_ids": [], "notes_exclues": [], "validation": None}
PAQUET = {"id": 8, "genre": "cartes", "sujet": "VLAN", "statut": "pret"}


@pytest.fixture
def telephone(site, navigateur, monkeypatch):  # noqa: F811
    """iPhone connecté, une fiche et trois flashcards gardées sur l'appareil."""
    monkeypatch.setattr(db, "revisions_hors_ligne", lambda: [{"id": 9, "genre": "fiche", "sujet": "DNS", "v": "b2"}])
    monkeypatch.setattr(db, "campagnes_hors_ligne", lambda: [])
    monkeypatch.setattr(db, "notes_hors_ligne", lambda: [])
    monkeypatch.setattr(db, "cartes_hors_ligne", lambda: [{**CARTE, "id": i, "recto": f"Question {i}", "prochaine": dt.date(2026, 1, 1)}
                                                          for i in (31, 32, 33)])
    monkeypatch.setattr(db, "nouvelles_vues_aujourdhui", lambda: 0)
    monkeypatch.setattr(db, "prochaine_carte", lambda paquet=None, nouvelles_max=None: CARTE)
    monkeypatch.setattr(db, "revision", lambda i: {9: FICHE, 8: PAQUET}.get(i))
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.evaluate("navigator.serviceWorker.ready.then(() => 1)")
    page.goto(site + "/reglages")   # chargée après l'activation : contrôlée à coup sûr (la première page peut la manquer de peu)
    _attendre(page, "!!navigator.serviceWorker.controller")
    _attendre_paquet(page)
    yield page, contexte
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def _gardees(page):
    return page.evaluate("""async () => (await (await caches.open('claunote-pages')).keys())
                              .map((r) => new URL(r.url).pathname).filter((c) => !c.startsWith('/__'))""")


def _synchroniser(page):
    """Téléchargement complet tout de suite (sinon : au plus une fois par demi-heure), attendu jusqu'à sa fin."""
    _attendre(page, "!!window.HorsLigne")
    page.evaluate("""async () => { await caches.open('claunote-pages').then((c) => c.delete('/__claunote/manifeste'));
                                   await HorsLigne.telecharger(true); }""")
    _attendre_paquet(page)


def _attendre_paquet(page):
    _attendre(page, """async () => { const c = await caches.open('claunote-pages');
        const m = await c.match('/__claunote/manifeste'); return !!m && (await m.json()).pages.some((p) => p.url === '/revision/9'); }""")


def _sans_reseau(contexte, url):
    """Texte de la page ouverte réseau coupé. Onglet neuf à chaque fois : Chromium simule un « online » en quittant une
    page gardée, qui se rechargerait par-dessus la suivante."""
    contexte.set_offline(True)
    onglet = contexte.new_page()
    onglet.goto(url)
    onglet.wait_for_load_state("networkidle")
    texte = onglet.inner_text("main")
    onglet.close()
    return texte


def test_fiche_lisible_sans_reseau_mais_pas_les_reglages(telephone, site):  # noqa: F811
    page, contexte = telephone
    page.goto(site + "/reglages")
    gardees = _gardees(page)
    assert {"/revision/9", "/cartes/hors-ligne", "/cartes/hors-ligne.json"} <= set(gardees)
    assert "/reglages" not in gardees and all(hors_ligne.gardable(c) or c == "/cartes/hors-ligne.json" for c in gardees)
    texte = _sans_reseau(contexte, site + "/revision/9")
    assert "Le résolveur interroge la racine." in texte and "Hors ligne · version de" in texte
    # Page jamais gardée : « Pas de connexion » et la liste de ce qui se lit quand même
    texte = _sans_reseau(contexte, site + "/reglages")
    assert "Pas de connexion" in texte and "DNS" in texte and "Réviser les flashcards (3)" in texte


def test_session_finie_efface_l_appareil(telephone, site):  # noqa: F811
    """« Déconnecter partout » ou session expirée : l'appli se rouvre sur la connexion, plus rien n'est lisible ensuite."""
    page, contexte = telephone
    contexte.clear_cookies()
    page.goto(site + "/reviser")
    assert "/connexion" in page.url
    _attendre(page, "async () => !(await caches.has('claunote-pages'))")
    texte = _sans_reseau(contexte, site + "/revision/9")
    assert "résolveur" not in texte and "Pas de connexion" in texte and "DNS" not in texte


def test_page_de_connexion_ouverte_connecte_n_efface_rien(telephone, site):  # noqa: F811
    page, contexte = telephone
    page.goto(site + "/connexion")
    page.wait_for_timeout(500)
    assert "/revision/9" in _gardees(page)


def test_deconnexion_efface_l_appareil(telephone, site):  # noqa: F811
    page, contexte = telephone
    with page.expect_navigation():
        page.evaluate("""() => { const f = document.createElement('form'); f.method = 'post'; f.action = '/deconnexion';
                                 document.body.append(f); f.submit(); }""")
    _attendre(page, "async () => !(await caches.has('claunote-pages'))")
    assert "résolveur" not in _sans_reseau(contexte, site + "/revision/9")


def test_autre_compte_efface_l_appareil(telephone, site, monkeypatch):  # noqa: F811
    page, contexte = telephone
    monkeypatch.setattr(hors_ligne, "empreinte_compte", lambda secret, compte_id: "x" * 20)
    page.goto(site + "/agenda")
    _attendre(page, """async () => !(await (await caches.open('claunote-pages')).match('/revision/9'))""")


def test_apres_une_mise_a_jour_les_pages_gardees_ont_leurs_scripts(telephone, site, monkeypatch):  # noqa: F811
    """Nouvelle version des scripts : l'ancienne quitte l'appareil, mais la fiche gardée avant la demande encore."""
    page, contexte = telephone
    for nom in ("hors_ligne.js", "animations.js"):
        monkeypatch.setitem(main._VERSIONS_STATIQUES, nom, "nouvelle")
    page.goto(site + "/reglages")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("async () => !!(await caches.match('/static/hors_ligne.js?v=nouvelle'))")
    contexte.new_cdp_session(page).send("Network.clearBrowserCache")   # le navigateur peut oublier l'ancien fichier
    ancienne = page.evaluate("async () => (await (await caches.match('/revision/9')).text()).match(/hors_ligne\\.js\\?v=\\w+/)[0]")
    assert "nouvelle" not in ancienne
    texte = _sans_reseau(contexte, site + "/revision/9")
    assert "Hors ligne · version de" in texte
    texte = _sans_reseau(contexte, site + "/page-inconnue")
    assert "Pas de connexion" in texte and "DNS" in texte
    # Et la page « Pas de connexion » elle-même suit la mise à jour à la synchronisation suivante
    contexte.set_offline(False)
    page.goto(site + "/reglages")
    _synchroniser(page)
    assert "hors_ligne.js?v=nouvelle" in page.evaluate("async () => (await caches.match('/hors-ligne')).text()")


def test_page_demandee_au_toucher_puis_action(telephone, site, monkeypatch):  # noqa: F811
    """Onglet touché sans l'ouvrir, puis une action : l'onglet ouvert ensuite montre l'état d'après l'action."""
    page, contexte = telephone
    page.goto(site + "/reglages")
    page.evaluate("(u) => navigator.serviceWorker.controller.postMessage({ precharger: u })", site + "/bibliotheque")
    page.wait_for_timeout(600)
    monkeypatch.setattr(db, "nb_a_verifier", lambda: 7)
    page.evaluate("fetch('/scan', { method: 'POST' }).then(() => 1)")
    page.goto(site + "/bibliotheque")
    assert "7 documents à vérifier" in page.inner_text("main")


def test_flashcard_repondue_sans_reseau_puis_envoyee(telephone, site, monkeypatch):  # noqa: F811
    """Réseau coupé en pleine séance : la suite se fait hors ligne, les réponses partent au retour du réseau."""
    page, contexte = telephone
    recues = []
    monkeypatch.setattr(hors_ligne, "synchroniser", lambda revues: recues.extend(revues) or {"appliquees": len(revues), "ignorees": 0})
    page.goto(site + "/cartes/session?paquet=8")
    page.wait_for_load_state("networkidle")
    contexte.set_offline(True)
    page.evaluate("document.getElementById('reponse').open = true")
    with page.expect_navigation(url="**/cartes/hors-ligne*"):
        page.click(".notes-carte .n4")
    page.wait_for_selector("#hl-session:not([hidden])")
    assert page.inner_text("#hl-recto") != "Question 31"          # celle qu'on vient de noter ne revient pas
    page.evaluate("document.getElementById('reponse').open = true")
    page.click(".notes-carte [data-note='0']")
    assert "2 réponses gardées" in page.inner_text("#hl-etat")
    contexte.set_offline(False)
    page.wait_for_timeout(1500)   # au retour du réseau, la page se recharge toute seule
    page.goto(site + "/reglages")
    _attendre(page, "!!window.HorsLigne && HorsLigne.attente().length === 0")
    assert [(r["carte"], r["note"]) for r in recues] == [(31, 4), (32, 0)]


def test_carte_en_attente_d_envoi_ne_revient_pas(telephone, site):  # noqa: F811
    """Réseau juste revenu : la liste des cartes arrive neuve du serveur, qui n'a pas encore reçu la réponse gardée."""
    page, contexte = telephone
    contexte.route("**/cartes/synchro", lambda r: r.abort())
    page.evaluate("HorsLigne.ajouter(31, 4)")
    page.goto(site + "/cartes/hors-ligne?paquet=8")
    page.wait_for_selector("#hl-session:not([hidden])")
    assert "2 cartes à revoir" in page.inner_text("#hl-reste") and page.inner_text("#hl-recto") == "Question 32"


def test_deux_onglets_ne_perdent_aucune_reponse(telephone, site):  # noqa: F811
    """Chaque onglet réécrivait la liste avec sa propre copie : la réponse donnée dans l'autre disparaissait."""
    page, contexte = telephone
    contexte.route("**/cartes/synchro", lambda r: r.abort())
    a, b = contexte.new_page(), contexte.new_page()
    for onglet in (a, b):
        onglet.goto(site + "/reglages")
        _attendre(onglet, "!!window.HorsLigne")
        onglet.evaluate("HorsLigne.pret")
    for onglet, carte in ((a, 101), (b, 102), (a, 103)):
        onglet.evaluate("(i) => HorsLigne.ajouter(i, 4)", carte)
    a.wait_for_timeout(300)
    lire = "HorsLigne.pret.then(() => HorsLigne.attente().map((r) => r.carte))"
    assert a.evaluate(lire) == [101, 102, 103]
    # localStorage vidé par iOS : la copie d'IndexedDB est complète aussi
    a.evaluate("localStorage.clear()")
    b.close()
    a.reload()
    _attendre(a, "!!window.HorsLigne")
    assert a.evaluate(lire) == [101, 102, 103]


def test_onglet_de_scolarite_sans_reseau(telephone, site):  # noqa: F811
    """La notification ouvre /agenda?vue=… : sans réseau, la page Scolarité gardée répond, sur l'onglet demandé."""
    page, contexte = telephone
    page.goto(site + "/agenda")
    page.wait_for_load_state("networkidle")
    texte = _sans_reseau(contexte, site + "/agenda?vue=documents")
    assert "Pas de connexion" not in texte and "Scolarité" in texte and "Hors ligne · version de" in texte


def test_cours_deja_ouvert_lisible_sans_reseau_quelle_que_soit_la_vue(telephone, site):  # noqa: F811
    """Un cours gardé depuis « Original » (ou par « Corriger ») se relit par son adresse simple, et l'inverse."""
    page, contexte = telephone
    assert page.goto(site + "/doc/1?vue=original").status == 200
    page.wait_for_load_state("networkidle")
    for adresse in ("/doc/1", "/doc/1?vue=original", "/doc/1?reglages=1"):
        texte = _sans_reseau(contexte, site + adresse)
        assert "Pas de connexion" not in texte and "Hors ligne · version de" in texte, (adresse, texte[:300])


def _style_garde(page):
    return page.evaluate("""async () => (await (await caches.open('claunote-v13')).keys())
                              .map((r) => r.url).filter((u) => u.includes('/static/style-')).map((u) => u.split('v=')[1])""")


def test_style_apres_une_mise_a_jour_puis_un_retour_arriere(telephone, monkeypatch):
    """Une page restée ouverte pendant la mise à jour redemande son ancien style et reçoit le nouveau : gardé à cette
    adresse, il serait revenu, pour de bon, après un retour arrière. Et une fiche téléchargée avant la mise à jour garde
    un style sans réseau."""
    page, contexte = telephone
    _synchroniser(page)
    texte, avant = main._style("claunote")
    assert _style_garde(page) == [avant]
    monkeypatch.setitem(main._STYLES, "claunote", (texte + "\n/* neuf */ :root { --neuf: 1; }", "neuf000000"))
    page.goto(page.url)   # la nouvelle version remplace l'ancienne sur l'appareil
    _attendre(page, "getComputedStyle(document.documentElement).getPropertyValue('--neuf').trim() === '1'")
    _attendre(page, """async () => (await (await caches.open('claunote-v13')).keys())
        .filter((r) => r.url.includes('/static/style-')).every((r) => r.url.endsWith('neuf000000'))""")
    contexte.set_offline(True)
    page.goto(page.url.split("/reglages")[0] + "/revision/9")   # gardée avant la mise à jour, avec l'ancienne adresse
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()")
    contexte.set_offline(False)
    page.wait_for_timeout(1000)   # la page se recharge d'elle-même au retour du réseau
    page.goto(page.url.split("/revision")[0] + "/reglages")
    contexte.new_cdp_session(page).send("Network.clearBrowserCache")   # sinon le navigateur ressort le vrai fichier d'avant
    page.evaluate(f"fetch('/static/style-claunote.css?v={avant}').then((r) => r.text())")
    page.wait_for_timeout(300)
    assert _style_garde(page) == ["neuf000000"]
    monkeypatch.setitem(main._STYLES, "claunote", (texte, avant))
    page.reload()
    assert not page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--neuf').trim()")


def test_premiere_visite_puis_sans_reseau_page_mise_en_forme(site, navigateur):  # noqa: F811
    """La toute première page est chargée avant le service worker : son style doit quand même être sur l'appareil, pour
    chaque thème."""
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    # Actif, sans exiger qu'il contrôle déjà cette page-ci : chargée pendant son activation, elle peut le manquer de peu
    page.evaluate("navigator.serviceWorker.ready.then(() => 1)")
    for chemin in ("/notes", "/actualites", "/n-existe-pas-hors-ligne"):
        if "existe" not in chemin:
            page.goto(site + chemin)
            _attendre(page, f"""async () => !!(await (await caches.open('claunote-pages')).match('{chemin}'))""")
            _attendre(page, """async () => (await (await caches.open('claunote-v13')).keys()).some((r) => r.url.includes('/static/style-'))""")
        contexte.set_offline(True)
        page.goto(site + chemin)
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()"), chemin
        page.goto("about:blank")   # la page hors ligne se recharge au retour du réseau : elle couperait la visite suivante
        contexte.set_offline(False)
    contexte.close()
