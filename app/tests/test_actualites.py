import datetime as dt
from pathlib import Path
import json

import httpx
import pytest

from claunote import actualites as ac, agent, db, main, notifications
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from claunote.pages import actualites as pages_actualites

# Relative à aujourd'hui : le code n'envoie à l'IA que les articles de moins de FRAIS jours (date figée = tests cassés 14 j plus tard)
MAINTENANT = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Veille SIO</title><link>https://ex.fr</link>
<item><title>Faille &lt;b&gt;critique&lt;/b&gt; dans Windows Server</title><link>https://www.ex.fr/a/?utm_source=rss&amp;id=3#haut</link>
  <description>&lt;p&gt;Une &lt;b&gt;CVE&lt;/b&gt; exploitée&lt;/p&gt;&lt;script&gt;x()&lt;/script&gt;</description>
  <pubDate>Wed, 11 Nov 2026 08:00:00 +0000</pubDate></item>
<item><title>Même article relayé</title><link>https://ex.fr/a?id=3</link></item>
<item><title>Lien piégé</title><link>javascript:alert(1)</link></item>
</channel></rss>"""


def test_lire_flux_nettoie_et_deduplique():
    infos, items = ac.lire_flux(RSS.encode(), 1)
    assert infos == {"titre": "Veille SIO", "site": "https://ex.fr"}
    assert [i["cle"] for i in items][:1] == ["ex.fr/a?id=3"]   # sans utm, sans www, sans ancre ni / final
    assert len(items) == 2   # le relais du même lien n'est gardé qu'une fois
    assert items[0]["titre"] == "Faille critique dans Windows Server"
    assert items[0]["extrait"] == "Une CVE exploitée"
    assert items[0]["publie_le"] == dt.datetime(2026, 11, 11, 8, tzinfo=dt.timezone.utc)
    assert items[1]["lien"] == "" and items[1]["cle"].startswith("sans-lien:")   # jamais de javascript:


def test_lire_flux_refuse_une_page_html():
    with pytest.raises(ac.FluxIllisible):
        ac.lire_flux(b"<html><body>Bonjour</body></html>")


def test_reponse_d_un_site_jamais_prise_pour_un_fichier(tmp_path):
    """feedparser ouvre un fichier du serveur quand on lui donne son chemin : un site ne doit pas pouvoir le demander."""
    fichier = tmp_path / "prive.xml"
    fichier.write_text(RSS)
    with pytest.raises(ac.FluxIllisible):
        ac.lire_flux(str(fichier).encode())


def test_liens_mal_formes_ignores():
    assert ac.lien_sur("http://[ex.fr/1") == "" and ac.lien_sur("https://ex.fr/1") == "https://ex.fr/1"
    mauvais = RSS.replace("https://ex.fr/a?id=3", "http://[ex.fr/3").replace(
        "&lt;p&gt;Une", "&lt;img src='http://[ex.fr/i.png'&gt;&lt;img src='/ok.png'&gt;Une")
    _, items = ac.lire_flux(mauvais.encode())
    assert [i["lien"] for i in items] == ["https://www.ex.fr/a/?utm_source=rss&id=3#haut", "", ""]   # les autres restent
    assert items[0]["image"] == "https://www.ex.fr/ok.png"


def test_texte_simple_balises_non_refermees():
    import time
    assert ac.texte_simple("Avant <script>x() <b>suite") == "Avant"
    assert ac.texte_simple("<style>a{}</style>Un <b>texte</b>") == "Un texte"
    debut = time.monotonic()
    for piege in ("<script" * 40_000, "<" * 400_000, "<style>" * 40_000):
        ac.texte_simple(piege)
        ac.IMG.findall(piege.replace("script", "img "))
    assert time.monotonic() - debut < 5   # avant : plus d'une minute


def test_mots_cles_sans_accents_ni_casse():
    assert ac.correspond(["vulnérabilité"], "Deux VULNERABILITES corrigées")
    assert ac.correspond(["CVE"], "La CVE-2026-1234")
    assert ac.correspond(["faille"], "Trois failles corrigées")   # début de mot : le pluriel est trouvé
    assert not ac.correspond(["Java"], "Un café à Jakarta")
    assert not ac.correspond(["SQL"], "Base MySQL")                  # jamais au milieu d'un mot
    assert ac.correspond(["Active Directory"], "Attaque sur un active directory")


class Base:
    def __init__(self, sujets, articles, abonnes=True):
        self.sujets_, self.articles_, self.abonnes = sujets, articles, abonnes
        self.tries, self.notifs, self.annonces = [], [], []

    def brancher(self, monkeypatch):
        monkeypatch.setattr(db, "sujets", lambda **k: self.sujets_)
        monkeypatch.setattr(db, "articles_a_trier", lambda limite=200: [a for a in self.articles_ if a["tri"] == "attente"])
        monkeypatch.setattr(db, "articles_trier", lambda r: self.tries.extend(r))
        monkeypatch.setattr(db, "articles_a_annoncer", lambda: self.articles_)
        self.envoyees = set()
        monkeypatch.setattr(db, "alerte_deja_envoyee", lambda cles, cves, **k: bool(self.envoyees & set(cles)))
        monkeypatch.setattr(db, "articles_annonces", lambda ids: self.annonces.extend(ids))
        monkeypatch.setattr(db, "abonnements_de", lambda compte_id: [{"endpoint": "x"}] if self.abonnes else [])
        self.silencieuses, self.cles = [], set()

        def notifier(cle, titre, corps="", url="/", statut="attente", dans=0):
            if cle in self.cles:
                return False
            self.cles.add(cle)
            (self.notifs if statut == "attente" else self.silencieuses).append((cle, titre, corps, url))
            self.historique.append({"cle": cle, "titre": titre, "corps": corps, "statut": statut,
                                    "cree_le": self.horloge})
            return True
        self.historique, self.horloge = [], MAINTENANT
        monkeypatch.setattr(db, "notifier", notifier)
        monkeypatch.setattr(db, "notifications_par_prefixe", lambda prefixe, heures=72, compte_id=None: [
            h for h in self.historique if h["cle"].startswith(prefixe)])
        self.etat, self.reprises = {}, []
        monkeypatch.setattr(db, "etat_valeur", self.etat.get)
        monkeypatch.setattr(db, "etat_ecrire", lambda k, v: self.etat.update({k: v}))
        monkeypatch.setattr(db, "articles_reprendre", lambda heures: self.reprises.append(heures) or 0)
        monkeypatch.setattr(db, "formations_actuelles", lambda: ["BTS Services informatiques aux organisations"])
        monkeypatch.setattr(db, "alertes_recentes", lambda jours=7: ["fuite-france-travail"])
        monkeypatch.setattr(db, "evenements_recents", lambda jours=3, limite=80: ["fuite-france-travail", "proxmox-9-1"])
        monkeypatch.setattr(ac.local, "reglages", lambda: {"mode": "local_d_abord"})


SUJETS = [{"id": 7, "nom": "Cybersécurité", "description": "Failles", "mots_cles": ["faille", "CVE"], "notifier": True},
          {"id": 9, "nom": "Dev", "description": "", "mots_cles": ["Python"], "notifier": False}]


def article(i, titre, **k):
    return {"id": i, "cle": f"ex.fr/{i}", "titre": titre, "extrait": "", "source": "Ex", "lien": f"https://ex.fr/{i}",
            "publie_le": MAINTENANT - dt.timedelta(hours=1), "cree_le": MAINTENANT, "tri": "attente", "sujets": [],
            "score": None, "pourquoi": None, "flux_notifier": False, **k}


def test_tri_par_l_ia(monkeypatch):
    b = Base(SUJETS, [article(1, "Faille dans Exchange"), article(2, "Promo casques")])
    b.brancher(monkeypatch)
    vus = {}

    def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
        vus.update(tache=tache, prompt=prompt, ids=[json.loads(l)["id"] for l in entree.splitlines()])
        return lire('Voilà : [{"id": 1, "sujets": ["S1", "S9"], "score": 0.9, "resume": "Faille exploitée : patcher",'
                    ' "titre": " « Exchange : faille exploitée, patch disponible »",'
                    ' "alerte": true, "evenement": "Exchange CVE-2026-1"},'
                    ' {"id": 2, "sujets": [], "score": 0.05, "alerte": true, "titre": "Promo"}, {"id": 99, "sujets": ["S1"], "score": 1}]'), "haiku"
    monkeypatch.setattr(agent, "demander", demander)
    assert ac.trier(lambda: True) == 2
    assert vus["tache"] == "actualites" and vus["ids"] == [1, 2] and "S1 — Cybersécurité : Failles" in vus["prompt"]
    # l'IA réutilise l'étiquette d'une information déjà vue (alertes d'abord, sans doublon)
    assert "fuite-france-travail, proxmox-9-1" in vus["prompt"]
    assert b.tries == [{"id": 1, "tri": "ia", "sujets": [7], "score": 0.9, "pourquoi": "Faille exploitée : patcher",
                        "titre_ia": "Exchange : faille exploitée, patch disponible",
                        "alerte": True, "evenement": "exchange-cve-2026-1", "notion": None},
                       {"id": 2, "tri": "ia", "sujets": [], "score": 0.05, "pourquoi": None,   # hors sujet : jamais d'alerte
                        "titre_ia": None, "alerte": False, "evenement": None, "notion": None}]


def test_tri_etiquette_et_notion_meme_sans_alerte(monkeypatch):
    b = Base(SUJETS, [article(1, "Proxmox VE 9.1 est sorti")])
    b.brancher(monkeypatch)
    monkeypatch.setattr(agent, "demander", lambda tache, prompt, cwd, entree=None, timeout=0, lire=None, **k: (lire(
        '[{"id": 1, "sujets": ["S1"], "score": 0.6, "resume": "Nouvelle version", "alerte": false,'
        ' "evenement": "Proxmox 9.1", "notion": " « virtualisation »."}]'), "haiku"))
    ac.trier(lambda: True)
    assert b.tries[0]["evenement"] == "proxmox-9-1" and b.tries[0]["notion"] == "virtualisation"
    assert b.tries[0]["alerte"] is False


def test_tri_sans_claude_attend_puis_mots_cles(monkeypatch):
    recent = article(1, "Faille dans Exchange", cree_le=dt.datetime.now(dt.timezone.utc))
    ancien = article(2, "Python 4 et faille", cree_le=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=4))
    b = Base(SUJETS, [recent, ancien])
    b.brancher(monkeypatch)
    monkeypatch.setattr(agent, "demander", lambda *a, **k: pytest.fail("Claude en pause : pas d'appel"))
    ac.trier(lambda: False)
    # le récent attend le retour de Claude ; celui qui attend depuis 4 h passe aux mots-clés
    assert b.tries == [{"id": 2, "tri": "mots_cles", "sujets": [7, 9], "score": None, "pourquoi": None,
                        "alerte": False, "evenement": None, "notion": None, "titre_ia": None}]


def test_tri_reponse_illisible_repli_mots_cles(monkeypatch):
    b = Base(SUJETS, [article(1, "Faille dans Exchange")])
    b.brancher(monkeypatch)

    def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
        return lire("désolé, je ne peux pas"), "haiku"
    monkeypatch.setattr(agent, "demander", demander)
    ac.trier(lambda: True)
    assert b.tries[0]["tri"] == "mots_cles" and b.tries[0]["sujets"] == [7]


def test_limite_claude_laisse_en_attente(monkeypatch):
    b = Base(SUJETS, [article(1, "Faille")])
    b.brancher(monkeypatch)
    monkeypatch.setattr(agent, "demander", lambda *a, **k: (_ for _ in ()).throw(agent.LimiteAtteinte("limit")))
    with pytest.raises(agent.LimiteAtteinte):   # le worker met Claude en pause
        ac.trier(lambda: True)
    assert b.tries == []


def test_seules_les_alertes_sonnent_une_fois_par_evenement(monkeypatch):
    b = Base(SUJETS, [
        article(1, "Fuite chez France Travail", tri="ia", sujets=[7], score=0.95, alerte=True,
                evenement="fuite-france-travail", pourquoi="43 millions de comptes exposés"),
        article(2, "France Travail piraté", tri="ia", sujets=[7], score=0.9, alerte=True,
                evenement="fuite-france-travail", source="Numerama"),               # même événement, autre site
        article(3, "Faille Exchange", tri="ia", sujets=[7], score=0.85),             # important mais pas une alerte
        article(4, "Python 4", tri="ia", sujets=[9], score=0.95, alerte=True, evenement="python-4"),  # sujet muet
        article(5, "Faille mots-clés", tri="mots_cles", sujets=[7]),                 # sans IA : ne sonne pas
        article(6, "Vieille alerte", tri="ia", sujets=[7], alerte=True, evenement="vieux",
                publie_le=MAINTENANT - dt.timedelta(days=5)),                         # trop vieux
        article(7, "Alerte CERT", tri="ia", sujets=[], score=0.5, source="CERT-FR", flux_notifier=True),
    ])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 2
    assert b.notifs == [
        ("actu-alerte:fuite-france-travail", "🚨 Fuite chez France Travail", "43 millions de comptes exposés (Ex)",
         "/actualites?article=1#a1"),
        ("actu:ex.fr/7", "Alerte CERT", "CERT-FR", "/actualites?article=7#a7")]
    assert sorted(b.annonces) == [1, 2, 3, 4, 5, 6, 7]   # tout est décidé une fois pour toutes


def test_alerte_apparue_apres_coup_sonne_quand_meme(monkeypatch):
    """Cas réel : faille Cisco dans « L'essentiel » sans notification (article déjà décidé avant que l'IA en
    fasse une alerte : relu après un changement de sujet, ou premier relevé d'un nouveau flux Google)."""
    cisco = article(1, "Cisco Expressway : faille critique CVE-2026-76466 exploitée", tri="ia", sujets=[7],
                    score=0.95, alerte=True, evenement="cisco-faille-critique", annonce=True,
                    source="Google Actualités : Réseaux")
    vieux_flux = article(2, "Nouveauté d'un flux suivi", tri="ia", sujets=[], score=0.5, flux_notifier=True,
                         annonce=True)   # déjà décidé : ne resonne pas
    b = Base(SUJETS, [cisco, vieux_flux])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 1
    assert b.notifs[0][0] == "actu-alerte:cve-2026-76466" and b.notifs[0][1].startswith("🚨 Cisco")
    assert b.annonces == []   # rien de neuf à marquer
    # Une fois partie, elle ne repart plus, même relayée par un autre site sous une autre étiquette
    b.envoyees.add("actu-alerte:cve-2026-76466")
    b.articles_.append(article(3, "Cisco corrige la CVE-2026-76466", tri="ia", sujets=[7], score=0.9, alerte=True,
                               evenement="cisco-expressway-cve"))
    b.notifs.clear()
    assert ac.annoncer(MAINTENANT) == 0 and b.notifs == []


