"""Audit du 2026-12-07 : lecture de Claude bornée à son dossier, DNS rebinding, corps de requête bornés, défis Face ID."""
import http.server
import json
import subprocess
import tempfile
import threading
from pathlib import Path

import httpx
import pytest

from claunote import agent, cles, main, reseau
from tests.test_raccourci import _jeton
from tests.test_site import anonyme, client  # noqa: F401 (fixtures)
from claunote.pages import acces as pages_acces


# --- Claude ne lit que SON dossier de travail ---------------------------------------------------------------------

def _appel(monkeypatch, cwd, outils):
    vus = []
    monkeypatch.setattr(agent, "_lancer", lambda cmd, dossier, entree, timeout, tache: vus.append((cmd, dossier)) or
                        subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"result": "ok"}), stderr=""))
    monkeypatch.setattr(agent, "journal", lambda **k: None)
    with agent.forfait(True):
        assert agent.appeler_claude("x", cwd, outils=outils) == "ok"
    return vus[0]


def test_read_seulement_dans_le_dossier_de_travail(monkeypatch, tmp_path):
    # « Read » seul laissait lire /tmp/<travail d'un autre compte> (vérifié avec la CLI 2.1) : jamais plus
    cmd, _ = _appel(monkeypatch, tmp_path, ["Read"])
    permis = cmd[cmd.index("--allowedTools") + 1].split(",")
    assert permis == ["Read(./**)"] and "Read" not in permis
    cmd, _ = _appel(monkeypatch, tmp_path, ["WebSearch", "WebFetch", "Read"])
    assert cmd[cmd.index("--allowedTools") + 1].split(",") == ["WebSearch", "WebFetch", "Read(./**)"]
    interdits = cmd[cmd.index("--disallowedTools") + 1].split(",")
    assert {"Bash", "Edit", "Write", "Agent", "Task", "Workflow", "Skill"} <= set(interdits)


def test_pas_de_claude_a_la_racine_de_tmp(monkeypatch):
    # Actualités et la sonde lançaient Claude dans /tmp : il y lisait sans demander les dossiers des autres travaux
    _, dossier = _appel(monkeypatch, Path(tempfile.gettempdir()), None)
    assert Path(dossier).resolve() != Path(tempfile.gettempdir()).resolve()
    assert Path(dossier).name.startswith("claude-") and not Path(dossier).exists()   # vide, et effacé après l'appel


def test_dossier_de_travail_garde_quand_il_est_prive(monkeypatch, tmp_path):
    _, dossier = _appel(monkeypatch, tmp_path, ["Read"])
    assert dossier == tmp_path


# --- DNS rebinding : l'adresse est vérifiée au moment de la connexion -----------------------------------------------

@pytest.fixture
def serveur_local():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.shutdown()


def test_connexion_refusee_vers_le_reseau_local(serveur_local):
    port = serveur_local
    with httpx.Client(trust_env=False) as libre:   # témoin : sans la garde, le serveur local répond
        assert libre.get(f"http://127.0.0.1:{port}/").status_code == 200
    with httpx.Client(transport=reseau.transport(), trust_env=False) as garde:
        for hote in ("127.0.0.1", "localhost"):
            with pytest.raises(httpx.ConnectError, match="réseau local"):
                garde.get(f"http://{hote}:{port}/")


