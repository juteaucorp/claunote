import datetime as dt
import json
from pathlib import Path

import pytest

from claunote import agent, revision
from claunote.agent import ErreurAgent

DOCS = [{"id": 11, "nom": "a.pdf", "titre": "VLAN", "niveau": "BTS1", "matiere": "Réseaux", "type": "Cours",
         "transcription": "Un VLAN segmente un réseau."},
        {"id": 12, "nom": "b.pdf", "titre": None, "niveau": "BTS1", "matiere": "Réseaux", "type": "TP",
         "transcription": "x" * 200}]


def test_contexte_numerote_sans_condenser_quand_tout_tient(monkeypatch):
    monkeypatch.setattr(agent, "appeler_claude", lambda *a, **k: pytest.fail("aucune condensation attendue"))
    texte, reperes, condenses = revision.contexte(DOCS)
    assert reperes == {"D1": 11, "D2": 12} and condenses == 0
    assert texte.startswith("[D1] VLAN (BTS1, Réseaux, Cours)") and "[D2] b.pdf" in texte and "x" * 200 in texte


def test_grouper_coupe_les_cours_trop_longs():
    blocs = ["[D1] A\n" + "a" * 50, "[D2] B\n" + "b" * 50, "[D3] C\n" + "c" * 250]
    groupes = revision.grouper(blocs, taille=130)
    assert all(len(g) <= 130 for g in groupes)
    assert groupes[0].startswith("[D1] A") and "[D2] B" in groupes[0]
    assert "[D3] C (partie 1)" in groupes[1] and "[D3] C (partie 3)" in "".join(groupes)
    assert "".join(groupes).count("c") == 250  # rien de perdu


def test_beaucoup_de_cours_condenses_par_groupes_puis_tous_utilises(monkeypatch):
    monkeypatch.setattr(revision, "BUDGET", 500)
    monkeypatch.setattr(revision, "GROUPE", 450)
    docs = [{"id": 100 + i, "nom": f"c{i}.pdf", "titre": f"Cours {i}", "niveau": "BTS1", "matiere": "Réseaux",
             "type": "Cours", "transcription": "notion " * 40} for i in range(1, 9)]
    appels = []

    def faux(prompt, cwd, outils=None, entree=None, timeout=0, modele="", **k):
        appels.append((k.get("tache"), modele, entree))
        if k.get("tache") == "condense":
            reperes = sorted(set(re.findall(r"\[D\d+\]", entree)), key=lambda r: int(r[2:-1]))
            return "\n".join(f"### {r} résumé" for r in reperes)
        return "## L'essentiel\n" + "Tout le cours [D1] [D8]. " * 5

    import re
    monkeypatch.setattr(agent, "appeler_claude", faux)
    memoire, etapes = revision.Memoire(), []
    contenu, reperes, web = revision.generer("fiche", "VLAN", docs, memoire=memoire, progres=etapes.append)
    condenses = [a for a in appels if a[0] == "condense"]
    assert len(condenses) >= 3 and all(m == "haiku" for _, m, _ in condenses)
    assert len(reperes) == 8 and reperes["D8"] == 108  # aucun cours laissé de côté
    final = appels[-1][2]
    assert all(f"[D{i}]" in final for i in range(1, 9)) and "notion notion" not in final
    assert etapes[0].startswith("cours condensés 1/") and etapes[-1] == "rédaction"
    # Deuxième support sur les mêmes cours (campagne, ou reprise après une limite) : rien n'est recondensé
    appels.clear()
    revision.generer("fiche", "VLAN", docs, memoire=memoire)
    assert [a[0] for a in appels] == ["fiche"]