def test_cles_alerte_par_cve_sinon_etiquette():
    a = article(1, "Faille CVE-2026-1111 et cve-2026-2222", evenement="fortinet")
    assert ac._cles_alerte(a) == (["actu-alerte:cve-2026-1111", "actu-alerte:cve-2026-2222"],
                                  ["CVE-2026-1111", "CVE-2026-2222"])
    assert ac._cles_alerte(article(2, "Fuite géante", evenement="fuite-x")) == (["actu-alerte:fuite-x"], [])


def test_sans_appareil_rien_ne_sonne_mais_tout_est_note(monkeypatch):
    b = Base(SUJETS, [article(1, "Faille A", tri="ia", sujets=[7], score=0.9, alerte=True)], abonnes=False)
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 0 and b.notifs == [] and b.annonces == [1]


def test_decouvrir_le_flux_d_un_site(monkeypatch):
    import httpx

    def repondre(requete):
        if requete.url.path == "/feed":
            return httpx.Response(200, content=RSS.encode(), headers={"content-type": "application/rss+xml"})
        return httpx.Response(200, text='<html><head><link rel="alternate" type="application/rss+xml" '
                                        'href="/feed" title="RSS"></head></html>')
    client_http = httpx.Client(transport=httpx.MockTransport(repondre))
    url, infos, items = ac.decouvrir("ex.fr", client_http)
    assert url == "https://ex.fr/feed" and infos["titre"] == "Veille SIO" and len(items) == 2


def test_releve_premier_passage_sans_notification(monkeypatch):
    import httpx
    ajouts, maj = [], {}
    monkeypatch.setattr(db, "articles_ajouter", lambda f, items, annonce: ajouts.append((f, len(items), annonce)) or len(items))
    monkeypatch.setattr(db, "flux_maj", lambda i, **k: maj.update(k))
    client_http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=RSS.encode(), headers={"etag": '"v1"'})))
    flux = {"id": 3, "url": "https://ex.fr/feed", "etag": None, "modifie": None, "releve_le": None, "echecs": 0,
            "titre": "", "site": ""}
    assert ac.relever_un(flux, SUJETS, client_http) == 2
    assert ajouts == [(3, 2, True)] and maj["etag"] == '"v1"' and maj["titre"] == "Veille SIO" and maj["erreur"] is None
    # Erreur du site : notée sur le flux, jamais levée
    client_http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert ac.relever_un({**flux, "releve_le": MAINTENANT}, SUJETS, client_http) == 0
    assert maj["erreur"] == "le site répond 404" and maj["echecs"] == 1


def test_flux_sans_fin_borne(monkeypatch):
    lus = []

    class SansFin(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(200):
                lus.append(1)
                yield b"x" * 1_000_000
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=SansFin())))
    with pytest.raises(ac.FluxIllisible, match="trop lourde"):
        ac.decouvrir("https://ex.fr/", c)
    maj = {}
    monkeypatch.setattr(db, "flux_maj", lambda i, **k: maj.update(k))
    flux = {"id": 3, "url": "https://ex.fr/feed", "etag": None, "modifie": None, "releve_le": None, "echecs": 1,
            "titre": "", "site": ""}
    assert ac.relever_un(flux, SUJETS, c) == 0 and "trop lourde" in maj["erreur"]
    assert len(lus) < 50


@pytest.mark.parametrize("adresse", ["http://[x", "http://a..b/", "http://" + "a" * 70 + ".fr/", "https://ex.fr:abc/x"])
def test_adresse_mal_formee_jamais_une_erreur_500(client, monkeypatch, adresse):
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    r = client.post("/actualites/flux", data={"url": adresse})
    assert r.status_code == 200 and "Flux non ajouté" in r.text
    from claunote import article_complet
    assert article_complet.telecharger(adresse) is None and ac.telecharger_image(adresse) is None
    # Dans la liste : notée sur le flux (page Sources), sans arrêter le relevé des autres
    maj = {}
    monkeypatch.setattr(db, "flux_maj", lambda i, **k: maj.update(k))
    flux = {"id": 3, "url": adresse, "etag": None, "modifie": None, "releve_le": None, "echecs": 0, "titre": "", "site": ""}
    with ac._client() as c:
        assert ac.relever_un(flux, SUJETS, c) == 0 and maj["echecs"] == 1 and maj["erreur"]


def test_valeurs_inattendues_sans_erreur_500(client, monkeypatch):
    vues = []
    monkeypatch.setattr(db, "alertes_vues", lambda ids=None: vues.append(ids) or 0)
    assert client.post("/actualites/alertes/vues", data={"ids": "²,4"}).status_code == 200 and vues == [[4]]
    pages = []
    monkeypatch.setattr(db, "articles", lambda vue, s, f, limite, decalage, **k: pages.append(decalage) or ([], 0))
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    assert client.get("/actualites?vue=tout&page=99999999999999999999").status_code == 200
    assert pages[0] < 2 ** 31   # un décalage que PostgreSQL accepte


def test_renommer_un_sujet_avec_un_nom_deja_pris(client, monkeypatch):
    monkeypatch.setattr(db, "sujets", lambda **k: [{**s, "n": 1, "recherche_id": None, "recherche_erreur": None} for s in SUJETS])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    monkeypatch.setattr(db, "sujet_maj", lambda *a, **k: pytest.fail("nom déjà pris"))
    r = client.post("/actualites/sujets/9", data={"nom": "Cybersécurité"})
    assert r.status_code == 200 and "Le sujet « Cybersécurité » existe déjà." in r.text


def test_page_actualites(client, monkeypatch):
    a = {**article(1, "Faille A", tri="ia", sujets=[7], score=0.9, pourquoi="Patch urgent"),
         "lu": False, "favori": False, "noms_sujets": ["Cybersécurité"], "total": 1}
    monkeypatch.setattr(db, "articles", lambda *x, **k: ([a], 1))
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[0], "n": 1, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed",
                                                     "releve_le": MAINTENANT, "sujet": None, "sujet_id": None,
                                                     "notifier": False, "n": 1, "dernier": MAINTENANT,
                                                     "erreur": "le site répond 404", "echecs": 2, "site": ""}])
    r = client.get("/actualites")
    assert r.status_code == 200
    assert "Faille A" in r.text and "Patch urgent" in r.text and 'href="/actualites/1/lire"' in r.text
    assert 'href="https://ex.fr/1"' not in r.text and "Lire ici, sans pub" not in r.text   # lecture sans pub par défaut
    # « Important » : inutile dans « Pour toi », déjà trié par importance ; ailleurs il sert
    assert '<span class="important">' not in r.text and '<span class="important">' in client.get("/actualites?vue=tout").text
    # Podcast ou vidéo : rien à lire, lien direct vers le site
    monkeypatch.setattr(db, "articles", lambda *x, **k: ([{**a, "media": "video", "lien": "https://www.youtube.com/watch?v=x"}], 1))
    assert 'href="https://www.youtube.com/watch?v=x" target="_blank"' in client.get("/actualites").text
    r = client.get("/actualites/sources")
    assert r.status_code == 200 and "Cybersécurité" in r.text and "le site répond 404 (2 fois de suite)" in r.text


def test_ajouter_un_sujet_avec_recherche(client, monkeypatch):
    sujets, flux, appels = [], [], []
    monkeypatch.setattr(db, "sujets", lambda **k: sujets)

    def ajouter(nom, description, mots, notifier):
        sujets.append({"id": 4, "nom": nom, "description": description, "mots_cles": mots, "notifier": notifier,
                       "recherche_id": None})
        return 4
    monkeypatch.setattr(db, "sujet_ajouter", ajouter)
    monkeypatch.setattr(db, "flux_ajouter", lambda url, titre, site, sujet_id=None, notifier=False:
                        flux.append((url, sujet_id)) or 1)
    monkeypatch.setattr(db, "articles_retrier", lambda jours=7: appels.append("retri") or 0)
    r = client.post("/actualites/sujets", data={"nom": "Apple", "mots_cles": "iPhone, iOS ; iphone",
                                                 "recherche": "true", "notifier": "true"}, follow_redirects=False)
    assert r.status_code == 303
    assert sujets[0]["mots_cles"] == ["iPhone", "iOS"]
    assert flux[0][1] == 4 and flux[0][0].startswith("https://news.google.com/rss/search?q=iPhone+OR+iOS")
    assert appels == ["retri"]


def test_ajouter_un_flux_illisible(client, monkeypatch):
    monkeypatch.setattr(ac, "decouvrir", lambda url: (_ for _ in ()).throw(ac.FluxIllisible("aucun flux RSS trouvé")))
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    r = client.post("/actualites/flux", data={"url": "exemple.fr"})
    assert "Flux non ajouté : aucun flux RSS trouvé." in r.text and 'value="exemple.fr"' in r.text


def test_preferences_notifications_gardent_les_actualites(client):
    client.post("/notifications/reglages", data={"heure": "18:00", "silence_debut": "22:00", "silence_fin": "07:30",
                                                 "rappel": "true"}, follow_redirects=False)
    assert json.loads(client.etat["notifications"])["actualites"] is False
    assert notifications.DEFAUT["actualites"] is True


def test_passage_en_sisr_garde_les_sujets_modifies(monkeypatch):
    etat = {"actualites_init": "1"}
    sujets = [{"id": 1, "nom": "Cybersécurité", "description": ac.SUJETS_DEFAUT[0][1]},
              {"id": 2, "nom": "Développement", "description": ac.ANCIENS_DEFAUT["Développement"]},
              {"id": 3, "nom": "Réseaux et systèmes", "description": "Ma version à moi"}]
    retires, ajoutes = [], []
    monkeypatch.setattr(db, "etat_valeur", etat.get)
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: etat.update({k: v}))
    monkeypatch.setattr(db, "sujets", lambda **k: sujets)
    monkeypatch.setattr(db, "sujet_supprimer", retires.append)
    monkeypatch.setattr(db, "sujet_ajouter", lambda nom, d, m: ajoutes.append(nom))
    monkeypatch.setattr(db, "articles_retrier", lambda: 0)
    monkeypatch.setattr(db, "sujet_maj", lambda i, **k: pytest.fail("descriptions déjà modifiées : gardées"))
    flux, suivis = [], [{"id": 9, "url": "https://korben.info/feed/", "site": "https://korben.info", "sujet_id": None,
                         "categorie": ""}]

    def flux_ajouter(url, titre, site, categorie=""):
        flux.append(titre)
        suivis.append({"id": len(suivis) + 10, "url": url, "site": site, "sujet_id": None, "categorie": categorie})
    monkeypatch.setattr(db, "flux_ajouter", flux_ajouter)
    monkeypatch.setattr(db, "flux_liste", lambda **k: suivis)
    ranges = {}
    monkeypatch.setattr(db, "flux_maj", lambda i, **k: ranges.update({i: k["categorie"]}))
    ac.initialiser()
    # nouveaux flux proposés une fois aux installations existantes ; un site déjà suivi (Korben) n'est pas doublé
    assert flux[:3] == ["Numerama", "01net", "Clubic"]
    assert "BleepingComputer" in flux and "Tech Café" in flux and "NAS Compares" in flux
    assert "Korben" not in flux and flux.count("Numerama") == 1 and "Le Monde Informatique" not in flux
    assert ranges == {9: "Tech généraliste"}   # les sources déjà suivies rangées dans leur catégorie
    assert retires == [2]   # « Réseaux et systèmes » a été modifié : gardé
    assert ajoutes == ["Cybersécurité", "Réseaux", "Systèmes et virtualisation"]
    ac.initialiser()        # une seule fois
    assert retires == [2]


# --- Plus intéressant : images, même info regroupée, point du jour, lien avec les cours ----------------

RSS_IMAGES = """<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>T</title>
<item><title>A</title><link>https://ex.fr/a</link><media:thumbnail url="https://cdn.ex.fr/a.jpg"/></item>
<item><title>B</title><link>https://ex.fr/b</link><enclosure url="https://cdn.ex.fr/b.png" type="image/png" length="1"/></item>
<item><title>C</title><link>https://ex.fr/dossier/c</link>
  <description>&lt;img src="https://feeds.feedburner.com/~r/pixel.gif"&gt;&lt;img src="../img/c.webp"&gt;Texte</description></item>
<item><title>D</title><link>https://ex.fr/d</link><enclosure url="https://cdn.ex.fr/d.mp3" type="audio/mpeg" length="1"/></item>
</channel></rss>"""


def test_image_des_articles():
    _, items = ac.lire_flux(RSS_IMAGES.encode())
    assert [i["image"] for i in items] == ["https://cdn.ex.fr/a.jpg", "https://cdn.ex.fr/b.png",
                                          "https://ex.fr/img/c.webp", ""]   # pixel espion et son : ignorés


def carte(i, **k):
    return {**article(i, f"Article {i}", tri="ia", score=0.6, source=f"Site{i}"), "lu": False, "noms_sujets": [],
            "image": "", "notion": None, "evenement": None, "alerte": False, **k}


def test_regrouper_la_meme_information():
    cartes = ac.regrouper([carte(1, evenement="fuite-x", noms_sujets=["Cybersécurité"]),
                           carte(2), carte(3, evenement="fuite-x", alerte=True, score=0.95, lu=True,
                                           image="https://cdn/x.jpg", notion="RGPD")])
    assert [c["id"] for c in cartes] == [1, 2]
    tete = cartes[0]
    assert [x["source"] for x in tete["aussi"]] == ["Site3"]
    assert tete["alerte"] and tete["score"] == 0.95 and not tete["lu"]       # une source pas lue : carte non lue
    assert tete["image_id"] == 3 and tete["notion"] == "RGPD"                 # l'image d'un autre site sert


