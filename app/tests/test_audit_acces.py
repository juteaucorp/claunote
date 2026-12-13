"""Audit « personne non voulue ne doit entrer » (2026-12-08) : chaque faille trouvée a son test.

    invité ──(nom d'appareil piégé)──► page de l'admin   : plus de donnée dans un onsubmit (XSS)
    invité ──(4 essais sur admin, 1 réussite sur lui)──► : les échecs sur admin restent comptés
    intrus ──(jeton de raccourci créé en douce)──►       : tombe au nouveau mot de passe / « Déconnecter »
    inconnu sans appareil ──(30 faux jetons)──►          : banni, mais ne ferme plus l'accès Internet de tous
    cloudflared sans en-têtes Cloudflare ──►             : refusé (sinon pris pour le VPN)
"""
import pathlib
import re

from claunote import appareils, auth, comptes, main, raccourci
from tests.test_site import anonyme, client  # noqa: F401 (fixtures)

TEMPLATES = pathlib.Path(main.__file__).parent / "templates"


def test_aucune_donnee_dans_un_gestionnaire_javascript_en_ligne():
    """Jinja échappe pour le HTML, pas pour le JavaScript : dans onsubmit="confirm('{{ nom }}')", le navigateur
    redécode &#39; en ' avant d'exécuter, et un nom d'appareil « '+code+' » s'exécutait chez l'admin."""
    fautifs = []
    for f in TEMPLATES.glob("*.html"):
        for n, ligne in enumerate(f.read_text().splitlines(), 1):
            for attribut in re.findall(r'\son[a-z]+="([^"]*)"', ligne):
                for expr in re.findall(r"\{\{(.*?)\}\}", attribut):
                    if "tojson" not in expr and not re.search(r"\|\s*(length|int)\b", expr):
                        fautifs.append(f"{f.name}:{n}: {expr.strip()}")
    assert not fautifs, fautifs


def test_nom_d_appareil_piege_reste_du_texte(client, faux_comptes):  # noqa: F811
    piege = "'+import('/x')+'"
    client.post("/appareils/code")   # code pour ce compte
    code = re.search(r"[A-Z0-9]{4}-[A-Z0-9]{4}", client.post("/appareils/code").text).group(0)
    appareils.utiliser_code(code, piege)
    page = client.get("/compte").text
    # Le nom n'est que dans un attribut lu comme du texte (feuille de confirmation, static/controle.js), jamais du code
    assert 'data-confirmer="Retirer \'+import(\'/x\')+\' ?' in page.replace("&#39;", "'") and "confirm(" not in page


def test_limiteur_une_reussite_n_efface_que_sa_cible():
    lim = auth.Limiteur()
    for _ in range(4):
        lim.echec("10.8.0.9", "compte:admin")
        lim.reussite("10.8.0.9", "compte:camille")   # l'invité se connecte à son propre compte entre deux essais
    lim.echec("10.8.0.9", "compte:admin")
    assert lim.bloque("10.8.0.9") > 0
    lim2 = auth.Limiteur()   # la personne qui se trompe sur SON compte puis réussit repart de zéro
    for _ in range(4):
        lim2.echec("10.8.0.9", "compte:admin")
    lim2.reussite("10.8.0.9", "Compte:Admin ")
    assert lim2.bloque("10.8.0.9") == 0


def test_ipv6_compte_par_bloc():
    lim = auth.Limiteur()
    for i in range(5):   # une box IPv6 donne des milliards d'adresses : même bloc /64, même compteur
        lim.echec(f"2a01:e0a:1:2::{i + 1}")
    assert lim.bloque("2a01:e0a:1:2::ffff") > 0 and lim.bloque("2a01:e0a:1:3::1") == 0
    assert auth.groupe_ip("::ffff:192.0.2.1") == "192.0.2.1" and auth.groupe_ip("?") == "?"


def test_essais_sur_admin_bloques_malgre_connexion_a_son_compte(client, faux_comptes):  # noqa: F811
    faux_comptes.creer_compte("camille", auth.hacher("camille-mdp-2026"), "invite", ["reviser"])
    client.cookies.clear()
    for _ in range(4):
        assert client.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "faux"}).status_code == 401
        client.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "camille-mdp-2026"})
        client.cookies.clear()
    r = client.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "faux"})
    assert r.status_code == 401 and "Trop d&#39;essais" in r.text


