"""Régressions de l'audit « génération IA » : sorties de Claude réalistes et piégeuses (simulées, sans appel)."""
import datetime as dt
import json
import re

import pytest

from claunote import agent, anki, demande, main, pdf, question, revision, schemas, worker
from claunote.agent import ErreurAgent


# --- JSON des quiz, flashcards et programmes ------------------------------------------------

@pytest.mark.parametrize("verso, attendu", [
    (r"$20\%$", r"$20\%$"),                 # \% : échappement JSON invalide
    (r"$E = \{1, 2\}$", r"$E = \{1, 2\}$"),  # \{ \} : idem
    (r"`\d+`", r"`\d+`"),                    # regex écrite telle quelle
    (r"$1\,000$", r"$1\,000$"),
])
def test_antislashs_latex_et_regex_non_echappes(verso, attendu):
    texte = '{"cartes": [{"recto": "Q ?", "verso": "' + verso + '", "source": "D1"}]}'
    assert revision.parse_cartes(texte)[0]["verso"] == attendu


@pytest.mark.parametrize("texte", ["Coût : 5 $\nVente : 10 $ net", "5 $\nnet : 3 $", "5 $ de café, 10 $"])
def test_deux_prix_en_dollars_ne_sont_pas_une_formule(texte):
    assert revision.objet_json(json.dumps({"q": texte}))["q"] == texte      # « \n » et « \u00e9 » du JSON gardés
    assert revision.objet_json(r'{"q": "$a \neq b \nu \times \frac{1}{2}$"}')["q"] == r"$a \neq b \nu \times \frac{1}{2}$"


def test_aujourd_hui_a_paris_apres_minuit(monkeypatch):
    """22 h 30 UTC : déjà demain à Paris (date des PDF, « demain » du formulaire, date dite à l'IA)."""
    class Horloge(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 7, 1, 22, 30, tzinfo=dt.timezone.utc).astimezone(tz)
    monkeypatch.setattr(revision.dt, "datetime", Horloge)
    vus = []
    monkeypatch.setattr(pdf, "rendre", lambda html: vus.append(html) or b"%PDF")
    pdf.revision_pdf({"sujet": "x", "genre": "plan", "statut": "pret", "contenu": "x", "reperes": {}}, {})
    assert "02/07/2026" in vus[0] and revision.date_fr(dt.date(2026, 7, 2)) in revision.prompt("plan", "x", dt.date(2026, 7, 9))


def test_json_entoure_de_texte_avec_accolades():
    avant = 'Voici les cartes sur {x} :\n```json\n{"cartes": [{"recto": "a", "verso": "b"}]}\n```'
    apres = '{"cartes": [{"recto": "a", "verso": "b"}]}\nJ\'ai fait {1} paquet.'
    assert revision.parse_cartes(avant)[0]["recto"] == "a"
    assert revision.parse_cartes(apres)[0]["verso"] == "b"


def test_liste_seule_sans_cle():
    assert len(revision.parse_cartes('[{"recto": "a", "verso": "b"}, {"recto": "c", "verso": "d"}]')) == 2
    assert revision.parse_cartes('```json\n[{"recto": "a", "verso": "b"}]\n```')[0]["recto"] == "a"


def test_le_latex_deja_bien_echappe_reste_juste():
    texte = '{"cartes": [{"recto": "Raison ?", "verso": "$q = \\\\frac{u_{n+1}}{u_n}$ et\\nfin"}]}'
    assert revision.parse_cartes(texte)[0]["verso"] == "$q = \\frac{u_{n+1}}{u_n}$ et\nfin"


def test_verso_en_liste_de_lignes():
    k = revision.parse_cartes('{"cartes": [{"recto": "Étapes ?", "verso": ["1. a", "2. b"]}]}')[0]
    assert k["verso"] == "1. a\n2. b"


def test_question_mal_formee_sautee_pas_de_plantage():
    texte = json.dumps({"questions": ["oops", {"question": "q", "choix": "abcd", "reponse": 0},
                                      {"question": "Vraie ?", "choix": ["a", "b"], "reponse": 1}]})
    assert [q["question"] for q in revision.parse_quiz(texte)] == ["Vraie ?"]
    with pytest.raises(ErreurAgent):   # rien d'utilisable : ErreurAgent (escalade), jamais AttributeError
        revision.parse_quiz('{"questions": ["a", "b"]}')
    with pytest.raises(ErreurAgent):
        revision.parse_quiz('{"questions": "pas une liste"}')


