"""Page État (admin) : santé de la VM, conteneurs, pages lentes, test de restauration et son bouton."""
import datetime as dt
import json

import pytest

from claunote import db, kdrive_seul, main, sante
from tests.test_site import anonyme, client  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def sans_ia(monkeypatch):
    monkeypatch.setattr(db, "bilan_ia", lambda h, *a: [])
    monkeypatch.setattr(db, "appels_ia", lambda n, *a: [])


def _vue():
    maintenant = dt.datetime.now(dt.timezone.utc)
    serie = [{"le": maintenant - dt.timedelta(minutes=15 * i), "cpu": 10 + i, "cpu_max": 30 + i, "ram_pct": 50,
              "ram_max": 60, "swap_mo": 0, "charge": 0.2} for i in range(5, 0, -1)]
    return {"derniere": {"le": maintenant, "cpu": 23.4, "ram_pct": 61.0, "ram_mo": 5000, "ram_total_mo": 8000,
                         "swap_mo": 120, "charge": 0.4, "disque_libre_go": 18.2, "base_mo": 640.0},
            "serie": serie, "pages": [{"chemin": "/actualites", "n": 6, "moyenne_ms": 2500.0, "p95_ms": 4000.0,
                                        "max_ms": 4100.0}],
            "actualites": {"n": 6, "moyenne_ms": 2500.0, "max_ms": 4100.0},
            "conteneurs": {"le": "2026-12-07T09:00:00+01:00", "frais": True, "liste": [
                {"service": "worker", "etat": "restarting", "sante": "", "statut": "Restarting (1)", "cpu": "0%",
                 "memoire": "80MiB", "memoire_pct": "1%", "probleme": "redémarre en boucle"},
                {"service": "web", "etat": "running", "sante": "", "statut": "Up 2 hours", "cpu": "1.2%",
                 "memoire": "180MiB", "memoire_pct": "2.3%", "probleme": None}]},
            "seuil_actualites": 2000.0, "coeurs": 4}


def test_page_etat_sante_et_sauvegardes(client, monkeypatch):
    monkeypatch.setattr(sante, "vue", _vue)
    monkeypatch.setattr(kdrive_seul, "actif", lambda: True)
    client.etat["sauvegarde_kdrive"] = json.dumps({"le": "2026-12-07T03:00:05+01:00", "taille": 12_400_000, "erreur": None})
    client.etat["restauration_test"] = json.dumps({
        "le": "2026-12-07T04:00:00+01:00", "ok": True, "dernier_ok": "2026-12-07T04:00:00+01:00",
        "sauvegarde": "claunote-2026-12-07.dump.chiffre", "duree": 42, "tables": 48, "lignes": {"comptes": 2}})
    page = client.get("/etat/ressources").text
    assert 'id="sante"' in page and "23 %" in page and "4 cœurs" in page and "18.2 Go" in page
    assert "2.5 s" in page and "<code>/actualites</code>" in page and "redémarre en boucle" in page
    assert 'class="moy"' in page and "<title>" in page                    # courbes avec infobulles
    page = client.get("/etat/sauvegardes").text
    assert "<h1>Sauvegardes</h1>" in page and "2026-12-07 à 03:00" in page and "12.4 Mo" in page
    assert "réussi" in page and "48 tables, 2 comptes" in page and 'hx-post="/etat/restauration"' in page

    client.etat["restauration_test"] = json.dumps({"le": "2026-12-07T04:00:00+01:00", "ok": False,
                                                   "erreur": "mauvaise clé", "dernier_ok": None})
    page = client.get("/etat/sauvegardes").text
    assert "raté" in page and "mauvaise clé" in page

    r = client.post("/etat/restauration")
    assert "Test lancé" in r.text and client.etat["restauration_demandee"] == "1"
    assert any(j["type"] == "restauration_demandee" for j in client.journal)
    assert "Test demandé" in client.get("/etat/sauvegardes").text


def test_restauration_hors_kdrive_seul_et_conteneurs_absents(client, monkeypatch):
    v = _vue()
    v["conteneurs"] = {"le": None, "frais": False, "liste": []}
    monkeypatch.setattr(sante, "vue", lambda: v)
    monkeypatch.setattr(kdrive_seul, "actif", lambda: False)
    assert "docker compose up -d --build maj" in client.get("/etat/ressources").text
    assert "qu'en stockage « kDrive seul »" in client.get("/etat/sauvegardes").text
    assert "rien à tester" in client.post("/etat/restauration").text and "restauration_demandee" not in client.etat


def test_pages_chronometrees_par_route(client, monkeypatch):
    notes = []
    monkeypatch.setattr(main.CHRONO, "noter", lambda chemin, ms: notes.append(chemin))
    client.get("/doc/1")
    client.get("/static/style.css")
    assert notes == ["/doc/{doc_id}"]                                     # la route, jamais le numéro


def test_invite_ne_voit_pas_la_sante(client, monkeypatch):
    from claunote import comptes
    monkeypatch.setattr(comptes, "est_admin", lambda c: False)
    monkeypatch.setattr(sante, "vue", lambda: (_ for _ in ()).throw(AssertionError("lu pour un invité")))
    assert 'id="sante"' not in client.get("/etat").text