def test_pieces_jointes_lues_par_l_agent(monkeypatch, tmp_path):
    vu = {}

    def faux(prompt, cwd, outils=None, entree=None, **k):
        vu.update(prompt=prompt, outils=outils, entree=entree, fichiers=sorted(p.name for p in Path(cwd).iterdir()))
        return "## L'essentiel\nRévise lundi [D1] pour l'épreuve de mardi 8 h.\n" + "x" * 80

    import zipfile
    docx = tmp_path / "c.docx"
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   '<w:body><w:p><w:r><w:t>Épreuve de maths mardi 8 h</w:t></w:r></w:p></w:body></w:document>')
    monkeypatch.setattr(agent, "appeler_claude", faux)
    pieces = [{"nom": "Emploi du temps.png", "contenu": b"\x89PNG"}, {"nom": "convocation.docx", "contenu": docx.read_bytes()},
              {"nom": "virus.exe", "contenu": b"MZ"}]
    revision.generer("fiche", "VLAN", DOCS, pieces=pieces)
    assert vu["fichiers"] == ["piece1_emploi-du-temps.png", "piece2_convocation.docx", ]
    assert "Read" in vu["outils"] and "`piece1_emploi-du-temps.png`" in vu["prompt"] and "pas des cours" in vu["prompt"]
    assert "Épreuve de maths mardi 8 h" in vu["entree"] and vu["entree"].index("Épreuve") < vu["entree"].index("[D1] VLAN")
    # Sans pièce jointe : pas d'outil Read
    revision.generer("fiche", "VLAN", DOCS)
    assert vu["outils"] == ["WebSearch", "WebFetch"] and "Read" not in vu["prompt"]


def test_prompt_plan_demande_une_date():
    with pytest.raises(ValueError):
        revision.prompt("plan", "VLAN")
    p = revision.prompt("plan", "VLAN", dt.date(2026, 10, 30), aujourdhui=dt.date(2026, 10, 23))
    assert "vendredi 30/10/2026" in p and "vendredi 23/10/2026" in p


def test_parse_quiz_ignore_les_questions_invalides():
    texte = json.dumps({"questions": [
        {"question": "Q1", "choix": ["a", "b", "c"], "reponse": 1, "explication": "car", "source": "D1"},
        {"question": "Q2", "choix": ["a"], "reponse": 0},
        {"question": "Q3", "choix": ["a", "b"], "reponse": 5}]})
    qs = revision.parse_quiz("```json\n" + texte + "\n```")
    assert [q["question"] for q in qs] == ["Q1"]
    with pytest.raises(ErreurAgent):
        revision.parse_quiz('{"questions": []}')


def test_generer_passe_les_cours_sur_l_entree(monkeypatch):
    vu = {}

    def faux(prompt, cwd, outils=None, entree=None, timeout=0, **k):
        vu.update(prompt=prompt, entree=entree, outils=outils)
        return ("## L'essentiel\nUn VLAN… [D1], norme 802.1Q [W1]\n\n## Sources web\n"
                "- [W1] IEEE 802.1Q — https://fr.wikipedia.org/wiki/IEEE_802.1Q\n")

    monkeypatch.setattr(agent, "appeler_claude", faux)
    contenu, reperes, web = revision.generer("fiche", "VLAN", DOCS)
    assert contenu == "## L'essentiel\nUn VLAN… [D1], norme 802.1Q [W1]" and reperes["D1"] == 11
    assert web == [{"repere": "W1", "titre": "IEEE 802.1Q", "url": "https://fr.wikipedia.org/wiki/IEEE_802.1Q"}]
    assert "[D1] VLAN" in vu["entree"] and "« VLAN »" in vu["prompt"]
    # Le web est permis, l'agent décide ; les cours restent la base
    assert vu["outils"] == ["WebSearch", "WebFetch"] and "Ses cours d'abord" in vu["prompt"]
    assert "## Sources web" in vu["prompt"]
    with pytest.raises(ErreurAgent):
        revision.generer("fiche", "VLAN", [])


def test_nom_fichier():
    assert revision.nom_fichier("quiz", "Les réseaux : VLAN", dt.date(2026, 10, 23)) == "2026-10-23_quiz_les-reseaux-vlan.md"


def test_parse_cartes():
    texte = json.dumps({"cartes": [{"recto": "VLAN ?", "verso": "Réseau virtuel", "source": "D1"},
                                   {"recto": "", "verso": "x"}, "pas une carte"]})
    assert revision.parse_cartes("Voici :\n" + texte) == [{"recto": "VLAN ?", "verso": "Réseau virtuel", "source": "D1"}]
    with pytest.raises(ErreurAgent):
        revision.parse_cartes('{"cartes": []}')
    assert "flashcards" in revision.prompt("cartes", "VLAN") and "20 flashcards" in revision.prompt("cartes", "VLAN")


