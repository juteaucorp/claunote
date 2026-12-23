"""Double authentification des admins (verrou.py) : code TOTP ou Face ID à chaque ouverture d'une page
d'administration, jamais demandée aux autres comptes."""
import re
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


def test_un_code_ne_sert_qu_une_fois(verrouille):
    code = _maintenant(verrouille.secret)
    assert _code(verrouille, code).status_code == 200
    assert _code(verrouille, code).status_code == 400   # rejoué (vu par-dessus l'épaule, historique…)


def test_non_admin_jamais_sous_cadenas(verrouille, monkeypatch):
    monkeypatch.setattr(verrou, "ACTIF", False)
    invite, _ = _creer(_inviter(verrouille))
    monkeypatch.setattr(verrou, "ACTIF", True)
    monkeypatch.setattr(db, "bilan_ia", lambda *a, **k: [])
    assert 'id="verrou"' not in invite.get("/etat", headers=NAV).text
    assert invite.get("/verrou", follow_redirects=False).status_code == 303
    page = invite.get("/compte").text   # carte 2FA facultative (connexion), sans le cadenas admin ni la commande VM
    assert 'id="double-auth"' in page and "(facultative)" in page and "cadenas" not in page.split('id="double-auth"')[1][:2500]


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


def test_cadenas_ferme_par_defaut_puis_ouvert_2_min(verrouille, monkeypatch):
    monkeypatch.setattr(db, "bilan_ia", lambda *a, **k: [])
    page = verrouille.get("/comptes", headers=NAV)
    assert 'id="verrou"' in page.text and "no-store" in page.headers["cache-control"]
    assert "cadenas-ferme" in page.text and "/verrou?suite=%2Fcomptes" in page.text
    assert _bon(verrouille).json() == {"suite": "/comptes"}
    # Ouvert : toute l'administration, sans nouveau code
    for chemin in ("/comptes", "/etat", "/etat/ressources", "/reglages/installation", "/demandes", "/comptes/inviter"):
        r = verrouille.get(chemin, headers=NAV)
        assert 'id="verrou"' not in r.text, chemin
    assert 'class="bouton-icone cadenas cadenas-ouvert"' in r.text and re.search(r'cadenas-temps[^>]*>[12]:\d\d<', r.text)
    assert '"verrou": "page"' in r.text   # page d'admin rechargée quand il se referme (static/site.js)
    # 2 min plus tard (durée fixe) : refermé
    monkeypatch.setattr(time, "time", lambda vrai=time.time: vrai() + verrou.OUVERT + 1)
    assert 'id="verrou"' in verrouille.get("/etat/ressources", headers=NAV).text


def test_clic_sur_le_cadenas_ouvert_le_referme(verrouille):
    _bon(verrouille)
    assert 'id="verrou"' not in verrouille.get("/comptes", headers=NAV).text
    r = verrouille.post("/verrou/fermer", data={"suite": "/comptes"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/comptes"
    assert 'id="verrou"' in verrouille.get("/comptes", headers=NAV).text


def test_actions_seulement_cadenas_ouvert(verrouille):
    r = verrouille.post("/securite/tester", headers={"HX-Request": "true", "Referer": "http://testserver/securite"})
    assert r.status_code == 403 and r.headers["HX-Redirect"] == "/verrou?suite=%2Fsecurite"
    r = verrouille.post("/comptes/inviter", data={"role": "invite"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/verrou?suite=")
    assert verrouille.get("/comptes/inviter", headers={"X-Rafraichir": "1"}).status_code == 403
    _bon(verrouille, "/comptes/inviter")
    r = verrouille.post("/comptes/inviter", data={"role": "invite", "droits": ["reviser"], "appareil": "iPhone"})
    assert r.status_code == 200 and "une seule fois" in r.text
    assert verrouille.get("/comptes/inviter", headers={"X-Rafraichir": "1"}).status_code == 200


def test_cadenas_seulement_pour_les_admins(verrouille, monkeypatch):
    assert "cadenas-ferme" in verrouille.get("/compte").text
    monkeypatch.setattr(verrou, "ACTIF", False)
    invite, _ = _creer(_inviter(verrouille))
    monkeypatch.setattr(verrou, "ACTIF", True)
    assert "cadenas-bloc\"" not in invite.get("/compte").text and "/verrou/fermer" not in invite.get("/compte").text



def test_mon_compte_sous_cadenas_pour_l_admin(verrouille, monkeypatch):
    assert 'id="verrou"' in verrouille.get("/compte", headers=NAV).text           # fermé : code redemandé
    assert verrouille.post("/compte", data={}, follow_redirects=False).status_code in (303, 403)
    assert _bon(verrouille, "/compte").status_code == 200
    page = verrouille.get("/compte", headers=NAV).text
    assert 'id="double-auth"' in page and 'id="verrou"' not in page
    # Sans code ni Face ID : Mon compte reste ouvert, sinon impossible d'y configurer le code
    verrou.oublier()
    db.totp_effacer(1)
    assert 'id="double-auth"' in verrouille.get("/compte", headers=NAV).text
    # Invité : jamais de cadenas sur son compte
    monkeypatch.setattr(verrou, "ACTIF", False)
    invite, _ = _creer(_inviter(verrouille))
    monkeypatch.setattr(verrou, "ACTIF", True)
    assert 'id="verrou"' not in invite.get("/compte", headers=NAV).text


def test_secret_illisible_aucun_code_accepte(verrouille, monkeypatch):
    """Clé de chiffrement perdue ou changée : le code n'est pas recalculé avec une clé vide, que tout le monde connaît."""
    from claunote import reglages
    monkeypatch.setattr(reglages, "dechiffrer", lambda t: None)
    for code in (_maintenant(""), _maintenant(verrouille.secret)):
        r = _code(verrouille, code)
        assert r.status_code == 400 and "clé de chiffrement" in r.json()["erreur"] and verrou.COMMANDE in r.json()["erreur"]
    assert db.totp_admin(1)["echecs"] == 0                     # pas une erreur de la personne : ni blocage ni déconnexion
    assert verrou.pas_du_code("", _maintenant("")) is None


def test_cadenas_garde_les_acces_durables(verrouille, monkeypatch):
    """Cadenas fermé : ni appareil d'un autre compte retiré, ni code d'appareil, ni jeton de raccourci."""
    from claunote import appareils
    monkeypatch.setattr(verrou, "ACTIF", False)
    _creer(_inviter(verrouille))
    page = verrouille.post("/comptes/2/appareil-code").text
    appareils.utiliser_code(re.search(r"[A-Z0-9]{4}-[A-Z0-9]{4}", page.split('id="code-appareil"')[1]).group(0), "iPhone")
    sien = appareils.du_compte(2)[0]["id"]
    mien = appareils.reconnu(appareils.utiliser_code(appareils.nouveau_code(1), "Mac"))["id"]
    monkeypatch.setattr(verrou, "ACTIF", True)
    for chemin in (f"/appareils/{sien}/retirer", "/appareils/code", "/raccourci/jeton"):
        r = verrouille.post(chemin, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/verrou?"), chemin
    assert appareils.du_compte(2)
    verrouille.post(f"/appareils/{mien}/retirer")              # le sien : comme avant
    assert not appareils.du_compte(1)
    _bon(verrouille)
    verrouille.post(f"/appareils/{sien}/retirer")
    assert not appareils.du_compte(2)
