-- Socle de la base : tout le schéma d'avant les migrations numérotées (jusqu'à décembre 2026).
--
-- NE PLUS MODIFIER CE FICHIER. Il est appliqué une seule fois par base (deux passages, comme les installations
-- existantes qui le rejouaient à chaque démarrage : les GRANT de la ligne « ON ALL TABLES » rattrapent ainsi les
-- tables créées plus bas). Tout changement de schéma va dans un nouveau fichier 00NN_quoi.sql (voir README.md).
-- Les ménages faits à chaque démarrage (purges, réponses interrompues) sont dans entretien.sql.
-- Le site et le worker démarrent ensemble : un seul des deux met la base à jour à la fois
SELECT pg_advisory_xact_lock(20261117);
CREATE TABLE IF NOT EXISTS documents (
    id            SERIAL PRIMARY KEY,
    kdrive_id     BIGINT UNIQUE NOT NULL,
    nom           TEXT NOT NULL,
    statut        TEXT NOT NULL DEFAULT 'nouveau',  -- nouveau, classe, a_verifier, erreur, hors_cours, reclasser
    titre         TEXT,
    niveau        TEXT,
    matiere       TEXT,
    type          TEXT,
    chapitre      TEXT,
    date_doc      DATE,
    mots_cles     TEXT[] NOT NULL DEFAULT '{}',
    resume        TEXT,
    transcription TEXT,
    confiance     REAL,
    erreur        TEXT,
    kdrive_md_id  BIGINT,
    cree_le       TIMESTAMPTZ NOT NULL DEFAULT now(),
    maj_le        TIMESTAMPTZ NOT NULL DEFAULT now(),
    recherche     tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('french', coalesce(titre, '') || ' ' || coalesce(chapitre, '')), 'A') ||
        setweight(to_tsvector('french', coalesce(resume, '')), 'B') ||
        setweight(to_tsvector('french', coalesce(transcription, '')), 'C')
    ) STORED
);
ALTER TABLE documents ADD COLUMN IF NOT EXISTS origine TEXT;  -- dossier de l'inbox d'où vient le scan
ALTER TABLE documents ADD COLUMN IF NOT EXISTS note TEXT;     -- pourquoi l'agent hésite
ALTER TABLE documents ADD COLUMN IF NOT EXISTS a_ranger BOOLEAN NOT NULL DEFAULT false;  -- à déplacer dans kDrive
CREATE INDEX IF NOT EXISTS documents_cree_le ON documents (cree_le);
CREATE INDEX IF NOT EXISTS documents_recherche ON documents USING GIN (recherche);
CREATE TABLE IF NOT EXISTS etat (cle TEXT PRIMARY KEY, valeur TEXT);
-- Même document dans un autre format (PDF + Word) : rangé à côté, pas analysé
ALTER TABLE documents ADD COLUMN IF NOT EXISTS variante_kdrive_id BIGINT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS variante_nom TEXT;
-- Tri d'un dossier importé, avant l'analyse (voir importation.py)
CREATE TABLE IF NOT EXISTS import_fichiers (
    kdrive_id  BIGINT PRIMARY KEY,
    lot        TEXT NOT NULL,                        -- premier dossier dans l'inbox ('' : racine)
    chemin     TEXT NOT NULL,                        -- dossiers/nom depuis l'inbox
    nom        TEXT NOT NULL,
    taille     BIGINT NOT NULL DEFAULT 0,
    categorie  TEXT NOT NULL,                        -- document, code, systeme, autre, doublon, projet
    decision   TEXT NOT NULL,                        -- analyser, inutile, variante, page, supprimer, garder, fusionne, fait
    raison     TEXT,
    principal  BIGINT,                               -- variante ou doublon : le fichier gardé
    groupe     TEXT,                                 -- page : groupe de scans à fusionner
    ordre      INT NOT NULL DEFAULT 0,
    sur        BOOLEAN NOT NULL DEFAULT true,        -- page : fusion sûre, sinon découpage à confirmer
    dossier    BOOLEAN NOT NULL DEFAULT false,
    cree_le    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS import_fichiers_decision ON import_fichiers (decision);
CREATE TABLE IF NOT EXISTS import_lots (
    lot        TEXT PRIMARY KEY,
    resume     TEXT,                                 -- comment l'ancienne organisation est rangée (IA)
    compris    JSONB NOT NULL DEFAULT '{}',          -- {"chemin/dossier": {"niveau", "matiere", "type"}}
    maj_le     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS revisions (
    id         SERIAL PRIMARY KEY,
    genre      TEXT NOT NULL,                        -- fiche, quiz, plan
    sujet      TEXT NOT NULL,
    doc_ids    INT[] NOT NULL,
    date_eval  DATE,
    statut     TEXT NOT NULL DEFAULT 'en_attente',   -- en_attente, pret, erreur
    contenu    TEXT,                                 -- Markdown, ou JSON pour un quiz
    reperes    JSONB NOT NULL DEFAULT '{}',          -- {"D1": id du document, …}
    erreur     TEXT,
    kdrive_id  BIGINT,
    cree_le    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS campagnes (
    id         SERIAL PRIMARY KEY,
    titre      TEXT NOT NULL,                        -- ex. « Semaine de BTS blanc »
    consigne   TEXT NOT NULL DEFAULT '',             -- contexte donné à l'IA
    debut      DATE NOT NULL,
    fin        DATE NOT NULL,
    statut     TEXT NOT NULL DEFAULT 'en_attente',   -- programme jour par jour : en_attente, pret, erreur
    programme  JSONB,                                -- {"jours": [{"date", "titre", "taches": […]}]}
    faits      TEXT[] NOT NULL DEFAULT '{}',         -- tâches cochées : « 2026-11-03:0 »
    erreur     TEXT,
    cree_le    TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS campagne_id INT REFERENCES campagnes(id) ON DELETE SET NULL;
-- Dates des épreuves saisies par l'élève : [{"matiere", "date": "AAAA-MM-JJ", "heure": "HH:MM"}]
ALTER TABLE campagnes ADD COLUMN IF NOT EXISTS epreuves JSONB NOT NULL DEFAULT '[]';
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS consigne TEXT NOT NULL DEFAULT '';
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS niveau TEXT;
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS matiere TEXT;
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS fait_le TIMESTAMPTZ;   -- « déjà fait » dans l'historique
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS score JSONB;           -- dernier quiz : {"bonnes": 7, "total": 10}
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS sources_web JSONB NOT NULL DEFAULT '[]';  -- [{"repere": "W1", "titre", "url"}]
-- Rester dans les cours ; sinon (par défaut) l'IA complète ce qu'ils ne couvrent pas, marqué [IA]
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS strict BOOLEAN NOT NULL DEFAULT false;
-- Modification demandée par l'élève (« ajoute un exemple sur… ») en attente, et l'historique de celles faites
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS retouche TEXT;
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS retouches JSONB NOT NULL DEFAULT '[]';
-- Notes lues par l'IA (worker.notes_de_revision) : cochées dans le formulaire (toujours lues) et décochées (jamais).
-- Les autres notes de la matière et des cours sont choisies au moment de la rédaction.
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS note_ids INT[] NOT NULL DEFAULT '{}';
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS notes_exclues INT[] NOT NULL DEFAULT '{}';
-- Archivage (archivage.py) : ce qui ne sert plus sort des listes et des flashcards du jour, sans être supprimé.
-- garder_jusqu_au : « Garder » sur une proposition, pas reproposé avant cette date.
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS ouverte_le TIMESTAMPTZ;       -- dernière ouverture de la page
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS archive_le TIMESTAMPTZ;
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS garder_jusqu_au TIMESTAMPTZ;
-- Oral blanc (genre « oral ») : {"reponses": {"0": {"texte", "relance", "duree"}}, "statut": null | "a_corriger"
-- | "corrige" | "erreur", "correction": {...}, "passages": [{"le", "note"}], "erreur"}
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS oral JSONB;
ALTER TABLE campagnes ADD COLUMN IF NOT EXISTS archive_le TIMESTAMPTZ;
ALTER TABLE campagnes ADD COLUMN IF NOT EXISTS garder_jusqu_au TIMESTAMPTZ;
-- Révisions d'avant l'historique : matière du premier cours utilisé
UPDATE revisions r SET niveau = d.niveau, matiere = d.matiere FROM documents d
 WHERE r.matiere IS NULL AND d.id = r.doc_ids[1] AND d.matiere IS NOT NULL;
CREATE INDEX IF NOT EXISTS revisions_cree_le ON revisions (cree_le);
CREATE TABLE IF NOT EXISTS pronote_evenements (
    id           TEXT PRIMARY KEY,                     -- cours:<id> ou devoir:<id> (ids Pronote)
    genre        TEXT NOT NULL,                        -- evaluation, devoir
    matiere      TEXT NOT NULL,                        -- nom Pronote
    titre        TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    le           TIMESTAMPTZ NOT NULL,
    fait         BOOLEAN NOT NULL DEFAULT false,
    revision_id  INT REFERENCES revisions(id) ON DELETE SET NULL,
    vu_le        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS pronote_documents (
    cle          TEXT PRIMARY KEY,                     -- source:matière:jour:nom (les ids Pronote changent)
    source       TEXT NOT NULL,                        -- ressource, devoir
    matiere      TEXT NOT NULL,
    le           TIMESTAMPTZ,
    titre        TEXT NOT NULL DEFAULT '',
    categorie    TEXT NOT NULL DEFAULT '',
    nom          TEXT NOT NULL,
    url          TEXT,                                 -- pour un lien
    statut       TEXT NOT NULL,                        -- depose, lien, erreur
    erreur       TEXT,
    tentatives   INT NOT NULL DEFAULT 1,
    kdrive_id    BIGINT,
    vu_le        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS cartes (
    id           SERIAL PRIMARY KEY,
    revision_id  INT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    recto        TEXT NOT NULL,
    verso        TEXT NOT NULL,
    source       TEXT NOT NULL DEFAULT '',             -- repère D1… du cours d'origine
    facilite     REAL NOT NULL DEFAULT 2.5,            -- répétition espacée (SM-2)
    intervalle   INT NOT NULL DEFAULT 0,               -- jours
    repetitions  INT NOT NULL DEFAULT 0,
    prochaine    DATE NOT NULL DEFAULT current_date,
    vue_le       TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS cartes_prochaine ON cartes (prochaine);
ALTER TABLE cartes ADD COLUMN IF NOT EXISTS echeance TIMESTAMPTZ;   -- FSRS : à la minute près (étapes d'apprentissage)
ALTER TABLE cartes ADD COLUMN IF NOT EXISTS fsrs JSONB;             -- état FSRS (stabilité, difficulté…)
-- 'carte' : flashcard d'un paquet ; 'fiche' : point d'une fiche (points.py), suivi seulement une fois testé
ALTER TABLE cartes ADD COLUMN IF NOT EXISTS origine TEXT NOT NULL DEFAULT 'carte';
CREATE TABLE IF NOT EXISTS kdrive_corbeille (                       -- fichiers à envoyer à la corbeille kDrive (worker)
    kdrive_id  BIGINT PRIMARY KEY,
    le         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS cles_acces (                             -- Face ID / Touch ID (passkeys) : clés publiques
    id           TEXT PRIMARY KEY,                                  -- identifiant de la clé (base64url)
    cle_publique BYTEA NOT NULL,
    compteur     BIGINT NOT NULL DEFAULT 0,
    nom          TEXT NOT NULL DEFAULT '',                          -- « iPhone », « Mac »…
    rp_id        TEXT NOT NULL,                                     -- nom du site au moment de l'ajout
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    utilisee_le  TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS revues_cartes (                          -- chaque réponse : statistiques, réglage futur de FSRS
    id          BIGSERIAL PRIMARY KEY,
    carte_id    INT NOT NULL REFERENCES cartes(id) ON DELETE CASCADE,
    note        INT NOT NULL,                                       -- 0 À revoir, 3 Difficile, 4 Bien, 5 Facile
    le          TIMESTAMPTZ NOT NULL DEFAULT now(),
    retenue     REAL,                                               -- chance estimée de s'en souvenir avant de répondre
    stabilite   REAL,
    difficulte  REAL
);
CREATE INDEX IF NOT EXISTS revues_cartes_le ON revues_cartes (le);
CREATE TABLE IF NOT EXISTS pronote_notes (
    id              TEXT PRIMARY KEY,
    matiere         TEXT NOT NULL,
    le              TIMESTAMPTZ,
    valeur          JSONB,
    sur             JSONB,
    moyenne_classe  JSONB,
    coefficient     REAL,
    commentaire     TEXT NOT NULL DEFAULT '',
    periode         TEXT
);
CREATE TABLE IF NOT EXISTS abonnements_push (
    endpoint     TEXT PRIMARY KEY,                     -- adresse du service push (Apple, Google, Mozilla)
    p256dh       TEXT NOT NULL,                        -- clés de chiffrement de l'appareil
    auth         TEXT NOT NULL,
    appareil     TEXT NOT NULL DEFAULT '',
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    vu_le        TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Fiabilité : reprises après une panne, et modèle utilisé
ALTER TABLE documents ADD COLUMN IF NOT EXISTS essais INT NOT NULL DEFAULT 0;     -- pannes de Claude sur ce document
ALTER TABLE documents ADD COLUMN IF NOT EXISTS modele TEXT;                      -- modèle qui l'a lu
ALTER TABLE documents ADD COLUMN IF NOT EXISTS avis TEXT;                        -- second avis d'un modèle plus fort
-- Analyse locale (local.py) : document à relire avec Claude quand il est disponible
ALTER TABLE documents ADD COLUMN IF NOT EXISTS relire BOOLEAN NOT NULL DEFAULT false;
-- Fichier de la file d'analyse à lire sans Claude (choisi sur la page Analyses)
ALTER TABLE import_fichiers ADD COLUMN IF NOT EXISTS local BOOLEAN NOT NULL DEFAULT false;
-- Moteur choisi à la main pour un fichier de la file : local, claude (vide : selon le réglage)
ALTER TABLE import_fichiers ADD COLUMN IF NOT EXISTS moteur TEXT;
UPDATE import_fichiers SET moteur = 'local', local = false WHERE local;
-- Matières laissées telles quelles (page Ranger → Matières) : ces paires ne sont plus proposées à la fusion
CREATE TABLE IF NOT EXISTS matieres_distinctes (
    niveau  TEXT NOT NULL,
    a       TEXT NOT NULL,                     -- a < b
    b       TEXT NOT NULL,
    le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (niveau, a, b)
);
-- Contrôles du modèle local par Claude : mesure de sa fiabilité (page Analyses)
CREATE TABLE IF NOT EXISTS controles (
    id      SERIAL PRIMARY KEY,
    le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    tache   TEXT NOT NULL,                     -- analyse, question…
    accord  BOOLEAN NOT NULL,                  -- Claude a confirmé le travail du local
    detail  TEXT
);
DELETE FROM controles WHERE le < now() - interval '90 days';
-- Passages des documents (index.py) : la recherche porte sur des morceaux de ~1 200 caractères, par les mots
-- et, si pgvector et le modèle d'embeddings local sont là, par le sens
ALTER TABLE documents ADD COLUMN IF NOT EXISTS indexe_le TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS passages (
    id           SERIAL PRIMARY KEY,
    document_id  INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    rang         INT NOT NULL,
    texte        TEXT NOT NULL,
    recherche    tsvector GENERATED ALWAYS AS (to_tsvector('french', texte)) STORED
);
CREATE INDEX IF NOT EXISTS passages_document ON passages (document_id, rang);
CREATE INDEX IF NOT EXISTS passages_recherche ON passages USING GIN (recherche);
DO $$ BEGIN
    CREATE EXTENSION IF NOT EXISTS vector;
    ALTER TABLE passages ADD COLUMN IF NOT EXISTS vecteur vector(768);
    CREATE INDEX IF NOT EXISTS passages_sans_vecteur ON passages (id) WHERE vecteur IS NULL;
    CREATE INDEX IF NOT EXISTS passages_vecteur ON passages USING hnsw (vecteur vector_cosine_ops);
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'pgvector indisponible : recherche par les mots seulement (%)', SQLERRM;
END $$;
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS essais INT NOT NULL DEFAULT 0;
ALTER TABLE campagnes ADD COLUMN IF NOT EXISTS essais INT NOT NULL DEFAULT 0;   -- plantages du programme
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS pdf_essais INT NOT NULL DEFAULT 0; -- copie du PDF dans kDrive
-- contrôle hors sujet (coherence.py) : {"ok", "ecarts", "anciens", "recentre", "ecarts_avant"}
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS controle JSONB;
ALTER TABLE import_lots ADD COLUMN IF NOT EXISTS a_comprendre BOOLEAN NOT NULL DEFAULT false;  -- passe IA à faire
CREATE INDEX IF NOT EXISTS documents_statut ON documents (statut);
-- Index partiels : seulement les quelques lignes que le worker cherche à chaque tour (pas toute la table)
CREATE INDEX IF NOT EXISTS documents_a_ranger ON documents (id) WHERE a_ranger;
CREATE INDEX IF NOT EXISTS cartes_revision ON cartes (revision_id);
CREATE TABLE IF NOT EXISTS appels_ia (
    id             SERIAL PRIMARY KEY,
    le             TIMESTAMPTZ NOT NULL DEFAULT now(),
    tache          TEXT NOT NULL,                      -- scan, texte, classement, fiche… (modeles.TACHES)
    modele         TEXT NOT NULL,
    resultat       TEXT NOT NULL,                      -- ok, escalade, limite, panne, connexion, modele, erreur
    duree          REAL NOT NULL DEFAULT 0,            -- secondes
    jetons_entree  INT NOT NULL DEFAULT 0,
    jetons_sortie  INT NOT NULL DEFAULT 0,
    detail         TEXT
);
CREATE INDEX IF NOT EXISTS appels_ia_le ON appels_ia (le);
-- 6 mois, comme le journal de sécurité (durée de conservation des traces recommandée par l'ANSSI et la CNIL)
DELETE FROM appels_ia WHERE le < now() - interval '180 days';
-- Qui a consommé le forfait (NULL : travail interne du site ou du worker) : traçabilité, page État
ALTER TABLE appels_ia ADD COLUMN IF NOT EXISTS compte_id INT;
CREATE INDEX IF NOT EXISTS appels_ia_compte_le ON appels_ia (compte_id, le);
CREATE TABLE IF NOT EXISTS notifications (
    id           SERIAL PRIMARY KEY,
    cle          TEXT UNIQUE NOT NULL,                 -- empêche d'envoyer deux fois la même chose
    titre        TEXT NOT NULL,
    corps        TEXT NOT NULL DEFAULT '',
    url          TEXT NOT NULL DEFAULT '/',
    statut       TEXT NOT NULL DEFAULT 'attente',      -- attente, envoye, ignore, erreur
    erreur       TEXT,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    envoye_le    TIMESTAMPTZ
);
-- Fichiers joints à une révision ou une campagne (emploi du temps, dates d'épreuves…) :
-- du contexte pour l'IA, jamais ajouté à la bibliothèque
CREATE TABLE IF NOT EXISTS pieces_jointes (
    id           SERIAL PRIMARY KEY,
    revision_id  INT REFERENCES revisions(id) ON DELETE CASCADE,
    campagne_id  INT REFERENCES campagnes(id) ON DELETE CASCADE,
    nom          TEXT NOT NULL,
    contenu      BYTEA NOT NULL,
    taille       INT NOT NULL,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS pieces_jointes_revision ON pieces_jointes (revision_id);
CREATE INDEX IF NOT EXISTS pieces_jointes_campagne ON pieces_jointes (campagne_id);
-- Groupes de cours déjà condensés (beaucoup de cours) : rejoués sans rappeler l'IA
CREATE TABLE IF NOT EXISTS condenses (
    cle          TEXT PRIMARY KEY,                     -- sha256 du sujet et du texte condensé
    texte        TEXT NOT NULL,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now()
);
DELETE FROM condenses WHERE cree_le < now() - interval '90 days';

-- Garde-fou des documents personnels et découpage des gros scans (sensible.py, decoupage.py)
CREATE TABLE IF NOT EXISTS sensibles (
    id         SERIAL PRIMARY KEY,
    kdrive_id  BIGINT NOT NULL,
    nom        TEXT NOT NULL,
    chemin     TEXT NOT NULL DEFAULT '',
    categorie  TEXT,
    raisons    TEXT[] NOT NULL DEFAULT '{}',
    pages      TEXT,                                 -- pages retirées d'un gros scan (« 12-13 »)
    decision   TEXT NOT NULL,                        -- corbeille, doute, analyser (pas personnel), supprime
    le         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sensibles_kdrive ON sensibles (kdrive_id);
CREATE TABLE IF NOT EXISTS decoupages (
    kdrive_id  BIGINT PRIMARY KEY,                   -- le gros scan d'origine
    nom        TEXT NOT NULL DEFAULT '',
    chemin     TEXT NOT NULL DEFAULT '',
    pages      INT NOT NULL DEFAULT 0,
    statut     TEXT NOT NULL DEFAULT 'lecture',      -- lecture, decoupage, envoi, fait
    lecture    JSONB,                                -- une entrée par page (lecture locale)
    coupes     JSONB NOT NULL DEFAULT '{}',          -- réponses de Claude par paquet de pages
    plan       JSONB,                                -- documents produits (pages, titre, kdrive_id)
    cree_le    TIMESTAMPTZ NOT NULL DEFAULT now(),
    maj_le     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- « Demander » : questions posées dans un chat (question.py)
CREATE TABLE IF NOT EXISTS conversations (
    id         SERIAL PRIMARY KEY,
    titre      TEXT NOT NULL,                        -- la première question
    niveau     TEXT,                                 -- portée choisie (vide : tous les cours)
    matiere    TEXT,
    cree_le    TIMESTAMPTZ NOT NULL DEFAULT now(),
    maj_le     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS messages (
    id               SERIAL PRIMARY KEY,
    conversation_id  INT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL,                  -- eleve, ia, local (réponse sans IA)
    contenu          TEXT NOT NULL DEFAULT '',       -- Markdown
    statut           TEXT NOT NULL DEFAULT 'pret',   -- en_attente, pret, erreur
    reperes          JSONB NOT NULL DEFAULT '{}',    -- {"D1": id du document, …}
    sources_web      JSONB NOT NULL DEFAULT '[]',
    modele           TEXT,
    erreur           TEXT,
    cree_le          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_conversation ON messages (conversation_id, id);
ALTER TABLE messages ADD COLUMN IF NOT EXISTS detail TEXT;  -- qui a répondu : modèle local, vérifié par Claude…
-- Réponse interrompue par un redémarrage du site (elle prend 5 min au plus)
UPDATE messages SET statut = 'erreur', erreur = 'Réponse interrompue (redémarrage du site) : renvoie la question.'
 WHERE statut = 'en_attente' AND cree_le < now() - interval '10 minutes';

-- Actualités : flux RSS, sujets suivis, articles triés par l'IA (actualites.py)
CREATE TABLE IF NOT EXISTS sujets (
    id           SERIAL PRIMARY KEY,
    nom          TEXT UNIQUE NOT NULL,
    description  TEXT NOT NULL DEFAULT '',             -- ce qui t'intéresse, en une phrase (lu par l'IA)
    mots_cles    TEXT[] NOT NULL DEFAULT '{}',          -- repérage sans IA (et quand Claude ne répond pas)
    notifier     BOOLEAN NOT NULL DEFAULT true,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS flux (
    id           SERIAL PRIMARY KEY,
    url          TEXT UNIQUE NOT NULL,
    titre        TEXT NOT NULL DEFAULT '',
    site         TEXT NOT NULL DEFAULT '',
    sujet_id     INT REFERENCES sujets(id) ON DELETE CASCADE,  -- recherche Google Actualités d'un sujet
    notifier     BOOLEAN NOT NULL DEFAULT false,       -- chaque nouveauté de ce flux, même hors sujets
    etag         TEXT,
    modifie      TEXT,
    releve_le    TIMESTAMPTZ,
    erreur       TEXT,
    echecs       INT NOT NULL DEFAULT 0,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS articles (
    id           SERIAL PRIMARY KEY,
    flux_id      INT NOT NULL REFERENCES flux(id) ON DELETE CASCADE,
    cle          TEXT UNIQUE NOT NULL,                 -- lien nettoyé : le même article dans deux flux = un seul
    lien         TEXT NOT NULL DEFAULT '',
    titre        TEXT NOT NULL,
    extrait      TEXT NOT NULL DEFAULT '',
    publie_le    TIMESTAMPTZ NOT NULL DEFAULT now(),
    tri          TEXT NOT NULL DEFAULT 'attente',      -- attente (IA à passer), ia, mots_cles (sans IA)
    sujets       INT[] NOT NULL DEFAULT '{}',
    score        REAL,                                 -- importance pour toi selon l'IA (0 à 1)
    pourquoi     TEXT,
    annonce      BOOLEAN NOT NULL DEFAULT false,       -- notification déjà décidée (envoyée ou non)
    lu           BOOLEAN NOT NULL DEFAULT false,
    favori       BOOLEAN NOT NULL DEFAULT false,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS articles_publie ON articles (publie_le DESC);
CREATE INDEX IF NOT EXISTS articles_attente ON articles (id) WHERE tri = 'attente' OR NOT annonce;
ALTER TABLE articles ADD COLUMN IF NOT EXISTS alerte BOOLEAN NOT NULL DEFAULT false;  -- rare et grave (IA)
ALTER TABLE articles ADD COLUMN IF NOT EXISTS evenement TEXT;  -- même information relayée par plusieurs sites
ALTER TABLE articles ADD COLUMN IF NOT EXISTS image TEXT NOT NULL DEFAULT '';  -- illustration donnée par le flux
ALTER TABLE articles ADD COLUMN IF NOT EXISTS notion TEXT;     -- notion du BTS qu'il illustre (IA) : lien vers le cours
CREATE INDEX IF NOT EXISTS articles_evenement ON articles (evenement, publie_le DESC) WHERE evenement IS NOT NULL;
ALTER TABLE flux ADD COLUMN IF NOT EXISTS categorie TEXT NOT NULL DEFAULT '';  -- dossier (Sécurité, Podcast…) choisi par toi
ALTER TABLE articles ADD COLUMN IF NOT EXISTS media TEXT NOT NULL DEFAULT '';     -- '' article, 'audio' épisode de podcast, 'video' YouTube
ALTER TABLE articles ADD COLUMN IF NOT EXISTS media_url TEXT NOT NULL DEFAULT ''; -- fichier audio de l'épisode
ALTER TABLE articles ADD COLUMN IF NOT EXISTS duree INT;                          -- secondes (podcast)
-- Recherche dans les Actualités : mots racinisés (français), titre d'abord, puis résumé de l'IA et notion, puis extrait
ALTER TABLE articles ADD COLUMN IF NOT EXISTS recherche tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('french', coalesce(titre, '')), 'A') ||
    setweight(to_tsvector('french', coalesce(pourquoi, '') || ' ' || coalesce(notion, '')), 'B') ||
    setweight(to_tsvector('french', coalesce(extrait, '')), 'C')) STORED;
CREATE INDEX IF NOT EXISTS articles_recherche ON articles USING gin (recherche);
ALTER TABLE articles ADD COLUMN IF NOT EXISTS titre_ia TEXT;   -- titre neutre et informatif réécrit par l'IA (sans racolage)
CREATE INDEX IF NOT EXISTS articles_cree ON articles (cree_le DESC);
-- Journal de sécurité (securite.py) : connexions, appareils, refus, alertes ; gardé 180 jours
CREATE TABLE IF NOT EXISTS securite (
    id           SERIAL PRIMARY KEY,
    le           TIMESTAMPTZ NOT NULL DEFAULT now(),
    type         TEXT NOT NULL,
    gravite      TEXT NOT NULL DEFAULT 'info',         -- info, attention, alerte
    ip           TEXT,
    pays         TEXT,
    internet     BOOLEAN NOT NULL DEFAULT false,       -- arrivé par Cloudflare Tunnel
    chemin       TEXT,
    navigateur   TEXT,
    detail       TEXT,
    alerte       BOOLEAN NOT NULL DEFAULT false        -- une notification est partie
);
CREATE INDEX IF NOT EXISTS securite_le ON securite (le DESC);
DELETE FROM securite WHERE le < now() - interval '180 days';
-- Comptes (comptes.py) : l'admin invite, chaque compte a ses droits et ses propres données.
-- Le compte 1 est l'admin d'origine : toutes les données d'avant les comptes lui appartiennent.
CREATE TABLE IF NOT EXISTS comptes (
    id                 SERIAL PRIMARY KEY,
    identifiant        TEXT NOT NULL UNIQUE,                 -- en minuscules
    nom                TEXT,
    hash               TEXT,                                 -- scrypt ; NULL : à reprendre du .env (migration)
    mdp_defaut         BOOLEAN NOT NULL DEFAULT false,       -- encore admin / claunote
    role               TEXT NOT NULL DEFAULT 'invite',       -- admin, invite
    droits             TEXT[] NOT NULL DEFAULT '{}',         -- voir comptes.DROITS (l'admin a tout)
    actif              BOOLEAN NOT NULL DEFAULT true,
    generation         INT NOT NULL DEFAULT 0,               -- +1 : ses sessions tombent
    tout_voir          BOOLEAN NOT NULL DEFAULT false,       -- admin : voit les données de tous les comptes
    cree_le            TIMESTAMPTZ NOT NULL DEFAULT now(),
    cree_par           INT,
    connecte_le        TIMESTAMPTZ,
    expire_le          TIMESTAMPTZ                           -- accès temporaire (NULL : sans fin)
);
ALTER TABLE comptes ADD COLUMN IF NOT EXISTS conditions_version TEXT;     -- conditions d'utilisation acceptées
ALTER TABLE comptes ADD COLUMN IF NOT EXISTS conditions_le TIMESTAMPTZ;
ALTER TABLE comptes ADD COLUMN IF NOT EXISTS connexion_appareil TEXT;   -- appareil de la dernière connexion
ALTER TABLE comptes ADD COLUMN IF NOT EXISTS vu_le TIMESTAMPTZ;         -- dernière activité (toutes les 5 min)
ALTER TABLE comptes ADD COLUMN IF NOT EXISTS vu_appareil TEXT;
-- Compte supprimé : il ne peut plus se connecter, mais ses données restent (cours publics compris) ; elles ne
-- partent qu'à la demande de la personne (admin : « Effacer ses données »)
ALTER TABLE comptes ADD COLUMN IF NOT EXISTS supprime_le TIMESTAMPTZ;
-- Double authentification exigée à la connexion pour ce compte (choix de l'admin) ; les admins l'ont toujours
ALTER TABLE comptes ADD COLUMN IF NOT EXISTS totp_obligatoire BOOLEAN NOT NULL DEFAULT false;
INSERT INTO comptes (id, identifiant, role) SELECT 1, 'admin', 'admin' WHERE NOT EXISTS (SELECT 1 FROM comptes);
SELECT setval(pg_get_serial_sequence('comptes', 'id'), GREATEST((SELECT max(id) FROM comptes), 1));
-- Jetons d'invitation et de nouveau mot de passe : seule leur empreinte est gardée, 15 min, un seul usage
CREATE TABLE IF NOT EXISTS invitations (
    id          SERIAL PRIMARY KEY,
    empreinte   TEXT NOT NULL UNIQUE,                        -- sha256 du jeton
    genre       TEXT NOT NULL DEFAULT 'compte',              -- compte (nouveau compte), mot_de_passe (compte_id)
    compte_id   INT REFERENCES comptes(id) ON DELETE CASCADE,
    role        TEXT NOT NULL DEFAULT 'invite',
    droits      TEXT[] NOT NULL DEFAULT '{}',
    note        TEXT,
    cree_par    INT,
    cree_le     TIMESTAMPTZ NOT NULL DEFAULT now(),
    expire_le   TIMESTAMPTZ NOT NULL,
    utilise_le  TIMESTAMPTZ,
    utilise_par INT
);
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS appareil TEXT;   -- appareil approuvé par le lien (accès par Internet)
DELETE FROM invitations WHERE expire_le < now() - interval '30 days';
-- Qui a déposé quel fichier dans l'inbox : le worker donne le document à ce compte
CREATE TABLE IF NOT EXISTS depots (
    kdrive_id  BIGINT PRIMARY KEY,
    compte_id  INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    le         TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Tri des imports (page Import) : chaque compte trie ses propres dépôts. Les lignes d'avant reviennent à
-- celui qui a déposé le fichier (sinon l'admin d'origine) ; un lot est propre à un compte.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
                   AND table_name = 'import_fichiers' AND column_name = 'compte_id') THEN
        ALTER TABLE import_fichiers ADD COLUMN compte_id INT REFERENCES comptes(id) ON DELETE CASCADE;
        IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
                   AND table_name = 'documents' AND column_name = 'compte_id') THEN
            EXECUTE 'UPDATE import_fichiers f SET compte_id = coalesce(
                (SELECT d.compte_id FROM documents d WHERE d.kdrive_id = f.kdrive_id LIMIT 1),
                (SELECT p.compte_id FROM depots p WHERE p.kdrive_id = f.kdrive_id), 1)';
        ELSE   -- installation d'avant les comptes : tout est à l'admin d'origine
            UPDATE import_fichiers SET compte_id = 1;
        END IF;
        ALTER TABLE import_fichiers ALTER COLUMN compte_id SET NOT NULL;
        CREATE INDEX IF NOT EXISTS import_fichiers_compte ON import_fichiers (compte_id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
                   AND table_name = 'import_lots' AND column_name = 'compte_id') THEN
        ALTER TABLE import_lots ADD COLUMN compte_id INT REFERENCES comptes(id) ON DELETE CASCADE;
        UPDATE import_lots l SET compte_id = 1;
        ALTER TABLE import_lots ALTER COLUMN compte_id SET NOT NULL;
        ALTER TABLE import_lots DROP CONSTRAINT import_lots_pkey;
        ALTER TABLE import_lots ADD PRIMARY KEY (compte_id, lot);
        -- un lot mêlant plusieurs comptes : une copie de sa compréhension pour chacun
        INSERT INTO import_lots (lot, resume, compris, maj_le, a_comprendre, compte_id)
            SELECT DISTINCT ON (f.compte_id, l.lot) l.lot, l.resume, l.compris, l.maj_le, l.a_comprendre, f.compte_id
            FROM import_lots l JOIN import_fichiers f ON f.lot = l.lot WHERE f.compte_id <> 1
            ON CONFLICT DO NOTHING;
    END IF;
END $$;
-- Formation suivie chaque année (« BTS SIO option SISR ») et son référentiel officiel (formations.py)
CREATE TABLE IF NOT EXISTS formations (
    compte_id   INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    niveau      TEXT NOT NULL,
    nom         TEXT NOT NULL,
    statut      TEXT NOT NULL DEFAULT 'a_chercher',   -- a_chercher, en_cours, pret, erreur
    referentiel JSONB,
    erreur      TEXT,
    modele      TEXT,
    maj_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (compte_id, niveau)
);
-- Règles de rangement : en <niveau>, une matière nommée <source> par l'IA va dans <cible> (posées par les fusions)
CREATE TABLE IF NOT EXISTS matieres_regles (
    compte_id INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    niveau    TEXT NOT NULL,
    source    TEXT NOT NULL,
    cible     TEXT NOT NULL,
    le        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (compte_id, niveau, source)
);
-- Matières qu'un compte rend publiques (niveau + matière) : leurs cours le sont, sauf choix contraire sur un cours
CREATE TABLE IF NOT EXISTS matieres_publiques (
    compte_id  INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    niveau     TEXT NOT NULL,
    matiere    TEXT NOT NULL,
    PRIMARY KEY (compte_id, niveau, matiere)
);
CREATE OR REPLACE FUNCTION claunote_compte() RETURNS INT LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('claunote.compte', true), '')::int $$;
CREATE OR REPLACE FUNCTION claunote_tout() RETURNS BOOLEAN LANGUAGE sql STABLE AS
$$ SELECT coalesce(current_setting('claunote.tout', true), '') = '1' $$;
-- Propriétaire d'une ligne : celui de la ligne parente (passage → document, carte → révision…), sinon le
-- compte de la requête, sinon l'admin d'origine. SECURITY DEFINER : voit le parent quel que soit le compte.
CREATE OR REPLACE FUNCTION claunote_proprietaire() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = public AS $$
DECLARE i INT := 0; fk TEXT; parent INT;
BEGIN
    WHILE i + 1 < TG_NARGS LOOP
        fk := to_jsonb(NEW) ->> TG_ARGV[i + 1];
        IF fk IS NOT NULL THEN
            EXECUTE format('SELECT compte_id FROM %I WHERE id = $1', TG_ARGV[i]) INTO parent USING fk::int;
            IF parent IS NOT NULL THEN
                NEW.compte_id := parent;
                RETURN NEW;
            END IF;
        END IF;
        i := i + 2;
    END LOOP;
    NEW.compte_id := coalesce(NEW.compte_id, claunote_compte(), 1);
    RETURN NEW;
END $$;
-- Rôle sans privilège pris par le site pour chaque requête connectée : la base elle-même ne lui montre que
-- les lignes de son compte (row-level security), même si une requête oublie de filtrer.
DO $$ BEGIN
    CREATE ROLE claunote_compte NOLOGIN;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
DO $$ BEGIN
    EXECUTE format('GRANT claunote_compte TO %I', current_user);
EXCEPTION WHEN OTHERS THEN NULL;
END $$;
-- Statistiques des notes (resultats.py) : chaque période de notes Pronote (semestre, trimestre, année) avec ses
-- moyennes officielles ; lu_le NULL = connue mais jamais lue (période finie avant que Claunote ne la suive).
CREATE TABLE IF NOT EXISTS pronote_periodes (
    compte_id       INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    nom             TEXT NOT NULL,
    ordre           INT NOT NULL DEFAULT 0,
    debut           TIMESTAMPTZ,
    fin             TIMESTAMPTZ,
    moyenne         JSONB,
    moyenne_classe  JSONB,
    moyennes        JSONB NOT NULL DEFAULT '[]',
    lu_le           TIMESTAMPTZ,
    PRIMARY KEY (compte_id, nom)
);
ALTER TABLE pronote_notes ADD COLUMN IF NOT EXISTS note_min JSONB;
ALTER TABLE pronote_notes ADD COLUMN IF NOT EXISTS note_max JSONB;
ALTER TABLE pronote_notes ADD COLUMN IF NOT EXISTS bonus BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE pronote_notes ADD COLUMN IF NOT EXISTS facultative BOOLEAN NOT NULL DEFAULT false;
GRANT USAGE ON SCHEMA public TO claunote_compte;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO claunote_compte;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO claunote_compte;
DO $$
DECLARE
    t TEXT;
    parents TEXT[];
    liens JSONB := '{"passages": ["documents", "document_id"], "cartes": ["revisions", "revision_id"],
                     "revues_cartes": ["cartes", "carte_id"], "messages": ["conversations", "conversation_id"],
                     "pieces_jointes": ["revisions", "revision_id", "campagnes", "campagne_id"],
                     "revisions": ["campagnes", "campagne_id"], "flux": ["sujets", "sujet_id"],
                     "articles": ["flux", "flux_id"]}';
BEGIN
    FOREACH t IN ARRAY ARRAY['documents', 'passages', 'revisions', 'campagnes', 'cartes', 'revues_cartes',
                             'conversations', 'messages', 'pieces_jointes', 'pronote_evenements', 'pronote_notes',
                             'pronote_periodes', 'pronote_documents', 'cles_acces', 'sensibles', 'decoupages', 'formations',
                             'matieres_regles', 'matieres_publiques', 'matieres_distinctes',
                             'import_fichiers', 'import_lots', 'sujets', 'flux', 'articles'] LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
                       AND table_name = t AND column_name = 'compte_id') THEN
            EXECUTE format('ALTER TABLE %I ADD COLUMN compte_id INT REFERENCES comptes(id) ON DELETE CASCADE', t);
            EXECUTE format('UPDATE %I SET compte_id = 1', t);
            EXECUTE format('ALTER TABLE %I ALTER COLUMN compte_id SET NOT NULL', t);
            EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON %I (compte_id)', t || '_compte', t);
        END IF;
        EXECUTE format('ALTER TABLE %I ALTER COLUMN compte_id SET DEFAULT claunote_compte()', t);
        SELECT coalesce(array_agg(x), '{}') INTO parents FROM jsonb_array_elements_text(liens -> t) x;
        EXECUTE format('DROP TRIGGER IF EXISTS proprietaire ON %I', t);
        EXECUTE format('CREATE TRIGGER proprietaire BEFORE INSERT ON %I FOR EACH ROW EXECUTE FUNCTION '
                       'claunote_proprietaire(%s)', t,
                       (SELECT coalesce(string_agg(quote_literal(p), ', '), '') FROM unnest(parents) p));
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = t
                       AND policyname = 'par_compte') THEN
            EXECUTE format('CREATE POLICY par_compte ON %I USING (compte_id = claunote_compte() OR claunote_tout()) '
                           'WITH CHECK (compte_id = claunote_compte() OR claunote_tout())', t);
        END IF;
    END LOOP;
END $$;
-- Actualités : à chaque compte son fil (sources, sujets, articles lus ou favoris). Ce qui existait avant reste à
-- l'admin d'origine ; le même nom de sujet, la même adresse de flux ou le même article peuvent exister chez deux comptes.
DO $$
DECLARE t TEXT[];
BEGIN
    FOREACH t SLICE 1 IN ARRAY ARRAY[['sujets', 'nom'], ['flux', 'url'], ['articles', 'cle']] LOOP
        IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = t[1] || '_' || t[2] || '_key') THEN
            EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', t[1], t[1] || '_' || t[2] || '_key');
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = t[1] || '_compte_' || t[2] || '_key') THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I UNIQUE (compte_id, %I)', t[1], t[1] || '_compte_' || t[2] || '_key', t[2]);
        END IF;
    END LOOP;
END $$;
-- Page Actualités rapide : les articles d'un compte par date, d'une source, d'un sujet (sans parcourir toute la table)
CREATE INDEX IF NOT EXISTS articles_compte_publie ON articles (compte_id, publie_le DESC);
CREATE INDEX IF NOT EXISTS articles_flux_publie ON articles (flux_id, publie_le DESC);
-- Pop-up des alertes urgentes (« ! ») sur les autres pages : montrée une seule fois par alerte et par compte
ALTER TABLE articles ADD COLUMN IF NOT EXISTS alerte_vue BOOLEAN NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS articles_alerte_a_voir ON articles (compte_id, publie_le DESC) WHERE alerte AND NOT alerte_vue;
-- « Pour toi » par importance (jour par jour) : l'index donne déjà les jours dans l'ordre, la base ne trie plus que
-- les articles des premiers jours au lieu de tous (avant : chaque article du compte lu et classé à chaque page)
CREATE INDEX IF NOT EXISTS articles_compte_jour ON articles
    (compte_id, ((publie_le AT TIME ZONE 'Europe/Paris')::date) DESC, publie_le DESC);
-- Recherche mot à mot sans accents (« securite » trouve « sécurité ») : texte à plat + index trigrammes, au lieu de
-- recalculer le texte de chaque article à chaque recherche (~1 s avec 60 000 articles)
ALTER TABLE articles ADD COLUMN IF NOT EXISTS plat TEXT GENERATED ALWAYS AS (
    translate(lower(titre || ' ' || extrait || ' ' || coalesce(pourquoi, '') || ' ' || coalesce(notion, '')),
              'àâäáãåçéèêëíìîïñóòôöõúùûüýÿœæ', 'aaaaaaceeeeiiiinooooouuuuyyoa')) STORED;
DO $$ BEGIN
    CREATE EXTENSION IF NOT EXISTS pg_trgm;
    CREATE INDEX IF NOT EXISTS articles_plat ON articles USING gin (plat gin_trgm_ops);
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'pg_trgm indisponible : recherche mot à mot sans index (%)', SQLERRM;
END $$;
-- Page Actualités sur la VM : la table d'articles (~2 Ko la ligne, recopiée pour chaque compte en miroir) ne tient
-- pas dans le cache disque, chaque page de table lue peut coûter une lecture disque. Ces index évitent d'en lire :
-- « Depuis ta visite » (articles arrivés depuis, au lieu de croiser tous les articles du compte avec la date),
CREATE INDEX IF NOT EXISTS articles_compte_cree ON articles (compte_id, cree_le DESC);
-- le nombre de sources d'une histoire (COUVERTURE, une fois par article classé : sans relire les lignes, ni celles
-- des comptes en miroir qui portent la même étiquette),
CREATE INDEX IF NOT EXISTS articles_compte_evenement ON articles (compte_id, evenement, publie_le) INCLUDE (flux_id)
    WHERE evenement IS NOT NULL;
-- « Ça monte » (les seuls articles qui citent une notion, pas tous ceux des 5 derniers jours),
CREATE INDEX IF NOT EXISTS articles_compte_notion ON articles (compte_id, publie_le DESC) WHERE notion IS NOT NULL;
-- Page Sources : articles, non lus et dernier article de chaque source, articles de chaque sujet, comptés dans l'index
-- seul (avant : toute la table relue, ~85 000 pages et ~900 ms avec 110 000 articles par compte ; après : ~2 000)
CREATE INDEX IF NOT EXISTS articles_compte_flux_compte ON articles (compte_id, flux_id) INCLUDE (lu, publie_le, tri, score, sujets);
-- les alertes récentes du compte que le worker revoit à chaque tour (articles_a_annoncer),
CREATE INDEX IF NOT EXISTS articles_compte_alerte ON articles (compte_id, publie_le DESC) WHERE alerte;
-- et la pastille Sécurité du menu de l'admin (les alertes, pas tout le journal de la semaine).
CREATE INDEX IF NOT EXISTS securite_alertes ON securite (le DESC) WHERE gravite = 'alerte';
-- Nettoyage et statistiques plus fréquents sur les articles (par défaut : après 20 % de lignes changées, ~80 000 avec
-- les fils en miroir) : statistiques des derniers jours à jour (plans de la page), pages « toutes visibles » pour les
-- index seuls (COUVERTURE), lignes mortes des « lu » et des tris rendues plus tôt.
ALTER TABLE articles SET (autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01,
                          autovacuum_vacuum_insert_scale_factor = 0.02);
-- Pronote : chaque compte relie le sien. Deux élèves de la même classe ont les mêmes contrôles (mêmes ids tirés du
-- contenu) : la clé devient (compte, id). Ce qui existait reste à l'admin d'origine.
DO $$
DECLARE t TEXT[];
BEGIN
    FOREACH t SLICE 1 IN ARRAY ARRAY[['pronote_evenements', 'id'], ['pronote_notes', 'id'], ['pronote_documents', 'cle']] LOOP
        IF (SELECT array_length(conkey, 1) FROM pg_constraint WHERE conname = t[1] || '_pkey') = 1 THEN
            EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', t[1], t[1] || '_pkey');
            EXECUTE format('ALTER TABLE %I ADD PRIMARY KEY (compte_id, %I)', t[1], t[2]);
        END IF;
    END LOOP;
END $$;
-- Matières « laissées telles quelles » : à chaque compte les siennes (un invité n'efface plus celles de l'admin)
DO $$ BEGIN
    IF (SELECT array_length(conkey, 1) FROM pg_constraint WHERE conname = 'matieres_distinctes_pkey') = 3 THEN
        ALTER TABLE matieres_distinctes DROP CONSTRAINT matieres_distinctes_pkey;
        ALTER TABLE matieres_distinctes ADD PRIMARY KEY (compte_id, niveau, a, b);
    END IF;
END $$;
-- Public ou privé (visibilite.py) : chacun choisit pour ses cours, matières, révisions et campagnes.
-- Privé par défaut. Un élément public ne se lit par les autres comptes que sur les pages « Partagés »
-- (claunote.partages = '1'), en lecture seule : les autres pages, et « Tout voir » de l'admin, ne changent pas.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS public BOOLEAN;                     -- NULL : comme sa matière
-- Tags des cours (tags.py) : thèmes courts pour distinguer les cours d'une matière. tags_le : déjà passés par
-- l'IA (ou posés à la main) ; NULL = à étiqueter. tags_manuels : choisis à la main, l'IA n'y touche plus
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tags TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tags_le TIMESTAMPTZ;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tags_manuels BOOLEAN NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS documents_tags ON documents USING GIN (tags);
CREATE INDEX IF NOT EXISTS documents_sans_tags ON documents (compte_id, niveau, matiere) WHERE tags_le IS NULL AND statut = 'classe';
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS public BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE campagnes ADD COLUMN IF NOT EXISTS public BOOLEAN NOT NULL DEFAULT false;  -- avec ses révisions
CREATE OR REPLACE FUNCTION claunote_partages() RETURNS BOOLEAN LANGUAGE sql STABLE AS
$$ SELECT coalesce(current_setting('claunote.partages', true), '') = '1' $$;
-- SECURITY DEFINER : lit la matière ou la campagne du propriétaire, quel que soit le compte de la requête
CREATE OR REPLACE FUNCTION claunote_document_public(proprio INT, choix BOOLEAN, niv TEXT, mat TEXT)
RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS
$$ SELECT coalesce(choix, EXISTS (SELECT 1 FROM matieres_publiques m
                                  WHERE m.compte_id = proprio AND m.niveau = niv AND m.matiere = mat)) $$;
CREATE OR REPLACE FUNCTION claunote_campagne_publique(k INT) RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = public AS $$ SELECT coalesce((SELECT public FROM campagnes WHERE id = k), false) $$;
CREATE OR REPLACE FUNCTION claunote_revision_publique(rev INT) RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = public AS
$$ SELECT EXISTS (SELECT 1 FROM revisions r LEFT JOIN campagnes k ON k.id = r.campagne_id
                  WHERE r.id = rev AND r.statut = 'pret' AND (r.public OR coalesce(k.public, false))) $$;
-- Politiques en plus de par_compte (elles s'additionnent) : lecture seule, jamais écrire chez un autre
DROP POLICY IF EXISTS partage ON documents;
CREATE POLICY partage ON documents FOR SELECT
    USING (claunote_partages() AND statut = 'classe' AND claunote_document_public(compte_id, public, niveau, matiere));
DROP POLICY IF EXISTS partage ON revisions;
CREATE POLICY partage ON revisions FOR SELECT
    USING (claunote_partages() AND statut = 'pret' AND (public OR claunote_campagne_publique(campagne_id)));
DROP POLICY IF EXISTS partage ON campagnes;
CREATE POLICY partage ON campagnes FOR SELECT USING (claunote_partages() AND public);
DROP POLICY IF EXISTS partage ON cartes;
CREATE POLICY partage ON cartes FOR SELECT USING (claunote_partages() AND claunote_revision_publique(revision_id));
-- Fichiers sur la VM (stockage local, stockage_local.py) : un identifiant stable par chemin, comme les ID kDrive.
-- Les numéros commencent à 10^12 : jamais confondus avec un ID kDrive.
CREATE SEQUENCE IF NOT EXISTS fichiers_locaux_id START 1000000000000;
CREATE TABLE IF NOT EXISTS fichiers_locaux (
    id     BIGINT PRIMARY KEY DEFAULT nextval('fichiers_locaux_id'),
    chemin TEXT UNIQUE NOT NULL   -- relatif au dossier des fichiers (FICHIERS_DIR) ; « . » pour la racine
);
-- « Les deux » : ce qui a déjà été copié sur kDrive (copie de sauvegarde, dans un seul sens)
CREATE TABLE IF NOT EXISTS copies_kdrive (
    chemin    TEXT PRIMARY KEY,
    taille    BIGINT NOT NULL,
    mtime     DOUBLE PRECISION NOT NULL,
    kdrive_id BIGINT,
    copie_le  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Réglages de l'installation (reglages.py) : choisis sur le site, secrets chiffrés avec une clé hors de la base
CREATE TABLE IF NOT EXISTS reglages (
    cle      TEXT PRIMARY KEY,
    valeur   TEXT NOT NULL,
    chiffre  BOOLEAN NOT NULL DEFAULT false,
    maj_le   TIMESTAMPTZ NOT NULL DEFAULT now(),
    maj_par  INT
);
REVOKE ALL ON reglages FROM claunote_compte;   -- jamais lisible au nom d'un compte, même chiffré
-- État interne (secret des cookies, lien iCal Pronote secret, empreinte du jeton du raccourci…) : lu et écrit
-- seulement par db.etat_* en propriétaire (_proprietaire), jamais directement au nom d'un compte
REVOKE ALL ON etat FROM claunote_compte;
-- Notifications et appareils abonnés : pareil (db.notifier, db.abonnements… en propriétaire, avec leur filtre du
-- compte) ; une requête au nom d'un compte ne peut ni les lire ni les modifier directement
REVOKE ALL ON notifications, abonnements_push FROM claunote_compte;
-- Comptes (empreintes des mots de passe, rôles), invitations (jetons) et journal de sécurité : écrits seulement par le
-- travail interne (sans_compte). Au nom d'un compte, la base refuse : une requête détournée ne pourrait ni lire une
-- empreinte ou un jeton, ni se donner le rôle admin, ni effacer une trace du journal. Seuls le nom et le rôle d'un
-- compte restent lisibles (« par Camille » sur un élément public).
REVOKE ALL ON comptes, invitations, securite FROM claunote_compte;
GRANT SELECT (id, identifiant, nom, role, actif) ON comptes TO claunote_compte;   -- auteur d'un élément public
-- Notifications et appareils abonnés : à un compte (NULL : les admins, comme les alertes de sécurité)
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS compte_id INT REFERENCES comptes(id) ON DELETE CASCADE;
ALTER TABLE notifications ALTER COLUMN compte_id SET DEFAULT claunote_compte();
-- La file (gardée pour toujours : elle retient aussi les notes Pronote déjà annoncées) relue toutes les 30 s par le
-- worker, et le garde-fou anti-doublon des 20 dernières heures à chaque notification : sans parcourir tout l'historique
CREATE INDEX IF NOT EXISTS notifications_attente ON notifications (cree_le) WHERE statut = 'attente';
CREATE INDEX IF NOT EXISTS notifications_cree ON notifications (cree_le);
ALTER TABLE abonnements_push ADD COLUMN IF NOT EXISTS compte_id INT REFERENCES comptes(id) ON DELETE CASCADE;
ALTER TABLE abonnements_push ALTER COLUMN compte_id SET DEFAULT claunote_compte();
-- Demandes IA des comptes sans forfait Claude (demandes_ia) : l'admin dit oui ou non avant le lancement.
-- NULL : pas encore vue (ou compte avec forfait) ; 'attente' : chez l'admin ; 'acceptee' ; 'refusee'.
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS validation TEXT;
ALTER TABLE campagnes ADD COLUMN IF NOT EXISTS validation TEXT;
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS demande_le TIMESTAMPTZ;
ALTER TABLE campagnes ADD COLUMN IF NOT EXISTS demande_le TIMESTAMPTZ;
-- Un cours lisible par le compte de la requête sur les pages qui montrent les partages : public seulement.
-- (L'« accès complet » aux cours privés, accordé par l'admin, est retiré : le public suffit.)
CREATE OR REPLACE FUNCTION claunote_cours_lisible(doc INT) RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = public AS
$$ SELECT EXISTS (SELECT 1 FROM documents d WHERE d.id = doc AND d.statut = 'classe'
                  AND claunote_document_public(d.compte_id, d.public, d.niveau, d.matiere)) $$;
DROP POLICY IF EXISTS partage ON documents;
CREATE POLICY partage ON documents FOR SELECT
    USING (claunote_partages() AND statut = 'classe' AND claunote_document_public(compte_id, public, niveau, matiere));
DROP FUNCTION IF EXISTS claunote_acces_complet();
ALTER TABLE comptes DROP COLUMN IF EXISTS acces_cours;
ALTER TABLE comptes DROP COLUMN IF EXISTS acces_cours_le;
-- Passages (recherche du chat « Une question ») : ceux des cours partagés, en lecture seule
DROP POLICY IF EXISTS partage ON passages;
CREATE POLICY partage ON passages FOR SELECT USING (claunote_partages() AND claunote_cours_lisible(document_id));
-- Cours dont Claude n'a pas pu ouvrir le fichier (Read sans poppler) : son message d'échec était enregistré comme
-- transcription et résumé, et affiché comme un cours, partages compris. Ils repassent « À vérifier » (invisibles
-- des invités), sans ce faux texte, et Claude les relit (agent.consigne_lecture : pages en images).
DELETE FROM passages p USING documents d
 WHERE p.document_id = d.id AND d.statut IN ('classe', 'a_verifier') AND length(d.transcription) < 1500
   AND left(d.transcription, 500) ~* 'pdftoppm|poppler|n''a pas pu être lu|n''ai pas pu (le )?lire|impossible de lire|aucune transcription';
UPDATE documents SET statut = 'a_verifier', relire = true, resume = NULL, transcription = NULL, indexe_le = NULL,
       note = 'Claude n''avait pas pu ouvrir ce fichier (outil PDF manquant) : il va le relire.'
 WHERE statut IN ('classe', 'a_verifier') AND length(transcription) < 1500
   AND left(transcription, 500) ~* 'pdftoppm|poppler|n''a pas pu être lu|n''ai pas pu (le )?lire|impossible de lire|aucune transcription';
-- Prise de notes (notes.py) : à chaque compte ses notes, rattachées à une matière (niveau + matière), à un cours,
-- ou libres. Privées par défaut ; une note publique se lit par les autres comptes sur « Partagés », en lecture seule.
-- Pas de lien de propriété avec le cours : une note sur un cours partagé par un autre compte reste à son auteur.
CREATE TABLE IF NOT EXISTS notes (
    id           SERIAL PRIMARY KEY,
    compte_id    INT NOT NULL DEFAULT claunote_compte() REFERENCES comptes(id) ON DELETE CASCADE,
    titre        TEXT NOT NULL DEFAULT '',
    contenu      TEXT NOT NULL DEFAULT '',     -- Markdown
    niveau       TEXT,
    matiere      TEXT,
    document_id  INT REFERENCES documents(id) ON DELETE SET NULL,
    epinglee     BOOLEAN NOT NULL DEFAULT false,
    public       BOOLEAN NOT NULL DEFAULT false,
    archive_le   TIMESTAMPTZ,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    maj_le       TIMESTAMPTZ NOT NULL DEFAULT now(),
    recherche    tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('french', coalesce(titre, '')), 'A') ||
        setweight(to_tsvector('french', coalesce(matiere, '')), 'B') ||
        setweight(to_tsvector('french', coalesce(contenu, '')), 'C')
    ) STORED
);
CREATE INDEX IF NOT EXISTS notes_compte ON notes (compte_id, maj_le DESC);
CREATE INDEX IF NOT EXISTS notes_document ON notes (document_id) WHERE document_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS notes_recherche ON notes USING GIN (recherche);
GRANT SELECT, INSERT, UPDATE, DELETE ON notes TO claunote_compte;
GRANT USAGE, SELECT, UPDATE ON SEQUENCE notes_id_seq TO claunote_compte;
DROP TRIGGER IF EXISTS proprietaire ON notes;
CREATE TRIGGER proprietaire BEFORE INSERT ON notes FOR EACH ROW EXECUTE FUNCTION claunote_proprietaire();
ALTER TABLE notes ENABLE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = 'notes'
                   AND policyname = 'par_compte') THEN
        CREATE POLICY par_compte ON notes USING (compte_id = claunote_compte() OR claunote_tout())
            WITH CHECK (compte_id = claunote_compte() OR claunote_tout());
    END IF;
END $$;
DROP POLICY IF EXISTS partage ON notes;
CREATE POLICY partage ON notes FOR SELECT USING (claunote_partages() AND public AND archive_le IS NULL);

-- « kDrive seul » (kdrive_seul.py) : pièces jointes et notes rangées aussi sur kDrive. Un élément supprimé sur le
-- site (ou parti avec sa révision, sa campagne, son compte) part à la corbeille kDrive, comme un cours.
ALTER TABLE pieces_jointes ADD COLUMN IF NOT EXISTS kdrive_id BIGINT;    -- rangée sur kDrive : contenu vidé
ALTER TABLE pieces_jointes ALTER COLUMN contenu DROP NOT NULL;
ALTER TABLE notes ADD COLUMN IF NOT EXISTS kdrive_id BIGINT;             -- copie .md de la note sur kDrive
ALTER TABLE notes ADD COLUMN IF NOT EXISTS kdrive_copie_le TIMESTAMPTZ;  -- maj_le de la version copiée
CREATE OR REPLACE FUNCTION claunote_corbeille_kdrive() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = public AS $$
BEGIN
    IF OLD.kdrive_id IS NOT NULL THEN
        INSERT INTO kdrive_corbeille (kdrive_id) VALUES (OLD.kdrive_id) ON CONFLICT DO NOTHING;
    END IF;
    RETURN OLD;
END $$;
DROP TRIGGER IF EXISTS corbeille_kdrive ON pieces_jointes;
CREATE TRIGGER corbeille_kdrive AFTER DELETE ON pieces_jointes FOR EACH ROW EXECUTE FUNCTION claunote_corbeille_kdrive();
DROP TRIGGER IF EXISTS corbeille_kdrive ON notes;
CREATE TRIGGER corbeille_kdrive AFTER DELETE ON notes FOR EACH ROW EXECUTE FUNCTION claunote_corbeille_kdrive();

-- Historique des notes (notes.py, page /notes/{id}/historique) : l'état d'une note est gardé AVANT chaque changement
-- qui compte, par la base elle-même (rien ne peut l'oublier : éditeur, extraits d'articles, retour en arrière…).
-- L'enregistrement automatique écrit toutes les quelques secondes : on ne garde pas chaque frappe mais la fin de
-- chaque séance d'écriture (reprise après 5 min de pause), un point toutes les 20 min d'une longue séance, et l'état
-- d'avant tout gros changement (collage, grand effacement) ou d'avant un retour en arrière. Aucun plafond de nombre :
-- le worker éclaircit seulement les vieilles versions (db.eclaircir_versions_notes).
CREATE TABLE IF NOT EXISTS notes_versions (
    id        BIGSERIAL PRIMARY KEY,
    note_id   INT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    compte_id INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    titre     TEXT NOT NULL DEFAULT '',
    contenu   TEXT NOT NULL DEFAULT '',
    le        TIMESTAMPTZ NOT NULL,                      -- date de cet état (maj_le de la note à ce moment-là)
    garde_le  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    raison    TEXT NOT NULL DEFAULT 'seance'             -- seance | point | gros_changement | avant_retour
);
CREATE INDEX IF NOT EXISTS notes_versions_note ON notes_versions (note_id, le DESC);
GRANT SELECT ON notes_versions TO claunote_compte;
ALTER TABLE notes_versions ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS par_compte ON notes_versions;
CREATE POLICY par_compte ON notes_versions FOR SELECT USING (compte_id = claunote_compte() OR claunote_tout());
CREATE OR REPLACE FUNCTION claunote_version_note() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = public AS $$
DECLARE derniere TIMESTAMPTZ; raison TEXT := nullif(current_setting('claunote.version_raison', true), '');
BEGIN
    IF NEW.titre IS NOT DISTINCT FROM OLD.titre AND NEW.contenu IS NOT DISTINCT FROM OLD.contenu THEN
        RETURN NEW;
    END IF;
    IF btrim(OLD.titre) = '' AND btrim(OLD.contenu) = '' THEN
        RETURN NEW;                                      -- note encore vide : rien à garder
    END IF;
    SELECT max(garde_le) INTO derniere FROM notes_versions WHERE note_id = OLD.id;
    IF raison IS NULL THEN
        IF clock_timestamp() - OLD.maj_le >= interval '5 minutes' THEN
            raison := 'seance';                          -- reprise après une pause : la fin de la séance d'avant
        ELSIF abs(length(NEW.contenu) - length(OLD.contenu)) > greatest(300, length(OLD.contenu) / 3) THEN
            raison := 'gros_changement';                 -- gros collage ou grand effacement d'un coup
        ELSIF clock_timestamp() - coalesce(derniere, OLD.cree_le) >= interval '20 minutes' THEN
            raison := 'point';                           -- longue séance : un point toutes les 20 min
        END IF;
    END IF;
    IF raison IS NOT NULL THEN
        INSERT INTO notes_versions (note_id, compte_id, titre, contenu, le, raison)
        VALUES (OLD.id, OLD.compte_id, OLD.titre, OLD.contenu, OLD.maj_le, raison);
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS version ON notes;
CREATE TRIGGER version BEFORE UPDATE OF titre, contenu ON notes FOR EACH ROW EXECUTE FUNCTION claunote_version_note();

-- Santé de la VM (sante.py) : une mesure par minute (worker) et les temps de réponse des pages (site), par fenêtre
-- de 5 min et par page ; 14 jours gardés. Lus et écrits seulement par le travail interne, jamais au nom d'un compte.
CREATE TABLE IF NOT EXISTS sante_mesures (
    le             TIMESTAMPTZ PRIMARY KEY DEFAULT now(),
    cpu            REAL,              -- % du processeur de la VM sur la dernière minute
    ram_pct        REAL,              -- % de la mémoire occupée (hors cache que Linux rend à la demande)
    ram_mo         INT,
    ram_total_mo   INT,
    swap_mo        INT,
    charge         REAL,              -- charge moyenne sur 1 min, par cœur
    disque_libre_go REAL,
    base_mo        REAL
);
CREATE TABLE IF NOT EXISTS sante_pages (
    le          TIMESTAMPTZ NOT NULL,  -- début de la fenêtre de 5 min
    chemin      TEXT NOT NULL,         -- route (« /cours/{doc_id} »), jamais l'adresse réelle
    n           INT NOT NULL,
    moyenne_ms  REAL NOT NULL,
    p95_ms      REAL NOT NULL,
    max_ms      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sante_pages_le ON sante_pages (le);
REVOKE ALL ON sante_mesures, sante_pages FROM claunote_compte;
-- Double authentification (verrou.py) : code d'une appli 2FA (TOTP). Admins : obligatoire à la connexion et au
-- cadenas de l'administration ; autres comptes : à la connexion, au choix (ou exigée par l'admin). Configurée une
-- fois (QR code) ; ensuite réinitialisée sur la VM (python -m claunote.totp), ou par l'admin pour un invité.
-- Nom « totp_admin » d'origine gardé (une seule ligne par compte, admin ou non).
CREATE TABLE IF NOT EXISTS totp_admin (
    compte_id     INT PRIMARY KEY REFERENCES comptes(id) ON DELETE CASCADE,
    secret        TEXT NOT NULL,                       -- chiffré (clé du volume secrets, comme les réglages)
    actif         BOOLEAN NOT NULL DEFAULT false,      -- false : QR code affiché, pas encore confirmé par un code
    dernier_pas   BIGINT NOT NULL DEFAULT 0,           -- dernier code accepté (pas de 30 s) : jamais deux fois
    echecs        INT NOT NULL DEFAULT 0,              -- erreurs d'affilée (remis à 0 par un bon code)
    bloque_jusqu  TIMESTAMPTZ,
    change_le     TIMESTAMPTZ NOT NULL DEFAULT now()
);
REVOKE ALL ON totp_admin FROM claunote_compte;
-- Mode duel (duel.py) : quiz en temps réel entre deux comptes. Les questions sont COPIÉES depuis le quiz (l'adversaire
-- ne lit rien d'autre du compte qui défie). Lu et écrit seulement par le site sans compte (db.sans_compte), avec la
-- vérification explicite des deux joueurs : jamais au nom d'un compte, donc hors de la row-level security.
CREATE TABLE IF NOT EXISTS duels (
    id             SERIAL PRIMARY KEY,
    createur_id    INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    adversaire_id  INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    revision_id    INT REFERENCES revisions(id) ON DELETE SET NULL,
    sujet          TEXT NOT NULL,
    questions      JSONB NOT NULL,                  -- [{question, choix, reponse, explication, schema?}]
    duree          INT NOT NULL,                    -- secondes par question
    statut         TEXT NOT NULL DEFAULT 'invite',  -- invite, pret, en_cours, fini, refuse, annule, expire
    debut_ms       BIGINT,                          -- départ du décompte (epoch, ms)
    reponses       JSONB NOT NULL DEFAULT '{}',     -- {"<compte>": {"<question>": {"choix": n, "le": epoch ms}}}
    presence       JSONB NOT NULL DEFAULT '{}',     -- {"<compte>": epoch ms de la dernière visite de la page}
    cree_le        TIMESTAMPTZ NOT NULL DEFAULT now(),
    fini_le        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS duels_createur ON duels (createur_id, cree_le DESC);
CREATE INDEX IF NOT EXISTS duels_adversaire ON duels (adversaire_id, cree_le DESC);
REVOKE ALL ON duels FROM claunote_compte;

-- Recherche globale (recherche.py) : une barre pour les cours, les notes, les révisions et les Actualités, par les
-- mots et par le sens. Les vecteurs des notes, révisions et articles récents vivent dans des tables à part (pas une
-- colonne de plus : les nombreux « SELECT r.* / a.* » du site liraient ~9 Ko de vecteur par ligne). Ils partent avec
-- leur élément (ON DELETE CASCADE). Le site lit les vecteurs de notes et de révisions sous la règle de la note ou de la
-- révision (politique : l'élément est visible pour ce compte) ; ceux des articles seulement en propriétaire.
CREATE INDEX IF NOT EXISTS revisions_recherche ON revisions USING GIN ((
    setweight(to_tsvector('french', coalesce(sujet, '')), 'A') ||
    setweight(to_tsvector('french', left(coalesce(contenu, ''), 200000)), 'C')));
DO $$ BEGIN
    CREATE TABLE IF NOT EXISTS sens_notes (
        note_id    INT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
        empreinte  TEXT NOT NULL,                -- md5 du texte vectorisé : recalculé quand la note change
        vecteur    vector(768) NOT NULL);
    CREATE TABLE IF NOT EXISTS sens_revisions (
        revision_id INT PRIMARY KEY REFERENCES revisions(id) ON DELETE CASCADE,
        empreinte   TEXT NOT NULL,
        vecteur     vector(768) NOT NULL);
    CREATE TABLE IF NOT EXISTS sens_articles (
        article_id INT PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
        compte_id  INT,                          -- copié de l'article : le filtre du compte reste dans l'index
        publie_le  TIMESTAMPTZ NOT NULL,
        empreinte  TEXT NOT NULL,                -- même texte dans un fil en miroir : vecteur recopié, pas recalculé
        vecteur    vector(768) NOT NULL);
    CREATE INDEX IF NOT EXISTS sens_articles_empreinte ON sens_articles (empreinte);
    CREATE INDEX IF NOT EXISTS sens_articles_publie ON sens_articles (publie_le);
    CREATE INDEX IF NOT EXISTS sens_articles_vecteur ON sens_articles USING hnsw (vecteur vector_cosine_ops);
    GRANT SELECT ON sens_notes, sens_revisions TO claunote_compte;
    REVOKE ALL ON sens_articles FROM claunote_compte;
    ALTER TABLE sens_notes ENABLE ROW LEVEL SECURITY;
    ALTER TABLE sens_revisions ENABLE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS visible ON sens_notes;
    CREATE POLICY visible ON sens_notes FOR SELECT USING (EXISTS (SELECT 1 FROM notes n WHERE n.id = note_id));
    DROP POLICY IF EXISTS visible ON sens_revisions;
    CREATE POLICY visible ON sens_revisions FOR SELECT USING (EXISTS (SELECT 1 FROM revisions r WHERE r.id = revision_id));
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'pgvector indisponible : recherche globale par les mots seulement (%)', SQLERRM;
END $$;

-- Mémoire perso de l'IA (memoire.py) : ce que Claunote retient de chaque élève. Privée : seul son compte la lit,
-- même « Tout voir » de l'admin ne la montre pas (pas de claunote_tout() dans la règle).
CREATE TABLE IF NOT EXISTS souvenirs (
    id         SERIAL PRIMARY KEY,
    compte_id  INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    cle        TEXT NOT NULL,                  -- d'où il vient : carte:12, quiz:5:3, style:simple, moi:<empreinte>…
    genre      TEXT NOT NULL,                  -- difficulte, erreur, preference, acquis
    texte      TEXT NOT NULL DEFAULT '',
    matiere    TEXT,
    source     TEXT NOT NULL,                  -- cartes, quiz, oral, copie, question, moi
    poids      INT NOT NULL DEFAULT 1,         -- combien de fois c'est revenu
    epingle    BOOLEAN NOT NULL DEFAULT false,
    oublie     BOOLEAN NOT NULL DEFAULT false, -- effacé par l'élève : texte vidé, ne revient pas
    cree_le    TIMESTAMPTZ NOT NULL DEFAULT now(),
    maj_le     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (compte_id, cle)
);
GRANT SELECT, INSERT, UPDATE, DELETE ON souvenirs TO claunote_compte;
GRANT USAGE, SELECT, UPDATE ON SEQUENCE souvenirs_id_seq TO claunote_compte;
ALTER TABLE souvenirs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS par_compte ON souvenirs;
CREATE POLICY par_compte ON souvenirs USING (compte_id = claunote_compte()) WITH CHECK (compte_id = claunote_compte());

-- « Récemment supprimés » (supprimes.py) : une note, une fiche, une campagne ou une conversation supprimée est gardée
-- 30 jours (comme sur iPhone) avec tout ce qui partait avec elle, pour « Annuler » juste après ou la restaurer plus tard.
CREATE TABLE IF NOT EXISTS supprimes (
    id         BIGSERIAL PRIMARY KEY,
    compte_id  INT NOT NULL DEFAULT claunote_compte() REFERENCES comptes(id) ON DELETE CASCADE,
    genre      TEXT NOT NULL,                  -- note, revision, campagne, conversation
    titre      TEXT NOT NULL DEFAULT '',
    lignes     JSONB NOT NULL,                 -- [{"table": …, "ligne": {…}}] : l'élément et ce qui partait avec lui
    liens      JSONB NOT NULL DEFAULT '[]',    -- références remises à vide par la suppression, à reposer
    kdrive     BIGINT[] NOT NULL DEFAULT '{}', -- fichiers kDrive retenus hors de la corbeille kDrive pendant 30 jours
    le         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS supprimes_compte ON supprimes (compte_id, le DESC);
-- Pas de UPDATE : ce qui est gardé ne se modifie pas (la restauration le remet tel que la base l'a donné)
REVOKE UPDATE ON supprimes FROM claunote_compte;
GRANT SELECT, INSERT, DELETE ON supprimes TO claunote_compte;
GRANT USAGE, SELECT, UPDATE ON SEQUENCE supprimes_id_seq TO claunote_compte;
ALTER TABLE supprimes ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS par_compte ON supprimes;
CREATE POLICY par_compte ON supprimes USING (compte_id = claunote_compte() OR claunote_tout())
    WITH CHECK (compte_id = claunote_compte() OR claunote_tout());

-- Erreurs du site et du worker regroupées par sorte (erreurs.py, page Serveur › Erreurs) : admin seul, jamais au rôle
-- des comptes. Une ligne par empreinte ; erreurs_fois garde chaque occurrence 7 jours (« 3 fois en 1 h », courbe 24 h).
CREATE TABLE IF NOT EXISTS erreurs (
    empreinte  TEXT PRIMARY KEY,
    source     TEXT NOT NULL,                   -- site, worker
    genre      TEXT NOT NULL DEFAULT 'bug',     -- bug, panne (service extérieur : réseau, kDrive, Claude)
    type       TEXT NOT NULL,
    message    TEXT NOT NULL DEFAULT '',
    lieu       TEXT NOT NULL DEFAULT '',        -- dernière fonction de Claunote traversée
    contexte   TEXT NOT NULL DEFAULT '',        -- page ou étape du worker
    pile       TEXT NOT NULL DEFAULT '',
    nb         INT NOT NULL DEFAULT 0,
    premiere   TIMESTAMPTZ NOT NULL DEFAULT now(),
    derniere   TIMESTAMPTZ NOT NULL DEFAULT now(),
    compte_id  INT,
    resolue_le TIMESTAMPTZ,
    revenue    BOOLEAN NOT NULL DEFAULT false,  -- marquée résolue, puis revenue
    alerte_le  TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS erreurs_fois (
    empreinte  TEXT NOT NULL REFERENCES erreurs(empreinte) ON DELETE CASCADE,
    le         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS erreurs_fois_empreinte ON erreurs_fois (empreinte, le DESC);
CREATE INDEX IF NOT EXISTS erreurs_derniere ON erreurs (derniere DESC);
REVOKE ALL ON erreurs, erreurs_fois FROM claunote_compte;
DELETE FROM erreurs_fois WHERE le < now() - interval '7 days';
DELETE FROM erreurs WHERE derniere < now() - interval '90 days';
