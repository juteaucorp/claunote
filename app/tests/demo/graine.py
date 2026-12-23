"""Données fictives de la copie de démonstration : quatre comptes, des volumes proches d'une vraie installation.

    vider(URL) ──► schéma neuf (db.init) ──► semer() ──► admin · camille (tous les droits) · dominique (lecture seule)
                                                         · alix (compte désactivé, cours publics)

Rien ici ne vient d'une vraie installation. Tirages figés (GRAINE) : deux copies ont les mêmes données, donc deux
mesures se comparent. La base visée est EFFACÉE : son nom doit finir par « _demo » ou « _test ».
"""
import datetime as dt
import json
import random
import re

from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from claunote import appareils, auth, comptes, db, simulateur
from claunote.emploi_du_temps import PARIS
from claunote.stockage_local import Local
from tests.demo.lancer import sur_cette_machine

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


def verifier(url: str):
    """Refuse une base dont le nom n'annonce pas qu'elle est jetable : …_demo ou …_test (…_gw0 : pytest-xdist)."""
    infos = conninfo_to_dict(url)   # comme PostgreSQL le lira (« ?dbname= » et « ?host= » compris)
    nom = infos.get("dbname") or ""
    for hote in f"{infos.get('host') or ''},{infos.get('hostaddr') or ''}".split(","):
        if not sur_cette_machine(hote):
            raise SystemExit(f"Base sur « {hote} » refusée : la démonstration efface tout, seulement sur cette machine.")
    if not re.fullmatch(r".+_(demo|test)\d*(_gw\d+)?", nom):
        raise SystemExit(f"Base « {nom} » refusée : la démonstration efface tout, son nom doit finir par _demo ou _test.")


def vider(url: str):
    """Repart d'un schéma vide, dans une base jetable seulement."""
    verifier(url)
    db.fermer()
    db._pool = None
    with db.connect() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db._etat["le"] = 0
    db.init()


PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")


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


def _fichier(dossier_id: int, nom: str) -> int:
    """Un vrai fichier sur la VM (STOCKAGE=local) : les pages qui l'ouvrent répondent comme en vrai."""
    return Local.from_env().upload(dossier_id, nom, PDF)["id"]


def dans(jours: int) -> str:
    """Date de Paris dans `jours` jours, comme l'envoie un champ date."""
    return (dt.datetime.now(PARIS).date() + dt.timedelta(days=jours)).isoformat()


def _notes_pronote(c, h: random.Random, qui: int, combien: int, maintenant: dt.datetime):
    """Notes au format de Pronote et moyennes officielles qui en découlent, sauf pour la dernière matière : un réglage du
    prof que Claunote ne voit pas, et le simulateur doit refuser d'y prévoir quoi que ce soit."""
    v = lambda x: {"genre": 0, "points": x}   # noqa: E731
    par_matiere: dict[str, list] = {}
    for i in range(combien):
        matiere, bareme = h.choice(MATIERES).upper(), h.choice((20, 20, 20, 10))
        note = {"valeur": v(h.randrange(bareme, bareme * 4 - 3) / 4), "sur": v(bareme) | {"ramenee": bareme != 20 and i % 2 == 0},
                "coefficient": h.choice((1, 1, 2, 0.5))}
        par_matiere.setdefault(matiere, []).append(note)
        c.execute("""INSERT INTO pronote_notes (id, matiere, le, valeur, sur, moyenne_classe, coefficient, commentaire, periode,
                                               compte_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Semestre 1', %s)""",
                  (f"demo:{qui}:{i}", matiere, maintenant - dt.timedelta(days=h.randrange(100)), Jsonb(note["valeur"]),
                   Jsonb(note["sur"]), Jsonb(v(bareme * h.randrange(40, 70) / 100)), note["coefficient"], h.choice(NOTIONS), qui))
    moyennes = [{"matiere": m, "eleve": v(round(simulateur.moyenne(simulateur.comptees(notes)), 2)), "classe": v(11.2), "min": v(5.5),
                 "max": v(17.4), "sur": v(20)} for m, notes in sorted(par_matiere.items())]
    if len(moyennes) > 1:
        moyennes[-1]["eleve"]["points"] -= 1
    c.execute("""INSERT INTO pronote_periodes (nom, ordre, debut, fin, moyennes, lu_le, compte_id)
                 VALUES ('Semestre 1', 0, %s, %s, %s, %s, %s)""",
              (maintenant - dt.timedelta(days=110), maintenant + dt.timedelta(days=60), Jsonb(moyennes), maintenant, qui))


