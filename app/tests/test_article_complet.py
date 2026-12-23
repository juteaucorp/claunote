"""Lecture sans pub (Trafilatura, ouverte par défaut depuis Actualités) : texte complet sans pub, cache, refus du réseau local, page de lecture."""
import pytest

from claunote import article_complet, db
from tests.test_site import anonyme, client  # noqa: F401

PAGE = ("<html><head><title>Fuite chez Free</title><meta name='author' content='Camille Martin'></head><body>"
        "<nav>Accueil Actus Abonnez-vous</nav><div class='pub'>PUBLICITÉ</div><article><h1>Fuite chez Free</h1>"
        + "".join(f"<p>Paragraphe {i} : les données de 19 millions de clients ont été volées par un pirate qui "
                  f"les revend en ligne depuis le jour {i}.</p>" for i in range(5))
        + "<p>Le RSSI conseille de <b>changer son mot de passe</b>.</p><script>alert(1)</script></article>"
        "<footer>Mentions légales</footer></body></html>")


@pytest.fixture(autouse=True)
def dossier(tmp_path, monkeypatch):
    monkeypatch.setattr(article_complet, "DOSSIER", tmp_path / "articles")


def test_extraire_garde_le_texte_principal():
    a = article_complet.extraire(PAGE, "https://exemple.fr/fuite")
    assert "19 millions de clients" in a["texte"] and "**changer son mot de passe**" in a["texte"]
    assert "PUBLICITÉ" not in a["texte"] and "Mentions légales" not in a["texte"] and "alert" not in a["texte"]
    assert a["titre"] == "Fuite chez Free" and not a["texte"].startswith("# ")   # titre pas répété
    assert article_complet.extraire("<html><body><p>Trop court.</p></body></html>") is None


def test_depeche_reprise_par_plusieurs_sites_toujours_lisible():
    for i in range(6):
        assert "19 millions de clients" in article_complet.extraire(PAGE, f"https://site{i}.fr/fuite")["texte"]


def test_lire_garde_en_cache_succes_et_echec(monkeypatch):
    appels = []
    monkeypatch.setattr(article_complet, "telecharger", lambda url, client=None: appels.append(url) or PAGE)
    assert "19 millions" in article_complet.lire("https://exemple.fr/a")["texte"]
    assert "19 millions" in article_complet.lire("https://exemple.fr/a")["texte"]
    monkeypatch.setattr(article_complet, "telecharger", lambda url, client=None: appels.append(url) or None)
    assert article_complet.lire("https://exemple.fr/b") is None
    assert article_complet.lire("https://exemple.fr/b") is None   # pas retenté avant 1 h
    assert appels == ["https://exemple.fr/a", "https://exemple.fr/b"]


def test_jamais_le_reseau_local():
    for url in ("http://127.0.0.1:8000/etat", "http://localhost/", "http://192.168.1.1/", "javascript:alert(1)",
                "file:///etc/passwd"):
        assert article_complet.telecharger(url) is None, url


def test_page_lire_ici(client, monkeypatch):
    a = {"id": 7, "lien": "https://exemple.fr/fuite", "titre": "Fuite", "titre_ia": None, "flux_id": 1}
    monkeypatch.setattr(db, "article", lambda i: a if i == 7 else None)
    monkeypatch.setattr(article_complet, "telecharger", lambda url, client=None: PAGE)
    r = client.get("/actualites/7/lire")
    assert r.status_code == 200 and "19 millions de clients" in r.text and "<strong>changer son mot de passe</strong>" in r.text
    assert "<script>alert" not in r.text and "PUBLICITÉ" not in r.text and "exemple.fr" in r.text
    assert 'href="https://exemple.fr/fuite" target="_blank"' in r.text and "Lire l'article d'origine" in r.text
    assert client.get("/actualites/8/lire").status_code == 404
    monkeypatch.setattr(article_complet, "telecharger", lambda url, client=None: None)
    a["lien"] = "https://exemple.fr/autre"
    r = client.get("/actualites/7/lire")
    assert r.status_code == 200 and "pas pu être récupéré" in r.text and 'href="https://exemple.fr/autre"' in r.text


def test_temps_de_lecture_progression_et_extrait(client, monkeypatch):
    assert article_complet.minutes_de_lecture("") == 1 and article_complet.minutes_de_lecture("mot " * 1150) == 5
    a = {"id": 7, "lien": "https://exemple.fr/fuite", "titre": "Fuite [maj]", "titre_ia": None, "flux_id": 1}
    monkeypatch.setattr(db, "article", lambda i: a if i == 7 else None)
    monkeypatch.setattr(article_complet, "telecharger", lambda url, client=None: PAGE)
    r = client.get("/actualites/7/lire")
    assert "min de lecture" in r.text and 'class="progression-lecture"' in r.text and 'id="extrait-note"' in r.text
    ajouts = []
    monkeypatch.setattr(db, "ajouter_a_note_titree", lambda titre, m: ajouts.append((titre, m)) or 42)
    r = client.post("/notes/extrait", data={"article": "7", "texte": "  19 millions\n de clients  "})
    assert r.status_code == 200 and r.json() == {"id": 42, "url": "/notes/42"}
    titre, morceau = ajouts[0]
    assert titre == "Extraits d'articles"
    assert morceau.startswith("> 19 millions de clients\n\n— [Fuite (maj)](https://exemple.fr/fuite) · exemple.fr · ")
    assert client.post("/notes/extrait", data={"article": "8", "texte": "x"}).status_code == 404
    assert client.post("/notes/extrait", data={"article": "7", "texte": "   "}).status_code == 400
