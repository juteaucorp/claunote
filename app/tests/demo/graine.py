"""Données fictives de la copie de démonstration : quatre comptes, des volumes proches d'une vraie installation.

    vider(URL) ──► schéma neuf (db.init) ──► semer() ──► admin · camille (tous les droits) · dominique (lecture seule)
                                                         · alix (compte désactivé, cours publics)

Rien ici ne vient d'une vraie installation. Tirages figés (GRAINE) : deux copies ont les mêmes données, donc deux
mesures se comparent. La base visée est EFFACÉE : son nom doit contenir « demo » ou « test ».
"""
import datetime as dt
import json
import random

from psycopg.types.json import Jsonb

from claunote import auth, comptes, db

GRAINE = 20261222
MOT_DE_PASSE = "papillon-orange-42"
MATIERES = ["Réseaux", "Systèmes", "Cybersécurité", "CEJM", "Mathématiques", "Anglais", "Culture générale"]
NIVEAUX = ["BTS2", "BTS1", "Terminale"]
MOTS = ("le réseau transporte des trames entre commutateurs selon une table et un masque chaque hôte reçoit une adresse "
        "du serveur puis la passerelle route le paquet vers un autre domaine de diffusion contrat clause preuve service "
        "sauvegarde chiffrement clé certificat annuaire stratégie groupe droit partage journal alerte supervision").split()
NOTIONS = ["VLAN", "OSPF", "Active Directory", "DHCP", "DNS", "RGPD", "Le contrat", "Pare-feu", "RAID", "VPN", "Suites",
           "Probabilités", "Sauvegarde 3-2-1", "Kerberos", "IPv6", "Virtualisation"]
VOLUMES = {"documents": 600, "revisions": 160, "notes": 220, "articles": 6000, "evenements": 60, "notes_pronote": 90}


def vider(url: str):
    """Repart d'un schéma vide. Refuse une base dont le nom n'annonce pas qu'elle est jetable."""
    nom = url.partition("?")[0].rpartition("/")[2]
    if "demo" not in nom and "test" not in nom:
        raise SystemExit(f"Base « {nom} » refusée : la démonstration efface tout, son nom doit contenir demo ou test.")
    db.fermer()
    db._pool = None
    with db.connect() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db._etat["le"] = 0
    db.init()


def _texte(h: random.Random, n: int) -> str:
    return " ".join(h.choice(MOTS) for _ in range(n)).capitalize() + "."


def _fiche(h: random.Random, notion: str) -> str:
    return (f"# {notion}\n\n## L'essentiel\n\n{_texte(h, 60)} [D1]\n\n| Terme | Rôle |\n| --- | --- |\n"
            + "".join(f"| {h.choice(NOTIONS)} | {_texte(h, 8)} |\n" for _ in range(5))
            + "\n```bash\nip addr show\nsystemctl status ssh\n```\n\n"
            + "\n".join(f"## Partie {i}\n\n{_texte(h, 90)}\n\n- {_texte(h, 9)}\n- {_texte(h, 9)}" for i in range(1, 6)))


def _quiz(h: random.Random, notion: str) -> str:
    return json.dumps([{"question": f"{notion} : {_texte(h, 7)}", "choix": [_texte(h, 4) for _ in range(4)],
                        "reponse": h.randrange(4), "explication": _texte(h, 14), "source": "D1"} for _ in range(10)],
                      ensure_ascii=False)


def _comptes() -> dict[str, int]:
    mdp = auth.hacher(MOT_DE_PASSE)
    tous = [d for d in comptes.DROITS if d != "claude_demande"]
    lecture = ["bibliotheque", "reviser", "notes"]
    ids = {"admin": 1}
    db.maj_compte(1, hash=mdp, mdp_defaut=False)
    for nom, droits in (("camille", tous), ("dominique", lecture), ("alix", tous)):
        ids[nom] = db.creer_compte(nom, mdp, "invite", droits, nom.capitalize())
    with db.connect() as c:
        c.execute("UPDATE comptes SET conditions_version = %s, conditions_le = now()", (comptes.CONDITIONS_VERSION,))
        c.execute("UPDATE comptes SET actif = false WHERE id = %s", (ids["alix"],))
    return ids