def _un_de_chaque(c, qui: int, adversaire: int, doc: int, fiche: int, maintenant: dt.datetime):
    """Un élément de chaque sorte pour ce compte : campagne, chat, duel, note avec son historique, corbeille…"""
    def creer(requete: str, *valeurs) -> int:
        return c.execute(requete + " RETURNING id", valeurs).fetchone()["id"]

    jour = maintenant.date()
    programme = {"jours": [{"date": jour.isoformat(), "titre": "Réseaux", "minutes": 60,
                            "taches": [{"quoi": "Relire la fiche VLAN", "minutes": 30, "matiere": "Réseaux"}]}]}
    for public in (False, True):
        creer("INSERT INTO campagnes (titre, debut, fin, statut, programme, compte_id, public) VALUES (%s, %s, %s, 'pret', %s, %s, %s)",
              "Semaine de BTS blanc", jour, jour + dt.timedelta(days=6), Jsonb(programme), qui, public)
    chat = creer("INSERT INTO conversations (titre, matiere, compte_id) VALUES ('Qu’est-ce qu’un VLAN ?', 'Réseaux', %s)", qui)
    creer("INSERT INTO messages (conversation_id, role, contenu, compte_id) VALUES (%s, 'eleve', 'Qu’est-ce qu’un VLAN ?', %s)", chat, qui)
    creer("INSERT INTO messages (conversation_id, role, contenu, compte_id) VALUES (%s, 'ia', 'Un réseau logique.', %s)", chat, qui)
    creer("""INSERT INTO revisions (genre, sujet, doc_ids, statut, contenu, compte_id, public)
             VALUES ('fiche', 'Fiche partagée', %s, 'pret', '# VLAN', %s, true)""", [doc], qui)
    question = {"question": "Un VLAN ?", "choix": ["Réseau logique", "Câble"], "reponse": 0, "explication": "Réseau logique."}
    creer("INSERT INTO duels (createur_id, adversaire_id, revision_id, sujet, questions, duree) VALUES (%s, %s, %s, 'VLAN', %s, 20)",
          qui, adversaire, fiche, Jsonb([question] * 5))
    note = creer("INSERT INTO notes (compte_id, titre, contenu) VALUES (%s, 'Avec historique', 'Version 2')", qui)
    creer("INSERT INTO notes_versions (note_id, compte_id, titre, contenu, le) VALUES (%s, %s, 'Avec historique', 'Version 1', %s)",
          note, qui, maintenant)
    creer("INSERT INTO supprimes (compte_id, genre, titre, lignes) VALUES (%s, 'note', 'Note jetée', '[]')", qui)
    for i, (genre, matiere, titre, detail, jours) in enumerate((
            ("evaluation", "Réseaux", "Contrôle sur les VLAN", "Chapitres 3 et 4, calculatrice interdite.", 3),
            ("devoir", "Anglais", "Rédiger la lettre de motivation", "", 2),
            ("evaluation", "CEJM", "Oral de présentation", "Dix minutes, avec un support.", 75))):
        creer("INSERT INTO pronote_evenements (id, genre, matiere, titre, description, le, compte_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
              f"main:{qui:030x}{i:02x}", genre, matiere, titre, detail,
              dt.datetime.combine(dt.date.fromisoformat(dans(jours)), dt.time(0), PARIS), qui)
    creer("INSERT INTO souvenirs (compte_id, cle, genre, texte, source) VALUES (%s, 'demo', 'difficulte', 'Confond VLAN et VPN', 'quiz')", qui)
    creer("INSERT INTO pieces_jointes (revision_id, nom, contenu, taille, compte_id) VALUES (%s, 'dates.txt', 'lundi', 5, %s)", fiche, qui)
    creer("""INSERT INTO revisions (genre, sujet, doc_ids, statut, contenu, oral, compte_id)
             VALUES ('oral', 'Oral blanc', %s, 'pret', %s, %s, %s)""",
          [doc], json.dumps({"accueil": "Bonjour.", "questions": [{"question": "Un VLAN ?", "attendu": ["logique"], "relance": "",
                                                                   "source": "D1"}]}), Jsonb({}), qui)
    c.execute("INSERT INTO cles_acces (id, cle_publique, rp_id, compte_id) VALUES (%s, '', 'localhost', %s)", (f"cle-demo-{qui}", qui))
    c.execute("""INSERT INTO import_fichiers (kdrive_id, lot, chemin, nom, categorie, decision, compte_id)
                 VALUES (%s, %s, 'a/cours.pdf', 'cours.pdf', 'document', 'analyser', %s)""", (_fichier(Local.from_env().racines()[1], f"a-trier-{qui}.pdf"), f"lot-{qui}", qui))


