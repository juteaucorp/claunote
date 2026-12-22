"""Répartition du disque (page État) : lue dans /maj/disque.json écrit par le service maj."""
import json

from claunote import disque, main
from tests.test_site import anonyme, client  # noqa: F401  (fixtures)
from tests.test_site_sante import sans_ia  # noqa: F401

MESURE = {
    "le": "2026-12-07T09:00:00+00:00", "projet": "claunote",
    "totaux": [
        {"Type": "Images", "TotalCount": "9", "Active": "7", "Size": "14.2GB", "Reclaimable": "6.1GB (42%)"},
        {"Type": "Containers", "TotalCount": "8", "Active": "8", "Size": "120MB", "Reclaimable": "0B (0%)"},
        {"Type": "Local Volumes", "TotalCount": "11", "Active": "10", "Size": "6.5GB", "Reclaimable": "0B"},
        {"Type": "Build Cache", "TotalCount": "80", "Active": "0", "Size": "11.8GB", "Reclaimable": "11.8GB"},
    ],
    "detail": {"Images": [
        {"Repository": "claunote-lecture", "Tag": "latest", "Size": "4.1GB", "Containers": "1"},
        {"Repository": "<none>", "Tag": "<none>", "Size": "4.0GB", "Containers": "0"},
        {"Repository": "ollama/ollama", "Tag": "0.40.21", "Size": "3.2GB", "Containers": "1"}],
        "Volumes": [{"Name": "claunote_pgdata19", "Size": "1.9GB", "Links": "1"},
                    {"Name": "claunote_ollama", "Size": "2.4GB", "Links": "1"},
                    {"Name": "claunote_lecture", "Size": "1.6GB", "Links": "1"},
                    {"Name": "claunote_secrets", "Size": "4kB", "Links": "2"},
                    {"Name": "claunote_caddy", "Size": "600MB", "Links": "1"}], "BuildCache": 80}}


def test_octets():
    assert disque.octets("14.2GB") == 14.2e9
    assert disque.octets("6.1GB (42%)") == 6.1e9
    assert disque.octets("512MiB") == 512 * 1024 ** 2
    assert disque.octets("0B") == 0 and disque.octets(None) == 0 and disque.octets("N/A") == 0


def test_repartition(tmp_path):
    f = tmp_path / "disque.json"
    f.write_text(json.dumps(MESURE))
    r = disque.repartition(f, utilise_go=43.0)
    noms = [p["nom"] for p in r["parts"]]
    assert noms[0] == "Images Docker" and "Cache de construction" in noms and "Base de données" in noms
    assert "Modèles Ollama" in noms and "Autres volumes (secrets, Caddy, Pronote…)" in noms
    systeme = next(p for p in r["parts"] if p["nom"].startswith("Système"))
    assert 9 < systeme["go"] < 15          # 43 Go utilisés − ~32,6 Go déclarés par Docker
    assert r["liberable_go"] == round((6.1e9 + 11.8e9) / disque.GO, 1)
    assert "1 inutilisée" in r["parts"][0]["detail"] and r["le"].year == 2026
    assert disque.repartition(tmp_path / "absent.json") is None
    (tmp_path / "casse.json").write_text("{")
    assert disque.repartition(tmp_path / "casse.json") is None


def test_page_etat_affiche_la_repartition(client, monkeypatch, tmp_path):
    f = tmp_path / "disque.json"
    f.write_text(json.dumps(MESURE))
    monkeypatch.setattr(disque, "REPARTITION_FICHIER", f)
    monkeypatch.setattr(disque, "etat", lambda *a, **k: {"total_go": 58.8, "libre_go": 15.5, "utilise_go": 43.3,
                                                      "part_libre": 0.26, "niveau": "ok", "phrase": "16 Go libres"})
    page = client.get("/etat/ressources").text
    assert 'class="jauge-repartition"' in page and "Cache de construction" in page
    assert "Base de données" in page and "Go libérables" in page and "Système et autres" in page


def test_page_etat_sans_mesure(client, monkeypatch, tmp_path):
    monkeypatch.setattr(disque, "REPARTITION_FICHIER", tmp_path / "rien.json")
    monkeypatch.setattr(disque, "etat", lambda *a, **k: {"total_go": 58.8, "libre_go": 15.5, "utilise_go": 43.3,
                                                      "part_libre": 0.26, "niveau": "ok", "phrase": "16 Go libres"})
    assert "pas encore mesurée" in client.get("/etat/ressources").text
