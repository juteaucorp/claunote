"""Export complet des données d'un compte : un zip en formats ouverts, pour ne jamais être captif de Claunote.

    Mon compte → « Télécharger toutes mes données » (mot de passe retapé ; cadenas pour un admin)
        │
        ├── collecter(compte)   ── base : SES lignes seulement (compte_id = lui, ni « Tout voir » ni partagés)
        └── flux_zip(...)       ── zip envoyé au fil de l'eau (pas de fichier sur la VM, pas d'attente de 100 s)
              claunote-<identifiant>-<date>/
                LISEZMOI.md            ce qu'il y a et comment l'ouvrir
                compte.json            identifiant, droits, dates (jamais le mot de passe)
                cours/<niveau>/<matière>/<id>-<titre>.md     transcription + résumé + mots-clés
                cours/…/originaux/<id>-<nom>                 scans et PDF d'origine (case à cocher)
                notes/<niveau>/<matière>/<id>-<titre>.md
                revisions/<genre>/<id>-<sujet>.md|.json      fiches, plans, épreuves (Markdown) ; quiz, oraux (JSON)
                revisions/pieces/<id>-<nom>                  pièces jointes des révisions et campagnes
                flashcards/flashcards.csv + flashcards.apkg  (Anki / AnkiDroid)
                campagnes/<id>-<titre>.md + .json
                questions/<id>-<titre>.md                    conversations « Une question »
                pronote/notes.csv
                actualites/abonnements.opml + favoris.md     (n'importe quel lecteur RSS)
                donnees.json           tout le reste, brut

Rien de ce qu'un autre compte a rendu public n'y est : ce sont ses données à lui, pas à toi.
"""
import csv
import datetime as dt
import decimal
import io
import json
import re
import zipfile
from collections import defaultdict
from pathlib import PurePosixPath
from xml.sax.saxutils import escape, quoteattr

import psycopg
from psycopg import sql

from claunote import anki, db, notes as notes_mod, rangement

# Colonnes jamais exportées : techniques (index de recherche, vecteurs) ou secrètes
EXCLUES = {"recherche", "embedding", "hash", "etag", "modifie", "generation", "tout_voir", "presence"}
COMPTE_CHAMPS = ("id", "identifiant", "nom", "role", "droits", "cree_le", "connecte_le", "expire_le",
                 "conditions_version", "conditions_le")
# Tables avec une colonne compte_id, exportées brutes dans donnees.json (en plus des fichiers lisibles)
TABLES = ("documents", "notes", "revisions", "cartes", "revues_cartes", "reponses_quiz", "campagnes", "conversations", "messages",
          "pronote_notes", "pronote_periodes", "pronote_evenements", "formations", "matieres_publiques", "sujets", "flux",
          "souvenirs", "notes_versions", "supprimes", "pronote_documents", "matieres_regles", "matieres_distinctes", "sensibles")
# Tables d'un compte laissées de côté, et pourquoi. Une nouvelle table va dans l'une des deux listes (test_export.py).
HORS_EXPORT = {
    "duels": "ajoutés à part (deux joueurs, pas de compte_id)", "articles": "les favoris seulement, ajoutés à part",
    "pieces_jointes": "ajoutées à part, avec leurs fichiers",
    "passages": "morceaux des cours, pour la recherche", "sens_articles": "vecteurs, pour la recherche",
    "depots": "file de travail", "decoupages": "file de travail", "import_fichiers": "file de travail",
    "import_lots": "file de travail", "notifications": "file d'envoi", "appels_ia": "mesure technique du forfait",
    "erreurs": "pannes du site", "incidents_suivis": "pannes suivies", "invitations": "jetons",
    "abonnements_push": "adresses techniques des appareils", "cles_acces": "clés de connexion", "totp_admin": "secret 2FA",
}


def _propre(ligne: dict) -> dict:
    return {k: v for k, v in ligne.items() if k not in EXCLUES}