# (minutes, source, titre, résumé, note, lu, alerte, favori, histoire, notion) : un matin d'actualités comme en vrai
ACTUALITES = [
    (14, 3, "Une faille critique touche les pare-feu FortiOS", "Attaques en cours (CVE-2026-90001) ; un correctif existe.", .97, False, True, False, "faille-fortios", "Pare-feu"),
    (32, 6, "FortiOS : le correctif est publié en urgence", "Même faille, avec les versions touchées.", .9, False, False, False, "faille-fortios", None),
    (41, 9, "Pare-feu : ce qu'on sait de l'attaque", "Des milliers d'équipements visés.", .88, False, False, False, "faille-fortios", None),
    (55, 1, "Panne chez Nuage Exemple : les sites reviennent peu à peu", "Une erreur de routage BGP a coupé deux centres de données.", .93, False, False, False, "panne-nuage", "OSPF"),
    (70, 4, "Boutique Lumen : 2 millions de comptes clients dans la nature", "E-mails et adresses, pas les mots de passe.", .9, False, False, False, "fuite-lumen", "RGPD"),
    (95, 7, "Windows Server : la fin du support est datée", "Migration à prévoir avant octobre 2027.", .84, False, False, False, None, "Active Directory"),
    (120, 10, "OpenSSH corrige une fuite de mémoire (CVE-2026-90003)", "Mise à jour simple, pas d'attaque connue.", .8, False, False, False, None, None),
    (150, 0, "Proxmox 10 simplifie la sauvegarde des machines", "Restauration fichier par fichier dans l'interface.", .78, False, False, False, None, "Virtualisation"),
    (30, 3, "Le Wi-Fi 8 se précise", "Moins de coupures annoncées, premiers appareils en 2028.", .92, True, False, False, None, None),
    (62, 6, "La CNIL rappelle les règles du télétravail", "Trois points à vérifier dans une entreprise.", .89, True, False, True, None, "RGPD"),
    (80, 9, "Un nouveau modèle d'IA tourne sur un PC portable", "Libre, et utilisable sans connexion.", .87, True, False, False, None, None),
    (110, 1, "Kerberos : Microsoft coupe un vieux chiffrement", "RC4 disparaît par défaut au printemps.", .86, True, False, False, None, "Kerberos")]
FAILLES = [  # (CVE, note, vendeur, produit, nom, exploitée, EPSS, âge en jours)
    ("CVE-2026-90001", 9.8, "Fortinet", "FortiOS", "Fortinet FortiOS Authentication Bypass Vulnerability", "kev", .94, 2),
    ("CVE-2026-90002", 8.1, "Microsoft", "Windows Server", "Microsoft Windows Server Privilege Escalation Vulnerability", "kev", .41, 4),
    ("CVE-2026-90003", 7.5, "OpenBSD", "OpenSSH", "OpenSSH Information Disclosure Vulnerability", None, .06, 3)]


def _matin_d_actualites(c, qui: int, flux: list[int], sujets: list[int], maintenant: dt.datetime) -> dict:
    """Une alerte, une histoire reprise par trois sites, une panne, une fuite, des articles déjà lus ; et L'essentiel qui
    en parle (renvoyé : il s'écrit hors de cette connexion)."""
    ids = []
    for i, (minutes, k, titre, pourquoi, score, lu, alerte, favori, histoire, notion) in enumerate(ACTUALITES):
        le = maintenant - dt.timedelta(minutes=minutes)
        ids.append(c.execute(
            """INSERT INTO articles (flux_id, cle, lien, titre, titre_ia, pourquoi, extrait, publie_le, tri, sujets, score, lu, favori,
                                     alerte, evenement, notion, compte_id, cree_le, annonce)
               VALUES (%s, %s, %s, %s, %s, %s, '', %s, 'ia', %s, %s, %s, %s, %s, %s, %s, %s, %s, true) RETURNING id""",
            (flux[k], f"matin:{i}", f"https://exemple.test/matin/{i}", titre, titre, pourquoi, le, [sujets[i % 3]], score, lu, favori,
             alerte, histoire, notion, qui, le)).fetchone()["id"])
    le = maintenant.timestamp()
    return {"le": le - 600, "ids": ids, "en_bref": "Une faille critique à corriger tout de suite, et une panne qui se termine.", "points": [
        {"titre": "Faille FortiOS attaquée", "texte": "Des attaquants entrent sans mot de passe dans les pare-feu non corrigés. Le correctif est sorti cette nuit.",
         "explication": "FortiOS est le système des pare-feu Fortinet", "ids": ids[:3], "urgent": True},
        {"titre": "Panne chez Nuage Exemple", "texte": "Deux centres de données coupés par une erreur de routage. Les sites reviennent depuis 9 h.",
         "explication": "Un hébergeur de sites et de serveurs", "ids": [ids[3]]},
        {"titre": "Fuite chez Boutique Lumen", "texte": "2 millions de comptes clients : e-mails et adresses, pas les mots de passe.",
         "explication": "Un site de vente en ligne", "ids": [ids[4]]},
        {"titre": "Windows Server : fin du support", "texte": "Les entreprises doivent migrer avant octobre 2027.",
         "explication": "Le système des serveurs Microsoft", "ids": [ids[5]], "garde": True, "ajoute_le": le - 20 * 3600}],
        "a_retenir": {"notion": "RGPD", "texte": "une fuite de données se déclare à la CNIL sous 72 h."}}