def test_repetition_espacee_fsrs():
    t = dt.datetime(2026, 10, 23, 18, tzinfo=dt.timezone.utc)
    neuve = {"id": 1, "facilite": 2.5, "intervalle": 0, "repetitions": 0, "prochaine": t.date(), "vue_le": None}
    # Nouvelle carte : « À revoir » et « Bien » la refont voir dans quelques minutes (étapes d'apprentissage)
    assert revision.delai(neuve, 0, t) == "1 min" and revision.delai(neuve, 4, t) == "10 min"
    assert revision.delai(neuve, 5, t) not in ("1 min", "10 min")       # « Facile » : directement dans des jours
    m = revision.repetition(neuve, 4, t)
    assert m["repetitions"] == 1 and m["retenue"] is None and m["fsrs"]["card_id"] == 1
    # Suivie : l'état FSRS est repris, l'intervalle grandit avec les bonnes réponses
    k = {**neuve, "fsrs": m["fsrs"], "repetitions": 1}
    m2 = revision.repetition(k, 4, m["echeance"], hasard=False)
    k2 = {**k, "fsrs": m2["fsrs"], "repetitions": 2}
    m3 = revision.repetition(k2, 4, m2["echeance"], hasard=False)
    assert m3["intervalle"] > m2["intervalle"] >= 1 and 0 < m3["retenue"] <= 1
    # Ratée : elle revient vite et devient plus difficile
    m4 = revision.repetition({**k2, "fsrs": m3["fsrs"]}, 0, m3["echeance"], hasard=False)
    assert m4["intervalle"] == 0 and m4["difficulte"] > m3["difficulte"] and m4["repetitions"] == 2
    with pytest.raises(ValueError):
        revision.repetition(neuve, 2, t)


def test_carte_sm2_reprise_par_fsrs():
    """Une carte suivie avec l'ancien SM-2 garde son rythme : intervalle de 30 j → elle n'est pas remise à zéro."""
    t = dt.datetime(2026, 10, 23, 18, tzinfo=dt.timezone.utc)
    ancienne = {"id": 2, "facilite": 2.6, "intervalle": 30, "repetitions": 5, "prochaine": t.date(),
                "vue_le": t - dt.timedelta(days=30)}
    c = revision.carte_fsrs(ancienne)
    assert c.state.name == "Review" and c.stability == 30 and 1 <= c.difficulty <= 10
    assert revision.repetition(ancienne, 4, t, hasard=False)["intervalle"] > 30
    assert revision.carte_fsrs({**ancienne, "facilite": 1.3}).difficulty > c.difficulty


def test_consigne_et_epreuve_blanche():
    p = revision.prompt("examen", "Suites", consigne="Insiste sur les suites géométriques\nPas de calculatrice")
    assert "Suites" in p and "## Corrigé" in p and "> Pas de calculatrice" in p and "2 heures" in p
    assert "Consigne" not in revision.prompt("fiche", "VLAN")
    sujet, corrige = revision.separer_corrige("# Sujet\n## Exercice 1\nQ\n\n## Corrigé\nR")
    assert sujet == "# Sujet\n## Exercice 1\nQ" and corrige == "## Corrigé\nR"
    assert revision.separer_corrige("sans corrigé") == ("sans corrigé", "")


def test_parse_programme_garde_la_periode():
    debut, fin = dt.date(2026, 11, 2), dt.date(2026, 11, 4)
    texte = 'Voici : {"conseil": "Courage", "jours": [' \
            '{"date": "2026-11-03", "titre": "CEJM", "taches": [{"matiere": "CEJM", "quoi": "Épreuve", "duree": "240", "support": "examen"}]},' \
            '{"date": "2026-11-02", "titre": "Maths", "taches": [{"matiere": "Maths", "quoi": "Fiche", "duree": 999, "support": "inconnu"}, {"quoi": ""}]},' \
            '{"date": "2026-11-09", "titre": "hors période", "taches": []}, {"date": "pas une date"}]}'
    p = revision.parse_programme(texte, debut, fin)
    assert p["conseil"] == "Courage" and [j["date"] for j in p["jours"]] == ["2026-11-02", "2026-11-03"]
    assert p["jours"][0]["taches"] == [{"matiere": "Maths", "quoi": "Fiche", "duree": 300, "support": ""}]
    assert p["jours"][1]["taches"][0]["support"] == "examen" and p["jours"][1]["taches"][0]["duree"] == 240
    with pytest.raises(revision.ErreurAgent):
        revision.parse_programme('{"jours": [{"date": "2030-01-01"}]}', debut, fin)


