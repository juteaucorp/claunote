"""Prise de notes : à chaque compte ses notes, rangées par matière, rattachées à un cours, ou libres.

    Nouvelle note ──► /notes/nouvelle (?matiere=BTS2|Réseaux, ?doc=12, ?pronote=… depuis l'Agenda)
         │               éditeur Markdown, enregistré tout seul pendant la frappe (POST /notes/<id>)
         │               ▦ Tableau : grille de cases (créer, ou modifier celui sous le curseur)
         │               collage Word / Google Docs et import .docx → Markdown (collage.py)
         │               ↶ ↷ Annuler / Rétablir, titres, listes (puces, numéros, cases), citation, lien,
         │               Tab dans une liste, Ctrl+B/I/K ; aperçu où les cases se cochent (cocher())
         ▼
    table notes (une par ligne, compte_id + row-level security, comme les cours)
         ├──► /notes : épinglées, puis par matière (repliée au-delà de 6) ; tri gardé ; recherche ; archivées à part
         ├──► note : dupliquer, PDF (pdf.note_pdf), texte .md
         ├──► page du cours : ses notes liées, les publiques des autres, ses notes de la matière à lier
         ├──► /notes : le cours lié de chaque note ; la note : « Ouvrir le cours »
         ├──► Recherche du site : « Dans tes notes »
         ├──► chat « Une question » : les notes qui en parlent, repères [D…] vers la note
         ├──► toute révision (fiche, quiz, flashcards, épreuve, plan, campagne, « en une phrase », modification) :
         │      lues comme des cours, repères [Dn] vers la note (worker.notes_de_revision, db.notes_pour_revision)
         └──► 🔒 privée par défaut / 🌐 publique : lue par les autres comptes sur « Partagés »

Droit « notes » (comptes.DROITS). Deux appareils sur la même note : chaque envoi porte la version lue
(`base`) ; si la note a changé entre-temps, rien n'est écrasé, l'éditeur propose de garder la sienne.
"""
import datetime as dt
import re
import unicodedata
from zoneinfo import ZoneInfo

from claunote import rendus

PARIS = ZoneInfo("Europe/Paris")
TITRE_MAX = 160
CONTENU_MAX = 1_000_000           # ~1 Mo de texte : une note, pas un livre (garde-fou contre un envoi absurde)
SANS_TITRE = "Note sans titre"
NB_POUR_QUESTION = 3              # notes ajoutées aux passages du chat « Une question »
TEXTE_POUR_QUESTION = 3000


def matiere_choisie(valeur: str | None) -> tuple[str | None, str | None]:
    """« BTS2|Réseaux » → ("BTS2", "Réseaux") ; vide → (None, None) : note libre."""
    niveau, _, matiere = (valeur or "").partition("|")
    niveau, matiere = niveau.strip()[:40] or None, matiere.strip()[:120] or None
    return (niveau, matiere) if matiere else (None, None)


def titre_auto(titre: str | None, contenu: str | None) -> str:
    """Le titre écrit, sinon la première ligne du texte (sans # ni puce), sinon « Note sans titre »."""
    t = (titre or "").strip()
    if t:
        return t[:TITRE_MAX]
    for ligne in (contenu or "").splitlines():
        ligne = re.sub(r"^\s*(#{1,6}|[-*+] \[[ xX]\]|[-*+>]|\d+[.)])\s*", "", ligne).strip(" *_`")
        if ligne:
            return ligne[:80]
    return SANS_TITRE


def titre_affiche(note: dict) -> str:
    return titre_auto(note.get("titre"), note.get("contenu") or note.get("debut"))


