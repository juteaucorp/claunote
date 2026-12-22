# Développement

[← Retour au README](../README.md) · Schémas : [schemas.md](schemas.md)

## Lancer les tests

```bash
cd app
pip install -r requirements.txt -r requirements-dev.txt
python -m playwright install --with-deps chromium   # une fois, pour tests/test_navigateur.py
pytest -n auto              # ~1 250 tests en parallèle, sans kDrive (tout est simulé)
cd ../pronote && npm ci && npm test   # service Pronote
```

| Outil | À quoi il sert |
| --- | --- |
| **pytest-xdist** (`-n auto`) | Tests en parallèle. Avec `CLAUNOTE_TEST_DB`, chaque worker a sa propre base jetable (`<base>_gw0`, `_gw1`…) |
| **PostgreSQL 19 + pgvector** (`CLAUNOTE_TEST_DB=postgresql://…/claunote_test`) | Tests sur une vraie base jetable (`tests/test_base_*.py`), avec un `pg_dump` 19. `test_base_conversion_pg.py` (passage de 16 à 19) demande en plus les programmes de PostgreSQL 16 (`apt install postgresql-16`) ; sauté sinon |
| **Hypothesis** (`tests/test_proprietes.py`) | Milliers d'entrées générées pour le rendu Markdown, les formules, le collage Word, « Réviser en une phrase ». Plus fouillé : `HYPOTHESIS_EXEMPLES=5000 pytest tests/test_proprietes.py` |
| **pytest-playwright** (`tests/test_navigateur.py`) | Vrai Chromium : aucune erreur JavaScript, rien ne déborde sur iPhone 390 px, mode sombre. Sauté sans Chromium |
| **pip-audit** | `pip-audit -r requirements.txt` : failles connues dans les dépendances |
| **Bandit** | `bandit -r claunote -ll -b bandit-base.json` : seules les alertes nouvelles (pas dans `bandit-base.json`, déjà relues) sortent |
| **pyinstrument** | Sur le site, l'admin ajoute `?profil=1` à une adresse : il voit où passe le temps de la page (SQL, Jinja…) au lieu de la page |

### Copie de démonstration et mesures

Vraies pages, vraie base, données fictives (`tests/demo/graine.py`), **aucun envoi vers l'extérieur** : le worker ne tourne pas.
La base visée est effacée ; son nom doit finir par `_demo` ou `_test`.

```bash
cd app && createdb claunote_demo
export DATABASE_URL=postgresql://…/claunote_demo
python -m tests.demo.lancer                  # http://localhost:8123 ; comptes admin, camille, dominique
python -m tests.demo.mesurer apres.json --contre avant.json   # temps, poids et requêtes SQL de chaque page
```

Les modèles (`templates/`) sont lus une fois ; `CLAUNOTE_DEV=1` les relit dès qu'ils changent.

`tests/test_base_routes_droits.py` essaie **chaque adresse avec chaque type de compte** : une nouvelle route sans droit
déclaré fait échouer la CI.

Les tests de lecture locale (OCR) se lancent si Tesseract est installé (`apt install tesseract-ocr tesseract-ocr-fra`).

Sur GitHub, ces suites tournent à chaque PR (`.github/workflows/tests.yml`, avec pip-audit et Bandit dans le job
`securite`), CodeQL analyse le code (`.github/workflows/codeql.yml`, résultats dans Security → Code scanning), et Dependabot propose chaque mois les mises à jour de dépendances (`.github/dependabot.yml`) : une PR
verte peut être fusionnée, puis installée par Réglages → Mise à jour.

## Organisation du code

