import datetime as dt
import json

import pytest

from claunote import maj
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from tests.conftest import patcher_site


@pytest.fixture
def dossier(tmp_path, monkeypatch):
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    (tmp_path / "vu").write_text(dt.datetime.now(dt.timezone.utc).isoformat())
    return tmp_path


def test_absent_sans_service(tmp_path, monkeypatch):
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    assert not maj.present()
    (tmp_path / "vu").write_text((dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)).isoformat())
    assert not maj.present()   # service arrêté depuis 5 min
    assert maj.disponibles() == 0 and maj.etat()["en_cours"] is False


def test_demander_n_accepte_que_les_actions_prevues(dossier):
    with pytest.raises(ValueError):
        maj.demander("rm -rf /")
    maj.demander("mettre_a_jour")
    assert (dossier / "demande").read_text() == "mettre_a_jour"
    with pytest.raises(RuntimeError):   # une seule action à la fois
        maj.demander("verifier")


def test_etat_lu(dossier):
    (dossier / "etat.json").write_text(json.dumps({
        "statut": "ok", "message": "Vérifié.", "retard": 2, "fin": "2026-10-26T12:00:00+00:00",
        "version": {"id": "abc1234", "le": "2026-10-20T10:00:00+02:00", "titre": "Ancienne"},
        "nouveautes": [{"id": "d1", "le": "2026-10-25T10:00:00+02:00", "titre": "Nouvelle page"}]}))
    e = maj.etat()
    assert e["version"]["id"] == "abc1234" and e["nouveautes"][0]["le"].day == 25 and not e["en_cours"]
    assert maj.disponibles() == 2


def test_page_mise_a_jour(client, dossier):
    (dossier / "etat.json").write_text(json.dumps({
        "statut": "ok", "message": "Vérifié.", "retard": 1,
        "version": {"id": "abc1234", "le": "2026-10-20T10:00:00+02:00", "titre": "Ancienne"},
        "nouveautes": [{"id": "d1", "le": "2026-10-25T10:00:00+02:00", "titre": "Nouvelle page"}]}))
    r = client.get("/mise-a-jour")
    assert r.status_code == 200
    assert "abc1234" in r.text and "1 nouveauté(s) disponible(s)" in r.text and "Nouvelle page" in r.text
    assert "Tout mettre à jour" in r.text and "ne tourne pas encore" not in r.text
    assert "1 nouveauté" in client.get("/reglages").text   # page Réglages


def test_mise_a_jour_sans_mot_de_passe(client, dossier):
    r = client.post("/mise-a-jour/mettre_a_jour")
    assert (dossier / "demande").read_text() == "mettre_a_jour"
    assert 'hx-trigger="every 2s"' in r.text and "En attente du service maj" in r.text
    assert 'type="password"' not in client.get("/mise-a-jour").text
    assert client.post("/mise-a-jour/supprimer").status_code == 404


def test_verifier(client, dossier):
    client.post("/mise-a-jour/verifier")
    assert (dossier / "demande").read_text() == "verifier"


def test_sans_service_maj(client, tmp_path, monkeypatch):
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    r = client.get("/mise-a-jour")
    assert "ne tourne pas encore" in r.text
    r = client.post("/mise-a-jour/mettre_a_jour")
    assert "ne tourne pas sur la VM" in r.text and not (tmp_path / "demande").exists()


def test_reservee_aux_connectes(anonyme, dossier):
    assert anonyme.post("/mise-a-jour/verifier").status_code == 401
    assert not (dossier / "demande").exists()


def test_explique_le_jeton_github(client, dossier):
    (dossier / "etat.json").write_text(json.dumps({
        "action": "verifier", "statut": "erreur",
        "message": "Vérification impossible : GitHub refuse l'accès (dépôt privé) : ajoute GITHUB_TOKEN dans le .env de la VM."}))
    r = client.get("/mise-a-jour")
    assert "Dépôt privé : donne un jeton GitHub" in r.text and "Contents → Read-only" in r.text


def test_code_pas_encore_installe(client, dossier):
    """git pull fait à la main : rien de neuf sur GitHub, mais ce qui tourne est plus ancien que le code."""
    (dossier / "etat.json").write_text(json.dumps({
        "statut": "ok", "action": "verifier", "retard": 0, "a_installer": ["web", "worker"],
        "version": {"id": "abc1234", "le": "2026-10-20T10:00:00+02:00", "titre": "Version"}}))
    assert maj.disponibles() == 1
    r = client.get("/mise-a-jour")
    assert "Pas encore installé" in r.text and "web, worker" in r.text and "À jour." not in r.text


