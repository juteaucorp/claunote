"""Actualités sur une vraie base PostgreSQL (lancé seulement si CLAUNOTE_TEST_DB est défini) : alertes, et un fil
par compte (sources, sujets, articles, réglages, notifications)."""
import datetime as dt
import json

import httpx

from claunote import actualites, agent, comptes, db, notifications
from tests.test_base_comptes import URL, base, pytestmark  # noqa: F401  (même base jetable)


def _article(c, flux_id, cle, titre, annonce, alerte, heures):
    return c.execute(
        "INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, sujets, tri, annonce, alerte, score) "
        "VALUES (%s, %s, '', %s, '', now() - make_interval(hours => %s), '{1}', 'ia', %s, %s, 0.9) RETURNING id",
        (flux_id, cle, titre, heures, annonce, alerte)).fetchone()["id"]


def test_alerte_deja_decidee_reste_candidate_jusqu_a_sa_notification(base):
    flux_id = db.flux_ajouter("https://news.google.com/rss/search?q=cisco", "Google Actualités : Réseaux", "google")
    with db.connect() as c:
        cisco = _article(c, flux_id, "a1", "Cisco Expressway CVE-2026-76466", True, True, 2)
        _article(c, flux_id, "a2", "Article déjà décidé", True, False, 2)
        _article(c, flux_id, "a3", "Vieille alerte", True, True, 72)
        neuf = _article(c, flux_id, "a4", "Neuf", False, False, 1)
    assert sorted(a["id"] for a in db.articles_a_annoncer()) == [cisco, neuf]
    assert not db.alerte_deja_envoyee(["actu-alerte:cve-2026-76466"], ["CVE-2026-76466"])
    # Envoyée autrefois sous l'étiquette de l'IA : la CVE citée suffit à la reconnaître
    db.notifier("actu-alerte:cisco-expressway", "🚨 Cisco : faille CVE-2026-76466", "Patcher")
    assert db.alerte_deja_envoyee(["actu-alerte:cve-2026-76466"], ["CVE-2026-76466"])
    assert not db.alerte_deja_envoyee(["actu-alerte:cve-2026-99999"], ["CVE-2026-99999"])
    assert db.alerte_deja_envoyee(["actu-alerte:cisco-expressway"], [])


def test_notifications_par_prefixe_par_compte_avec_les_silencieuses(base):
    db.notifier("actu-alerte:fuite-free", "🚨 Fuite chez Free", "x")
    db.notifier("actu-alerte:free-cyberattaque", "🚨 Free confirme", "y", statut="ignore")
    db.notifier("edt:a", "Cours annulé : Maths")
    assert db.notifications_par_prefixe("actu-alerte:", compte_id=999) == []   # celles d'un autre compte : non
    vues = db.notifications_par_prefixe("actu-alerte:")
    assert [(n["cle"], n["statut"]) for n in vues] == [("actu-alerte:fuite-free", "attente"),
                                                     ("actu-alerte:free-cyberattaque", "ignore")]


def test_histoire_tres_reprise_passe_en_alerte_et_sonne(base):
    """L'essentiel juge urgente une fuite reprise par 3+ sites : ses articles deviennent des alertes, déjà
    décidés ou non, et repassent dans articles_a_annoncer."""
    flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    with db.connect() as c:
        bred = _article(c, flux_id, "b1", "BRED confirme une fuite", True, False, 3)
        autre = _article(c, flux_id, "b2", "Autre", True, False, 3)
    assert db.articles_a_annoncer() == []
    db.articles_alerter([bred])
    assert [a["id"] for a in db.articles_a_annoncer()] == [bred]
    with db.connect() as c:
        assert not c.execute("SELECT alerte FROM articles WHERE id = %s", (autre,)).fetchone()["alerte"]


# --- À chaque compte son fil d'actualités, ses alertes sur ses appareils ----------------------------------

FAILLE = "Faille critique FortiOS CVE-2026-11111 exploitée"


def _fil(compte_id, sujet="Cybersécurité", mots=("faille", "CVE"), notifier=True, url="https://ex.fr/feed"):
    """Un flux et un sujet pour ce compte, et le même article (même lien) chez chacun."""
    with db.pour_compte(compte_id):
        db.sujet_ajouter(sujet, "Failles", list(mots), notifier)
        flux_id = db.flux_ajouter(url, "Ex", "ex.fr")
        db.articles_ajouter(flux_id, [{"cle": "ex.fr/fortios", "lien": "https://ex.fr/fortios", "titre": FAILLE,
                                       "extrait": "", "publie_le": dt.datetime.now(dt.timezone.utc)}], annonce=False)
        db.enregistrer_abonnement(f"https://push.example/{compte_id}", "p", "a", f"tel-{compte_id}")


def _notifs():
    with db.sans_compte(), db.connect() as c:
        return [dict(r) for r in c.execute("SELECT cle, titre, compte_id FROM notifications ORDER BY id").fetchall()]


def test_chaque_compte_a_son_propre_fil(base):
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    _fil(1)
    _fil(invite, sujet="Réseaux", mots=("VLAN",), url="https://autre.fr/feed")
    with db.pour_compte(invite):
        assert [s["nom"] for s in db.sujets()] == ["Réseaux"]
        assert [f["url"] for f in db.flux_liste()] == ["https://autre.fr/feed"]
        art = db.articles("tout")[0][0]
        db.article_maj(art["id"], lu=True, favori=True)
        # Ses changements ne touchent pas le fil de l'admin, même avec le bon identifiant
        with db.pour_compte(1):
            admin_flux = db.flux_liste()[0]["id"]
        db.flux_supprimer(admin_flux)
        db.sujet_ajouter("Cybersécurité", "", [])   # même nom que chez l'admin : permis
        db.flux_ajouter("https://ex.fr/feed")        # même adresse que chez l'admin : permis
    with db.pour_compte(1):
        assert [s["nom"] for s in db.sujets()] == ["Cybersécurité"]
        assert [f["url"] for f in db.flux_liste()] == ["https://ex.fr/feed"]
        a = db.articles("tout")[0][0]
        assert not a["lu"] and not a["favori"]
    assert not comptes.tout_voir({"role": "admin", "tout_voir": True}, "/actualites")   # « Tout voir » : pas de mélange


