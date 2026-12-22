"""Historique des versions d'une note : liste, changements, retour en arrière, copie, droits.
Ce qui est gardé et quand (déclencheur de la base) est testé sur une vraie base : test_base_notes_historique.py."""
import datetime as dt

import pytest

from claunote import notes
from tests.test_notes import MAINTENANT, carnet  # noqa: F401  (fixtures)
from tests.test_site import anonyme, client  # noqa: F401


class Historique:
    def __init__(self, carnet):
        self.carnet = carnet
        self.versions: dict[int, list[dict]] = {}

    def installer(self, monkeypatch):
        from claunote import db
        m = monkeypatch.setattr
        m(db, "versions_note", lambda i: sorted([dict(v) for v in self.versions.get(i, [])
                                                 if self.carnet._lisible(self.carnet.notes[i])],
                                                key=lambda v: v["le"], reverse=True))
        m(db, "version_note", lambda i, vid: next((dict(v) for v in self.versions.get(i, []) if v["id"] == vid
                                                   and self.carnet._lisible(self.carnet.notes[i])), None))
        m(db, "revenir_version_note", self.revenir)

    def ajouter(self, i, titre, contenu, il_y_a_h, raison="seance"):
        vid = sum(len(v) for v in self.versions.values()) + 100
        self.versions.setdefault(i, []).append({"id": vid, "titre": titre, "contenu": contenu, "raison": raison,
                                                "le": MAINTENANT - dt.timedelta(hours=il_y_a_h)})
        return vid

    def revenir(self, i, vid):
        if not self.carnet._a_moi(i):
            return None
        v = next((v for v in self.versions.get(i, []) if v["id"] == vid), None)
        if v is None:
            return None
        n = self.carnet.notes[i]
        self.ajouter(i, n["titre"], n["contenu"], 0, "avant_retour")
        n.update(titre=v["titre"], contenu=v["contenu"])
        return MAINTENANT


@pytest.fixture
def histo(carnet, monkeypatch):
    h = Historique(carnet)
    h.installer(monkeypatch)
    return h


def test_bouton_historique_et_liste_vide(client, carnet, histo):
    i = carnet.creer("VLAN", "trunk")["id"]
    assert f'href="/notes/{i}/historique"' in client.get(f"/notes/{i}").text
    r = client.get(f"/notes/{i}/historique")
    assert r.status_code == 200 and "Pas encore d'ancienne version" in r.text and "Maintenant" in r.text


def test_liste_avec_mots_ajoutes_et_retires(client, carnet, histo):
    i = carnet.creer("VLAN", "trunk 802.1Q VLAN natif 99")["id"]
    histo.ajouter(i, "VLAN", "trunk", 30)
    histo.ajouter(i, "Vlan", "trunk 802.1Q", 2, "gros_changement")
    r = client.get(f"/notes/{i}/historique").text
    assert "+3" in r and "+2" in r and "titre changé" in r and "Avant un gros changement" in r
    assert r.count(f'href="/notes/{i}/historique/') == 2


def test_voir_les_changements_puis_revenir(client, carnet, histo):
    i = carnet.creer("OSPF", "aire 0\naire 1\n<script>x</script>")["id"]
    vid = histo.ajouter(i, "OSPF", "aire 0", 5)
    r = client.get(f"/notes/{i}/historique/{vid}")
    assert r.status_code == 200 and 'class="ligne retire"' in r.text and "Revenir à cette version" in r.text
    assert "<script>x</script>" not in r.text                     # le texte des lignes est échappé
    assert "aire 0" in client.get(f"/notes/{i}/historique/{vid}?vue=texte").text
    r = client.post(f"/notes/{i}/historique/{vid}/retour", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/notes/{i}?retour=1"
    assert carnet.notes[i]["contenu"] == "aire 0"
    assert "Note remise comme dans la version choisie" in client.get(f"/notes/{i}?retour=1").text
    # L'état d'avant le retour est lui-même dans l'historique : on peut revenir du retour
    assert any(v["raison"] == "avant_retour" and "aire 1" in v["contenu"] for v in histo.versions[i])


def test_identique_pas_de_bouton(client, carnet, histo):
    i = carnet.creer("TP", "même texte")["id"]
    vid = histo.ajouter(i, "TP", "même texte", 1)
    r = client.get(f"/notes/{i}/historique/{vid}").text
    assert "Identique à la note actuelle" in r and "Revenir à cette version" not in r


def test_copie_d_une_version_en_nouvelle_note(client, carnet, histo):
    i = carnet.creer("RIP", "v2", "BTS2", "Réseaux")["id"]
    vid = histo.ajouter(i, "RIP", "v1 ancien", 48)
    r = client.post(f"/notes/{i}/historique/{vid}/copie", follow_redirects=False)
    copie = max(carnet.notes)
    assert r.headers["location"] == f"/notes/{copie}" and carnet.notes[i]["contenu"] == "v2"
    assert carnet.notes[copie]["contenu"] == "v1 ancien" and carnet.notes[copie]["matiere"] == "Réseaux"
    assert carnet.notes[copie]["titre"].startswith("RIP (version du ")


def test_copie_d_une_version_de_config_reste_une_config(client, carnet, histo):
    i = carnet.creer("SW1", "conf t", "BTS2", "Réseaux", genre="config")["id"]
    vid = histo.ajouter(i, "SW1", "ancienne conf", 48)
    client.post(f"/notes/{i}/historique/{vid}/copie")
    assert carnet.notes[max(carnet.notes)]["genre"] == "config" and max(carnet.notes) != i


def test_historique_d_un_autre_compte_introuvable(client, carnet, histo):
    carnet.auteur = 2
    i = carnet.creer("Perso", "secret")["id"]
    vid = histo.ajouter(i, "Perso", "secret v0", 3)
    carnet.auteur = None
    assert client.get(f"/notes/{i}/historique").status_code == 404
    assert client.get(f"/notes/{i}/historique/{vid}").status_code == 404
    assert client.post(f"/notes/{i}/historique/{vid}/retour").status_code == 404
    assert carnet.notes[i]["contenu"] == "secret"
    carnet.tout_voir = True                                       # l'admin en « Tout voir » lit, sans modifier
    r = client.get(f"/notes/{i}/historique/{vid}")
    assert r.status_code == 200 and "Revenir à cette version" not in r.text
    assert client.post(f"/notes/{i}/historique/{vid}/retour").status_code == 403
    assert client.get(f"/notes/{i}/historique/999").status_code == 404


def test_outils_d_ecart():
    assert notes.ecart_mots("a b c", "a x c d") == (2, 1)
    assert notes.ecart_mots("", "") == (0, 0)
    blocs = notes.differences("\n".join(map(str, range(30))), "\n".join(map(str, range(30))).replace("15", "quinze"))
    genres = [b["genre"] for b in blocs]
    assert genres == ["coupe", "pareil", "retire", "ajoute", "pareil", "coupe"]
    assert blocs[0]["n"] == 13 and blocs[2]["lignes"] == ["15"]
    lignes = notes.avec_ecarts([{"id": 1, "titre": "A", "contenu": "un deux", "le": MAINTENANT, "raison": "point"}],
                               {"titre": "B", "contenu": "un deux trois", "maj_le": MAINTENANT})
    assert lignes[0]["actuelle"] and (lignes[0]["plus"], lignes[0]["titre_change"]) == (1, True)
    assert lignes[1]["premiere"] and lignes[1]["libelle_raison"] == "Pendant une longue séance"
