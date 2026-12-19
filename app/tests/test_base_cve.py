"""Fiches des failles sur une vraie base : KEV jamais rétrogradé, page Failles par compte, alerte « ton parc »."""
import datetime as dt

import pytest

from claunote import actualites, comptes, cve, db, notifications
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _article(c, flux_id, cle, titre, heures=1):
    return c.execute(
        "INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, sujets, tri, annonce, score) "
        "VALUES (%s, %s, 'https://ex.fr/' || %s, %s, '', now() - make_interval(hours => %s), '{1}', 'ia', true, 0.8) "
        "RETURNING id", (flux_id, cle, cle, titre, heures)).fetchone()["id"]


def test_kev_jamais_retrograde_et_table_illisible_au_nom_d_un_compte(base):  # noqa: F811
    db.cve_kev_remplacer(cve.lire_kev({"vulnerabilities": [
        {"cveID": "CVE-2026-1000", "vendorProject": "Fortinet", "product": "FortiOS", "vulnerabilityName": "FortiOS RCE",
         "dateAdded": dt.date.today().isoformat(), "dueDate": "2027-01-01", "knownRansomwareCampaignUse": "Known"}]}))
    # La fiche CVE.org (plus tard) dit « active » et apporte la note : le « kev » reste, la note arrive
    db.cve_enregistrer([{"cve": "CVE-2026-1000", "cvss": 9.8, "exploitee": "active", "produit": "FortiOS 7.4",
                         "fiche_le": dt.datetime.now(dt.timezone.utc), "fiche_trouvee": True}])
    i = db.cve_infos(["CVE-2026-1000"])["CVE-2026-1000"]
    assert i["exploitee"] == "kev" and i["cvss"] == pytest.approx(9.8) and i["rancongiciel"] and i["produit"] == "FortiOS 7.4"
    db.cve_enregistrer([{"cve": "CVE-2026-2000", "exploitee": "active"}, {"cve": "CVE-2026-3000"}])
    assert db.cve_infos(["CVE-2026-2000"])["CVE-2026-2000"]["exploitee"] == "active"
    assert [k["cve"] for k in db.kev_recents(7)] == ["CVE-2026-1000"]
    autre = db.creer_compte("camille", "h", "invite", ["actualites"])
    with db.pour_compte(autre), db.connect() as c, pytest.raises(Exception):
        c.execute("SELECT * FROM cve_infos").fetchall()


def test_enrichir_lit_les_cve_citees_sans_reseau(base, monkeypatch):  # noqa: F811
    flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    with db.connect() as c:
        _article(c, flux_id, "a1", "Faille CVE-2024-3400 exploitée")
        _article(c, flux_id, "a2", "Rien à voir")
    db.etat_ecrire("cve_kev_le", str(dt.datetime.now().timestamp()))   # catalogue déjà lu
    lues = []
    monkeypatch.setattr(cve, "lire_une_fiche", lambda c, client: lues.append(c) or {
        "cve": c, "cvss": 10.0, "fiche_le": dt.datetime.now(dt.timezone.utc), "fiche_trouvee": True})
    monkeypatch.setattr(cve, "relever_epss", lambda cves, client: db.cve_enregistrer(
        [{"cve": x, "epss": 0.9, "epss_le": dt.datetime.now(dt.timezone.utc)} for x in cves]))
    assert cve.enrichir(client=object()) == 1 and lues == ["CVE-2024-3400"]
    i = db.cve_infos(["CVE-2024-3400"])["CVE-2024-3400"]
    assert i["cvss"] == 10.0 and i["epss"] == pytest.approx(0.9) and i["vu_le"] is not None
    assert cve.enrichir(client=object()) == 0   # déjà à jour : rien relu


def test_failles_du_compte_et_alerte_ton_parc_une_seule_fois(base, monkeypatch):  # noqa: F811
    autre = db.creer_compte("camille", "h", "invite", ["actualites"])
    db.cve_kev_remplacer(cve.lire_kev({"vulnerabilities": [
        {"cveID": "CVE-2026-1000", "vendorProject": "Fortinet", "product": "FortiOS", "vulnerabilityName": "FortiOS RCE",
         "dateAdded": dt.date.today().isoformat()},
        {"cveID": "CVE-2026-1001", "vendorProject": "Ivanti", "product": "Connect Secure",
         "vulnerabilityName": "Ivanti", "dateAdded": dt.date.today().isoformat()}]}))
    db.cve_enregistrer([{"cve": "CVE-2026-5000", "cvss": 5.0, "vendeur": "Fortinet", "produit": "FortiWeb"}])
    with comptes.pour(autre):
        flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
        with db.connect() as c:
            _article(c, flux_id, "b1", "Fortinet corrige CVE-2026-1000 et CVE-2026-5000")
        cve.enregistrer_parc(["Fortinet"])
        f = cve.failles()
        assert [x["cve"] for x in f][:2] == ["CVE-2026-1000", "CVE-2026-5000"]   # parc + exploitée d'abord
        assert {x["cve"] for x in f} == {"CVE-2026-1000", "CVE-2026-5000", "CVE-2026-1001"}
        assert f[0]["parc"] == "Fortinet" and f[0]["sources"] == 1 and f[0]["titre"].startswith("Fortinet corrige")
        monkeypatch.setattr(notifications, "preferences", lambda: {"actualites": True})
        monkeypatch.setattr(db, "abonnements_de", lambda compte: [{"id": 1}])
        assert cve.annoncer_parc() == 1   # seule l'exploitée de son parc sonne
        assert cve.annoncer_parc() == 0   # une seule fois
    # L'admin n'a pas d'article ni de parc : rien chez lui, et la notification est à Camille
    assert cve.annoncer_parc() == 0
    with db.connect() as c:
        (n,) = c.execute("SELECT * FROM notifications WHERE cle LIKE 'actu-parc:%'").fetchall()
    assert n["compte_id"] == autre and "FortiOS" in n["titre"] and n["url"] == "/actualites/failles#CVE-2026-1000"
    assert actualites._cle_notif  # (même clés que les alertes : une alerte IA de la même CVE bloque le doublon)