def test_alerte_sonne_chez_chaque_compte_selon_son_fil(base, monkeypatch):
    sans_forfait = db.creer_compte("camille", "h", "invite", ["actualites"])
    autonome = db.creer_compte("dominique", "h", "invite", ["actualites", "claude"])
    sans_notif = db.creer_compte("eli", "h", "invite", ["actualites"])
    coupe = db.creer_compte("farah", "h", "invite", ["actualites"])
    hors_sujet = db.creer_compte("gael", "h", "invite", ["actualites"])
    db.creer_compte("hugo", "h", "invite", ["bibliotheque"])   # sans le droit Actualités : pas de fil
    _fil(1)
    _fil(sans_forfait)
    _fil(autonome)
    _fil(sans_notif, notifier=False)
    _fil(coupe)
    _fil(hors_sujet, sujet="Cuisine", mots=("recette",))
    notifications.enregistrer_preferences({**notifications.DEFAUT, "actualites": False}, coupe)
    db.etat_ecrire("actualites_releve", str(9e12))   # pas de relevé réseau dans le test
    appels = []

    def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
        if tache != "actualites":
            raise agent.ErreurAgent("pas de point du jour ici")
        appels.append(db.compte_actuel())
        ids = [json.loads(l)["id"] for l in entree.splitlines()]
        return lire(json.dumps([{"id": i, "sujets": ["S1"], "score": 0.95, "resume": "Patcher FortiOS",
                                 "alerte": True, "evenement": "fortios"} for i in ids])), "haiku"
    monkeypatch.setattr(agent, "demander", demander)
    monkeypatch.setattr(notifications, "en_silence", lambda m, p: False)
    # Pas de notification du jour (« L'essentiel ») : sinon le test dépend de l'heure où la CI tourne
    monkeypatch.setattr(actualites, "heure_quotidienne", lambda: (None, "test"))
    actualites.tour(lambda: True)

    # l'IA pour l'admin ; le compte en autonomie suit le même fil : le même verdict est repris, sans rappeler Claude
    assert appels == [1]
    n = _notifs()
    par = {x["compte_id"]: x for x in n}
    assert sorted(par, key=lambda c: c or 0) == [None, sans_forfait, autonome]
    assert par[None]["cle"] == "actu-alerte:cve-2026-11111"                     # l'admin : comme avant
    assert par[sans_forfait]["cle"] == f"actu-alerte:cve-2026-11111@{sans_forfait}"
    assert all(x["titre"] == f"🚨 {FAILLE}" for x in n)
    # Sans forfait : le verdict de l'IA chez l'admin est repris, rangé dans son sujet par mots-clés
    with db.pour_compte(sans_forfait):
        a = db.articles("tout")[0][0]
        assert a["tri"] == "mots_cles" and a["alerte"] and a["pourquoi"] == "Patcher FortiOS" and a["sujets"]
    with db.pour_compte(hors_sujet):
        assert not db.articles("tout")[0][0]["alerte"]   # pas dans ses sujets : pas d'alerte pour lui

    # Un tour de plus : rien ne sonne deux fois ; chaque compte reçoit les siennes sur ses appareils
    actualites.tour(lambda: True)
    assert len(_notifs()) == 3
    envois = []
    monkeypatch.setattr(notifications, "envoyer", lambda abo, charge: envois.append(abo["appareil"]))
    monkeypatch.setattr(notifications, "badge", lambda: 0)
    notifications.vider_file(dt.datetime(2026, 11, 24, 12, tzinfo=notifications.PARIS))
    assert sorted(envois) == sorted(["tel-1", f"tel-{sans_forfait}", f"tel-{autonome}"])


def test_reglages_et_point_du_jour_propres_au_compte(base):
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    with db.pour_compte(invite):
        actualites.enregistrer_reglages({"ia": True, "quotidien": "non"})
        actualites.noter_lecture(dt.datetime(2026, 11, 24, 9, tzinfo=dt.timezone.utc))
        assert actualites.heure_quotidienne()[0] is None
    with db.pour_compte(1):
        assert actualites.reglages()["quotidien"] == "auto"
        assert db.etat_valeur("actualites_lectures") is None
    assert db.etat_valeur(f"actualites:{invite}") and db.etat_valeur(f"actualites_lectures:{invite}")


def test_nouveau_compte_recoit_la_selection_de_depart(base):
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    actualites.initialiser()   # l'admin, au démarrage du worker
    db.etat_ecrire("actualites_releve", str(9e12))
    actualites.tour(lambda: False)
    with db.pour_compte(invite):
        assert len(db.flux_liste()) == len(actualites.FLUX_DEFAUT)
        assert [s["nom"] for s in db.sujets()] == sorted(n for n, _, _ in actualites.SUJETS_DEFAUT)
        actualites.marquer_personnalise()   # comme la page Sources quand il retire un sujet
        db.sujet_supprimer(db.sujets()[0]["id"])
    actualites.tour(lambda: False)   # ses changements restent : la sélection n'est donnée qu'une fois
    with db.pour_compte(invite):
        assert len(db.sujets()) == len(actualites.SUJETS_DEFAUT) - 1
    with db.pour_compte(1):
        assert len(db.sujets()) == len(actualites.SUJETS_DEFAUT)


def test_installation_d_avant_les_fils_par_compte(base):
    """Base d'avant : un seul fil commun (sans compte_id, noms et adresses uniques) → tout va à l'admin d'origine."""
    with db.connect() as c:
        for t, col in (("articles", "cle"), ("flux", "url"), ("sujets", "nom")):
            c.execute(f"DROP TRIGGER proprietaire ON {t}")
            c.execute(f"ALTER TABLE {t} DROP COLUMN compte_id CASCADE")
            c.execute(f"ALTER TABLE {t} ADD CONSTRAINT {t}_{col}_key UNIQUE ({col})")
        c.execute("INSERT INTO sujets (nom) VALUES ('Cybersécurité')")
        f = c.execute("INSERT INTO flux (url) VALUES ('https://ex.fr/feed') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO articles (flux_id, cle, titre) VALUES (%s, 'ex.fr/1', 'Vieux')", (f,))
        c.execute("DROP TABLE schema_migrations")   # base d'avant les migrations : le socle repasse
    db.init()
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    with db.pour_compte(1):
        assert len(db.sujets()) == 1 and len(db.flux_liste()) == 1 and db.articles("tout")[1] == 1
    with db.pour_compte(invite):
        assert db.sujets() == [] and db.articles("tout")[1] == 0
        assert db.sujet_ajouter("Cybersécurité", "", []) is not None


# --- Fil par défaut : celui de tout compte qui n'a rien changé, choisi par l'admin -------------------------

def _noms():
    return sorted(s["nom"] for s in db.sujets()), sorted(f["url"] for f in db.flux_liste() if not f["sujet_id"])


