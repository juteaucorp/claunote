"""Page de maintenance fiable pendant les mises à jour (2026-12-12) : par Internet, un relais toujours allumé devant
le site sert la page au lieu de l'erreur Cloudflare ; tous les comptes voient le temps restant estimé."""
import datetime as dt
import json
import re
from pathlib import Path

import pytest

from claunote import appareils, maj
from tests.test_bandeau_reessayer import invite  # noqa: F401
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from tests.test_verrou import chiffrement_factice, verrouille  # noqa: F401

RACINE = Path(__file__).resolve().parents[2]
COMPOSE = (RACINE / "docker-compose.yml").read_text(encoding="utf-8")


def _service(nom: str) -> str:
    return re.search(rf"^  {nom}:\n(.*?)(?=^  [\w-]+:\n|^\S)", COMPOSE, re.S | re.M).group(1)


@pytest.fixture
def dossier(tmp_path, monkeypatch):
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)
    maintenant = dt.datetime.now(dt.timezone.utc)
    (tmp_path / "vu").write_text(maintenant.isoformat())
    return tmp_path


def _en_cours(dossier, minutes: float, action="mettre_a_jour"):
    maintenant = dt.datetime.now(dt.timezone.utc)
    (dossier / "action-vu").write_text(maintenant.isoformat())
    (dossier / "etat.json").write_text(json.dumps({
        "action": action, "statut": "en_cours", "debut": maintenant.isoformat(), "message": "Construction de web…",
        "fin_estimee": (maintenant + dt.timedelta(minutes=minutes)).isoformat()}))


def test_relais_devant_le_site_par_internet():
    """cloudflared ne parle plus au site : il joint « web:8000 » (route Cloudflare inchangée)… qui est le relais."""
    relais, cloudflared, web = _service("relais"), _service("cloudflared"), _service("web")
    assert "aliases: [web]" in relais and "profiles: [tunnel]" in relais
    assert "depends_on" not in relais   # reste allumé quand le site redémarre
    assert "./infra/caddy/Caddyfile.relais:/etc/caddy/Caddyfile:ro" in relais
    assert "./infra/maintenance:/srv/maintenance:ro" in relais
    assert "networks: [cloudflare]" in cloudflared and "depends_on: [relais]" in cloudflared
    assert "aliases: [claunote-site]" in web
    assert "CLAUNOTE_CLOUDFLARED: ${CLAUNOTE_CLOUDFLARED:-relais}" in web


def test_relais_sert_la_page_et_garde_les_entetes_cloudflare():
    relais = (RACINE / "infra" / "caddy" / "Caddyfile.relais").read_text()
    assert "reverse_proxy claunote-site:8000" in relais   # jamais « web » : c'est son propre nom côté tunnel
    assert "handle_errors 502 503 504" in relais and "rewrite * /maintenance.html" in relais
    assert "trusted_proxies static private_ranges" in relais   # X-Forwarded-Proto https de cloudflared gardé
    assert "header_up -Cf" not in relais and "X-Claunote-Client" not in relais   # rien retiré, rien inventé
    for f in ("Caddyfile", "Caddyfile.relais"):
        texte = (RACINE / "infra" / "caddy" / f).read_text()
        assert "handle /__maintenance/etat.json" in texte and "rewrite * /etat-maj.json" in texte, f


def test_le_site_reconnait_le_relais_comme_cloudflared(monkeypatch):
    monkeypatch.delenv("CLAUNOTE_CLOUDFLARED", raising=False)
    vus = []

    def faux(nom, *a):
        vus.append(nom)
        if nom == "relais":
            return [(None, None, None, None, ("172.20.0.5", 0))]
        raise OSError("inconnu")
    monkeypatch.setattr(appareils.socket, "getaddrinfo", faux)
    monkeypatch.setitem(appareils._cloudflared, "le", -1e9)
    assert appareils.ips_cloudflared() == {"172.20.0.5"} and vus == ["relais", "cloudflared"]


def test_action_publie_le_temps_restant():
    action = (RACINE / "infra" / "maj" / "action.sh").read_text()
    assert 'PUBLIC="$DEPOT/infra/maintenance/etat-maj.json"' in action
    assert "infra/maintenance/etat-maj.json" in (RACINE / ".gitignore").read_text()
    bloc = action.split("  mettre_a_jour)")[1].split("  redemarrer)")[0]
    assert bloc.index('prevoir "$reste"') < bloc.index('docker compose build --pull "$svc"')
    assert bloc.index("retenir sante") > bloc.index("sante_ok ||")   # durées retenues seulement si tout a marché
    assert 'relancer="caddy relais"' in bloc


def test_bandeau_pour_tous_avec_le_temps_restant(client, invite, dossier):  # noqa: F811
    assert 'id="maj-mise-a-jour"' in client.get("/bibliotheque").text
    assert "Mise à jour de Claunote en cours" not in client.get("/bibliotheque").text
    _en_cours(dossier, 4.2)
    for c in (client, invite):
        page = c.get("/bibliotheque").text
        bandeau = page.split('id="maj-mise-a-jour"')[1].split("</script>")[0]
        assert "Mise à jour de Claunote en cours" in bandeau and "Encore environ 5 min" in bandeau
        assert "Construction" not in bandeau and "data-fin=\"20" in bandeau   # aucun détail technique
    _en_cours(dossier, -2)
    assert "Presque fini" in invite.get("/bibliotheque").text


def test_pas_de_bandeau_pour_une_simple_verification(client, dossier):  # noqa: F811
    _en_cours(dossier, 1, action="verifier")
    assert maj.en_cours_pour_tous() is None


def test_page_mise_a_jour_fin_estimee(client, dossier):  # noqa: F811
    _en_cours(dossier, 3)
    assert "Fin estimée vers" in client.get("/mise-a-jour").text


def test_worker_cloudflare_detecte(client, dossier, monkeypatch):  # noqa: F811
    monkeypatch.setattr(appareils, "_worker", {"le": 0.0, "version": ""})
    assert "Page de maintenance par Internet" not in client.get("/mise-a-jour").text   # aucune visite par Internet
    for entete, attendu in (("", "pas installé"), ("1", "à mettre à jour"), (appareils.WORKER_VERSION, "installé et à jour")):
        monkeypatch.setattr(appareils, "_worker", {"le": 1.0, "version": entete})
        assert attendu in client.get("/mise-a-jour").text, entete


def test_version_du_worker_synchronisee():
    source = (RACINE / "infra" / "maintenance" / "worker.src.js").read_text()
    assert f'const VERSION = "{appareils.WORKER_VERSION}";' in source


def test_page_de_maintenance_montre_le_temps_restant():
    html = (RACINE / "infra" / "maintenance" / "maintenance.html").read_text()
    assert 'id="reste"' in html and "/__maintenance/etat.json" in html and "claunote-maj" in html