class Point:
    def __init__(self, monkeypatch, candidats, etat=None):
        self.etat = dict(etat or {})
        self.appels = []
        monkeypatch.setattr(db, "etat_valeur", self.etat.get)
        monkeypatch.setattr(db, "etat_ecrire", lambda k, v: self.etat.update({k: v}))
        monkeypatch.setattr(db, "articles_pour_point", lambda h, s, n: candidats)
        monkeypatch.setattr(db, "formations_actuelles", lambda: [])
        monkeypatch.setattr(ac.local, "reglages", lambda: {"mode": "local_d_abord"})

        def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
            self.appels.append((tache, [json.loads(l)["id"] for l in entree.splitlines()]))
            return lire('{"points": [{"texte": "Fuite chez X : 2 M de comptes.", "ids": [1, 3, 99]},'
                        ' {"texte": "Sans source", "ids": [42]}], "a_retenir": "Révise le RGPD."}'), "opus"
        monkeypatch.setattr(agent, "demander", demander)


def test_point_du_jour(monkeypatch):
    c = [carte(1, alerte=True), carte(3)]
    p = Point(monkeypatch, c)
    assert ac.faire_point(lambda: True, 10_000)
    assert p.appels == [("actualites_point", [1, 3])]
    point = ac.point()
    assert point["points"] == [{"texte": "Fuite chez X : 2 M de comptes.", "ids": [1, 3], "titre": "", "explication": "",
                                "suite": False, "urgent": False, "ajoute_le": 10_000}]   # ids inventés retirés
    assert point["a_retenir"] is None and point["en_bref"] == ""           # ancienne forme : ignorée
    assert point["ids"] == [1, 3] and point["modele"] == "opus"
    assert not ac.faire_point(lambda: True, 10_060)      # rien de neuf : pas de nouvel appel
    c.append(carte(5))
    assert not ac.faire_point(lambda: True, 10_060)      # du neuf, mais le dernier point date d'une minute
    assert ac.faire_point(lambda: True, 10_000 + ac.POINT_TOUTES)
    c.append(carte(6, alerte=True))
    assert ac.faire_point(lambda: True, 10_000 + ac.POINT_TOUTES + 60)   # une alerte : tout de suite
    assert len(p.appels) == 3


def test_point_du_jour_sans_droit_cours(monkeypatch):
    """Un compte sans le droit « Cours » : l'IA ne doit pas écrire « Pour tes cours », et rien n'en est gardé."""
    p = Point(monkeypatch, [carte(1, alerte=True), carte(3)])
    consignes = []

    def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
        consignes.append(prompt)
        return lire('{"points": [{"texte": "Fuite chez X.", "ids": [1]}],'
                    ' "a_retenir": {"notion": "RGPD", "texte": "Déclarer à la CNIL."}}'), "opus"
    monkeypatch.setattr(agent, "demander", demander)
    monkeypatch.setattr(ac, "cours_permis", lambda: False)
    assert ac.faire_point(lambda: True, 10_000)
    assert '"a_retenir" vaut toujours null' in consignes[0] and ac.point()["a_retenir"] is None
    monkeypatch.setattr(ac, "cours_permis", lambda: True)
    p.etat.clear()
    assert ac.faire_point(lambda: True, 20_000)
    assert "vaut toujours null" not in consignes[-1] and ac.point()["a_retenir"]["notion"] == "RGPD"


def test_essentiel_selectif():
    """Rumeur retirée, même histoire = un point, « ! » seulement pour une alerte urgente (2 au plus),
    explications qui sont des conseils vidées, une histoire citée = tous ses articles."""
    groupes = {1: [1, 2], 3: [3], 4: [4], 5: [5], 6: [6]}
    texte = json.dumps({"points": [
        {"titre": "Faille A", "texte": "Exploitée.", "urgent": True,
         "explication": "A est un pare-feu très répandu en entreprise", "ids": [1]},
        {"titre": "Faille A bis", "texte": "Même chose.", "urgent": True, "ids": [2, 1]},
        {"titre": "Fuite B", "texte": "4 M.", "urgent": True, "explication": "Rester vigilant", "ids": [3]},
        {"titre": "Faille C", "texte": "Pas encore exploitée.", "urgent": True,
         "explication": "Appliquer les correctifs dès leur publication", "ids": [4]},
        {"titre": "RSA cassé", "texte": "Rumeur.", "confirme": False, "ids": [5]},
        {"titre": "Faille D", "texte": "Alerte de trop.", "urgent": True, "ids": [6]}]})
    p = ac.lire_point(texte, set(groupes), groupes, alertes={1, 3, 6})
    assert [x["titre"] for x in p["points"]] == ["Faille A", "Fuite B", "Faille C", "Faille D"]
    assert p["points"][0]["ids"] == [1, 2] and p["points"][0]["explication"] == "A est un pare-feu très répandu en entreprise"
    assert [x["urgent"] for x in p["points"]] == [True, True, False, False]   # C sans alerte, D : déjà 2
    assert p["points"][1]["explication"] == "" and p["points"][2]["explication"] == ""   # conseils, pas des explications


def test_histoires_regroupe_la_meme_information():
    c = [carte(1, evenement="fuite-x", alerte=True, sources=2), carte(2, evenement="fuite-x", notion="RGPD"),
         carte(3), carte(4, evenement="fuite-x")]
    h = ac.histoires([{**a, "pourquoi": "", "extrait": "…"} for a in c], 1)
    assert len(h) == 1 and h[0]["ids"] == [1, 2, 4] and h[0]["alerte"] and h[0]["notion"] == "RGPD"
    assert h[0]["sources"] == 3 and h[0]["noms"] == ["Site1", "Site2", "Site4"]


def test_point_du_jour_sans_claude_ni_assez_d_articles(monkeypatch):
    p = Point(monkeypatch, [carte(1), carte(2)])
    assert not ac.faire_point(lambda: False, 10_000) and p.appels == []
    p = Point(monkeypatch, [carte(1)])
    assert not ac.faire_point(lambda: True, 10_000) and p.appels == []


def test_point_pas_encore_lu_garde_au_suivant(monkeypatch):
    """Un point de l'essentiel d'avant dont aucun article n'est lu reste (même au-delà de 5), sauf s'il est repris
    par le nouveau point ou arrivé il y a 48 h ou plus."""
    ancien = json.dumps({"le": 1_000, "ids": [7, 8, 9], "points": [
        {"titre": "Pas lu", "texte": "a", "ids": [7]}, {"titre": "Lu", "texte": "b", "ids": [8]},
        {"titre": "Repris", "texte": "c", "ids": [3]}, {"titre": "Un des deux ouvert", "texte": "e", "ids": [7, 8]},
        {"titre": "Trop vieux", "texte": "d", "ids": [9], "garde": True,
                                                         "ajoute_le": 1_000 - ac.GARDE_MAX}]})
    Point(monkeypatch, [carte(1, alerte=True), carte(3)], {"actualites_point": ancien})
    monkeypatch.setattr(db, "articles_par_ids", lambda ids: [{"id": i, "lu": i == 8} for i in ids])
    assert ac.faire_point(lambda: True, 10_000)
    points = ac.point()["points"]
    assert [p.get("titre") or p["texte"] for p in points] == ["Fuite chez X : 2 M de comptes.", "Pas lu"]
    assert points[0]["ajoute_le"] == 10_000 and not points[0].get("garde")
    assert points[1]["garde"] is True and points[1]["ajoute_le"] == 1_000   # arrivé avec l'ancien point


def test_point_du_jour_illisible_garde_l_ancien(monkeypatch):
    ancien = json.dumps({"le": 1, "ids": [1], "points": [{"texte": "Hier", "ids": [1]}], "a_retenir": ""})
    p = Point(monkeypatch, [carte(1), carte(2)], {"actualites_point": ancien})
    monkeypatch.setattr(agent, "demander", lambda *a, **k: (k["lire"]("pas de JSON"), "opus"))
    assert not ac.faire_point(lambda: True, 50_000)
    assert ac.point()["points"][0]["texte"] == "Hier" and ac.point()["le"] == 1   # son heure à lui : pas rajeuni
    essais = []
    monkeypatch.setattr(agent, "demander", lambda *a, **k: essais.append(1) or (k["lire"]("pas de JSON"), "opus"))
    assert not ac.faire_point(lambda: True, 50_060) and essais == []   # pas de nouvel essai à chaque tour
    assert not ac.faire_point(lambda: True, 50_000 + ac.POINT_TOUTES) and essais == [1]


def _png(cote=100):
    from io import BytesIO

    from PIL import Image
    b = BytesIO()
    Image.new("RGB", (cote * 2, cote), "orange").save(b, "PNG")
    return b.getvalue()


def test_vignette_reduite_et_protegee():
    import httpx

    def repondre(r):
        if r.url.host == "redirige.fr":
            return httpx.Response(302, headers={"location": "http://192.168.1.1/admin.png"})
        if r.url.path == "/svg":
            return httpx.Response(200, content=b"<svg onload='x()'/>", headers={"content-type": "image/svg+xml"})
        if r.url.path == "/html":
            return httpx.Response(200, content=b"<html>", headers={"content-type": "image/png"})
        return httpx.Response(200, content=_png(600), headers={"content-type": "image/png"})
    c = httpx.Client(transport=httpx.MockTransport(repondre))
    public = lambda url: not url.startswith("http://192.168.")   # noqa: E731
    from io import BytesIO

    from PIL import Image
    jpeg = ac.telecharger_image("https://cdn.ex.fr/a.png", c, public)
    with Image.open(BytesIO(jpeg)) as im:
        assert im.format == "JPEG" and max(im.size) == ac.VIGNETTE_COTE
    assert ac.telecharger_image("https://redirige.fr/x.png", c, public) is None   # jamais le réseau local
    assert ac.telecharger_image("https://cdn.ex.fr/svg", c, public) is None
    assert ac.telecharger_image("https://cdn.ex.fr/html", c, public) is None      # pas vraiment une image
    assert ac.telecharger_image("javascript:alert(1)", c, public) is None


def test_hote_public():
    assert not ac._hote_public("http://127.0.0.1/x.png")
    assert not ac._hote_public("http://10.0.0.5/x.png")
    assert not ac._hote_public("http://[::1]/x.png")
    assert not ac._hote_public("http://localhost/x.png")


def test_page_actualites_essentiel_regroupement_et_cours(client, monkeypatch):
    import time
    lignes = [{**carte(1, sujets=[7], score=0.9, pourquoi="2 M de comptes", evenement="fuite-x", notion="RGPD",
                       image="https://cdn/x.jpg", noms_sujets=["Cybersécurité"]), "favori": False, "total": 3},
              {**carte(2, evenement="fuite-x", source="Numerama"), "favori": False, "total": 3},
              {**carte(4, notion="VLAN", pourquoi="Nouveau switch"), "favori": False, "total": 3}]
    monkeypatch.setattr(db, "articles", lambda *x, **k: (lignes, 3))
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[0], "n": 1, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed",
                                                     "releve_le": MAINTENANT}])
    monkeypatch.setattr(db, "recherche", lambda q, limite=30: [{"id": 55, "titre": "TP VLAN", "nom": "tp.pdf"}]
                        if q == "VLAN" else [])
    monkeypatch.setattr(db, "articles_par_ids", lambda ids: [{"id": 1, "titre": "Fuite", "lien": "https://ex.fr/1",
                                                              "lu": False, "alerte": True, "source": "Ex"}])
    client.etat["actualites_point"] = json.dumps({"le": time.time(), "ids": [1], "a_retenir": "Révise le RGPD.",
                                                  "points": [{"texte": "Fuite chez X.", "ids": [1]}]})
    r = client.get("/actualites")
    assert r.status_code == 200
    assert "L'essentiel" in r.text and "Fuite chez X." in r.text
    assert "Pour ton BTS" not in r.text and "Révise le RGPD." not in r.text   # outil pour toutes les formations
    assert r.text.index("Tout marquer comme lu") < r.text.index("Fuite chez X.") < r.text.index('id="a1"')   # réglages dans « ••• »
    assert "Aussi chez" in r.text and ">Numerama</a>" in r.text and r.text.count('id="a2"') == 0   # regroupé
    assert 'href="/doc/55"' in r.text and "VLAN · ton cours" in r.text     # lié à ton cours
    assert 'src="/actualites/1/image"' in r.text
    # Pas de point sur les autres vues
    assert "L'essentiel" not in client.get("/actualites?vue=tout").text


def test_image_d_un_article(client, monkeypatch):
    monkeypatch.setattr(db, "article", lambda i: {"id": i, "image": "https://cdn/x.jpg"} if i == 1 else None)
    monkeypatch.setattr(ac, "vignette", lambda url: b"\xff\xd8jpeg")
    r = client.get("/actualites/1/image")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content == b"\xff\xd8jpeg"
    assert client.get("/actualites/2/image").status_code == 404


# --- Toutes formations, notification du jour ----------------------------------------------

def test_consignes_sans_rien_de_propre_au_bts(monkeypatch):
    for texte in (ac.PROMPT, ac.PROMPT_POINT, *(d for _, d, _ in ac.SUJETS_DEFAUT)):
        assert "BTS" not in texte and "SISR" not in texte
    monkeypatch.setattr(db, "formations_actuelles", lambda: ["Terminale générale"])
    assert "Sa formation : Terminale générale." in ac.prompt(SUJETS)
    monkeypatch.setattr(db, "formations_actuelles", lambda: [])
    assert "Sa formation" not in ac.prompt(SUJETS)   # non renseignée : l'IA se fie aux sujets suivis


def test_descriptions_bts_rendues_neutres_si_intactes(monkeypatch):
    etat, maj = {}, {}
    monkeypatch.setattr(db, "etat_valeur", etat.get)
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: etat.update({k: v}))
    monkeypatch.setattr(db, "sujets", lambda **k: [{"id": 1, "nom": "Réseaux", "description": ac.DESCRIPTIONS_BTS["Réseaux"]},
                                               {"id": 2, "nom": "Systèmes et virtualisation", "description": "À moi"}])
    monkeypatch.setattr(db, "sujet_maj", lambda i, **k: maj.update({i: k["description"]}))
    ac.descriptions_neutres()
    assert maj == {1: ac.SUJETS_DEFAUT[1][1]}   # celle qui a été modifiée est gardée
    ac.descriptions_neutres()
    assert len(maj) == 1