def _lignes(c, table: str, compte_id: int, ordre: str = "") -> list[dict]:
    # table et colonnes de tri : constantes de ce module, jamais une saisie (et passées en identifiants)
    rq = sql.SQL("SELECT * FROM {} WHERE compte_id = %s").format(sql.Identifier(table))
    if ordre:
        rq += sql.SQL(" ORDER BY ") + sql.SQL(", ").join(sql.Identifier(o.strip()) for o in ordre.split(","))
    return [_propre(r) for r in c.execute(rq, (compte_id,)).fetchall()]


def collecter(compte_id: int) -> dict:
    """Toutes les données du compte. Double garde : la base ne montre que ses lignes (row-level security, sans
    « Tout voir » ni partagés) ET chaque requête filtre sur compte_id."""
    compte_id = int(compte_id)
    with db.sans_compte():   # la table comptes n'est pas lisible par le rôle d'un compte
        k = db.compte(compte_id) or {}
    d = {"compte": {ch: k.get(ch) for ch in COMPTE_CHAMPS}}
    with db.pour_compte(compte_id, tout_voir=False), db.connect() as c:
        ordres = {"documents": "id", "notes": "id", "revisions": "id", "cartes": "revision_id, id",
                  "revues_cartes": "id", "reponses_quiz": "id", "campagnes": "id", "conversations": "id", "messages": "conversation_id, id",
                  "pronote_notes": "le", "pronote_periodes": "ordre", "pronote_evenements": "", "formations": "niveau",
                  "matieres_publiques": "niveau, matiere", "sujets": "id", "flux": "id",
                  "souvenirs": "id", "notes_versions": "note_id, id", "supprimes": "id", "pronote_documents": "le",
                  "matieres_regles": "niveau, source", "matieres_distinctes": "niveau, a, b", "sensibles": "id"}
        for t in TABLES:
            try:
                d[t] = _lignes(c, t, compte_id, ordres[t])
            except psycopg.errors.UndefinedTable:   # table absente d'une vieille installation : le reste part
                d[t] = []
        d["articles_favoris"] = [_propre(r) for r in c.execute(
            "SELECT id, flux_id, lien, titre, coalesce(titre_ia, '') AS titre_ia, extrait, publie_le FROM articles "
            "WHERE compte_id = %s AND favori ORDER BY publie_le DESC", (compte_id,)).fetchall()]
        d["pieces_jointes"] = [dict(r) for r in c.execute(
            "SELECT * FROM pieces_jointes WHERE compte_id = %s ORDER BY id", (compte_id,)).fetchall()]
    for s in d["supprimes"]:   # l'élément supprimé et ce qui partait avec lui : mêmes colonnes retirées qu'ailleurs
        s["lignes"] = [{**x, "ligne": _propre(x.get("ligne") or {})} for x in s["lignes"]]
    d["duels"] = [_propre(r) for r in db.duels_du_compte(compte_id, limite=None)]
    d["profil"] = _profil(compte_id)
    return d


def _profil(compte_id: int) -> dict:
    try:
        from claunote import profil
        return profil.lire(compte_id)
    except Exception:
        return {}


# --- Mise en fichiers -------------------------------------------------------------------------------------

def _json_defaut(v):
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (bytes, memoryview)):
        return f"<{len(bytes(v))} octets : voir le fichier exporté>"
    if isinstance(v, (set, frozenset)):
        return sorted(v)
    return str(v)


def en_json(v) -> bytes:
    return json.dumps(v, ensure_ascii=False, indent=2, default=_json_defaut).encode()


def _seg(texte, defaut: str = "sans-nom") -> str:
    """Un nom de dossier ou de fichier lisible et sûr (ni « .. », ni « / », ni caractère interdit sous Windows)."""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(texte or "")).strip(" .")
    s = re.sub(r"\s+", " ", s)[:60].strip(" .")
    return s or defaut


def _nom(i, titre, ext: str) -> str:
    return f"{i}-{rangement.slug(str(titre or '')) or 'sans-titre'}{ext}"


def _date(v) -> str:
    if isinstance(v, dt.datetime):
        return v.strftime("%d/%m/%Y")
    if isinstance(v, dt.date):
        return v.strftime("%d/%m/%Y")
    return str(v or "")