def test_jours_programme_relie_les_supports():
    programme = {"jours": [{"date": "2026-11-02", "titre": "", "taches": [
        {"matiere": "Mathématiques", "quoi": "Épreuve", "duree": 120, "support": "examen"},
        {"matiere": "CEJM", "quoi": "Relire", "duree": 30, "support": ""}]}]}
    revs = [{"id": 7, "genre": "examen", "matiere": "Maths"}, {"id": 8, "genre": "examen", "matiere": "Mathématiques"}]
    jours = revision.jours_programme(programme, ["2026-11-02:1"], revs)
    assert jours[0]["libelle"] == "lundi 02/11" and jours[0]["minutes"] == 150
    t0, t1 = jours[0]["taches"]
    assert t0["revision"]["id"] == 8 and not t0["fait"] and t0["cle"] == "2026-11-02:0"
    assert t1["revision"] is None and t1["fait"]


def test_entree_programme():
    e = revision.entree_programme("BTS blanc lundi", [
        {"matiere": "Maths", "niveau": "BTS2", "sujet": "suites", "supports": ["examen", "fiche"], "cours": ["Suites"]}],
        [{"le": dt.datetime(2026, 11, 3, 8), "matiere": "MATHS", "genre": "evaluation", "titre": "DS"}])
    assert "BTS blanc lundi" in e and "Maths (BTS2) sur « suites » : supports préparés : Épreuve blanche, Fiche" in e
    assert "mardi 03/11/2026 : MATHS (evaluation) DS" in e
    e = revision.entree_programme("", [], [], [{"matiere": "Maths", "date": "2026-11-03", "heure": "08:00"},
                                               {"matiere": "CEJM", "date": "2026-11-04", "heure": ""}])
    assert "Épreuves (dates fixées par l'élève) :\n- Maths : mardi 03/11/2026 à 08 h 00\n- CEJM : mercredi 04/11/2026" in e
    assert "plusieurs années" in revision.prompt_programme("BTS blanc", dt.date(2026, 11, 2), dt.date(2026, 11, 6))


def test_sources_web_d_un_quiz():
    texte = ('{"questions": [{"question": "Q", "choix": ["a", "b"], "reponse": 0, "source": "W1"}], '
             '"web": [{"repere": "W1", "titre": "ANSSI", "url": "https://cyber.gouv.fr/x"}, '
             '{"repere": "W2", "url": "javascript:alert(1)"}, {"repere": "pas un repère", "url": "https://a.b"}]}')
    assert revision.web_json(texte) == [{"repere": "W1", "titre": "ANSSI", "url": "https://cyber.gouv.fr/x"}]
    assert revision.web_json('{"questions": []}') == [] and revision.web_json("rien") == []
    p = revision.prompt("quiz", "RGPD")
    assert '"web": [{"repere": "W1"' in p and "{{" not in p
    # Pas de section web : le texte reste entier
    assert revision.separer_web("# Fiche\n## Pièges") == ("# Fiche\n## Pièges", [])


def test_jours_programme_ancien_format():
    """Un programme sans « support » (ancienne version) s'affiche au lieu de planter l'accueil."""
    from claunote import revision
    jours = revision.jours_programme({"jours": [{"date": "2026-11-02", "taches": [
        {"matiere": "Réseaux", "quoi": "Relire", "duree": 30}]}]}, [])
    assert jours[0]["taches"][0]["support"] == "" and jours[0]["minutes"] == 30 and jours[0]["titre"] == ""


def test_prompt_complete_hors_cours_par_defaut_et_strict_sur_demande():
    p = revision.prompt("fiche", "Lois binomiales", consigne="Insiste sur les suites")
    assert "ne refuse JAMAIS" in p and "[IA]" in p and "Hors de tes cours" in p and "programme officiel" in p
    assert "sans inventer" not in p and "reste strictement" not in p
    s = revision.prompt("fiche", "Lois binomiales", consigne="Insiste sur les suites", strict=True)
    assert "reste strictement dans ses cours" in s and "sans inventer de contenu absent des cours" in s
    assert "ne refuse JAMAIS" not in s
    assert "marquées [IA] dans le corrigé" in revision.prompt("examen", "Suites")
    assert "ni notion absente des cours" in revision.prompt("examen", "Suites", strict=True)
    assert '"source": "IA"' in revision.prompt("quiz", "Suites")