class Quotidien:
    def __init__(self, monkeypatch, etat=None, nouvelles=0):
        self.etat, self.notifs = dict(etat or {}), []
        monkeypatch.setattr(db, "etat_valeur", self.etat.get)
        monkeypatch.setattr(db, "etat_ecrire", lambda k, v: self.etat.update({k: v}))
        monkeypatch.setattr(db, "nb_actualites_nouvelles", lambda: nouvelles)
        monkeypatch.setattr(db, "notifier", lambda *a: self.notifs.append(a) or True)
        monkeypatch.setattr(notifications, "preferences", lambda: {"actualites": True})


def paris(jour, h, m=0):
    return dt.datetime(2026, 11, jour, h, m, tzinfo=notifications.PARIS)


def test_heure_du_jour_apprise_de_tes_lectures(monkeypatch):
    q = Quotidien(monkeypatch)
    assert ac.heure_quotidienne()[0] == ac.QUOTIDIEN_DEFAUT          # pas encore d'habitudes : 7 h 30
    for jour in range(1, 7):
        ac.noter_lecture(paris(jour, 12, 10))
        ac.noter_lecture(paris(jour, 12, 40))                       # même heure, même jour : compté une fois
        if jour % 2:
            ac.noter_lecture(paris(jour, 21))
    assert json.loads(q.etat["actualites_lectures"])["2026-11-01"] == [12, 21]
    heure, pourquoi = ac.heure_quotidienne()
    assert heure == dt.time(12, 0) and "vers 12 h (6 jours sur 6)" in pourquoi
    ac.noter_lecture(paris(30, 8))                                   # plus de 28 jours : oubliés
    assert "2026-11-01" not in json.loads(q.etat["actualites_lectures"])
    q.etat["actualites"] = json.dumps({"quotidien": "18:15"})
    assert ac.heure_quotidienne() == (dt.time(18, 15), "heure choisie")
    q.etat["actualites"] = json.dumps({"quotidien": "non"})
    assert ac.heure_quotidienne()[0] is None


def test_notification_du_jour(monkeypatch):
    point = {"le": paris(20, 6).timestamp(), "ids": [1, 2],
             "points": [{"texte": "Faille FortiOS exploitée.", "ids": [1]}, {"texte": "Fuite chez X.", "ids": [2]},
                        {"texte": "Troisième.", "ids": [2]}]}
    q = Quotidien(monkeypatch, {"actualites_point": json.dumps(point)})
    assert not ac.quotidien(paris(20, 7, 0))                         # avant 7 h 30
    assert ac.quotidien(paris(20, 7, 31))
    assert q.notifs == [("actu-jour:2026-11-20", "📰 L'essentiel : 3 infos du jour",
                         "Faille FortiOS exploitée. · Fuite chez X.", "/actualites")]
    assert not ac.quotidien(paris(20, 9))                            # une seule par jour
    assert not ac.quotidien(paris(21, 11)) and len(q.notifs) == 1    # worker arrêté à l'heure prévue : pas le soir


def test_notification_du_jour_compte_les_points_neufs(monkeypatch):
    """Les points gardés parce que pas lus datent d'avant : ni comptés ni cités comme infos du jour."""
    garde = {"texte": "Vieille info.", "ids": [3], "garde": True, "ajoute_le": paris(19, 6).timestamp()}
    point = {"le": paris(20, 6).timestamp(), "ids": [1, 3], "points": [garde, {"texte": "Fuite chez X.", "ids": [1]}]}
    q = Quotidien(monkeypatch, {"actualites_point": json.dumps(point)})
    assert ac.quotidien(paris(20, 8))
    assert q.notifs[0][1:3] == ("📰 L'essentiel : 1 info du jour", "Fuite chez X.")


def test_notification_du_jour_jamais_avec_un_point_perime(monkeypatch):
    """Claude en échec ce matin : l'essentiel d'il y a 30 h n'est pas annoncé comme celui du jour."""
    p = Point(monkeypatch, [carte(1), carte(2)], {"actualites_point": json.dumps(
        {"le": paris(19, 2).timestamp(), "ids": [9], "points": [{"texte": "Info d'avant-hier", "ids": [9]}]})})
    monkeypatch.setattr(agent, "demander", lambda *a, **k: (k["lire"]("pas de JSON"), "opus"))
    assert not ac.faire_point(lambda: True, paris(20, 7, 45).timestamp())
    q = Quotidien(monkeypatch, p.etat, nouvelles=4)
    assert ac.quotidien(paris(20, 8)) and q.notifs[0][1] == "📰 4 articles pour toi"


def test_notification_du_jour_sans_point(monkeypatch):
    q = Quotidien(monkeypatch, nouvelles=4)
    assert ac.quotidien(paris(20, 8))
    assert q.notifs[0][1] == "📰 4 articles pour toi"
    q = Quotidien(monkeypatch, nouvelles=0)
    assert not ac.quotidien(paris(20, 8)) and q.notifs == []          # rien à dire : rien n'est envoyé


def test_reglage_notification_du_jour(client, monkeypatch):
    client.post("/actualites/reglages", data={"ia": "true", "notifs": "true", "quotidien": "heure", "heure": "06:45"},
                follow_redirects=False)
    assert json.loads(client.etat["actualites"])["quotidien"] == "06:45"
    client.post("/actualites/reglages", data={"quotidien": "heure", "heure": "pas une heure"}, follow_redirects=False)
    assert json.loads(client.etat["actualites"])["quotidien"] == "auto"


def test_flux_jamais_vers_le_reseau_local(monkeypatch):
    """Un flux ajouté par un compte ne peut pas faire lire au serveur une adresse du réseau local, même redirigé."""
    with pytest.raises(ac.FluxIllisible, match="réseau local"):
        ac.decouvrir("http://127.0.0.1:11434/api/tags")
    monkeypatch.setattr(ac, "_hote_public", lambda url: "10.0.0.1" not in url)

    def site(req):
        if req.url.host == "ex.fr":
            return httpx.Response(302, headers={"location": "http://10.0.0.1/admin"})
        return httpx.Response(200, text=RSS)
    c = httpx.Client(transport=httpx.MockTransport(site), follow_redirects=True,
                     event_hooks={"request": [ac._seulement_internet]})
    with pytest.raises(ac.FluxIllisible, match="réseau local"):
        ac.decouvrir("https://ex.fr/flux", c)


def test_easter_egg_vigie(client, monkeypatch):
    a = {**article(1, "Faille A"), "lu": False, "favori": False, "noms_sujets": [], "total": 1}
    monkeypatch.setattr(db, "articles", lambda *x, **k: ([a], 1))
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed",
                                                     "releve_le": MAINTENANT, "sujet": None, "sujet_id": None,
                                                     "notifier": False, "n": 1, "dernier": MAINTENANT,
                                                     "erreur": None, "echecs": 0, "site": ""}])
    r = client.get("/actualites")
    assert '<script src="/static/geste.js?v=' in r.text   # 10 appuis (fichier à part)
    assert "vigie" not in r.text.lower() and "easter" not in r.text.lower()   # rien d'explicite dans la page
    geste = client.get("/static/geste.js").text
    assert "vigie" not in geste and "L2FjdHVhbGl0ZXMvdmlnaWU=" in geste   # adresse encodée
    r = client.get("/actualites/vigie")
    assert r.status_code == 200 and 'href="https://vigie.dix-neuf.ovh"' in r.text and "noindex" in r.text
    assert "frame-src 'self' blob:" in r.headers["content-security-policy"]   # pas d'iframe, CSP inchangée


def test_vigie_debloque_le_style(client):
    from claunote import apparence
    r = client.get("/reglages/apparence")
    assert r.status_code == 200 and 'value="sombre"' in r.text and 'value="vigie"' not in r.text   # pas encore trouvé
    client.post("/reglages/apparence", data={"mode": "sombre", "style": "vigie"})
    r = client.get("/reglages")
    assert 'data-theme="sombre" data-style="claunote"' in r.text   # Vigie refusé tant que l'easter egg n'est pas trouvé
    r = client.get("/actualites/vigie")
    assert "Style Vigie débloqué" in r.text and "Appliquer le style Vigie" in r.text
    assert 'data-theme="sombre" data-style="vigie"' in r.text   # la page cachée est déjà en Vigie sombre
    # Vigie gagne aussi sur la saison choisie : pas de fond d'hiver (flocons, couleurs) sur la page cachée
    client.post("/reglages/apparence", data={"mode": "sombre", "habillage": "hiver"})
    r = client.get("/actualites/vigie")
    assert 'data-saison' not in r.text and "logo-hiver" not in r.text
    assert 'data-saison="hiver"' in client.get("/reglages").text
    client.post("/reglages/apparence", data={"mode": "sombre", "habillage": "claunote"})
    assert "Style Vigie débloqué" not in client.get("/actualites/vigie").text   # une seule fois
    r = client.post("/reglages/apparence", data={"mode": "sombre", "style": "vigie", "suite": "/actualites/vigie"},
                    follow_redirects=False)
    assert r.headers["location"] == "/actualites/vigie"
    r = client.get("/reglages/apparence")
    assert 'data-theme="sombre" data-style="vigie"' in r.text and "/static/logo-vigie.svg" in r.text.replace("-noel.svg", ".svg")
    assert 'value="vigie" checked' in r.text and '<meta name="theme-color" content="#232220">' in r.text
    client.post("/reglages/apparence", data={"mode": "clair", "style": "vigie"})
    r = client.get("/reglages/apparence")
    assert 'data-theme="sombre" data-style="vigie"' in r.text and 'value="clair" checked' in r.text   # Vigie : sombre seulement
    client.post("/reglages/apparence", data={"mode": "clair", "style": "claunote"})
    assert 'data-theme="clair" data-style="claunote"' in client.get("/reglages").text   # le choix revient
    client.post("/reglages/apparence", data={"mode": "nimporte", "style": "claunote"})
    assert apparence.lire({"id": 1})["mode"] == "auto"


def test_logo_vigie_garde_le_papillon():
    import pathlib
    statique = pathlib.Path(main.__file__).parent / "static"
    papillon = lambda f: [l for l in (statique / f).read_text().splitlines() if "<path" in l][0].split(' d="')[1]
    assert papillon("logo.svg") == papillon("logo-vigie.svg")


def test_apparence_suit_le_compte_sur_tous_les_appareils(client, anonyme):
    from fastapi.testclient import TestClient
    client.post("/reglages/apparence", data={"mode": "sombre", "style": "claunote"})
    autre = TestClient(main.app)   # un deuxième appareil, même compte
    autre.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote"})
    r = autre.get("/reglages")
    assert 'data-theme="sombre"' in r.text   # enregistré sur le compte, pas dans le navigateur
    assert "/static/site.js?v=" in r.text   # reprise sans recharger à la main (static/site.js, sorti de base.html) :
    assert "h.dataset.theme !== ici.dataset.theme" in (Path(main.__file__).parent / "static" / "site.js").read_text()


def test_admin_met_son_fil_par_defaut(client, monkeypatch):
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[1], "n": 0, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed", "releve_le": None,
                                                     "sujet": None, "sujet_id": None, "notifier": False, "n": 0,
                                                     "dernier": None, "erreur": None, "echecs": 0, "site": "ex.fr"}])
    r = client.get("/actualites/sources")
    assert "Fil par défaut pour tout le monde" in r.text and "la sélection de départ" in r.text
    r = client.post("/actualites/defaut", data={"depuis": "mon-fil"}, follow_redirects=False)
    assert r.status_code == 303
    p = json.loads(client.etat["actualites_defaut"])
    # Le sujet « Dev » n'avait pas « Me notifier » : activé dans le fil par défaut (alertes urgentes)
    assert p["sujets"][0]["nom"] == "Dev" and p["sujets"][0]["notifier"] is True
    assert [f["url"] for f in p["flux"]] == ["https://ex.fr/feed"] and not p["depart"]
    assert "ton fil, copié le" in client.get("/actualites/sources").text


def test_admin_coupe_le_fil_par_defaut_permanent(client, monkeypatch):
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    assert "Mon fil est le fil par défaut, en permanence" in client.get("/actualites/sources").text
    assert ac.defaut_en_permanence()
    client.post("/actualites/defaut/permanent", data={}, follow_redirects=False)
    assert client.etat["actualites_defaut_permanent"] == "non" and not ac.defaut_en_permanence()
    client.post("/actualites/defaut/permanent", data={"permanent": "true"}, follow_redirects=False)
    assert ac.defaut_en_permanence() and not json.loads(client.etat["actualites_defaut"])["depart"]


# --- Sources de ton lecteur RSS : catégories, podcasts, YouTube, recherche ------------------------------

PODCAST = """<?xml version="1.0"?><rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
<channel><title>Tech Café</title><link>https://techcafe.fr</link>
<item><title>Épisode 400 : Windows 12</title><link>https://techcafe.fr/400</link>
  <enclosure url="https://cdn.ex/400.mp3" type="audio/mpeg" length="1"/><itunes:duration>1:02:03</itunes:duration></item>
</channel></rss>"""
YOUTUBE = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015"
 xmlns:media="http://search.yahoo.com/mrss/"><title>Tech2Tech</title><link rel="alternate" href="https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv"/>