def test_quiz_trop_de_choix_ecarte_pour_le_pdf():
    neuf = {"question": "q", "choix": list("abcdefghi"), "reponse": 8}
    ok = {"question": "r", "choix": ["a", "b"], "reponse": 0}
    assert [q["question"] for q in revision.parse_quiz(json.dumps({"questions": [neuf, ok]}))] == ["r"]


def test_programme_avec_texte_autour():
    texte = ('Voici le programme {semaine} :\n{"conseil": "Courage", "jours": [{"date": "2026-12-02", "titre": "J1", '
             '"taches": [{"matiere": "Maths", "quoi": "Relire $\\frac{a}{b}$", "duree": 30, "support": "fiche"}]}]}')
    p = revision.parse_programme(texte, dt.date(2026, 12, 1), dt.date(2026, 12, 5))
    assert p["jours"][0]["taches"][0]["quoi"] == "Relire $\\frac{a}{b}$"


def test_web_json_avec_texte_autour():
    texte = 'Fait {ok}.\n{"cartes": [], "web": [{"repere": "W1", "titre": "T", "url": "https://a.fr"}]}'
    assert revision.web_json(texte) == [{"repere": "W1", "titre": "T", "url": "https://a.fr"}]


# --- Markdown : corrigé, sources web, clôture ------------------------------------------------

@pytest.mark.parametrize("titre", ["## Corrigé", "## CORRIGÉ", "# Corrigé", "## Corrigé détaillé", "## 3. Corrigé",
                                   "## **Corrigé**", "## Corrige"])
def test_corrige_separe_quelle_que_soit_l_ecriture(titre):
    sujet, corrige = revision.separer_corrige(f"# Épreuve\n## Exercice 1 (5 points)\nQ1\n\n{titre}\nR1")
    assert sujet == "# Épreuve\n## Exercice 1 (5 points)\nQ1" and corrige.startswith(titre)


def test_corrige_pas_coupe_sur_un_mot_qui_commence_pareil():
    assert revision.separer_corrige("# Épreuve\n## Corrigeons ensemble\nx")[1] == ""


def test_sources_web_titre_niveau_3_et_liens_markdown():
    texte = ("# Fiche\ncontenu\n\n### Sources web\n- [W1] [ANSSI — Guide](https://www.ssi.gouv.fr/guide/)\n"
             "- [W2] **Légifrance** : <https://www.legifrance.gouv.fr/x>\n"
             "- [W3] [Python](https://fr.wikipedia.org/wiki/Python_(langage)).")
    corps, web = revision.separer_web(texte)
    assert corps == "# Fiche\ncontenu"     # plus de « # » orphelin à la fin
    assert [(w["titre"], w["url"]) for w in web] == [
        ("ANSSI — Guide", "https://www.ssi.gouv.fr/guide/"), ("Légifrance", "https://www.legifrance.gouv.fr/x"),
        ("Python", "https://fr.wikipedia.org/wiki/Python_(langage)")]


def test_fiche_entouree_d_une_cloture_markdown():
    fiche = "# VLAN — FICHE SYNTHÈSE\n## 1. PRINCIPE\n- **VLAN** : réseau logique " + "x " * 40
    contenu, web = revision._lecteur("fiche")(f"```markdown\n{fiche}\n```\n\n## Sources web\n- [W1] T — https://a.fr")
    assert contenu.startswith("# VLAN") and "```" not in contenu and web[0]["url"] == "https://a.fr"
    vrais_blocs = "```dot A\ndigraph { a -> b }\n```\n" + "texte " * 20 + "\n```svg B\n<svg/>\n```"
    assert revision.sans_cloture(vrais_blocs) == vrais_blocs
    assert revision.sans_cloture("```\nshow vlan brief\n```", markdown_seul=True) == "```\nshow vlan brief\n```"


def test_transcription_qui_commence_et_finit_par_du_code():
    t = "```python\nprint(1)\n```\nExplication\n```bash\nls\n```"
    assert agent._sans_cloture(t) == t
    assert agent._sans_cloture("```markdown\n# Titre\ntexte\n```") == "# Titre\ntexte"
    assert agent._sans_cloture("```python\nprint(1)\n```") == "```python\nprint(1)\n```"


