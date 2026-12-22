"""Garder la main sur l'appli : confirmations dans l'interface, message après chaque action, Récemment supprimés."""
import json
import re
from pathlib import Path
from urllib.parse import unquote

from claunote import db, main, supprimes
from tests.test_site import anonyme, client  # noqa: F401  (mêmes fausses données que les tests HTTP)

TEMPLATES = Path(__file__).parent.parent / "claunote" / "templates"
JS = (Path(__file__).parent.parent / "claunote" / "static" / "controle.js").read_text()


def _fait(r):
    m = re.search(r"claunote_fait=([^;]*)", r.headers.get("set-cookie", ""))
    return json.loads(unquote(m.group(1).strip('"'))) if m else None


def test_plus_aucune_fenetre_du_navigateur():
    """confirm() affiche l'adresse du site dans une fenêtre grise : toutes les confirmations passent par la feuille."""
    fautifs = [p.name for p in TEMPLATES.glob("*.html") if re.search(r"(?<![\w.])confirm\(", p.read_text())]
    assert not fautifs, fautifs
    assert "statique('controle.js')" in (TEMPLATES / "base.html").read_text()


def test_feuille_jamais_action_destructrice_par_defaut():
    assert "non.focus()" in JS and 'e.target === d) d.close("non")' in JS
    # Le bouton Annuler du message n'envoie que vers nos propres adresses d'annulation
    assert r"/^\/supprimes\/\d+\/restaurer$/" in JS


def test_message_par_defaut_apres_une_action(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "archiver", lambda revisions=(), campagnes=(): None)
    monkeypatch.setattr(db, "revision", lambda i: {"id": i, "statut": "pret", "campagne_id": None})
    r = client.post("/revision/5/archiver", follow_redirects=False)
    assert r.status_code == 303 and _fait(r) == {"t": "Archivé", "a": None}
    # Requête htmx : la page ne change pas, pas de message pour la suivante
    r = client.post("/revision/5/archiver", headers={"HX-Request": "true"}, follow_redirects=False)
    assert _fait(r) is None


def test_pas_de_second_message_si_la_page_a_deja_le_sien(client):  # noqa: F811
    r = client.post("/notifications/reglages", data={}, follow_redirects=False)
    assert r.status_code == 303 and "message=" in r.headers["location"] and _fait(r) is None


def test_page_recemment_supprimes_et_restauration(client, monkeypatch):  # noqa: F811
    import datetime as dt
    maintenant = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(supprimes, "liste", lambda: [
        {"id": 4, "genre": "note", "titre": "VLAN", "le": maintenant - dt.timedelta(days=29), "nb": 3,
         "jours_restants": 1, "genre_affiche": "Note"},
        {"id": 3, "genre": "revision", "titre": "", "le": maintenant, "nb": 9, "jours_restants": 30,
         "genre_affiche": "Fiche"}])
    page = client.get("/supprimes").text
    assert "VLAN" in page and "part demain" in page and "encore 30 j" in page
    assert 'action="/supprimes/4/restaurer"' in page and 'data-confirmer="Supprimer « VLAN » pour de bon ?' in page
    assert "Réglages</a> › Mes données" in page and '<a href="/supprimes" class="actif" aria-current=page>' in page
    monkeypatch.setattr(supprimes, "restaurer", lambda sid: "/notes/12")
    r = client.post("/supprimes/4/restaurer", follow_redirects=False)
    assert r.headers["location"] == "/notes/12" and _fait(r)["t"].startswith("Restauré")

    def deja(sid):
        raise LookupError
    monkeypatch.setattr(supprimes, "restaurer", deja)
    r = client.post("/supprimes/4/restaurer", follow_redirects=False)
    assert r.headers["location"].startswith("/supprimes?erreur=")
    monkeypatch.setattr(supprimes, "liste", lambda: [])
    assert "Rien de supprimé" in client.get("/supprimes").text


def test_reglages_mene_aux_elements_supprimes(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(supprimes, "nombre", lambda: 2)
    page = client.get("/reglages").text
    assert 'href="/tes-donnees"' in page and "2 supprimés à remettre" in page
    assert 'href="/supprimes"' in client.get("/tes-donnees").text


def test_conversation_supprimee_se_remet(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "conversation", lambda i: {"id": i, "titre": "OSPF ?"})
    vu = []
    monkeypatch.setattr(supprimes, "mettre_de_cote", lambda genre, titre, ids: vu.append((genre, titre, ids)) or 6)
    r = client.post("/demander/2/supprimer", follow_redirects=False)
    assert vu == [("conversation", "OSPF ?", [("conversations", 2)])]
    assert _fait(r) == {"t": "Conversation supprimée", "a": "/supprimes/6/restaurer"}
    assert main.COOKIE_FAIT == "claunote_fait"