@rendus.garde(4 * 1024 * 1024)
def extrait(texte: str | None, n: int = 160) -> str:
    """Début du texte sur une ligne, sans la mise en forme Markdown (tableaux, liens, code, formules gardées)."""
    t = re.sub(r"```.*?(```|$)", " ", texte or "", flags=re.S)
    # Aucune suite de blancs plus longue qu'un caractère : les expressions ci-dessous les relisaient au cube (une note de
    # 600 lignes vides prenait 3 s par carte, 3 000 dans le chat : des minutes, site figé)
    t = re.sub(r"\s+", lambda m: "\n" if "\n" in m.group(0) else " ", t)
    t = re.sub(r"(?m)^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$", " ", t)   # ligne | --- | --- | d'un tableau
    t = re.sub(r"(?m)^\s*([-*_]\s*){3,}$", " ", t)                                   # séparateur ---
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)                                     # image
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                                  # [texte](lien) → texte
    t = re.sub(r"<br\s*/?>", " ", t, flags=re.I)
    t = re.sub(r"(^|\n)\s*(#{1,6}|[-*+>]|\d+[.)])\s+", " ", t)
    t = re.sub(r"\[[ xX]\]\s*", "", t)
    t = re.sub(r"\s*(?<!\\)\|\s*", " · ", t).replace("\\|", "|")                    # cases d'un tableau
    formules = []
    t = re.sub(r"\$[^$\n]+\$", lambda m: formules.append(m.group(0)) or f"\x00{len(formules) - 1}\x00", t)
    t = re.sub(r"[*_`]+|~~", "", t)
    t = re.sub(r"\x00(\d+)\x00", lambda m: formules[int(m.group(1))], t)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"(^|\s)·(\s·)+", r"\1·", t).strip(" ·")
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def extrait_carte(note: dict, n: int = 140) -> str:
    """Extrait d'une carte de la liste : sans répéter le titre quand celui-ci vient de la première ligne."""
    texte = note.get("debut") or note.get("contenu") or ""
    if not (note.get("titre") or "").strip():
        lignes = texte.lstrip().split("\n", 1)
        texte = lignes[1] if len(lignes) > 1 else ""
    e = extrait(texte, n)
    return "" if e == titre_affiche(note) else e


def _sans_accents(texte: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texte) if unicodedata.category(c) != "Mn")


def requete_prefixe(q: str) -> str | None:
    """Recherche pendant la frappe : « vla rout » → « vla:* & rout:* » (to_tsquery). None : rien à chercher."""
    mots = re.findall(r"[\w]+", q or "", flags=re.U)[:8]
    mots = [m for m in mots if len(m) >= 2 or m.isdigit()]
    return " & ".join(f"{m}:*" for m in mots) or None


CASE = re.compile("<li>(\\s*<p>)?\\s*\\[([ xX])\\]([\ufdd0-\ufdd9]*)\\s*")
RANG = re.compile("[\ufdd0-\ufdd9]+")   # rang d'une case, un caractère invisible (jamais dans un texte) par chiffre
# « > - [ ] » (case dans une citation) compte aussi : l'aperçu en fait une case, son rang doit être le même ici.
# Mêmes lignes et mêmes chiffres que cocherTexte (note.html) : en JavaScript, \d est 0-9 et ^ s'arrête aussi à U+2028
CASE_SOURCE = re.compile(r"^[ \t]*(?:>[ \t]*)*(?:[-*+]|[0-9]+[.)])[ \t]+\[([ xX])\]", re.M)


def marquer_cases(contenu: str | None) -> str:
    """Avant le rendu : chaque « [ ] » du texte porte son rang (celui de cocher()). Les lignes que Markdown n'affiche
    pas en case (« 1) [ ] », bloc ~~~, code indenté) comptent dans les deux : la case touchée est toujours la bonne."""
    morceaux, rang = re.split(r"(```.*?(?:```|$))", contenu or "", flags=re.S), iter(range(1_000_000))

    def marque(m):
        n = next(rang)
        if m.string[m.end():m.end() + 1] in ("(", "["):   # « - [x](lien) » : un lien, pas une case
            return m.group(0)
        return m.group(0) + "".join(chr(0xFDD0 + int(c)) for c in str(n))
    for i in range(0, len(morceaux), 2):
        morceaux[i] = CASE_SOURCE.sub(marque, morceaux[i])
    return "".join(morceaux)


def cases_a_cocher(rendu: str, cochables: bool = False) -> str:
    """« - [ ] » / « - [x] » du Markdown en vraies cases. `cochables` (sa note, dans l'éditeur, passée par
    marquer_cases) : chaque case porte son rang (data-case), et un appui la coche dans le texte (note.html, cocher())."""
    def case(m):
        rang = "".join(str(ord(c) - 0xFDD0) for c in m.group(3))
        attributs = f' data-case="{rang}"' if cochables and rang else " disabled"
        return (f'<li class="tache">{m.group(1) or ""}<input type="checkbox"{attributs}' + (' checked' if m.group(2) != " " else "")
                + ' aria-label="Fait"> ')
    return RANG.sub("", CASE.sub(case, rendu))