def test_fil_par_defaut_choisi_par_l_admin(base):
    suit = db.creer_compte("camille", "h", "invite", ["actualites"])
    change = db.creer_compte("dominique", "h", "invite", ["actualites"])
    actualites.initialiser()
    db.etat_ecrire("actualites_releve", str(9e12))
    actualites.tour(lambda: False)
    with db.pour_compte(change):   # il change un sujet : son fil devient le sien
        actualites.marquer_personnalise()
        db.sujet_ajouter("Jeux vidéo", "", ["jeu"])
        assert actualites.personnalise()
    with db.pour_compte(1):        # l'admin fait son fil, avec un sujet sans alerte, puis le met par défaut
        db.sujet_supprimer(next(s["id"] for s in db.sujets() if s["nom"] == "Réseaux"))
        sujet = db.sujet_ajouter("Cuisine", "Recettes", ["recette"], notifier=False)
        db.flux_ajouter("https://cuisine.fr/feed", "Cuisine", "cuisine.fr", notifier=True)
        db.flux_supprimer(next(f["id"] for f in db.flux_liste() if "korben" in f["url"]))
        db.flux_ajouter(actualites.recherche_google(next(s for s in db.sujets() if s["id"] == sujet)),
                        "Google Actualités : Cuisine", "news.google.com", sujet_id=sujet)
        actualites.definir_defaut()
        attendu = _noms()
    assert actualites.comptes_suivant_defaut() == ([{"id": suit, "nom": "camille"}], [{"id": change, "nom": "dominique"}])
    actualites.tour(lambda: False)
    with db.pour_compte(suit):
        assert _noms() == attendu
        sujets = {s["nom"]: s for s in db.sujets()}
        assert sujets["Cuisine"]["notifier"] and sujets["Cuisine"]["recherche_id"]   # alertes activées par défaut
        assert next(f for f in db.flux_liste() if f["url"] == "https://cuisine.fr/feed")["notifier"]
        assert not actualites.personnalise()
    with db.pour_compte(change):   # personnalisé : jamais touché
        assert "Jeux vidéo" in _noms()[0] and "Réseaux" in _noms()[0]
        actualites.suivre_defaut()  # « Revenir au fil par défaut »
        assert _noms() == attendu and not actualites.personnalise()
    with db.pour_compte(1):
        actualites.definir_defaut(depuis_mon_fil=False)   # retour à la sélection de départ
    actualites.tour(lambda: False)
    with db.pour_compte(suit):
        assert _noms()[0] == sorted(n for n, _, _ in actualites.SUJETS_DEFAUT)
        assert len(_noms()[1]) == len(actualites.FLUX_DEFAUT)
    with db.pour_compte(1):        # le fil de l'admin ne bouge jamais tout seul
        assert "Cuisine" in _noms()[0]


def test_fil_deja_change_avant_le_fil_par_defaut_reste_le_sien(base):
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    with db.pour_compte(invite):
        db.sujet_ajouter("Jeux vidéo", "", ["jeu"])
        actualites.initialiser()
        assert actualites.personnalise() and _noms()[0] == ["Jeux vidéo"]


# --- « L'essentiel du jour » pour les autres comptes (droit « essentiel ») -----------------------------------

def _fil_essentiel(compte_id, sujet="Cybersécurité"):
    _fil(compte_id, sujet=sujet)
    with db.pour_compte(compte_id):
        flux_id = db.flux_liste()[0]["id"]
        db.articles_ajouter(flux_id, [{"cle": "ex.fr/chrome", "lien": "https://ex.fr/chrome", "extrait": "",
                                       "titre": "Faille Chrome 9,6/10 corrigée", "publie_le": dt.datetime.now(dt.timezone.utc)}],
                            annonce=False)


def test_essentiel_pour_les_comptes_avec_le_droit(base, monkeypatch):
    meme_fil = db.creer_compte("camille", "h", "invite", ["actualites", "essentiel"])
    sans_droit = db.creer_compte("dominique", "h", "invite", ["actualites"])
    autre_fil = db.creer_compte("eli", "h", "invite", ["actualites", "essentiel"])
    for c in (1, meme_fil, sans_droit):
        _fil_essentiel(c)
    _fil_essentiel(autre_fil, sujet="Failles")   # un autre sujet : fil différent de celui de l'admin
    db.etat_ecrire("actualites_releve", str(9e12))
    points = []

    def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
        ids = [json.loads(l)["id"] for l in entree.splitlines()]
        if tache == "actualites_point":
            points.append((db.compte_actuel(), agent.forfait_autorise()))
            return lire(json.dumps({"points": [{"texte": f"Point {i}", "ids": [i]} for i in ids]})), "opus"
        return lire(json.dumps([{"id": i, "sujets": ["S1"], "score": 0.9, "resume": f"Résumé {i}",
                                 "alerte": False, "evenement": f"e{i}"} for i in ids])), "haiku"
    monkeypatch.setattr(agent, "demander", demander)
    monkeypatch.setattr(notifications, "en_silence", lambda m, p: False)
    actualites.tour(lambda: True)

    # Claude : l'admin, et le compte au fil différent (sur le forfait de l'admin, sans autonomie) ; pas les autres
    assert points == [(1, True), (autre_fil, True)]
    with db.pour_compte(1):
        admin = actualites.point()
    with db.pour_compte(meme_fil):   # même fil : le point de l'admin, relié à SES articles
        p = actualites.point()
        a_moi = {a["id"] for a in db.articles("tout")[0]}
        assert p["copie"] and [x["texte"] for x in p["points"]] == [x["texte"] for x in admin["points"]]
        assert {i for x in p["points"] for i in x["ids"]} == a_moi
    with db.pour_compte(sans_droit):
        assert actualites.point() is None
    with db.pour_compte(autre_fil):
        assert len(actualites.point()["points"]) == 2

    actualites.tour(lambda: True)    # rien de nouveau : ni Claude, ni nouvelle copie
    assert len(points) == 2


# --- Fil de l'admin par défaut en permanence : les comptes qui le suivent reprennent tout de lui -------------

