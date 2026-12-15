"""Page Comptes rangée (#200) : la liste d'abord, une page par compte, une page Inviter avec des modèles.

    /comptes ──► liste (une ligne par compte) + « Inviter »
       ├── /comptes/inviter : modèles de droits, « Personnaliser » replié, jetons en cours
       └── /comptes/{id}    : En bref · Accès · Appareils · Sécurité du compte (supprimer en bas)
"""
from claunote import comptes, db, main
from tests.test_comptes import _creer, _inviter
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from claunote.pages import administration as pages_administration


def test_la_liste_passe_avant_le_formulaire(client, faux_comptes):
    _creer(_inviter(client))
    page = client.get("/comptes").text
    assert 'href="/comptes/inviter"' in page and 'href="/comptes/2"' in page
    assert 'action="/comptes/inviter"' not in page and 'name="droits"' not in page   # plus de formulaire sur la liste
    assert "notification-test" not in page and "Jetons" not in page


def test_page_inviter_modeles_et_jetons(client, faux_comptes):
    page = client.get("/comptes/inviter").text
    assert 'name="modele"' in page and "Personnaliser les droits" in page and "Aucun jeton en cours" in page
    for m, (nom, aide, droits) in pages_administration.MODELES_INVITATION.items():
        assert all(d in comptes.DROITS for d in droits)
        assert f'value="{m}"' in page
    assert 'data-forfait="aucun"' in page and 'data-forfait="demande"' in page   # Lecture seule : sans IA
    _inviter(client)
    page = client.get("/comptes/inviter").text
    assert "Jetons en cours" in page and "/annuler" in page
    r = client.post("/comptes/invitations/1/annuler", follow_redirects=False)
    assert r.headers["location"].startswith("/comptes/inviter?")
    assert "Jetons passés (1)" in client.get("/comptes/inviter").text
    # nom d'appareil oublié : l'erreur reste sur la page Inviter
    r = client.post("/comptes/inviter", data={"role": "invite", "droits": ["reviser"], "appareil": " "})
    assert r.status_code == 400 and 'name="modele"' in r.text


def test_page_d_un_compte_et_retours(client, faux_comptes):
    _creer(_inviter(client))
    page = client.get("/comptes/2").text
    for carte in ('id="en-bref"', 'id="acces"', 'id="appareils-2"', 'id="securite-compte"'):
        assert carte in page
    assert page.index('id="acces"') < page.index("/comptes/2/supprimer")   # le risqué en bas
    r = client.post("/comptes/2/modifier", data={"role": "invite", "droits": ["reviser"], "actif": "1"},
                    follow_redirects=False)
    assert r.headers["location"].startswith("/comptes/2?")
    assert client.post("/comptes/2/modifier", data={"role": "invite"}).status_code == 200   # pas de 500
    assert client.get("/comptes/99").status_code == 404
    assert client.post("/comptes/1/modifier", data={"role": "invite", "actif": "1"}).text.count('id="acces"') == 1


def test_carte_securite_ne_touche_pas_aux_droits(client, faux_comptes):
    _creer(_inviter(client, ["bibliotheque", "reviser"]))
    client.post("/comptes/2/modifier", data={"role": "invite", "droits": ["bibliotheque", "reviser"], "actif": "1",
                                             "forfait": "aucun", "nom": "Camille"})
    r = client.post("/comptes/2/acces", data={"expire_le": "2027-01-31"}, follow_redirects=False)
    k = faux_comptes.comptes[2]
    assert r.status_code == 303 and not k["actif"] and k["expire_le"].date().isoformat() == "2027-01-31"
    assert k["droits"] == ["bibliotheque", "reviser"] and k["nom"] == "Camille" and k["role"] == "invite"
    client.post("/comptes/2/acces", data={"actif": "1"})
    assert faux_comptes.comptes[2]["actif"] and faux_comptes.comptes[2]["expire_le"] is None
    # la carte Accès garde « actif » et la fin d'accès tels quels
    page = client.get("/comptes/2").text
    acces = page.split('id="acces"')[1].split("</form>")[0]
    assert 'name="actif" value="1"' in acces and 'name="expire_le"' in acces


def test_compte_supprime_reste_dans_la_liste_repliee(client, faux_comptes):
    _creer(_inviter(client))
    client.post("/comptes/2/supprimer", data={"confirmation": "camille"})
    assert client.get("/comptes/2").status_code == 404
    page = client.get("/comptes").text
    assert "Comptes supprimés (1)" in page and "/comptes/2/effacer" in page and 'href="/comptes/2"' not in page


def test_pages_comptes_admin_seul(client, faux_comptes):
    invite, _ = _creer(_inviter(client))
    for chemin in ("/comptes", "/comptes/inviter", "/comptes/1", "/comptes/2"):
        assert invite.get(chemin, follow_redirects=False).status_code == 403
    assert invite.post("/comptes/2/acces", data={"actif": "1"}).status_code == 403
    assert db.compte(2)["actif"]


def test_serveur_en_onglets_reserves_a_l_admin(client, faux_comptes):
    invite, _ = _creer(_inviter(client))
    for chemin in ("/etat/ressources", "/etat/sauvegardes"):
        assert client.get(chemin).status_code == 200
        assert invite.get(chemin, follow_redirects=False).status_code == 403
    assert invite.get("/etat", follow_redirects=False).status_code == 403   # État aussi : page d'administration