def cocher(contenu: str, rang: int, fait: bool) -> str:
    """Coche (ou décoche) la case n° `rang` du texte, hors blocs de code ; texte inchangé si elle n'existe pas."""
    morceaux = re.split(r"(```.*?(?:```|$))", contenu, flags=re.S)
    vus = 0
    for i, m in enumerate(morceaux):
        if i % 2:
            continue
        for c in CASE_SOURCE.finditer(m):
            if vus == rang:
                morceaux[i] = m[:c.start(1)] + ("x" if fait else " ") + m[c.end(1):]
                return "".join(morceaux)
            vus += 1
    return contenu


def cases_en_symboles(contenu: str) -> str:
    """Pour le PDF : « - [ ] » / « - [x] » en ☐ / ☑ (hors blocs de code), sinon le PDF montrait « [ ] » brut."""
    morceaux = re.split(r"(```.*?(?:```|$))", contenu or "", flags=re.S)
    for i in range(0, len(morceaux), 2):
        morceaux[i] = CASE_SOURCE.sub(lambda m: m.group(0)[:m.start(1) - m.start(0) - 1]
                                      + ("☐" if m.group(1) == " " else "☑"), morceaux[i])
    return "".join(morceaux)


def nom_fichier(note: dict) -> str:
    """Nom du .md téléchargé : titre lisible, sans caractère interdit."""
    base = re.sub(r"[^\w\- ]+", "", _sans_accents(titre_affiche(note)), flags=re.U).strip()[:60] or "note"
    return f"{base}.md"


def markdown_complet(note: dict) -> str:
    """La note telle qu'on la télécharge : titre, matière et date, puis le texte."""
    entete = [f"# {titre_affiche(note)}"]
    infos = [x for x in (note.get("matiere"), note.get("niveau")) if x]
    quand = note.get("maj_le")
    if isinstance(quand, dt.datetime):
        infos.append(f"modifiée le {quand.astimezone(PARIS):%d/%m/%Y}")
    if infos:
        entete.append("_" + " · ".join(infos) + "_")
    return "\n\n".join(entete) + "\n\n" + (note.get("contenu") or "").strip() + "\n"


def piece_jointe(note: dict) -> tuple[str, bytes]:
    """Une note cochée pour une fiche, un quiz…: jointe comme un fichier texte (contexte donné par l'élève)."""
    nom = f"Ma note - {nom_fichier(note)}"[:120]
    return nom, markdown_complet(note).encode()


def comme_passage(note: dict, compte_id: int | None = None) -> dict:
    """Une note au format des passages du chat (question.py). Son identifiant est négatif : le repère [D…]
    mène à /notes/<id> et non à un cours (main.avec_sources). Celle d'un autre compte (publique) porte son auteur."""
    texte = (note.get("contenu") or "").strip()[:TEXTE_POUR_QUESTION]
    autre = compte_id is not None and note.get("compte_id") not in (None, compte_id)
    titre = (f"Note de {note.get('auteur') or 'un autre élève'} : " if autre else "Ta note : ") + titre_affiche(note)
    return {"document_id": -int(note["id"]), "titre": titre, "nom": titre_affiche(note),
            "niveau": note.get("niveau"), "matiere": note.get("matiere"), "type": "note personnelle",
            "statut": "note", "compte_id": note.get("compte_id"), "texte": texte or titre_affiche(note), "extrait": extrait(texte, 300)}


def comme_source(note: dict, compte_id: int | None = None) -> dict:
    """Une note au format des cours lus par une révision (revision.blocs_cours) : repère [Dn] comme un cours,
    identifiant négatif pour que le lien mène à la note (main.avec_sources). La note publique d'un autre
    compte porte le nom de son auteur."""
    autre = compte_id is not None and note.get("compte_id") not in (None, compte_id)
    titre = (f"Note de {note.get('auteur') or 'un autre élève'} : " if autre else "Ta note : ") + titre_affiche(note)
    return {"id": -int(note["id"]), "note_id": int(note["id"]), "titre": titre, "nom": titre,
            "niveau": note.get("niveau"), "matiere": note.get("matiere"),
            "type": "note publique d'un autre élève" if autre else "note personnelle",
            "transcription": (note.get("contenu") or "").strip(), "statut": "note", "compte_id": note.get("compte_id")}