def test_comptes_sur_le_fil_admin_reprennent_ses_articles_et_ses_alertes(base, monkeypatch):
    suit = db.creer_compte("camille", "h", "invite", ["actualites", "claude", "essentiel"])
    perso = db.creer_compte("dominique", "h", "invite", ["actualites", "claude"])
    _fil(1)
    with db.pour_compte(suit):
        db.enregistrer_abonnement("https://push.example/suit", "p", "a", "tel-suit")
    _fil(perso, sujet="Réseaux", mots=("faille",), url="https://autre.fr/feed")
    with db.pour_compte(perso):
        actualites.marquer_personnalise()
    db.etat_ecrire("actualites_releve", str(9e12))
    appels = []

    def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
        if tache != "actualites":
            raise agent.ErreurAgent("pas de point ici")
        appels.append(db.compte_actuel())
        ids = [json.loads(l)["id"] for l in entree.splitlines()]
        return lire(json.dumps([{"id": i, "sujets": ["S1"], "score": 0.95, "resume": "Patcher FortiOS",
                                 "alerte": True, "evenement": "fortios"} for i in ids])), "haiku"
    monkeypatch.setattr(agent, "demander", demander)
    monkeypatch.setattr(actualites, "heure_quotidienne", lambda: (None, "test"))   # indépendant de l'heure de la CI
    actualites.tour(lambda: True)   # le fil de l'admin devient le fil par défaut (en permanence, réglage de départ)
    actualites.tour(lambda: True)   # le compte qui suit le reçoit, puis reprend ses articles
    assert actualites.profil_defaut()["depart"] is False
    with db.pour_compte(suit):
        assert actualites.suit_l_admin()
        a = db.articles("tout")[0][0]
        assert a["titre"] == FAILLE and a["tri"] == "ia" and a["alerte"] and a["pourquoi"] == "Patcher FortiOS"
        assert a["sujets"] == [s["id"] for s in db.sujets() if s["nom"] == "Cybersécurité"]
    with db.pour_compte(perso):
        assert not actualites.suit_l_admin()
    assert suit not in appels and appels.count(1) == 1 and perso in appels   # rien n'est refait pour celui qui suit
    cles = {n["compte_id"]: n["cle"] for n in _notifs()}
    assert cles[None] == "actu-alerte:cve-2026-11111" and cles[suit] == f"actu-alerte:cve-2026-11111@{suit}"

    # L'admin change son fil : le fil par défaut suit, et le compte aussi
    with db.pour_compte(1):
        db.sujet_ajouter("Cloud", "Azure, AWS", ["Azure"])
    actualites.tour(lambda: True)
    actualites.tour(lambda: True)
    with db.pour_compte(suit):
        assert "Cloud" in [s["nom"] for s in db.sujets()] and actualites.suit_l_admin()
    with db.pour_compte(perso):
        assert "Cloud" not in [s["nom"] for s in db.sujets()]


def test_alerte_disque_en_file_retiree_quand_la_place_revient(base):
    db.notifier("disque:attention:2026-11-24", "💽 Peu de place sur le disque", "4.8 Go libres")
    db.notifier("jour:controle", "Contrôle ce matin", "Maths")
    assert db.oublier_notifications("disque:", "disque de nouveau libre") == 1
    with db.connect() as c:
        statuts = {r["cle"]: r["statut"] for r in c.execute("SELECT cle, statut FROM notifications")}
    assert statuts["disque:attention:2026-11-24"] == "ignore" and statuts["jour:controle"] == "attente"


def test_test_ecran_verrouille_part_une_minute_plus_tard(base):
    db.notifier("test-verrouille:1", "🔒 Test écran verrouillé", "x", "/notifications", dans=60)
    db.notifier("revision:9", "Fiche prête", "y")
    assert [n["cle"] for n in db.reserver_notifications()] == ["revision:9"]   # le test attend sa minute
    with db.connect() as c:
        c.execute("UPDATE notifications SET cree_le = now() - interval '1 second' WHERE cle = 'test-verrouille:1'")
    assert [n["cle"] for n in db.reserver_notifications()] == ["test-verrouille:1"]
    assert notifications.urgente("test-verrouille:1") and notifications.nuit("test-verrouille:1")


# --- Recherche dans les Actualités, catégories et podcasts sur une vraie base --------------------------

def _articles_recherche():
    secu = db.flux_ajouter("https://secu.ex/feed", "Secu", "secu.ex", categorie="Sécurité")
    pod = db.flux_ajouter("https://pod.ex/feed", "Tech Café", "pod.ex", categorie="Podcast")
    maintenant = dt.datetime.now(dt.timezone.utc)
    db.articles_ajouter(secu, [
        {"cle": "a", "lien": "https://secu.ex/a", "titre": "Des failles critiques chez Fortinet", "extrait": "FortiOS",
         "publie_le": maintenant},
        {"cle": "b", "lien": "https://secu.ex/b", "titre": "La sécurité de Windows Server", "extrait": "Active Directory",
         "publie_le": maintenant - dt.timedelta(days=10)},
        {"cle": "c", "lien": "https://secu.ex/c", "titre": "Remise de 50% sur un routeur", "extrait": "",
         "publie_le": maintenant}], annonce=True)
    db.articles_ajouter(pod, [{"cle": "d", "lien": "https://pod.ex/d", "titre": "Épisode : la faille Windows du mois",
                               "extrait": "", "publie_le": maintenant, "media": "audio",
                               "media_url": "https://pod.ex/d.mp3", "duree": 1800}], annonce=True)


def _titres(**k):
    return sorted(a["titre"] for a in db.articles("tout", **k)[0])


def test_recherche_dans_les_actualites(base):
    _articles_recherche()
    # racine française (« faille » trouve « failles ») et sans accents (« securite » trouve « sécurité »)
    assert _titres(q="faille") == ["Des failles critiques chez Fortinet", "Épisode : la faille Windows du mois"]
    assert _titres(q="securite") == ["La sécurité de Windows Server"]
    assert _titres(q="windows -faille") == ["La sécurité de Windows Server"]
    assert _titres(q='"active directory"') == ["La sécurité de Windows Server"]
    assert _titres(q="50%") == ["Remise de 50% sur un routeur"]
    assert _titres(q="faille", categorie="Podcast") == ["Épisode : la faille Windows du mois"]
    assert _titres(media="audio") == ["Épisode : la faille Windows du mois"]
    assert _titres(q="windows", jours=7) == ["Épisode : la faille Windows du mois"]
    assert len(_titres(q="windows", non_lus=True)) == 2
    a = db.articles("tout", q="faille")[0]
    db.article_maj(a[0]["id"], lu=True)
    assert len(_titres(q="faille", non_lus=True)) == 1
    assert db.articles("tout", q="fortinet", tri="pertinence")[1] == 1
    assert _titres(q="tech café") == ["Épisode : la faille Windows du mois"]   # le nom de la source compte aussi
    ep = db.articles("tout", media="audio")[0][0]
    assert ep["media_url"] == "https://pod.ex/d.mp3" and ep["duree"] == 1800 and ep["categorie"] == "Podcast"


def test_categories_suivies_par_le_fil_par_defaut(base):
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    db.flux_ajouter("https://secu.ex/feed", "Secu", "secu.ex", categorie="Sécurité")
    actualites.definir_defaut()
    with db.pour_compte(invite):
        actualites.appliquer_defaut()
        assert [(f["url"], f["categorie"]) for f in db.flux_liste()] == [("https://secu.ex/feed", "Sécurité")]
    # L'admin range la source ailleurs : le fil par défaut (en permanence) et ceux qui le suivent aussi
    db.flux_maj(db.flux_liste()[0]["id"], categorie="Cyber")
    actualites.suivre_le_fil_admin()
    with db.pour_compte(invite):
        actualites.initialiser()
        assert db.flux_liste()[0]["categorie"] == "Cyber"
    # Sélection de départ : sa version change avec ses sources (les comptes qui la suivent reçoivent les nouvelles)
    actualites.definir_defaut(depuis_mon_fil=False)
    assert actualites.profil_defaut()["version"].endswith(":" + actualites._empreinte_depart())


