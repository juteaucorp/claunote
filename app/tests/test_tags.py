"""Tags des cours (tags.py) : nettoyage, lecture de la réponse de l'IA, repérage dans un sujet, pages."""
import pytest

from claunote import agent, db, revision, tags
from tests.test_site import DOC, anonyme, client  # noqa: F401  (fixtures du site)


def test_nettoyer_garde_l_orthographe_connue_sans_doublons_ni_matiere():
    assert tags.nettoyer(["reseau", "#VPN", "Réseau", "réseaux", "Réseaux", "", "x" * 40],
                         ["Réseau"], matiere="Réseaux") == ["Réseau", "VPN"]
    assert tags.nettoyer(["a", "b", "c", "d", "e"]) == ["A", "B", "C", "D"]   # 4 au plus par cours
    assert tags.propre("  cybersécurité. ") == "Cybersécurité" and tags.propre("VPN") == "VPN"
    assert tags.propre("!!!") is None and tags.propre(None) is None


def test_saisie_de_la_page_du_cours():
    assert tags.depuis_saisie("Réseau, vpn ; #Droit\nManagement") == ["Réseau", "Vpn", "Droit", "Management"]
    assert tags.depuis_saisie("  ,, ") == []


def test_dans_texte_mots_entiers_sans_accents_le_plus_long_d_abord():
    vocab = ["Réseau", "VPN", "Windows Server", "Windows", "Droit"]
    assert tags.dans_texte("Fiche sur les VPN et le reseau d'entreprise", vocab) == ["Réseau", "VPN"]
    assert tags.dans_texte("installer windows server 2022", vocab) == ["Windows Server", "Windows"]
    assert tags.dans_texte("droits d'accès NTFS", vocab) == []        # « droits » n'est pas le tag « Droit »
    assert tags.dans_texte("", vocab) == [] and tags.dans_texte("vpn", []) == []


def test_lire_la_reponse_de_l_ia():
    texte = 'Voici : {"tags": {"12": ["réseau", "VPN"], "id 13": ["Droit", "Réseaux", "RGPD", "x", "y"], "99": ["Pirate"]}}'
    lu = tags.lire(texte, [12, 13, 14], ["Réseau"], matiere="Réseaux")
    assert lu == {12: ["Réseau", "VPN"], 13: ["Droit", "RGPD", "X"]}   # 99 pas demandé, matière jamais un tag
    with pytest.raises(agent.ErreurAgent):
        tags.lire("pas de JSON", [12], [])
    with pytest.raises(agent.ErreurAgent):
        tags.lire('{"autre": 1}', [12], [])


def test_prompt_et_entree_sans_transcription():
    p = tags.prompt("BTS2", "CEJM", [("Droit", 12), ("Management", 4)])
    assert "« CEJM » (BTS2)" in p and "Droit (12), Management (4)" in p
    e = tags.entree([{"id": 5, "titre": "Le contrat de travail", "chapitre": "Droit social", "type": "Cours",
                      "mots_cles": ["CDD", "CDI"], "resume": "Les  contrats\nde travail.", "transcription": "SECRET"}])
    assert e == "id 5 · Le contrat de travail · chapitre : Droit social · Cours · mots-clés : CDD, CDI · résumé : Les contrats de travail."


def test_proposer_passe_par_haiku_et_le_forfait(monkeypatch, tmp_path):
    vus = []

    def faux(tache, prompt, cwd, lire, entree=None, timeout=0, **k):
        vus.append((tache, entree))
        return lire('{"tags": {"1": ["VPN"]}}'), "haiku"
    monkeypatch.setattr(agent, "demander", faux)
    assert tags.proposer("BTS2", "Réseaux", [{"id": 1, "titre": "IPsec"}], []) == {1: ["VPN"]}
    assert vus == [("tags", "id 1 · IPsec")]
    from claunote import modeles
    assert modeles.TACHES["tags"] == "haiku" and "tags" in modeles.LIBELLES and "tags" not in modeles.CREATION


def test_entete_des_cours_pour_l_ia():
    blocs, _ = revision.blocs_cours([{"id": 1, "nom": "a.pdf", "titre": "IPsec", "niveau": "BTS2", "matiere": "Réseaux",
                                      "type": "Cours", "tags": ["Réseau", "VPN"], "transcription": "texte"}])
    assert blocs[0].startswith("[D1] IPsec (BTS2, Réseaux, Cours) · tags : Réseau, VPN\n")


# --- Pages ---------------------------------------------------------------------------------------