def sujet_precis(sujet: str | None, matieres: list[str]) -> str | None:
    """Le sujet d'une révision sans le nom de la matière ; None si elle couvre la matière entière
    (« Réseaux », « Réseaux (BTS1, BTS2) ») : toutes les notes de la matière sont alors lues."""
    s = (sujet or "").strip()
    for m in sorted((m for m in matieres if m), key=len, reverse=True):
        if s.casefold() == m.casefold() or re.fullmatch(rf"{re.escape(m)}\s*\([^)]*\)", s, flags=re.I):
            return None
        if s.casefold().startswith(f"{m.casefold()} : "):
            s = s[len(m) + 3:].strip()
            break
    return s or None


# ── Historique des versions (db.versions_note) ─────────────────────────────────────────────────────────────────

RAISONS_VERSION = {"seance": "Fin d'une séance d'écriture", "point": "Pendant une longue séance",
                   "gros_changement": "Avant un gros changement", "avant_retour": "Avant un retour en arrière"}
MOT = re.compile(r"\w+", re.U)


def _mots(texte: str) -> list[str]:
    return MOT.findall(texte or "")


def ecart_mots(avant: str, apres: str) -> tuple[int, int]:
    """(mots ajoutés, mots retirés) pour passer de `avant` à `apres`. Par lignes d'abord, puis mot à mot dans
    les seules lignes changées : rapide même sur une longue note avec beaucoup de versions."""
    import difflib
    a, b = (avant or "").splitlines(), (apres or "").splitlines()
    plus = moins = 0
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        ma, mb = _mots("\n".join(a[a1:a2])), _mots("\n".join(b[b1:b2]))
        for op2, x1, x2, y1, y2 in difflib.SequenceMatcher(None, ma, mb, autojunk=False).get_opcodes():
            if op2 in ("replace", "delete"):
                moins += x2 - x1
            if op2 in ("replace", "insert"):
                plus += y2 - y1
    return plus, moins


def avec_ecarts(versions: list[dict], actuelle: dict) -> list[dict]:
    """La liste de l'historique (plus récente d'abord) : chaque version avec ce qu'elle a changé par rapport à la
    précédente (mots ajoutés/retirés, titre changé), la note actuelle en tête."""
    lignes = [{"actuelle": True, "id": None, "titre": actuelle["titre"], "contenu": actuelle["contenu"],
               "le": actuelle["maj_le"], "raison": None}] + [dict(v) for v in versions]
    for i, v in enumerate(lignes):
        avant = lignes[i + 1] if i + 1 < len(lignes) else None
        if avant is None:
            v["plus"], v["moins"], v["titre_change"], v["premiere"] = len(_mots(v["contenu"])), 0, False, True
        else:
            v["plus"], v["moins"] = ecart_mots(avant["contenu"], v["contenu"])
            v["titre_change"], v["premiere"] = (avant["titre"] or "") != (v["titre"] or ""), False
        v["nb_mots"] = len(_mots(v["contenu"]))
        v["libelle_raison"] = RAISONS_VERSION.get(v["raison"] or "", "")
    return lignes


def differences(avant: str, apres: str, contexte: int = 2) -> list[dict]:
    """Les changements ligne à ligne de `avant` à `apres`, pour l'affichage : blocs {genre: 'pareil'|'retire'|
    'ajoute'|'coupe', lignes}, avec quelques lignes de contexte autour et le reste replié."""
    import difflib
    a, b = (avant or "").splitlines(), (apres or "").splitlines()
    blocs: list[dict] = []

    def ajouter(genre, lignes):
        if not lignes:
            return
        if blocs and blocs[-1]["genre"] == genre:
            blocs[-1]["lignes"] += lignes
        else:
            blocs.append({"genre": genre, "lignes": list(lignes)})

    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    for k, (op, a1, a2, b1, b2) in enumerate(ops):
        if op == "equal":
            pareil = a[a1:a2]
            debut, fin = k == 0, k == len(ops) - 1
            garde_haut = 0 if debut else contexte
            garde_bas = 0 if fin else contexte
            if len(pareil) > garde_haut + garde_bas + 1:
                ajouter("pareil", pareil[:garde_haut])
                blocs.append({"genre": "coupe", "lignes": [], "n": len(pareil) - garde_haut - garde_bas})
                ajouter("pareil", pareil[len(pareil) - garde_bas:] if garde_bas else [])
            else:
                ajouter("pareil", pareil)
        else:
            ajouter("retire", a[a1:a2])
            ajouter("ajoute", b[b1:b2])
    return blocs