<entry><yt:videoId>xyz</yt:videoId><title>Installer Proxmox 9</title><link rel="alternate" href="https://www.youtube.com/watch?v=xyz"/>
<published>2026-11-20T10:00:00+00:00</published><media:group><media:thumbnail url="https://i.ytimg.com/vi/xyz/hq.jpg"/></media:group></entry>
</feed>"""


def test_episodes_de_podcast_et_videos_youtube():
    _, items = ac.lire_flux(PODCAST.encode())
    assert items[0]["media"] == "audio" and items[0]["media_url"] == "https://cdn.ex/400.mp3" and items[0]["duree"] == 3723
    _, items = ac.lire_flux(YOUTUBE.encode())
    assert items[0]["media"] == "video" and items[0]["image"] == "https://i.ytimg.com/vi/xyz/hq.jpg"
    _, items = ac.lire_flux(RSS.encode())
    assert items[0]["media"] == ""
    assert ac.duree("59:07") == 3547 and ac.duree("3600") == 3600 and ac.duree("n'importe") is None
    assert main._duree_txt(3723) == "1 h 02" and main._duree_txt(1500) == "25 min"


def test_trouver_un_podcast_ou_une_chaine_youtube():
    vus = []

    def repondre(r):
        vus.append(str(r.url))
        if r.url.host == "itunes.apple.com" and r.url.path == "/lookup":
            return httpx.Response(200, json={"results": [{"collectionName": "Tech Café", "feedUrl": "https://feeds.ex/tc2"}]})
        if r.url.host == "itunes.apple.com":
            return httpx.Response(200, json={"results": [
                {"collectionName": "Autre chose", "feedUrl": "https://autre.ex/feed"},
                {"collectionName": "Tech Café", "feedUrl": "https://feeds.ex/techcafe"}]})
        if r.url.host == "feeds.ex":
            return httpx.Response(200, content=PODCAST.encode())
        if r.url.path == "/feeds/videos.xml":
            return httpx.Response(200, content=YOUTUBE.encode())
        if r.url.host == "www.youtube.com":
            assert "SOCS=CAI" in r.headers.get("cookie", "")   # sans la page de consentement
            return httpx.Response(200, text='<html>{"externalId":"UCabcdefghijklmnopqrstuv"}</html>')
        return httpx.Response(404)
    c = httpx.Client(transport=httpx.MockTransport(repondre))
    url, infos, items = ac.decouvrir("podcast:Tech Cafe", c)   # sans accent : retrouvé quand même
    assert url == "https://feeds.ex/techcafe" and items[0]["media"] == "audio"
    url, infos, items = ac.decouvrir("https://podcasts.apple.com/fr/podcast/tech-cafe/id123456", c)
    assert url == "https://feeds.ex/tc2" and "lookup" in vus[-2] and "id=123456" in vus[-2]
    url, infos, items = ac.decouvrir("youtube.com/@Tech2Tech", c)
    assert url == ac.YOUTUBE_FLUX.format("UCabcdefghijklmnopqrstuv") and items[0]["media"] == "video"
    url, *_ = ac.decouvrir("youtube:Tech2Tech Mikaël", c)
    assert "results?search_query=Tech2Tech" in vus[-2] and url.endswith("UCabcdefghijklmnopqrstuv")
    url, *_ = ac.decouvrir("https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv", c)
    assert url.endswith("UCabcdefghijklmnopqrstuv")


def test_releve_d_un_podcast_par_son_nom_puis_reparation(monkeypatch):
    maj, ajouts = {}, []
    monkeypatch.setattr(db, "flux_maj", lambda i, **k: maj.update(k))
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    monkeypatch.setattr(db, "articles_ajouter", lambda f, items, annonce: ajouts.extend(items) or len(items))

    def repondre(r):
        if r.url.host == "itunes.apple.com":
            return httpx.Response(200, json={"results": [{"collectionName": "Tech Café", "feedUrl": "https://feeds.ex/tc"}]})
        if r.url.host == "feeds.ex":
            return httpx.Response(200, content=PODCAST.encode())
        if r.url.path == "/ancien-flux":
            return httpx.Response(404)
        if r.url.path == "/nouveau-flux":
            return httpx.Response(200, content=RSS.encode())
        return httpx.Response(200, text='<link rel="alternate" type="application/rss+xml" href="/nouveau-flux">')
    c = httpx.Client(transport=httpx.MockTransport(repondre))
    flux = {"id": 4, "url": "podcast:Tech Café", "etag": None, "modifie": None, "releve_le": None, "echecs": 0,
            "titre": "Tech Café", "site": "", "sujet_id": None}
    assert ac.relever_un(flux, SUJETS, c) == 1
    assert maj["url"] == "https://feeds.ex/tc" and ajouts[0]["media"] == "audio" and maj["erreur"] is None
    # Le site a changé l'adresse de son flux : retrouvée sur sa page d'accueil, sans erreur
    maj.clear(), ajouts.clear()
    flux = {**flux, "url": "https://ex.fr/ancien-flux", "site": "https://ex.fr/", "titre": "Ex"}
    assert ac.relever_un(flux, SUJETS, c) == 2
    assert maj["url"] == "https://ex.fr/nouveau-flux" and maj["erreur"] is None and maj["echecs"] == 0
    # Pas plus d'une tentative toutes les 6 erreurs
    maj.clear()
    assert ac.relever_un({**flux, "echecs": 1}, SUJETS, c) == 0 and maj["erreur"] == "le site répond 404"


def test_recherche_motifs_et_surlignage():
    assert db.motifs_recherche('Faille "Active Directory" -windows ou sécurité') == (
        ["%faille%", "%active directory%", "%securite%"], ["%windows%"])
    assert db.motifs_recherche("100%_x")[0] == ["%100\\%\\_x%"]
    assert str(main.marquer("La <b>Sécurité</b> des failles", "securite faille")) == \
        "La &lt;b&gt;<mark>Sécurité</mark>&lt;/b&gt; des <mark>faille</mark>s"
    assert str(main.marquer("<i>x</i>", "")) == "&lt;i&gt;x&lt;/i&gt;"


def test_page_recherche_filtres_et_categories(client, monkeypatch):
    a = {**article(1, "Faille critique Fortinet", tri="ia", sujets=[], score=0.9, pourquoi="Mettre à jour FortiOS"),
         "lu": False, "favori": False, "noms_sujets": [], "total": 1, "media": "audio", "media_url": "https://cdn.ex/1.mp3",
         "duree": 1500}
    appels = []
    monkeypatch.setattr(db, "articles", lambda *x, **k: appels.append((x, k)) or ([a], 1))
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [
        {"id": 1, "titre": "Tech Café", "url": "https://feeds.ex/tc", "releve_le": MAINTENANT, "sujet": None, "sujet_id": None,
         "notifier": False, "n": 3, "non_lus": 2, "dernier": MAINTENANT, "erreur": None, "echecs": 0, "site": "",
         "categorie": "Podcast", "media": "audio"},
        {"id": 2, "titre": "IT-Connect", "url": "https://www.it-connect.fr/feed/", "releve_le": MAINTENANT, "sujet": None,
         "sujet_id": None, "notifier": False, "n": 5, "non_lus": 1, "dernier": MAINTENANT, "erreur": None, "echecs": 0,
         "site": "", "categorie": "IT", "media": ""}])
    r = client.get("/actualites?q=fortinet&categorie=Podcast&type=audio&periode=7j&non_lus=1&tri=pertinence")
    assert r.status_code == 200
    (vue, *_), k = appels[-1]
    assert vue == "tout" and k == {"q": "fortinet", "categorie": "Podcast", "media": "audio", "jours": 7, "non_lus": True,
                                   "tri": "pertinence"}
    assert "<mark>Fortinet</mark>" in r.text and "1</strong> résultat pour « fortinet »" in r.text
    assert 'data-audio="https://cdn.ex/1.mp3"' in r.text and "25 min" in r.text
    assert 'href="/actualites?categorie=Podcast"' in r.text and "L'essentiel" not in r.text
    r = client.get("/actualites")
    (vue, *_), k = appels[-1]
    assert vue == "pour_toi" and k["q"] == "" and k["categorie"] is None
    # Le formulaire tel que le navigateur l'envoie sans rien choisir : champs vides = tous, pas d'erreur brute
    r = client.get("/actualites?q=fortinet&categorie=&flux=&type=&periode=&tri=&sujet=&page=&article=")
    assert r.status_code == 200 and "int_parsing" not in r.text
    (vue, sujet, flux, *_), k = appels[-1]
    assert vue == "tout" and sujet is None and flux is None and k["q"] == "fortinet" and k["categorie"] is None \
        and k["media"] is None and k["jours"] is None and k["non_lus"] is False
    r = client.get("/actualites?flux=2&page=abc&non_lus=on")
    assert r.status_code == 200
    (vue, sujet, flux, *_), k = appels[-1]
    assert flux == 2 and k["non_lus"] is True
    assert 'el.disabled = true' in r.text   # les filtres vides ne partent plus dans l'adresse
    r = client.get("/actualites/sources")
    assert r.status_code == 200
    assert r.text.index(">IT<") < r.text.index(">Podcast<") and "</svg> Tech Café" in r.text


def test_ranger_une_source_dans_une_categorie(client, monkeypatch):
    maj = {}
    monkeypatch.setattr(db, "flux_maj", lambda i, **k: maj.update({i: k}))
    r = client.post("/actualites/flux/3/categorie", data={"categorie": "  Sécurité   réseau "}, follow_redirects=False)
    assert r.status_code == 303 and maj == {3: {"categorie": "Sécurité réseau"}}


def test_selection_de_depart_rangee_par_categories():
    p = ac._depart()
    cats = {f["titre"]: f["categorie"] for f in p["flux"]}
    assert cats["BleepingComputer"] == "Sécurité" and cats["4sysops"] == "IT" and cats["Tech Café"] == "Podcast"
    assert cats["Tech2Tech (YouTube)"] == "YouTube" and cats["NAS Compares"] == "NAS" and cats["Linuxtricks"] == "Linux"
    assert len({f["url"] for f in p["flux"]}) == len(p["flux"]) and all(f["categorie"] for f in p["flux"])
    assert ac.categorie_connue("https://www.it-connect.fr/feed") == "IT"
    assert ac.categorie_connue("https://inconnu.ex/feed") == ""


def test_essentiel_renforce(monkeypatch):
    c = [carte(1, alerte=True, sources=3), carte(3)]
    p = Point(monkeypatch, c, {"actualites_point": json.dumps(
        {"le": 9_000, "ids": [1], "points": [{"titre": "Fuite X", "texte": "Hier", "ids": [1]}]})})
    vus = {}

    def demander(tache, prompt, cwd, entree=None, timeout=0, lire=None, **k):
        vus.update(prompt=prompt, entree=[json.loads(l) for l in entree.splitlines()])
        return lire('{"en_bref": "Fuite massive chez X : change ton mot de passe.", "points": [{"titre": "Fuite X",'
                    ' "texte": "2 M de comptes.", "explication": "X est un grand site de vente en ligne", "suite": true, "ids": [1, 3]}],'
                    ' "a_retenir": {"notion": "RGPD", "texte": "Une fuite se déclare à la CNIL sous 72 h."}}'), "opus"
    monkeypatch.setattr(agent, "demander", demander)
    assert ac.faire_point(lambda: True, 9_000 + ac.POINT_TOUTES)
    assert "L'essentiel précédent disait : Fuite X." in vus["prompt"] and vus["entree"][0]["sources"] == 3
    point = ac.point()
    assert point["en_bref"] == "Fuite massive chez X : change ton mot de passe."
    assert point["points"] == [{"titre": "Fuite X", "texte": "2 M de comptes.", "explication": "X est un grand site de vente en ligne",
                                "suite": True, "ids": [1, 3], "urgent": False, "ajoute_le": 9_000 + ac.POINT_TOUTES}]
    assert point["a_retenir"] == {"notion": "RGPD", "texte": "Une fuite se déclare à la CNIL sous 72 h."}
    assert p.appels == []   # demander remplacé


def test_notification_du_jour_en_une_phrase(monkeypatch):
    etat = {"actualites_point": json.dumps({"le": dt.datetime(2026, 11, 25, 6, tzinfo=dt.timezone.utc).timestamp(),
                                            "en_bref": "Une phrase.", "points": [{"texte": "A", "ids": [1]}]})}
    monkeypatch.setattr(db, "etat_valeur", etat.get)
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: etat.update({k: v}))
    monkeypatch.setattr(ac.notifications, "preferences", lambda: {})
    envoyees = []
    monkeypatch.setattr(ac, "notifier", lambda base, titre, corps, url: envoyees.append(corps) or True)
    assert ac.quotidien(dt.datetime(2026, 11, 25, 8, tzinfo=notifications.PARIS))
    assert envoyees == ["Une phrase."]


def test_visite_precedente(monkeypatch):
    etat = {}
    monkeypatch.setattr(db, "etat_valeur", etat.get)
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: etat.update({k: v}))
    assert ac.visite(maintenant=1_000) is None                         # première visite
    assert ac.visite(maintenant=1_600) is None                         # 10 min après : même visite
    assert ac.visite(maintenant=1_600 + ac.VISITE_PAUSE + 1).timestamp() == 1_600   # nouvelle visite
    assert ac.visite(noter=False, maintenant=99_999).timestamp() == 1_600           # rafraîchissement : rien ne bouge
    assert ac.visite(maintenant=1_600 + ac.VISITE_PAUSE + 60).timestamp() == 1_600  # toujours la même visite


def test_regrouper_compte_les_sources_et_le_nouveau():
    depuis = MAINTENANT - dt.timedelta(minutes=5)
    cartes = ac.regrouper([carte(1, evenement="x", cree_le=MAINTENANT - dt.timedelta(hours=2)),
                           carte(2, evenement="x", cree_le=MAINTENANT), carte(3, evenement="x", source="Site1"),
                           carte(4, cree_le=MAINTENANT - dt.timedelta(hours=1))], depuis)
    assert [(c["id"], c["sources"], c["ids"], c["nouveau"]) for c in cartes] == [(1, 2, [1, 2, 3], True), (4, 1, [4], False)]


def test_page_coup_d_oeil(client, monkeypatch):
    import time
    appels = {}
    lignes = [{**carte(1, sujets=[7], score=0.9, pourquoi="2 M de comptes", evenement="fuite-x",
                       titre_ia="Fuite chez X : 2 millions de comptes", cree_le=dt.datetime.now(dt.timezone.utc)),
               "favori": False, "total": 2, "titre": "Vous ne devinerez jamais qui s'est fait pirater"},
              {**carte(2, evenement="fuite-x", source="Numerama"), "favori": False, "total": 2}]

    def articles(*x, **k):
        appels.update(k)
        return lignes, 2
    monkeypatch.setattr(db, "articles", articles)
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed", "releve_le": MAINTENANT}])
    monkeypatch.setattr(db, "recherche", lambda q, limite=30: [{"id": 55, "titre": "Cours RGPD", "nom": "rgpd.pdf"}]
                        if q == "RGPD" else [])
    monkeypatch.setattr(db, "articles_par_ids", lambda ids: [
        {"id": 1, "titre": "Fuite", "lien": "https://ex.fr/1", "lu": False, "alerte": True, "source": "Ex",
         "cree_le": dt.datetime.now(dt.timezone.utc)},
        {"id": 2, "titre": "Fuite", "lien": "https://nu.fr/2", "lu": False, "alerte": False, "source": "Numerama",
         "cree_le": MAINTENANT}])
    monkeypatch.setattr(db, "tendances", lambda: [{"notion": "RGPD", "n": 4, "sources": 3, "avant": 0, "alerte": False}])
    monkeypatch.setattr(db, "actualites_depuis", lambda depuis, limite=5: {
        "nouveaux": 5, "alertes": 1, "histoires": 3, "non_lus": 5,
        "a_la_une": [{"id": 1, "titre": "x", "titre_ia": "Fuite chez X", "lien": "https://ex.fr/1", "alerte": True,
                      "lu": False, "source": "Ex", "sources": 2},
                     {"id": 9, "titre": "y", "titre_ia": "Proxmox 9.1 est sorti", "lien": "https://ex.fr/9", "alerte": False,
                      "lu": False, "source": "Ex", "sources": 1, "evenement": "proxmox"}]})
    client.etat["actualites_visite"] = json.dumps({"derniere": time.time() - 3 * 86400, "precedente": None})
    client.etat["actualites_point"] = json.dumps({
        "le": time.time(), "ids": [1, 2], "en_bref": "Grosse fuite chez X.",
        "points": [{"titre": "Fuite X", "texte": "2 M de comptes.", "explication": "X est un grand site de vente en ligne", "ids": [1, 2]}],
        "a_retenir": {"notion": "RGPD", "texte": "Déclarer à la CNIL sous 72 h."}})
    r = client.get("/actualites")
    assert r.status_code == 200 and appels["tri"] == "importance"
    t = r.text
    assert "<strong>+5</strong> depuis ta visite" in t and 'id="depuis"' not in t   # dans l'en-tête de L'essentiel
    assert "30 s de lecture" not in t and 'class="recherche-actu" method="get" action="/actualites" role="search" hidden' in t
    assert "Grosse fuite chez X." in t and "<strong>Fuite X</strong>" in t and '<p class="texte-point">2 M de comptes.</p>' in t
    # Forme : icône de genre (fuite) au lieu du numéro, point repliable au toucher, « En bref » avec temps de lecture
    assert 'class="genre-point fuite" title="Fuite ou cyberattaque' in t and 'class="titre-point" aria-expanded="false"' in t
    assert "1 point · lu en 10 s" in t
    assert '<p class="explication">X est un grand site de vente en ligne</p>' in t and "À faire" not in t and "2 sources" in t
    assert "Pour tes cours · RGPD" in t and 'href="/doc/55"' in t
    assert "Aussi pendant ton absence" in t and "Proxmox 9.1 est sorti" in t   # parti 3 jours
    assert 'data-lu="1" title="x"' not in t                                 # déjà dans L'essentiel : pas répété
    assert "Ça monte" in t and "q=RGPD&amp;periode=24h" in t
    assert "Fuite chez X\u00a0: 2 millions de comptes" in t and "Titre d'origine : Vous ne devinerez jamais" in t
    assert 'data-histoire="1"' in t and "Le plus important d'abord" in t and 'data-affichage="titres"' in t
    assert t.index("Grosse fuite chez X.") < t.index("Aussi pendant ton absence") < t.index("Ça monte") < t.index('id="a1"')
    # « Le plus récent » choisi : gardé dans les pages suivantes
    client.get("/actualites?vue=pour_toi&tri=recents")
    assert appels["tri"] == "recents"
    client.get("/actualites?vue=tout")
    assert appels["tri"] == "recents"
    # Sans le droit « Cours » : pas de « Pour tes cours » ni de lien vers un cours
    monkeypatch.setattr(ac, "cours_permis", lambda: False)
    t = client.get("/actualites").text
    assert "Grosse fuite chez X." in t and "Pour tes cours" not in t and 'href="/doc/55"' not in t
    # Point d'avant pas encore lu : gardé et signalé, parti dès sa lecture ou 48 h après son arrivée
    def avec_garde(ajoute_le):
        client.etat["actualites_point"] = json.dumps({"le": time.time(), "ids": [1], "points": [
            {"titre": "Fuite X", "texte": "2 M de comptes.", "ids": [1]},
            {"titre": "Faille Y", "texte": "Corrigée.", "ids": [2], "garde": True, "ajoute_le": ajoute_le}]})
        return client.get("/actualites").text
    t = avec_garde(time.time() - 30 * 3600)
    assert "<strong>Faille Y</strong>" in t and "Pas encore lu · d" in t and "2 points · " not in t
    # … à part, dans un bloc replié sous ceux du jour
    assert "Pas encore lus · 1<" in t and '<details class="anciens">' in t
    assert t.index("<strong>Fuite X</strong>") < t.index('<details class="anciens">') < t.index("<strong>Faille Y</strong>")
    assert "<strong>Faille Y</strong>" not in avec_garde(time.time() - 49 * 3600)
    monkeypatch.setattr(db, "articles_par_ids", lambda ids: [
        {"id": i, "titre": "F", "lien": f"https://ex.fr/{i}", "lu": i == 2, "alerte": False, "source": "Ex",
         "cree_le": MAINTENANT} for i in ids])
    t = avec_garde(time.time() - 3600)
    assert "<strong>Fuite X</strong>" in t and "<strong>Faille Y</strong>" not in t
    assert '<details class="anciens">' not in t   # plus rien à montrer : pas de bloc vide


def _page_essentiel(client, monkeypatch, point, lus=()):
    monkeypatch.setattr(db, "articles", lambda *x, **k: ([], 0))
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    monkeypatch.setattr(db, "articles_par_ids", lambda ids: [
        {"id": i, "titre": "F", "lien": f"https://ex.fr/{i}", "lu": i in lus, "alerte": False, "source": "Ex",
         "cree_le": MAINTENANT} for i in ids])
    client.etat["actualites_point"] = json.dumps(point)
    return client.get("/actualites").text


def test_essentiel_point_garde_part_des_un_article_lu(client, monkeypatch):
    """Un point gardé part dès qu'UN de ses articles est lu ; un point du jour n'est grisé que si tous le sont."""
    import time
    point = {"le": time.time(), "ids": [1, 2, 3, 4], "points": [
        {"titre": "Du jour", "texte": "a", "ids": [1, 2]},
        {"titre": "Gardé entamé", "texte": "b", "ids": [2, 3], "garde": True, "ajoute_le": time.time() - 3600},
        {"titre": "Gardé intact", "texte": "c", "ids": [3, 4], "garde": True, "ajoute_le": time.time() - 3600}]}
    t = _page_essentiel(client, monkeypatch, point, lus=(2,))
    assert "Gardé entamé" not in t and "Gardé intact" in t and "Pas encore lus · 1<" in t
    assert t[:t.index("<strong>Du jour")].rsplit("<li class=", 1)[1].split('"')[1].split() == ["repliable"]   # pas « lu »


def test_essentiel_perime_sans_la_phrase_du_jour(client, monkeypatch):
    """Plus de 36 h : il ne reste que les points gardés, sans la phrase, le compte ni la notion du jour d'alors."""
    import time
    le = time.time() - ac.POINT_AFFICHE - 60
    point = {"le": le, "ids": [1, 2], "en_bref": "Grosse journée.", "a_retenir": {"notion": "RGPD", "texte": "72 h."},
             "points": [{"titre": "Périmé", "texte": "a", "ids": [1]},
                        {"titre": "Pas lu", "texte": "b", "ids": [2], "garde": True, "ajoute_le": time.time() - 40 * 3600}]}
    t = _page_essentiel(client, monkeypatch, point)
    assert "<strong>Pas lu</strong>" in t and "<strong>Périmé</strong>" not in t
    assert "Grosse journée." not in t and "Pour tes cours" not in t and "lu en" not in t
    t = _page_essentiel(client, monkeypatch, {**point, "le": time.time()})   # le même, frais : tout y est
    assert "Grosse journée." in t and "Pour tes cours" in t and "1 point · lu en" in t   # le gardé n'est pas compté


