"""Faille du bandeau de panne (2026-12-10) : son lien menait chaque compte à la page Serveur (État) et son bouton
« Réessayer » passait cadenas fermé chez l'admin. Désormais : Serveur et « Réessayer » réservés à l'admin, toujours
sous cadenas ; les autres comptes voient une phrase neutre, sans lien ni bouton."""
import pytest

from claunote import comptes, db, main, verrou
from tests.test_comptes_pages import _creer, _inviter
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from tests.test_verrou import NAV, _bon, chiffrement_factice, verrouille  # noqa: F401
from tests.conftest import patcher_site

LIMITE = ("Limite de ton forfait Claude atteinte : l'IA reprend vers 16 h 41.", "Rien n'est perdu.", True)


@pytest.fixture
def en_pause(monkeypatch):
    patcher_site(monkeypatch, "bandeau_service", lambda: LIMITE)
    monkeypatch.setattr(db, "bilan_ia", lambda *a, **k: [])


@pytest.fixture
def invite(verrouille, monkeypatch):
    monkeypatch.setattr(verrou, "ACTIF", False)
    c, _ = _creer(_inviter(verrouille))
    monkeypatch.setattr(verrou, "ACTIF", True)
    return c


def _bandeau(page: str) -> str:
    return page.split('id="maj-bandeau"')[1].split("</div></div>")[0]


def test_invite_bandeau_neutre_sans_lien_ni_bouton(invite, en_pause):
    b = _bandeau(invite.get("/bibliotheque").text)
    assert "en pause pour le moment" in b
    assert "/etat" not in b and "/claude/reessayer" not in b and "<button" not in b
    assert "forfait" not in b and "16 h 41" not in b   # ni l'état du forfait de l'admin


def test_invite_ni_serveur_ni_reessayer(invite, en_pause):
    for chemin in ("/etat", "/etat/ressources", "/etat/sauvegardes", "/analyses", "/mise-a-jour"):
        r = invite.get(chemin, headers=NAV, follow_redirects=False)
        assert r.status_code == 403, chemin
        assert "<strong>Worker</strong>" not in r.text and "Quel modèle pour quoi" not in r.text, chemin
    assert db.etat_valeur("claude_sonde") is None
    r = invite.post("/claude/reessayer", headers={"HX-Request": "true"})
    assert r.status_code == 403 and db.etat_valeur("claude_sonde") is None
    for chemin in ("/scan", "/actualites/defaut"):
        assert invite.post(chemin, headers={"HX-Request": "true"}).status_code == 403, chemin


def test_admin_bandeau_complet(verrouille, en_pause):
    b = _bandeau(verrouille.get("/bibliotheque").text)
    assert 'href="/etat"' in b and 'hx-post="/claude/reessayer"' in b and "16 h 41" in b


def test_admin_reessayer_demande_le_cadenas(verrouille, en_pause):
    entetes = {"HX-Request": "true", "Referer": "http://testserver/bibliotheque"}
    r = verrouille.post("/claude/reessayer", headers=entetes)
    assert r.status_code == 403 and r.headers["HX-Redirect"].startswith("/verrou?suite=")
    assert db.etat_valeur("claude_sonde") is None   # rien n'a été lancé
    _bon(verrouille)
    r = verrouille.post("/claude/reessayer", headers=entetes)
    assert r.status_code == 200 and db.etat_valeur("claude_sonde") == "oui"


@pytest.mark.parametrize("methode, chemin", [("post", "/scan"), ("get", "/inbox"), ("post", "/actualites/defaut")])
def test_admin_actions_hors_pages_sous_cadenas(verrouille, methode, chemin):
    r = getattr(verrouille, methode)(chemin, headers={"HX-Request": "true"})
    assert r.status_code == 403 and r.headers["HX-Redirect"].startswith("/verrou?suite=")


def test_toute_route_admin_est_sous_cadenas(monkeypatch):
    """Garde-fou : une route réservée à l'admin (comptes.PAGES) passe forcément sous cadenas."""
    admin = {"id": 1, "role": "admin", "identifiant": "admin"}

    class Req:
        def __init__(self, chemin):
            self.url = type("U", (), {"path": chemin})()
            self.method = "POST"

    monkeypatch.setattr(verrou, "ACTIF", True)
    monkeypatch.setattr(main.installation, "a_faire", lambda: False)
    for prefixe, droit in comptes.PAGES:
        if droit == "admin":
            chemin = prefixe.rstrip("/")
            assert main._sous_verrou(Req(chemin), admin), chemin
