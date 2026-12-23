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
        assert f[0]["parc"] == "Fortinet" and f[0]["sources"] == 1 and f[0]["titre"] == "Fortinet FortiOS : exécution de code à distance"
        # La faille Ivanti, citée nulle part et d'un autre éditeur : jamais « ton parc »
        assert next(x for x in f if x["cve"] == "CVE-2026-1001")["parc"] is None
        monkeypatch.setattr(notifications, "preferences", lambda: {"actualites": True})
        monkeypatch.setattr(db, "abonnements_de", lambda compte: [{"id": 1}])
        assert cve.annoncer_parc() == 1   # seule l'exploitée de son parc sonne
        assert cve.annoncer_parc() == 0   # une seule fois
    # L'admin n'a pas d'article ni de parc : rien chez lui, et la notification est à Camille
    assert cve.annoncer_parc() == 0
    with db.connect() as c:
        (n,) = c.execute("SELECT * FROM notifications WHERE cle LIKE 'actu-parc:%'").fetchall()
    assert n["compte_id"] == autre and "FortiOS" in n["titre"] and n["url"] == "/actualites/failles#CVE-2026-1000"


def test_alerte_d_article_et_alerte_ton_parc_sans_doublon(base, monkeypatch):  # noqa: F811
    """Une alerte d'article qui a sonné pour la même CVE suffit ; notée sans sonner (quota du jour), elle ne prive pas
    de l'alerte « ton parc »."""
    db.cve_kev_remplacer(cve.lire_kev({"vulnerabilities": [
        {"cveID": f"CVE-2026-100{i}", "vendorProject": "Fortinet", "product": "FortiOS", "vulnerabilityName": "RCE",
         "dateAdded": dt.date.today().isoformat()} for i in (0, 1)]}))
    monkeypatch.setattr(cve, "parc", lambda: ["Fortinet"])
    monkeypatch.setattr(notifications, "preferences", lambda: {"actualites": True})
    monkeypatch.setattr(db, "abonnements_de", lambda compte: [{"id": 1}])
    actualites.notifier("actu-alerte:cve-2026-1000", "🚨 FortiOS CVE-2026-1000", "x", "/")
    actualites.notifier("actu-alerte:cve-2026-1001", "🚨 FortiOS CVE-2026-1001", "y", "/", statut="ignore")
    assert cve.annoncer_parc() == 1 and cve.annoncer_parc() == 0
    with db.connect() as c:
        cles = [r["cle"] for r in c.execute("SELECT cle FROM notifications WHERE cle LIKE 'actu-parc:%'").fetchall()]
    assert cles == ["actu-parc:cve-2026-1001"]


def test_catalogue_kev_retente_au_releve_suivant_apres_un_echec(base, monkeypatch):  # noqa: F811
    resultats, essais = [0, 12], []
    monkeypatch.setattr(cve, "relever_kev", lambda client: essais.append(1) or resultats.pop(0))
    for _ in range(3):   # échec, réussite, puis rien avant 6 h
        cve.enrichir(client=object())
    assert len(essais) == 2


def test_failles_titre_de_la_faille_parc_par_la_fiche_et_vieille_faille_silencieuse(base, monkeypatch):  # noqa: F811
    db.cve_enregistrer([
        {"cve": "CVE-2017-10271", "cvss": 7.5, "exploitee": "kev", "vendeur": "Oracle Corporation", "produit": "WebLogic Server",
         "nom": "Oracle WebLogic Server Remote Code Execution Vulnerability", "kev_le": dt.date(2022, 7, 20)},
        {"cve": "CVE-2026-131524", "cvss": 9.1, "exploitee": "kev", "vendeur": "Cisco",
         "produit": "Adaptive Security Appliance (ASA) Software", "kev_le": dt.date.today()}])
    flux_id = db.flux_ajouter("https://ex.fr/feed", "Ex", "ex.fr")
    with db.connect() as c:
        _article(c, flux_id, "h1", "HMRC : 8,5 millions de personnes non informées, faille CVE-2017-10271 en cause")
        _article(c, flux_id, "c1", "Cisco et Fortinet : CVE-2026-131524 touche les ASA")
    cve.enregistrer_parc(["Fortinet", "Oracle"])
    f = {x["cve"]: x for x in cve.failles()}
    vieille, cisco = f["CVE-2017-10271"], f["CVE-2026-131524"]
    assert vieille["titre"] == "Oracle WebLogic Server : exécution de code à distance"   # plus le titre de la fuite HMRC
    assert vieille["ancienne"] and vieille["echeance_txt"] == "" and vieille["parc"] == "Oracle"
    assert cisco["parc"] is None   # l'article cite Fortinet, mais la faille est chez Cisco
    assert list(f) == ["CVE-2026-131524", "CVE-2017-10271"]   # la nouvelle d'abord, même hors de ton parc…
    monkeypatch.setattr(notifications, "preferences", lambda: {"actualites": True})
    monkeypatch.setattr(db, "abonnements_de", lambda compte: [{"id": 1}])
    assert cve.annoncer_parc() == 0   # … mais une faille de 2017 ne sonne pas
