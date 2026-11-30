"""Avant le web : extraits des autres matières lus comme des cours, cités, et jamais bloquants."""
import json

from claunote import autres_matieres, coherence, db, index, lecture, revision

DOCS = [{"id": 3, "titre": "TP adressage", "nom": "a.pdf", "niveau": "BTS1", "matiere": "Réseau", "type": "TP",
         "transcription": "Adresse IP et masque."},
        {"id": -7, "titre": "Ma note", "matiere": None, "transcription": "note"}]


def _passage(pid, doc, matiere, texte, rang=0):
    return {"id": pid, "document_id": doc, "rang": rang, "texte": texte, "nom": f"{doc}.pdf", "titre": f"Cours {doc}",
            "niveau": "BTS1", "matiere": matiere, "type": "cours", "statut": "classe"}


def test_chercher_hors_de_la_matiere_et_regroupe(monkeypatch):
    vu = {}

    def faux(requete, vecteur, limite=8, sauf_matieres=None):
        vu.update(requete=requete, sauf=sauf_matieres)
        return [_passage(1, 20, "Maths", "conversion binaire décimal et masque", rang=2),
                _passage(2, 3, "Réseau", "déjà choisi"),
                _passage(3, 20, "Maths", "binaire : puissances de 2", rang=0),
                _passage(4, 21, "Anglais", "binaire en anglais : binary"),
                _passage(5, 22, "Histoire", "rien à voir")]
    monkeypatch.setattr(index, "vecteur_question", lambda q: None)
    monkeypatch.setattr(db, "chercher_passages", faux)
    monkeypatch.setattr(lecture, "classer", lambda q, textes: [0.9, 0.8, 0.3, 0.01][:len(textes)])
    autres = autres_matieres.chercher({"sujet": "binaire", "matiere": "Réseau"}, DOCS)
    assert vu["sauf"] == ["Réseau"]                           # la matière de la fiche (pas les notes)
    assert [d["id"] for d in autres] == [20, 21]              # sans le cours déjà choisi ni le hors-sujet
    maths = autres[0]
    assert maths["autre_matiere"] and maths["type"] == "cours — autre matière"
    # extraits remis dans l'ordre du cours
    assert maths["transcription"] == "binaire : puissances de 2\n[…]\nconversion binaire décimal et masque"


def test_sans_flashrank_il_faut_des_mots_du_sujet(monkeypatch):
    monkeypatch.setattr(index, "vecteur_question", lambda q: None)
    monkeypatch.setattr(lecture, "classer", lambda q, textes: None)
    monkeypatch.setattr(db, "chercher_passages", lambda *a, **k: [
        _passage(1, 20, "Maths", "Le masque de sous-réseau en binaire"),
        _passage(2, 21, "Français", "Le masque de Zorro")])
    autres = autres_matieres.chercher({"sujet": "masque sous-réseau", "matiere": "Réseau"}, DOCS)
    assert [d["id"] for d in autres] == [20]


def test_jamais_bloquant(monkeypatch):
    def panne(*a, **k):
        raise RuntimeError("base indisponible")
    monkeypatch.setattr(index, "vecteur_question", panne)
    monkeypatch.setattr(db, "chercher_passages", panne)
    assert autres_matieres.chercher({"sujet": "binaire", "matiere": "Réseau"}, DOCS) == []
    assert autres_matieres.chercher({"sujet": "", "matiere": "Réseau"}, DOCS) == []


def test_consigne_et_entete_dans_le_prompt(monkeypatch):
    vu = {}

    def faux(genre, prompt, cwd, lire, outils, entree, timeout):
        vu.update(prompt=prompt, entree=entree)
        return lire("# Binaire\nvu en Maths [D2]\n" + "x" * 100), "opus"
    monkeypatch.setattr(revision, "demander", faux)
    autre = {"id": 20, "titre": "Numération", "nom": "n.pdf", "niveau": "BTS1", "matiere": "Maths",
             "type": "cours — autre matière", "autre_matiere": True, "transcription": "binaire"}
    revision.generer("fiche", "binaire", DOCS[:1] + [autre])
    assert autres_matieres.CONSIGNE in vu["prompt"]
    assert "[D2] Numération (BTS1, Maths, cours — autre matière)" in vu["entree"]
    revision.generer("fiche", "binaire", DOCS[:1])
    assert autres_matieres.CONSIGNE not in vu["prompt"]


def test_cites_et_reprise_pour_une_modification(monkeypatch):
    reperes = {"D1": 3, "D2": -7, "D3": 20, "D4": 21}
    contenu = "vu en Maths [D3]"
    assert autres_matieres.cites(reperes, [3], contenu) == ["D3"]
    quiz = json.dumps([{"question": "?", "source": "D4"}])
    assert autres_matieres.cites(reperes, [3], quiz) == ["D4"]
    monkeypatch.setattr(db, "documents", lambda ids: [
        {"id": i, "titre": f"c{i}", "type": "cours", "transcription": "t" * 9000} for i in ids])
    repris = autres_matieres.depuis_reperes({"doc_ids": [3], "reperes": reperes})
    assert [d["id"] for d in repris] == [20, 21]
    assert all(d["autre_matiere"] and len(d["transcription"]) == autres_matieres.CARACTERES_DOC for d in repris)
    assert autres_matieres.depuis_reperes({"doc_ids": [3], "reperes": {"D1": 3}}) == []


def test_le_controle_ne_compte_pas_une_autre_matiere_hors_sujet():
    autre = {"titre": "Numération", "matiere": "Maths", "autre_matiere": True}
    texte = coherence.entree_controle({"sujet": "binaire", "genre": "fiche"}, "# A\n## B", [autre], [])
    assert "Numération (autre matière : Maths)" in texte
    assert "autre matière" in coherence.PROMPT