def cours_md(doc: dict) -> str:
    titre = doc.get("titre") or doc.get("nom") or "Cours"
    infos = [x for x in (doc.get("matiere"), doc.get("niveau"), doc.get("type"), doc.get("chapitre")) if x]
    if doc.get("date_doc"):
        infos.append(_date(doc["date_doc"]))
    lignes = [f"# {titre}", ""]
    if infos:
        lignes += ["_" + " · ".join(str(x) for x in infos) + "_", ""]
    lignes += [f"Fichier d'origine : `{doc.get('nom') or ''}`" + (" (public)" if doc.get("public") else ""), ""]
    if doc.get("tags"):
        lignes += ["Tags : " + ", ".join(doc["tags"]), ""]
    if doc.get("mots_cles"):
        lignes += ["Mots-clés : " + ", ".join(doc["mots_cles"]), ""]
    if doc.get("resume"):
        lignes += ["## Résumé", "", doc["resume"].strip(), ""]
    lignes += ["## Transcription", "", (doc.get("transcription") or "_(pas encore lue)_").strip(), ""]
    return "\n".join(lignes)


def revision_fichier(r: dict) -> tuple[str, bytes]:
    """Markdown tel quel (fiche, plan, épreuve) ; JSON s'il en est (quiz, oral, copie)."""
    contenu = r.get("contenu") or ""
    brut = contenu.strip()
    if brut[:1] in "{[":
        try:
            donnees = json.loads(brut)
        except ValueError:
            donnees = None
        if donnees is not None:
            return ".json", en_json({"sujet": r.get("sujet"), "genre": r.get("genre"), "matiere": r.get("matiere"),
                                     "niveau": r.get("niveau"), "cree_le": r.get("cree_le"), "contenu": donnees,
                                     "oral": r.get("oral"), "score": r.get("score")})
    entete = f"# {r.get('sujet') or 'Révision'}\n\n_" + " · ".join(
        str(x) for x in (r.get("genre"), r.get("matiere"), r.get("niveau"), _date(r.get("cree_le"))) if x) + "_\n\n"
    if contenu.lstrip().startswith("# "):
        entete = ""
    return ".md", (entete + contenu.strip() + "\n").encode()


def campagne_md(k: dict) -> str:
    lignes = [f"# {k.get('titre') or 'Campagne'}", "", f"_Du {_date(k.get('debut'))} au {_date(k.get('fin'))}_", ""]
    if k.get("consigne"):
        lignes += [k["consigne"].strip(), ""]
    for e in k.get("epreuves") or []:
        if isinstance(e, dict):
            lignes.append(f"- Épreuve : {e.get('matiere', '')} le {e.get('date', '')} {e.get('heure', '')}".rstrip())
    faits = set(k.get("faits") or [])
    for jour in ((k.get("programme") or {}).get("jours") or []) if isinstance(k.get("programme"), dict) else []:
        lignes += ["", f"## {jour.get('date', '')} {jour.get('titre', '')}".rstrip(), ""]
        for n, t in enumerate(jour.get("taches") or []):
            texte = t if isinstance(t, str) else (t.get("titre") or t.get("texte") or t.get("sujet") or json.dumps(
                t, ensure_ascii=False, default=_json_defaut)) if isinstance(t, dict) else str(t)
            coche = "x" if f"{jour.get('date', '')}:{n}" in faits else " "
            lignes.append(f"- [{coche}] {texte}")
    return "\n".join(lignes) + "\n"


def conversation_md(conv: dict, messages: list[dict]) -> str:
    lignes = [f"# {conv.get('titre') or 'Question'}", "", f"_{_date(conv.get('cree_le'))}_", ""]
    for m in messages:
        qui = {"eleve": "Toi", "ia": "Claunote", "local": "Claunote (sur la machine)"}.get(m.get("role"), m.get("role"))
        lignes += [f"## {qui}", "", (m.get("contenu") or "").strip(), ""]
        if m.get("passage"):   # « Explique-moi ça » : le passage du cours
            lignes += [f"> {l}".rstrip() for l in str(m["passage"].get("texte") or "").splitlines()] + [""]
    return "\n".join(lignes)