# --- Titre court tiré du support --------------------------------------------------------------

@pytest.mark.parametrize("ligne, matiere, attendu", [
    ("# FICHE SYNTHÈSE — Le contrat de travail", "CEJM", "CEJM : Le contrat de travail"),
    ("# **CEJM — FICHE SYNTHÈSE**", "CEJM", None),   # égal à la matière… et à l'ancien titre « CEJM »
    ("# LES VLAN ET LE ROUTAGE INTER-VLAN — FICHE SYNTHÈSE (BTS SIO)", "Réseaux",
     "Réseaux : Les VLAN et le routage inter-VLAN"),
    ("# BTS SIO — Épreuve E5 : administration", "Réseaux", "Réseaux : Épreuve E5 : administration"),
    ("# Plan de révision — Suites géométriques", "Mathématiques", "Mathématiques : Suites géométriques"),
    ("# FICHE SYNTHÈSE (BTS SIO)", "Maths", None),
])
def test_titre_du_support(ligne, matiere, attendu):
    assert revision.titre_du_support(f"{ligne}\n## 1. X", "CEJM", matiere) == attendu


def test_titre_egal_a_la_matiere_garde_sa_casse():
    assert revision.titre_du_support("# CEJM — FICHE SYNTHÈSE", "ancien…", "CEJM") == "CEJM"


# --- Rendu : code, SVG ---------------------------------------------------------------------

def test_code_echappe_une_seule_fois_site_et_pdf():
    t = "```sql\nSELECT * FROM t WHERE age < 18 AND a <> b;\n```\n\nEt `a && b` ; hors code : 5 < 6 & 7."
    for rendu in (main.rendu_markdown(t), str(pdf.md(t))):
        brut = re.sub(r"</?span[^>]*>", "", rendu)   # le bloc est coloré par Pygments : son texte, sans les couleurs
        assert "age &lt; 18" in brut and "&lt;&gt; b" in brut and "<code>a &amp;&amp; b</code>" in rendu
        assert "&amp;lt;" not in rendu and "&amp;amp;" not in rendu
        assert "5 &lt; 6 &amp; 7" in rendu
    assert "<code>&lt;script&gt;</code>" in main.rendu_markdown("`<script>`")   # toujours neutralisé


def test_svg_avec_esperluette_ou_entite_html_dessine():
    for texte in ("TCP & UDP", "a&nbsp;b &eacute;", "x < 5", "R&amp;D &#233;"):
        svg = schemas.nettoyer_svg(f'<svg viewBox="0 0 720 100"><text x="10" y="50" font-size="14">{texte}</text></svg>')
        assert svg is not None, texte
    assert "TCP &amp; UDP" in schemas.nettoyer_svg('<svg viewBox="0 0 9 9"><text>TCP & UDP</text></svg>')
    # rien de dangereux ne passe pour autant
    sale = schemas.nettoyer_svg('<svg viewBox="0 0 9 9"><rect width="5" height="5" onclick="x()"/>'
                                '<script>alert(1)</script><text>&lt;script&gt;</text></svg>')
    assert "onclick" not in sale and "<script" not in sale


def test_svg_dans_un_bloc_de_code_html_reste_du_code():
    t = ("```html\n<p>Logo</p>\n<svg width=\"10\" height=\"10\"><circle r=\"4\"/></svg>\n```\n\n"
         "```svg Cercle\n<svg viewBox=\"0 0 10 10\"><circle cx=\"5\" cy=\"5\" r=\"4\"/></svg>\n```\n")
    rendu = main.rendu_markdown(t)
    assert rendu.count('<figure class="schema">') == 1 and "&lt;svg width" in re.sub(r"</?span[^>]*>", "", rendu)
    assert schemas.nettoyer(t)[1:] == (1, 0) and "```html" in schemas.nettoyer(t)[0]
    assert "```html" in schemas.sans_schemas(t) and "Cercle" not in schemas.sans_schemas(t)


# --- Export Anki : formules ------------------------------------------------------------------

def test_anki_formules_pour_mathjax():
    assert anki._texte("Raison : $q = \\frac{a}{b}$ & <b>\nfin") == \
        "Raison : \\(q = \\frac{a}{b}\\) &amp; &lt;b&gt;<br>fin"
    assert anki._texte("$$a<b$$") == "\\[a&lt;b\\]"
    assert anki._texte("Prix : 5 $ et 10 $") == "Prix : 5 $ et 10 $"