def test_cours_sans_transcription_signale():
    docs = DOCS + [{"id": 13, "nom": "scan.jpg", "titre": "Suites", "niveau": "BTS2", "matiere": "Maths",
                    "type": "Cours", "transcription": None}]
    texte, _, _ = revision.contexte(docs)
    assert "[D3] Suites (BTS2, Maths, Cours)\n" + revision.SANS_TEXTE in texte
    assert [d["id"] for d in revision.sans_texte(docs)] == [13]


def test_generer_transmet_le_mode_strict(monkeypatch):
    vu = []
    monkeypatch.setattr(revision, "demander", lambda tache, prompt, *a, **k: (vu.append(prompt) or
                        (("# Fiche\n" + "Une loi binomiale [IA] compte les succès. " * 3, []), "sonnet")))
    revision.generer("fiche", "Lois binomiales", DOCS)
    revision.generer("fiche", "Lois binomiales", DOCS, strict=True)
    assert "ne refuse JAMAIS" in vu[0] and "ne refuse JAMAIS" not in vu[1]


def test_fiche_synthese_pas_un_plan():
    """La fiche demandée est une synthèse dense avec pièges et questions, pas un plan ni un résumé."""
    p = revision.prompt("fiche", "CEJM")
    assert "FICHE SYNTHÈSE" in p and "NI un plan de révision" in p
    assert "PIÈGES" in p and "QUESTIONS" in p and "RÉPONSES" in p
    assert "Vue d'ensemble" not in p


def test_aerer_listes():
    """Une liste collée à un paragraphe est décollée (sinon Markdown la rend en un bloc), sauf dans le code."""
    assert revision.aerer_listes("Phrase :\n- a\n- b") == "Phrase :\n\n- a\n- b"
    assert revision.aerer_listes("- a\n- b\n\n1. c") == "- a\n- b\n\n1. c"
    assert revision.aerer_listes("```\nx\n- a\n```") == "```\nx\n- a\n```"
    assert revision.aerer_listes("| a |\n- b") == "| a |\n- b"


def test_retoucher_une_fiche(monkeypatch):
    """Modification demandée par l'élève : l'IA reçoit les cours, la fiche actuelle et la demande, et renvoie tout."""
    vu = {}

    def faux(prompt, cwd, outils=None, entree=None, timeout=0, **k):
        vu.update(prompt=prompt, entree=entree)
        return "# Fiche\n## 1. SUITES\n- **q** = raison [D1]\n- **Exemple** : u0 = 2, q = 3 → u2 = 18. [D1]\n"

    monkeypatch.setattr(agent, "appeler_claude", faux)
    rev = {"id": 3, "genre": "fiche", "sujet": "Suites", "contenu": "# Fiche\n## 1. SUITES\n- **q** = raison [D1]",
           "consigne": "pour le BTS blanc", "sources_web": [{"repere": "W1", "titre": "t", "url": "https://x"}]}
    contenu, web = revision.retoucher(rev, "ajoute un exemple chiffré", DOCS)
    assert "u2 = 18" in contenu and web == rev["sources_web"]   # sources web d'avant gardées
    assert "ajoute un exemple chiffré" in vu["prompt"] and "COMPLET" in vu["prompt"] and "FICHE SYNTHÈSE" in vu["prompt"]
    assert "pour le BTS blanc" in vu["prompt"]
    assert vu["entree"].index("[D1] VLAN") < vu["entree"].index(revision.MARQUE_ACTUEL) < vu["entree"].index("raison [D1]")
    with pytest.raises(ErreurAgent):
        revision.retoucher(rev, "  ", DOCS)
    with pytest.raises(ErreurAgent):
        revision.retoucher({**rev, "contenu": ""}, "plus court", DOCS)


def test_aerer_tableaux():
    """Une ligne collée sous un tableau n'en devient pas une rangée ; un tableau collé à un paragraphe est reconnu."""
    t = "Avant :\n| a | b |\n|---|---|\n| 1 | 2 |\n- puce\nTexte"
    assert revision.aerer_listes(t) == "Avant :\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- puce\n\nTexte"
    assert revision.aerer_listes("| a | b |\n|---|---|\n| 1 | 2 |\n\nx") == "| a | b |\n|---|---|\n| 1 | 2 |\n\nx"
    assert revision.aerer_listes("```\n| a |\n|---|\nx\n```") == "```\n| a |\n|---|\nx\n```"


def test_consignes_de_format_des_formules():
    p = revision.prompt("fiche", "Suites")
    assert "jamais de \\frac ou \\sigma hors des $" in p and "$\\frac{1}{2}$" in p and "ligne vide avant et après" in p