def test_pendant_une_longue_action_aucune_commande_proposee(client, dossier):
    """La boucle du service ne signe pas pendant une action : le site ne doit pas croire le service arrêté."""
    vieux = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=8)).isoformat()
    (dossier / "vu").write_text(vieux)                                   # boucle muette depuis 8 min
    (dossier / "etat.json").write_text(json.dumps({"action": "mettre_a_jour", "statut": "en_cours", "debut": vieux,
                                                   "message": "Construction de lecture…"}))
    assert maj.present() and maj.action_en_cours()                       # ancien script : sans signal d'action
    r = client.get("/mise-a-jour")
    assert "ne tourne pas encore" not in r.text and "docker compose up" not in r.text
    assert "N'exécute aucune commande" in r.text and "Construction de lecture" in r.text
    (dossier / "action-vu").write_text(dt.datetime.now(dt.timezone.utc).isoformat())   # nouveau script
    (dossier / "etat.json").write_text(json.dumps({"statut": "en_cours", "debut": (dt.datetime.now(dt.timezone.utc)
                                                   - dt.timedelta(hours=5)).isoformat()}))
    assert maj.action_en_cours()                                         # signal frais : même après 5 h


def test_action_coupee_net_par_un_redemarrage(client, dossier):
    """Machine redémarrée en pleine action : la boucle revient, l'état « en cours » n'est plus vrai."""
    il_y_a = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=20)).isoformat()
    (dossier / "etat.json").write_text(json.dumps({"action": "mettre_a_jour", "statut": "en_cours", "debut": il_y_a}))
    e = maj.etat()                                                       # « vu » frais (fixture) : la boucle tourne
    assert not e["en_cours"] and e["statut"] == "erreur" and "interrompue" in e["message"]
    maj.demander("mettre_a_jour")                                        # on peut relancer


def test_bandeau_worker_pendant_une_mise_a_jour(client, dossier, monkeypatch):
    from claunote import main
    patcher_site(monkeypatch, "etat_service", lambda: {"connu": True, "vivant": False, "vu": dt.datetime.now(dt.timezone.utc)})
    (dossier / "action-vu").write_text(dt.datetime.now(dt.timezone.utc).isoformat())
    texte, detail, _ = main.bandeau_service()
    assert "Mise à jour en cours" in texte and "docker" not in detail
    (dossier / "action-vu").unlink()
    texte, detail, _ = main.bandeau_service()
    assert "ne répond plus" in texte and "si aucune mise à jour n'est en cours" in detail


def test_modeles_locaux_eteints_par_le_service(dossier):
    assert "s'arrêtent" in maj.locaux(True)
    assert (dossier / "locaux_eteints").exists() and (dossier / "demande").read_text() == "verifier"
    (dossier / "demande").unlink()
    assert "redémarrent" in maj.locaux(False)
    assert not (dossier / "locaux_eteints").exists() and (dossier / "locaux_allumer").exists()


def test_conso_triee_par_processeur(dossier):
    assert maj.conso() == ([], None)
    (dossier / "etat.json").write_text(json.dumps({"conso_le": "2026-10-28T18:00:00+01:00", "conso": [
        {"nom": "web", "cpu": "1.5%", "mem": "120MiB"}, {"nom": "ollama", "cpu": "312.0%", "mem": "2.1GiB"}]}))
    lignes, le = maj.conso()
    assert [c["nom"] for c in lignes] == ["ollama", "web"] and le.hour == 18


def test_retour_arriere_automatique_affiche(client, dossier):
    (dossier / "etat.json").write_text(json.dumps({
        "action": "mettre_a_jour", "statut": "erreur", "retard": 1,
        "message": "Retour arrière automatique : la nouvelle version ne démarrait pas (web redémarre en boucle).",
        "retour": {"de": "def5678", "vers": "abc1234", "raison": "web redémarre en boucle",
                   "le": "2026-12-08T20:00:00+00:00"},
        "version": {"id": "abc1234", "le": "2026-12-08T10:00:00+00:00", "titre": "Ancienne"},
        "nouveautes": [{"id": "def5678", "le": "2026-12-08T19:00:00+00:00", "titre": "Nouvelle"}]}))
    r = client.get("/mise-a-jour")
    assert "Retour arrière automatique" in r.text and "def5678" in r.text and "web redémarre en boucle" in r.text
    assert "Tout mettre à jour" in r.text   # on peut réessayer plus tard


def test_version_de_claude_code_gardee_affichee(client, dossier):
    (dossier / "etat.json").write_text(json.dumps({
        "action": "mettre_a_jour", "statut": "ok", "message": "Mis à jour en 4 min 2 s.",
        "claude": {"gardee": "2.1.358", "refusee": "2.1.400", "raison": "forfait pas reconnu : Not logged in"}}))
    t = client.get("/mise-a-jour").text
    assert "Claude Code reste en version 2.1.358" in t and "La version 2.1.400 ne répond pas" in t and "Not logged in" in t


def test_vivant_sans_connexion(anonyme, monkeypatch):
    """Le service maj vérifie la santé après une mise à jour : site + base, sans compte."""
    import contextlib
    from claunote import db

    class Conn:
        def execute(self, sql):
            assert sql == "SELECT 1"

    monkeypatch.setattr(db, "connect", contextlib.contextmanager(lambda: (yield Conn())))
    r = anonyme.get("/vivant")
    assert r.status_code == 200 and r.text == "ok"

    @contextlib.contextmanager
    def en_panne():
        raise OSError("base arrêtée")
        yield

    monkeypatch.setattr(db, "connect", en_panne)
    r = anonyme.get("/vivant")
    assert r.status_code == 503 and "arrêtée" not in r.text   # aucun détail d'erreur montré


