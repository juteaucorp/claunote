"""Thèmes de saison et icône d'appli au choix (Réglages → Apparence), sans changer la DA."""
import datetime as dt
import json

from claunote import apparence
from tests.conftest import avec_style
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)


def test_saison_du_jour():
    j = dt.date
    assert apparence.saison_du_jour(j(2026, 12, 8)) == "hiver"
    assert apparence.saison_du_jour(j(2027, 2, 14)) == "hiver"
    assert apparence.saison_du_jour(j(2027, 4, 1)) == "printemps"
    assert apparence.saison_du_jour(j(2027, 7, 14)) == "ete"
    assert apparence.saison_du_jour(j(2026, 10, 10)) == "automne"


def test_par_defaut_rien_ne_change(client):
    ap = apparence.lire({"id": 1})
    assert ap["saison"] == "aucune" and ap["saison_active"] == "" and ap["icone"] == "claunote"
    page = client.get("/bibliotheque").text.replace("-noel.svg", ".svg")   # chapeau de Noël en décembre
    assert "data-saison" not in page and 'src="/static/logo.svg?v=' in page
    assert '<link rel="apple-touch-icon" href="/static/icone-180.png">' in page
    m = client.get("/manifest.webmanifest")
    assert m.headers["cache-control"] == "private, no-cache"
    assert json.loads(m.text)["icons"][0]["src"] == "/static/icone-192.png"


def test_saison_et_icone_enregistrees(client):
    r = client.post("/reglages/apparence", data={"mode": "clair", "style": "claunote", "saison": "hiver",
                                                  "icone": "sombre"}, follow_redirects=True)
    assert 'name="habillage" value="hiver" checked' in r.text and 'name="icone" value="sombre" checked' in r.text
    page = avec_style(client, "/bibliotheque").replace("-noel.svg", ".svg")
    assert 'data-saison="hiver"' in page and "--accent-plein: #2a6cab" in page   # toute l'appli change
    assert 'src="/static/logo-hiver.svg?v=' in page and '<meta name="theme-color" content="#eef4f9">' in page
    assert 'href="/static/icones/sombre-180.png"' in page
    icones = json.loads(client.get("/manifest.webmanifest").text)["icons"]
    assert {i["src"] for i in icones} == {"/static/icones/sombre-192.png", "/static/icones/sombre-512.png"}
    # Un formulaire sans saison ni icône (page cachée Vigie) n'y touche pas
    client.post("/reglages/apparence", data={"mode": "sombre", "style": "claunote"})
    ap = apparence.lire({"id": 1})
    assert ap["saison"] == "hiver" and ap["icone"] == "sombre" and ap["mode"] == "sombre"


def test_selon_la_date_et_valeurs_inconnues(client, monkeypatch):
    monkeypatch.setattr(apparence, "saison_du_jour", lambda jour=None: "printemps")
    client.post("/reglages/apparence", data={"mode": "auto", "style": "claunote", "saison": "auto", "icone": "x"})
    ap = apparence.lire({"id": 1})
    assert ap["saison_active"] == "printemps" and ap["icone"] == "claunote"
    client.post("/reglages/apparence", data={"mode": "auto", "style": "claunote", "saison": "<script>"})
    assert apparence.lire({"id": 1})["saison"] == "aucune"


def test_icone_vigie_seulement_apres_l_easter_egg(client):
    client.post("/reglages/apparence", data={"mode": "auto", "style": "claunote", "icone": "vigie"})
    assert apparence.lire({"id": 1})["icone"] == "claunote"
    assert 'value="vigie"' not in client.get("/reglages/apparence").text
    apparence.debloquer_vigie({"id": 1})
    client.post("/reglages/apparence", data={"mode": "auto", "style": "claunote", "icone": "vigie"})
    assert apparence.lire({"id": 1})["icone"] == "vigie"


def test_toutes_les_saisons_s_affichent(client):
    for cle in apparence.SAISONS:
        client.post("/reglages/apparence", data={"mode": "auto", "style": "claunote", "saison": cle})
        assert client.get("/reglages/apparence").status_code == 200


def test_fichiers_d_icones_presents():
    from pathlib import Path
    static = Path(apparence.__file__).parent / "static"
    for nom, (_, prefixe) in apparence.ICONES.items():
        for taille in (180, 192, 512):
            assert (static / f"{prefixe}-{taille}.png").is_file(), (nom, taille)


def test_vigie_gagne_sur_la_saison(client):
    apparence.debloquer_vigie({"id": 1})
    client.post("/reglages/apparence", data={"mode": "auto", "style": "vigie", "saison": "ete"})
    ap = apparence.lire({"id": 1})
    assert ap["saison"] == "ete" and ap["saison_active"] == ""
    assert "data-saison" not in client.get("/bibliotheque").text


def test_contraste_des_boutons():
    """Texte blanc sur --accent-plein de chaque saison : au moins 4,5:1 (règle d'Apple, cf. test_apple_hig)."""
    import re
    from pathlib import Path
    texte = (Path(apparence.__file__).parent / "templates" / "_saison.html").read_text(encoding="utf-8")
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in c]
        return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]
    pleins = re.findall(r"--accent-plein: (#[0-9a-f]{6})", texte)
    assert len(pleins) == 8
    for h in pleins:
        assert 1.05 / (lum(h) + .05) >= 4.5, h


def test_un_seul_choix_theme(client):
    """Réglages → Apparence : un seul choix « Thème » (Claunote, saisons, Vigie si débloqué)."""
    r = client.get("/reglages/apparence").text
    assert 'name="habillage" value="claunote" checked' in r and 'name="style"' not in r and 'name="saison"' not in r
    client.post("/reglages/apparence", data={"mode": "auto", "habillage": "automne"})
    ap = apparence.lire({"id": 1})
    assert ap["style"] == "claunote" and ap["saison_active"] == "automne"
    client.post("/reglages/apparence", data={"mode": "auto", "habillage": "vigie"})
    assert apparence.lire({"id": 1})["style"] == "claunote"   # pas encore débloqué
    apparence.debloquer_vigie({"id": 1})
    r = client.post("/reglages/apparence", data={"mode": "auto", "habillage": "vigie"}, follow_redirects=True).text
    assert apparence.lire({"id": 1})["style"] == "vigie" and 'name="habillage" value="vigie" checked' in r
    client.post("/reglages/apparence", data={"mode": "auto", "habillage": "claunote"})
    ap = apparence.lire({"id": 1})
    assert ap["style"] == "claunote" and ap["saison"] == "aucune"