def test_essentiel_points_gardes_sans_plafond(client, monkeypatch):
    import time
    t = _page_essentiel(client, monkeypatch, {"le": time.time(), "ids": [1], "points": [
        {"titre": f"Gardé {i}", "texte": "x", "ids": [i], "garde": True, "ajoute_le": time.time() - 3600} for i in range(1, 31)]})
    assert "Pas encore lus · 30<" in t and all(f"<strong>Gardé {i}</strong>" in t for i in range(1, 31))


def test_histoire_lue(client, monkeypatch):
    monkeypatch.setattr(db, "histoire_lue", lambda i: [i, 8])
    assert client.post("/actualites/3/histoire-lue").json() == {"ok": True, "ids": [3, 8]}


def test_alerte_lue_reste_marquee_dans_l_essentiel():
    from pathlib import Path
    css = Path(ac.__file__).with_name("templates").joinpath("actualites.html").read_text()
    assert ".essentiel li.lu::before" not in css and ".essentiel li.lu:not(.alerte)::before" in css


def test_haut_de_page_allege(client, monkeypatch):
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[0], "n": 1, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed", "releve_le": MAINTENANT,
                                                     "categorie": "Linux", "non_lus": 44, "sujet_id": None}])
    t = client.get("/actualites").text
    # une seule rangée : Pour toi / Tout / Favoris, sujets et catégories repliés, sans compteurs
    assert '<details class="menu-actions sujets-actu"' in t and ">Linux</a>" in t and ">Linux<span" not in t
    assert t.index(">Pour toi</a>") < t.index(">Tout</a>") < t.index(">Favoris</a>") < t.index(">Failles</a>") < t.index("<summary>Sujets")
    # Une seule loupe : celle de l'en-tête ouvre la recherche des articles (plus de bouton « Chercher » en double)
    assert 'class="icone-entete" aria-label="Rechercher" data-ouvrir-recherche' in t
    assert "class=\"petit\" data-ouvrir-recherche" not in t and 'placeholder="Rechercher dans Actualités…"' in t
    assert '<form class="recherche-actu" method="get" action="/actualites" role="search" hidden>' in t
    t = client.get(f"/actualites?sujet={SUJETS[0]['id']}").text
    assert 'class="actif" aria-current=true>Cybersécurité</a>' in t and "Sujet : <strong>Cybersécurité</strong>" in t and '<form class="recherche-actu" method="get" action="/actualites" role="search">' in t
    # Ailleurs, la loupe garde la recherche globale
    t = client.get("/reglages").text
    assert "data-ouvrir-recherche" not in t and 'placeholder="Rechercher partout…"' in t


def _fil(client, monkeypatch, lignes, sujets=()):
    monkeypatch.setattr(db, "articles", lambda *x, **k: ([dict(a) for a in lignes], len(lignes)))
    monkeypatch.setattr(db, "sujets", lambda **k: list(sujets))
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed", "releve_le": MAINTENANT}])


def _ranges(page: str) -> tuple[list[int], list[int]]:
    """(articles dans la liste, articles repliés dans « Déjà lus »)."""
    import re
    liste, _, lus = page.partition('<details class="carte deja-lus">')
    return tuple([int(i) for i in re.findall(r'<li id="a(\d+)"', x)] for x in (liste, lus))


def test_deja_lus_replies_en_bas_de_pour_toi(client, monkeypatch):
    """Lus en arrivant : repliés. Restent en place l'alerte, le favori, l'article d'une notification, et ce qui est déjà
    affiché quand la page se met à jour toute seule. Ailleurs (Tout, Favoris, recherche, sujet, page 2) : rien n'est replié."""
    base = {"favori": False, "lu": True}
    _fil(client, monkeypatch, [{**carte(1), **base, "lu": False}, {**carte(2), **base}, {**carte(3), **base, "alerte": True},
                               {**carte(4), **base, "favori": True}, {**carte(5), **base}], [SUJETS[0]])
    t = client.get("/actualites").text
    assert _ranges(t) == ([1, 3, 4], [2, 5]) and "Déjà lus · 2<" in t
    assert _ranges(client.get("/actualites?article=5").text) == ([1, 3, 4, 5], [2])
    r = client.get("/actualites", headers={"X-Rafraichir": "1", "X-En-Place": "1,2,,x,99999999999999999999"})
    assert _ranges(r.text) == ([1, 2, 3, 4], [5])
    for adresse in ("?vue=tout", "?vue=favoris", "?q=faille", "?non_lus=1", f"?sujet={SUJETS[0]['id']}", "?page=2"):
        assert _ranges(client.get("/actualites" + adresse).text) == ([1, 2, 3, 4, 5], []), adresse


def test_tout_est_lu(client, monkeypatch):
    _fil(client, monkeypatch, [{**carte(i), "favori": False, "lu": True} for i in (1, 2)])
    t = client.get("/actualites").text
    assert _ranges(t) == ([], [1, 2]) and ">Tout est lu</h2>" in t and "Rien d'important pour toi" not in t
    assert '<details class="menu-actions sujets-actu"' not in t   # ni sujet, ni catégorie, ni tendance : pas de menu vide


def test_menu_actualites_selon_l_onglet(client, monkeypatch):
    _fil(client, monkeypatch, [{**carte(1), "favori": False}])
    t = client.get("/actualites").text
    for attendu in ('hx-post="/actualites/relever"', "tri=recents", 'data-affichage="titres"', 'action="/actualites/tout-lu"',
                    'href="/actualites/sources"', "Raccourcis clavier", 'aria-current=page>Pour toi'):
        assert attendu in t, attendu
    t = client.get("/actualites?vue=tout").text
    assert "tri=recents" not in t and 'name="vue" value="tout"' in t and 'role="search" hidden' in t   # la loupe l'ouvre
    assert 'action="/actualites/tout-lu"' not in client.get("/actualites?vue=favoris").text
    t = client.get("/actualites?q=vlan").text   # un filtre : aucun onglet ouvert, la recherche reste ouverte
    assert "aria-current=page>Tout" not in t and 'role="search">' in t
    t = client.get("/actualites/failles").text
    assert "aria-current=page>Failles" in t and 'hx-post="/actualites/relever"' in t and 'href="/actualites/sources"' in t
    assert "data-affichage" not in t and '<details class="carte parc">' in t and "tes produits passent en tête" in t