# --- Coup d'œil : importance, depuis ta visite, tendances, histoire lue d'un coup ---------------------------

def _actu(c, flux_id, cle, titre, heures, score=0.6, alerte=False, evenement=None, notion=None, cree_heures=None,
          sujets="{1}"):
    return c.execute(
        "INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, cree_le, sujets, tri, annonce, alerte,"
        " score, evenement, notion) VALUES (%s, %s, '', %s, '', now() - %s * interval '1 hour',"
        " now() - %s * interval '1 hour', %s, 'ia', true, %s, %s, %s, %s) RETURNING id",
        (flux_id, cle, titre, heures, heures if cree_heures is None else cree_heures, sujets, alerte, score,
         evenement, notion)).fetchone()["id"]


def test_coup_d_oeil_importance_depuis_tendances(base):
    db.sujet_ajouter("Cybersécurité", "Failles", ["faille"], True)
    f1, f2, f3 = (db.flux_ajouter(f"https://s{i}.fr/feed", f"S{i}", f"s{i}.fr") for i in (1, 2, 3))
    with db.connect() as c:
        petit = _actu(c, f1, "petit", "Petite info récente", 0.2, score=0.6)
        repris = _actu(c, f1, "r1", "Fuite reprise partout", 1, score=0.6, evenement="fuite-x", notion="RGPD")
        _actu(c, f2, "r2", "Fuite reprise (S2)", 1.5, score=0.6, evenement="fuite-x", notion="RGPD")
        _actu(c, f3, "r3", "Fuite reprise (S3)", 2, score=0.6, evenement="fuite-x", notion="rgpd")
        alerte = _actu(c, f2, "al", "Faille exploitée", 3, score=0.8, alerte=True, notion="VLAN")
        hier = _actu(c, f1, "hier", "Grosse info d'avant-hier", 50, score=0.95, cree_heures=50)
        _actu(c, f2, "vieux", "RGPD dans le passé", 80, score=0.6, notion="TLS", cree_heures=80)
        _actu(c, f3, "tls", "TLS 1.4", 2, score=0.6, notion="TLS")
        _actu(c, f1, "tls2", "TLS encore", 2, score=0.6, notion="TLS")
    # « Le plus important » : jour par jour, l'alerte, puis l'histoire reprise par 3 sources, puis le reste
    lignes = db.articles("pour_toi", tri="importance")[0]
    ids = [a["id"] for a in lignes]
    jour = {a["id"]: a["publie_le"].astimezone(notifications.PARIS).date() for a in lignes}
    if jour[petit] == jour[alerte]:   # (juste après minuit, l'alerte de 3 h est la veille)
        assert ids[:2] == [alerte, repris] and ids.index(petit) > ids.index(repris)
    assert ids.index(hier) > ids.index(petit) and ids.index(hier) > ids.index(alerte)
    assert [a["id"] for a in db.articles("pour_toi")[0]][0] == petit          # « Le plus récent » inchangé
    # Depuis ta visite d'il y a 10 h : 8 nouveautés en 6 histoires, 1 alerte ; à la une : l'alerte puis la fuite
    d = db.actualites_depuis(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=10))
    assert (d["nouveaux"], d["alertes"], d["histoires"]) == (7, 1, 5)   # alertes comptées en histoires
    assert [a["id"] for a in d["a_la_une"][:2]] == [alerte, repris] and d["a_la_une"][1]["sources"] == 3
    # Ça monte : au moins 2 sources en 24 h ; RGPD (3 sources, sans casse), TLS (2, mais on en parlait déjà)
    t = {x["notion"].lower(): x for x in db.tendances()}
    assert set(t) == {"rgpd", "tls"} and t["rgpd"]["sources"] == 3 and t["rgpd"]["avant"] == 0 and t["tls"]["avant"] == 1
    # « Lu » sur une carte : toute l'histoire
    assert sorted(db.histoire_lue(repris)) == sorted(a["id"] for a in db.articles("tout")[0] if a["evenement"] == "fuite-x")
    assert db.histoire_lue(petit) == [petit]


def test_titre_neutre_suit_le_miroir_et_les_verdicts(base):
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    _fil(1)
    _fil(invite)
    with db.pour_compte(1):
        art = db.articles("tout")[0][0]
        db.articles_trier([{"id": art["id"], "tri": "ia", "sujets": [], "score": 0.9, "pourquoi": "Patch",
                            "titre_ia": "FortiOS : faille critique exploitée"}])
        assert db.articles("tout")[0][0]["titre_ia"] == "FortiOS : faille critique exploitée"
    assert db.verdicts_ia(["ex.fr/fortios"], invite)["ex.fr/fortios"]["titre_ia"] == "FortiOS : faille critique exploitée"


# --- Page Actualités rapide : mêmes résultats, sans parcourir les articles de tous les comptes ------------------

def test_listes_rapides_memes_resultats_et_compte_separe(base):
    invite = db.creer_compte("lou", "h", "invite", ["actualites"])
    for compte_id in (1, invite):
        with db.pour_compte(compte_id):
            s = db.sujet_ajouter("Réseaux", "VLAN", ["vlan"])
            f1, f2 = db.flux_ajouter("https://a.fr/feed", "A", "a.fr"), db.flux_ajouter("https://b.fr/feed", "B", "b.fr")
            with db.connect() as c:
                for i in range(7):
                    c.execute("INSERT INTO articles (flux_id, cle, titre, publie_le, tri, sujets, score, lu, evenement, image) "
                              "VALUES (%s, %s, %s, now() - make_interval(hours => %s), 'ia', %s, 0.8, %s, %s, %s)",
                              (f1 if i % 2 else f2, f"k{i}", f"Article {i}", i, [s] if i < 5 else [], i == 0,
                               "ev" if i in (1, 2) else None, f"https://img.fr/{i}.jpg"))
    with db.pour_compte(invite):
        assert {f["titre"]: (f["n"], f["non_lus"]) for f in db.flux_liste()} == {"A": (3, 3), "B": (4, 3)}
        assert [(x["nom"], x["n"]) for x in db.sujets()] == [("Réseaux", 5)]
        assert [x["nom"] for x in db.sujets(comptes=False)] == ["Réseaux"]
        assert [f["titre"] for f in db.flux_liste(comptes=False)] == ["A", "B"]
        page1, total = db.articles("tout", limite=3)
        page3, _ = db.articles("tout", limite=3, decalage=6)
        assert total == 7 and [a["titre"] for a in page1] == ["Article 0", "Article 1", "Article 2"]
        assert [a["titre"] for a in page3] == ["Article 6"] and page1[0]["source"] == "B"
        assert all(a["compte_id"] == invite for a in page1)
        imp, n = db.articles("pour_toi", tri="importance")
        assert n == 5 and sorted(a["titre"] for a in imp) == [f"Article {i}" for i in range(5)]
        assert db.nb_actualites_nouvelles() == 4
        db.article_maj(page1[1]["id"], lu=True)
        assert db.nb_actualites_nouvelles() == 3   # pastille oubliée dès qu'un article est lu
    with db.pour_compte(1, tout_voir=True):
        assert db.articles("tout")[1] == 14   # « Tout voir » : tous les comptes, comme avant
    with db.sans_compte():
        assert len(db.images_recentes()) == 7   # même image chez deux comptes : une seule vignette