| Fichier | Rôle |
| --- | --- |
| `app/claunote/main.py` | Site FastAPI : application, middlewares, connexion, aides communes aux pages (modèles, droits, bandeaux) |
| `app/claunote/temps_reel.py` | Temps réel : `NOTIFY claunote_maj` (déclencheurs de `migrations/0002_temps_reel.sql`) poussé aux pages ouvertes par `GET /evenements` (SSE) |
| `app/claunote/static/site.js` | Scripts communs à toutes les pages (rafraîchissement, temps réel, logo animé…), sortis de `base.html` ; la page lui passe ses valeurs par `#donnees-page` (JSON) |
| `app/claunote/templates/_style_commun.html` | Style commun à toutes les pages, servi à part (`/static/style-<variante>.css?v=…`, une variante par style ou saison) et gardé par le navigateur |
| `app/claunote/rendus.py` | Rendus gardés en mémoire (PDF, Markdown, extraits, paquets Anki) : la clé est le contenu exact, jamais un identifiant ni une durée. Les droits se vérifient avant |
| `app/claunote/points_faibles.py` | Points faibles par notion : réponses de quiz question par question (`reponses_quiz`) + flashcards (`revues_cartes`), groupées par tag ou titre du cours cité ; carte de Réviser, quiz ciblé, rappel du jour |
| `app/claunote/seance.py` | Session de 10 minutes (Réviser) : cartes dues, questions ratées et programme du jour à la suite, sans IA ; état dans `etat` (`seance:<compte>`), réponses dans `revues_cartes` et `reponses_quiz` |
| `app/claunote/configs.py` | Carnet de configs SISR : notes de genre `config` (Notes › Configs), « Explique cette config » (fiche) et « Flashcards des commandes », avec la config comme seule source |
| `app/claunote/pages/*.py` | Les routes, une page par domaine : `acces` (connexion, appareils), `actualites`, `administration` (comptes, serveur, état), `agenda`, `cours`, `notes`, `ranger`, `reglages`, `reviser`. Une page importe ses aides depuis `main` ; dans un test, remplacer une aide partagée avec `patcher_site(monkeypatch, "nom", valeur)` (conftest) |
| `app/claunote/worker.py` | Worker : un **fil prioritaire** (oraux, fiches, quiz, campagnes, référentiels ; réveillé par le site via `NOTIFY claunote_travaux`, `db.demander_scan(prioritaire=True)`) et le **tour de fond** (inbox, tri, analyses, rangement, Pronote, pause et arrêt) |
| `app/claunote/agent.py` | Appels à Claude Code (`claude -p`), modèle par tâche, escalade, limites, arrêt d'un appel en cours |
| `app/claunote/local.py` | Modèle local : texte, OCR Tesseract, Ollama, appels à l'aide et vérification par Claude |
| `app/claunote/ressources.py`, `index.py` | Saturation de la VM ; passages et recherche par le sens (pgvector) |
| `app/claunote/importation.py`, `decoupage.py`, `sensible.py`, `ocr.py` | Tri d'un import, découpage des gros scans, garde-fou, lecture locale |
| `app/claunote/depots.py` | « Mes derniers dépôts » (page Ajouter) : où en est chaque fichier déposé, d'après le tri et le document |
| `app/claunote/revision.py`, `question.py`, `pdf.py`, `anki.py` | Supports de révision, flashcards FSRS, chat, PDF, export Anki |
| `app/claunote/archivage.py` | Propositions d'archivage (révisions, flashcards, campagnes délaissées) |
| `app/claunote/progression.py`, `carte_mentale.py`, `formules.py` | Page Progression, cartes mentales (markmap), formules LaTeX (KaTeX, texte des PDF) |
| `app/claunote/lecture.py`, `lecture/` | Docling (Word, PowerPoint, Excel, PDF), service local formules (CodeFormulaV2) et FlashRank |
| `app/claunote/actualites.py` | Flux RSS (relevé, dédup), tri par sujets (IA ou mots-clés), regroupement d'une même information, L'essentiel du jour, notification du jour, alertes |
| `app/claunote/matieres.py`, `formations.py`, `rangement.py` | Matières en double, formation par année et référentiel officiel, règles de rangement, chemins et noms |
| `app/claunote/comptes.py`, `auth.py`, `cles.py` | Comptes, invitations, droits par fonctionnalité, sessions, Face ID (clés d'accès) |
| `app/claunote/modeles.py`, `coherence.py` | Modèle Claude par tâche (création = Opus 5.6), garde-fou hors sujet avec les anciennes fiches |
| `app/claunote/demande.py` | « Réviser en une phrase » : matière, support et date trouvés sans IA |
| `app/claunote/installation.py`, `stockage_local.py`, `disque.py` | Assistant d'installation (jetons chiffrés), stockage sur la VM, espace disque |
| `app/claunote/securite.py`, `notifications.py` | Journal de sécurité et alertes, file des notifications push |
| `app/claunote/pronote.py`, `pronote/` | Client Python et service Node (Pawnote) |
| `app/claunote/saisie.py`, `simulateur.py` | Contrôles et devoirs ajoutés à la main, fondus avec ceux de Pronote à la lecture ; simulateur de moyenne |
| `app/claunote/controle_pret.py` | Contrôle qui approche : la fiche, le quiz, les flashcards et les cours déjà prêts pour sa matière |
| `app/claunote/db.py` | Requêtes (composées avec `psycopg.sql`, jamais de texte fabriqué : `tests/test_requetes_sures.py`). `memoire_requete()` et `@une_fois` : une lecture répétée dans une page n'est faite qu'une fois, oubliée dès une écriture ; `precharger_pastilles()` lit les compteurs du menu ensemble |
| `app/claunote/migrations/` | Schéma de la base : `00NN_quoi.sql` appliqués une fois, jamais destructifs, `entretien.sql` à chaque démarrage (voir son README) |
| `app/claunote/maj.py`, `infra/maj/` | Mise à jour depuis le site : le site dépose la demande, le service `maj` l'exécute |
| `app/claunote/appareils.py` | Accès par Internet : appareils approuvés par code |
| `app/claunote/static/animations.js` | Animations (Anime.js embarqué) : arrivée des pages, onglets, boutons, menus, chargements, quiz ; coupées si l'appareil demande moins d'animations ; aussi Progression, schémas qui se dessinent, papillon qui vole |
| `app/claunote/static/schema_trous.js` | Schéma à trous : les légendes (texte du SVG) cachées puis révélées une par une, dans les fiches, cours et notes (aperçu) ; sur sa fiche, le résultat va dans les points faibles |
| `app/claunote/static/gestes.js` | Gestes au doigt : flashcards à glisser, article glissé (lu/favori), À vérifier rangé par glisser-déposer, tirer pour actualiser (Actualités, Scolarité) ; marchent aussi sans animations |
| `infra/` | Caddy (HTTPS local), service de mise à jour et guide d'installation |

## Historique des étapes

- [x] VM, accès kDrive par API, Docker Compose
- [x] Pipeline d'ingestion : transcription et classement par Claude Code
- [x] Site : bibliothèque, recherche, documents « à vérifier »
- [x] Agent de révision : fiches, quiz, plans, sources citées
- [x] Pronote : agenda, devoirs, notes, documents des profs, préparation en un clic
- [x] Flashcards (répétition espacée), export Anki, appli installable
- [x] Organiser : reclassement, actions de masse, espace « Hors cours »
- [x] Appli iPhone (HTTPS local, style Liquid Glass), notifications push, Face ID
- [x] Imports de dossiers entiers, garde-fou des documents personnels, découpage des très gros scans
- [x] Campagnes multi-matières, épreuves blanches, PDF à partager, fichiers joints au contexte
- [x] « Question » : chat avec l'IA ou sans IA
- [x] Analyse sans Claude sur CPU (Tesseract + Ollama), local d'abord, index par passages et par le sens,
  pause et arrêt des analyses, file d'analyse, code des TP lu comme un cours
- [x] Accès par Internet (Cloudflare Tunnel, appareils approuvés), journal de sécurité
- [x] Fiches synthèse denses sur trois colonnes, modifiables par une demande, « Réviser en une phrase »
- [x] Plusieurs comptes, invitations, droits ; assistant d'installation ; stockage kDrive, VM ou les deux
- [x] Public ou privé par élément, page Partagés
- [x] Toute création de contenu par Opus 5.6, garde-fou hors sujet
- [x] Archivage proposé des révisions, flashcards et campagnes délaissées
- [x] Actualités : flux RSS, sujets suivis triés par l'IA, L'essentiel du jour, notification du jour au bon moment
- [x] Navigation simplifiée : Actualités · Cours · Réviser · Agenda · Plus, une seule page Réglages
- [x] Matières : doublons détectés et fusionnés, formation par année, référentiel officiel, règles de rangement