def semer(echelle: float = 1.0) -> dict[str, int]:
    """Remplit la base (déjà vidée) ; `echelle` réduit les volumes pour les tests. Renvoie {identifiant: id}."""
    h = random.Random(GRAINE)
    maintenant = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    n = {k: max(8, int(v * echelle)) for k, v in VOLUMES.items()}
    ids = _comptes()
    # Moitié des contenus à l'admin, le reste aux deux comptes qui en créent
    auteurs = [ids["admin"]] * 5 + [ids["camille"]] * 4 + [ids["alix"]]
    with db.connect() as c:
        docs: dict[int, list[int]] = {}
        for i in range(n["documents"]):
            qui, notion = auteurs[i % len(auteurs)], h.choice(NOTIONS)
            matiere, niveau = h.choice(MATIERES), h.choice(NIVEAUX)
            statut = "classe" if i % 25 else h.choice(["a_verifier", "erreur", "hors_cours"])
            doc = c.execute(
                """INSERT INTO documents (kdrive_id, nom, statut, titre, niveau, matiere, type, chapitre, date_doc, resume,
                                          transcription, confiance, erreur, cree_le, compte_id, public, tags)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0.9, %s, %s, %s, %s, %s) RETURNING id""",
                (1000 + i, f"scan-{i:04}.pdf", statut, f"{notion} : {_texte(h, 4)}", niveau, matiere,
                 h.choice(["Cours", "TP", "TD", "Devoir"]), notion, (maintenant - dt.timedelta(days=h.randrange(900))).date(),
                 _texte(h, 30), _texte(h, 500), "Lecture impossible" if statut == "erreur" else None,
                 maintenant - dt.timedelta(days=h.randrange(400)), qui, i % 6 == 0, [notion])).fetchone()["id"]
            docs.setdefault(qui, []).append(doc)
            with c.cursor() as cur:
                cur.executemany("INSERT INTO passages (document_id, rang, texte, compte_id) VALUES (%s, %s, %s, %s)",
                                [(doc, r, _texte(h, 160), qui) for r in range(4)])
        for i in range(n["revisions"]):
            qui, notion = auteurs[i % len(auteurs)], h.choice(NOTIONS)
            genre = ("fiche", "quiz", "cartes", "examen", "plan")[i % 5]
            contenu = {"quiz": _quiz, "cartes": lambda *_: ""}.get(genre, _fiche)(h, notion)
            source = h.choice(docs[qui])
            rev = c.execute(
                """INSERT INTO revisions (genre, sujet, doc_ids, statut, contenu, reperes, cree_le, niveau, matiere, compte_id,
                                          public, score) VALUES (%s, %s, %s, 'pret', %s, %s, %s, 'BTS2', %s, %s, %s, %s)
                   RETURNING id""",
                (genre, f"{notion} n° {i}", [source], contenu, Jsonb({"D1": source}),
                 maintenant - dt.timedelta(days=h.randrange(120)), h.choice(MATIERES), qui, i % 7 == 0,
                 Jsonb({"bonnes": 6, "total": 10}) if genre == "quiz" else None)).fetchone()["id"]
            if genre == "cartes":
                with c.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO cartes (revision_id, recto, verso, source, prochaine, compte_id) VALUES (%s, %s, %s, 'D1', %s, %s)",
                        [(rev, _texte(h, 7), _texte(h, 12), (maintenant + dt.timedelta(days=h.randrange(-3, 9))).date(), qui)
                         for _ in range(20)])
        for i in range(n["notes"]):
            c.execute(
                """INSERT INTO notes (compte_id, titre, contenu, niveau, matiere, epinglee, public, maj_le, genre)
                   VALUES (%s, %s, %s, 'BTS2', %s, %s, %s, %s, %s)""",
                (auteurs[i % len(auteurs)], f"{h.choice(NOTIONS)} n° {i}", _fiche(h, h.choice(NOTIONS)), h.choice(MATIERES),
                 i % 40 == 0, i % 8 == 0, maintenant - dt.timedelta(hours=h.randrange(3000)), "config" if i % 15 == 0 else "note"))
        for qui in (ids["admin"], ids["camille"]):
            sujets = [c.execute("INSERT INTO sujets (nom, description, mots_cles, compte_id) VALUES (%s, '', %s, %s) RETURNING id",
                                (s, [s.lower()], qui)).fetchone()["id"] for s in ("Cybersécurité", "Réseaux", "Cloud")]
            flux = [c.execute(
                """INSERT INTO flux (url, titre, site, categorie, compte_id, releve_le) VALUES (%s, %s, %s, %s, %s, now())
                   RETURNING id""", (f"https://exemple.test/{qui}/{k}.xml", f"Source {k}", "https://exemple.test",
                                      ("Sécurité", "Tech", "Podcast")[k % 3], qui)).fetchone()["id"] for k in range(24)]
            with c.cursor() as cur:
                cur.executemany(
                    """INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, tri, sujets, score, lu, favori, alerte,
                                             notion, compte_id, cree_le, annonce)
                       VALUES (%s, %s, %s, %s, %s, %s, 'ia', %s, %s, %s, %s, %s, %s, %s, %s, true)""",
                    [(h.choice(flux), f"{qui}:{i}", f"https://exemple.test/a/{i}", _texte(h, 9), _texte(h, 40), le,
                      [h.choice(sujets)] if i % 3 else [], round(h.random(), 2), i % 4 == 0, i % 90 == 0, i % 700 == 0,
                      h.choice(NOTIONS) if i % 9 == 0 else None, qui, le)
                     for i in range(n["articles"] // 2)
                     for le in [maintenant - dt.timedelta(minutes=h.randrange(60 * 24 * 14))]])
            for i in range(n["evenements"]):
                le = maintenant.replace(hour=9, minute=0, second=0) + dt.timedelta(days=i % 20 + 1)
                c.execute("""INSERT INTO pronote_evenements (id, genre, matiere, titre, description, le, compte_id)
                             VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                          (f"demo:{qui}:{i}", "evaluation" if i % 4 == 0 else "devoir", h.choice(MATIERES).upper(),
                           h.choice(NOTIONS), _texte(h, 12), le, qui))
            for i in range(n["notes_pronote"]):
                c.execute("""INSERT INTO pronote_notes (id, matiere, le, valeur, sur, moyenne_classe, coefficient, commentaire, periode,
                                                       compte_id) VALUES (%s, %s, %s, %s, '20', %s, 1, %s, 'Semestre 1', %s)""",
                          (f"demo:{qui}:{i}", h.choice(MATIERES).upper(), maintenant - dt.timedelta(days=h.randrange(100)),
                           Jsonb(h.randrange(6, 20)), Jsonb(h.randrange(8, 14)), h.choice(NOTIONS), qui))
        c.execute("ANALYZE")
    return ids