def test_nom_qui_change_d_adresse_entre_verification_et_connexion(monkeypatch, serveur_local):
    # Le nom répond une adresse publique au hook, puis 127.0.0.1 à la connexion : la connexion est refusée
    import socket
    port, vrai = serveur_local, socket.getaddrinfo
    reponses = iter([("93.184.215.14",), ("93.184.215.14",), ("127.0.0.1",)])

    def faux(hote, *a, **k):
        if hote != "piege.exemple":
            return vrai(hote, *a, **k)
        ip = next(reponses, ("127.0.0.1",))[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    monkeypatch.setattr(socket, "getaddrinfo", faux)
    from claunote import actualites
    assert actualites._hote_public(f"http://piege.exemple:{port}/")   # première réponse : publique
    with actualites._client() as c:
        c._mounts.clear()   # pas de proxy de l'environnement de test : la connexion directe est celle de la VM
        with pytest.raises(httpx.ConnectError, match="réseau local"):   # le hook est passé, la connexion non
            c.get(f"http://piege.exemple:{port}/")


def test_adresse_publique():
    assert reseau.adresse_publique("93.184.215.14") and reseau.adresse_publique("2606:4700::1111")
    for ip in ("127.0.0.1", "10.0.0.2", "192.168.1.1", "172.17.0.1", "169.254.169.254", "::1", "fe80::1%eth0",
               "100.64.0.1", "0.0.0.0", "pas une ip", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "64:ff9b::c0a8:101", "::192.168.1.1",
               "fec0::1", "224.0.0.1", "ff02::1"):
        assert not reseau.adresse_publique(ip), ip
    assert reseau.adresse_publique("64:ff9b::5db8:d70e")   # NAT64 vers un vrai site : un réseau en IPv6 seul en a besoin


# --- Corps des requêtes bornés -------------------------------------------------------------------------------------

def test_page_publique_corps_trop_gros(anonyme):  # noqa: F811
    r = anonyme.post("/connexion", content=b"a" * 10, headers={"Content-Length": str(main.CORPS_PUBLIC_MAX + 1),
                                                                "Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413
    r = anonyme.post("/connexion", content=iter([b"utilisateur=a&mot_de_passe=b"]),
                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 411   # envoi « chunked » sans taille : refusé avant d'être lu
    r = anonyme.post("/connexion", data={"utilisateur": "x", "mot_de_passe": "y"})
    assert r.status_code in (401, 403)   # un vrai formulaire passe toujours


def test_raccourci_note_chunked_borne(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.db, "ajouter_a_note_titree", lambda titre, m: 3)
    jeton = _jeton(client)
    client.cookies.clear()
    gros = iter([b"x" * 60_000, b"y" * 60_000])   # sans Content-Length : avant, lu en entier en mémoire
    r = client.post("/raccourci/note", content=gros, headers={"Authorization": f"Bearer {jeton}",
                                                              "Content-Type": "text/plain"})
    assert r.status_code == 413


def test_raccourci_envoi_multipart_chunked_borne(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pages_acces, "SCAN_MAX", 1000)
    jeton = _jeton(client)
    client.cookies.clear()
    corps = (b"--b\r\nContent-Disposition: form-data; name=\"f\"; filename=\"a.pdf\"\r\n"
             b"Content-Type: application/pdf\r\n\r\n" + b"%" * (2 * 1024 * 1024) + b"\r\n--b--\r\n")
    r = client.post("/raccourci/envoi", content=iter([corps[i:i + 65536] for i in range(0, len(corps), 65536)]),
                    headers={"Authorization": f"Bearer {jeton}", "Content-Type": "multipart/form-data; boundary=b"})
    assert r.status_code == 413


def test_longueur_illisible_pas_une_erreur_500(client, monkeypatch):  # noqa: F811
    jeton = _jeton(client)
    client.cookies.clear()
    r = client.post("/raccourci/note", content=b"x", headers={"Authorization": f"Bearer {jeton}",
                                                               "Content-Length": "abc", "Content-Type": "text/plain"})
    assert r.status_code in (400, 413)


# --- Défis Face ID : pas de mémoire qui grossit sans fin -----------------------------------------------------------

def test_defis_bornes(monkeypatch):
    monkeypatch.setattr(cles, "_defis", {})
    monkeypatch.setattr(cles, "DEFIS_MAX", 50)
    jetons = [cles._nouveau_defi()[0] for _ in range(200)]
    assert len(cles._defis) == 50 and jetons[-1] in cles._defis and jetons[0] not in cles._defis
    cles._defi(jetons[-1])
    with pytest.raises(cles.CleRefusee):
        cles._defi(jetons[-1])   # un défi ne sert qu'une fois
