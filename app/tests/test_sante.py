"""Santé de la VM : mesures /proc, temps des pages, conteneurs, alertes (sans base)."""
import json

from claunote import db, sante


def test_temps_des_pages_regroupes_par_5_min_puis_ecrits():
    ecrites = []
    c = sante.Chrono(ecrire=ecrites.extend)
    c._fenetre = 1000 * sante.FENETRE
    t0 = c._fenetre
    for ms in (100, 200, 300, 4000):
        c.noter("/actualites", ms, t0 + 10)
    c.noter("/cours/{doc_id}", 50, t0 + 20)
    assert ecrites == []
    c.noter("/cours/{doc_id}", 60, t0 + sante.FENETRE + 1)      # fenêtre suivante : la précédente part en base
    for _ in range(50):
        if ecrites:
            break
        import time
        time.sleep(0.01)
    lignes = {l["chemin"]: l for l in ecrites}
    assert lignes["/actualites"]["n"] == 4 and lignes["/actualites"]["moyenne_ms"] == 1150
    assert lignes["/actualites"]["max_ms"] == 4000 and lignes["/cours/{doc_id}"]["n"] == 1
    assert sante.a_mesurer("/actualites", "GET") and not sante.a_mesurer("/static/style.css", "GET")
    assert not sante.a_mesurer("/generations", "GET") and not sante.a_mesurer("/notes/1", "POST")


def test_cpu_et_memoire_lus_dans_proc(monkeypatch, tmp_path):
    valeurs = iter([(100, 1000), (400, 1600)])
    monkeypatch.setattr(sante, "_lire_cpu", lambda: next(valeurs))
    sante._cpu["avant"] = None
    assert sante.cpu_pct() is None and sante.cpu_pct() == 50.0
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:  8192000 kB\nMemFree: 100 kB\nMemAvailable: 2048000 kB\n"
                       "SwapTotal: 1024000 kB\nSwapFree: 512000 kB\nHugePages_Total: 0\n")
    vrai_open = open
    monkeypatch.setattr("builtins.open", lambda f, *a, **k: vrai_open(meminfo if f == "/proc/meminfo" else f, *a, **k))
    m = sante.memoire()
    assert m == {"ram_mo": 6000, "ram_total_mo": 8000, "ram_pct": 75.0, "swap_mo": 500}


def test_conteneurs_lus_et_pannes_reperees(tmp_path):
    f = tmp_path / "conteneurs.json"
    f.write_text(json.dumps({"le": "2026-12-07T09:00:00+01:00", "ps": [
        {"Name": "claunote-web-1", "Service": "web", "State": "running", "Health": "", "Status": "Up 2 hours", "ExitCode": 0},
        {"Name": "claunote-worker-1", "Service": "worker", "State": "restarting", "Status": "Restarting (1)", "ExitCode": 1},
        {"Name": "claunote-ollama-1", "Service": "ollama", "State": "exited", "Status": "Exited (0)", "ExitCode": 0},
        {"Name": "claunote-lecture-1", "Service": "lecture", "State": "exited", "Status": "Exited (137)", "ExitCode": 137},
        {"Name": "claunote-db-1", "Service": "db", "State": "running", "Health": "unhealthy", "Status": "Up", "ExitCode": 0}],
        "stats": [{"Name": "claunote-web-1", "CPUPerc": "1.2%", "MemUsage": "180MiB / 7.7GiB", "MemPerc": "2.3%"}]}))
    c = sante.conteneurs(f)
    assert c["frais"]
    par = {x["service"]: x for x in c["liste"]}
    assert par["web"]["probleme"] is None and par["web"]["memoire"] == "180MiB" and par["web"]["cpu"] == "1.2%"
    assert par["worker"]["probleme"] == "redémarre en boucle"
    assert par["ollama"]["probleme"] is None                         # arrêté exprès (modèles locaux éteints)
    assert "137" in par["lecture"]["probleme"] and "unhealthy" in par["db"]["probleme"]
    assert [x["service"] for x in c["liste"]][:3] == ["db", "lecture", "worker"]   # les pannes d'abord
    assert sante.conteneurs(tmp_path / "absent.json") == {"le": None, "frais": False, "liste": []}


def test_alertes_actualites_memoire_cpu_conteneur_espacees(monkeypatch):
    notifs = []
    monkeypatch.setattr(db, "notifier_compte", lambda compte, cle, titre, corps="", url="/": notifs.append((compte, titre, corps, url)))
    sante._alertes.clear()
    calme = [{"cpu": 20, "ram_pct": 50}] * 15
    sans_conteneur = {"frais": True, "liste": []}
    assert sante.verifier(calme, {"n": 3, "moyenne_ms": 400, "max_ms": 600}, sans_conteneur, 0) == []
    lente = {"n": 2, "moyenne_ms": 3400, "max_ms": 5100}
    assert sante.verifier(calme, lente, sans_conteneur, 0) == ["actualites"]
    assert notifs[0][0] is None and notifs[0][1] == "🐢 Actualités lente" and "3,4 s" in notifs[0][2] and "5,1 s" in notifs[0][2]
    assert notifs[0][3] == "/etat/ressources#sante"
    assert sante.verifier(calme, lente, sans_conteneur, 3600) == []          # pas deux fois en 6 h
    assert sante.verifier(calme, lente, sans_conteneur, 7 * 3600) == ["actualites"]
    pleine = [{"cpu": 99, "ram_pct": 95}] * 15
    assert sorted(sante.verifier(pleine, {"n": 0}, sans_conteneur, 0)) == ["cpu", "memoire"]
    pic = [{"cpu": 20, "ram_pct": 50}] * 14 + [{"cpu": 100, "ram_pct": 97}]
    sante._alertes.clear()
    assert sante.verifier(pic, {"n": 0}, sans_conteneur, 0) == []            # un pic d'une minute : rien
    panne = {"frais": True, "liste": [{"service": "worker", "probleme": "redémarre en boucle", "statut": "Restarting"}]}
    assert sante.verifier(calme, {"n": 0}, panne, 0) == ["conteneur:worker"]
    assert sante.verifier(calme, {"n": 0}, {**panne, "frais": False}, 9e9) == []   # chiffres trop vieux : pas d'alerte


def test_modeles_eteints_expres_jamais_en_panne(tmp_path, monkeypatch):
    """Docker force parfois leur arrêt (code 137) : ce n'est une panne que s'ils devaient tourner."""
    from claunote import maj
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    f = tmp_path / "conteneurs.json"
    f.write_text(json.dumps({"ps": [{"Name": s, "Service": s, "State": "exited", "ExitCode": 137} for s in ("ollama", "web")]}))
    assert all(c["probleme"] for c in sante.conteneurs()["liste"])
    (tmp_path / maj.LOCAUX_ETEINTS).write_text("oui")
    par = {c["service"]: c["probleme"] for c in sante.conteneurs()["liste"]}
    assert par["ollama"] is None and "137" in par["web"]