def _jeton(client):  # noqa: F811
    return re.search(r"Bearer (\d+\.[A-Za-z0-9_-]+)", client.post("/raccourci/jeton").text).group(1)


def test_jeton_raccourci_tombe_au_nouveau_mot_de_passe(client, faux_comptes):  # noqa: F811
    jeton = _jeton(client)
    assert raccourci.verifier(jeton) == 1
    r = client.post("/compte", data={"actuel": "claunote", "nouveau": "nouveau-mdp-2026", "confirmation": "nouveau-mdp-2026"})
    assert "Mot de passe changé" in r.text
    assert raccourci.verifier(jeton) is None


def test_jeton_raccourci_tombe_quand_on_deconnecte_le_compte(client, faux_comptes):  # noqa: F811
    jeton = _jeton(client)
    faux_comptes.comptes[1]["generation"] += 1   # « Déconnecter » ce compte (page Comptes)
    comptes.oublier(1)
    assert raccourci.verifier(jeton) is None


def test_ancien_jeton_raccourci_rattache_au_compte(client, faux_comptes):  # noqa: F811
    jeton = _jeton(client)
    vu = raccourci.etat(1)
    for cle in ("generation", "mdp"):
        vu.pop(cle)
    main.db.etat_ecrire(raccourci._cle(1), main.json.dumps(vu))   # jeton créé avant ce contrôle
    assert raccourci.verifier(jeton) == 1 and "generation" in raccourci.etat(1)


def test_raccourci_jour_demande_le_droit_deposer(client, faux_comptes, monkeypatch):  # noqa: F811
    jeton = _jeton(client)
    client.cookies.clear()
    monkeypatch.setattr(comptes, "peut", lambda compte, droit: droit != "deposer")
    r = client.get("/raccourci/jour", headers={"Authorization": f"Bearer {jeton}"})
    assert r.status_code == 403


def test_deconnecter_partout_retire_les_jetons_raccourci(client):  # noqa: F811
    jeton = _jeton(client)
    client.post("/securite/deconnecter-partout", data={"appareils_aussi": "1"})
    assert raccourci.verifier(jeton) is None


def test_cloudflared_sans_entete_refuse(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(appareils, "cloudflared_sans_entete", lambda request: True)
    assert client.get("/connexion").status_code == 403


def test_vraie_adresse_derriere_caddy(monkeypatch):
    monkeypatch.setattr(appareils, "ips_caddy", lambda age_max=60: {"172.18.0.4"})
    r = type("R", (), {"headers": {"x-claunote-client": "10.8.0.7"}, "client": type("C", (), {"host": "172.18.0.4"})()})()
    assert appareils.ip_client(r) == "10.8.0.7"
    r.client.host = "10.8.0.66"   # pas Caddy : l'en-tête est ignoré (n'importe qui peut l'écrire)
    assert appareils.ip_client(r) == "10.8.0.66"


def test_mot_de_passe_par_defaut_reconnu_meme_avec_un_autre_identifiant(monkeypatch, faux_comptes):
    faux_comptes.comptes[1]["hash"] = None
    for etape in ("migrer_forfait", "migrer_essentiel", "migrer_notes"):
        monkeypatch.setattr(comptes, etape, lambda: None)
    monkeypatch.setattr(comptes.db, "etat_valeur", lambda cle: None)
    monkeypatch.setenv("CLAUNOTE_UTILISATEUR", "prof")
    monkeypatch.setenv("CLAUNOTE_MOT_DE_PASSE", "claunote")
    comptes.migrer()
    assert faux_comptes.comptes[1]["mdp_defaut"] is True


def test_lien_d_un_autre_site_ne_marque_pas_les_alertes_vues():
    requete = lambda site: type("R", (), {"headers": {"sec-fetch-site": site} if site else {}})()  # noqa: E731
    assert not main._navigation_interne(requete("cross-site")) and not main._navigation_interne(requete("same-site"))
    assert all(main._navigation_interne(requete(s)) for s in ("same-origin", "none", None))


def test_compte_desactive_ne_consomme_plus_le_forfait(faux_comptes):
    i = faux_comptes.creer_compte("parti", auth.hacher("x" * 12), "invite", ["claude"])
    assert comptes.peut_claude(i)
    faux_comptes.comptes[i]["actif"] = False
    comptes.oublier(i)
    assert not comptes.peut_claude(i)
