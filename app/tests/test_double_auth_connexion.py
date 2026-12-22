"""Double authentification à la connexion (verrou.py) : le code de l'appli 2FA après le mot de passe.

    admin ─────────────────► obligatoire (pas encore configurée : QR code tout de suite, avant la session)
    invité ────────────────► au choix (Mon compte), ou exigée par l'admin (page du compte)
"""
import time

import pytest
from fastapi.testclient import TestClient

from claunote import auth, db, main, reglages, securite, verrou
from tests.test_comptes import MDP, _creer, _inviter, _jeton
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

VRAI_DECHIFFRER = reglages.dechiffrer   # avant le faux chiffrement ci-dessous


@pytest.fixture(autouse=True)
def code_a_la_connexion(monkeypatch):
    from claunote import reglages
    monkeypatch.setattr(reglages, "chiffrer", lambda t: "chiffre:" + t)
    monkeypatch.setattr(reglages, "dechiffrer", lambda t: t.removeprefix("chiffre:"))
    notes = []
    monkeypatch.setattr(securite, "noter", lambda type, *a, **k: notes.append((type, k.get("alerte"))))
    return notes


@pytest.fixture
def a2f(monkeypatch):
    """Code à la connexion allumé ; à mettre APRÈS `client` (l'admin du fixture se connecte sans code)."""
    monkeypatch.setattr(verrou, "CONNEXION", True)