def test_page_du_cours_montre_et_modifie_les_tags(client, monkeypatch):
    doc = {**DOC, "tags": ["Réseau", "VPN"], "tags_le": None, "compte_id": 1}
    monkeypatch.setattr(db, "document", lambda i: doc if i == 1 else None)
    monkeypatch.setattr(db, "tags_matiere", lambda n, m, t="": [{"tag": "Réseau", "n": 3}, {"tag": "Cybersécurité", "n": 1}])
    r = client.get("/doc/1")
    assert r.status_code == 200
    assert 'href="/liste?niveau=BTS1&amp;matiere=R%C3%A9seaux&amp;tag=VPN"' in r.text
    assert 'action="/doc/1/tags"' in r.text and 'data-tag="Cybersécurité"' in r.text
    poses = []
    monkeypatch.setattr(db, "poser_tags", lambda i, t, manuel=True: poses.append((i, t, manuel)) or True)
    r = client.post("/doc/1/tags", data={"tags": "reseau, Wi-Fi ;  "}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/doc/1"
    assert poses == [(1, ["Réseau", "Wi-Fi"], True)]                    # orthographe de la matière reprise
    monkeypatch.setattr(db, "poser_tags", lambda i, t, manuel=True: False)
    assert client.post("/doc/1/tags", data={"tags": "x"}, follow_redirects=False).status_code == 403


def test_liste_filtree_par_tag(client, monkeypatch):
    appels = []
    monkeypatch.setattr(db, "liste", lambda n, m, t="", tag="": appels.append((n, m, t, tag)) or
                        [{**DOC, "type": "TP", "tags": ["VPN"]}])
    monkeypatch.setattr(db, "tags_matiere", lambda n, m, t="": [{"tag": "VPN", "n": 1}, {"tag": "Routage", "n": 2}])
    monkeypatch.setattr(db, "nb_sans_tags", lambda n, m: 4)
    monkeypatch.setattr(db, "bibliotheque", lambda: [{"niveau": "BTS2", "matiere": "Réseaux", "type": "TP", "n": 3}])
    r = client.get("/liste", params={"niveau": "BTS2", "matiere": "Réseaux", "tag": "VPN"})
    assert r.status_code == 200 and appels == [("BTS2", "Réseaux", "", "VPN")]
    assert "Tous · 3" in r.text and "TP · 3" in r.text and 'class="actif"' in r.text and "VPN · 1" in r.text
    assert "4 cours sans tags" in r.text and "Reproposer les tags par l'IA" in r.text
    assert client.get("/liste", params={"niveau": "BTS2"}, follow_redirects=False).status_code == 303


def test_cours_mene_aux_tags_de_la_matiere(client, monkeypatch):
    """Les tags sont des filtres dans la matière, que sa ligne ouvre."""
    assert 'href="/liste?niveau=BTS1&amp;matiere=R%C3%A9seaux"' in client.get("/bibliotheque").text


def test_cocher_les_cours_d_un_tag(client, monkeypatch):
    monkeypatch.setattr(db, "documents_matiere", lambda n, m: [{**DOC, "tags": ["VPN", "Réseau"]}, {**DOC, "id": 2, "tags": []}])
    r = client.get("/reviser/documents", params={"niveau_matiere": "BTS2|Réseaux"})
    assert 'data-tag="Réseau"' in r.text and 'data-tag="VPN"' in r.text and 'data-tags="VPN\nRéseau"' in r.text


def test_renommer_un_tag_de_la_matiere(client, monkeypatch):
    faits = []
    monkeypatch.setattr(db, "tags_matiere", lambda n, m, t="": [{"tag": "Réseau", "n": 3}, {"tag": "Réseaux", "n": 1}])
    monkeypatch.setattr(db, "renommer_tag", lambda n, m, a, b: faits.append((a, b)) or 1)
    base = {"niveau": "BTS2", "matiere": "Réseaux", "ancien": "Réseaux"}
    r = client.post("/liste/tags/renommer", data={**base, "nouveau": "reseau"}, follow_redirects=False)
    assert r.status_code == 303 and "tag=R%C3%A9seau" in r.headers["location"]
    client.post("/liste/tags/renommer", data={**base, "nouveau": "Réseaux", "retirer": "1"}, follow_redirects=False)
    assert faits == [("Réseaux", "Réseau"), ("Réseaux", None)]           # fusion, puis retrait


def test_c_cpp_et_csharp_sont_trois_tags():
    assert tags.depuis_saisie("C#, C++, C ; #Droit#VPN") == ["C#", "C++", "C", "Droit", "VPN"]
    vocab = ["C", "C++", "C#", "OSPF"]
    assert tags.dans_texte("c'est quoi OSPF ?", vocab) == ["OSPF"]
    assert tags.dans_texte("un TP de C++, puis de C#", vocab) == ["C++", "C#"] and tags.dans_texte("le C", vocab) == ["C"]
