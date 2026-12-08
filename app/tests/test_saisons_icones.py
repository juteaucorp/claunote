"""Thèmes de saison et icône d'appli au choix (Réglages → Apparence), sans changer la DA."""
import datetime as dt
import json

from claunote import apparence
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)


def test_saison_du_jour():
    j = dt.date
    assert apparence.saison_du_jour(j(2026, 12, 8)) == "noel"
    assert apparence.saison_du_jour(j(2026, 12, 27)) == "hiver"
    assert apparence.saison_du_jour(j(2027, 2, 14)) == "hiver"
    assert apparence.saison_du_jour(j(2027, 4, 1)) == "printemps"
    assert apparence.saison_du_jour(j(2027, 7, 14)) == "ete"
    assert apparence.saison_du_jour(j(2026, 10, 10)) == "automne"
    assert apparence.saison_du_jour(j(2026, 10, 31)) == "halloween"


def test_par_defaut_rien_ne_change(client):
    ap = apparence.lire({"id": 1})
    assert ap["saison"] == "aucune" and ap["saison_active"] == "" and ap["icone"] == "claunote"
    page = client.get("/bibliotheque").text
    assert 'class="saison"' not in page and "--couleur-saison" not in page
    assert '<link rel="apple-touch-icon" href="/static/icone-180.png">' in page
    m = client.get("/manifest.webmanifest")
    assert m.headers["cache-control"] == "private, no-cache"
    assert json.loads(m.text)["icons"][0]["src"] == "/static/icone-192.png"


def test_saison_et_icone_enregistrees(client):
    r = client.post("/reglages/apparence", data={"mode": "clair", "style": "claunote", "saison": "hiver",
                                                  "icone": "sombre"}, follow_redirects=True)
    assert 'name="saison" value="hiver" checked' in r.text and 'name="icone" value="sombre" checked' in r.text
    page = client.get("/bibliotheque").text
    assert 'data-saison="hiver"' in page and "--couleur-saison: #5b8fc9" in page
    assert "--accent: #d97757" in page   # la DA reste celle de Claunote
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