def test_sources_en_onglets(client, monkeypatch):
    """Sources et sujets : quatre volets en onglets (Pour tous : admin seulement), explications repliées."""
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[0], "n": 1, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed", "releve_le": None,
                                                     "sujet": None, "sujet_id": None, "notifier": False, "n": 0,
                                                     "dernier": None, "erreur": None, "echecs": 0, "site": "ex.fr"}])
    t = client.get("/actualites/sources").text
    for cle in ("sujets", "flux", "reglages", "defaut"):
        assert f'<section class="volet" data-volet="{cle}">' in t and f'href="#{cle}" data-volet="{cle}"' in t
    assert 'data-volet-defaut="sujets"' in t and t.count('<details class="aide-repliee"><summary>Comment ça marche') >= 1
    assert "Tu es admin : choisis" not in t


def test_cache_des_vignettes_borne(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(ac, "VIGNETTES", tmp_path)
    for n in range(5):
        f = tmp_path / f"{n}.jpg"
        f.write_bytes(b"x" * 100)
        os.utime(f, (1000 + n, 1000 + n))
    assert ac.elaguer_vignettes(1000) == 0
    assert ac.elaguer_vignettes(300) == 3     # les plus anciennes, jusqu'à 80 % de la limite
    assert sorted(p.name for p in tmp_path.iterdir()) == ["3.jpg", "4.jpg"]


def test_image_ratee_retentee_au_bout_d_une_heure(tmp_path, monkeypatch):
    import os
    import time
    monkeypatch.setattr(ac, "VIGNETTES", tmp_path)
    reponses = [None, b"\xff\xd8jpeg"]   # coupure passagère, puis site revenu
    monkeypatch.setattr(ac, "telecharger_image", lambda url: reponses.pop(0))
    url = "https://img.fr/coupure.jpg"
    assert ac.vignette(url) is None and ac.vignette(url) is None and len(reponses) == 1   # pas à chaque affichage
    avant = time.time() - ac.VIGNETTE_ECHEC - 1
    os.utime(ac._fichier_vignette(url), (avant, avant))
    assert ac.vignette(url) == b"\xff\xd8jpeg"


def test_vignettes_preparees_apres_le_releve(tmp_path, monkeypatch):
    """Le worker prépare les vignettes des nouveaux articles : la page les sert du cache, sans attendre les sites."""
    monkeypatch.setattr(ac, "VIGNETTES", tmp_path)
    ac._fichier_vignette("https://img.fr/deja.jpg").write_bytes(b"x")
    monkeypatch.setattr(db, "images_recentes", lambda limite: ["https://img.fr/deja.jpg", "https://img.fr/1.jpg",
                                                               "https://img.fr/2.jpg"])
    vues = []
    monkeypatch.setattr(ac, "telecharger_image", lambda url: vues.append(url) or b"\xff\xd8jpeg")
    assert ac.prechauffer_vignettes() == 2
    assert sorted(vues) == ["https://img.fr/1.jpg", "https://img.fr/2.jpg"]
    assert ac.vignette("https://img.fr/1.jpg") == b"\xff\xd8jpeg" and len(vues) == 2   # ensuite : depuis le cache


# --- Pop-up des alertes urgentes sur les autres pages ---------------------------------------------------

def _alerte_pop(monkeypatch, vues):
    maintenant = dt.datetime.now(dt.timezone.utc)
    alertes = [{"id": 7, "titre": "Faille FortiOS", "titre_ia": "Fortinet : faille critique exploitée", "pourquoi": "Patcher <vite>",
                "evenement": "fortios", "publie_le": maintenant, "source": "CERT-FR"},
               {"id": 8, "titre": "FortiOS encore", "titre_ia": None, "pourquoi": None, "evenement": "fortios",
                "publie_le": maintenant, "source": "Next"},
               {"id": 9, "titre": "Fuite France Travail", "titre_ia": None, "pourquoi": None, "evenement": None,
                "publie_le": maintenant, "source": "Numerama"}]
    monkeypatch.setattr(db, "alertes_a_montrer", lambda: alertes)
    monkeypatch.setattr(db, "alertes_vues", lambda ids=None: vues.append(ids) or 1)
    monkeypatch.setattr(db, "sujets", lambda **k: [])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])


def _donnees_pop(html):
    debut = html.index('id="maj-alerte-urgente" class="maj">') + len('id="maj-alerte-urgente" class="maj">')
    return json.loads(html[debut:html.index("</script>", debut)])


def test_pop_up_alerte_sur_les_autres_pages(client, monkeypatch):
    vues = []
    _alerte_pop(monkeypatch, vues)
    r = client.get("/bibliotheque")
    a = _donnees_pop(r.text)
    assert a["id"] == 7 and a["ids"] == [7, 8, 9] and a["titre"] == "Fortinet : faille critique exploitée"
    assert a["autres"] == 1   # deux reprises du même événement = une seule autre alerte
    assert a["url"] == "/actualites?article=7#a7" and a["source"] == "CERT-FR"
    assert "Patcher <vite>" not in r.text   # texte de l'IA échappé dans la page (le script le pose en textContent)
    assert vues == []          # simplement affichée dans la page : pas encore « vue »
    # Sur Actualités : pas de pop-up, et toutes les alertes sont vues (sauf le rafraîchissement invisible)
    r = client.get("/actualites")
    assert _donnees_pop(r.text) is None and vues == [None]
    client.get("/actualites", headers={"X-Rafraichir": "1"})
    assert vues == [None]
    # Le pop-up montré : ces alertes ne surgissent plus
    r = client.post("/actualites/alertes/vues", data={"ids": "7,8,x,9"})
    assert r.json()["ok"] and vues[-1] == [7, 8, 9]


def test_pop_up_alerte_sans_alerte_ni_base(client, monkeypatch):
    monkeypatch.setattr(db, "alertes_a_montrer", lambda: [])
    assert _donnees_pop(client.get("/agenda").text) is None
    def panne():
        raise RuntimeError("base coupée")
    monkeypatch.setattr(db, "alertes_a_montrer", panne)
    r = client.get("/bibliotheque")
    assert r.status_code == 200 and _donnees_pop(r.text) is None

def test_essentiel_un_lien_par_site_et_total_plafonne():
    a = [{"id": 1, "source": "Google"}, {"id": 2, "source": "Le Monde"}, {"id": 3, "source": "Google"}]
    assert [x["id"] for x in pages_actualites._un_par_source(a)] == [1, 2]
    assert pages_actualites._total_actu(42, 1) == "42"
    assert pages_actualites._total_actu(pages_actualites.PAR_PAGE_ACTU + db.PLAFOND_TOTAL, 1) == "plus de 1 000"


def test_fuite_tres_reprise_devient_urgente():
    """Fuite à la BRED (2026-12-02) : aucun article seul marqué alerte par le tri, mais 7 sites en parlent et
    l'IA du point la juge urgente → « ! » et ses articles passent en alerte. Reprise par 2 sites : pas assez."""
    groupes = {1: [1, 2, 3], 4: [4], 5: [5, 6]}
    texte = json.dumps({"points": [
        {"titre": "Fuite à la BRED", "texte": "Confirmée, appli suspendue.", "urgent": True, "ids": [1, 4]},
        {"titre": "Fuite Y", "texte": "Petite.", "urgent": True, "ids": [5]}]})
    p = ac.lire_point(texte, set(groupes), groupes, alertes=set(), sources={1: 7, 4: 1, 5: 2})
    assert [x["urgent"] for x in p["points"]] == [True, False]
    assert p["escalade"] == [1, 2, 3]                     # l'histoire la plus reprise seulement, pas la 4
    p = ac.lire_point(texte, set(groupes), groupes, alertes={4}, sources={1: 7})
    assert p["points"][0]["urgent"] and p["escalade"] == []   # déjà une alerte : rien à changer


def test_point_urgent_tres_repris_passe_en_alerte(monkeypatch):
    c = [carte(i, evenement="fuite-bred", sources=4) for i in (1, 2, 3)] + [carte(4)]
    p = Point(monkeypatch, c)
    alertes = []
    monkeypatch.setattr(db, "articles_alerter", alertes.extend)
    monkeypatch.setattr(agent, "demander", lambda *a, **k: (k["lire"](json.dumps({"points": [
        {"titre": "Fuite BRED", "texte": "Confirmée.", "urgent": True, "ids": [1]},
        {"titre": "Autre", "texte": "Rien.", "ids": [4]}]})), "opus"))
    assert ac.faire_point(lambda: True, 50_000)
    assert alertes == [1, 2, 3] and ac.point()["points"][0]["urgent"]
    assert "escalade" not in ac.point()


def test_essentiel_refait_avant_la_notification_du_matin(monkeypatch):
    """Le point a 2 h (pas encore 3 h) : refait quand même juste avant 7 h 30, pour ne pas raconter la veille."""
    c = [carte(1), carte(2)]
    p = Point(monkeypatch, c)
    veille = paris(20, 5, 20).timestamp()
    assert ac.faire_point(lambda: True, veille)
    c.append(carte(3))
    assert not ac.faire_point(lambda: True, paris(20, 6, 40).timestamp())   # 6 h 40 : trop tôt
    assert ac.faire_point(lambda: True, paris(20, 7, 25).timestamp())       # 7 h 25 : refait
    assert len(p.appels) == 2
    p.etat["actualites_quotidien"] = "actu-jour:2026-11-20"
    c.append(carte(4))
    assert not ac.faire_point(lambda: True, paris(20, 8, 40).timestamp())   # notification partie : rythme normal


def test_limite_de_claude_ne_saute_pas_la_notification_du_jour(monkeypatch):
    fait = []
    monkeypatch.setattr(ac, "_origine", lambda: True)
    monkeypatch.setattr(ac, "suivre_le_fil_admin", lambda: None)

    def trier(_):
        raise agent.LimiteAtteinte("limite")
    monkeypatch.setattr(ac, "trier", trier)
    monkeypatch.setattr(ac, "annoncer", lambda: fait.append("annoncer"))
    monkeypatch.setattr(ac, "faire_point", lambda _: fait.append("point"))
    monkeypatch.setattr(ac, "quotidien", lambda: fait.append("quotidien"))
    with pytest.raises(agent.LimiteAtteinte):
        ac._tour_compte(lambda: True)
    assert fait == ["annoncer", "quotidien"]              # pas de nouvel appel à Claude pour le point


def test_avis_officiel_d_agence_urgent():
    """Alerte de la NSA sur le post-quantique (2026-12-04) : un avis officiel qui demande d'agir tout de suite sur
    le chiffrement est une alerte, et une « suite » très reprise jugée urgente prend le « ! »."""
    for consigne in (ac.PROMPT, ac.PROMPT_POINT):
        assert "NSA" in consigne and "ANSSI" in consigne and "chiffrement" in consigne
    groupes = {1: [1, 2, 3, 4]}
    texte = json.dumps({"points": [{"titre": "Post-quantique", "texte": "Cloudflare avance sa migration.",
                                    "urgent": True, "suite": True, "ids": [1]}]})
    p = ac.lire_point(texte, set(groupes), groupes, alertes=set(), sources={1: 4})
    assert p["points"][0]["urgent"] and p["points"][0]["suite"] and p["escalade"] == [1, 2, 3, 4]


def test_regrouper_etiquettes_proches_et_titres_quasi_identiques():
    """RapidFuzz : même histoire étiquetée autrement d'un lot d'IA à l'autre, ou sans étiquette mais même titre."""
    cartes = ac.regrouper([
        carte(1, evenement="fuite-free-mobile-clients", titre="Free Mobile : fuite de données de 19 millions de clients"),
        carte(2, evenement="clients-free-mobile-fuite", titre="Autre titre"),
        carte(3, titre="Free Mobile : fuite de données de 19 millions de clients !"),
        carte(4, evenement="faille-chrome", titre="Chrome corrige une faille exploitée"),
        carte(5, titre="Free Mobile : fuite de données de 19 millions de clients", source="Site1"),  # même site
    ])
    assert [c["id"] for c in cartes] == [1, 4, 5]
    assert cartes[0]["ids"] == [1, 2, 3] and cartes[0]["sources"] == 3


def test_regrouper_ne_melange_pas_deux_informations():
    cartes = ac.regrouper([carte(1, evenement="faille-chrome-zero-day"), carte(2, evenement="faille-firefox-zero-day"),
                           carte(3, titre="Patch Tuesday de décembre : 60 failles corrigées"),
                           carte(4, titre="Patch Tuesday de novembre : 90 failles corrigées")])
    assert len(cartes) == 4


# --- Une histoire = une seule alerte (Anto : « 4 notifications urgentes sur le même événement ») ----------------

def _alerte(i, titre, evenement, score=0.9, **k):
    return article(i, titre, tri="ia", sujets=[7], score=score, alerte=True, evenement=evenement, **k)


def test_meme_fuite_sous_quatre_etiquettes_ne_sonne_qu_une_fois(monkeypatch):
    b = Base(SUJETS, [
        _alerte(1, "Fuite de données chez Free : des abonnés touchés", "fuite-free", score=0.95),
        _alerte(2, "Free confirme une cyberattaque", "free-cyberattaque", source="Numerama"),
        _alerte(3, "Free Mobile piraté : les données de clients en vente", "free-mobile-piratage", source="01net"),
        _alerte(4, "Cyberattaque chez l'opérateur Free", "cyberattaque-operateur-free", source="Clubic"),
        _alerte(5, "Faille critique Cisco ASA CVE-2026-5555 exploitée", "cisco-asa"),   # autre histoire : sonne
    ])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 2
    assert [t for _, t, _, _ in b.notifs] == ["🚨 Fuite de données chez Free : des abonnés touchés",
                                              "🚨 Faille critique Cisco ASA CVE-2026-5555 exploitée"]
    assert len(b.silencieuses) == 3   # notées (pour reconnaître la suite), sans sonner
    # Tour suivant (les alertes restent candidates 2 jours) : rien de plus, rien de renoté
    assert ac.annoncer(MAINTENANT) == 0 and len(b.notifs) == 2 and len(b.silencieuses) == 3