def test_pop_up_alerte_une_fois_par_alerte_et_par_compte(base):
    invite = db.creer_compte("camille", "h", "invite", ["actualites"])
    ids = {}
    for compte in (1, invite):
        with db.pour_compte(compte):
            flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
        with db.pour_compte(compte), db.connect() as c:
            ids[compte] = {
                "forti": _actu(c, flux_id, "forti", "FortiOS exploitée", 1, alerte=True, evenement="fortios"),
                "forti2": _actu(c, flux_id, "forti2", "FortiOS : reprise", 2, alerte=True, evenement="fortios"),
                "fuite": _actu(c, flux_id, "fuite", "Fuite massive", 3, alerte=True),
                "vieille": _actu(c, flux_id, "vieille", "Vieille alerte", 72, alerte=True),
                "banal": _actu(c, flux_id, "banal", "Article banal", 1),
            }
    a = ids[1]
    with db.pour_compte(1):
        assert [x["id"] for x in db.alertes_a_montrer()] == [a["forti"], a["forti2"], a["fuite"]]
        db.alertes_vues([a["forti"]])   # montrée : sa reprise (même événement) aussi
        assert [x["id"] for x in db.alertes_a_montrer()] == [a["fuite"]]
        db.article_maj(a["fuite"], lu=True)   # déjà lue : plus de pop-up
        assert db.alertes_a_montrer() == []
    with db.pour_compte(invite):   # l'autre compte a encore les siennes
        assert len(db.alertes_a_montrer()) == 3
        with db.lecture_seule():   # l'admin qui regarde comme lui ne les « voit » pas à sa place
            assert db.alertes_vues() == 0
        assert db.alertes_vues() == 4 and db.alertes_a_montrer() == []   # la vieille (72 h) aussi : tout est vu

def test_page_et_total_sans_tout_compter(base, monkeypatch):
    """La page ne lit que ses articles ; le total reste exact sous le plafond, plafonné au-delà (« plus de … »)."""
    monkeypatch.setattr(db, "PLAFOND_TOTAL", 5)
    flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    maintenant = dt.datetime.now(dt.timezone.utc)
    db.articles_ajouter(flux_id, [{"cle": f"k{i}", "lien": f"https://ex.fr/{i}", "titre": f"Article {i}", "extrait": "",
                                   "publie_le": maintenant - dt.timedelta(hours=i)} for i in range(20)], annonce=True)
    page, total = db.articles("tout", limite=3)
    assert [a["titre"] for a in page] == ["Article 0", "Article 1", "Article 2"]
    assert total == 3 + 5   # plafonné : limite + PLAFOND_TOTAL
    page, total = db.articles("tout", limite=3, decalage=18)
    assert [a["titre"] for a in page] == ["Article 18", "Article 19"] and total == 20   # dernière page : exact
    monkeypatch.setattr(db, "PLAFOND_TOTAL", 1000)
    assert db.articles("tout", limite=3)[1] == 20
    assert [a["titre"] for a in db.articles("pour_toi", tri="importance", limite=50)[0]] == []   # aucun sujet : rien


def test_google_actualites_montre_le_vrai_site(base):
    flux_id = db.flux_ajouter("https://news.google.com/rss/search?q=x", "Google Actualités : Cybersécurité", "news.google.com")
    db.articles_ajouter(flux_id, [
        {"cle": "g1", "lien": "https://news.google.com/rss/articles/abc", "titre": "Fuite au CHU de Bordeaux - Le Monde",
         "extrait": "", "publie_le": dt.datetime.now(dt.timezone.utc)},
        {"cle": "g2", "lien": "https://news.google.com/rss/articles/def", "titre": "Sans tiret", "extrait": "",
         "publie_le": dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)}], annonce=True)
    page = db.articles("tout")[0]
    assert [a["source"] for a in page] == ["Le Monde", "Google Actualités : Cybersécurité"]
    assert {a["source"] for a in db.articles_par_ids([a["id"] for a in page])} == {"Le Monde", "Google Actualités : Cybersécurité"}


# --- Audit performances : miroir sans réécrire ce qui n'a pas changé, mêmes résultats avec les nouveaux index -------

def _version(compte_id, cle):
    """Transaction qui a écrit la ligne et celle qui l'a verrouillée en dernier (un verrou réécrit aussi la page)."""
    with db.sans_compte(), db.connect() as c:
        return tuple(c.execute("SELECT xmin::text, xmax::text FROM articles WHERE compte_id = %s AND cle = %s",
                               (compte_id, cle)).fetchone().values())


