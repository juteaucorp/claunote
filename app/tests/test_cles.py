import pytest
from fastapi.testclient import TestClient

from claunote import cles, db, main
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)


def test_possible():
    assert cles.possible("10.8.0.5:8443", True) == "ip"
    assert cles.possible("[::1]:8000", True) == "ip"
    assert cles.possible("claunote.lan", False) == "http"
    assert cles.possible("localhost:8077", False) is None          # localhost : WebAuthn accepte le HTTP
    assert cles.possible("claunote.10.8.0.5.sslip.io", True) is None
    assert cles.nom_sslip("10.8.0.5:8443") == "claunote.10.8.0.5.sslip.io" and cles.nom_sslip("claunote.lan") is None
    assert cles.hote("claunote.lan:8443") == "claunote.lan"


def test_options_et_defi_a_usage_unique():
    jeton, options = cles.options_connexion("claunote.lan")
    assert '"rpId": "claunote.lan"' in options and '"userVerification": "required"' in options
    cles._defi(jeton)
    try:
        cles._defi(jeton)                       # un défi ne sert qu'une fois
        assert False
    except cles.CleRefusee:
        pass


def test_compte_explique_l_adresse_ip(client):
    r = client.get("/compte", headers={"host": "10.8.0.5:8000"})
    assert "CLAUNOTE_HOTE=claunote.10.8.0.5.sslip.io" in r.text and "Ajouter cet appareil" not in r.text
    assert client.post("/cles/inscription/options", headers={"host": "10.8.0.5:8000"}).status_code == 400


def test_compte_propose_face_id(client):
    r = client.get("/compte", headers={"host": "localhost:8077"})
    assert "Ajouter cet appareil" in r.text and "/static/cles.js" in r.text
    r = client.post("/cles/inscription/options", json={"mot_de_passe": "claunote"}, headers={"host": "localhost:8077"})
    assert r.status_code == 200 and '"rp": {"name": "Claunote", "id": "localhost"}' in r.text and "claunote_defi" in r.cookies


def test_connexion_par_cle_refusee(anonyme, monkeypatch):
    monkeypatch.setattr(db, "cle_acces", lambda i: None)
    assert anonyme.post("/cles/connexion/options", headers={"host": "localhost"}).status_code == 200   # page publique
    r = anonyme.post("/cles/connexion", json={"cle": {"id": "inconnue"}}, headers={"host": "localhost"})
    assert r.status_code == 400 and "clé inconnue" in r.json()["erreur"]
    assert anonyme.get("/compte", follow_redirects=False).status_code == 303          # le reste demande une session
    assert anonyme.post("/cles/inscription/options").status_code == 401


def test_bouton_face_id_seulement_avec_une_cle(anonyme, monkeypatch):
    assert "empreinte" not in anonyme.get("/connexion", headers={"host": "localhost"}).text
    monkeypatch.setattr(db, "cles_acces", lambda: [{"id": "x"}])
    assert "Se connecter avec l'empreinte ou le visage" in anonyme.get("/connexion", headers={"host": "localhost"}).text
    assert "Se connecter avec l'empreinte ou le visage" not in anonyme.get("/connexion", headers={"host": "10.8.0.5"}).text


def test_ajouter_une_cle_redemande_le_mot_de_passe(client):
    """Une session laissée ouverte ne suffit pas à ajouter une clé, qui ouvrirait le compte pour longtemps."""
    h = {"host": "localhost"}
    for corps in ({}, {"mot_de_passe": "faux"}):
        r = client.post("/cles/inscription/options", json=corps, headers=h)
        assert r.status_code == 403 and "Mot de passe incorrect" in r.json()["erreur"] and "claunote_defi" not in r.cookies
    assert 'name="mot_de_passe"' in client.get("/compte", headers=h).text.split('id="ajout-cle"')[1].split("</form>")[0]


def test_defi_de_connexion_inutilisable_pour_ajouter_une_cle(client, monkeypatch):
    """Le défi de la page publique ne demande pas de mot de passe : il ne doit pas servir à l'ajout."""
    vus = []
    monkeypatch.setattr(cles.webauthn, "verify_registration_response", lambda **k: vus.append(k))
    jeton, _ = cles.options_connexion("localhost")
    with pytest.raises(cles.CleRefusee, match="défi expiré"):
        cles.verifier_inscription(jeton, {}, "localhost", "http://localhost", 1)
    jeton, _ = cles.options_inscription("localhost", "admin", [], 1)
    with pytest.raises(cles.CleRefusee, match="défi expiré"):
        cles.verifier_inscription(jeton, {}, "localhost", "http://localhost", 2)   # demandé par un autre compte
    assert not vus


@pytest.mark.parametrize("corps", [{"cle": "x"}, {"cle": ["x"]}, {"cle": 3}, {"cle": {"id": "a\x00b"}}])
def test_connexion_par_cle_corps_illisible(anonyme, monkeypatch, corps):
    demandees = []
    monkeypatch.setattr(db, "cle_acces", lambda i: demandees.append(i))
    c = TestClient(main.app, raise_server_exceptions=False)
    assert c.post("/cles/connexion", json=corps, headers={"host": "localhost"}).status_code == 400
    assert not any("\x00" in i for i in demandees)            # un octet nul ferait échouer la base
    assert [j["type"] for j in anonyme.journal] == ["faceid_echec"]   # compté comme un essai
