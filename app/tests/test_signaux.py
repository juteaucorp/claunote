"""Autres signaux d'une panne : IODA, RIPEstat, Cloudflare Radar, Bluesky (réponses simulées, jamais Internet)."""
import datetime as dt
import json

import httpx
import pytest

from claunote import incidents, signaux
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

UTC = dt.timezone.utc
M = dt.datetime(2026, 12, 19, 14, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _reglages(monkeypatch):
    valeurs = {}
    monkeypatch.setattr(signaux, "reglage", lambda cle: valeurs.get(cle, ""))
    signaux._session.clear()
    return valeurs


def _client(gerer):
    def enveloppe(request):
        r = gerer(request)
        if r is None:
            return httpx.Response(404)
        statut, corps = r if isinstance(r, tuple) else (200, r)
        return httpx.Response(statut, text=json.dumps(corps))
    return httpx.Client(transport=httpx.MockTransport(enveloppe))


def test_ioda_alerte_en_cours_puis_revenue():
    t = int((M - dt.timedelta(minutes=40)).timestamp())
    alertes = {"data": [{"datasource": "bgp", "time": t, "level": "critical"},
                        {"datasource": "ping-slash24", "time": t, "level": "warning"},
                        {"datasource": "ping-slash24", "time": t + 600, "level": "normal"}]}
    s = signaux.ioda(3215, _client(lambda r: alertes if "entityCode=3215" in str(r.url) else None), M)
    assert s["etat"] == "alerte" and "routes BGP" in s["texte"] and "ping" not in s["texte"]
    s = signaux.ioda(3215, _client(lambda r: {"data": []}), M)
    assert s["etat"] == "normal"
    assert signaux.ioda(3215, _client(lambda r: (500, {})), M)["etat"] == "inconnu"


def test_ripestat_reseau_qui_disparait():
    def vis(v4, v6=(0, 0)):
        return {"data": {"visibility": {"v4": {"ris_peers_seeing": v4[0], "total_ris_peers": v4[1]},
                                        "v6": {"ris_peers_seeing": v6[0], "total_ris_peers": v6[1]}}}}
    assert signaux.ripestat(16276, _client(lambda r: vis((330, 340), (0, 330))))["etat"] == "normal"   # sans IPv6
    s = signaux.ripestat(16276, _client(lambda r: vis((100, 340), (90, 330))))
    assert s["etat"] == "alerte" and "29 %" in s["texte"]


def test_radar_sans_jeton_puis_panne(_reglages):
    assert signaux.radar(3215, _client(lambda r: None), M)["etat"] == "inconnu"
    _reglages["CLOUDFLARE_RADAR_TOKEN"] = "abc"

    def gerer(r):
        assert r.headers["Authorization"] == "Bearer abc"
        if "annotations/outages" in str(r.url):
            return {"result": {"annotations": [
                {"startDate": "2026-12-19T13:10:00Z", "endDate": None, "outage": {"outageCause": "POWER_OUTAGE"}},
                {"startDate": "2026-12-18T01:00:00Z", "endDate": "2026-12-18T02:00:00Z"}]}}
        return {"result": {"trafficAnomalies": []}}
    s = signaux.radar(3215, _client(gerer), M)
    assert s["etat"] == "alerte" and "power outage" in s["texte"]
    s = signaux.radar(3215, _client(lambda r: {"result": {"annotations": [], "trafficAnomalies": []}}), M)
    assert s["etat"] == "normal"
    assert "refusé" in signaux.radar(3215, _client(lambda r: (403, {})), M)["texte"]


def test_bluesky_compte_les_messages_de_l_heure(_reglages):
    posts = {"posts": [{"uri": f"at://x/{i}"} for i in range(8)]}
    s = signaux.bluesky("Orange", _client(lambda r: posts), M)   # mêmes 8 messages pour les 2 recherches
    assert s["etat"] == "normal" and s["texte"].startswith("8 messages")

    def gerer(r):
        q = r.url.params["q"]
        return {"posts": [{"uri": f"at://{q}/{i}"} for i in range(6)]}
    assert signaux.bluesky("Orange", _client(gerer), M)["etat"] == "alerte"   # 12 messages
    s = signaux.bluesky("Orange", _client(lambda r: (403, {})), M)
    assert s["etat"] == "inconnu" and "sans compte" in s["texte"]


def test_bluesky_avec_mot_de_passe_d_application(_reglages):
    _reglages.update(BLUESKY_IDENTIFIANT="moi.bsky.social", BLUESKY_MOT_DE_PASSE="abcd-efgh-ijkl-mnop")
    vus = []

    def gerer(r):
        vus.append(str(r.url))
        if r.url.path.endswith("createSession"):
            return {"accessJwt": "jwt"}
        assert r.headers["Authorization"] == "Bearer jwt" and r.url.host == "bsky.social"
        return {"posts": []}
    assert signaux.bluesky("Teams", _client(gerer), M)["etat"] == "normal"
    assert sum("createSession" in u for u in vus) == 1


def test_releve_complet_selon_le_catalogue():
    c = _client(lambda r: None)
    assert [s["source"] for s in signaux.relever(incidents.CATALOGUE["orange"], "Orange", c, M)] == \
        ["ioda", "ripestat", "radar", "bluesky"]
    assert [s["source"] for s in signaux.relever(incidents.CATALOGUE["youtube"], "YouTube", c, M)] == ["bluesky"]


def test_reseau_coupe_garde_la_panne_en_cours(monkeypatch):
    champs = {}
    monkeypatch.setattr(incidents.db, "incident_maj", lambda i, **c: champs.update(c))
    monkeypatch.setattr(incidents.db, "etat_valeur", lambda cle: None)
    monkeypatch.setattr(incidents, "_liens_articles", lambda inc: [])
    alerte = [{"source": "ioda", "nom": "IODA", "etat": "alerte", "texte": "coupure vue de l'extérieur", "url": ""}]
    monkeypatch.setattr(incidents.signaux, "relever", lambda *a, **k: alerte)
    debut = M - dt.timedelta(hours=13)
    inc = {"id": 1, "service": "orange", "nom": "Orange", "statut": "en_cours", "debut": debut, "pages": [],
           "pages_le": M, "downdetector": "", "signalements": None, "officiel": None, "articles": ["k"],
           "dernier_article": debut, "journal": [], "suivi": False}
    incidents.relever(inc, _client(lambda r: None), maintenant=M)
    assert champs.get("statut") is None   # 13 h sans article, mais le réseau est coupé : pas clos
    assert champs["journal"][-1]["texte"] == "IODA : coupure vue de l'extérieur"
    assert champs["signalements"]["autres"] == alerte
    assert incidents.analyse({**inc, **champs}) == "Coupure vue de l'extérieur (IODA)"


def test_reglages_du_suivi_des_pannes(client, monkeypatch):
    from claunote import reglages
    from tests.conftest import patcher_site
    patcher_site(monkeypatch, "_noter_reglage", lambda *a: None)
    ecrits = {}
    monkeypatch.setattr(reglages, "ecrire", lambda cle, v, compte_id=None: ecrits.__setitem__(cle, v))
    r = client.post("/reglages/installation/pannes", data={"radar_jeton": "jeton123", "bsky_id": "@moi.bsky.social",
                                                           "bsky_mdp": ""}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#pannes")
    assert ecrits == {"BLUESKY_IDENTIFIANT": "moi.bsky.social", "CLOUDFLARE_RADAR_TOKEN": "jeton123"}   # mdp vide gardé
    assert client.post("/reglages/installation/pannes", data={"bsky_id": "<script>"}).status_code == 400
    ecrits.clear()
    client.post("/reglages/installation/pannes", data={"effacer": "1"})
    assert set(ecrits) == {"CLOUDFLARE_RADAR_TOKEN", "BLUESKY_IDENTIFIANT", "BLUESKY_MOT_DE_PASSE"}
    assert not any(ecrits.values())
    assert "Suivi des pannes (facultatif, gratuit)" in client.get("/reglages/installation").text
