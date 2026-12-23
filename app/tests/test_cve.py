"""Fiches des failles (cve.py) : lecture des sources officielles (CISA KEV, CVE.org, EPSS), parc, affichage."""
import datetime as dt

import httpx

from claunote import cve, db
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

# Extrait réel de la fiche CVE 5 de CVE-2024-3400 (cvelistV5), réduit à ce que lit cve.lire_fiche
FICHE_3400 = {
    "cveMetadata": {"cveId": "CVE-2024-3400", "state": "PUBLISHED", "datePublished": "2024-04-12T07:00:00.000Z"},
    "containers": {
        "cna": {"title": "PAN-OS: Arbitrary File Creation Leads to OS Command Injection Vulnerability in GlobalProtect",
                "affected": [{"vendor": "Palo Alto Networks", "product": "PAN-OS"}],
                "descriptions": [{"lang": "en", "value": "A command injection as a result of arbitrary file creation."}],
                "metrics": [{"cvssV4_0": {"baseScore": 10, "baseSeverity": "CRITICAL"}},
                            {"cvssV3_1": {"baseScore": 10, "baseSeverity": "CRITICAL",
                                          "vectorString": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H"}}]},
        "adp": [{"providerMetadata": {"shortName": "CISA-ADP"},
                 "metrics": [{"other": {"type": "ssvc", "content": {"options": [{"Exploitation": "active"},
                                                                               {"Automatable": "yes"}]}}},
                             {"other": {"type": "kev", "content": {"dateAdded": "2024-04-12"}}}]}]}}

KEV = {"vulnerabilities": [
    {"cveID": "CVE-2026-152070", "vendorProject": "Acronis", "product": "Acronis Backup",
     "vulnerabilityName": "Acronis Backup Improper Authorization Vulnerability", "dateAdded": "2026-12-18",
     "shortDescription": "Local privilege escalation.", "dueDate": "2027-01-01", "knownRansomwareCampaignUse": "Known"},
    {"cveID": "pas une CVE"}, "illisible"]}


def test_extraire_sans_doublon_dans_l_ordre():
    assert cve.extraire("cve-2024-3400 puis CVE-2026-152070, encore CVE-2024-3400") == ["CVE-2024-3400", "CVE-2026-152070"]
    assert cve.extraire("CVE-24-1 ou CVE-2024-12") == [] and cve.extraire(None) == []


def test_url_de_la_fiche_cvelist():
    assert cve.url_fiche("CVE-2024-3400").endswith("/cves/2024/3xxx/CVE-2024-3400.json")
    assert cve.url_fiche("CVE-2026-152070").endswith("/cves/2026/152xxx/CVE-2026-152070.json")
    assert cve.url_fiche("CVE-2025-0042").endswith("/cves/2025/0xxx/CVE-2025-0042.json")


def test_lire_fiche_cvss31_produit_et_exploitation_cisa():
    f = cve.lire_fiche(FICHE_3400)
    assert f["cvss"] == 10.0 and f["severite"] == "CRITICAL" and f["vecteur"].startswith("CVSS:3.1/")
    assert f["vendeur"] == "Palo Alto Networks" and f["produit"] == "PAN-OS"
    assert f["exploitee"] == "kev" and f["kev_le"] == dt.date(2024, 4, 12)
    assert f["publie_le"].tzinfo is not None and not f["rejetee"]
    # Sans note de l'éditeur : celle de la CISA ; « n/a » n'est pas un produit
    sans = {"containers": {"cna": {"affected": [{"vendor": "n/a", "product": "n/a"}]},
                           "adp": [{"metrics": [{"cvssV3_1": {"baseScore": 7.5, "baseSeverity": "HIGH"}}]}]}}
    f = cve.lire_fiche(sans)
    assert f["cvss"] == 7.5 and "vendeur" not in f and "produit" not in f and "exploitee" not in f


def test_lire_kev_et_epss():
    (e,) = cve.lire_kev(KEV)
    assert e["cve"] == "CVE-2026-152070" and e["rancongiciel"] and e["kev_echeance"] == dt.date(2027, 1, 1)
    lignes = cve.lire_epss({"data": [{"cve": "CVE-2024-3400", "epss": "0.94336", "percentile": "0.99"},
                                     {"cve": "CVE-2024-1", "epss": "x"}]})
    assert [x["cve"] for x in lignes] == ["CVE-2024-3400"] and abs(lignes[0]["epss"] - 0.94336) < 1e-6


def test_lire_une_fiche_absente_ou_poc_seulement():
    def reponse(req):
        if "3400" in str(req.url):
            return httpx.Response(200, json={"containers": {"cna": {}, "adp": [{"metrics": [
                {"other": {"type": "ssvc", "content": {"options": [{"Exploitation": "poc"}]}}}]}]}})
        return httpx.Response(404)
    with httpx.Client(transport=httpx.MockTransport(reponse)) as c:
        absente = cve.lire_une_fiche("CVE-2026-999999", c)
        poc = cve.lire_une_fiche("CVE-2024-3400", c)
    assert absente["fiche_trouvee"] is False and absente["fiche_le"]
    assert poc["fiche_trouvee"] and "exploitee" not in poc   # une preuve de concept n'est pas une exploitation


def test_relire_quand_il_faut():
    m = dt.datetime(2026, 12, 19, tzinfo=dt.timezone.utc)
    assert cve._a_relire(None, m)
    assert not cve._a_relire({"fiche_le": m - dt.timedelta(hours=2), "fiche_trouvee": False}, m)
    assert cve._a_relire({"fiche_le": m - dt.timedelta(hours=7), "fiche_trouvee": False}, m)
    recente = {"fiche_le": m - dt.timedelta(hours=25), "fiche_trouvee": True, "publie_le": m - dt.timedelta(days=2)}
    assert cve._a_relire(recente, m)
    assert not cve._a_relire({**recente, "publie_le": m - dt.timedelta(days=90)}, m)   # vieille fiche : figée


def test_resume_et_faits_pour_l_ia():
    info = {"cve": "CVE-2024-3400", "cvss": 9.8, "exploitee": "kev", "rancongiciel": True, "epss": 0.943,
            "vendeur": "Palo Alto Networks", "produit": "PAN-OS"}
    r = cve.resume(info)
    assert r["cvss_txt"] == "9,8" and r["gravite"] == "critique" and r["exploitee"] and r["epss_txt"] == "94 %"
    assert r["produit"] == "Palo Alto Networks PAN-OS"
    assert cve._pourcent(0.012) == "1,2 %" and cve._pourcent(0.0004) == "< 1 %"
    texte = cve.faits_texte("Faille CVE-2024-3400 et CVE-2024-1111", {"CVE-2024-3400": info})
    assert texte == ("CVE-2024-3400 : CVSS 9.8 critique, exploitée (catalogue KEV de la CISA), "
                     "utilisée par des rançongiciels, EPSS 94 %, faille ancienne (2024), pas une nouveauté")
    assert cve.faits_texte("rien", {}) == ""
    assert "faille ancienne (2017)" in cve.faits_texte("CVE-2017-10271", {"CVE-2017-10271": {"cve": "CVE-2017-10271",
                                                                                            "cvss": 7.5}})


def test_dates_age_et_genre_de_faille():
    j = dt.date(2026, 12, 20)
    vieille = {"cve": "CVE-2017-10271", "kev_echeance": dt.date(2022, 8, 10), "kev_le": dt.date(2022, 7, 20),
               "vendeur": "Oracle Corporation", "produit": "WebLogic Server",
               "nom": "Oracle WebLogic Server Remote Code Execution Vulnerability", "exploitee": "kev"}
    r = cve.resume(vieille, j)
    assert r["echeance_txt"] == "" and r["ancienne"] and r["annee"] == 2017 and not r["recente"]   # échéance passée : rien
    assert r["type"] == "exécution de code à distance" and cve._produit_court(vieille) == "Oracle WebLogic Server"
    assert cve._produit_court({"vendeur": "Cisco", "produit": "Secure Firewall Adaptive Security Appliance (ASA) Software"}) \
        == "Cisco ASA"
    neuve = cve.resume({"cve": "CVE-2026-131524", "kev_le": dt.date(2026, 12, 18), "kev_echeance": dt.date(2027, 1, 8)}, j)
    assert neuve["recente"] and neuve["echeance_txt"] == "8 janv. 2027" and not neuve["ancienne"]
    assert cve.date_txt(dt.date(2026, 12, 24), j) == "24 déc."
    assert cve.type_de_faille({"description": "An improper authentication flaw lets attackers bypass login"}) == \
        "contournement d'authentification"
    assert cve.type_de_faille({"nom": "Something odd"}) is None


def test_parc_saisie_et_correspondance():
    assert cve.lire_parc("Fortinet, proxmox\nFortinet ;  Windows   Server,a") == ["Fortinet", "proxmox", "Windows Server"]
    produits = ["Fortinet", "Windows Server", "Veeam"]
    assert cve.dans_parc({"vendeur": "Fortinet", "produit": "FortiOS"}, produits) == "Fortinet"
    assert cve.dans_parc({"vendeur": "Microsoft", "produit": "Windows Server 2025"}, produits) == "Windows Server"
    assert cve.dans_parc("Faille chez fortinetwork", produits) is None   # mot entier seulement
    assert cve.dans_parc("Veeam Backup & Réplication", produits) == "Veeam"
    assert cve.dans_parc({"vendeur": "x"}, []) is None


def test_page_failles_et_ligne_sur_les_cartes(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cve, "failles", lambda jours=7: [{
        **cve.resume({"cve": "CVE-2024-3400", "cvss": 10.0, "exploitee": "kev", "kev_le": dt.date(2026, 12, 18),
                      "kev_echeance": dt.date(2027, 1, 1), "vendeur": "Palo Alto Networks", "produit": "PAN-OS"},
                     aujourdhui=dt.date(2026, 12, 20)),
        "articles": [{"id": 3, "lien": "https://ex.fr/3", "source": "BleepingComputer", "titre": "PAN-OS attaqué"}], "sources": 1,
        "parc": "Palo Alto", "titre": "Faille critique exploitée dans PAN-OS", "resume": "Corriger GlobalProtect."}])
    r = client.get("/actualites/failles")
    assert r.status_code == 200
    for attendu in ("Faille critique exploitée dans PAN-OS", "10,0/10 · critique", "Attaques confirmées",
                    "Ton parc · Palo Alto", "À corriger avant le</span> 1 janv. 2027", 'href="/actualites/3/lire"',
                    "cve.org/CVERecord?id=CVE-2024-3400"):
        assert attendu in r.text, attendu
    assert "Attaquées <span class=\"nb\">1</span>" in r.text
    # Enregistrer le parc
    r = client.post("/actualites/parc", data={"produits": "Fortinet, Proxmox"}, follow_redirects=False)
    assert r.status_code == 303 and cve.parc() == ["Fortinet", "Proxmox"]


def test_carte_d_article_montre_la_faille(client, monkeypatch):  # noqa: F811
    from tests.test_actualites import SUJETS, article
    a = {**article(1, "Faille CVE-2024-3400 dans PAN-OS", tri="ia", sujets=[7], score=0.9, pourquoi="Patch"),
         "lu": False, "favori": False, "noms_sujets": [], "total": 1}
    monkeypatch.setattr(db, "articles", lambda *x, **k: ([a], 1))
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[0], "n": 1, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [])
    monkeypatch.setattr(db, "cve_infos", lambda cves: {"CVE-2024-3400": {"cve": "CVE-2024-3400", "cvss": 10.0,
                                                                         "exploitee": "kev", "vendeur": "Palo Alto Networks"}})
    r = client.get("/actualites")
    assert 'class="faille-ligne' in r.text and "10,0 critique" in r.text and "exploitée" in r.text
    assert 'href="/actualites/failles#CVE-2024-3400"' in r.text and 'href="/actualites/failles"' in r.text