def cartes_csv(cartes: list[dict], sujets: dict) -> bytes:
    sortie = io.StringIO()
    w = csv.writer(sortie, delimiter=";")
    w.writerow(["paquet", "recto", "verso", "source", "prochaine", "origine"])
    for k in cartes:
        w.writerow([sujets.get(k.get("revision_id"), ""), k.get("recto", ""), k.get("verso", ""), k.get("source", ""),
                    k.get("prochaine") or "", k.get("origine", "")])
    return ("﻿" + sortie.getvalue()).encode()   # BOM : accents lus correctement par Excel


def notes_pronote_csv(lignes: list[dict]) -> bytes:
    sortie = io.StringIO()
    w = csv.writer(sortie, delimiter=";")
    w.writerow(["matiere", "date", "note", "sur", "moyenne_classe", "coefficient", "periode", "commentaire"])
    for n in lignes:
        w.writerow([n.get("matiere", ""), _date(n.get("le")), _brut(n.get("valeur")), _brut(n.get("sur")),
                    _brut(n.get("moyenne_classe")), n.get("coefficient") or "", n.get("periode") or "",
                    n.get("commentaire") or ""])
    return ("﻿" + sortie.getvalue()).encode()


def _brut(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def opml(flux: list[dict], sujets: list[dict]) -> bytes:
    noms = {s["id"]: s.get("nom", "") for s in sujets}
    par_cat = defaultdict(list)
    for f in flux:
        cat = f.get("categorie") or (f"Sujet : {noms.get(f.get('sujet_id'), '')}" if f.get("sujet_id") else "")
        par_cat[cat].append(f)
    lignes = ['<?xml version="1.0" encoding="UTF-8"?>', '<opml version="2.0">',
              "<head><title>Abonnements Claunote</title></head>", "<body>"]
    for cat in sorted(par_cat):
        if cat:
            lignes.append(f"<outline text={quoteattr(cat)}>")
        for f in par_cat[cat]:
            titre = f.get("titre") or f.get("site") or f.get("url")
            lignes.append(f'  <outline type="rss" text={quoteattr(titre)} xmlUrl={quoteattr(f.get("url", ""))}'
                          + (f" htmlUrl={quoteattr(f['site'])}" if f.get("site") else "") + "/>")
        if cat:
            lignes.append("</outline>")
    lignes += ["</body>", "</opml>"]
    return "\n".join(lignes).encode()


def favoris_md(articles: list[dict]) -> bytes:
    lignes = ["# Articles en favori", ""]
    for a in articles:
        lignes.append(f"- [{escape(a.get('titre_ia') or a.get('titre') or a.get('lien'))}]({a.get('lien', '')})"
                      f" ({_date(a.get('publie_le'))})")
    return ("\n".join(lignes) + "\n").encode()


def lisezmoi(d: dict, originaux: bool, manquants: int = 0) -> bytes:
    k = d["compte"]
    n = {t: len(d.get(t) or []) for t in ("documents", "notes", "revisions", "cartes", "campagnes", "conversations")}
    texte = f"""# Tes données Claunote

Compte **@{k.get('identifiant')}**, exporté le {dt.datetime.now().strftime('%d/%m/%Y à %H:%M')}.

| Dossier | Contenu | S'ouvre avec |
|---|---|---|
| `cours/` | {n['documents']} cours : transcription, résumé, mots-clés{' + fichiers d’origine' if originaux else ''} | tout éditeur Markdown (Obsidian, Typora, VS Code) |
| `notes/` | {n['notes']} notes | Markdown |
| `revisions/` | {n['revisions']} fiches, quiz, plans, épreuves, oraux | Markdown / JSON |
| `flashcards/` | {n['cartes']} cartes : `flashcards.apkg` et `flashcards.csv` | Anki, AnkiDroid, Excel |
| `campagnes/` | {n['campagnes']} campagnes de révision | Markdown / JSON |
| `questions/` | {n['conversations']} conversations « Une question » | Markdown |
| `pronote/` | tes notes Pronote | Excel, LibreOffice |
| `actualites/` | tes sources (`abonnements.opml`) et favoris | n'importe quel lecteur RSS |
| `donnees.json` | tout, brut (dates, réglages, état des flashcards…) | n'importe quel programme |

Seules **tes** données sont là : ce que d'autres comptes ont rendu public reste à eux.
{'' if originaux else chr(10) + "Les fichiers d'origine (scans, PDF) ne sont pas inclus : coche la case sur la page Mon compte pour les avoir." + chr(10)}"""
    if manquants:
        texte += f"\n⚠️ {manquants} fichier(s) d'origine n'ont pas pu être relus (voir `manquants.txt`).\n"
    return texte.encode()


def entrees(d: dict) -> list[tuple[str, bytes]]:
    """Les fichiers texte du zip (sans les originaux), chemins relatifs."""
    sortie: list[tuple[str, bytes]] = [("compte.json", en_json({**d["compte"], "profil": d.get("profil") or {}}))]
    for doc in d["documents"]:
        dossier = f"cours/{_seg(doc.get('niveau'), 'sans-niveau')}/{_seg(doc.get('matiere'), 'sans-matiere')}"
        sortie.append((f"{dossier}/{_nom(doc['id'], doc.get('titre') or doc.get('nom'), '.md')}", cours_md(doc).encode()))
    for n in d["notes"]:
        dossier = f"notes/{_seg(n.get('niveau'), 'sans-niveau')}/{_seg(n.get('matiere'), 'libres')}"
        sortie.append((f"{dossier}/{_nom(n['id'], notes_mod.titre_affiche(n), '.md')}",
                       notes_mod.markdown_complet(n).encode()))
    for r in d["revisions"]:
        ext, contenu = revision_fichier(r)
        sortie.append((f"revisions/{_seg(r.get('genre'), 'autre')}/{_nom(r['id'], r.get('sujet'), ext)}", contenu))
    sujets = {r["id"]: r.get("sujet") or "" for r in d["revisions"]}
    if d["cartes"]:
        sortie.append(("flashcards/flashcards.csv", cartes_csv(d["cartes"], sujets)))
        apkg = _apkg(d)
        if apkg:
            sortie.append(("flashcards/flashcards.apkg", apkg))
    for k in d["campagnes"]:
        base = f"campagnes/{_nom(k['id'], k.get('titre'), '')}"
        sortie += [(base + ".md", campagne_md(k).encode()), (base + ".json", en_json(k))]
    par_conv = defaultdict(list)
    for m in d["messages"]:
        par_conv[m.get("conversation_id")].append(m)
    for conv in d["conversations"]:
        sortie.append((f"questions/{_nom(conv['id'], conv.get('titre'), '.md')}",
                       conversation_md(conv, par_conv.get(conv["id"], [])).encode()))
    if d["pronote_notes"]:
        sortie.append(("pronote/notes.csv", notes_pronote_csv(d["pronote_notes"])))
    if d["flux"]:
        sortie.append(("actualites/abonnements.opml", opml(d["flux"], d["sujets"])))
    if d["articles_favoris"]:
        sortie.append(("actualites/favoris.md", favoris_md(d["articles_favoris"])))
    brut = {t: v for t, v in d.items() if t != "pieces_jointes"}
    brut["pieces_jointes"] = [{k: v for k, v in p.items() if k != "contenu"} for p in d["pieces_jointes"]]
    sortie.append(("donnees.json", en_json(brut)))
    return sortie


def _apkg(d: dict) -> bytes | None:
    par_rev = defaultdict(list)
    for k in d["cartes"]:
        if k.get("origine", "carte") == "carte":
            par_rev[k["revision_id"]].append(k)
    revs = {r["id"]: r for r in d["revisions"]}
    titres = {doc["id"]: doc.get("titre") or doc.get("nom") or "" for doc in d["documents"]}
    paquets = []
    for rev_id, ks in par_rev.items():
        r = revs.get(rev_id) or {}
        sources = {rep: titres.get(i, "") for rep, i in (r.get("reperes") or {}).items()}
        paquets.append(anki.paquet(rev_id, r.get("sujet") or "Flashcards", ks, sources))
    try:
        return anki.exporter(paquets) if paquets else None
    except Exception:   # Anki indisponible : le CSV suffit
        return None


def originaux(d: dict) -> list[tuple[str, int, str]]:
    """(chemin dans le zip, id kDrive, nom) des fichiers d'origine des cours."""
    liste = []
    for doc in d["documents"]:
        dossier = f"cours/{_seg(doc.get('niveau'), 'sans-niveau')}/{_seg(doc.get('matiere'), 'sans-matiere')}/originaux"
        for kid, nom in ((doc.get("kdrive_id"), doc.get("nom")), (doc.get("variante_kdrive_id"), doc.get("variante_nom"))):
            if kid and nom:
                liste.append((f"{dossier}/{doc['id']}-{_seg(PurePosixPath(nom).name, 'fichier')}", int(kid), nom))
    return liste


def nom_dossier(d: dict, maintenant: dt.date | None = None) -> str:
    jour = (maintenant or dt.date.today()).isoformat()
    return f"claunote-{rangement.slug(d['compte'].get('identifiant') or 'compte') or 'compte'}-{jour}"


# --- Zip envoyé au fil de l'eau ---------------------------------------------------------------------------

class _Tampon(io.RawIOBase):
    """Sortie non « seekable » du zip : ce qui est écrit est envoyé au navigateur au fur et à mesure."""

    def __init__(self):
        self.morceaux: list[bytes] = []
        self.position = 0

    def writable(self):
        return True

    def write(self, b):
        b = bytes(b)
        self.morceaux.append(b)
        self.position += len(b)
        return len(b)

    def tell(self):
        return self.position

    def vider(self) -> bytes:
        sortie = b"".join(self.morceaux)
        self.morceaux.clear()
        return sortie


def flux_zip(d: dict, kd=None, avec_originaux: bool = False, lire_piece=None):
    """Générateur d'octets du zip. `kd` : stockage (kDrive ou VM) pour les originaux ; `lire_piece(p)` : octets
    d'une pièce jointe (dans la base ou sur kDrive). Un fichier illisible ne casse pas l'export : il est listé
    dans manquants.txt."""
    racine = nom_dossier(d)
    tampon = _Tampon()
    manquants: list[str] = []
    with zipfile.ZipFile(tampon, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for chemin, contenu in entrees(d):
            zf.writestr(f"{racine}/{chemin}", contenu)
            yield tampon.vider()
        for p in d["pieces_jointes"]:
            try:
                contenu = lire_piece(p) if lire_piece else (bytes(p["contenu"]) if p.get("contenu") is not None else None)
            except Exception as e:
                contenu, raison = None, str(e)[:120]
            else:
                raison = "introuvable"
            if contenu is None:
                manquants.append(f"pièce jointe {p.get('nom')} : {raison}")
                continue
            zf.writestr(zipfile.ZipInfo(f"{racine}/revisions/pieces/{p['id']}-{_seg(p.get('nom'), 'piece')}",
                                        date_time=dt.datetime.now().timetuple()[:6]), contenu,
                        compress_type=zipfile.ZIP_STORED)
            yield tampon.vider()
        if avec_originaux and kd is not None:
            import tempfile
            from pathlib import Path
            for chemin, kid, nom in originaux(d):
                with tempfile.TemporaryDirectory() as tmp:
                    try:
                        fichier = kd.download(kid, Path(tmp) / "f")
                        zf.write(fichier, f"{racine}/{chemin}", compress_type=zipfile.ZIP_STORED)
                    except Exception as e:
                        manquants.append(f"{nom} : {str(e)[:120]}")
                yield tampon.vider()
        if manquants:
            zf.writestr(f"{racine}/manquants.txt", "\n".join(manquants) + "\n")
        zf.writestr(f"{racine}/LISEZMOI.md", lisezmoi(d, avec_originaux, len(manquants)))
    yield tampon.vider()