# --- Chat : verdict du brouillon -------------------------------------------------------------

@pytest.mark.parametrize("reponse", [
    "Réponse.\n\nBROUILLON: juste\n\n## Sources web\n- [W1] T — https://a.fr",
    "Réponse.\n\n**BROUILLON : juste**",
    "Réponse.\n\n## Sources web\n- [W1] T — https://a.fr\n\nBROUILLON: juste",
])
def test_verdict_du_brouillon_ou_qu_il_soit(monkeypatch, reponse):
    monkeypatch.setattr(question, "demander", lambda tache, prompt, cwd, lire, **k: (lire(reponse), "sonnet"))
    contenu, _, _, _, verdict = question.repondre_ia("q", [], [], brouillon={"reponse": "b", "demande": ""})
    assert verdict is True and contenu == "Réponse." and "BROUILLON" not in contenu


# --- Réviser en une phrase : dates ------------------------------------------------------------

CHOIX = [{"niveau": "BTS2", "matiere": "Réseaux", "n": 3}, {"niveau": "BTS1", "matiere": "Mathématiques", "n": 3}]
MARDI = dt.date(2026, 12, 1)


@pytest.mark.parametrize("texte, date", [
    ("fiche de réseaux sur le chapitre 3.2 pour jeudi", dt.date(2026, 12, 3)),
    ("fiche réseaux sur le sous-réseau 192.168.1.10/24", None),
    ("quiz maths sur la partie 1.4", None),
    ("quiz maths le 20/12", dt.date(2026, 12, 20)),
    ("quiz maths le 05.01.2027", dt.date(2027, 1, 5)),
    ("fiche réseaux pour le 3/12/26.", dt.date(2026, 12, 3)),
])
def test_dates_de_la_phrase(texte, date):
    assert demande.comprendre(texte, CHOIX, aujourdhui=MARDI)["date"] == date


# --- Worker : une révision qui plante ne repart pas à l'infini sur Opus ----------------------------

def test_revision_qui_plante_passe_en_erreur_au_bout_de_3_essais(monkeypatch):
    from claunote import modeles
    modeles._indisponibles.clear()
    essais, faits = {"n": 0}, []
    monkeypatch.setattr(worker.db, "campagnes_en_attente", lambda: [])
    monkeypatch.setattr(worker.db, "revisions_en_attente", lambda: [
        {"id": 5, "genre": "quiz", "sujet": "VLAN"}, {"id": 6, "genre": "fiche", "sujet": "OSPF"}])

    def traiter(kd, rev):
        if rev["id"] == 5:
            raise AttributeError("'str' object has no attribute 'get'")
        faits.append(rev["id"])
    monkeypatch.setattr(worker, "traiter_revision", traiter)
    monkeypatch.setattr(worker.db, "compter_essai", lambda table, i: essais.__setitem__("n", essais["n"] + 1) or essais["n"])
    monkeypatch.setattr(worker.db, "maj_revision", lambda i, statut, **k: faits.append((i, statut)))
    worker.revisions_en_attente(None)
    assert faits == [6]                      # la suivante est faite quand même
    worker.revisions_en_attente(None)
    worker.revisions_en_attente(None)
    assert (5, "erreur") in faits and faits.count(6) == 3


def test_revision_limite_ou_panne_remontee_sans_compter(monkeypatch):
    from claunote import modeles
    modeles._indisponibles.clear()
    monkeypatch.setattr(worker.db, "campagnes_en_attente", lambda: [])
    monkeypatch.setattr(worker.db, "revisions_en_attente", lambda: [{"id": 5, "genre": "quiz", "sujet": "VLAN"}])
    monkeypatch.setattr(worker, "traiter_revision", lambda kd, rev: (_ for _ in ()).throw(agent.ClaudeIndisponible("x")))
    monkeypatch.setattr(worker.db, "compter_essai", lambda *a: pytest.fail("pas un plantage de la révision"))
    with pytest.raises(agent.ClaudeIndisponible):
        worker.revisions_en_attente(None)


def test_controle_hors_sujet_ecart_en_une_chaine():
    from claunote import coherence
    lu = coherence.lire_controle('{"dans_le_sujet": false, "ecarts": "partie 3 : parle de OSPF"}')
    assert lu == {"ok": False, "ecarts": ["partie 3 : parle de OSPF"]}
