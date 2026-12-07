"""Carte des notions : liens dédoublonnés au-dessus du seuil, ponts entre années (notions.py)."""
from claunote import notions


def test_construire_garde_les_liens_forts_et_les_ponts():
    noeuds = [{"id": 1, "niveau": "Seconde", "matiere": "Maths", "titre": "Base 2", "mots_cles": ["binaire"]},
              {"id": 2, "niveau": "BTS2", "matiere": "Réseaux", "titre": "Sous-réseaux", "mots_cles": ["masque"]},
              {"id": 3, "niveau": "BTS2", "matiere": "Réseaux", "titre": "VLSM", "mots_cles": []},
              {"id": 4, "niveau": "6e", "matiere": "Français", "titre": "Le conte", "mots_cles": []}]
    liens = [{"de": 2, "vers": 1, "sim": 0.81}, {"de": 1, "vers": 2, "sim": 0.79}, {"de": 2, "vers": 3, "sim": 0.9},
             {"de": 4, "vers": 1, "sim": 0.2}, {"de": 3, "vers": 99, "sim": 0.99}]
    c = notions.construire(noeuds, liens)
    assert {(l["source"], l["target"]) for l in c["liens"]} == {(1, 2), (2, 3)}
    assert next(l for l in c["liens"] if l["source"] == 1)["sim"] == 0.81 and c["liens"][0]["pont"] is False
    assert c["ponts"] == [{"avant": {"id": 1, "titre": "Base 2", "niveau": "Seconde", "matiere": "Maths", "mots": ["binaire"]},
                           "apres": {"id": 2, "titre": "Sous-réseaux", "niveau": "BTS2", "matiere": "Réseaux", "mots": ["masque"]},
                           "sim": 0.81}]
    assert c["niveaux"] == ["6e", "Seconde", "BTS2"] and {n["id"]: n["degre"] for n in c["noeuds"]} == {1: 1, 2: 2, 3: 1, 4: 0}


def test_carte_en_cache_tant_que_rien_ne_change(monkeypatch):
    etat, calculs = {}, []
    monkeypatch.setattr(notions.db, "etat_valeur", lambda k: etat.get(k))
    monkeypatch.setattr(notions.db, "etat_ecrire", lambda k, v: etat.update({k: v}))
    monkeypatch.setattr(notions.db, "cle_du_compte", lambda nom, compte_id=None: nom)
    signature = {"v": "10:55"}
    monkeypatch.setattr(notions.db, "signature_carte_notions", lambda: signature["v"])
    monkeypatch.setattr(notions.db, "carte_notions", lambda voisins=4: calculs.append(1) or ([], []))
    notions.carte(); notions.carte()
    assert len(calculs) == 1
    signature["v"] = "11:60"
    notions.carte()
    assert len(calculs) == 2


def test_page_carte(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(notions, "carte", lambda: notions.construire(
        [{"id": 1, "niveau": "Seconde", "matiere": "Maths", "titre": "Base 2"},
         {"id": 2, "niveau": "BTS2", "matiere": "Réseaux", "titre": "Sous-réseaux <b>"}],
        [{"de": 1, "vers": 2, "sim": 0.8}]))
    r = client.get("/bibliotheque/carte")
    assert r.status_code == 200 and "Ponts les plus forts" in r.text and 'href="/doc/2"' in r.text
    assert "Sous-réseaux <b>" not in r.text and "vendor/d3.min.js" in r.text
    assert "/bibliotheque/carte" in client.get("/bibliotheque").text


from tests.test_site import anonyme, client  # noqa: E402,F401