def test_miroir_ne_recopie_que_le_nouveau_et_le_change(base):
    suit = db.creer_compte("camille", "h", "invite", ["actualites"])
    for compte_id in (1, suit):
        with db.pour_compte(compte_id):
            db.sujet_ajouter("Cybersécurité", "Failles", ["faille"])
            db.sujet_ajouter("Réseaux", "VLAN", ["vlan"])
            db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    with db.pour_compte(1):
        flux_admin = db.flux_liste()[0]["id"]
        cyber = next(s["id"] for s in db.sujets() if s["nom"] == "Cybersécurité")
    with db.pour_compte(suit):
        cyber_suit = next(s["id"] for s in db.sujets() if s["nom"] == "Cybersécurité")
    with db.connect() as c:
        _actu(c, flux_admin, "a1", "Faille FortiOS", 2, score=0.9, sujets=[cyber], evenement="fortios")
        _actu(c, flux_admin, "a2", "Sans sujet", 3, score=0.4, sujets=[])
        c.execute("UPDATE articles SET tri = 'attente' WHERE cle = 'a2'")   # pas encore trié : pas recopié
        c.execute("UPDATE articles SET image = 'https://img.fr/1.jpg', media = 'audio', duree = 60 WHERE cle = 'a1'")
    assert db.articles_miroir(suit, None) == 1
    with db.pour_compte(suit):
        (a,), _ = db.articles("tout")
    assert (a["cle"], a["titre"], a["sujets"], a["score"], a["evenement"], a["annonce"]) == \
        ("a1", "Faille FortiOS", [cyber_suit], 0.9, "fortios", True)
    assert (a["image"], a["media"], a["duree"]) == ("https://img.fr/1.jpg", "audio", 60)
    # Rien de neuf chez l'admin : rien d'écrit (avant, chaque ligne était verrouillée donc réécrite)
    avant = _version(suit, "a1")
    assert db.articles_miroir(suit, None) == 0 and _version(suit, "a1") == avant
    # Le verdict change chez l'admin, la copie suit ; « lu » reste au compte qui suit
    with db.pour_compte(suit):
        db.article_maj(a["id"], lu=True)
    with db.connect() as c:
        c.execute("UPDATE articles SET alerte = true, titre_ia = 'FortiOS : faille', notion = 'VPN', "
                  "tri = 'ia' WHERE compte_id = 1")
        c.execute("UPDATE articles SET cree_le = now() WHERE cle = 'a2'")   # arrivé chez l'admin à l'instant
    depuis = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)
    assert db.articles_miroir(suit, depuis) == 2   # a1 mis à jour, a2 (trié maintenant) ajouté
    with db.pour_compte(suit):
        lignes = {x["cle"]: x for x in db.articles("tout")[0]}
    assert lignes["a1"]["alerte"] and lignes["a1"]["titre_ia"] == "FortiOS : faille" and lignes["a1"]["notion"] == "VPN"
    assert lignes["a1"]["lu"] and lignes["a1"]["annonce"]
    assert lignes["a2"]["sujets"] == [] and lignes["a2"]["annonce"] is False   # arrivé après « depuis » : à annoncer
    # La notion seule ne suffit pas à réécrire (comme avant : elle suit le reste du verdict)
    with db.connect() as c:
        c.execute("UPDATE articles SET notion = 'DNS' WHERE compte_id = 1 AND cle = 'a1'")
    assert db.articles_miroir(suit, depuis) == 0


def test_depuis_et_total_memes_resultats_que_le_calcul_direct(base):
    """« Depuis ta visite » compte les sources une fois par histoire, et le total lit les articles par date : les
    résultats sont ceux du calcul article par article."""
    db.sujet_ajouter("Cybersécurité", "Failles", ["faille"], True)
    f = [db.flux_ajouter(f"https://s{i}.fr/feed", f"S{i}", f"s{i}.fr") for i in range(4)]
    with db.connect() as c:
        for i in range(4):   # la même histoire chez 4 sources, dont 2 avant la visite
            _actu(c, f[i], f"h{i}", f"Histoire {i}", 1 + i * 4, score=0.7, evenement="h", cree_heures=1 + i * 4)
        for i in range(6):
            _actu(c, f[i % 4], f"p{i}", f"Petite {i}", 2 + i, score=0.75)
        _actu(c, f[0], "al", "Alerte", 5, score=0.6, alerte=True)
    d = db.actualites_depuis(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=10))
    assert (d["nouveaux"], d["histoires"], d["alertes"]) == (10, 8, 1)
    une = d["a_la_une"]
    assert une[0]["titre"] == "Alerte" and une[1]["titre"] == "Histoire 0" and une[1]["sources"] == 4
    assert all(x["sources"] == 1 for x in une[2:]) and len(une) == 5
    assert db.articles("pour_toi")[1] == 11 and db.articles("pour_toi", limite=3)[1] == 11


def test_recherche_choisie_sans_la_regle_mais_jamais_chez_un_autre(base):
    """Les identifiants d'une page d'articles sont choisis sans la row-level security (index du texte utilisables),
    avec le filtre explicite du compte : la page ne montre que les articles du compte, et la connexion revient
    sous la règle juste après."""
    invite = db.creer_compte("lou", "h", "invite", ["actualites"])
    for compte_id in (1, invite):
        with db.pour_compte(compte_id):
            flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
            db.articles_ajouter(flux_id, [{"cle": f"k{i}", "lien": f"https://ex.fr/{compte_id}/{i}",
                                           "titre": f"Sécurité réseau {compte_id}-{i}", "extrait": "",
                                           "publie_le": dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=i)}
                                          for i in range(3)], annonce=True)
    with db.pour_compte(invite):
        for q in ("securite reseau", "sécurité", f"{invite}-1"):
            page, total = db.articles("tout", q=q)
            assert page and {a["compte_id"] for a in page} == {invite} and total == len(page)
        assert {a["compte_id"] for a in db.articles("tout")[0]} == {invite}
        with db.connect() as c:
            assert c.execute("SELECT current_user AS u").fetchone()["u"] == "claunote_compte"
    with db.pour_compte(invite), db.lecture_seule():   # « Voir en tant que » : base en lecture seule, même chose
        assert {a["compte_id"] for a in db.articles("tout", q="réseau")[0]} == {invite}
    with db.pour_compte(1, tout_voir=True):   # « Tout voir » : les deux, comme la règle
        assert {a["compte_id"] for a in db.articles("tout", q="réseau", limite=50)[0]} == {1, invite}


# --- Relevé réel (réseau simulé) de plusieurs comptes ------------------------------------------------------------

FLUX_RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>Mon podcast</title><link>https://pod.fr</link>'
            b'<item><title>Episode 1</title><link>https://pod.fr/1</link></item></channel></rss>')


def _reseau(monkeypatch, repondre):
    monkeypatch.setattr(actualites, "_client", lambda: httpx.Client(transport=httpx.MockTransport(repondre),
                                                                    follow_redirects=True))
    monkeypatch.setattr(actualites, "prechauffer_vignettes", lambda *a, **k: 0)
    monkeypatch.setattr(actualites.cve, "enrichir", lambda *a, **k: 0)