def test_action_sh_garde_de_quoi_revenir():
    """Le retour arrière ne marche que si l'image d'avant est gardée AVANT la construction et la santé vérifiée
    AVANT de noter la version comme installée (sinon la prochaine mise à jour croirait tout à jour)."""
    from pathlib import Path
    s = (Path(__file__).parents[2] / "infra/maj/action.sh").read_text()
    bloc = s[s.index("  mettre_a_jour)"):s.index("  redemarrer)")]
    assert bloc.index("garder_images") < bloc.index('docker compose build --pull "$svc"')
    assert bloc.index("sante_ok || revenir") < bloc.index("noter_installe") < bloc.index("elaguer")


def test_action_sh_prend_les_correctifs_des_images():
    """Les images de base (node:26-slim, python:3.15-slim…) et les images prises telles quelles (Caddy, PostgreSQL…)
    sont retéléchargées : sinon la VM garde pour toujours la version du premier téléchargement et ses failles.
    Une image construite il y a plus d'une semaine est refaite même sans code neuf."""
    from pathlib import Path
    s = (Path(__file__).parents[2] / "infra/maj/action.sh").read_text()
    bloc = s[s.index("  mettre_a_jour)"):s.index("  redemarrer)")]
    assert "docker compose build --pull" in bloc and 'docker compose build "$svc"' not in s
    assert "docker compose build --pull lecture" in s
    assert 'image_perimee "$svc"' in bloc
    # images tirées : gardées pour le retour arrière AVANT le pull, et le pull avant le redémarrage
    assert bloc.index("garder_images $tirees") < bloc.index("docker compose pull") < bloc.index("docker compose up -d")
    # paquets Debian et Claude Code refaits chaque semaine, même si l'image de Python n'a pas changé entre-temps
    racine = Path(__file__).parents[2]
    assert s.index("export SEMAINE=") < s.index("  mettre_a_jour)")
    dockerfile = (racine / "app/Dockerfile").read_text()
    assert dockerfile.index("\nARG SEMAINE=") < dockerfile.index("apt-get update")
    assert 'SEMAINE: "${SEMAINE:-}"' in (racine / "docker-compose.yml").read_text()
    # date de construction notée seulement une fois la santé vérifiée
    assert bloc.index("sante_ok || revenir") < bloc.index('$MARQUES/$svc.image')


def test_correctifs_en_attente_comptent(tmp_path, monkeypatch):
    from claunote import maj
    (tmp_path / "etat.json").write_text('{"retard": 0, "a_installer": [], "images_perimees": ["web"]}')
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    assert maj.disponibles() == 1


def _il_y_a(minutes: float) -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)).isoformat()


def test_verification_en_attente_sans_bandeau_de_mise_a_jour(dossier):
    """L'état écrit est celui de l'action d'avant : une vérification demandée après une mise à jour n'en est pas une."""
    (dossier / "etat.json").write_text(json.dumps({"action": "mettre_a_jour", "statut": "ok", "fin_estimee": _il_y_a(60)}))
    maj.demander("verifier")
    assert maj.en_cours_pour_tous() is None
    (dossier / "demande").unlink()
    maj.demander("mettre_a_jour")
    assert maj.en_cours_pour_tous() == {"fin": None, "reste": None, "redemarrage": False}   # pas l'estimation d'avant


def test_demande_oubliee_par_un_service_arrete(dossier):
    """Le service maj est mort avant de la lire : il ne passe pas pour vivant, et on peut redemander."""
    import os
    maj.demander("verifier")
    vieux = dt.datetime.now().timestamp() - 300
    os.utime(dossier / "demande", (vieux, vieux))
    assert maj.action_en_cours()                       # service vivant : il va la lire
    (dossier / "vu").write_text(_il_y_a(5))
    assert not maj.present() and not maj.action_en_cours() and not maj.etat()["en_attente"]
    maj.demander("mettre_a_jour")
    assert (dossier / "demande").read_text() == "mettre_a_jour" and maj.action_en_cours()


def test_tunnel_allume_par_le_env_vu_par_le_site(dossier, monkeypatch):
    assert not maj.tunnel_actif()
    monkeypatch.setenv("COMPOSE_PROFILES", "downdetector, tunnel")
    assert maj.tunnel_actif() and maj.tunnel_par_env()

    def releve(minutes, *ps):
        (dossier / "conteneurs.json").write_text(json.dumps({"le": _il_y_a(minutes), "ps": [{"Service": "web", "State": "running"}, *ps]}))
    releve(0, {"Service": "cloudflared", "State": "running"})
    assert maj.tunnel_actif()
    releve(0, {"Service": "cloudflared", "State": "exited"})   # .env changé et tunnel arrêté depuis le démarrage du site
    assert not maj.tunnel_actif()
    releve(60, {"Service": "cloudflared", "State": "exited"})  # relevé trop vieux : ne dit plus rien
    assert maj.tunnel_actif()