def _en_direct(maintenant: dt.datetime) -> tuple:
    """La panne suivie : page officielle et courbe de signalements qui redescend."""
    serie = [[(maintenant - dt.timedelta(minutes=15 * (24 - i))).isoformat(), n]
             for i, n in enumerate([12, 14, 11, 13, 90, 640, 1180, 1240, 1100, 960, 900, 820, 760, 700, 640, 590, 540, 500, 460, 430, 400, 380, 350, 330, 310])]
    return ("nuage-exemple", "Nuage Exemple", maintenant - dt.timedelta(hours=5), ["matin:3"],
            Jsonb({"etat": "incident", "statut": "monitoring", "texte": "Rétablissement en cours", "maj": maintenant.isoformat()}),
            Jsonb({"serie": serie, "base": [[x, 12] for x, _ in serie]}))


def semer(echelle: float = 1.0) -> dict[str, int]:
    """Remplit la base (déjà vidée) ; `echelle` réduit les volumes pour les tests. Renvoie {identifiant: id}."""
    h = random.Random(GRAINE)
    maintenant = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    n = {k: max(8, int(v * echelle)) for k, v in VOLUMES.items()}
    ids = _comptes()
    inbox = Local.from_env().racines()[1]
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
                (_fichier(inbox, f"scan-{i:04}.pdf"), f"scan-{i:04}.pdf", statut, f"{notion} : {_texte(h, 4)}", niveau, matiere,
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
                 maintenant - dt.timedelta(days=h.randrange(120)), h.choice(MATIERES), qui, i % 7 == 0 or i == 2,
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
        essentiels: dict[int, dict] = {}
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
            essentiels[qui] = _matin_d_actualites(c, qui, flux, sujets, maintenant)
            for i in range(n["evenements"]):
                le = maintenant.replace(hour=9, minute=0, second=0) + dt.timedelta(days=i % 20 + 1)
                c.execute("""INSERT INTO pronote_evenements (id, genre, matiere, titre, description, le, compte_id)
                             VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                          (f"demo:{qui}:{i}", "evaluation" if i % 4 == 0 else "devoir", h.choice(MATIERES).upper(),
                           h.choice(NOTIONS), _texte(h, 12), le, qui))
            _notes_pronote(c, h, qui, n["notes_pronote"], maintenant)
        for nom in ("admin", "camille", "alix"):
            qui = ids[nom]
            fiche = c.execute("SELECT id FROM revisions WHERE compte_id = %s AND genre = 'fiche' ORDER BY id LIMIT 1", (qui,)).fetchone()
            fiche = fiche["id"] if fiche else c.execute(
                "INSERT INTO revisions (genre, sujet, doc_ids, statut, contenu, compte_id) VALUES ('fiche', 'VLAN', %s, 'pret', %s, %s) RETURNING id",
                ([docs[qui][0]], _fiche(h, "VLAN"), qui)).fetchone()["id"]
            # Le duel oppose l'admin et alix, ou camille et dominique : jamais admin contre camille (test des droits)
            _un_de_chaque(c, qui, ids["dominique" if nom == "camille" else "alix" if nom == "admin" else "dominique"],
                          docs[qui][0], fiche, maintenant)
        c.execute("""INSERT INTO incidents (service, nom, debut, articles, officiel, signalements)
                     VALUES (%s, %s, %s, %s, %s, %s)""", _en_direct(maintenant))
        c.execute("ANALYZE")
    for qui, point in essentiels.items():
        db.etat_ecrire(db.cle_du_compte("actualites_point", qui), json.dumps(point, ensure_ascii=False))
        db.etat_ecrire(db.cle_du_compte("actualites_visite", qui),
                       json.dumps({"derniere": maintenant.timestamp() - 26 * 3600, "precedente": None}))
    db.cve_enregistrer([{"cve": cve, "cvss": note, "vendeur": vendeur, "produit": produit, "nom": nom, "exploitee": exploitee, "epss": epss,
                         "kev_le": (maintenant - dt.timedelta(days=age)).date() if exploitee else None,
                         "publie_le": maintenant - dt.timedelta(days=age), "fiche_trouvee": True}
                        for cve, note, vendeur, produit, nom, exploitee, epss, age in FAILLES])
    for nom in ("admin", "camille"):
        appareils.approuver_par_invitation(f"Téléphone de {nom}", ids[nom])
    return ids