def test_releve_de_chaque_compte_sans_voir_les_flux_des_autres(base, monkeypatch):
    """Podcast retrouvé, flux réparé : la nouvelle adresse déjà suivie par un AUTRE compte ne bloque pas le sien."""
    camille = db.creer_compte("camille", "h", "invite", ["actualites"])

    def repondre(r):
        if r.url.host == "itunes.apple.com":
            return httpx.Response(200, json={"results": [{"feedUrl": "https://pod.fr/rss", "collectionName": "Mon podcast"}]})
        if r.url.path == "/vieux":
            return httpx.Response(404)
        if r.url.path in ("/rss", "/neuf"):
            return httpx.Response(200, content=FLUX_RSS)
        return httpx.Response(200, text='<link rel="alternate" type="application/rss+xml" href="/neuf">')
    _reseau(monkeypatch, repondre)
    actualites.initialiser()
    for compte_id in (1, camille):
        with db.pour_compte(compte_id):
            for f in db.flux_liste():
                db.flux_supprimer(f["id"])
            db.sujet_ajouter(f"À {compte_id}", "", ["x"])   # deux fils différents : chacun son relevé
            db.flux_ajouter("https://ex.fr/vieux", "Ex", "https://ex.fr/")
            if compte_id == camille:
                actualites.marquer_personnalise()
                db.flux_ajouter("podcast:Mon podcast", "Pod", "")
            else:
                db.flux_ajouter("https://pod.fr/rss", "Pod", "pod.fr")
    actualites.tour(lambda: False)
    for compte_id in (1, camille):
        with db.pour_compte(compte_id):
            flux = db.flux_liste()
            assert sorted((f["url"], f["erreur"]) for f in flux) == [("https://ex.fr/neuf", None), ("https://pod.fr/rss", None)]
            assert {a["compte_id"] for a in db.articles("tout")[0]} == {compte_id}


def test_deux_sujets_aux_memes_mots_cles_n_arretent_pas_le_releve(base, monkeypatch):
    vues = []
    _reseau(monkeypatch, lambda r: vues.append(str(r.url)) or httpx.Response(200, content=FLUX_RSS))
    camille = db.creer_compte("camille", "h", "invite", ["actualites"])
    from claunote.pages.actualites import _recherche_sujet
    with db.pour_compte(1):
        b = db.sujet_ajouter("B", "", ["proxmox"])
        a = db.sujet_ajouter("A", "", ["cisco"])
        for s in (b, a):
            _recherche_sujet(s, True)
        db.flux_ajouter("https://pod.fr/rss", "Autre", "pod.fr")
        db.sujet_maj(a, mots_cles=["proxmox"])   # A demande l'adresse que B occupe
        actualites.relever()
        par_sujet = {f["sujet"]: f["url"] for f in db.flux_liste() if f["sujet_id"]}
        google = actualites.recherche_google({"nom": "A", "mots_cles": ["proxmox"]})
        assert par_sujet == {"A": google, "B": google + "#B"}
        assert "https://pod.fr/rss" in vues and all(f["erreur"] is None for f in db.flux_liste())
        # Un troisième sujet identique dès sa création : sa case est bien cochée
        c = db.sujet_ajouter("C", "", ["proxmox"])
        _recherche_sujet(c, True)
        assert all(s["recherche_id"] for s in db.sujets())
        actualites.definir_defaut()
        adresses = {f["url"] for f in db.flux_liste()}
    with db.pour_compte(camille):   # mêmes adresses chez qui suit ce fil : ses articles recopiés les retrouvent
        actualites.appliquer_defaut()
        assert {f["url"] for f in db.flux_liste()} == adresses
    with db.pour_compte(1):         # mots-clés changés : les comptes qui suivent aussi
        db.sujet_maj(b, mots_cles=["vlan"])
        actualites.synchroniser_recherches(db.sujets())
        actualites.definir_defaut()
        adresses = {f["url"] for f in db.flux_liste()}
    with db.pour_compte(camille):
        actualites.appliquer_defaut()
        assert {f["url"] for f in db.flux_liste()} == adresses


def test_favoris_gardes_quand_une_source_change_d_adresse(base):
    camille = db.creer_compte("camille", "h", "invite", ["actualites"])
    with db.pour_compte(1):
        flux_admin = db.flux_ajouter("https://ex.fr/vieux", "Ex", "ex.fr")
        retire = db.flux_ajouter("https://parti.fr/feed", "Parti", "parti.fr")
        actualites.definir_defaut()
    with db.pour_compte(camille):
        actualites.appliquer_defaut()
        flux = {f["url"]: f["id"] for f in db.flux_liste()}
        with db.connect() as c:
            fav = _article(c, flux["https://ex.fr/vieux"], "fav", "Mon favori", True, False, 1)
            perdu = _article(c, flux["https://parti.fr/feed"], "perdu", "Source retirée", True, False, 1)
        db.article_maj(fav, favori=True, lu=True)
    with db.pour_compte(1):   # réparé deux fois avant que Camille ne suive
        assert actualites._changer_adresse(flux_admin, "https://ex.fr/entre-deux")
        assert actualites._changer_adresse(flux_admin, "https://ex.fr/neuf")
        db.flux_supprimer(retire)
        actualites.suivre_le_fil_admin()
    with db.pour_compte(camille):
        actualites.appliquer_defaut()
        assert [f["url"] for f in db.flux_liste()] == ["https://ex.fr/neuf"]
        assert db.article(fav)["favori"] and db.article(fav)["lu"]
        assert db.article(perdu) is None   # une source vraiment retirée part toujours avec ses articles


def test_article_trie_en_retard_sonne_aussi_chez_qui_suit_l_admin(base):
    """Claude en pause : l'article arrivé il y a 30 min n'est trié que maintenant. Il n'est pas « déjà annoncé »."""
    camille = db.creer_compte("camille", "h", "invite", ["actualites"])
    with db.pour_compte(1):
        flux_id = db.flux_ajouter("https://ex.fr/f", "Ex", "ex.fr", notifier=True)
        actualites.definir_defaut()
    with db.pour_compte(camille):
        actualites.appliquer_defaut()
        actualites.miroir()
    with db.connect() as c:
        for cle, tri in (("tard", "attente"), ("avant", "ia")):
            c.execute("INSERT INTO articles (flux_id, cle, lien, titre, publie_le, cree_le, tri, annonce, score) VALUES "
                      "(%s, %s, '', 'Titre', now() - interval '30 min', now() - interval '30 min', %s, false, 0.5)",
                      (flux_id, cle, tri))
    with db.pour_compte(camille):
        actualites.miroir()
        actualites.miroir()   # plusieurs tours pendant la pause
    with db.connect() as c:
        c.execute("UPDATE articles SET tri = 'ia', score = 0.5 WHERE cle = 'tard'")
    with db.pour_compte(camille):
        actualites.miroir()
        annonces = {a["cle"]: a["annonce"] for a in db.articles("tout")[0]}
    assert annonces == {"tard": False, "avant": True}


def test_articles_ranges_sans_ia_repris(base):
    flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    with db.connect() as c:
        recent = _article(c, flux_id, "r1", "Rangé par mots-clés", True, False, 5)
        vieux = _article(c, flux_id, "r2", "Trop vieux", True, False, 60)
        _article(c, flux_id, "r3", "Jugé par l'IA", True, False, 5)
        c.execute("UPDATE articles SET tri = 'mots_cles', score = NULL WHERE id = ANY(%s)", ([recent, vieux],))
    assert db.articles_reprendre(36) == 1
    assert [a["id"] for a in db.articles_a_trier()] == [recent]