def test_titre_court_d_une_longue_demande():
    long = ("Mathématiques : existe parce que la numération sert aux langages bas niveau et que l'arithmétique "
            "modulaire est utile à la cryptographie. ac-orleans-tours 2. Calcul matriciel Somme et produit")
    court = revision.titre_court(long)
    assert court.endswith("…") and len(court) <= revision.TITRE_MAX + 1 and court.startswith("Mathématiques : existe")
    assert revision.titre_court("Réseaux : VLAN") == "Réseaux : VLAN"
    assert revision.titre_du_support("# MATHÉMATIQUES — FICHE SYNTHÈSE (BTS)\n## 1.", "x", "Mathématiques") == \
        "Mathématiques"
    assert revision.titre_du_support("# Algèbre de Boole — FICHE SYNTHÈSE", "x", "Mathématiques") == \
        "Mathématiques : Algèbre de Boole"
    assert revision.titre_du_support("pas de titre", "x") is None


def test_piece_jointe_pdf_donnee_en_images_avec_son_texte(tmp_path):
    from tests.test_agent import COURS, _pdf
    pdf = _pdf(tmp_path / "source.pdf", [COURS, COURS], image=(500, 400))
    dossier = tmp_path / "travail"
    dossier.mkdir()
    a_lire, texte = revision.preparer_pieces([{"nom": "Dates BTS.pdf", "contenu": pdf.read_bytes()}], dossier)
    assert len(a_lire) == 2 and all(n.endswith(".jpg") and (dossier / n).exists() for n in a_lire)
    assert "Dates BTS.pdf" in texte and texte.count("VLAN") == 10


def test_copie_corrigee_separe_les_flashcards():
    md = ("# Correction de ta copie : DS VLAN\nNote 12/20 : le trunk a coûté le plus.\n\n## Tes erreurs\n" + "texte " * 30
          + '\n\n## Flashcards de tes erreurs\n```json\n{"cartes": [{"recto": "VLAN natif ?", "verso": "Non étiqueté", "source": "D1"}]}\n```')
    contenu, _ = revision._lecteur("copie")(md)
    texte, cartes = revision.separer_cartes_copie(contenu)
    assert texte.startswith("# Correction de ta copie") and "Flashcards" not in texte
    assert cartes == [{"recto": "VLAN natif ?", "verso": "Non étiqueté", "source": "D1"}]
    assert revision.separer_cartes_copie("# Sans cartes\nrien")[1] == []
    assert "copie" in revision.prompt("copie", "DS VLAN", fichiers=["copie.jpg"])


def test_pas_d_ouverture_de_page_avec_un_texte_d_un_autre_compte(monkeypatch):
    """Cours ou note d'un autre compte dans l'appel : WebSearch seulement, et le prompt ne parle plus de WebFetch."""
    vu = {}
    monkeypatch.setattr(agent, "appeler_claude", lambda prompt, cwd, outils=None, **k: vu.update(
        prompt=prompt, outils=outils) or "# Fiche\n" + "texte " * 40)
    monkeypatch.setattr(revision.db, "compte_actuel", lambda: 1)
    a_moi, autre = [{**DOCS[0], "compte_id": 1}], [{**DOCS[0], "compte_id": 2}]
    revision.generer("fiche", "VLAN", a_moi)
    assert vu["outils"] == ["WebSearch", "WebFetch"] and "(WebSearch, WebFetch)" in vu["prompt"]
    for docs, autrui in ((a_moi + autre, False), (a_moi, True)):   # `autrui` : dans les repères (coherence.preparer)
        revision.generer("fiche", "VLAN", docs, autrui=autrui)
        assert vu["outils"] == ["WebSearch"] and "WebFetch" not in vu["prompt"] and "WebSearch" in vu["prompt"]
    monkeypatch.setattr(revision.db, "tous_a_moi", lambda ids: -4 not in list(ids))
    rev = {"genre": "fiche", "sujet": "VLAN", "contenu": "# Fiche", "reperes": {"D1": DOCS[0]["id"]}}
    revision.retoucher(rev, "plus court", a_moi)
    assert "WebFetch" in vu["outils"]
    revision.retoucher({**rev, "reperes": {"D1": -4}}, "plus court", a_moi)   # la note citée n'est plus publique
    assert vu["outils"] == ["WebSearch"] and "WebFetch" not in vu["prompt"]
