"""Double authentification des admins (verrou.py) : code TOTP ou Face ID à chaque ouverture d'une page
d'administration, jamais demandée aux autres comptes."""
import time

import pytest

from claunote import db, securite, verrou
from tests.test_comptes_pages import _creer, _inviter
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

NAV = {"Sec-Fetch-Mode": "navigate"}


@pytest.fixture(autouse=True)
def chiffrement_factice(monkeypatch):
    """Pas de clé /secrets en test : le secret TOTP est « chiffré » à blanc."""
    from claunote import reglages
    monkeypatch.setattr(reglages, "chiffrer", lambda t: "chiffre:" + t)
    monkeypatch.setattr(reglages, "dechiffrer", lambda t: t.removeprefix("chiffre:"))


def _maintenant(secret, decalage=0):
    return verrou._code(secret, int(time.time() // 30) + decalage)


def _activer(compte_id=1) -> str:
    secret = verrou.preparer(compte_id)
    assert verrou.confirmer(compte_id, _maintenant(secret, -1))
    return secret


@pytest.fixture
def verrouille(client, monkeypatch):
    monkeypatch.setattr(verrou, "ACTIF", True)
    notes = []
    monkeypatch.setattr(securite, "noter", lambda type, *a, **k: notes.append((type, k.get("alerte"))))
    monkeypatch.setattr(securite, "echec", lambda type, *a, **k: notes.append((type, None)))
    client.secret = _activer()
    client.pas = 0   # chaque code ne sert qu'une fois : le suivant est pris un pas plus loin (dérive ± 1 tolérée)
    client.notes = notes
    return client


def _code(client, code, suite="/comptes"):
    return client.post("/verrou/code", data={"code": code, "suite": suite}, headers={"Accept": "application/json"})


def _bon(client, suite="/comptes"):
    """Bon code : celui du pas courant, puis du suivant (un code déjà utilisé est refusé)."""
    r = _code(client, _maintenant(client.secret, client.pas), suite)
    client.pas += 1
    return r


def test_totp_rfc6238():
    # Vecteur de test de la RFC 6238 (SHA-1, clé « 12345678901234567890 », t = 59 s) : 94287082 → 287082
    import base64
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert verrou._code(secret, 59 // 30) == "287082"
    assert verrou.pas_du_code(secret, "287082", maintenant=59) == 1
    assert verrou.pas_du_code(secret, "287082", maintenant=59 + 30) == 1   # 30 s de retard : accepté
    assert verrou.pas_du_code(secret, "287082", maintenant=59 + 90) is None
    assert verrou.lien("ABC", "anto").startswith("otpauth://totp/Claunote:anto?secret=ABC&issuer=Claunote")
    assert verrou.qr_svg("otpauth://totp/x").startswith("<svg")


def test_configuree_une_fois_dans_le_compte(client, faux_comptes, monkeypatch):
    monkeypatch.setattr(securite, "noter", lambda *a, **k: None)
    assert "Configurer avec un QR code" in client.get("/compte").text
    client.post("/compte/double-auth")
    page = client.get("/compte").text
    assert "<svg" in page and 'action="/compte/double-auth/confirmer"' in page
    secret = verrou.secret_a_confirmer(1)
    mauvais = "000000" if _maintenant(secret) != "000000" else "111111"
    assert client.post("/compte/double-auth/confirmer", data={"code": mauvais}).status_code == 400
    r = client.post("/compte/double-auth/confirmer", data={"code": _maintenant(secret)}, follow_redirects=False)
    assert r.status_code == 303 and verrou.actif(1)
    page = client.get("/compte").text
    assert "Active" in page and verrou.COMMANDE in page and "<svg" not in page.split('id="double-auth"')[1][:3000]
    # Plus jamais depuis le site : ni nouveau QR code, ni nouveau secret
    assert client.post("/compte/double-auth").status_code == 403
    assert verrou.preparer(1) is None and verrou.secret_a_confirmer(1) is None


def test_chaque_ouverture_redemande_le_code(verrouille):
    page = verrouille.get("/comptes", headers=NAV)
    assert page.status_code == 200 and 'id="verrou"' in page.text and "Comptes" in page.text
    assert "no-store" in page.headers["cache-control"]
    assert _bon(verrouille).json() == {"suite": "/comptes"}
    ouverte = verrouille.get("/comptes", headers=NAV)
    assert 'id="verrou"' not in ouverte.text and "location.reload" in ouverte.text   # rechargée après 5 min
    # Le ticket ne sert qu'une fois : rouvrir la page (ou une autre page d'admin) redemande
    assert 'id="verrou"' in verrouille.get("/comptes", headers=NAV).text
    for chemin in ("/securite", "/etat", "/etat/ressources", "/reglages/installation", "/demandes"):
        assert 'id="verrou"' in verrouille.get(chemin, headers=NAV).text, chemin


def test_un_code_ne_sert_qu_une_fois(verrouille):
    code = _maintenant(verrouille.secret)
    assert _code(verrouille, code).status_code == 200
    assert _code(verrouille, code).status_code == 400   # rejoué (vu par-dessus l'épaule, historique…)


def test_actions_de_la_page_pendant_la_fenetre_seulement(verrouille, monkeypatch):
    r = verrouille.post("/securite/tester", headers={"HX-Request": "true", "Referer": "http://testserver/securite"})
    assert r.status_code == 403 and r.headers["HX-Redirect"] == "/verrou?suite=%2Fsecurite"
    r = verrouille.post("/comptes/inviter", data={"role": "invite"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/verrou?suite=")
    _bon(verrouille, "/comptes/inviter")
    verrouille.get("/comptes/inviter", headers=NAV)
    r = verrouille.post("/comptes/inviter", data={"role": "invite", "droits": ["reviser"], "appareil": "iPhone"})
    assert r.status_code == 200 and "une seule fois" in r.text
    # Lecture en arrière-plan : seulement sous une page ouverte avec le code
    assert verrouille.get("/comptes/inviter", headers={"X-Rafraichir": "1"}).status_code == 200
    assert verrouille.get("/securite", headers={"X-Rafraichir": "1"}).status_code == 403
    # 5 min sans action : tout est refusé
    monkeypatch.setattr(time, "time", lambda vrai=time.time: vrai() + verrou.FENETRE + 1)
    assert verrouille.post("/comptes/inviter", data={"role": "invite"}, follow_redirects=False).status_code == 303


def test_non_admin_jamais_concerne(verrouille, monkeypatch):
    monkeypatch.setattr(verrou, "ACTIF", False)
    invite, _ = _creer(_inviter(verrouille))
    monkeypatch.setattr(verrou, "ACTIF", True)
    monkeypatch.setattr(db, "bilan_ia", lambda *a, **k: [])
    assert 'id="verrou"' not in invite.get("/etat", headers=NAV).text
    assert invite.get("/verrou", follow_redirects=False).status_code == 303
    assert 'id="double-auth"' not in invite.get("/compte").text


def test_erreurs_blocage_puis_deconnexion(verrouille):
    mauvais = "000000" if all(_maintenant(verrouille.secret, d) != "000000" for d in (-1, 0, 1)) else "111111"
    for i in range(1, verrou.ESSAIS):
        r = _code(verrouille, mauvais)
        assert r.status_code == 400 and f"encore {verrou.ESSAIS - i} essai" in r.json()["erreur"]
    r = _code(verrouille, mauvais)
    assert r.json()["bloque"] == verrou.BLOCAGE
    assert any(t == "code_admin_bloque" and alerte for t, alerte in verrouille.notes)   # alerte push
    assert _bon(verrouille).status_code == 400   # bloqué : même le bon code est refusé
    assert db.totp_admin(1)["echecs"] == verrou.ESSAIS
    # 10 erreurs d'affilée : le compte est déconnecté de tous ses appareils
    db.totp_bloquer(1, None)
    for _ in range(verrou.DECONNEXION - verrou.ESSAIS - 1):
        db.totp_echec(1)
    r = _code(verrouille, mauvais)
    assert r.json()["suite"] == "/connexion"
    assert verrouille.get("/compte", follow_redirects=False).status_code == 303   # session coupée


def test_sans_double_auth_ni_face_id(verrouille):
    db.totp_effacer(1)
    page = verrouille.get("/securite", headers=NAV).text
    assert "pas encore configurée" in page and 'href="/compte#double-auth"' in page
    assert "pas encore configurée" in _code(verrouille, "123456").json()["erreur"]


def test_ajouter_face_id_a_un_admin_demande_le_code(verrouille):
    r = verrouille.post("/cles/inscription/options", headers={"Content-Type": "application/json"})
    assert r.status_code == 403 and r.json()["verrou"].startswith("/verrou?suite=")


def test_reinitialiser_seulement_sur_la_vm(monkeypatch, faux_comptes):
    monkeypatch.setattr(db, "init", lambda: None)
    alertes = []
    monkeypatch.setattr(securite, "noter", lambda type, *a, **k: alertes.append(k.get("alerte")))
    from claunote import totp
    _activer()
    assert "réinitialisée" in totp.main([])
    assert verrou.etat(1) is None and alertes and alertes[0]
    with pytest.raises(SystemExit):
        totp.main(["inconnu"])


def test_champ_detectable_par_les_gestionnaires_de_mots_de_passe(verrouille):
    page = verrouille.get("/comptes", headers=NAV).text
    assert page.count('autocomplete="one-time-code"') == 1 and 'name="totp"' in page and 'id="totp"' in page
    assert 'autocomplete="username" value="admin"' in page and "data-chiffre" not in page   # plus de pavé
    r = verrouille.post("/verrou/code", data={"totp": _maintenant(verrouille.secret), "suite": "/comptes"},
                        headers={"Accept": "application/json"})
    assert r.status_code == 200


def test_onglets_d_une_meme_rubrique_sans_nouveau_code(verrouille, monkeypatch):
    monkeypatch.setattr(db, "bilan_ia", lambda *a, **k: [])
    _bon(verrouille, "/etat")
    assert 'id="verrou"' not in verrouille.get("/etat", headers=NAV).text
    depuis = lambda chemin: {**NAV, "Referer": f"http://testserver{chemin}"}
    for chemin, venu in (("/etat/ressources", "/etat"), ("/etat/sauvegardes", "/etat/ressources"),
                         ("/analyses", "/etat/sauvegardes")):
        assert 'id="verrou"' not in verrouille.get(chemin, headers=depuis(venu)).text, chemin
    # Autre rubrique, ou arrivée depuis Réglages : code redemandé
    assert 'id="verrou"' in verrouille.get("/securite", headers=depuis("/etat")).text
    assert 'id="verrou"' in verrouille.get("/etat/ressources", headers=depuis("/reglages")).text
    assert 'id="verrou"' in verrouille.get("/etat/ressources", headers=NAV).text
    # Fenêtre passée (5 min sans action) : même dans la rubrique
    monkeypatch.setattr(time, "time", lambda vrai=time.time: vrai() + verrou.FENETRE + 1)
    assert 'id="verrou"' in verrouille.get("/etat/ressources", headers=depuis("/etat")).text