def test_une_seule_suite_si_l_info_change_vraiment(monkeypatch):
    b = Base(SUJETS, [_alerte(1, "Fuite de données chez Free", "fuite-free")])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 1
    # Dans l'heure : même un fait nouveau attend (les premiers sites se répètent)
    b.articles_.append(_alerte(2, "Free : 19 millions d'abonnés touchés", "free-abonnes", source="Numerama"))
    assert ac.annoncer(MAINTENANT + dt.timedelta(minutes=20)) == 0
    # Deux heures après, une nouvelle source qui ne dit rien de neuf : silence
    b.articles_.append(_alerte(3, "Fuite chez Free : ce que l'on sait", "fuite-free-2", source="Clubic"))
    b.articles_.remove(b.articles_[1])
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=2)) == 0
    # Puis une vraie nouveauté (l'ampleur) : UNE suite
    b.articles_.append(_alerte(4, "Free : 19 millions d'abonnés touchés", "free-ampleur", source="01net"))
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=3)) == 1
    assert b.notifs[-1][0] == "actu-alerte:suite:fuite-free" and b.notifs[-1][1].startswith("🚨 Suite : Free")
    # Une autre nouveauté ensuite (confirmation) : notée, plus de son
    b.articles_.append(_alerte(5, "Free confirme la fuite", "free-confirme", source="Le Monde"))
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=5)) == 0 and len(b.notifs) == 2


def test_cve_differentes_meme_editeur_deux_histoires(monkeypatch):
    b = Base(SUJETS, [_alerte(1, "Cisco : faille CVE-2026-1111 exploitée", "cisco-faille"),
                      _alerte(2, "Cisco : faille CVE-2026-2222 exploitée", "cisco-faille-2")])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 2


def test_jour_charge_les_alertes_en_trop_sonnent_ensemble(monkeypatch):
    """Au-delà de ALERTES_JOUR histoires, rien ne passe sous silence : une seule notification nomme les autres
    (Anto, 2026-12-24 : « manque de notif » un jour chargé)."""
    noms = ["Darty", "Qonto", "Ikea", "Leclerc", "Sumeria", "Crosscall", "Patagonia"]
    b = Base(SUJETS, [_alerte(i, f"Fuite de données chez {n}", f"fuite-{n.lower()}", score=0.85)
                      for i, n in enumerate(noms, 1)]
             + [_alerte(9, "Avis ANSSI : couper les VPN Ivanti", "anssi-ivanti", score=0.92)])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == ac.ALERTES_JOUR + 1
    titres = [t for _, t, _, _ in b.notifs]
    assert titres[0] == "🚨 Avis ANSSI : couper les VPN Ivanti" and titres[-1] == "🚨 3 autres alertes"
    assert b.notifs[-1][2] == "Fuite de données chez Sumeria · Fuite de données chez Crosscall · Fuite de données chez Patagonia"
    # Une autre une heure après : gardée, puis envoyée seule, avec son vrai titre, même si aucun article n'arrive
    b.articles_.append(_alerte(10, "Fuite de données chez Speedo", "fuite-speedo", score=0.85))
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=1)) == 0
    b.articles_.clear()
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=2)) == 0
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=3)) == 1
    assert b.notifs[-1][1] == "🚨 Fuite de données chez Speedo"
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=9)) == 0   # rien en attente : rien


def test_au_dela_du_plafond_les_tres_graves_sonnent_a_part(monkeypatch):
    b = Base(SUJETS, [_alerte(i, f"Fuite chez {n}", f"fuite-{n.lower()}", score=0.95)
                      for i, n in enumerate(["Darty", "Qonto", "Ikea", "Leclerc", "Sumeria", "Crosscall"], 1)])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 6 and b.silencieuses == []


def test_alerte_exige_un_score_de_0_8():
    r = ac.lire_reponse('[{"id": 1, "sujets": ["S1"], "score": 0.7, "alerte": true, "evenement": "x"},'
                        ' {"id": 2, "sujets": ["S1"], "score": 0.85, "alerte": true, "evenement": "y"}]',
                        {1, 2}, {"S1": 7})
    assert r[1]["alerte"] is False and r[2]["alerte"] is True


# --- Une seule suite par histoire, même éclatée en plusieurs alertes (Anto, 2026-12-14 : 4 « Suite » Bercy) ------

def test_histoire_eclatee_en_deux_alertes_ne_donne_qu_une_suite(monkeypatch):
    """Deux alertes déjà parties pour la même affaire sous des mots sans rapport (« ministère de l'Économie »,
    « Bercy, Trésor ») : chacune avait droit à sa suite, et chaque nouveau site en relançait une. Une seule."""
    b = Base(SUJETS, [_alerte(1, "Cyberattaque contre le ministère de l'Économie", "cyberattaque-ministere-economie"),
                      _alerte(2, "Bercy : le Trésor public visé", "bercy-tresor", source="Numerama")])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 2
    b.articles_ = [
        _alerte(3, "Bercy annonce une nouvelle cyberattaque visant le Trésor et deux ministères",
                "bercy-cyberattaque-tresor", source="Google Actualités : Cybersécurité",
                pourquoi="Bercy confirme une nouvelle cyberattaque visant le Trésor : 3 millions de dossiers"),
        _alerte(4, "Ministère de l'Économie : 3 millions de comptes exposés", "ministere-economie-fuite", source="01net"),
        _alerte(5, "Trésor public et ministère de l'Économie : l'attaque exploitée par un groupe russe",
                "tresor-economie-attaque", source="Clubic"),
    ]
    b.horloge = MAINTENANT + dt.timedelta(hours=3)
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=3)) == 1
    b.articles_ = [_alerte(6, "Bercy : le ministère de l'Économie corrige après l'attaque, 4 millions touchés",
                           "bercy-economie-correctif", source="Le Monde")]
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=6)) == 0
    assert sum(t.startswith("🚨 Suite") for _, t, _, _ in b.notifs) == 1


def test_confirmation_sans_doute_avant_n_est_pas_du_neuf(monkeypatch):
    """« Bercy confirme une cyberattaque » alors que la cyberattaque était déjà annoncée comme un fait : rien de neuf."""
    b = Base(SUJETS, [_alerte(1, "Cyberattaque contre Bercy", "cyberattaque-bercy")])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 1
    b.articles_.append(_alerte(2, "Bercy confirme une cyberattaque", "bercy-cyberattaque", source="Le Monde"))
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=2)) == 0
    # Mais une fuite d'abord « présumée » puis confirmée : c'est une vraie suite
    b = Base(SUJETS, [_alerte(1, "Fuite présumée chez Free", "fuite-free")])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 1
    b.articles_.append(_alerte(2, "Free confirme la fuite", "free-fuite", source="Le Monde"))
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=2)) == 1


def test_au_plus_une_suite_qui_sonne_par_jour(monkeypatch):
    """Filet de sécurité : deux histoires différentes ne relancent pas chacune une « Suite » le même jour."""
    b = Base(SUJETS, [_alerte(1, "Fuite présumée chez Free", "fuite-free"),
                      _alerte(2, "Faille Exchange CVE-2026-7777", "exchange")])
    b.brancher(monkeypatch)
    assert ac.annoncer(MAINTENANT) == 2
    b.articles_ += [_alerte(3, "Free confirme la fuite", "free-fuite", source="Le Monde"),
                    _alerte(4, "Faille Exchange exploitée", "exchange-exploit", source="01net")]
    assert ac.annoncer(MAINTENANT + dt.timedelta(hours=2)) == 1
    assert len(b.silencieuses) >= 1


def test_genre_et_temps_de_lecture_des_points():
    g = lambda titre, texte="": ac.genre_point({"titre": titre, "texte": texte})[0]  # noqa: E731
    assert g("Fuite France Travail", "43 millions de personnes, faille exploitée") == "fuite"   # fuite d'abord
    assert g("Faille FortiOS", "CVE-2026-1 activement exploitée") == "faille"
    assert g("Panne Microsoft 365") == "panne"
    assert g("Claude 6 annoncé", "Anthropic publie un modèle") == "ia"
    assert g("RGPD : amende record") == "loi"
    assert g("Wi-Fi 8 validé") == "reseau"
    assert g("Proxmox VE 9.1", "Nouvelle version du serveur") == "systeme"
    assert g("Rentrée", "Calendrier") == "info"
    # Le 31/12 : une étincelle d'IA sur un avis de la NSA, une icône d'article sur une fuite et sur des sites coupés
    assert g("NSA : remplacer DSA, Diffie-Hellman", "L'agence demande le post-quantique, une IA l'a cassé") == "securite"
    assert g("Caisse d'Épargne : IBAN exposés") == g("Caisse d'Épargne", "Vol de données chez un prestataire") == "fuite"
    assert g("France Titres, impôts coupés", "Les démarches en ligne sont suspendues") == "panne"
    assert ac.secondes_de_lecture(["un deux"]) == 10 and ac.secondes_de_lecture(["mot " * 230]) == 60


def test_ponctuation_jamais_seule_en_debut_de_ligne():
    from claunote import main
    assert main.typo("Impôts coupés : méfiez-vous « vite » !") == "Impôts coupés\u00a0: méfiez-vous «\u00a0vite\u00a0»\u00a0!"
    assert main.typo("10:30, a:b et 5 €") == "10:30, a:b et 5\u00a0€" and main.typo(None) == ""


def test_marquer_ne_coupe_pas_les_codes_html():
    from claunote import main
    assert str(main.marquer("Droit & économie", "am")) == "Droit &amp; économie"
    assert str(main.marquer("L'été < l'hiver", "lt été")) == "L&#x27;<mark>été</mark> &lt; l&#x27;hiver"
    assert str(main.marquer("R&D <b>", "r&d")) == "<mark>R&amp;D</mark> &lt;b&gt;"


# --- Bonjour la fuite, et reprise après une pause de Claude (Anto, 2026-12-24 : « un peu trop calme ») ----------

def _flux_fuites(*fuites_):
    items = "".join(f"<item><title><![CDATA[{rond} {nom}]]></title>"
                    f"<link><![CDATA[https://bonjourlafuite.eu.org/#{nom}-{jour:%Y-%m-%d}]]></link>"
                    f"<pubDate>{jour:%a, %d %b %Y} 00:00:00 +0000</pubDate>"
                    f"<description><![CDATA[<ul><li>Nom, prénom</li><li>Adresse email</li></ul>]]></description></item>"
                    for rond, nom, jour in fuites_)
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>C’est qui qui a fuité</title>'
            f"<link>https://bonjourlafuite.eu.org/</link>{items}</channel></rss>").encode()


def test_bonjour_la_fuite_un_article_par_fuite():
    _, items = ac.lire_flux(_flux_fuites(("🟢", "Darty", MAINTENANT), ("🟠", "Celinni", MAINTENANT), ("🟢", "W3C", MAINTENANT)))
    assert [i["titre"] for i in items] == ["Fuite de données chez Darty", "Fuite revendiquée, non confirmée, chez Celinni",
                                           "Fuite de données chez W3C"]
    assert len({i["cle"] for i in items}) == 3   # l'ancre seule change : pas un seul article pour toute la liste
    assert items[0]["extrait"] == (f"Fuite confirmée, datée du {MAINTENANT:%d/%m/%Y}. "
                                   "Données touchées : Nom, prénom, Adresse email.")
    assert [ac.fuites.confirmee(i) for i in items] == [True, False, True]
    assert ac.par_mots_cles([{"id": 1, "nom": "x", "mots_cles": ["fuite de données"]}], items[0]) == [1]


def test_fuite_ajoutee_en_retard_prend_l_heure_du_releve():
    recente, archive = MAINTENANT - dt.timedelta(days=7), MAINTENANT - dt.timedelta(days=200)
    _, items = ac.lire_flux(_flux_fuites(("🟢", "Darty", recente), ("🟢", "Vieille", archive)))
    ac.fuites.dater_arrivee(items, MAINTENANT)
    assert items[0]["publie_le"] == MAINTENANT and items[1]["publie_le"].date() == archive.date()


def test_fuite_recensee_compte_toujours_assez_mais_pas_une_revendication():
    sujets = [{"id": 7, "nom": "Cybersécurité", "mots_cles": ["fuite de données"]}]
    _, (sure, doute) = ac.lire_flux(_flux_fuites(("🟢", "Speedo", MAINTENANT), ("🟠", "Celinni", MAINTENANT)))
    verdict = {"score": 0.3, "sujets": [], "alerte": True}
    assert ac._fuite_recensee(sure, verdict, sujets) == {"score": ac.POINT_SEUIL, "sujets": [7], "alerte": True}
    assert ac._fuite_recensee(doute, verdict, sujets)["alerte"] is False
    assert ac._fuite_recensee(article(1, "Fuite de données chez X"), verdict, sujets) is verdict


def test_petites_fuites_du_jour_en_une_seule_histoire():
    def fuite(i, nom, **k):
        return {**carte(i, titre=f"Fuite de données chez {nom}", evenement=f"fuite-{nom.lower()}", **k),
                "cle": f"bonjourlafuite.eu.org/#{nom}", "pourquoi": "", "extrait": "…"}
    presse = {**carte(9, titre="Ikea piraté", evenement="fuite-ikea"), "pourquoi": "", "extrait": "…"}
    h = ac.histoires([fuite(1, "Darty", alerte=True), fuite(2, "Speedo"), fuite(3, "Crosscall"), fuite(4, "Ikea"), presse], 10)
    assert [x["ids"] for x in h] == [[2, 3], [1], [4, 9]]   # une alerte ou une fuite reprise par la presse reste à part
    assert h[0]["titre"] == "2 autres fuites de données confirmées" and "Speedo, Crosscall" in h[0]["resume"]


def test_claude_revenu_les_articles_ranges_sans_ia_sont_retries(monkeypatch):
    b = Base(SUJETS, [])
    b.brancher(monkeypatch)
    ac.trier(lambda: False)
    assert b.reprises == []                    # Claude encore en pause : on attend
    ac.trier(lambda: True)
    ac.trier(lambda: True)
    assert b.reprises == [ac.REPRISE_HEURES]   # une fois, pas à chaque tour


def test_essentiel_jusqu_a_sept_points():
    points = [{"titre": f"Sujet {i}", "texte": f"Fait numéro {i}", "ids": [i]} for i in range(1, 11)]
    assert len(ac.lire_point(json.dumps({"points": points}), set(range(1, 11)))["points"]) == ac.POINTS_MAX == 7