def _code(secret, decalage=0):
    return verrou._code(secret, int(time.time() // 30) + decalage)


def _mauvais(secret):
    return "000000" if all(_code(secret, d) != "000000" for d in (-1, 0, 1)) else "111111"


def _connexion(identifiant="admin", mdp="claunote", suite="/bibliotheque"):
    c = TestClient(main.app)
    r = c.post("/connexion", data={"utilisateur": identifiant, "mot_de_passe": mdp, "suite": suite},
               follow_redirects=False)
    return c, r


def _activer(compte_id) -> str:
    secret = verrou.preparer(compte_id)
    assert verrou.confirmer(compte_id, _code(secret, -1))
    return secret


def test_admin_sans_code_le_configure_avant_d_entrer(anonyme, faux_comptes, code_a_la_connexion, a2f):
    c, r = _connexion()
    assert r.status_code == 303 and r.headers["location"] == "/connexion/code?suite=%2Fbibliotheque"
    assert auth.COOKIE not in c.cookies   # pas de session tant que le code n'est pas tapé
    assert c.get("/bibliotheque", follow_redirects=False).headers["location"].startswith("/connexion")
    page = c.get("/connexion/code?suite=/bibliotheque")
    assert page.status_code == 200 and "<svg" in page.text and "Double authentification" in page.text
    # UN seul champ que les gestionnaires de mots de passe remplissent
    assert page.text.count('autocomplete="one-time-code"') == 1 and 'name="totp"' in page.text
    assert 'action="/connexion/code"' in page.text and 'autocomplete="username" value="admin"' in page.text
    secret = verrou.secret_a_confirmer(1)
    assert c.post("/connexion/code", data={"totp": _mauvais(secret), "suite": "/bibliotheque"}).status_code == 400
    r = c.post("/connexion/code", data={"totp": _code(secret), "suite": "/bibliotheque"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/bibliotheque"
    assert verrou.actif(1) and c.get("/bibliotheque").status_code == 200
    assert any(t == "code_2fa" and alerte for t, alerte in code_a_la_connexion)   # alerte push


def test_admin_avec_code(anonyme, faux_comptes, code_a_la_connexion, a2f):
    secret = _activer(1)
    c, r = _connexion()
    page = c.get(r.headers["location"]).text
    assert "Code de connexion" in page and 'class="verrou-qr"' not in page
    r = c.post("/connexion/code", data={"totp": _mauvais(secret)}, headers={"Accept": "application/json"})
    assert r.status_code == 400 and f"encore {verrou.ESSAIS - 1} essais" in r.json()["erreur"]
    bon = _code(secret, 1)
    r = c.post("/connexion/code", data={"totp": bon, "suite": "/bibliotheque"}, headers={"Accept": "application/json"})
    assert r.status_code == 200 and r.json()["suite"] == "/bibliotheque"
    assert c.get("/bibliotheque").status_code == 200
    # Le même code ne resservira pas (vu par-dessus l'épaule)
    c2, _ = _connexion()
    assert c2.post("/connexion/code", data={"totp": bon}, headers={"Accept": "application/json"}).status_code == 400


def test_blocage_puis_deconnexion(anonyme, faux_comptes, code_a_la_connexion, monkeypatch, a2f):
    monkeypatch.setattr(securite, "echec", lambda *a, **k: None)
    secret = _activer(1)
    c, _ = _connexion()
    for _ in range(verrou.ESSAIS):
        r = c.post("/connexion/code", data={"totp": _mauvais(secret)}, headers={"Accept": "application/json"})
    assert r.json()["bloque"] == verrou.BLOCAGE
    assert any(t == "code_2fa_bloque" and alerte for t, alerte in code_a_la_connexion)
    r = c.post("/connexion/code", data={"totp": _code(secret)}, headers={"Accept": "application/json"})
    assert r.status_code in (400, 429)   # bloqué : même le bon code est refusé


def test_attente_jamais_une_session(anonyme, faux_comptes, a2f):
    _activer(1)
    c, _ = _connexion()
    attente = c.cookies.get(verrou.COOKIE_ATTENTE)
    assert attente
    c2 = TestClient(main.app)
    c2.cookies.set(auth.COOKIE, attente)
    assert c2.get("/bibliotheque", follow_redirects=False).status_code == 303   # pas une session
    secret = b"secret"
    compte = {"id": 1, "generation": 0, "hash": "h"}
    v = auth.creer_attente(secret, compte, 300)
    assert auth.lire_attente(secret, v, lambda i: compte)["id"] == 1
    assert auth.lire_attente(secret, v, lambda i: compte, maintenant=time.time() + 301) is None
    assert auth.lire_attente(secret, auth.creer_session(secret, compte), lambda i: compte) is None
    assert auth.lire_session(secret, v, lambda i: compte) is None
    # Sans attente valable : retour au mot de passe
    assert TestClient(main.app).get("/connexion/code", follow_redirects=False).headers["location"].startswith("/connexion?")


def test_invite_au_choix(client, faux_comptes, a2f):
    _creer(_inviter(client))
    c, r = _connexion("camille", MDP)
    assert r.headers["location"] == "/bibliotheque"   # pas de code : mot de passe seul
    page = c.get("/compte").text
    assert "(facultative)" in page and "Configurer avec un QR code" in page and "claunote.totp" not in page
    c.post("/compte/double-auth")
    secret = verrou.secret_a_confirmer(2)
    assert c.post("/compte/double-auth/confirmer", data={"code": _code(secret, -1)}, follow_redirects=False).status_code == 303
    c2, r = _connexion("camille", MDP)
    assert r.headers["location"].startswith("/connexion/code")
    assert c2.post("/connexion/code", data={"totp": _code(secret)}, follow_redirects=False).status_code == 303
    # La retirer : avec un code
    assert c.post("/compte/double-auth/retirer", data={"code": _mauvais(secret)}).status_code == 400
    assert c.post("/compte/double-auth/retirer", data={"code": _code(secret, 1)}, follow_redirects=False).status_code == 303
    assert not verrou.etat(2)
    _, r = _connexion("camille", MDP)
    assert r.headers["location"] == "/bibliotheque"


def test_admin_l_exige_pour_un_invite(client, faux_comptes, a2f):
    _creer(_inviter(client))
    assert "Exiger le code à la connexion" in client.get("/comptes/2").text
    client.post("/comptes/2/double-auth", data={"obligatoire": "1"})
    assert db.compte(2)["totp_obligatoire"]
    c, r = _connexion("camille", MDP)
    assert r.headers["location"].startswith("/connexion/code")
    assert "<svg" in c.get(r.headers["location"]).text   # QR code à scanner tout de suite
    secret = verrou.secret_a_confirmer(2)
    assert c.post("/connexion/code", data={"totp": _code(secret)}, follow_redirects=False).status_code == 303
    page = c.get("/compte").text
    assert "Active" in page and "/compte/double-auth/retirer" not in page   # exigée : pas de bouton Retirer
    assert c.post("/compte/double-auth/retirer", data={"code": _code(secret, 1)}).status_code == 403
    # Téléphone perdu : l'admin réinitialise (un admin, lui, seulement sur la VM)
    assert "Réinitialiser son code 2FA" in client.get("/comptes/2").text
    client.post("/comptes/2/double-auth/reinitialiser")
    assert not verrou.etat(2)
    assert client.post("/comptes/1/double-auth/reinitialiser").status_code == 403
    client.post("/comptes/2/double-auth", data={"obligatoire": ""})
    assert not db.compte(2)["totp_obligatoire"]


def test_commande_vm_pour_tous_les_comptes(client, faux_comptes, monkeypatch, a2f):
    from claunote import totp
    monkeypatch.setattr(db, "init", lambda: None)
    _creer(_inviter(client))
    _activer(2)
    assert "retirée" in totp.main(["camille"]) and not verrou.etat(2)


@pytest.mark.parametrize("role", ["invite", "admin"])
def test_lien_de_nouveau_mot_de_passe_demande_aussi_le_code(client, faux_comptes, a2f, role):
    """Le lien remplace le mot de passe, pas le téléphone : pas de session avant le code."""
    _creer(_inviter(client))
    faux_comptes.comptes[2].update(role=role, totp_obligatoire=True)
    secret = _activer(2)
    jeton = _jeton(client.post("/comptes/2/mot-de-passe").text)
    c = TestClient(main.app)
    nouveau = "encore-un-mdp-solide-42"
    r = c.post("/invitation", data={"jeton": jeton, "mot_de_passe": nouveau, "confirmation": nouveau}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/connexion/code") and auth.COOKIE not in c.cookies
    assert c.get("/bibliotheque", follow_redirects=False).headers["location"].startswith("/connexion")
    assert c.post("/connexion/code", data={"totp": _code(secret)}, follow_redirects=False).status_code == 303
    assert c.get("/bibliotheque").status_code == 200


def test_cle_de_chiffrement_changee(anonyme, faux_comptes, monkeypatch, a2f):
    """Vrai chiffrement, puis clé perdue : le code calculable sans le téléphone est refusé, avec la marche à suivre."""
    from cryptography.fernet import Fernet
    cle = [Fernet(Fernet.generate_key())]
    monkeypatch.setattr(reglages, "_fernet", lambda: cle[0])
    monkeypatch.setattr(reglages, "chiffrer", lambda t: cle[0].encrypt(t.encode()).decode())
    monkeypatch.setattr(reglages, "dechiffrer", VRAI_DECHIFFRER)
    _activer(1)
    cle[0] = Fernet(Fernet.generate_key())
    c, _ = _connexion()
    r = c.post("/connexion/code", data={"totp": _code("")}, follow_redirects=False)
    assert r.status_code == 400 and verrou.COMMANDE in r.text and auth.COOKIE not in c.cookies
