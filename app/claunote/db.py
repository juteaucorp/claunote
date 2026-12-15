"""Accès PostgreSQL : documents analysés + petit état partagé site/worker."""
import atexit
import contextvars
import datetime as dt
import os
import re
import secrets
import threading
import time
import weakref
from contextlib import contextmanager, nullcontext

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from psycopg import sql
from psycopg.types.json import Jsonb

from claunote import jsonrapide

jsonrapide.installer_psycopg()   # colonnes json/jsonb lues et écrites par orjson

SCHEMA = """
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
"""

# Garde-fou des documents personnels et découpage des gros scans (sensible.py, decoupage.py)
SCHEMA += """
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
"""

# « Demander » : questions posées dans un chat (question.py)
SCHEMA += """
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
"""

# Actualités : flux RSS, sujets suivis, articles triés par l'IA (actualites.py)
SCHEMA += """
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
"""

# « kDrive seul » (kdrive_seul.py) : pièces jointes et notes rangées aussi sur kDrive. Un élément supprimé sur le
# site (ou parti avec sa révision, sa campagne, son compte) part à la corbeille kDrive, comme un cours.
SCHEMA += """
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
"""

# Historique des notes (notes.py, page /notes/{id}/historique) : l'état d'une note est gardé AVANT chaque changement
# qui compte, par la base elle-même (rien ne peut l'oublier : éditeur, extraits d'articles, retour en arrière…).
# L'enregistrement automatique écrit toutes les quelques secondes : on ne garde pas chaque frappe mais la fin de
# chaque séance d'écriture (reprise après 5 min de pause), un point toutes les 20 min d'une longue séance, et l'état
# d'avant tout gros changement (collage, grand effacement) ou d'avant un retour en arrière. Aucun plafond de nombre :
# le worker éclaircit seulement les vieilles versions (db.eclaircir_versions_notes).
SCHEMA += """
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
"""

# Santé de la VM (sante.py) : une mesure par minute (worker) et les temps de réponse des pages (site), par fenêtre
# de 5 min et par page ; 14 jours gardés. Lus et écrits seulement par le travail interne, jamais au nom d'un compte.
SCHEMA += """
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
"""

# Recherche globale (recherche.py) : une barre pour les cours, les notes, les révisions et les Actualités, par les
# mots et par le sens. Les vecteurs des notes, révisions et articles récents vivent dans des tables à part (pas une
# colonne de plus : les nombreux « SELECT r.* / a.* » du site liraient ~9 Ko de vecteur par ligne). Ils partent avec
# leur élément (ON DELETE CASCADE). Le site lit les vecteurs de notes et de révisions sous la règle de la note ou de la
# révision (politique : l'élément est visible pour ce compte) ; ceux des articles seulement en propriétaire.
SCHEMA += """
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
"""

# Mémoire perso de l'IA (memoire.py) : ce que Claunote retient de chaque élève. Privée : seul son compte la lit,
# même « Tout voir » de l'admin ne la montre pas (pas de claunote_tout() dans la règle).
SCHEMA += """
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
"""

# « Récemment supprimés » (supprimes.py) : une note, une fiche, une campagne ou une conversation supprimée est gardée
# 30 jours (comme sur iPhone) avec tout ce qui partait avec elle, pour « Annuler » juste après ou la restaurer plus tard.
SCHEMA += """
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
"""

# Erreurs du site et du worker regroupées par sorte (erreurs.py, page Serveur › Erreurs) : admin seul, jamais au rôle
# des comptes. Une ligne par empreinte ; erreurs_fois garde chaque occurrence 7 jours (« 3 fois en 1 h », courbe 24 h).
SCHEMA += """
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
"""

CHAMPS = {"nom", "statut", "titre", "niveau", "matiere", "type", "chapitre", "date_doc",
          "mots_cles", "resume", "transcription", "confiance", "erreur", "kdrive_md_id", "origine", "note",
          "variante_kdrive_id", "variante_nom", "essais", "modele", "avis", "relire", "a_ranger",
          "tags", "tags_le", "tags_manuels"}


# Requêtes à morceaux (A3) : jamais de f-string ni de concaténation de texte dans une requête. Le gabarit est écrit
# dans le code ; les morceaux sont des sql.SQL de constantes du code, des sql.Identifier (noms de colonnes ou de tables
# vérifiés contre une liste) ou des sql.Literal. tests/test_requetes_sures.py refuse toute autre forme.
def _q(gabarit: str, **morceaux) -> sql.Composed:
    return sql.SQL(gabarit).format(**morceaux)


def _colonnes(cles, modele: str = "{} = %s", sep: str = ", ") -> sql.Composed:
    """« a = %s, b = %s » (ou un autre modèle) avec des noms de colonnes cités : sql.Identifier, jamais du texte."""
    return sql.SQL(sep).join(sql.SQL(modele).format(sql.Identifier(k)) for k in cles)


def _et(conditions) -> sql.Composed:
    """Conditions (déjà sql.SQL/Composed) jointes par AND."""
    return sql.SQL(" AND ").join(conditions)


_VIDE = sql.SQL("")


_pool: ConnectionPool | None = None
_verrou = threading.Lock()
_rendues: dict[int, float] = {}   # connexion → moment où elle est revenue dans le pool
VERIFIER_APRES = 30.0             # secondes de repos avant de revérifier une connexion


def _rendue(conn):
    _rendues[id(conn)] = time.monotonic()


def _verifier(conn):
    """Un aller-retour de vérification seulement pour une connexion restée au repos (base redémarrée,
    coupure réseau) : pas avant chacune des dizaines de requêtes d'une page."""
    if time.monotonic() - _rendues.get(id(conn), 0.0) > VERIFIER_APRES:
        ConnectionPool.check_connection(conn)


# Compte pour lequel on travaille : (id, tout voir). None : le worker, le démarrage, les pages sans connexion,
# qui voient tout. Posé par le site à chaque requête connectée et par le worker le temps d'un travail.
_compte: contextvars.ContextVar[tuple[int, bool] | None] = contextvars.ContextVar("compte", default=None)
_partages: contextvars.ContextVar[bool] = contextvars.ContextVar("partages", default=False)
# « Voir en tant que » (apercu.py) : les requêtes faites au nom du compte regardé ne peuvent rien écrire
_lecture_seule: contextvars.ContextVar[bool] = contextvars.ContextVar("lecture_seule", default=False)
_etat_connexion: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()   # connexion → contexte déjà posé


@contextmanager
def pour_compte(compte_id: int | None, tout_voir: bool = False):
    """Le temps du bloc, la base ne montre (et ne laisse écrire) que les données de ce compte."""
    jeton = _compte.set((int(compte_id), bool(tout_voir)) if compte_id is not None else None)
    try:
        yield
    finally:
        _compte.reset(jeton)


def sans_compte():
    """Le temps du bloc, toutes les données (travail interne : connexion, alertes, comptes)."""
    return pour_compte(None)


def compte_actuel() -> int | None:
    ctx = _compte.get()
    return ctx[0] if ctx else None


@contextmanager
def partages():
    """Le temps du bloc, la base montre en plus, en lecture seule, ce que les autres comptes ont rendu public."""
    jeton = _partages.set(True)
    try:
        yield
    finally:
        _partages.reset(jeton)


@contextmanager
def lecture_seule():
    """Le temps du bloc, la base refuse toute écriture faite au nom du compte (pas le travail interne sans compte)."""
    jeton = _lecture_seule.set(True)
    try:
        yield
    finally:
        _lecture_seule.reset(jeton)


def en_lecture_seule() -> bool:
    return _lecture_seule.get() and _compte.get() is not None


def _appliquer_compte(conn):
    voulu = _compte.get()
    if voulu is not None:
        voulu = (*voulu, _partages.get(), _lecture_seule.get())
    if _etat_connexion.get(conn, ()) == voulu:
        return
    if voulu is None:
        conn.execute("RESET ROLE; RESET claunote.compte; RESET claunote.tout; RESET claunote.partages; "
                     "RESET default_transaction_read_only")
    else:
        # Entiers uniquement (jamais de texte venu d'une requête) : pas d'injection possible
        conn.execute(_q("SET ROLE claunote_compte; SET claunote.compte = {compte}; "
                        "SET claunote.tout = {tout}; SET claunote.partages = {partages}; "
                        "SET default_transaction_read_only = {lecture}",
                        compte=sql.Literal(str(int(voulu[0]))), tout=sql.Literal("1" if voulu[1] else "0"),
                        partages=sql.Literal("1" if voulu[2] else "0"), lecture=sql.SQL("on" if voulu[3] else "off")))
    _etat_connexion[conn] = voulu


@contextmanager
def connect():
    """Connexion prise dans un pool : en ouvrir une coûte ~10 ms (authentification), et une page en fait plusieurs."""
    global _pool
    if _pool is None:
        with _verrou:
            if _pool is None:
                # jit=off : la compilation LLVM de PostgreSQL (activée par défaut dans l'image pgvector) se déclenche sur
                # les requêtes estimées chères (comptes des sources, recherches) et coûte 50 à 300 ms à chacune pour
                # des requêtes qui en durent quelques-unes : jamais rentable pour un site, encore moins sur 4 vCPU
                _pool = ConnectionPool(os.environ["DATABASE_URL"], min_size=1, max_size=12, open=True,
                                       kwargs={"row_factory": dict_row, "autocommit": True, "options": "-c jit=off"},
                                       check=_verifier, reset=_rendue)
    with _pool.connection() as c:
        _appliquer_compte(c)
        yield c


def fermer():
    """À la sortie : sans ça, le pool attend 5 s par connexion ouverte (arrêt du worker ralenti)."""
    if _pool is not None:
        _pool.close()


atexit.register(fermer)


def init():
    with sans_compte(), connect() as c:
        c.execute(SCHEMA)


def creer(kdrive_id: int, nom: str) -> int:
    with connect() as c:
        return c.execute(
            "INSERT INTO documents (kdrive_id, nom) VALUES (%s, %s) "
            "ON CONFLICT (kdrive_id) DO UPDATE SET nom = EXCLUDED.nom RETURNING id",
            (kdrive_id, nom)).fetchone()["id"]


def maj(doc_id: int, **champs):
    inconnus = set(champs) - CHAMPS
    if inconnus:
        raise ValueError(f"champs inconnus : {inconnus}")
    cols = _colonnes(champs)
    with connect() as c:
        c.execute(_q("UPDATE documents SET {cols}, maj_le = now() WHERE id = %s", cols=cols), (*champs.values(), doc_id))


def document(doc_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE id = %s", (doc_id,)).fetchone()


def bibliotheque():
    """Nombre de documents classés par niveau / matière / type."""
    with connect() as c:
        return c.execute(
            "SELECT niveau, matiere, type, count(*) AS n FROM documents WHERE statut = 'classe' "
            "GROUP BY niveau, matiere, type ORDER BY matiere, type").fetchall()


def liste(niveau: str, matiere: str, type_: str = "", tag: str = ""):
    """Cours classés d'une matière : d'un type (vide : tous), et d'un tag s'il est donné."""
    with connect() as c:
        return c.execute(
            "SELECT id, titre, nom, chapitre, date_doc, type, tags FROM documents "
            "WHERE statut = 'classe' AND niveau = %(niveau)s AND matiere = %(matiere)s "
            "AND (%(type)s = '' OR type = %(type)s) AND (%(tag)s = '' OR tags @> ARRAY[%(tag)s]) "
            "ORDER BY date_doc DESC NULLS LAST, cree_le DESC",
            {"niveau": niveau, "matiere": matiere, "type": type_ or "", "tag": tag or ""}).fetchall()


# --- Tags des cours (tags.py) --------------------------------------------------

def tags_matiere(niveau: str | None, matiere: str, type_: str = "") -> list[dict]:
    """Tags d'une matière (cours classés du compte, ou visibles avec partages()), les plus utilisés d'abord."""
    with connect() as c:
        return c.execute(
            """SELECT t AS tag, count(*) AS n FROM documents, unnest(tags) AS t
               WHERE statut = 'classe' AND niveau IS NOT DISTINCT FROM %(niveau)s AND matiere = %(matiere)s
                 AND (%(type)s = '' OR type = %(type)s)
               GROUP BY t ORDER BY n DESC, lower(t)""",
            {"niveau": niveau, "matiere": matiere, "type": type_ or ""}).fetchall()


def matieres_avec_tags() -> dict[tuple, int]:
    """(année, matière) → nombre de tags différents, pour le lien « Tags » de la page Cours."""
    with connect() as c:
        return {(r["niveau"], r["matiere"]): r["n"] for r in c.execute(
            """SELECT niveau, matiere, count(DISTINCT t) AS n FROM documents, unnest(tags) AS t
               WHERE statut = 'classe' GROUP BY niveau, matiere""").fetchall()}


def tags_du_compte() -> list[str]:
    """Tous les tags du compte, pour les reconnaître dans une question posée sans matière."""
    with connect() as c:
        return [r["t"] for r in c.execute(
            _q("SELECT DISTINCT t FROM documents, unnest(tags) AS t WHERE statut = 'classe' AND {compte}",
               compte=_du_compte("documents"))
        ).fetchall()]


def poser_tags(doc_id: int, tags: list[str], manuel: bool = True) -> bool:
    """Tags d'un cours. À la main : l'IA ne les remplacera plus. Faux si le cours n'est pas à ce compte."""
    with connect() as c:
        r = c.execute("UPDATE documents SET tags = %s, tags_le = now(), tags_manuels = %s, maj_le = now() "
                      "WHERE id = %s AND (claunote_compte() IS NULL OR compte_id = claunote_compte()) RETURNING id",
                      (tags, manuel, doc_id)).fetchone()
        return r is not None


def renommer_tag(niveau: str | None, matiere: str, ancien: str, nouveau: str | None) -> int:
    """Renomme (ou fusionne avec un tag existant, ou retire si `nouveau` est vide) un tag dans toute une matière,
    ses cours à lui seulement. Renvoie le nombre de cours touchés."""
    with connect() as c:
        rows = c.execute(
            """SELECT id, tags FROM documents
               WHERE statut = 'classe' AND niveau IS NOT DISTINCT FROM %s AND matiere = %s AND tags @> ARRAY[%s]
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())""",
            (niveau, matiere, ancien)).fetchall()
        for r in rows:
            garde, vus = [], set()
            for t in r["tags"]:
                t = (nouveau or None) if t == ancien else t
                if t and t.lower() not in vus:
                    vus.add(t.lower())
                    garde.append(t)
            c.execute("UPDATE documents SET tags = %s, maj_le = now() WHERE id = %s", (garde, r["id"]))
        return len(rows)


def reproposer_tags(niveau: str | None, matiere: str) -> int:
    """« Reproposer par l'IA » : les cours de la matière dont les tags n'ont pas été choisis à la main repassent
    dans la file du worker (leurs tags actuels restent affichés d'ici là)."""
    with connect() as c:
        return c.execute(
            """UPDATE documents SET tags_le = NULL WHERE statut = 'classe' AND NOT tags_manuels
                 AND niveau IS NOT DISTINCT FROM %s AND matiere = %s
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())""",
            (niveau, matiere)).rowcount


def nb_sans_tags(niveau: str | None, matiere: str) -> int:
    with connect() as c:
        return c.execute(
            """SELECT count(*) AS n FROM documents WHERE statut = 'classe' AND tags_le IS NULL
                 AND niveau IS NOT DISTINCT FROM %s AND matiere = %s
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())""",
            (niveau, matiere)).fetchone()["n"]


def matieres_a_etiqueter(limite: int = 20) -> list[dict]:
    """Travail interne (worker) : (compte, année, matière) qui ont des cours classés jamais passés par l'IA."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT compte_id, niveau, matiere, count(*) AS n FROM documents
               WHERE statut = 'classe' AND tags_le IS NULL AND matiere IS NOT NULL
               GROUP BY compte_id, niveau, matiere ORDER BY min(maj_le) LIMIT %s""", (limite,)).fetchall()


def cours_a_etiqueter(niveau: str | None, matiere: str, limite: int) -> list[dict]:
    """Cours du compte en cours encore sans passage de l'IA, sans leur transcription (l'IA lit titre et résumé)."""
    with connect() as c:
        return c.execute(
            """SELECT id, nom, titre, chapitre, type, mots_cles, resume FROM documents
               WHERE statut = 'classe' AND tags_le IS NULL AND niveau IS NOT DISTINCT FROM %s AND matiere = %s
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())
               ORDER BY id LIMIT %s""", (niveau, matiere, limite)).fetchall()


def tags_proposes(tags: dict[int, list[str]], ids: list[int]):
    """Réponse de l'IA : chaque cours du lot est marqué passé (même sans tag trouvé : pas redemandé en boucle) ;
    un cours dont les tags ont été choisis à la main entre-temps les garde."""
    with connect() as c:
        for i in ids:
            if i in tags:
                c.execute("UPDATE documents SET tags = %s, tags_le = now() WHERE id = %s AND NOT tags_manuels",
                          (tags[i], i))
            else:
                c.execute("UPDATE documents SET tags_le = now() WHERE id = %s", (i,))


def _documents_trouves(c, q: str) -> list[int] | None:
    """Documents dont le texte contient la recherche, tous comptes confondus, trouvés par l'index (sans la règle) ;
    None pour le travail interne (déjà sans règle). La requête qui suit, sous la règle du compte, ne garde que ce
    qu'il peut lire (ses cours et les partages) : sous la règle, la base relisait le texte de chaque cours."""
    if _compte.get() is None:
        return None
    with _ids_sans_rls(c):
        ids = [r["id"] for r in c.execute("SELECT id FROM documents WHERE recherche @@ websearch_to_tsquery('french', %s) "
                                          "LIMIT %s", (q, DOCUMENTS_TROUVES_MAX + 1)).fetchall()]
    # Mot présent presque partout : lire la table sous la règle reste le plus court (rien n'est limité, tout est montré)
    return None if len(ids) > DOCUMENTS_TROUVES_MAX else ids


DOCUMENTS_TROUVES_MAX = 500   # au-delà, la recherche passe par la lecture de la table (index inutile)


def recherche(q: str, limite: int = 30, decalage: int = 0):
    with connect() as c:
        ids = _documents_trouves(c, q)
        return c.execute(
            _q("""SELECT id, titre, nom, niveau, matiere, type, statut, compte_id, tags,
                      ts_headline('french', coalesce(transcription, ''), requete,
                                  'MaxFragments=2, MaxWords=25, MinWords=8') AS extrait
               FROM documents, websearch_to_tsquery('french', %s) AS requete
               WHERE recherche @@ requete{ids}
               ORDER BY ts_rank(recherche, requete) DESC, id DESC LIMIT %s OFFSET %s""", ids=sql.SQL(" AND id = ANY(%s)" if ids is not None else "")),
            (q, *([ids] if ids is not None else []), limite, decalage)).fetchall()


def recherche_total(q: str) -> int:
    """Combien de documents contiennent tous les mots (la page n'en montre qu'une partie à la fois)."""
    with connect() as c:
        ids = _documents_trouves(c, q)
        return c.execute(_q("SELECT count(*) AS n FROM documents WHERE recherche @@ websearch_to_tsquery('french', %s){ids}",
                            ids=sql.SQL(" AND id = ANY(%s)" if ids is not None else "")),
                         (q, *([ids] if ids is not None else []))).fetchone()["n"]


# Ce qui attend le compte connecté lui-même : même avec « Tout voir », l'admin ne range pas les dépôts des autres
A_MOI = "(claunote_compte() IS NULL OR compte_id = claunote_compte())"


def a_verifier(limite: int = 50):
    """Les plus anciens d'abord, par pages : sans la transcription (la page ne l'affiche pas, et elle peut
    peser plusieurs Mo pour des centaines de documents). `total` : combien il y en a en tout."""
    with connect() as c:
        return c.execute(
            _q("""SELECT id, nom, titre, statut, niveau, matiere, type, confiance, note, erreur, modele, origine, cree_le,
                      kdrive_id, count(*) OVER (PARTITION BY statut = 'erreur') AS total
               FROM documents WHERE statut IN ('a_verifier', 'erreur') AND {A_MOI} ORDER BY cree_le LIMIT %s""", A_MOI=sql.SQL(A_MOI)),
            (limite,)).fetchall()


def a_verifier_ailleurs() -> list[dict]:
    """« Tout voir » : combien attendent chez chaque autre compte (c'est à eux de les ranger)."""
    with connect() as c:
        return c.execute(
            """SELECT d.compte_id, coalesce(nullif(k.nom, ''), k.identifiant) AS qui, count(*) AS n
               FROM documents d JOIN comptes k ON k.id = d.compte_id
               WHERE d.statut IN ('a_verifier', 'erreur') AND d.compte_id IS DISTINCT FROM claunote_compte()
               GROUP BY d.compte_id, qui ORDER BY n DESC""").fetchall()


def nb_documents() -> int:
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM documents WHERE statut = 'classe'").fetchone()["n"]


def nb_a_verifier() -> int:
    with connect() as c:
        return c.execute(_q("SELECT count(*) AS n FROM documents WHERE statut IN ('a_verifier', 'erreur') "
                            "AND {A_MOI}", A_MOI=sql.SQL(A_MOI))).fetchone()["n"]


# --- Organiser (actions de masse) ---------------------------------------------

STATUTS = {"classe": "Classé", "a_verifier": "À vérifier", "hors_cours": "Hors cours", "reclasser": "Reclassement IA",
           "erreur": "Erreur", "nouveau": "En analyse"}
CHAMPS_MASSE = {"statut", "niveau", "matiere", "type"}
SANS_ANNEE = "-"


def _filtres(du=None, au=None, niveau: str = "", matiere: str = "", type_: str = "", statut: str = "",
             texte: str = "") -> tuple[sql.Composable, list]:
    """Clause WHERE des filtres de la page Organiser ; `du`/`au` portent sur la date d'ajout."""
    conditions, params = [], []
    for condition, valeur in (("cree_le >= %s", du), ("cree_le <= %s", au), ("matiere = %s", matiere or None),
                              ("type = %s", type_ or None), ("statut = %s", statut or None)):
        if valeur is not None:
            conditions.append(sql.SQL(condition))
            params.append(valeur)
    if niveau == SANS_ANNEE:
        conditions.append(sql.SQL("niveau IS NULL"))
    elif niveau:
        conditions.append(sql.SQL("niveau = %s"))
        params.append(niveau)
    if texte.strip():
        conditions.append(sql.SQL("(nom ILIKE %s OR titre ILIKE %s OR origine ILIKE %s)"))
        params += [f"%{texte.strip()}%"] * 3
    return (_et(conditions) if conditions else sql.SQL("true")), params


def organiser(filtres: dict, limite: int = 25, decalage: int = 0) -> tuple[list, int]:
    """Une page de documents filtrés, et le nombre total de résultats."""
    where, params = _filtres(**filtres)
    with connect() as c:
        total = c.execute(_q("SELECT count(*) AS n FROM documents WHERE {where}", where=where), params).fetchone()["n"]
        docs = c.execute(
            _q("""SELECT id, nom, titre, statut, niveau, matiere, type, origine, cree_le, a_ranger, erreur
                FROM documents WHERE {where} ORDER BY cree_le DESC, id DESC LIMIT %s OFFSET %s""", where=where),
            (*params, limite, decalage)).fetchall()
    return docs, total


def ids_filtres(filtres: dict) -> list[int]:
    """Tous les documents d'un filtre (« appliquer à tous les résultats »)."""
    where, params = _filtres(**filtres)
    with connect() as c:
        return [r["id"] for r in c.execute(_q("SELECT id FROM documents WHERE {where}", where=where), params).fetchall()]


def maj_masse(ids: list[int], **champs) -> int:
    """Change plusieurs documents d'un coup ; le worker les déplace ensuite dans kDrive."""
    inconnus = set(champs) - CHAMPS_MASSE
    if inconnus:
        raise ValueError(f"champs inconnus : {inconnus}")
    if not ids or not champs:
        return 0
    cols = _colonnes(champs)
    with connect() as c:
        # Un classement choisi à la main est sûr. Un document en analyse n'est pas touché ;
        # un document en erreur peut être classé à la main, mais pas par l'IA (pas de transcription).
        exclus = ["nouveau", "erreur"] if champs.get("statut") == "reclasser" else ["nouveau"]
        return c.execute(
            _q("""UPDATE documents SET {cols}, a_ranger = true, maj_le = now(),
                  confiance = CASE WHEN %s THEN 1.0 ELSE confiance END, note = NULL,
                  relire = relire AND NOT %s
                WHERE id = ANY(%s) AND NOT (statut = ANY(%s))""", cols=cols),
            (*champs.values(), champs.get("statut") != "reclasser", champs.get("statut") != "reclasser", ids,
             exclus)).rowcount


def completer_classement(ids: list[int]) -> int:
    """Après un changement de masse : un document complet devient classé, sinon à vérifier."""
    with connect() as c:
        return c.execute(
            """UPDATE documents SET statut = CASE WHEN niveau IS NOT NULL AND matiere IS NOT NULL
                                                   AND type IS NOT NULL THEN 'classe' ELSE 'a_verifier' END,
                                    erreur = NULL
               WHERE id = ANY(%s) AND statut IN ('classe', 'a_verifier', 'erreur')""", (ids,)).rowcount


def reessayer_erreurs() -> int:
    """Remet les documents en erreur du compte dans la file d'analyse (pas ceux des autres, même avec « Tout voir »)."""
    with connect() as c:
        return c.execute(_q("UPDATE documents SET statut = 'nouveau', erreur = NULL WHERE statut = 'erreur' "
                            "AND {A_MOI}", A_MOI=sql.SQL(A_MOI))).rowcount


def supprimer(doc_id: int):
    with connect() as c:
        c.execute("DELETE FROM documents WHERE id = %s", (doc_id,))


def mettre_a_la_corbeille(kdrive_ids: list[int]):
    """Fichiers kDrive à supprimer : le worker s'en charge, et réessaie tant que kDrive est en panne."""
    with connect() as c:
        for i in kdrive_ids:
            c.execute("INSERT INTO kdrive_corbeille (kdrive_id) VALUES (%s) ON CONFLICT DO NOTHING", (i,))


def corbeille(limite: int = 50) -> list[int]:
    with connect() as c:
        # le > now() : retenu par « Récemment supprimés » (supprimes.py) tant qu'on peut encore le restaurer
        return [r["kdrive_id"] for r in c.execute("SELECT kdrive_id FROM kdrive_corbeille WHERE le <= now() "
                                                  "ORDER BY le LIMIT %s",
                                                  (limite,)).fetchall()]


def corbeille_faite(kdrive_id: int):
    with connect() as c:
        c.execute("DELETE FROM kdrive_corbeille WHERE kdrive_id = %s", (kdrive_id,))


def a_reclasser(limite: int):
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE statut = 'reclasser' ORDER BY maj_le LIMIT %s",
                         (limite,)).fetchall()


def a_ranger():
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE a_ranger AND statut <> 'reclasser' ORDER BY id").fetchall()


def marquer_a_ranger(ids: list[int], valeur: bool = True):
    with connect() as c:
        c.execute("UPDATE documents SET a_ranger = %s WHERE id = ANY(%s)", (valeur, ids))


def hors_cours(limite: int | None = 100):
    with connect() as c:
        return c.execute("SELECT id, nom, titre, resume, date_doc, cree_le, origine, count(*) OVER () AS total "
                         "FROM documents WHERE statut = 'hors_cours' "
                         "ORDER BY date_doc DESC NULLS LAST, cree_le DESC LIMIT %s", (limite,)).fetchall()


def nb_hors_cours() -> int:
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM documents WHERE statut = 'hors_cours'").fetchone()["n"]


def matieres() -> list[str]:
    with connect() as c:
        rows = c.execute("SELECT DISTINCT matiere FROM documents WHERE matiere IS NOT NULL ORDER BY 1").fetchall()
        return [r["matiere"] for r in rows]


def matieres_par_annee() -> list[dict]:
    """Documents par année et matière (tous statuts sauf hors cours), pour repérer les doublons."""
    with connect() as c:
        return c.execute("SELECT niveau, matiere, count(*) AS n FROM documents WHERE niveau IS NOT NULL "
                         "AND matiere IS NOT NULL AND statut <> 'hors_cours' GROUP BY niveau, matiere "
                         "ORDER BY niveau, matiere").fetchall()


def matieres_distinctes() -> dict[str, set[frozenset]]:
    """{année: paires de noms de matières laissées telles quelles}."""
    with connect() as c:
        rows = c.execute("SELECT niveau, a, b FROM matieres_distinctes").fetchall()
    d: dict[str, set[frozenset]] = {}
    for r in rows:
        d.setdefault(r["niveau"], set()).add(frozenset((r["a"], r["b"])))
    return d


def garder_distinctes(niveau: str, noms: list[str]) -> int:
    """Ces matières de cette année restent séparées : plus de proposition de fusion entre elles."""
    noms = sorted(set(noms))
    paires = [(a, b) for i, a in enumerate(noms) for b in noms[i + 1:]]
    with connect() as c, c.transaction():
        for a, b in paires:
            c.execute("INSERT INTO matieres_distinctes (niveau, a, b) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (niveau, a, b))
    return len(paires)


def oublier_distinctes() -> int:
    with connect() as c:
        return c.execute("DELETE FROM matieres_distinctes").rowcount


def titres_par_matiere(par_matiere: int = 4) -> dict[tuple, list[str]]:
    """Quelques titres de cours par (année, matière), pour que l'IA comprenne ce que recouvre chaque nom."""
    with connect() as c:
        rows = c.execute(
            """SELECT niveau, matiere, titre FROM (
                 SELECT niveau, matiere, coalesce(titre, nom) AS titre,
                        row_number() OVER (PARTITION BY niveau, matiere ORDER BY cree_le DESC) AS rang
                 FROM documents WHERE niveau IS NOT NULL AND matiere IS NOT NULL AND statut <> 'hors_cours') t
               WHERE rang <= %s""", (par_matiere,)).fetchall()
    titres: dict[tuple, list[str]] = {}
    for r in rows:
        titres.setdefault((r["niveau"], r["matiere"]), []).append(r["titre"])
    return titres


def fusionner_matieres(niveau: str, anciennes: list[str], nouvelle: str) -> int:
    """Une seule matière pour une année : documents et révisions renommés ; le worker déplace les fichiers."""
    anciennes = [m for m in anciennes if m != nouvelle]
    if not anciennes:
        return 0
    with connect() as c, c.transaction():
        n = c.execute("""UPDATE documents SET matiere = %s, maj_le = now(), a_ranger = (statut = 'classe' OR a_ranger)
                         WHERE niveau = %s AND matiere = ANY(%s) AND statut <> 'nouveau'""",
                      (nouvelle, niveau, anciennes)).rowcount
        c.execute("UPDATE revisions SET matiere = %s WHERE niveau = %s AND matiere = ANY(%s)",
                  (nouvelle, niveau, anciennes))
        c.execute("UPDATE conversations SET matiere = %s WHERE niveau = %s AND matiere = ANY(%s)",
                  (nouvelle, niveau, anciennes))
        _poser_regles(c, niveau, anciennes, nouvelle)
        # Une matière publique le reste sous son nouveau nom
        c.execute("""INSERT INTO matieres_publiques (compte_id, niveau, matiere)
                     SELECT DISTINCT compte_id, niveau, %s FROM matieres_publiques WHERE niveau = %s AND matiere = ANY(%s)
                     ON CONFLICT DO NOTHING""", (nouvelle, niveau, anciennes))
        c.execute("DELETE FROM matieres_publiques WHERE niveau = %s AND matiere = ANY(%s)", (niveau, anciennes))
    return n


def _poser_regles(c, niveau: str, anciennes: list[str], nouvelle: str):
    """Les prochains documents nommés comme une ancienne matière iront dans la nouvelle (et les règles
    qui menaient à une ancienne mènent maintenant à la nouvelle)."""
    c.execute("UPDATE matieres_regles SET cible = %s, le = now() WHERE niveau = %s AND cible = ANY(%s)",
              (nouvelle, niveau, anciennes))
    for a in anciennes:
        c.execute("""INSERT INTO matieres_regles (niveau, source, cible) VALUES (%s, %s, %s)
                     ON CONFLICT (compte_id, niveau, source) DO UPDATE SET cible = EXCLUDED.cible, le = now()""",
                  (niveau, a, nouvelle))
    c.execute("DELETE FROM matieres_regles WHERE niveau = %s AND source = %s", (niveau, nouvelle))


def matieres_regles() -> dict[tuple, str]:
    """{(année, nom donné par l'IA): matière où le ranger}."""
    with connect() as c:
        return {(r["niveau"], r["source"]): r["cible"]
                for r in c.execute("SELECT niveau, source, cible FROM matieres_regles").fetchall()}


def regles_liste() -> list[dict]:
    with connect() as c:
        return c.execute("SELECT niveau, source, cible, le FROM matieres_regles ORDER BY niveau, cible, source").fetchall()


def supprimer_regle(niveau: str, source: str) -> int:
    with connect() as c:
        return c.execute("DELETE FROM matieres_regles WHERE niveau = %s AND source = %s", (niveau, source)).rowcount


# --- Formations et référentiels (formations.py) --------------------------------------

def formations() -> list[dict]:
    with connect() as c:
        return c.execute("SELECT * FROM formations ORDER BY niveau").fetchall()


def formations_actuelles() -> list[str]:
    """Pour les actualités : la formation de l'année la plus avancée de chaque compte visible (le sien, pour le
    fil d'un compte ; tous pour le travail interne), l'intitulé officiel s'il est connu ; les admins d'abord."""
    ordre = ["6e", "5e", "4e", "3e", "Seconde", "Première", "Terminale", "BTS1", "BTS2"]
    with connect() as c:
        lignes = c.execute("""SELECT f.compte_id, f.niveau, f.nom, f.referentiel->>'formation' AS officiel,
                                     coalesce(k.role = 'admin', false) AS admin
                              FROM formations f LEFT JOIN comptes k ON k.id = f.compte_id""").fetchall()
    meilleures = {}
    for f in lignes:
        rang = ordre.index(f["niveau"]) if f["niveau"] in ordre else -1
        if f["compte_id"] not in meilleures or rang > meilleures[f["compte_id"]][0]:
            meilleures[f["compte_id"]] = (rang, f)
    tri = sorted(meilleures.values(), key=lambda x: (not x[1]["admin"], x[1]["compte_id"]))
    return list(dict.fromkeys((f["officiel"] or f["nom"]).strip() for _, f in tri if (f["officiel"] or f["nom"]).strip()))


def formation_du_compte(compte_id: int) -> dict | None:
    """Formation de l'année la plus avancée d'un compte (profil.py) : {niveau, nom} ou None."""
    ordre = ["6e", "5e", "4e", "3e", "Seconde", "Première", "Terminale", "BTS1", "BTS2"]
    with connect() as c:
        lignes = c.execute("SELECT niveau, nom, referentiel->>'formation' AS officiel FROM formations "
                           "WHERE compte_id = %s", (compte_id,)).fetchall()
    lignes = [f for f in lignes if (f["officiel"] or f["nom"] or "").strip()]
    if not lignes:
        return None
    f = max(lignes, key=lambda f: ordre.index(f["niveau"]) if f["niveau"] in ordre else -1)
    return {"niveau": f["niveau"], "nom": (f["nom"] or f["officiel"]).strip()}


def definir_formation(niveau: str, nom: str):
    """Nouvelle formation (ou nouveau nom) : référentiel à (re)chercher par le worker. Nom vide : oubliée."""
    with connect() as c:
        if not nom:
            c.execute("DELETE FROM formations WHERE niveau = %s", (niveau,))
            return
        c.execute("""INSERT INTO formations (niveau, nom) VALUES (%s, %s)
                     ON CONFLICT (compte_id, niveau) DO UPDATE SET nom = EXCLUDED.nom, statut = 'a_chercher',
                         erreur = NULL, maj_le = now()""", (niveau, nom))


def formations_a_chercher(limite: int = 3) -> list[dict]:
    """Référentiels demandés (ou interrompus depuis plus de 30 min), tous comptes."""
    with connect() as c:
        return c.execute("""SELECT * FROM formations WHERE statut = 'a_chercher'
                              OR (statut = 'en_cours' AND maj_le < now() - interval '30 minutes')
                            ORDER BY maj_le LIMIT %s""", (limite,)).fetchall()


def maj_formation(compte_id: int, niveau: str, **champs):
    champs = {k: v for k, v in champs.items() if k in ("statut", "referentiel", "erreur", "modele")}
    if "referentiel" in champs and champs["referentiel"] is not None:
        champs["referentiel"] = Jsonb(champs["referentiel"])
    sets = _colonnes(champs)
    with connect() as c:
        c.execute(_q("UPDATE formations SET {sets}, maj_le = now() WHERE compte_id = %s AND niveau = %s", sets=sets),
                  (*champs.values(), compte_id, niveau))


def secret_session() -> str:
    """Clé de signature des cookies, créée une fois et gardée en base (survit aux redémarrages)."""
    with connect() as c, _proprietaire(c):
        c.execute("INSERT INTO etat VALUES ('secret_session', %s) ON CONFLICT (cle) DO NOTHING",
                  (secrets.token_hex(32),))
        return c.execute("SELECT valeur FROM etat WHERE cle = 'secret_session'").fetchone()["valeur"]


def etat_initialiser(cle: str, valeur: str) -> str:
    """Pose la valeur si la clé est libre et renvoie celle gardée (le site et le worker démarrent ensemble)."""
    with connect() as c, _proprietaire(c):
        c.execute("INSERT INTO etat VALUES (%s, %s) ON CONFLICT (cle) DO NOTHING", (cle, valeur))
        return c.execute("SELECT valeur FROM etat WHERE cle = %s", (cle,)).fetchone()["valeur"]


def demander_scan():
    with connect() as c, _proprietaire(c):
        c.execute("INSERT INTO etat VALUES ('scan', 'oui') ON CONFLICT (cle) DO UPDATE SET valeur = 'oui'")


def scan_demande() -> bool:
    """Vrai si le site a demandé un scan ; consomme la demande."""
    with connect() as c, _proprietaire(c):
        return c.execute("DELETE FROM etat WHERE cle = 'scan' RETURNING cle").fetchone() is not None


# --- Révisions -------------------------------------------------------------

def documents(ids: list[int]):
    """Documents dans l'ordre des ids donnés."""
    with connect() as c:
        rows = c.execute("SELECT * FROM documents WHERE id = ANY(%s)", (ids,)).fetchall()
    par_id = {r["id"]: r for r in rows}
    return [par_id[i] for i in ids if i in par_id]


def choisir_documents(niveau: str, matiere: str, q: str = "", limite: int | None = None) -> list[int]:
    """Cours classés d'une matière, tous par défaut ; si `q` est donné, ceux qui en parlent, les plus pertinents d'abord.

    Pas de limite : au-delà de ce que l'IA lit d'un coup, les cours sont condensés par groupes (revision.generer).
    Un sujet qui nomme un tag de la matière (« VPN », « Droit ») prend d'abord tous les cours de ce tag, puis ceux
    dont le texte en parle.
    """
    from claunote import tags as tags_mod
    vises = tags_mod.dans_texte(q, [t["tag"] for t in tags_matiere(niveau, matiere)]) if q.strip() else []
    with connect() as c:
        if q.strip():
            du_tag = [r["id"] for r in c.execute(
                """SELECT id FROM documents WHERE statut = 'classe' AND niveau = %s AND matiere = %s AND tags && %s
                   ORDER BY cardinality(ARRAY(SELECT unnest(tags) INTERSECT SELECT unnest(%s::text[]))) DESC,
                            date_doc DESC NULLS LAST LIMIT %s""",
                (niveau, matiere, vises, vises, limite)).fetchall()] if vises else []
            rows = c.execute(
                """SELECT id FROM documents, websearch_to_tsquery('french', %s) AS requete
                   WHERE statut = 'classe' AND niveau = %s AND matiere = %s AND recherche @@ requete
                   ORDER BY ts_rank(recherche, requete) DESC LIMIT %s""",
                (q, niveau, matiere, limite)).fetchall()
            ids = du_tag + [r["id"] for r in rows if r["id"] not in du_tag]
            return ids[:limite] if limite else ids
        else:
            rows = c.execute(
                """SELECT id FROM documents WHERE statut = 'classe' AND niveau = %s AND matiere = %s
                   ORDER BY date_doc DESC NULLS LAST LIMIT %s""", (niveau, matiere, limite)).fetchall()
        return [r["id"] for r in rows]


def niveaux_matieres():
    """Couples (niveau, matière) qui ont des documents classés."""
    with connect() as c:
        return c.execute("SELECT DISTINCT niveau, matiere FROM documents WHERE statut = 'classe' "
                         "ORDER BY niveau, matiere").fetchall()


def creer_revision(genre: str, sujet: str, doc_ids: list[int], date_eval=None, consigne: str = "",
                   campagne_id: int | None = None, strict: bool = False, note_ids: list[int] | None = None,
                   notes_exclues: list[int] | None = None) -> int:
    """La matière de la révision est celle de son premier cours (filtre de l'historique).
    Un sujet trop long (une demande collée en entier) donne un titre court ; le texte entier va à l'IA."""
    from claunote.revision import titre_court  # import ici : revision charge l'agent
    court = titre_court(sujet)
    if court != sujet and sujet not in consigne:
        consigne = f"Sujet demandé par l'élève : « {sujet} »" + (f"\n\n{consigne}" if consigne else "")
    sujet = court
    with connect() as c:
        return c.execute(
            """INSERT INTO revisions (genre, sujet, doc_ids, date_eval, consigne, campagne_id, strict, niveau, matiere,
                                    note_ids, notes_exclues)
               SELECT %s, %s, %s, %s, %s, %s, %s, d.niveau, d.matiere, %s, %s
               FROM (SELECT 1) AS x LEFT JOIN documents d ON d.id = %s RETURNING id""",
            (genre, sujet, doc_ids, date_eval, consigne, campagne_id, strict, list(note_ids or []),
             list(notes_exclues or []), doc_ids[0] if doc_ids else None)
        ).fetchone()["id"]


def revision(rev_id: int):
    with connect() as c:
        return c.execute("SELECT r.*, k.titre AS campagne_titre FROM revisions r "
                         "LEFT JOIN campagnes k ON k.id = r.campagne_id WHERE r.id = %s", (rev_id,)).fetchone()


def revisions(limite: int = 30):
    with connect() as c:
        return c.execute("SELECT id, genre, sujet, statut, date_eval, cree_le FROM revisions "
                         "WHERE archive_le IS NULL ORDER BY cree_le DESC LIMIT %s", (limite,)).fetchall()


def historique(genre: str = "", matiere: str = "", q: str = "", limite: int = 20, decalage: int = 0):
    """Révisions déjà générées, filtrées ; renvoie (lignes, total)."""
    where = sql.SQL("WHERE r.archive_le IS NULL "
                    "AND (%(genre)s = '' OR r.genre = %(genre)s) AND (%(matiere)s = '' OR r.matiere = %(matiere)s) "
                    "AND (%(q)s = '' OR r.sujet ILIKE '%%' || %(q)s || '%%' OR k.titre ILIKE '%%' || %(q)s || '%%')")
    p = {"genre": genre, "matiere": matiere, "q": q.strip(), "limite": limite, "decalage": decalage}
    with connect() as c:
        total = c.execute(_q("SELECT count(*) AS n FROM revisions r LEFT JOIN campagnes k ON k.id = r.campagne_id "
                             "{where}", where=where), p).fetchone()["n"]
        lignes = c.execute(
            _q("""SELECT r.id, r.genre, r.sujet, r.statut, r.date_eval, r.cree_le, r.niveau, r.matiere, r.fait_le,
                       r.score, r.campagne_id, k.titre AS campagne_titre
                FROM revisions r LEFT JOIN campagnes k ON k.id = r.campagne_id {where}
                ORDER BY r.cree_le DESC, r.id DESC LIMIT %(limite)s OFFSET %(decalage)s""", where=where), p).fetchall()
    return lignes, total


def compte_revisions() -> dict:
    """Nombre de révisions par genre, et combien sont en préparation."""
    with connect() as c:
        rows = c.execute("SELECT genre, count(*) AS n, count(*) FILTER (WHERE statut = 'en_attente') AS attente "
                         "FROM revisions WHERE archive_le IS NULL GROUP BY genre").fetchall()
    return {"genres": {r["genre"]: r["n"] for r in rows}, "attente": sum(r["attente"] for r in rows),
            "total": sum(r["n"] for r in rows)}


def matieres_revisions() -> list[str]:
    with connect() as c:
        return [r["matiere"] for r in c.execute(
            "SELECT DISTINCT matiere FROM revisions WHERE matiere IS NOT NULL ORDER BY matiere").fetchall()]


def revisions_en_attente():
    """Révisions à générer ; dans une campagne, dans l'ordre où elles ont été demandées."""
    with connect() as c:
        return c.execute("SELECT * FROM revisions WHERE statut = 'en_attente' ORDER BY essais, cree_le, id").fetchall()


# Logo animé (base.html) : les créations IA demandées par le compte, en cours ou tout juste finies.
# Clés : « r12 » (fiche, quiz, plan, cartes, modification…), « c3 » (programme de campagne), « f:BTS1 » (référentiel).
# Une demande qui attend l'accord de l'admin (validation « attente ») ou refusée n'est pas « en cours ».
_GENERATIONS = """
    SELECT 'r' || id AS cle, statut, validation, genre, sujet, retouche IS NOT NULL AS retouche FROM revisions
     WHERE compte_id = %(compte)s AND (statut = 'en_attente' OR 'r' || id = ANY(%(suivies)s))
    UNION ALL
    SELECT 'c' || id, statut, validation, 'campagne', titre, false FROM campagnes
     WHERE compte_id = %(compte)s AND (statut = 'en_attente' OR 'c' || id = ANY(%(suivies)s))
    UNION ALL
    SELECT 'f:' || niveau, CASE WHEN statut IN ('a_chercher', 'en_cours') THEN 'en_attente' ELSE statut END, NULL,
           'formation', niveau, false
      FROM formations
     WHERE compte_id = %(compte)s AND (statut IN ('a_chercher', 'en_cours') OR 'f:' || niveau = ANY(%(suivies)s))"""

# Ce que dit l'info-bulle du logo qui tourne : « Création de la fiche « VLAN »… »
_QUOI = {"fiche": "de la fiche", "quiz": "du quiz", "cartes": "des flashcards", "examen": "de l'épreuve blanche",
         "plan": "du plan de révision", "oral": "de l'oral blanc", "copie": "de la copie corrigée"}


def libelle_generation(genre: str, sujet: str, retouche: bool = False) -> str:
    sujet = " ".join(str(sujet or "").split())
    if len(sujet) > 60:
        sujet = sujet[:57].rstrip() + "…"
    nom = f" « {sujet} »" if sujet else ""
    if genre == "campagne":
        return f"Programme de la campagne{nom}"
    if genre == "formation":
        return f"Recherche du programme officiel ({sujet})" if sujet else "Recherche du programme officiel"
    quoi = _QUOI.get(genre, "du support")
    return f"{'Modification' if retouche else 'Création'} {quoi}{nom}"


def generations(compte_id: int, suivies: list[str] | tuple = ()) -> dict:
    """{"actives": clés en cours, "finies": parmi `suivies`, celles maintenant prêtes, "quoi": {clé: libellé}}.
    Filtre explicite par compte : l'admin en « Tout voir » ne voit tourner que ses propres demandes."""
    suivies = [str(c)[:80] for c in suivies][:50]
    with connect() as c:
        lignes = c.execute(_GENERATIONS, {"compte": compte_id, "suivies": suivies}).fetchall()
    actives = sorted(l["cle"] for l in lignes
                     if l["statut"] == "en_attente" and l["validation"] not in ("attente", "refusee"))
    finies = sorted(l["cle"] for l in lignes if l["statut"] == "pret" and l["cle"] in suivies)
    garder = set(actives) | set(finies)
    quoi = {l["cle"]: libelle_generation(l["genre"], l["sujet"], l["retouche"]) for l in lignes if l["cle"] in garder}
    return {"actives": actives, "finies": finies, "quoi": quoi}


def maj_revision(rev_id: int, statut: str, contenu=None, reperes=None, erreur=None, kdrive_id=None, web=None,
                 controle=None):
    with connect() as c:
        c.execute("UPDATE revisions SET statut = %s, contenu = %s, reperes = %s, erreur = %s, kdrive_id = %s, "
                  "sources_web = %s, controle = %s WHERE id = %s",
                  (statut, contenu, Jsonb(reperes or {}), erreur, kdrive_id, Jsonb(web or []),
                   Jsonb(controle) if controle else None, rev_id))


def supports_de_la_matiere(matiere: str | None, sauf: int | None, genres=("fiche", "examen", "plan"),
                           limite: int = 200):
    """Supports prêts de la matière (tous si elle est inconnue), les plus récents d'abord : repères d'une nouvelle fiche."""
    with connect() as c:
        return c.execute(
            """SELECT id, genre, sujet, left(contenu, 20000) AS contenu, cree_le, niveau, matiere FROM revisions
               WHERE statut = 'pret' AND genre = ANY(%(g)s) AND id <> %(sauf)s AND contenu IS NOT NULL
                 AND (%(m)s::text IS NULL OR matiere = %(m)s)
               ORDER BY cree_le DESC LIMIT %(n)s""",
            {"g": list(genres), "sauf": sauf or 0, "m": matiere or None, "n": limite}).fetchall()


def renommer_revision(rev_id: int, sujet: str):
    with connect() as c:
        c.execute("UPDATE revisions SET sujet = %s WHERE id = %s", (sujet, rev_id))


def relancer_revision(rev_id: int):
    with connect() as c:
        # Relancée : ses essais repartent de zéro ; un oral blanc a de nouvelles questions, ses réponses partent
        # (les notes des passages restent)
        c.execute("UPDATE revisions SET statut = 'en_attente', erreur = NULL, retouche = NULL, "
                  "validation = NULL, essais = 0, oral = CASE WHEN genre = 'oral' AND oral IS NOT NULL THEN "
                  "jsonb_build_object('passages', coalesce(oral->'passages', '[]')) ELSE oral END WHERE id = %s",
                  (rev_id,))


def demander_retouche(rev_id: int, demande: str) -> bool:
    """Met en file une modification d'un support prêt ; le contenu actuel reste affiché d'ici là."""
    with connect() as c:
        # Une modification est une nouvelle demande : sans forfait Claude, l'admin la valide de nouveau
        return c.execute("UPDATE revisions SET statut = 'en_attente', erreur = NULL, retouche = %s, validation = NULL "
                         "WHERE id = %s AND statut IN ('pret', 'erreur') AND contenu IS NOT NULL",
                         (demande, rev_id)).rowcount == 1


def finir_retouche(rev_id: int, contenu: str | None = None, web=None, erreur: str | None = None):
    """Modification faite (nouveau contenu, gardée dans l'historique) ou ratée (l'ancien contenu reste, avec l'erreur)."""
    with connect() as c:
        if contenu is None:
            c.execute("UPDATE revisions SET statut = 'pret', retouche = NULL, erreur = %s WHERE id = %s",
                      (erreur, rev_id))
        else:
            c.execute("UPDATE revisions SET statut = 'pret', contenu = %s, sources_web = %s, erreur = NULL, "
                      "kdrive_id = NULL, retouches = retouches || jsonb_build_array(jsonb_build_object("
                      "'demande', retouche, 'le', now())), retouche = NULL WHERE id = %s",
                      (contenu, Jsonb(web or []), rev_id))


def marquer_fait(rev_id: int, fait: bool = True, score: dict | None = None):
    with connect() as c:
        c.execute("UPDATE revisions SET fait_le = CASE WHEN %s THEN now() END, "
                  "score = coalesce(%s, score) WHERE id = %s", (fait, Jsonb(score) if score else None, rev_id))


def supprimer_revision(rev_id: int):
    with connect() as c:
        c.execute("DELETE FROM revisions WHERE id = %s", (rev_id,))


def ajouter_pieces(fichiers: list[tuple[str, bytes]], revision_id: int | None = None,
                   campagne_id: int | None = None):
    with connect() as c:
        for nom, contenu in fichiers:
            c.execute("INSERT INTO pieces_jointes (revision_id, campagne_id, nom, contenu, taille) "
                      "VALUES (%s, %s, %s, %s, %s)", (revision_id, campagne_id, nom, contenu, len(contenu)))


def pieces_jointes(revision_id: int | None = None, campagne_id: int | None = None, contenu: bool = False):
    """Pièces d'une révision (et de sa campagne) ou d'une campagne ; `contenu` ajoute les octets (None pour une
    pièce rangée sur kDrive : kdrive_seul.avec_contenu les relit)."""
    colonnes = sql.SQL("id, nom, taille, revision_id, campagne_id, kdrive_id" + (", contenu" if contenu else ""))
    with connect() as c:
        return c.execute(_q("SELECT {colonnes} FROM pieces_jointes WHERE revision_id = %s OR campagne_id = %s "
                            "ORDER BY id", colonnes=colonnes), (revision_id, campagne_id)).fetchall()


def piece_jointe(piece_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM pieces_jointes WHERE id = %s", (piece_id,)).fetchone()


class Condenses:
    """Mémoire des groupes de cours condensés, partagée par les supports d'une même campagne."""

    def get(self, cle: str) -> str | None:
        with connect() as c:
            ligne = c.execute("SELECT texte FROM condenses WHERE cle = %s", (cle,)).fetchone()
        return ligne["texte"] if ligne else None

    def set(self, cle: str, texte: str):
        with connect() as c:
            c.execute("INSERT INTO condenses (cle, texte) VALUES (%s, %s) ON CONFLICT (cle) DO UPDATE "
                      "SET texte = excluded.texte, cree_le = now()", (cle, texte))


def documents_matiere(niveau: str, matiere: str):
    """Cours classés d'une matière, pour les choisir un par un."""
    with connect() as c:
        return c.execute("SELECT id, nom, titre, type, chapitre, date_doc, tags FROM documents "
                         "WHERE statut = 'classe' AND niveau = %s AND matiere = %s "
                         "ORDER BY date_doc DESC NULLS LAST, id DESC", (niveau, matiere)).fetchall()


def niveaux_matieres_comptes():
    """Couples (niveau, matière) avec leur nombre de cours classés."""
    with connect() as c:
        return c.execute("SELECT niveau, matiere, count(*) AS n FROM documents WHERE statut = 'classe' "
                         "AND niveau IS NOT NULL AND matiere IS NOT NULL GROUP BY niveau, matiere "
                         "ORDER BY niveau, matiere").fetchall()


# --- Campagnes (plusieurs révisions d'un coup, avec un programme jour par jour) --

def creer_campagne(titre: str, consigne: str, debut, fin, epreuves: list[dict] | None = None) -> int:
    with connect() as c:
        return c.execute("INSERT INTO campagnes (titre, consigne, debut, fin, epreuves) VALUES (%s, %s, %s, %s, %s) "
                         "RETURNING id", (titre, consigne, debut, fin, Jsonb(epreuves or []))).fetchone()["id"]


def campagne(campagne_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM campagnes WHERE id = %s", (campagne_id,)).fetchone()


def campagnes(limite: int | None = 20):
    """Campagnes récentes avec l'avancement de leurs révisions (limite=None : toutes)."""
    with connect() as c:
        return c.execute(
            """SELECT k.*, count(r.id) AS nb, count(r.id) FILTER (WHERE r.statut = 'pret') AS pretes,
                      count(r.id) FILTER (WHERE r.fait_le IS NOT NULL) AS faites
               FROM campagnes k LEFT JOIN revisions r ON r.campagne_id = k.id
               WHERE k.archive_le IS NULL GROUP BY k.id ORDER BY k.fin >= current_date DESC, k.debut DESC, k.id DESC LIMIT %s""",
            (limite,)).fetchall()


def campagne_du_jour(jour):
    """Campagne en cours (ou qui commence bientôt) dont le programme est prêt."""
    with connect() as c:
        return c.execute("SELECT * FROM campagnes WHERE statut = 'pret' AND archive_le IS NULL AND fin >= %s AND debut <= %s + 7 "
                         "ORDER BY debut, id LIMIT 1", (jour, jour)).fetchone()


def revisions_campagne(campagne_id: int):
    with connect() as c:
        return c.execute("SELECT id, genre, sujet, statut, niveau, matiere, fait_le, score, erreur, doc_ids "
                         "FROM revisions WHERE campagne_id = %s ORDER BY matiere, id", (campagne_id,)).fetchall()


COMPTE_INACTIF = "Compte supprimé, désactivé ou expiré : création arrêtée (relance-la si le compte revient)."


def arreter_travaux_comptes_inactifs() -> int:
    """Fiches, quiz, programmes de campagne, référentiels et reclassements encore en file d'un compte supprimé,
    désactivé ou expiré : en erreur, au lieu de partir sur le forfait Claude de l'admin. Relancer remet en file
    (le worker les arrête de nouveau tant que le compte n'est pas réactivé)."""
    inactifs = sql.SQL("SELECT id FROM comptes WHERE NOT actif OR (expire_le IS NOT NULL AND expire_le <= now())")
    with sans_compte(), connect() as c:
        n = 0
        for table, statuts in (("revisions", "('en_attente')"), ("campagnes", "('en_attente')"),
                               ("formations", "('a_chercher', 'en_cours')")):
            n += c.execute(_q("UPDATE {table} SET statut = 'erreur', erreur = %s "
                              "WHERE statut IN {statuts} AND compte_id IN ({inactifs})", table=sql.Identifier(table), statuts=sql.SQL(statuts), inactifs=inactifs), (COMPTE_INACTIF,)).rowcount
        n += c.execute(_q("UPDATE documents SET statut = 'erreur', erreur = %s "
                          "WHERE statut = 'reclasser' AND compte_id IN ({inactifs})", inactifs=inactifs), (COMPTE_INACTIF,)).rowcount
        return n


def campagnes_en_attente():
    with connect() as c:
        return c.execute("SELECT * FROM campagnes WHERE statut = 'en_attente' ORDER BY essais, cree_le").fetchall()


def maj_campagne(campagne_id: int, statut: str, programme=None, erreur=None):
    with connect() as c:
        c.execute("UPDATE campagnes SET statut = %s, programme = %s, erreur = %s WHERE id = %s",
                  (statut, Jsonb(programme) if programme is not None else None, erreur, campagne_id))


def relancer_campagne(campagne_id: int):
    with connect() as c:
        c.execute("UPDATE campagnes SET statut = 'en_attente', erreur = NULL, "
                  "validation = NULL, essais = 0 WHERE id = %s", (campagne_id,))
        c.execute("UPDATE revisions SET statut = 'en_attente', erreur = NULL, validation = NULL "
                  "WHERE campagne_id = %s AND statut = 'erreur'", (campagne_id,))


def basculer_tache(campagne_id: int, cle: str) -> bool:
    """Coche ou décoche une tâche du programme ; renvoie vrai si elle est maintenant faite."""
    with connect() as c:
        r = c.execute(
            """UPDATE campagnes SET faits = CASE WHEN %(cle)s = ANY(faits) THEN array_remove(faits, %(cle)s)
                                                 ELSE array_append(faits, %(cle)s) END
               WHERE id = %(id)s RETURNING %(cle)s = ANY(faits) AS fait""", {"cle": cle, "id": campagne_id}).fetchone()
        return bool(r and r["fait"])


def supprimer_campagne(campagne_id: int, avec_revisions: bool = True):
    with connect() as c, c.transaction():
        if avec_revisions:
            c.execute("DELETE FROM revisions WHERE campagne_id = %s", (campagne_id,))
        c.execute("DELETE FROM campagnes WHERE id = %s", (campagne_id,))


# --- Flashcards -------------------------------------------------------------

# Carte à revoir : son échéance FSRS est passée (ou dans moins de 20 min, comme Anki), sinon sa date SM-2
A_REVOIR = ("COALESCE(k.echeance, k.prochaine::timestamp AT TIME ZONE 'Europe/Paris') "
            "<= now() + interval '20 minutes'")
# Point de fiche jamais testé : il ne revient pas tout seul (seuls les points déjà vus sont « à revoir »)
SUIVIE = "(k.origine = 'carte' OR k.vue_le IS NOT NULL)"
# Paquet archivé : ses cartes ne reviennent plus (ni dans « à revoir », ni dans les rappels)
ACTIVE = "k.revision_id IN (SELECT id FROM revisions WHERE archive_le IS NULL) AND " + SUIVIE

def creer_cartes(rev_id: int, cartes: list[dict]):
    with connect() as c, c.transaction():
        c.execute("DELETE FROM cartes WHERE revision_id = %s", (rev_id,))
        for k in cartes:
            c.execute("INSERT INTO cartes (revision_id, recto, verso, source) VALUES (%s, %s, %s, %s)",
                      (rev_id, k["recto"], k["verso"], k.get("source") or ""))


def paquets():
    """Paquets de cartes (une révision « cartes » prête = un paquet), avec les cartes à revoir."""
    with connect() as c:
        return c.execute(
            _q("""SELECT r.id, r.sujet, r.cree_le, r.genre, count(k.id) AS total,
                      count(k.id) FILTER (WHERE {A_REVOIR}) AS a_revoir,
                      count(k.id) FILTER (WHERE k.vue_le IS NULL) AS nouvelles
               FROM revisions r JOIN cartes k ON k.revision_id = r.id AND {SUIVIE}
               WHERE r.archive_le IS NULL GROUP BY r.id ORDER BY a_revoir DESC, r.cree_le DESC""", A_REVOIR=sql.SQL(A_REVOIR), SUIVIE=sql.SQL(SUIVIE))).fetchall()


def cartes(rev_id: int | None = None):
    with connect() as c:
        return c.execute(
            """SELECT k.*, r.sujet, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE (%s::int IS NULL AND r.archive_le IS NULL AND k.origine = 'carte') OR k.revision_id = %s
               ORDER BY r.id, k.id""",
            (rev_id, rev_id)).fetchall()


# Nouvelles flashcards commencées aujourd'hui (les points de fiche testés exprès ne comptent pas)
NOUVELLES_DU_JOUR = """SELECT count(DISTINCT v.carte_id) AS n FROM revues_cartes v
    JOIN cartes k ON k.id = v.carte_id AND k.origine = 'carte'
    WHERE v.le >= date_trunc('day', now() AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'Europe/Paris'
      AND NOT EXISTS (SELECT 1 FROM revues_cartes w WHERE w.carte_id = v.carte_id AND w.le < date_trunc('day', now() AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'Europe/Paris'
                     )"""


def _nouvelles_restantes(c, nouvelles_max: int | None) -> int | None:
    """Nouvelles cartes encore permises aujourd'hui (Mon profil) ; None : sans limite."""
    if not nouvelles_max:
        return None
    return max(0, nouvelles_max - c.execute(NOUVELLES_DU_JOUR).fetchone()["n"])


def prochaine_carte(rev_id: int | None = None, nouvelles_max: int | None = None):
    """Carte la plus en retard (les nouvelles après celles déjà vues, au plus `nouvelles_max` par jour)."""
    with connect() as c:
        reste = _nouvelles_restantes(c, nouvelles_max)
        nouvelles = sql.SQL("" if reste is None or reste > 0 else " AND k.vue_le IS NOT NULL")
        return c.execute(
            _q("""SELECT k.*, r.sujet, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE {A_REVOIR} AND ((%s::int IS NULL AND {ACTIVE}) OR k.revision_id = %s){nouvelles}
               ORDER BY COALESCE(k.echeance, k.prochaine::timestamptz) > now(), k.vue_le IS NULL,
                        COALESCE(k.echeance, k.prochaine::timestamptz), k.vue_le NULLS FIRST, k.id
               LIMIT 1""", A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE), nouvelles=nouvelles),
            (rev_id, rev_id)).fetchone()


def carte(carte_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM cartes WHERE id = %s", (carte_id,)).fetchone()


def maj_carte(carte_id: int, note: int, m: dict, quand: dt.datetime | None = None):
    """Enregistre la réponse (revues_cartes) et le nouvel état FSRS calculé par revision.repetition.

    `quand` : instant de la réponse donnée hors ligne (hors_ligne.py), sinon maintenant."""
    with connect() as c, c.transaction():
        c.execute("UPDATE cartes SET fsrs = %s, echeance = %s, prochaine = %s, intervalle = %s, repetitions = %s, "
                  "vue_le = COALESCE(%s, now()) WHERE id = %s",
                  (Jsonb(m["fsrs"]), m["echeance"], m["prochaine"], m["intervalle"], m["repetitions"], quand, carte_id))
        c.execute("INSERT INTO revues_cartes (carte_id, note, retenue, stabilite, difficulte, le) "
                  "VALUES (%s, %s, %s, %s, %s, COALESCE(%s, now()))",
                  (carte_id, note, m["retenue"], m["stabilite"], m["difficulte"], quand))


# --- Hors ligne (hors_ligne.py) : ce que l'iPhone garde pour le lire sans réseau ----------------------------

def revisions_hors_ligne():
    """Révisions prêtes du compte (pas archivées), avec une empreinte qui change quand leur page change."""
    with connect() as c:
        return c.execute(
            """SELECT id, genre, sujet, md5(concat_ws('|', statut, md5(coalesce(contenu, '')), sujet, public::text,
                                                    jsonb_array_length(retouches), retouche, archive_le::text)) AS v
               FROM revisions WHERE statut = 'pret' AND archive_le IS NULL AND compte_id = claunote_compte()
               ORDER BY cree_le DESC, id DESC""").fetchall()


def campagnes_hors_ligne():
    with connect() as c:
        return c.execute(
            """SELECT k.id, k.titre, md5(concat_ws('|', k.statut, md5(coalesce(k.programme::text, '')), k.faits::text,
                      k.titre, (SELECT string_agg(r.id || r.statut || coalesce(r.fait_le::text, ''), ',' ORDER BY r.id)
                                FROM revisions r WHERE r.campagne_id = k.id))) AS v
               FROM campagnes k WHERE k.archive_le IS NULL AND k.compte_id = claunote_compte()
               ORDER BY k.debut DESC, k.id DESC""").fetchall()


def notes_hors_ligne():
    """Notes du compte (les siennes, pas archivées)."""
    with connect() as c:
        return c.execute(_q("SELECT id, titre, matiere, maj_le::text AS v FROM notes WHERE archive_le IS NULL "
                            "AND {_A_L_AUTEUR} ORDER BY maj_le DESC", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR))).fetchall()


def cartes_hors_ligne():
    """Toutes les cartes des paquets actifs, pour réviser sans réseau (l'état FSRS reste calculé par le serveur)."""
    with connect() as c:
        return c.execute(
            _q("""SELECT k.*, r.sujet, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE {ACTIVE} AND r.compte_id = claunote_compte()
               ORDER BY COALESCE(k.echeance, k.prochaine::timestamptz), k.vue_le NULLS LAST, k.id""", ACTIVE=sql.SQL(ACTIVE))
        ).fetchall()


def nouvelles_vues_aujourdhui() -> int:
    with connect() as c:
        return c.execute(NOUVELLES_DU_JOUR).fetchone()["n"]


def nb_cartes_a_revoir(rev_id: int | None = None, nouvelles_max: int | None = None) -> int:
    with connect() as c:
        r = c.execute(_q("SELECT count(*) FILTER (WHERE k.vue_le IS NOT NULL) AS vues, "
                         "count(*) FILTER (WHERE k.vue_le IS NULL) AS nouvelles FROM cartes k WHERE {A_REVOIR} "
                         "AND ((%s::int IS NULL AND {ACTIVE}) OR k.revision_id = %s)", A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE)), (rev_id, rev_id)).fetchone()
        reste = _nouvelles_restantes(c, nouvelles_max)
    return r["vues"] + (r["nouvelles"] if reste is None else min(r["nouvelles"], reste))


def a_revoir_detail(nouvelles_max: int | None = None) -> dict:
    """{"cartes": flashcards à revoir (limite des nouvelles comprise), "points": points de fiches à revoir}.

    Les points de fiche viennent tous de fiches déjà testées : ce sont ceux que l'élève oublie (rappel du jour)."""
    with connect() as c:
        r = c.execute(_q("""SELECT count(*) FILTER (WHERE k.origine = 'fiche') AS points,
                                 count(*) FILTER (WHERE k.origine <> 'fiche' AND k.vue_le IS NOT NULL) AS vues,
                                 count(*) FILTER (WHERE k.origine <> 'fiche' AND k.vue_le IS NULL) AS nouvelles
                            FROM cartes k WHERE {A_REVOIR} AND {ACTIVE}""", A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE))).fetchone()
        reste = _nouvelles_restantes(c, nouvelles_max)
    return {"cartes": r["vues"] + (r["nouvelles"] if reste is None else min(r["nouvelles"], reste)),
            "points": r["points"]}


def synchroniser_points(rev_id: int, points: list[dict]) -> int:
    """Points d'une fiche (points.extraire) dans `cartes` : nouveaux ajoutés, disparus retirés, ceux qui restent
    (même recto) gardent leur progression FSRS. Renvoie le nombre de points de la fiche."""
    with connect() as c, c.transaction():
        avant = {k["recto"]: k["id"] for k in c.execute(
            "SELECT id, recto FROM cartes WHERE revision_id = %s AND origine = 'fiche'", (rev_id,)).fetchall()}
        gardes = set()
        for p in points:
            if p["recto"] in avant:
                gardes.add(avant[p["recto"]])
                c.execute("UPDATE cartes SET verso = %s, source = %s WHERE id = %s",
                          (p["verso"], p.get("source") or "", avant[p["recto"]]))
            else:
                c.execute("INSERT INTO cartes (revision_id, recto, verso, source, origine) VALUES (%s, %s, %s, %s, 'fiche')",
                          (rev_id, p["recto"], p["verso"], p.get("source") or ""))
        partis = [i for i in avant.values() if i not in gardes]
        if partis:
            c.execute("DELETE FROM cartes WHERE id = ANY(%s)", (partis,))
    return len(points)


def points_fiche(rev_id: int) -> dict:
    """{"total", "vus", "a_revoir"} des points d'une fiche (bouton « Me tester » de la page de la fiche)."""
    with connect() as c:
        return c.execute(_q("""SELECT count(*) AS total, count(*) FILTER (WHERE k.vue_le IS NOT NULL) AS vus,
                                    count(*) FILTER (WHERE k.vue_le IS NOT NULL AND {A_REVOIR}) AS a_revoir
                               FROM cartes k WHERE k.revision_id = %s AND k.origine = 'fiche'""", A_REVOIR=sql.SQL(A_REVOIR)), (rev_id,)).fetchone()


# --- Oral blanc --------------------------------------------------------------

def maj_oral(rev_id: int, oral: dict | None):
    with connect() as c:
        c.execute("UPDATE revisions SET oral = %s WHERE id = %s AND genre = 'oral'",
                  (Jsonb(oral) if oral is not None else None, rev_id))


def oral_reponse(rev_id: int, i: int, reponse: dict) -> bool:
    """Une réponse de l'oral en cours ; faux si l'oral est déjà rendu (le jury note ou a noté)."""
    with connect() as c:
        return c.execute(
            """UPDATE revisions SET oral = jsonb_set(coalesce(oral, '{}'), '{reponses}',
                      coalesce(oral->'reponses', '{}') || jsonb_build_object(%s::text, %s::jsonb))
               WHERE id = %s AND genre = 'oral' AND coalesce(oral->>'statut', '') NOT IN ('a_corriger', 'corrige')
               RETURNING id""", (str(i), Jsonb(reponse), rev_id)).fetchone() is not None


def oraux_a_corriger():
    """Oraux blancs rendus par l'élève, que le jury (l'IA) doit noter. Le worker voit tous les comptes."""
    with connect() as c:
        return c.execute("SELECT * FROM revisions WHERE genre = 'oral' AND statut = 'pret' "
                         "AND oral->>'statut' = 'a_corriger' ORDER BY id").fetchall()


def a_revoir_par_matiere() -> dict:
    """Par matière : flashcards à revoir (et le paquet qui en a le plus), dernière fiche prête.

    Sert à proposer de réviser la veille d'un cours de cette matière (emploi_du_temps.avant_les_cours)."""
    matiere = sql.SQL("COALESCE(NULLIF(r.matiere, ''), NULLIF(split_part(r.sujet, ' : ', 1), r.sujet))")
    res: dict = {}
    with connect() as c:
        for x in c.execute(_q("""SELECT {matiere} AS matiere, r.id, count(*) AS n FROM cartes k
                                JOIN revisions r ON r.id = k.revision_id
                               WHERE {A_REVOIR} AND {SUIVIE} AND r.archive_le IS NULL AND r.statut = 'pret'
                               GROUP BY 1, 2 ORDER BY 3 DESC""", matiere=matiere, A_REVOIR=sql.SQL(A_REVOIR), SUIVIE=sql.SQL(SUIVIE))).fetchall():
            if not x["matiere"]:
                continue
            m = res.setdefault(x["matiere"], {"cartes": 0, "paquet": x["id"], "fiche": None})
            m["cartes"] += x["n"]
        for x in c.execute(_q("""SELECT DISTINCT ON (1) {matiere} AS matiere, r.id, r.sujet, r.ouverte_le
                                 FROM revisions r WHERE r.genre = 'fiche' AND r.statut = 'pret'
                                  AND r.archive_le IS NULL AND r.campagne_id IS NULL
                                ORDER BY 1, r.cree_le DESC""", matiere=matiere)).fetchall():
            if x["matiere"]:
                res.setdefault(x["matiere"], {"cartes": 0, "paquet": None, "fiche": None})["fiche"] = dict(x)
    return res


# --- Archivage (archivage.py décide quoi proposer) -----------------------------

def noter_ouverture(rev_id: int):
    if en_lecture_seule():
        return   # l'admin qui regarde comme ce compte n'« ouvre » pas sa fiche à sa place
    with connect() as c:
        c.execute("UPDATE revisions SET ouverte_le = now() WHERE id = %s", (rev_id,))


def candidats_archivage():
    """Révisions et campagnes pas archivées, avec ce qu'il faut pour juger si elles servent encore.

    Une révision d'une campagne pas archivée n'est pas candidate seule : elle part avec sa campagne."""
    with connect() as c:
        revisions = c.execute(
            _q("""SELECT r.id, r.genre, r.sujet, r.matiere, r.statut, r.date_eval, r.cree_le, r.ouverte_le, r.fait_le,
                      r.garder_jusqu_au,
                      count(k.id) AS nb_cartes, count(k.id) FILTER (WHERE {A_REVOIR}) AS cartes_dues,
                      max(k.vue_le) AS derniere_revue,
                      EXISTS (SELECT 1 FROM pronote_evenements e WHERE e.revision_id = r.id AND e.le >= now())
                        AS evaluation_a_venir
               FROM revisions r LEFT JOIN cartes k ON k.revision_id = r.id AND {SUIVIE}
               WHERE r.archive_le IS NULL AND r.statut <> 'en_attente'
                 AND (r.campagne_id IS NULL OR EXISTS (SELECT 1 FROM campagnes x WHERE x.id = r.campagne_id
                                                       AND x.archive_le IS NOT NULL))
               GROUP BY r.id ORDER BY r.cree_le""", A_REVOIR=sql.SQL(A_REVOIR), SUIVIE=sql.SQL(SUIVIE))).fetchall()
        campagnes = c.execute(
            """SELECT k.id, k.titre, k.debut, k.fin, k.statut, k.garder_jusqu_au, k.cree_le, count(r.id) AS nb,
                      count(r.id) FILTER (WHERE r.fait_le IS NOT NULL) AS faites
               FROM campagnes k LEFT JOIN revisions r ON r.campagne_id = k.id
               WHERE k.archive_le IS NULL AND k.statut <> 'en_attente' GROUP BY k.id ORDER BY k.fin""").fetchall()
    return revisions, campagnes


def archiver(revisions: list[int] = (), campagnes: list[int] = ()) -> int:
    """Archive (une campagne emporte ses supports) ; renvoie le nombre d'éléments archivés."""
    with connect() as c, c.transaction():
        n = c.execute("UPDATE campagnes SET archive_le = now() WHERE id = ANY(%s) AND archive_le IS NULL",
                      (list(campagnes),)).rowcount
        c.execute("UPDATE revisions SET archive_le = now() WHERE campagne_id = ANY(%s) AND archive_le IS NULL",
                  (list(campagnes),))
        n += c.execute("UPDATE revisions SET archive_le = now() WHERE id = ANY(%s) AND archive_le IS NULL",
                       (list(revisions),)).rowcount
    return n


def restaurer(revisions: list[int] = (), campagnes: list[int] = (), garder_jours: int = 60):
    """Sort des archives (une campagne avec ses supports), sans reproposer avant `garder_jours`."""
    with connect() as c, c.transaction():
        c.execute("UPDATE campagnes SET archive_le = NULL, garder_jusqu_au = now() + make_interval(days => %s) "
                  "WHERE id = ANY(%s)", (garder_jours, list(campagnes)))
        c.execute("UPDATE revisions SET archive_le = NULL, garder_jusqu_au = now() + make_interval(days => %s) "
                  "WHERE id = ANY(%s) OR campagne_id = ANY(%s)", (garder_jours, list(revisions), list(campagnes)))


def garder(revisions: list[int] = (), campagnes: list[int] = (), jours: int = 60):
    """« Garder » sur une proposition d'archivage : plus reproposé avant `jours`."""
    with connect() as c:
        c.execute("UPDATE revisions SET garder_jusqu_au = now() + make_interval(days => %s) WHERE id = ANY(%s)",
                  (jours, list(revisions)))
        c.execute("UPDATE campagnes SET garder_jusqu_au = now() + make_interval(days => %s) WHERE id = ANY(%s)",
                  (jours, list(campagnes)))


def archives():
    """Ce qui est archivé : campagnes (avec leur nombre de supports) et révisions hors campagne archivée."""
    with connect() as c:
        campagnes = c.execute(
            """SELECT k.id, k.titre, k.debut, k.fin, k.archive_le, count(r.id) AS nb
               FROM campagnes k LEFT JOIN revisions r ON r.campagne_id = k.id
               WHERE k.archive_le IS NOT NULL GROUP BY k.id ORDER BY k.archive_le DESC, k.id DESC""").fetchall()
        revisions = c.execute(
            """SELECT r.id, r.genre, r.sujet, r.matiere, r.niveau, r.cree_le, r.archive_le, r.score, r.fait_le,
                      (SELECT count(*) FROM cartes k WHERE k.revision_id = r.id) AS nb_cartes
               FROM revisions r
               WHERE r.archive_le IS NOT NULL AND (r.campagne_id IS NULL OR NOT EXISTS (
                     SELECT 1 FROM campagnes x WHERE x.id = r.campagne_id AND x.archive_le IS NOT NULL))
               ORDER BY r.archive_le DESC, r.id DESC""").fetchall()
    return campagnes, revisions


def supprimer_archives(revisions: list[int] = (), campagnes: list[int] = ()) -> int:
    """Suppression définitive, seulement de ce qui est déjà archivé (rien d'actif par erreur)."""
    with connect() as c, c.transaction():
        n = c.execute("DELETE FROM revisions WHERE archive_le IS NOT NULL AND (id = ANY(%s) OR campagne_id = ANY(%s))",
                      (list(revisions), list(campagnes))).rowcount
        n += c.execute("DELETE FROM campagnes WHERE archive_le IS NOT NULL AND id = ANY(%s)",
                       (list(campagnes),)).rowcount
    return n


# --- Clés d'accès (Face ID) ---------------------------------------------------

def cles_acces():
    with connect() as c:
        return c.execute("SELECT id, nom, rp_id, cree_le, utilisee_le FROM cles_acces ORDER BY cree_le").fetchall()


def cle_acces(cle_id: str):
    with connect() as c:
        return c.execute("SELECT * FROM cles_acces WHERE id = %s", (cle_id,)).fetchone()


def ajouter_cle(cle: dict, nom: str):
    with connect() as c:
        c.execute("INSERT INTO cles_acces (id, cle_publique, compteur, nom, rp_id) VALUES (%s, %s, %s, %s, %s) "
                  "ON CONFLICT (id) DO NOTHING", (cle["id"], cle["cle_publique"], cle["compteur"], nom, cle["rp_id"]))


def cle_utilisee(cle_id: str, compteur: int):
    with connect() as c:
        c.execute("UPDATE cles_acces SET compteur = %s, utilisee_le = now() WHERE id = %s", (compteur, cle_id))


def supprimer_cle(cle_id: str):
    with connect() as c:
        c.execute("DELETE FROM cles_acces WHERE id = %s", (cle_id,))


def cles_du_compte(compte_id: int):
    """Clés Face ID d'un compte précis (en propriétaire : « Tout voir » ne doit pas y mêler celles des autres)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM cles_acces WHERE compte_id = %s ORDER BY cree_le", (compte_id,)).fetchall()


# --- Double authentification des admins (verrou.py) ------------------------------

def totp_admin(compte_id: int):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM totp_admin WHERE compte_id = %s", (compte_id,)).fetchone()


def totp_preparer(compte_id: int, secret: str) -> bool:
    """Nouveau secret à scanner ; refusé (False) si la double authentification est déjà active."""
    with sans_compte(), connect() as c:
        r = c.execute("INSERT INTO totp_admin (compte_id, secret) VALUES (%s, %s) ON CONFLICT (compte_id) DO UPDATE "
                      "SET secret = EXCLUDED.secret, change_le = now(), echecs = 0 WHERE NOT totp_admin.actif "
                      "RETURNING compte_id", (compte_id, secret)).fetchone()
        return bool(r)


def totp_activer(compte_id: int, pas: int) -> bool:
    with sans_compte(), connect() as c:
        r = c.execute("UPDATE totp_admin SET actif = true, dernier_pas = %s, echecs = 0, bloque_jusqu = NULL, "
                      "change_le = now() WHERE compte_id = %s AND NOT actif RETURNING compte_id",
                      (pas, compte_id)).fetchone()
        return bool(r)


def totp_reussite(compte_id: int, pas: int) -> bool:
    """Code accepté une seule fois : False si ce pas (ou un plus récent) a déjà servi."""
    with sans_compte(), connect() as c:
        r = c.execute("UPDATE totp_admin SET dernier_pas = %s, echecs = 0, bloque_jusqu = NULL "
                      "WHERE compte_id = %s AND dernier_pas < %s RETURNING compte_id", (pas, compte_id, pas)).fetchone()
        return bool(r)


def totp_echec(compte_id: int) -> int:
    """+1 erreur ; renvoie le nombre d'erreurs d'affilée."""
    with sans_compte(), connect() as c:
        r = c.execute("UPDATE totp_admin SET echecs = echecs + 1 WHERE compte_id = %s RETURNING echecs",
                      (compte_id,)).fetchone()
        return r["echecs"] if r else 0


def totp_bloquer(compte_id: int, bloque_jusqu):
    with sans_compte(), connect() as c:
        c.execute("UPDATE totp_admin SET bloque_jusqu = %s WHERE compte_id = %s", (bloque_jusqu, compte_id))


def totp_effacer(compte_id: int):
    with sans_compte(), connect() as c:
        c.execute("DELETE FROM totp_admin WHERE compte_id = %s", (compte_id,))


# --- Progression ------------------------------------------------------------

def progression_donnees(jours: int = 30) -> dict:
    """Matière première de la page Progression (calculs dans progression.py)."""
    with connect() as c:
        jour = sql.SQL("(le AT TIME ZONE 'Europe/Paris')::date")
        return {
            "revues": c.execute(
                _q("""SELECT {jour} AS jour, count(*) AS reponses, count(*) FILTER (WHERE note > 0) AS reussies
                    FROM revues_cartes WHERE le > now() - make_interval(days => %s) GROUP BY 1""", jour=jour), (jours,)).fetchall(),
            "revisions": c.execute(
                """SELECT (fait_le AT TIME ZONE 'Europe/Paris')::date AS jour, count(*) AS n FROM revisions
                   WHERE fait_le > now() - make_interval(days => %s) GROUP BY 1""", (jours,)).fetchall(),
            # Jours où l'élève a travaillé (cartes ou révision faite), pour la série en cours
            "jours_actifs": [r["jour"] for r in c.execute(
                _q("""SELECT DISTINCT {jour} AS jour FROM revues_cartes WHERE le > now() - interval '400 days'
                    UNION SELECT (fait_le AT TIME ZONE 'Europe/Paris')::date FROM revisions
                    WHERE fait_le > now() - interval '400 days' ORDER BY 1 DESC""", jour=jour)).fetchall()],
            "cartes": c.execute(
                _q("""SELECT k.id, k.fsrs, k.repetitions, k.facilite, k.intervalle, k.prochaine, k.vue_le,
                          r.niveau, r.matiere, r.sujet
                   FROM cartes k JOIN revisions r ON r.id = k.revision_id WHERE {SUIVIE}""", SUIVIE=sql.SQL(SUIVIE))).fetchall(),
            "reussite": c.execute(
                """SELECT r.matiere, count(*) AS reponses, count(*) FILTER (WHERE v.note > 0) AS reussies
                   FROM revues_cartes v JOIN cartes k ON k.id = v.carte_id JOIN revisions r ON r.id = k.revision_id
                   WHERE v.le > now() - make_interval(days => %s) GROUP BY r.matiere""", (jours,)).fetchall(),
            "quiz": c.execute(
                """SELECT matiere, count(*) AS n, sum((score->>'bonnes')::int) AS bonnes, sum((score->>'total')::int) AS total
                   FROM revisions WHERE score IS NOT NULL AND (score->>'total')::int > 0 GROUP BY matiere""").fetchall(),
            "faites": c.execute(
                """SELECT matiere, count(*) AS n FROM revisions WHERE fait_le IS NOT NULL GROUP BY matiere""").fetchall(),
            "notes": c.execute(
                """SELECT matiere, le, valeur, sur, moyenne_classe, coefficient FROM pronote_notes
                   ORDER BY le NULLS FIRST""").fetchall(),
        }


# --- Pronote ----------------------------------------------------------------

ETAT_CACHE = 2.0   # secondes : une page lit 5 à 10 clés ; une seule requête pour toutes
_etat: dict = {"le": float("-inf"), "valeurs": {}, "version": 0}
_etat_verrou = threading.Lock()


def _etat_perime():
    """Après une écriture de ce processus : le cache est jeté, et une relecture déjà partie ne sera pas gardée."""
    with _etat_verrou:
        _etat["version"] += 1
        _etat["le"] = float("-inf")


def etat_valeur(cle: str):
    if time.monotonic() - _etat["le"] > ETAT_CACHE:
        version = _etat["version"]
        with connect() as c, _proprietaire(c):
            valeurs = {r["cle"]: r["valeur"] for r in c.execute("SELECT cle, valeur FROM etat").fetchall()}
        # Une écriture a eu lieu pendant la lecture (autre requête en parallèle) : ces valeurs sont peut-être
        # d'avant elle. Les garder 2 s faisait revenir l'ancien réglage (style Vigie enregistré, page en Claunote).
        with _etat_verrou:
            if _etat["version"] == version:
                _etat["valeurs"], _etat["le"] = valeurs, time.monotonic()
                return valeurs.get(cle)
        return etat_frais(cle)
    return _etat["valeurs"].get(cle)


def etat_frais(cle: str):
    """Valeur lue en base à l'instant (pas le cache de 2 s) : avant de la modifier et de la réécrire."""
    with connect() as c, _proprietaire(c):
        r = c.execute("SELECT valeur FROM etat WHERE cle = %s", (cle,)).fetchone()
    return r["valeur"] if r else None


def etat_consommer(cle: str) -> bool:
    """Vrai si la clé était posée ; la retire (demande ponctuelle du site au worker)."""
    _etat_perime()
    try:
        with connect() as c, _proprietaire(c):
            return c.execute("DELETE FROM etat WHERE cle = %s RETURNING cle", (cle,)).fetchone() is not None
    finally:
        _etat_perime()


def carte_notions(voisins: int = 4) -> tuple[list[dict], list[dict]]:
    """Carte des notions (notions.py) : (cours, liens). Chaque cours = la moyenne des vecteurs de ses passages ;
    pour chacun, ses `voisins` cours les plus proches par le sens. Ses cours seulement. Sans pgvector : rien."""
    centres = _q("""SELECT d.id, avg(p.vecteur) AS v FROM documents d JOIN passages p ON p.document_id = d.id
                  WHERE {cours} GROUP BY d.id""", cours=_cours_carte())
    with connect() as c:
        try:
            noeuds = c.execute(_q("""SELECT d.id, d.niveau, d.matiere, coalesce(nullif(d.titre, ''), d.nom) AS titre,
                                          d.chapitre, d.mots_cles, d.type
                                   FROM documents d WHERE d.id IN (SELECT x.id FROM ({centres}) x) ORDER BY d.id""", centres=centres)).fetchall()
            liens = c.execute(_q("""WITH c AS MATERIALIZED ({centres})
                                  SELECT a.id AS de, b.id AS vers, 1 - (a.v <=> b.v) AS sim FROM c a
                                  CROSS JOIN LATERAL (SELECT id, v FROM c b WHERE b.id <> a.id
                                                      ORDER BY a.v <=> b.v LIMIT %s) b""", centres=centres), (voisins,)).fetchall()
        except psycopg.Error:   # pas de pgvector (recherche par les mots seulement)
            return [], []
    return noeuds, liens


def _cours_carte(avec_matiere: bool = True) -> sql.Composed:
    return _q("d.statut = 'classe' AND p.vecteur IS NOT NULL{matiere} AND {compte}",
              matiere=sql.SQL(" AND d.matiere IS NOT NULL" if avec_matiere else ""), compte=_du_compte("d"))


def signature_carte_notions() -> str:
    """Change dès qu'un passage de ses cours est vectorisé ou retiré : la carte en cache est alors refaite."""
    with connect() as c:
        try:
            r = c.execute(_q("""SELECT count(*) AS n, coalesce(max(p.id), 0) AS m FROM passages p
                             JOIN documents d ON d.id = p.document_id
                             WHERE {cours}""", cours=_cours_carte(False))).fetchone()
        except psycopg.Error:
            return ""
    return f"{r['n']}:{r['m']}"


def cle_du_compte(nom: str, compte_id: int | None = None) -> str:
    """Clé d'état propre à un compte (Pronote, emploi du temps…) : celle d'avant pour l'admin d'origine (compte 1,
    ou le worker sans compte), « nom:<id> » pour les autres."""
    i = int(compte_id or compte_actuel() or 1)
    return nom if i == 1 else f"{nom}:{i}"


def etat_ecrire(cle: str, valeur: str | None):
    # Relue fraîche juste après une écriture de ce processus : cache jeté avant ET après (une relecture partie
    # avant la validation lirait encore l'ancienne valeur)
    _etat_perime()
    try:
        with connect() as c, _proprietaire(c):
            if valeur is None:
                c.execute("DELETE FROM etat WHERE cle = %s", (cle,))
            else:
                c.execute("INSERT INTO etat VALUES (%s, %s) ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur",
                          (cle, valeur))
    finally:
        _etat_perime()


def enregistrer_pronote(evenements: list[dict], debut, sources: list[str], notes: list[dict] | None,
                        periode: str | None):
    """Remplace la fenêtre synchronisée : un contrôle annulé côté Pronote disparaît aussi ici.

    `sources` : préfixes d'id (« cours: », « devoir: ») bien reçus ; les autres ne sont pas touchés.
    """
    with connect() as c, c.transaction():
        ids = [e["id"] for e in evenements]
        for e in evenements:
            # Même contrôle déjà connu sous un autre id (ancien id Pronote, ou devoir dont le texte a
            # changé) : on le renomme, il garde sa fiche et n'est ni re-préparé ni ré-annoncé.
            c.execute("""UPDATE pronote_evenements SET id = %(id)s WHERE id = (
                           SELECT id FROM pronote_evenements
                            WHERE id LIKE split_part(%(id)s, ':', 1) || ':%%' AND matiere = %(matiere)s
                              AND le = %(le)s AND NOT (id = ANY(%(ids)s))
                            ORDER BY revision_id IS NULL, vu_le DESC LIMIT 1)
                         AND NOT EXISTS (SELECT 1 FROM pronote_evenements WHERE id = %(id)s)""",
                      {**e, "ids": ids})
        for prefixe in sources:
            c.execute("DELETE FROM pronote_evenements WHERE le >= %s AND id LIKE %s AND NOT (id = ANY(%s))",
                      (debut, prefixe + "%", ids))
        for e in evenements:
            c.execute(
                """INSERT INTO pronote_evenements (id, genre, matiere, titre, description, le, fait)
                   VALUES (%(id)s, %(genre)s, %(matiere)s, %(titre)s, %(description)s, %(le)s, %(fait)s)
                   ON CONFLICT (compte_id, id) DO UPDATE SET genre = EXCLUDED.genre, matiere = EXCLUDED.matiere,
                     titre = EXCLUDED.titre, description = EXCLUDED.description, le = EXCLUDED.le,
                     fait = EXCLUDED.fait, vu_le = now()""", e)
        if notes is not None:
            _remplacer_notes(c, notes, periode)


def _remplacer_notes(c, notes: list[dict], periode: str | None):
    """Les notes d'une période remplacent celles d'avant (les ids Pronote changent à chaque connexion)."""
    c.execute("DELETE FROM pronote_notes WHERE periode IS NOT DISTINCT FROM %s", (periode,))
    for n in notes:
        c.execute(
            """INSERT INTO pronote_notes (id, matiere, le, valeur, sur, moyenne_classe, coefficient,
                 commentaire, periode, note_min, note_max, bonus, facultative)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (compte_id, id) DO UPDATE SET valeur = EXCLUDED.valeur, sur = EXCLUDED.sur,
                 moyenne_classe = EXCLUDED.moyenne_classe, commentaire = EXCLUDED.commentaire,
                 periode = EXCLUDED.periode, note_min = EXCLUDED.note_min, note_max = EXCLUDED.note_max,
                 bonus = EXCLUDED.bonus, facultative = EXCLUDED.facultative""",
            (n["id"], n["matiere"], n["date"], Jsonb(n["valeur"]), Jsonb(n["sur"]),
             Jsonb(n["moyenne_classe"]), n["coefficient"], n["commentaire"], periode,
             Jsonb(n.get("min")), Jsonb(n.get("max")), bool(n.get("bonus")), bool(n.get("facultative"))))


def enregistrer_periodes(periodes: list[dict]):
    """Liste des périodes de notes du compte (noms, dates, ordre de Pronote), sans toucher à celles déjà lues."""
    with connect() as c, c.transaction():
        for i, p in enumerate(periodes):
            c.execute("""INSERT INTO pronote_periodes (nom, ordre, debut, fin) VALUES (%s, %s, %s, %s)
                         ON CONFLICT (compte_id, nom) DO UPDATE SET ordre = EXCLUDED.ordre, debut = EXCLUDED.debut,
                           fin = EXCLUDED.fin""", (p["nom"], i, p.get("debut"), p.get("fin")))


def enregistrer_periode_notes(bloc: dict):
    """Une période lue sur Pronote : ses notes et ses moyennes officielles (élève, classe, par matière)."""
    with connect() as c, c.transaction():
        c.execute("""INSERT INTO pronote_periodes (nom, debut, fin, moyenne, moyenne_classe, moyennes, lu_le)
                     VALUES (%s, %s, %s, %s, %s, %s, now())
                     ON CONFLICT (compte_id, nom) DO UPDATE SET debut = coalesce(EXCLUDED.debut, pronote_periodes.debut),
                       fin = coalesce(EXCLUDED.fin, pronote_periodes.fin), moyenne = EXCLUDED.moyenne,
                       moyenne_classe = EXCLUDED.moyenne_classe, moyennes = EXCLUDED.moyennes, lu_le = now()""",
                  (bloc["periode"], bloc.get("debut"), bloc.get("fin"), Jsonb(bloc.get("moyenne")),
                   Jsonb(bloc.get("moyenne_classe")), Jsonb(bloc.get("moyennes") or [])))
        _remplacer_notes(c, bloc.get("notes") or [], bloc["periode"])


def periodes_notes() -> list[dict]:
    with connect() as c:
        return c.execute("SELECT * FROM pronote_periodes ORDER BY ordre, debut NULLS LAST").fetchall()


def resultats_donnees() -> dict:
    """Tout ce qu'il faut à la page Résultats (resultats.py) : périodes et notes du compte."""
    with connect() as c:
        return {
            "periodes": c.execute("SELECT * FROM pronote_periodes ORDER BY ordre, debut NULLS LAST").fetchall(),
            "notes": c.execute(
                """SELECT matiere, le, valeur, sur, moyenne_classe, note_min, note_max, coefficient, commentaire,
                          periode, bonus, facultative FROM pronote_notes ORDER BY le NULLS FIRST, id""").fetchall(),
        }


# Encore « à venir » : l'heure n'est pas passée. Un événement sans heure (minuit à Paris : devoir à rendre, évaluation
# datée du jour seulement) le reste jusqu'au soir. Un contrôle de 08h10 ne compte plus à 19h (pastille de Scolarité).
PAS_PASSE = """(e.le >= now() OR (e.le >= date_trunc('day', now() AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'Europe/Paris'
                 AND (e.le AT TIME ZONE 'Europe/Paris')::time = '00:00'))"""


def evenements_a_venir(genre: str | None = None, jours: int = 60, *, meme_passes: bool = False):
    """Évaluations/devoirs pas encore passés (meme_passes : tous ceux d'aujourd'hui, pour raconter la journée)."""
    debut = sql.SQL("e.le >= date_trunc('day', now() AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'Europe/Paris'"
                    if meme_passes else PAS_PASSE)
    with connect() as c:
        return c.execute(
            _q("""SELECT e.*, r.statut AS revision_statut, r.genre AS revision_genre FROM pronote_evenements e
               LEFT JOIN revisions r ON r.id = e.revision_id
               WHERE {debut} AND e.le < now() + make_interval(days => %s)
                 AND (%s::text IS NULL OR e.genre = %s)
               ORDER BY e.le""", debut=debut), (jours, genre, genre)).fetchall()


def evenement(ev_id: str):
    """Son évaluation. Deux élèves de la même classe ont le même id (tiré du contenu) : avec « Tout voir », l'admin
    tombait sur celle d'un autre et la liait à sa propre révision."""
    with connect() as c:
        return c.execute(_q("SELECT * FROM pronote_evenements WHERE id = %s AND {A_MOI}", A_MOI=sql.SQL(A_MOI)), (ev_id,)).fetchone()


def lier_revision(ev_id: str, rev_id: int):
    with connect() as c:
        c.execute(_q("UPDATE pronote_evenements SET revision_id = %s WHERE id = %s AND {A_MOI}", A_MOI=sql.SQL(A_MOI)), (rev_id, ev_id))


def notes_recentes(limite: int = 20):
    with connect() as c:
        return c.execute("SELECT * FROM pronote_notes ORDER BY le DESC NULLS LAST LIMIT %s", (limite,)).fetchall()


def nb_evaluations_proches(jours: int = 7) -> int:
    with connect() as c:
        return c.execute(_q("SELECT count(*) AS n FROM pronote_evenements e WHERE genre = 'evaluation' "
                            "AND {PAS_PASSE} AND e.le < now() + make_interval(days => %s)", PAS_PASSE=sql.SQL(PAS_PASSE)),
                         (jours,)).fetchone()["n"]


ESSAIS_DOCUMENT = 3


def cles_documents_pronote() -> list[str]:
    """Documents à ne plus demander : récupérés, liens, ou en échec après 3 essais."""
    with connect() as c:
        return [r["cle"] for r in c.execute(
            "SELECT cle FROM pronote_documents WHERE statut <> 'erreur' OR tentatives >= %s",
            (ESSAIS_DOCUMENT,)).fetchall()]


def enregistrer_document_pronote(d: dict, statut: str, kdrive_id=None, erreur=None):
    with connect() as c:
        c.execute(
            """INSERT INTO pronote_documents (cle, source, matiere, le, titre, categorie, nom, url, statut,
                 erreur, kdrive_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (compte_id, cle) DO UPDATE SET statut = EXCLUDED.statut, erreur = EXCLUDED.erreur,
                 kdrive_id = EXCLUDED.kdrive_id, url = EXCLUDED.url, tentatives = pronote_documents.tentatives + 1,
                 vu_le = now()""",
            (d["cle"], d["source"], d["matiere"], d.get("date"), d.get("titre") or "", d.get("categorie") or "",
             d["nom"], d.get("url"), statut, erreur, kdrive_id))


def documents_pronote(limite: int = 30):
    """Derniers documents des profs, avec le document Claunote une fois analysé."""
    with connect() as c:
        return c.execute(
            """SELECT p.*, d.id AS doc_id, d.statut AS doc_statut, d.titre AS doc_titre
               FROM pronote_documents p LEFT JOIN documents d ON d.kdrive_id = p.kdrive_id
               ORDER BY p.le DESC NULLS LAST, p.nom LIMIT %s""", (limite,)).fetchall()


# --- Notifications push -----------------------------------------------------

def enregistrer_abonnement(endpoint: str, p256dh: str, auth: str, appareil: str = ""):
    with connect() as c, _proprietaire(c):
        c.execute("""INSERT INTO abonnements_push (endpoint, p256dh, auth, appareil) VALUES (%s, %s, %s, %s)
                     ON CONFLICT (endpoint) DO UPDATE SET p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth,
                       appareil = EXCLUDED.appareil, vu_le = now(), compte_id = EXCLUDED.compte_id""",
                  (endpoint, p256dh, auth, appareil))


def retirer_abonnement(endpoint: str):
    with connect() as c, _proprietaire(c):
        # Au nom d'un compte : seulement ses propres appareils (le worker, lui, oublie ceux qui ont expiré)
        c.execute("DELETE FROM abonnements_push WHERE endpoint = %s "
                  "AND (claunote_compte() IS NULL OR compte_id IS NOT DISTINCT FROM claunote_compte())", (endpoint,))


def abonnements():
    """Appareils abonnés du compte de la requête (tous pour le worker et le travail interne)."""
    compte = compte_actuel()
    with connect() as c, _proprietaire(c):
        if compte is None:
            return c.execute("SELECT * FROM abonnements_push ORDER BY cree_le").fetchall()
        return c.execute("SELECT * FROM abonnements_push WHERE compte_id = %s ORDER BY cree_le", (compte,)).fetchall()


def abonnements_de(compte_id: int | None):
    """Appareils qui reçoivent une notification de ce compte ; None : ceux des admins (alertes de sécurité)."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT a.* FROM abonnements_push a LEFT JOIN comptes k ON k.id = a.compte_id
               WHERE CASE WHEN %(c)s::int IS NULL THEN coalesce(k.role, 'admin') = 'admin' AND coalesce(k.actif, true)
                          ELSE a.compte_id = %(c)s END
               ORDER BY a.cree_le""", {"c": compte_id}).fetchall()


def nb_appareils_par_compte() -> dict[int, int]:
    """Nombre d'appareils abonnés aux notifications, par compte (page Comptes de l'admin)."""
    with sans_compte(), connect() as c:
        return {r["compte_id"]: r["n"] for r in c.execute(
            "SELECT compte_id, count(*) AS n FROM abonnements_push WHERE compte_id IS NOT NULL GROUP BY compte_id")}


def notifier(cle: str, titre: str, corps: str = "", url: str = "/", statut: str = "attente", dans: int = 0) -> bool:
    """Met une notification dans la file ; faux si cette clé a déjà servi.

    Garde-fou anti-doublon : le même titre avec le même texte déjà parti (ou en file) depuis moins
    de 20 h est noté « ignore » au lieu d'être renvoyé, quelle que soit sa clé.
    """
    with connect() as c, _proprietaire(c):
        return c.execute(
            """INSERT INTO notifications (cle, titre, corps, url, cree_le, statut)
               SELECT %(cle)s, %(titre)s, %(corps)s, %(url)s, now() + make_interval(secs => %(dans)s),
                      CASE WHEN %(statut)s = 'attente' AND EXISTS (
                             SELECT 1 FROM notifications WHERE titre = %(titre)s AND corps = %(corps)s
                              AND compte_id IS NOT DISTINCT FROM claunote_compte()
                              AND statut IN ('attente', 'envoi', 'envoye')
                              AND cree_le > now() - interval '20 hours')
                           THEN 'ignore' ELSE %(statut)s END
               ON CONFLICT (cle) DO NOTHING RETURNING id""",
            {"cle": cle, "titre": titre, "corps": corps, "url": url, "statut": statut, "dans": dans}).fetchone() is not None


def notification_directe(cle: str, titre: str, corps: str, url: str) -> int | None:
    """Notification envoyée tout de suite par le site (alerte de sécurité), sans passer par la file du worker."""
    with connect() as c, _proprietaire(c):
        r = c.execute("INSERT INTO notifications (cle, titre, corps, url, statut, compte_id) "
                      "VALUES (%s, %s, %s, %s, 'envoi', NULL) "   # NULL : pour les admins
                      "ON CONFLICT (cle) DO NOTHING RETURNING id", (cle, titre, corps, url)).fetchone()
        return r["id"] if r else None


def notification_connue(cle: str) -> bool:
    with connect() as c, _proprietaire(c):
        return c.execute("SELECT 1 FROM notifications WHERE cle = %s", (cle,)).fetchone() is not None


def reserver_notifications(seulement: tuple[str, ...] | None = None):
    """Prend la file d'un coup (statut « envoi ») : un second worker, ou un tour suivant, ne peut
    pas renvoyer les mêmes. Un arrêt en plein envoi en perd au pire une, jamais de doublon.

    `seulement` : préfixes de clé à prendre (en cours ou au travail, seules les urgentes partent)."""
    with connect() as c, _proprietaire(c):
        # 20 h : une notification de la veille au soir peut attendre le silence puis une journée de travail
        c.execute("UPDATE notifications SET statut = 'ignore', erreur = 'trop ancienne' "
                  "WHERE statut = 'attente' AND cree_le <= now() - interval '20 hours'")
        filtre, params = _VIDE, ()
        if seulement is not None:
            # Préfixes terminés par « : » (« jour: ») : comparés au début de la clé
            filtre, params = sql.SQL(" AND split_part(cle, ':', 1) || ':' = ANY(%s)"), (list(seulement),)
        # cree_le dans le futur : notification programmée (test « écran verrouillé »), pas encore à envoyer
        return sorted(c.execute(_q("UPDATE notifications SET statut = 'envoi' WHERE statut = 'attente' AND cree_le <= now()"
                                   "{filtre} RETURNING *", filtre=filtre), params).fetchall(), key=lambda n: n["id"])


def oublier_notifications(prefixe: str, raison: str) -> int:
    """Retire de la file (« ignore ») les notifications pas encore parties dont la clé commence par `prefixe`."""
    with connect() as c, _proprietaire(c):
        return c.execute("UPDATE notifications SET statut = 'ignore', erreur = %s "
                         "WHERE statut = 'attente' AND starts_with(cle, %s)", (raison, prefixe)).rowcount


def remettre_en_attente(ids: list[int]):
    """Notifications réservées mais pas envoyées (heures de silence de leur compte) : de nouveau dans la file."""
    if ids:
        with connect() as c, _proprietaire(c):
            c.execute("UPDATE notifications SET statut = 'attente' WHERE id = ANY(%s) AND statut = 'envoi'", (ids,))


def maj_notification(notif_id: int, statut: str, erreur: str | None = None):
    with connect() as c, _proprietaire(c):
        c.execute("UPDATE notifications SET statut = %s, erreur = %s, envoye_le = now() WHERE id = %s",
                  (statut, erreur, notif_id))


def notifications_recentes(limite: int = 10):
    with connect() as c, _proprietaire(c):
        return c.execute(
            """SELECT * FROM notifications WHERE statut <> 'ignore'
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte()
                      OR (compte_id IS NULL AND EXISTS (SELECT 1 FROM comptes WHERE id = claunote_compte()
                                                        AND role = 'admin')))
               ORDER BY id DESC LIMIT %s""", (limite,)).fetchall()


def nouveaux_cours_sans_revision(jours: int = 7, minimum: int = 3):
    """Matière où des cours récents sont arrivés cette semaine sans aucune révision faite dessus.

    « Récents » : datés du dernier mois ou venus de Pronote, pour ignorer l'import des vieux cahiers.
    """
    with connect() as c:
        return c.execute(
            """SELECT d.niveau, d.matiere, count(*) AS n FROM documents d
               WHERE d.statut = 'classe' AND d.cree_le > now() - make_interval(days => %s)
                 AND (d.date_doc >= current_date - 30 OR d.origine ILIKE '%%pronote%%')
                 AND NOT EXISTS (SELECT 1 FROM revisions r WHERE d.id = ANY(r.doc_ids))
               GROUP BY d.niveau, d.matiere HAVING count(*) >= %s
               ORDER BY n DESC LIMIT 1""", (jours, minimum)).fetchone()


def evenements_entre(debut, fin):
    """Évaluations et devoirs Pronote entre deux dates (incluses), pour le programme d'une campagne."""
    with connect() as c:
        return c.execute("SELECT genre, matiere, titre, le FROM pronote_evenements "
                         "WHERE le >= %s AND le < %s::date + 1 ORDER BY le", (debut, fin)).fetchall()


# --- Import de dossiers entiers ------------------------------------------------

def import_connus(ids: list[int]) -> dict[int, str]:
    """Décision du tri pour chaque fichier déjà vu."""
    with connect() as c:
        rows = c.execute("SELECT kdrive_id, decision FROM import_fichiers WHERE kdrive_id = ANY(%s)", (ids,)).fetchall()
    return {r["kdrive_id"]: r["decision"] for r in rows}


def import_enregistrer(lot: str, fichiers, compte_id: int | None = None):
    """Enregistre le tri d'un lot (importation.Fichier), pour le compte qui a déposé les fichiers : celui donné,
    sinon celui du travail en cours, sinon celui noté au dépôt de chaque fichier (l'admin d'origine par défaut)."""
    fichiers = list(fichiers)
    compte_id = compte_id or compte_actuel()
    proprios = {} if compte_id else proprietaires([f.id for f in fichiers])
    with connect() as c, c.cursor() as cur:
        cur.executemany(
            """INSERT INTO import_fichiers (kdrive_id, lot, chemin, nom, taille, categorie, decision, raison,
                                            principal, groupe, ordre, sur, dossier, compte_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (kdrive_id) DO NOTHING""",
            [(f.id, lot, f.chemin, f.nom, f.taille, f.categorie, f.decision, f.raison, f.principal, f.groupe,
              f.ordre, f.sur, f.dossier, compte_id or proprios.get(f.id, 1)) for f in fichiers])


def import_lot(lot: str):
    with connect() as c:
        return c.execute("SELECT * FROM import_lots WHERE lot = %s", (lot,)).fetchone()


def import_lot_maj(lot: str, resume: str | None, compris: dict, compte_id: int | None = None):
    with connect() as c:
        c.execute("""INSERT INTO import_lots (compte_id, lot, resume, compris)
                     VALUES (coalesce(%s, claunote_compte(), 1), %s, %s, %s)
                     ON CONFLICT (compte_id, lot) DO UPDATE SET resume = coalesce(EXCLUDED.resume, import_lots.resume),
                       compris = import_lots.compris || EXCLUDED.compris, maj_le = now()""",
                  (compte_id, lot, resume, Jsonb(compris)))


def import_marquer(ids: list[int], decision: str, **champs):
    sets = _colonnes([k for k in champs if k in {"groupe", "ordre", "sur", "principal"}], ", {} = %s", "")
    with connect() as c:
        return c.execute(_q("UPDATE import_fichiers SET decision = %s{sets} WHERE kdrive_id = ANY(%s)", sets=sets),
                         (decision, *[v for k, v in champs.items() if k in {"groupe", "ordre", "sur", "principal"}],
                          ids)).rowcount


def import_oublier(ids: list[int]):
    with connect() as c:
        c.execute("DELETE FROM import_fichiers WHERE kdrive_id = ANY(%s)", (ids,))


def import_fichiers(decision: str, ids: list[int] | None = None):
    with connect() as c:
        if ids is None:
            return c.execute("SELECT * FROM import_fichiers WHERE decision = %s ORDER BY lot, groupe, ordre, chemin",
                             (decision,)).fetchall()
        return c.execute("SELECT * FROM import_fichiers WHERE decision = %s AND kdrive_id = ANY(%s) "
                         "ORDER BY groupe, ordre", (decision, ids)).fetchall()


def import_a_executer():
    """Choix faits sur le site, que le worker applique dans kDrive."""
    with connect() as c:
        return c.execute("SELECT * FROM import_fichiers WHERE decision IN ('supprimer', 'garder') "
                         "ORDER BY kdrive_id").fetchall()


def import_groupe(groupe: str):
    with connect() as c:
        return c.execute("SELECT * FROM import_fichiers WHERE groupe = %s AND decision = 'page' ORDER BY ordre",
                         (groupe,)).fetchall()


def import_groupes(sur: bool) -> list[str]:
    with connect() as c:
        rows = c.execute("SELECT DISTINCT groupe FROM import_fichiers WHERE decision = 'page' AND sur = %s "
                         "ORDER BY groupe", (sur,)).fetchall()
    return [r["groupe"] for r in rows]


def import_groupes_a_fusionner() -> list[dict]:
    """Groupes de scans sûrs, avec le compte qui les a déposés (deux comptes peuvent avoir le même nom de groupe)."""
    with connect() as c:
        return c.execute("SELECT DISTINCT compte_id, groupe FROM import_fichiers WHERE decision = 'page' AND sur "
                         "ORDER BY groupe, compte_id").fetchall()


def variantes_de(kdrive_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM import_fichiers WHERE decision = 'variante' AND principal = %s "
                         "ORDER BY kdrive_id", (kdrive_id,)).fetchall()


def import_basculer(ancien: int, nouveau: int):
    """L'analyse du fichier principal a échoué : son autre format est analysé à sa place."""
    with connect() as c:
        c.execute("UPDATE import_fichiers SET decision = 'analyser', principal = NULL, raison = %s "
                  "WHERE kdrive_id = %s", ("l'autre format n'a pas pu être lu", nouveau))
        c.execute("UPDATE import_fichiers SET principal = %s WHERE decision = 'variante' AND principal = %s",
                  (nouveau, ancien))
        c.execute("UPDATE import_fichiers SET decision = 'variante', principal = %s WHERE kdrive_id = %s",
                  (nouveau, ancien))


def nb_import_a_confirmer() -> int:
    """Fichiers inutiles proposés à la suppression, scans au découpage incertain, documents peut-être personnels."""
    with connect() as c:
        return c.execute(
            _q("""SELECT (SELECT count(*) FROM import_fichiers WHERE decision = 'inutile' AND {A_MOI})
                    + (SELECT count(DISTINCT groupe) FROM import_fichiers WHERE decision = 'page' AND NOT sur AND {A_MOI})
                    + (SELECT count(*) FROM sensibles WHERE decision = 'doute' AND {A_MOI}) AS n""", A_MOI=sql.SQL(A_MOI))
        ).fetchone()["n"]


def import_bilan():
    """Par lot : combien de fichiers dans chaque état (page Import)."""
    with connect() as c:
        rows = c.execute(
            """SELECT f.lot, max(f.cree_le) AS le, count(*) AS total,
                      count(*) FILTER (WHERE f.decision IN ('analyser', 'fait', 'suspendu') AND f.categorie = 'document'
                                         AND f.principal IS NULL) AS documents,
                      count(*) FILTER (WHERE f.decision IN ('analyser', 'suspendu')) AS en_attente,
                      count(*) FILTER (WHERE f.decision = 'variante' OR (f.decision = 'fait' AND f.principal IS NOT NULL
                                                                         AND f.categorie = 'document')) AS variantes,
                      count(*) FILTER (WHERE f.decision = 'fusionne') AS pages_fusionnees,
                      count(DISTINCT f.groupe) FILTER (WHERE f.decision = 'fusionne') AS fusions,
                      count(*) FILTER (WHERE f.decision = 'inutile') AS inutiles,
                      count(*) FILTER (WHERE f.categorie <> 'document' AND f.decision IN ('supprimer', 'garder', 'fait'))
                        AS inutiles_traites,
                      l.resume, l.compris
               FROM import_fichiers f LEFT JOIN import_lots l ON l.lot = f.lot AND l.compte_id = f.compte_id
               GROUP BY f.compte_id, f.lot, l.resume, l.compris ORDER BY max(f.cree_le) DESC LIMIT 12""").fetchall()
    return rows


def import_dossiers(lot: str) -> dict[str, int]:
    """Dossiers d'un lot qui contiennent des documents gardés, avec leur nombre de documents."""
    with connect() as c:
        rows = c.execute(
            """SELECT regexp_replace(chemin, '/?[^/]*$', '') AS dossier, count(*) AS n FROM import_fichiers
               WHERE lot = %s AND categorie = 'document' AND decision IN ('analyser', 'fait', 'page')
                 AND principal IS NULL
               GROUP BY 1 ORDER BY 1""", (lot,)).fetchall()
    return {r["dossier"]: r["n"] for r in rows}


# --- Fiabilité : file d'attente, reprises, journal des appels à Claude ---------------

def statuts_kdrive(ids: list[int]) -> dict[int, dict]:
    """{kdrive_id: {statut, essais}} des fichiers déjà connus (une requête pour toute l'inbox)."""
    with connect() as c:
        rows = c.execute("SELECT kdrive_id, statut, essais, relire, compte_id FROM documents WHERE kdrive_id = ANY(%s)",
                         (ids,)).fetchall()
    return {r["kdrive_id"]: r for r in rows}


def documents_orphelins(dans_inbox: list[int], limite: int = 10):
    """Documents restés « nouveau » alors que leur fichier n'est plus dans l'inbox.

    Ça arrivait quand le worker s'arrêtait entre le déplacement du scan et l'enregistrement
    de l'analyse : le fichier est rangé quelque part dans kDrive, il faut le relire.
    """
    with connect() as c:
        return c.execute(
            """SELECT * FROM documents WHERE statut = 'nouveau' AND NOT (kdrive_id = ANY(%s))
                 AND maj_le < now() - interval '30 minutes' ORDER BY id LIMIT %s""",
            (dans_inbox, limite)).fetchall()


def compter_essai(table: str, ligne_id: int) -> int:
    """Une panne de Claude de plus sur ce document ou cette révision ; renvoie le total."""
    if table not in ("documents", "revisions", "campagnes"):
        raise ValueError(table)
    with connect() as c:
        return c.execute(_q("UPDATE {table} SET essais = essais + 1 WHERE id = %s RETURNING essais", table=sql.Identifier(table)),
                         (ligne_id,)).fetchone()["essais"]


def revisions_sans_pdf(limite: int = 5):
    """Révisions prêtes dont la copie PDF dans kDrive a échoué (kDrive en panne à ce moment-là)."""
    with connect() as c:
        return c.execute(
            """SELECT r.*, k.titre AS campagne_titre FROM revisions r LEFT JOIN campagnes k ON k.id = r.campagne_id
               WHERE r.statut = 'pret' AND r.kdrive_id IS NULL AND r.pdf_essais < 5 AND r.genre <> 'oral'
                 AND r.cree_le > now() - interval '30 days' ORDER BY r.id LIMIT %s""", (limite,)).fetchall()


def maj_pdf_revision(rev_id: int, kdrive_id: int | None):
    with connect() as c:
        c.execute("UPDATE revisions SET kdrive_id = coalesce(%s, kdrive_id), pdf_essais = pdf_essais + 1 "
                  "WHERE id = %s", (kdrive_id, rev_id))


def import_a_comprendre(lot: str, compte_id: int | None = None):
    """Le lot a besoin de la passe IA sur ses noms de dossiers, faite dès que Claude est disponible."""
    with connect() as c:
        c.execute("""INSERT INTO import_lots (compte_id, lot, a_comprendre) VALUES (coalesce(%s, claunote_compte(), 1), %s, true)
                     ON CONFLICT (compte_id, lot) DO UPDATE SET a_comprendre = true""", (compte_id, lot))


def lots_a_comprendre() -> list[dict]:
    """[{compte_id, lot}] : chaque lot est compris avec les matières de son compte."""
    with connect() as c:
        return c.execute("SELECT compte_id, lot FROM import_lots WHERE a_comprendre ORDER BY maj_le").fetchall()


def lot_compris(lot: str, compte_id: int | None = None):
    with connect() as c:
        c.execute("UPDATE import_lots SET a_comprendre = false, maj_le = now() "
                  "WHERE lot = %s AND compte_id = coalesce(%s, claunote_compte(), 1)", (lot, compte_id))


def journal_ia(tache: str, modele: str, resultat: str, duree: float = 0, jetons_entree: int = 0,
               jetons_sortie: int = 0, detail: str | None = None):
    with connect() as c:
        c.execute("INSERT INTO appels_ia (tache, modele, resultat, duree, jetons_entree, jetons_sortie, detail, "
                  "compte_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                  (tache or "?", modele, resultat, duree, jetons_entree, jetons_sortie, detail, compte_actuel()))


def appels_ia(limite: int = 25, compte_id: int | None = None, tous: bool = True):
    """Derniers appels à Claude (page État) : tous pour l'admin, sinon seulement ceux de ce compte."""
    with connect() as c:
        if tous:
            return c.execute("SELECT * FROM appels_ia ORDER BY id DESC LIMIT %s", (limite,)).fetchall()
        return c.execute("SELECT * FROM appels_ia WHERE compte_id = %s ORDER BY id DESC LIMIT %s",
                         (compte_id, limite)).fetchall()


def bilan_ia(heures: int = 24, compte_id: int | None = None, tous: bool = True):
    """Appels réussis par modèle sur les dernières heures (page État) : tous pour l'admin, sinon ceux du compte."""
    with connect() as c:
        if not tous:
            return c.execute(
                """SELECT modele, count(*) FILTER (WHERE resultat = 'ok') AS appels,
                          count(*) FILTER (WHERE resultat = 'escalade') AS escalades,
                          coalesce(round(sum(duree) FILTER (WHERE resultat = 'ok') / 60), 0) AS minutes,
                          coalesce(sum(jetons_sortie), 0) AS jetons_sortie
                   FROM appels_ia WHERE le > now() - make_interval(hours => %s) AND compte_id = %s
                   GROUP BY modele ORDER BY appels DESC""", (heures, compte_id)).fetchall()
        return c.execute(
            """SELECT modele, count(*) FILTER (WHERE resultat = 'ok') AS appels,
                      count(*) FILTER (WHERE resultat = 'escalade') AS escalades,
                      coalesce(round(sum(duree) FILTER (WHERE resultat = 'ok') / 60), 0) AS minutes,
                      coalesce(sum(jetons_sortie), 0) AS jetons_sortie
               FROM appels_ia WHERE le > now() - make_interval(hours => %s)
               GROUP BY modele ORDER BY appels DESC""", (heures,)).fetchall()


def appels_ia_depuis(compte_id: int, depuis) -> int:
    """Appels à Claude lancés pour ce compte depuis `depuis` (plafond.py)."""
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM appels_ia WHERE compte_id = %s AND le >= %s",
                         (compte_id, depuis)).fetchone()["n"]


def bilan_ia_comptes(heures: int = 24):
    """Appels à Claude par compte sur les dernières heures (page État) : qui consomme le forfait."""
    with connect() as c:
        return c.execute(
            """SELECT a.compte_id, coalesce(k.nom, k.identifiant) AS nom, count(*) AS appels,
                      coalesce(sum(a.jetons_sortie), 0) AS jetons_sortie
               FROM appels_ia a LEFT JOIN comptes k ON k.id = a.compte_id
               WHERE a.le > now() - make_interval(hours => %s)
               GROUP BY a.compte_id, k.nom, k.identifiant ORDER BY appels DESC""", (heures,)).fetchall()


def file_attente() -> dict:
    """Ce qui attend le worker (page État et bandeau)."""
    with connect() as c:
        return c.execute(
            """SELECT (SELECT count(*) FROM import_fichiers f LEFT JOIN documents d ON d.kdrive_id = f.kdrive_id
                        WHERE f.decision = 'analyser' AND f.categorie = 'document'
                          AND coalesce(d.statut, 'nouveau') = 'nouveau') AS scans,
                      (SELECT count(*) FROM documents WHERE statut = 'reclasser') AS reclassements,
                      (SELECT count(*) FROM revisions WHERE statut = 'en_attente') AS revisions,
                      (SELECT count(*) FROM campagnes WHERE statut = 'en_attente') AS campagnes""").fetchone()


# --- Documents personnels (sensible.py) --------------------------------------------------

def sensible_noter(kdrive_id: int, nom: str, chemin: str, categorie: str | None, raisons: list[str],
                   decision: str, pages: str | None = None) -> int:
    with connect() as c:
        return c.execute(
            """INSERT INTO sensibles (kdrive_id, nom, chemin, categorie, raisons, pages, decision)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (kdrive_id, nom, chemin, categorie, raisons, pages, decision)).fetchone()["id"]


def sensible_decision(kdrive_id: int) -> str | None:
    """Dernière décision connue pour ce fichier (« analyser » : tu as dit que ce n'était pas personnel)."""
    with connect() as c:
        r = c.execute("SELECT decision FROM sensibles WHERE kdrive_id = %s ORDER BY id DESC LIMIT 1",
                      (kdrive_id,)).fetchone()
    return r["decision"] if r else None


def sensibles(decision: str | None = None, jours: int = 30):
    with connect() as c:
        if decision:
            return c.execute("SELECT * FROM sensibles WHERE decision = %s ORDER BY id DESC", (decision,)).fetchall()
        return c.execute("SELECT * FROM sensibles WHERE decision IN ('corbeille', 'supprime') "
                         "AND le > now() - make_interval(days => %s) ORDER BY id DESC LIMIT 100", (jours,)).fetchall()


def sensible_choisir(ids: list[int], decision: str) -> list[dict]:
    """Doutes tranchés sur le site ; renvoie les lignes concernées."""
    with connect() as c:
        return c.execute("UPDATE sensibles SET decision = %s, le = now() WHERE id = ANY(%s) AND decision = 'doute' "
                         "RETURNING *", (decision, ids)).fetchall()


# --- Gros scans découpés (decoupage.py) -----------------------------------------------------

def decoupage(kdrive_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM decoupages WHERE kdrive_id = %s", (kdrive_id,)).fetchone()


def decoupage_maj(kdrive_id: int, **champs):
    """Crée ou complète l'état d'un découpage (reprise après une limite, une panne, un redémarrage)."""
    permis = {"nom", "chemin", "pages", "statut", "lecture", "coupes", "plan"}
    champs = {k: (Jsonb(v) if k in {"lecture", "coupes", "plan"} and v is not None else v)
              for k, v in champs.items() if k in permis}
    cols = ["kdrive_id", *champs]
    maj = sql.SQL(", ").join([*(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(k)) for k in champs),
                              sql.SQL("maj_le = now()")])
    with connect() as c:
        c.execute(_q("INSERT INTO decoupages ({cols}) VALUES ({valeurs}) "
                     "ON CONFLICT (kdrive_id) DO UPDATE SET {maj}", cols=sql.SQL(", ").join(map(sql.Identifier, cols)),
                     valeurs=sql.SQL(", ").join([sql.Placeholder()] * len(cols)), maj=maj), (kdrive_id, *champs.values()))


def decoupages(limite: int = 10):
    with connect() as c:
        return c.execute("SELECT kdrive_id, nom, chemin, pages, statut, plan, coupes, maj_le FROM decoupages "
                         "ORDER BY maj_le DESC LIMIT %s", (limite,)).fetchall()


# --- Demander (chat) -----------------------------------------------------------

def cours_pour_question(requete: str, niveau: str | None = None, matiere: str | None = None, limite: int = 5,
                        avec_texte: bool = False, statuts=("classe",)):
    """Cours classés qui contiennent des mots de la question (« mot1 | mot2 »), les plus pertinents d'abord,
    avec un extrait où les mots sont entre ** (Markdown gras)."""
    if not requete.strip():
        return []
    texte = sql.SQL(", transcription" if avec_texte else "")
    with connect() as c:
        return c.execute(
            _q("""SELECT id, nom, titre, niveau, matiere, type, statut, resume{texte},
                       ts_headline('french', coalesce(transcription, ''), requete,
                                   'StartSel=**, StopSel=**, MaxFragments=2, MaxWords=35, MinWords=12, '
                                   'FragmentDelimiter=" … "') AS extrait
                FROM documents, to_tsquery('french', %(q)s) AS requete
                WHERE statut = ANY(%(statuts)s) AND recherche @@ requete
                  AND (%(niveau)s::text IS NULL OR niveau = %(niveau)s)
                  AND (%(matiere)s::text IS NULL OR matiere = %(matiere)s)
                ORDER BY ts_rank(recherche, requete) DESC LIMIT %(limite)s""", texte=texte),
            {"q": requete, "niveau": niveau or None, "matiere": matiere or None, "limite": limite,
             "statuts": list(statuts)}).fetchall()


def creer_conversation(titre: str, niveau: str | None = None, matiere: str | None = None) -> int:
    with connect() as c:
        return c.execute("INSERT INTO conversations (titre, niveau, matiere) VALUES (%s, %s, %s) RETURNING id",
                         (titre, niveau or None, matiere or None)).fetchone()["id"]


def conversation(conv_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM conversations WHERE id = %s", (conv_id,)).fetchone()


def conversations(limite: int = 20):
    with connect() as c:
        return c.execute("SELECT k.*, count(m.id) AS nb FROM conversations k LEFT JOIN messages m "
                         "ON m.conversation_id = k.id GROUP BY k.id ORDER BY k.maj_le DESC LIMIT %s",
                         (limite,)).fetchall()


def supprimer_conversation(conv_id: int):
    with connect() as c:
        c.execute("DELETE FROM conversations WHERE id = %s", (conv_id,))


def ajouter_message(conv_id: int, role: str, contenu: str = "", statut: str = "pret", reperes=None, web=None,
                    modele: str | None = None) -> int:
    with connect() as c, c.transaction():
        c.execute("UPDATE conversations SET maj_le = now() WHERE id = %s", (conv_id,))
        return c.execute(
            "INSERT INTO messages (conversation_id, role, contenu, statut, reperes, sources_web, modele) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (conv_id, role, contenu, statut, Jsonb(reperes or {}), Jsonb(web or []), modele)).fetchone()["id"]


def message(msg_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM messages WHERE id = %s", (msg_id,)).fetchone()


def messages(conv_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM messages WHERE conversation_id = %s ORDER BY id", (conv_id,)).fetchall()


def maj_message(msg_id: int, statut: str, contenu: str = "", reperes=None, web=None, modele: str | None = None,
                erreur: str | None = None, role: str | None = None, detail: str | None = None):
    """`role` : « local » quand l'IA, en pause, a été remplacée par la recherche dans les cours."""
    with connect() as c:
        c.execute("UPDATE messages SET statut = %s, contenu = %s, reperes = %s, sources_web = %s, modele = %s, "
                  "erreur = %s, role = coalesce(%s, role), detail = %s WHERE id = %s",
                  (statut, contenu, Jsonb(reperes or {}), Jsonb(web or []), modele, erreur, role, detail, msg_id))


def voisins(requete: str, limite: int = 12):
    """Cours classés qui partagent le plus de mots avec un texte (classement sans IA, local.py)."""
    if not requete.strip():
        return []
    with connect() as c:
        return c.execute(
            """SELECT id, niveau, matiere, type, ts_rank(recherche, requete) AS score
               FROM documents, to_tsquery('french', %s) AS requete
               WHERE statut = 'classe' AND recherche @@ requete
               ORDER BY score DESC LIMIT %s""", (requete, limite)).fetchall()


# --- File d'analyse (page Analyses) ------------------------------------------------------

def file_analyse(limite: int = 200):
    """Fichiers de l'inbox qui attendent l'analyse (ou suspendus), les documents des profs d'abord."""
    with connect() as c:
        return c.execute(
            """SELECT f.kdrive_id, f.nom, f.chemin, f.lot, f.taille, f.decision, f.moteur, f.cree_le,
                      d.id AS doc_id, coalesce(d.essais, 0) AS essais, coalesce(d.relire, false) AS attend_claude
               FROM import_fichiers f LEFT JOIN documents d ON d.kdrive_id = f.kdrive_id
               WHERE f.categorie = 'document' AND f.decision IN ('analyser', 'suspendu') AND NOT f.dossier
                 AND coalesce(d.statut, 'nouveau') = 'nouveau'
               ORDER BY f.decision = 'suspendu', f.chemin NOT LIKE 'Pronote/%%', f.cree_le, f.chemin
               LIMIT %s""", (limite,)).fetchall()


def file_choisir(ids: list[int], action: str) -> int:
    """Action de masse sur la file : suspendre, reprendre, local, claude, auto (selon le réglage), supprimer."""
    changement = {"suspendre": "decision = 'suspendu'", "reprendre": "decision = 'analyser'", "local": "moteur = 'local'",
                  "claude": "moteur = 'claude'", "auto": "moteur = NULL", "supprimer": "decision = 'supprimer'"}[action]
    avant = {"suspendre": "('analyser')", "reprendre": "('suspendu')"}.get(action, "('analyser', 'suspendu')")
    with connect() as c, c.transaction():
        n = c.execute(_q("UPDATE import_fichiers SET {changement} WHERE kdrive_id = ANY(%s) AND decision IN {avant}",
                         changement=sql.SQL(changement), avant=sql.SQL(avant)),
                      (ids,)).rowcount
        if action == "supprimer":  # analyse jamais finie : rien à garder
            c.execute("DELETE FROM documents WHERE kdrive_id = ANY(%s) AND statut = 'nouveau'", (ids,))
    return n


def import_choix(ids: list[int]) -> tuple[set[int], dict[int, str]]:
    """(fichiers suspendus, {fichier: moteur choisi à la main}) parmi ces fichiers de l'inbox."""
    with connect() as c:
        rows = c.execute("SELECT kdrive_id, decision, moteur FROM import_fichiers WHERE kdrive_id = ANY(%s) "
                         "AND (decision = 'suspendu' OR moteur IS NOT NULL)", (ids,)).fetchall()
    return ({r["kdrive_id"] for r in rows if r["decision"] == "suspendu"},
            {r["kdrive_id"]: r["moteur"] for r in rows if r["moteur"]})


def a_relire(limite: int = 10):
    """Documents analysés sans Claude, à relire par Claude quand il est disponible."""
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE relire AND statut NOT IN ('nouveau', 'reclasser') "
                         "ORDER BY maj_le LIMIT %s", (limite,)).fetchall()


def nb_a_relire() -> int:
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM documents WHERE relire AND statut NOT IN ('nouveau', 'reclasser')"
                         ).fetchone()["n"]


def marquer_relire(ids: list[int], valeur: bool = True) -> int:
    with connect() as c:
        return c.execute("UPDATE documents SET relire = %s WHERE id = ANY(%s) AND statut NOT IN ('nouveau', 'reclasser')",
                         (valeur, ids)).rowcount


def annuler_relectures() -> int:
    with connect() as c:
        return c.execute("UPDATE documents SET relire = false WHERE relire").rowcount


def noter_controle(tache: str, accord: bool, detail: str = ""):
    with connect() as c:
        c.execute("INSERT INTO controles (tache, accord, detail) VALUES (%s, %s, %s)", (tache, accord, detail[:500]))


def fiabilite_locale(jours: int = 30) -> dict:
    """Accord du modèle local avec Claude sur les contrôles récents."""
    with connect() as c:
        r = c.execute("SELECT count(*) AS n, count(*) FILTER (WHERE accord) AS accords FROM controles "
                      "WHERE le > now() - make_interval(days => %s)", (jours,)).fetchone()
        derniers = c.execute("SELECT le, tache, accord, detail FROM controles ORDER BY le DESC LIMIT 8").fetchall()
    return {"n": r["n"], "accords": r["accords"], "taux": r["accords"] / r["n"] if r["n"] else None,
            "derniers": derniers}


# --- Passages (index.py) -----------------------------------------------------------------

STATUTS_UTILES = ("classe", "a_verifier", "hors_cours")  # tout ce qui a été lu, même rangé à part
DISTANCE_MAX = 0.6  # distance cosinus au-delà de laquelle un passage n'a plus de rapport avec la question
_vecteurs = {"ok": None}


def vecteurs_possibles() -> bool:
    """pgvector est installé dans la base (image pgvector/pgvector de docker-compose)."""
    if _vecteurs["ok"] is None:
        with connect() as c:
            _vecteurs["ok"] = c.execute("SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                                        "WHERE table_name = 'passages' AND column_name = 'vecteur') AS ok"
                                        ).fetchone()["ok"]
    return _vecteurs["ok"]


def a_indexer(limite: int = 20):
    """Documents lus dont les passages manquent ou sont plus anciens que la dernière modification."""
    with connect() as c:
        return c.execute("SELECT id, nom, titre, transcription FROM documents WHERE statut = ANY(%s) "
                         "AND coalesce(transcription, '') <> '' AND (indexe_le IS NULL OR indexe_le < maj_le) "
                         "ORDER BY maj_le DESC LIMIT %s", (list(STATUTS_UTILES), limite)).fetchall()


def passages_existants(doc_id: int) -> list[tuple[str, str | None]]:
    """(texte, vecteur) des passages déjà indexés d'un document, dans l'ordre (vecteur en texte pgvector)."""
    with connect() as c:
        colonne = sql.SQL("vecteur::text" if vecteurs_possibles() else "NULL")
        return [(r["texte"], r["v"]) for r in c.execute(
            _q("SELECT texte, {colonne} AS v FROM passages WHERE document_id = %s ORDER BY rang", colonne=colonne), (doc_id,)).fetchall()]


def marquer_indexe(doc_id: int):
    """Texte inchangé depuis le dernier index : rien à refaire, on note seulement la date."""
    with connect() as c:
        c.execute("UPDATE documents SET indexe_le = now() WHERE id = %s", (doc_id,))


def remplacer_passages(doc_id: int, textes: list[str], vecteurs: list | None = None):
    """`vecteurs` : un par passage (None pour un passage dont le sens sera calculé plus tard), ou None."""
    avec = vecteurs is not None and vecteurs_possibles()
    with connect() as c, c.transaction():
        c.execute("DELETE FROM passages WHERE document_id = %s", (doc_id,))
        for rang, texte in enumerate(textes):
            if avec and vecteurs[rang] is not None:
                c.execute("INSERT INTO passages (document_id, rang, texte, vecteur) VALUES (%s, %s, %s, %s::vector)",
                          (doc_id, rang, texte, str(vecteurs[rang])))
            else:
                c.execute("INSERT INTO passages (document_id, rang, texte) VALUES (%s, %s, %s)", (doc_id, rang, texte))
        c.execute("UPDATE documents SET indexe_le = now() WHERE id = %s", (doc_id,))


def passages_sans_vecteur(limite: int = 64):
    if not vecteurs_possibles():
        return []
    with connect() as c:
        return c.execute("SELECT id, texte FROM passages WHERE vecteur IS NULL ORDER BY id LIMIT %s",
                         (limite,)).fetchall()


def poser_vecteurs(ids: list[int], vecteurs: list):
    with connect() as c, c.transaction():
        for i, v in zip(ids, vecteurs):
            c.execute("UPDATE passages SET vecteur = %s::vector WHERE id = %s", (str(v), i))


def bilan_index() -> dict:
    with connect() as c:
        r = c.execute(
            """SELECT (SELECT count(*) FROM documents WHERE statut = ANY(%(s)s)
                        AND coalesce(transcription, '') <> '') AS documents,
                      (SELECT count(*) FROM documents WHERE statut = ANY(%(s)s) AND coalesce(transcription, '') <> ''
                        AND indexe_le IS NOT NULL AND indexe_le >= maj_le) AS indexes,
                      (SELECT count(*) FROM passages) AS passages""", {"s": list(STATUTS_UTILES)}).fetchone()
        r["vecteurs"] = c.execute("SELECT count(vecteur) AS n FROM passages").fetchone()["n"] \
            if vecteurs_possibles() else None
    return r


def _filtres_passages(niveau, matiere, statuts, sauf_matieres=None) -> tuple[sql.SQL, dict]:
    return (sql.SQL("d.statut = ANY(%(statuts)s) AND (%(niveau)s::text IS NULL OR d.niveau = %(niveau)s) "
                    "AND (%(matiere)s::text IS NULL OR d.matiere = %(matiere)s) "
                    "AND coalesce(d.matiere, '') <> ALL(%(sauf)s::text[])"),
            {"statuts": list(statuts), "niveau": niveau or None, "matiere": matiere or None,
             "sauf": [m for m in (sauf_matieres or []) if m]})


def chercher_passages(requete: str, vecteur: list | None = None, niveau: str | None = None,
                      matiere: str | None = None, limite: int = 8, statuts=STATUTS_UTILES,
                      sauf_matieres: list[str] | None = None, tags: list[str] | None = None) -> list[dict]:
    """Passages les plus utiles pour une question : par les mots et par le sens, fusionnés (rangs réciproques).

    Chaque passage vient avec son document et un extrait où les mots de la question sont en **gras**.
    `sauf_matieres` : chercher ailleurs que dans ces matières (autres_matieres.py). La visibilité est celle
    du compte en cours (row-level security sur documents et passages).
    `tags` : la question nomme ces tags (tags.dans_texte) ; les passages des cours qui les portent remontent.
    """
    where, p = _filtres_passages(niveau, matiere, statuts, sauf_matieres)
    p["tags"] = list(tags or [])
    rangs: dict[int, float] = {}
    du_tag: set[int] = set()
    with connect() as c:
        if requete.strip():
            mots = c.execute(
                _q("""SELECT p.id, d.tags && %(tags)s::text[] AS du_tag FROM passages p JOIN documents d ON d.id = p.document_id,
                           to_tsquery('french', %(q)s) AS requete
                    WHERE {where} AND p.recherche @@ requete
                    ORDER BY ts_rank(p.recherche, requete) DESC LIMIT 25""", where=where), {**p, "q": requete}).fetchall()
            for rang, r in enumerate(mots):
                rangs[r["id"]] = rangs.get(r["id"], 0) + 1 / (60 + rang)
                if r["du_tag"]:
                    du_tag.add(r["id"])
        if vecteur is not None and vecteurs_possibles():
            sens = c.execute(
                _q("""SELECT p.id, d.tags && %(tags)s::text[] AS du_tag FROM passages p JOIN documents d ON d.id = p.document_id
                    WHERE {where} AND p.vecteur IS NOT NULL AND p.vecteur <=> %(v)s::vector < %(dmax)s
                    ORDER BY p.vecteur <=> %(v)s::vector LIMIT 25""", where=where),
                {**p, "v": str(vecteur), "dmax": DISTANCE_MAX}).fetchall()
            for rang, r in enumerate(sens):
                rangs[r["id"]] = rangs.get(r["id"], 0) + 1 / (60 + rang)
                if r["du_tag"]:
                    du_tag.add(r["id"])
        for i in du_tag:   # le cours porte le tag nommé : autant qu'être premier d'une des deux listes
            rangs[i] += 1 / 60
        meilleurs = sorted(rangs, key=rangs.get, reverse=True)[:limite]
        if not meilleurs:
            return []
        lignes = c.execute(
            """SELECT p.id, p.document_id, p.rang, p.texte, d.nom, d.titre, d.niveau, d.matiere, d.type, d.statut, d.compte_id, d.tags,
                      ts_headline('french', p.texte, to_tsquery('french', %(q)s),
                                  'StartSel=**, StopSel=**, MaxFragments=2, MaxWords=40, MinWords=15, '
                                  'FragmentDelimiter=" … "') AS extrait
               FROM passages p JOIN documents d ON d.id = p.document_id WHERE p.id = ANY(%(ids)s)""",
            {"q": requete or "", "ids": meilleurs}).fetchall()
    par_id = {l["id"]: l for l in lignes}
    return [par_id[i] for i in meilleurs if i in par_id]


# --- Actualités (actualites.py) ------------------------------------------------

# Ce qui va dans « Pour toi » : un sujet suivi (jugé assez important par l'IA quand elle a trié), ou un flux
# marqué « tout m'intéresse »
PERTINENT = ("((cardinality(a.sujets) > 0 AND (a.tri <> 'ia' OR a.score >= %(seuil)s)) OR f.notifier)")
# Nombre de sources différentes qui racontent la même information (sur 3 jours) : une histoire très reprise compte plus
COUVERTURE = ("(CASE WHEN a.evenement IS NULL THEN 1 ELSE (SELECT count(DISTINCT a2.flux_id) FROM articles a2 "
              "WHERE a2.evenement = a.evenement AND a2.compte_id = a.compte_id AND a2.publie_le > a.publie_le - interval '3 days' "
              "AND a2.publie_le < a.publie_le + interval '3 days') END)")
SEUIL_POUR_TOI = 0.5


def _du_compte(alias: str = "a") -> sql.Composable:
    """Filtre explicite sur le compte en cours, en plus de la row-level security : la règle de la base
    (« compte_id = claunote_compte() OR claunote_tout() ») ne peut pas se servir d'un index, la base lisait alors les
    articles de tous les comptes, ligne par ligne. Rien de plus large que la règle : « Tout voir » et le travail
    interne (sans compte) gardent tout."""
    ctx = _compte.get()
    if not alias.isidentifier():   # alias de table écrit dans le code (« a », « d »…), jamais une saisie
        raise ValueError(alias)
    return sql.SQL("{}.compte_id = {}").format(sql.SQL(alias), sql.Literal(int(ctx[0]))) if ctx and not ctx[1] \
        else sql.SQL("true")


@contextmanager
def _ids_sans_rls(c):
    """Le temps du bloc, la connexion lit en propriétaire des tables, sans la row-level security, pour choisir des
    identifiants : d'articles avec un filtre explicite sur le compte (_du_compte, exactement la règle par_compte des
    articles), ou de documents qui contiennent une recherche. Sous la règle, la base ne peut pas se servir des index
    du texte (recherche @@, LIKE des trigrammes : fonctions non « leakproof », évaluées seulement après la règle) :
    une recherche lisait toute la table, articles des autres comptes compris (~650 Mo avec trois fils en miroir).
    Les lignes montrées sont toujours relues ensuite sous la règle, par leurs identifiants : rien d'un autre compte
    ne peut s'afficher, même par erreur. SET LOCAL : la règle revient à la fin de la transaction, erreur comprise."""
    if _compte.get() is None:   # travail interne : déjà sans règle
        yield
        return
    with c.transaction():
        c.execute("SET LOCAL ROLE NONE")
        yield


# Lecture/écriture en propriétaire des tables, le temps d'un bloc (mêmes garanties : la lecture seule de « Voir en
# tant que » reste, la règle revient à la fin de la transaction)
_proprietaire = _ids_sans_rls


def sujets(comptes: bool = True):
    """Sujets suivis ; comptes=False : sans le nombre d'articles de chacun (la page Actualités n'en montre pas, le
    worker non plus : il les relisait une quinzaine de fois par tour de 30 s, toute la table des articles de chaque
    compte à chaque fois)."""
    if not comptes:
        with connect() as c:
            return c.execute("""SELECT s.*, f.id AS recherche_id, f.erreur AS recherche_erreur, NULL::bigint AS n
                                FROM sujets s LEFT JOIN flux f ON f.sujet_id = s.id ORDER BY s.nom""").fetchall()
    with connect() as c:
        return c.execute(
            # Les articles comptés en un seul passage (avant : un parcours complet de la table par sujet)
            _q("""SELECT s.*, f.id AS recherche_id, f.erreur AS recherche_erreur, coalesce(c.n, 0) AS n
               FROM sujets s LEFT JOIN flux f ON f.sujet_id = s.id
               LEFT JOIN (SELECT x.sujet, count(*) AS n FROM articles a, unnest(a.sujets) AS x(sujet)
                          WHERE {compte} AND (a.tri <> 'ia' OR a.score >= %s) GROUP BY x.sujet) c ON c.sujet = s.id
               ORDER BY s.nom""", compte=_du_compte()), (SEUIL_POUR_TOI,)).fetchall()


def sujet_ajouter(nom: str, description: str, mots_cles: list[str], notifier: bool = True) -> int | None:
    with connect() as c:
        r = c.execute("INSERT INTO sujets (nom, description, mots_cles, notifier) VALUES (%s, %s, %s, %s) "
                      "ON CONFLICT (compte_id, nom) DO NOTHING RETURNING id", (nom, description, mots_cles, notifier)).fetchone()
        return r["id"] if r else None


def sujet_maj(sujet_id: int, **champs):
    champs = {k: v for k, v in champs.items() if k in {"nom", "description", "mots_cles", "notifier"}}
    if champs:
        with connect() as c:
            c.execute(_q("UPDATE sujets SET {cols} WHERE id = %s", cols=_colonnes(champs)),
                      (*champs.values(), sujet_id))


def sujet_supprimer(sujet_id: int):
    with connect() as c:
        c.execute("UPDATE articles SET sujets = array_remove(sujets, %s) WHERE %s = ANY(sujets)", (sujet_id, sujet_id))
        c.execute("DELETE FROM sujets WHERE id = %s", (sujet_id,))


def flux_liste(comptes: bool = True):
    """Sources ; comptes=False : sans leurs nombres d'articles ni leur dernier article (inutiles sur la page Actualités
    et pour le worker ; seule la page Sources les montre)."""
    if not comptes:
        with connect() as c:
            return c.execute(
                """SELECT f.*, s.nom AS sujet, NULL::bigint AS n, NULL::bigint AS non_lus, NULL::timestamptz AS dernier,
                          NULL::text AS media
                   FROM flux f LEFT JOIN sujets s ON s.id = f.sujet_id
                   ORDER BY f.sujet_id IS NOT NULL, lower(coalesce(nullif(f.titre, ''), f.url))""").fetchall()
    with connect() as c:
        return c.execute(
            # Les comptes de chaque source en un seul passage (avant : 4 sous-requêtes par source, ~4 s avec 75 sources)
            _q("""SELECT f.*, s.nom AS sujet, coalesce(c.n, 0) AS n, coalesce(c.non_lus, 0) AS non_lus, c.dernier,
                      (SELECT a.media FROM articles a WHERE a.flux_id = f.id ORDER BY a.publie_le DESC LIMIT 1) AS media
               FROM flux f LEFT JOIN sujets s ON s.id = f.sujet_id
               LEFT JOIN (SELECT a.flux_id, count(*) AS n, count(*) FILTER (WHERE NOT a.lu) AS non_lus,
                                 max(a.publie_le) AS dernier
                          FROM articles a WHERE {compte} GROUP BY a.flux_id) c ON c.flux_id = f.id
               ORDER BY f.sujet_id IS NOT NULL, lower(coalesce(nullif(f.titre, ''), f.url))""", compte=_du_compte())).fetchall()


def flux_ajouter(url: str, titre: str = "", site: str = "", sujet_id: int | None = None,
                 notifier: bool = False, categorie: str = "") -> int:
    with connect() as c:
        return c.execute(
            """INSERT INTO flux (url, titre, site, sujet_id, notifier, categorie) VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (compte_id, url) DO UPDATE SET titre = coalesce(nullif(EXCLUDED.titre, ''), flux.titre),
                   categorie = coalesce(nullif(flux.categorie, ''), EXCLUDED.categorie)
               RETURNING id""", (url, titre, site, sujet_id, notifier, categorie)).fetchone()["id"]


def flux_maj(flux_id: int, **champs):
    champs = {k: v for k, v in champs.items()
              if k in {"titre", "site", "notifier", "etag", "modifie", "releve_le", "erreur", "echecs", "url", "categorie"}}
    if champs:
        with connect() as c:
            c.execute(_q("UPDATE flux SET {cols} WHERE id = %s", cols=_colonnes(champs)),
                      (*champs.values(), flux_id))


def flux_supprimer(flux_id: int):
    with connect() as c:
        c.execute("DELETE FROM flux WHERE id = %s", (flux_id,))


def flux_un(flux_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM flux WHERE id = %s", (flux_id,)).fetchone()


def articles_ajouter(flux_id: int, items: list[dict], annonce: bool) -> int:
    """Ajoute les nouveaux articles d'un flux (ceux déjà vus, même dans un autre flux, sont ignorés)."""
    n = 0
    with connect() as c:
        for i in items:
            r = c.execute(
                """INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, sujets, tri, annonce, image,
                                       media, media_url, duree)
                   VALUES (%(flux)s, %(cle)s, %(lien)s, %(titre)s, %(extrait)s, %(publie_le)s, %(sujets)s,
                           %(tri)s, %(annonce)s, %(image)s, %(media)s, %(media_url)s, %(duree)s)
                   ON CONFLICT (compte_id, cle) DO NOTHING RETURNING id""",
                {"flux": flux_id, "annonce": annonce, "tri": "attente", "sujets": [], "image": "", "media": "",
                 "media_url": "", "duree": None, **i}).fetchone()
            n += r is not None
    return n


def articles_a_trier(limite: int = 200):
    with connect() as c:
        return c.execute(
            """SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source FROM articles a JOIN flux f ON f.id = a.flux_id
               WHERE a.tri = 'attente' ORDER BY a.publie_le DESC LIMIT %s""", (limite,)).fetchall()


def articles_trier(resultats: list[dict]):
    """resultats : {id, tri, sujets, score, pourquoi} pour chaque article trié."""
    with connect() as c:
        for r in resultats:
            c.execute("UPDATE articles SET tri = %(tri)s, sujets = %(sujets)s, score = %(score)s, "
                      "pourquoi = %(pourquoi)s, alerte = %(alerte)s, evenement = %(evenement)s, notion = %(notion)s, "
                      "titre_ia = %(titre_ia)s WHERE id = %(id)s",
                      {"alerte": False, "evenement": None, "notion": None, "titre_ia": None, **r})


def articles_alerter(ids: list[int]):
    """Passe ces articles en alerte (histoire urgente très reprise, vue par « L'essentiel ») : ils sonnent au tour
    suivant (articles_a_annoncer reprend les alertes récentes même déjà décidées), une fois par événement."""
    if not ids:
        return
    with connect() as c:
        c.execute(_q("UPDATE articles a SET alerte = true WHERE a.id = ANY(%s) AND NOT a.alerte AND {compte}", compte=_du_compte()),
                  (list(ids),))


def articles_a_annoncer(jours_alertes: int = 2):
    """Articles triés pas encore décidés, plus les alertes récentes même déjà décidées : une alerte apparue
    après coup (articles relus quand un sujet change, premier relevé d'un nouveau flux) sonne quand même.
    Le doublon est évité par la clé de la notification (`actu-alerte:…`), pas par `annonce`."""
    with connect() as c:
        return c.execute(
            # Filtre explicite sur le compte (index articles_compte_alerte) : avant, chaque compte relisait les articles
            # de 2 jours de tous les comptes, à chaque tour de 30 s du worker
            _q("""SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source, f.notifier AS flux_notifier
               FROM articles a JOIN flux f ON f.id = a.flux_id
               WHERE {compte} AND a.tri <> 'attente'
                 AND (NOT a.annonce OR (a.alerte AND a.publie_le > now() - make_interval(days => %s)))
               ORDER BY a.publie_le""", compte=_du_compte()), (jours_alertes,)).fetchall()


def alerte_deja_envoyee(cles: list[str], cves: list[str], jours: int = 7, compte_id: int | None = None) -> bool:
    """Une de ces clés a déjà servi, ou une alerte des derniers jours pour ce compte (None : les admins)
    citait déjà une de ces CVE. Chaque compte a la sienne : l'alerte d'un autre ne l'empêche pas de sonner."""
    with connect() as c, _proprietaire(c):
        return c.execute(
            """SELECT 1 FROM notifications WHERE cle = ANY(%(cles)s)
                  OR (cle LIKE 'actu-alerte:%%' AND cree_le > now() - make_interval(days => %(jours)s)
                      AND compte_id IS NOT DISTINCT FROM %(compte)s::int
                      AND EXISTS (SELECT 1 FROM unnest(%(cves)s::text[]) v
                                  WHERE notifications.titre || ' ' || notifications.corps ILIKE '%%' || v || '%%'))
               LIMIT 1""", {"cles": cles, "cves": cves, "jours": jours, "compte": compte_id}).fetchone() is not None


def notifications_recentes(prefixe: str, heures: int = 72, compte_id: int | None | str = "actuel") -> list[dict]:
    """Notifications de ce compte (« actuel » : le compte en cours ; None : les admins) dont la clé commence par
    `prefixe`, des dernières heures, parties ou non (statut « ignore » : notées sans sonner), les plus anciennes
    d'abord. Sert à reconnaître une histoire déjà annoncée sous une autre clé."""
    compte = sql.SQL("claunote_compte()" if compte_id == "actuel" else "%(compte)s::int")
    with connect() as c, _proprietaire(c):
        return c.execute(
            _q("""SELECT cle, titre, corps, statut, cree_le FROM notifications
               WHERE cle LIKE %(prefixe)s || '%%' AND cree_le > now() - make_interval(hours => %(heures)s)
                 AND compte_id IS NOT DISTINCT FROM {compte} ORDER BY cree_le, id""", compte=compte),
            {"prefixe": prefixe, "heures": heures,
             "compte": None if compte_id == "actuel" else compte_id}).fetchall()


def comptes_actualites() -> list[int]:
    """Comptes qui ont un fil d'actualités à relever : actifs, pas expirés, admin ou avec le droit « actualites »
    (l'admin d'origine d'abord : ses verdicts de l'IA servent aux comptes sans forfait)."""
    with sans_compte(), connect() as c:
        return [r["id"] for r in c.execute(
            """SELECT id FROM comptes WHERE actif AND (expire_le IS NULL OR expire_le > now())
                 AND (role = 'admin' OR 'actualites' = ANY(droits)) ORDER BY id <> 1, id""").fetchall()]


def verdicts_ia(cles: list[str], compte_id: int) -> dict[str, dict]:
    """Ce que l'IA a dit des mêmes articles chez un autre compte (résumé, alerte, événement, notion) : un compte
    sans forfait Claude en profite. Rien de personnel : ni ses sujets, ni son score, ni lu ou favori."""
    if not cles:
        return {}
    with sans_compte(), connect() as c:
        return {r["cle"]: r for r in c.execute(
            """SELECT DISTINCT ON (cle) cle, pourquoi, alerte, evenement, notion, titre_ia FROM articles
               WHERE cle = ANY(%s) AND tri = 'ia' AND compte_id <> %s ORDER BY cle, compte_id <> 1, id""",
            (list(cles), compte_id)).fetchall()}


def alertes_recentes(jours: int = 7) -> list[str]:
    """Étiquettes des alertes de la semaine : l'IA réutilise la même pour un événement déjà vu."""
    with connect() as c:
        return [r["evenement"] for r in c.execute(
            "SELECT evenement, max(publie_le) AS le FROM articles WHERE alerte AND evenement IS NOT NULL "
            "AND publie_le > now() - make_interval(days => %s) GROUP BY evenement ORDER BY le DESC LIMIT 40",
            (jours,)).fetchall()]


def evenements_recents(jours: int = 3, limite: int = 80) -> list[str]:
    """Étiquettes des informations des derniers jours : la même info chez un autre site reçoit la même."""
    with connect() as c:
        return [r["evenement"] for r in c.execute(
            "SELECT evenement, max(publie_le) AS le FROM articles WHERE evenement IS NOT NULL "
            "AND publie_le > now() - make_interval(days => %s) GROUP BY evenement ORDER BY le DESC LIMIT %s",
            (jours, limite)).fetchall()]


def articles_pour_point(heures: int = 24, seuil: float = 0.6, limite: int = 14):
    """Les articles importants des dernières heures, pour « L'essentiel » (les alertes d'abord)."""
    with connect() as c:
        return c.execute(
            _q("""SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source, {COUVERTURE} AS sources
                FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE a.publie_le > now() - make_interval(hours => %(heures)s)
                  AND ((a.tri = 'ia' AND (a.alerte OR (a.score >= %(seuil)s AND {PERTINENT})))
                       -- compte sans forfait : résumé repris de l'IA, rangé dans ses sujets par mots-clés
                       OR (a.tri = 'mots_cles' AND a.pourquoi IS NOT NULL AND cardinality(a.sujets) > 0))
                ORDER BY a.alerte DESC, coalesce(a.score, %(seuil)s) DESC, a.publie_le DESC LIMIT %(limite)s""", COUVERTURE=sql.SQL(COUVERTURE), PERTINENT=sql.SQL(PERTINENT)),
            {"heures": heures, "seuil": max(seuil, SEUIL_POUR_TOI), "limite": limite}).fetchall()


def articles_miroir(compte_id: int, depuis, jours: int = 14) -> int:
    """Fil identique à celui de l'admin : ses articles triés sont recopiés dans le fil de ce compte (mêmes adresses
    de flux, sujets retrouvés par leur nom), avec le verdict de l'IA. Ni relevé ni IA pour lui. Lu, favori et
    « déjà annoncé » restent à lui ; les articles arrivés chez l'admin avant `depuis` (None : tous) sont rangés
    sans notification, les autres passent par ses alertes comme chez l'admin.

    Seuls les articles nouveaux sont insérés et seuls ceux dont le verdict a changé sont réécrits. Avant : chaque
    article des 14 derniers jours repassait par « INSERT … ON CONFLICT DO UPDATE », qui verrouille (donc réécrit sur
    le disque) chaque ligne déjà là même sans rien changer, et par le trigger de propriétaire : ~5 s de base et
    ~35 Mo de journal (WAL) par compte en miroir, toutes les 30 s, pour recopier le plus souvent 0 article."""
    with sans_compte(), connect() as c:
        return c.execute(
            """WITH admin AS MATERIALIZED (
                   SELECT a.id AS aid, fm.id AS flux_id, a.cle, a.tri,
                          CASE WHEN cardinality(a.sujets) = 0 THEN '{}'::int[] ELSE
                          ARRAY(SELECT sm.id FROM sujets s JOIN sujets sm ON sm.nom = s.nom AND sm.compte_id = %(moi)s
                                WHERE s.id = ANY(a.sujets) ORDER BY sm.id) END AS sujets,
                          a.score, a.pourquoi, %(depuis)s::timestamptz IS NULL OR a.cree_le < %(depuis)s AS annonce,
                          a.alerte, a.evenement, a.notion, a.titre_ia
                   FROM articles a JOIN flux f ON f.id = a.flux_id AND f.compte_id = 1
                   JOIN flux fm ON fm.compte_id = %(moi)s AND fm.url = f.url
                   WHERE a.compte_id = 1 AND a.tri <> 'attente' AND a.publie_le > now() - make_interval(days => %(jours)s)),
               -- Chaque article de l'admin face à sa copie (une seule recherche par article) ; le texte des articles
               -- n'est relu que pour les nouveaux
               source AS MATERIALIZED (
                   SELECT x.*, m.id AS mid,
                          (x.tri, x.sujets, x.score, x.pourquoi, x.alerte, x.evenement, x.titre_ia)
                          IS DISTINCT FROM (m.tri, m.sujets, m.score, m.pourquoi, m.alerte, m.evenement, m.titre_ia) AS change
                   FROM admin x LEFT JOIN LATERAL (SELECT m.id, m.tri, m.sujets, m.score, m.pourquoi, m.alerte, m.evenement,
                                                          m.titre_ia FROM articles m
                                                   WHERE m.compte_id = %(moi)s AND m.cle = x.cle) m ON true),
               changes AS (
                   UPDATE articles m SET tri = s.tri, sujets = s.sujets, score = s.score, pourquoi = s.pourquoi,
                          alerte = s.alerte, evenement = s.evenement, notion = s.notion, titre_ia = s.titre_ia
                   FROM source s
                   WHERE s.mid IS NOT NULL AND s.change AND m.id = s.mid
                   RETURNING m.id),
               nouveaux AS (
                   INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, tri, sujets, score, pourquoi,
                                         annonce, alerte, evenement, image, notion, media, media_url, duree, titre_ia)
                   SELECT s.flux_id, s.cle, a.lien, a.titre, a.extrait, a.publie_le, s.tri, s.sujets, s.score, s.pourquoi,
                          s.annonce, s.alerte, s.evenement, a.image, s.notion, a.media, a.media_url, a.duree, s.titre_ia
                   FROM source s JOIN articles a ON a.id = s.aid
                   WHERE s.mid IS NULL
                   ON CONFLICT (compte_id, cle) DO NOTHING
                   RETURNING id)
               SELECT (SELECT count(*) FROM changes) + (SELECT count(*) FROM nouveaux) AS n""",
            {"moi": compte_id, "depuis": depuis, "jours": jours}).fetchone()["n"]


def cles_articles(ids: list[int]) -> dict[int, str]:
    """Lien nettoyé (cle) de ces articles, quel que soit leur compte (copie de « L'essentiel » de l'admin)."""
    if not ids:
        return {}
    with sans_compte(), connect() as c:
        return {r["id"]: r["cle"] for r in c.execute("SELECT id, cle FROM articles WHERE id = ANY(%s)", (list(ids),)).fetchall()}


def ids_par_cles(cles: list[str]) -> dict[str, int]:
    """Les mêmes articles dans le fil du compte en cours."""
    if not cles:
        return {}
    with connect() as c:
        return {r["cle"]: r["id"] for r in c.execute("SELECT id, cle FROM articles WHERE cle = ANY(%s)", (list(cles),)).fetchall()}


def images_recentes(limite: int = 360, heures: int = 48) -> list[str]:
    """Illustrations des articles arrivés ces dernières heures, les plus récents d'abord (vignettes à préparer)."""
    with connect() as c:
        return [r["image"] for r in c.execute(
            """SELECT image, max(cree_le) AS le FROM articles
               WHERE cree_le > now() - make_interval(hours => %s) AND image <> ''
               GROUP BY image ORDER BY le DESC LIMIT %s""", (heures, limite)).fetchall()]


def _editeur(ligne: dict) -> dict:
    """Google Actualités : le vrai site (« … - Le Monde » à la fin du titre) au lieu de « Google Actualités : sujet »,
    répété à chaque article et qui faisait croire à une seule source."""
    if (ligne.get("lien") or "").startswith("https://news.google.com/") and " - " in (ligne.get("titre") or ""):
        nom = ligne["titre"].rsplit(" - ", 1)[1].strip()
        if 1 < len(nom) <= 50:
            return {**ligne, "source": nom}
    return ligne


def articles_par_ids(ids: list[int]):
    if not ids:
        return []
    with connect() as c:
        lignes = c.execute(
            """SELECT a.id, a.titre, a.titre_ia, a.lien, a.lu, a.alerte, a.cree_le, a.publie_le, a.notion, a.evenement,
                      coalesce(nullif(f.titre, ''), f.site) AS source
               FROM articles a JOIN flux f ON f.id = a.flux_id WHERE a.id = ANY(%s)""", (ids,)).fetchall()
    return [_editeur(l) for l in lignes]


def articles_annonces(ids: list[int]):
    if ids:
        with connect() as c:
            c.execute("UPDATE articles SET annonce = true WHERE id = ANY(%s)", (ids,))


def articles_retrier(jours: int = 7) -> int:
    """Sujets changés : les articles récents repassent au tri (sans renotifier les anciens)."""
    with connect() as c:
        return c.execute("UPDATE articles SET tri = 'attente' WHERE publie_le > now() - make_interval(days => %s) "
                         "AND tri <> 'attente' RETURNING id", (jours,)).rowcount


def articles_nettoyer(jours: int = 120):
    with connect() as c:
        c.execute("DELETE FROM articles WHERE NOT favori AND publie_le < now() - make_interval(days => %s)", (jours,))


ACCENTS = ("àâäáãåçéèêëíìîïñóòôöõúùûüýÿœæ", "aaaaaaceeeeiiiinooooouuuuyyoa")


def _motif(mot: str) -> str:
    """Un mot cherché → motif LIKE sans accents ni casse (%, _ et \\ pris tels quels)."""
    mot = mot.strip('"').lower().translate(str.maketrans(*ACCENTS))
    return "%" + re.sub(r"[%_\\]", lambda x: "\\" + x.group(0), mot) + "%"


def motifs_recherche(q: str) -> tuple[list[str], list[str]]:
    """(mots qui doivent y être, mots exclus par « -mot »), en motifs LIKE."""
    voulus, exclus = [], []
    for m in re.findall(r'-?"[^"]+"|-?\S+', q or ""):
        if m.lower() in {"or", "ou"}:
            continue
        cible = exclus if m.startswith("-") else voulus
        m = m.lstrip("-")
        if len(m.strip('"')) >= 2:
            cible.append(_motif(m))
    return voulus[:8], exclus[:8]


# Au-delà, le total n'est plus compté exactement (« plus de 1 000 ») : compter des dizaines de milliers d'articles à
# chaque page coûtait plus cher que tout le reste de la page
PLAFOND_TOTAL = 1000


def articles(vue: str = "pour_toi", sujet_id: int | None = None, flux_id: int | None = None,
             limite: int = 30, decalage: int = 0, non_lus_jours: int | None = None, q: str = "",
             categorie: str | None = None, media: str | None = None, jours: int | None = None,
             non_lus: bool = False, tri: str = "recents") -> tuple[list, int]:
    """Articles de la page Actualités, les plus récents d'abord (ou les plus pertinents pour une recherche) :
    (page, total). Le total est exact jusqu'à decalage + limite + PLAFOND_TOTAL, plafonné au-delà.
    tri « importance » (comme Techmeme) : jour par jour, les alertes, puis les histoires les plus
    importantes et les plus reprises par tes sources, avant les autres. Recherche : mots racinisés en français (« failles » trouve « faille », "phrase exacte",
    -exclu, OU), et sinon chaque mot tel quel, sans accents (« securite » trouve « sécurité »)."""
    where, p = [_du_compte()], {"seuil": SEUIL_POUR_TOI, "limite": limite, "decalage": decalage}
    q = (q or "").strip()[:200]
    rang = sql.SQL("0")
    if q:
        p["q"] = q
        voulus, exclus = motifs_recherche(q)
        # Chaque mot dans le texte à plat de l'article (index trigrammes) ou dans le nom de sa source
        sources = _sources_par_motif(voulus + exclus)
        mots = []
        for i, m in enumerate(voulus):
            p[f"m{i}"], p[f"fm{i}"] = m, sources[m]
            mots.append(_q("(a.plat LIKE {m} OR a.flux_id = ANY({fm}::int[]))",
                           m=sql.Placeholder(f"m{i}"), fm=sql.Placeholder(f"fm{i}")))
        where.append(_q("(a.recherche @@ websearch_to_tsquery('french', %(q)s){mots})",
                        mots=_q(" OR ({mots})", mots=_et(mots)) if mots else _VIDE))
        for i, m in enumerate(exclus):
            p[f"x{i}"], p[f"fx{i}"] = m, sources[m]
            where.append(_q("NOT (a.plat LIKE {x} OR a.flux_id = ANY({fx}::int[]))",
                            x=sql.Placeholder(f"x{i}"), fx=sql.Placeholder(f"fx{i}")))
        rang = sql.SQL("ts_rank(a.recherche, websearch_to_tsquery('french', %(q)s))")
    if categorie is not None:
        where.append(sql.SQL("f.categorie = %(categorie)s"))
        p["categorie"] = categorie
    if media is not None:
        where.append(sql.SQL("a.media = %(media)s"))
        p["media"] = media
    if jours:
        where.append(sql.SQL("a.publie_le > now() - make_interval(days => %(depuis)s)"))
        p["depuis"] = jours
    if non_lus:
        where.append(sql.SQL("NOT a.lu"))
    if vue == "favoris":
        where.append(sql.SQL("a.favori"))
    elif vue == "pour_toi":
        where.append(sql.SQL(PERTINENT))
    if sujet_id:
        where.append(sql.SQL("%(sujet)s = ANY(a.sujets) AND (a.tri <> 'ia' OR a.score >= %(seuil)s)"))
        p["sujet"] = sujet_id
    if non_lus_jours:
        where.append(sql.SQL("NOT a.lu AND a.publie_le > now() - make_interval(days => %(jours)s)"))
        p["jours"] = non_lus_jours
    if flux_id:
        where.append(sql.SQL("a.flux_id = %(flux)s"))
        p["flux"] = flux_id
    ordre = _VIDE
    if q and tri == "pertinence":
        ordre = _q("{rang} DESC, ", rang=rang)
    elif tri == "importance":
        ordre = _q("(a.publie_le AT TIME ZONE 'Europe/Paris')::date DESC, a.alerte DESC, "
                   "coalesce(a.score, 0.55) + 0.05 * least({COUVERTURE} - 1, 4) DESC, ", COUVERTURE=sql.SQL(COUVERTURE))
    p["plafond"] = decalage + limite + PLAFOND_TOTAL
    filtre = _q("FROM articles a JOIN flux f ON f.id = a.flux_id WHERE {where}", where=_et(where))
    with connect() as c:
        with _ids_sans_rls(c):
            # La page seule (la base s'arrête aux premiers articles dans l'ordre de l'index), puis le total à part,
            # plafonné. Avant : « count(*) OVER () » lisait et classait chaque article correspondant à chaque page.
            page = c.execute(_q("SELECT a.id {filtre} ORDER BY {ordre}a.publie_le DESC, a.id DESC "
                                "LIMIT %(limite)s OFFSET %(decalage)s", filtre=filtre, ordre=ordre), p).fetchall()
            if not page:
                return [], 0
            if len(page) < limite:
                total = decalage + len(page)
            else:
                # Sans ordre, la base comptait en lisant la table depuis son début (les articles les plus anciens, jamais
                # en cache : ~30 Mo lus sur le disque à chaque page) ; par date, elle relit les pages que la liste vient
                # d'ouvrir. Recherche : sans ordre, l'index du texte trouve mieux les articles que la date.
                ordre_total = sql.SQL("" if q else " ORDER BY a.publie_le DESC")
                total = c.execute(_q("SELECT count(*) AS n FROM (SELECT 1 {filtre}{ordre_total} LIMIT %(plafond)s) t", filtre=filtre, ordre_total=ordre_total),
                                  p).fetchone()["n"]
        par_id = _articles_par_ids(c, [l["id"] for l in page])
    return [_editeur({**par_id[l["id"]], "total": total}) for l in page if l["id"] in par_id], total


def _articles_par_ids(c, ids: list[int]) -> dict[int, dict]:
    """Les articles demandés, lus sous la règle du compte (rien d'un autre compte, même avec un mauvais identifiant)."""
    return {l["id"]: l for l in c.execute(
        """SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source, f.notifier AS flux_notifier, f.categorie,
                  ARRAY(SELECT s.nom FROM sujets s WHERE s.id = ANY(a.sujets) ORDER BY s.nom) AS noms_sujets
           FROM articles a JOIN flux f ON f.id = a.flux_id WHERE a.id = ANY(%s)""", (list(ids),)).fetchall()}


def _sources_par_motif(motifs: list[str]) -> dict[str, list[int]]:
    """Pour chaque mot cherché : les sources du compte dont le nom le contient (peu de lignes, lues une fois)."""
    if not motifs:
        return {}
    with connect() as c:
        flux = c.execute(_q("""SELECT id, translate(lower(coalesce(titre, '')), {avec}, {sans}) AS nom
                             FROM flux a WHERE {compte}""", avec=sql.Literal(ACCENTS[0]), sans=sql.Literal(ACCENTS[1]),
                            compte=_du_compte())).fetchall()
    # Motif LIKE « %mot% » (caractères spéciaux échappés par _motif) → le mot tel quel
    mots = {m: re.sub(r"\\(.)", r"\1", m[1:-1]) for m in motifs}
    return {m: [f["id"] for f in flux if mot in f["nom"]] for m, mot in mots.items()}


def actualites_depuis(depuis, limite: int = 5) -> dict:
    """Ce qui est arrivé dans « Pour toi » depuis ta dernière visite (comme Inoreader ou Feedly) : nouveaux
    articles, alertes, histoires (même information = une seule), et les plus importantes (rattrapage)."""
    p = {"seuil": SEUIL_POUR_TOI, "depuis": depuis, "limite": limite}
    with connect() as c:
        r = c.execute(
            _q("""SELECT count(*) AS nouveaux, count(DISTINCT coalesce(a.evenement, a.id::text)) FILTER (WHERE a.alerte) AS alertes,
                       count(DISTINCT coalesce(a.evenement, a.id::text)) AS histoires,
                       count(*) FILTER (WHERE NOT a.lu) AS non_lus
                FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE {compte} AND a.cree_le > %(depuis)s AND a.tri <> 'attente' AND {PERTINENT}""", compte=_du_compte(), PERTINENT=sql.SQL(PERTINENT)), p).fetchone()
        # Le nombre de sources (COUVERTURE) une fois par histoire, après le choix de son article : avant, il était
        # compté pour chaque article arrivé depuis ta visite (des centaines après une nuit), puis jeté
        tops = c.execute(
            _q("""SELECT a.id, a.evenement, a.titre, a.titre_ia, a.lien, a.pourquoi, a.alerte, a.score, a.lu, a.publie_le,
                       a.source, {COUVERTURE} AS sources
                FROM (SELECT DISTINCT ON (coalesce(a.evenement, a.id::text)) a.id, a.compte_id, a.evenement, a.titre,
                             a.titre_ia, a.lien, a.pourquoi, a.alerte, a.score, a.lu, a.publie_le,
                             coalesce(nullif(f.titre, ''), f.site) AS source
                      FROM articles a JOIN flux f ON f.id = a.flux_id
                      WHERE {compte} AND a.cree_le > %(depuis)s AND a.tri <> 'attente' AND {PERTINENT}
                      ORDER BY coalesce(a.evenement, a.id::text), a.alerte DESC, a.score DESC NULLS LAST, a.publie_le DESC) a
                ORDER BY a.alerte DESC, coalesce(a.score, 0.55) + 0.05 * least({COUVERTURE} - 1, 4) DESC, a.publie_le DESC
                LIMIT %(limite)s""", COUVERTURE=sql.SQL(COUVERTURE), compte=_du_compte(), PERTINENT=sql.SQL(PERTINENT)), p).fetchall()
    return {**r, "a_la_une": [_editeur(t) for t in tops]}


def tendances(heures: int = 24, avant: int = 96, limite: int = 8) -> list[dict]:
    """Notions qui montent (comme les tendances d'Inoreader ou de Google Actualités) : citées par au moins deux
    articles des dernières heures, de sources différentes ; « nouveau » si on n'en parlait pas avant."""
    with connect() as c:
        return c.execute(
            _q("""SELECT min(a.notion) AS notion, count(*) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) AS n,
                      count(DISTINCT a.flux_id) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) AS sources,
                      count(*) FILTER (WHERE a.publie_le <= now() - make_interval(hours => %(h)s)) AS avant,
                      bool_or(a.alerte AND a.publie_le > now() - make_interval(hours => %(h)s)) AS alerte
               FROM articles a
               WHERE {du_compte} AND a.notion IS NOT NULL AND a.tri <> 'attente' AND coalesce(a.score, 0.5) >= 0.3
                 AND a.publie_le > now() - make_interval(hours => %(tout)s)
               GROUP BY lower(a.notion)
               HAVING count(*) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) >= 2
                  AND count(DISTINCT a.flux_id) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) >= 2
               ORDER BY bool_or(a.alerte AND a.publie_le > now() - make_interval(hours => %(h)s)) DESC,
                        count(DISTINCT a.flux_id) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) DESC,
                        count(*) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) DESC
               LIMIT %(limite)s""", du_compte=_du_compte()),
            {"h": heures, "tout": heures + avant, "limite": limite}).fetchall()


def histoire_lue(article_id: int, jours: int = 7) -> list[int]:
    """L'article et tous ceux qui racontent la même information (même étiquette) : lus d'un coup."""
    pastille_oublier()
    with connect() as c:
        return [r["id"] for r in c.execute(
            """UPDATE articles SET lu = true WHERE id = %(id)s OR (evenement IS NOT NULL AND evenement =
                   (SELECT evenement FROM articles WHERE id = %(id)s) AND publie_le > now() - make_interval(days => %(j)s))
               RETURNING id""", {"id": article_id, "j": jours}).fetchall()]


def article(article_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM articles WHERE id = %s", (article_id,)).fetchone()


def article_maj(article_id: int, **champs):
    champs = {k: bool(v) for k, v in champs.items() if k in {"lu", "favori"}}
    if champs:
        pastille_oublier()
        with connect() as c:
            c.execute(_q("UPDATE articles SET {cols} WHERE id = %s", cols=_colonnes(champs)),
                      (*champs.values(), article_id))


def articles_tout_lu(vue: str = "pour_toi"):
    pastille_oublier()
    with connect() as c:
        c.execute(_q("UPDATE articles a SET lu = true FROM flux f WHERE f.id = a.flux_id AND NOT a.lu"
                     "{pertinent}", pertinent=sql.SQL(" AND " + PERTINENT if vue == "pour_toi" else "")),
                  {"seuil": SEUIL_POUR_TOI})


_pastille: dict = {}   # (compte, tout voir) → (moment, nombre) : la même page la demande jusqu'à trois fois
PASTILLE_CACHE = 3.0


def pastille_oublier():
    _pastille.clear()


def nb_actualites_nouvelles() -> int:
    """Pastille du menu : articles « Pour toi » pas encore lus des 3 derniers jours (gardée 3 s : le menu et les
    onglets de la page la demandent chacun ; oubliée dès qu'un article est lu ici)."""
    cle_ = _compte.get()
    deja = _pastille.get(cle_)
    if deja and time.monotonic() - deja[0] < PASTILLE_CACHE:
        return deja[1]
    n = _nb_actualites_nouvelles()
    _pastille[cle_] = (time.monotonic(), n)
    return n


def _nb_actualites_nouvelles() -> int:
    with connect() as c:
        return c.execute(
            _q("""SELECT count(*) AS n FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE {compte} AND NOT a.lu AND a.publie_le > now() - interval '3 days' AND {PERTINENT}""", compte=_du_compte(), PERTINENT=sql.SQL(PERTINENT)),
            {"seuil": SEUIL_POUR_TOI}).fetchone()["n"]


ALERTE_POPUP_HEURES = 48   # une alerte plus vieille ne surgit plus : elle reste marquée « ! » dans Actualités


def alertes_a_montrer(heures: int = ALERTE_POPUP_HEURES) -> list[dict]:
    """Alertes urgentes du compte en cours pas encore vues (ni lues, ni montrées en pop-up, ni vues sur Actualités),
    les plus récentes d'abord. Rien en « Tout voir » ni sans compte : on ne surgit pas avec l'alerte d'un autre."""
    ctx = _compte.get()
    if not ctx or ctx[1]:
        return []
    with connect() as c:
        return [dict(r) for r in c.execute(
            _q("""SELECT a.id, a.titre, a.titre_ia, a.pourquoi, a.evenement, a.publie_le,
                       coalesce(nullif(f.titre, ''), f.site) AS source
                FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE {compte} AND a.alerte AND NOT a.alerte_vue AND NOT a.lu
                  AND a.publie_le > now() - make_interval(hours => %s)
                ORDER BY a.publie_le DESC LIMIT 30""", compte=_du_compte()), (heures,)).fetchall()]


def alertes_vues(ids: list[int] | None = None) -> int:
    """Ces alertes (et leurs reprises, même événement) ont été montrées : elles ne surgiront plus.
    Sans ids : toutes celles du compte (la page Actualités est ouverte, il les a sous les yeux).
    Jamais pendant un « Voir en tant que » : l'admin qui regarde ne les voit pas à la place du compte."""
    ctx = _compte.get()
    if en_lecture_seule() or not ctx or ctx[1] or (ids is not None and not ids):
        return 0
    with connect() as c:
        if ids is None:
            return c.execute(_q("UPDATE articles a SET alerte_vue = true WHERE {compte} AND a.alerte AND NOT a.alerte_vue", compte=_du_compte())).rowcount
        return c.execute(
            _q("""UPDATE articles a SET alerte_vue = true
                WHERE {compte} AND a.alerte AND NOT a.alerte_vue
                  AND (a.id = ANY(%(ids)s) OR a.evenement IN (SELECT evenement FROM articles
                                                              WHERE id = ANY(%(ids)s) AND evenement IS NOT NULL))""", compte=_du_compte()),
            {"ids": [int(i) for i in ids]}).rowcount


# --- Journal de sécurité (securite.py) ------------------------------------------

def securite_noter(type: str, gravite: str, ip: str | None, pays: str | None, internet: bool, chemin: str | None,
                   navigateur: str | None, detail: str, alerte: bool) -> int:
    with sans_compte(), connect() as c:   # noté même pendant un « Voir en tant que » (base en lecture seule)
        return c.execute(
            "INSERT INTO securite (type, gravite, ip, pays, internet, chemin, navigateur, detail, alerte) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (type, gravite, ip, pays, internet, chemin, navigateur, detail, alerte)).fetchone()["id"]


def securite_alerte_envoyee(evenement_id: int):
    with sans_compte(), connect() as c:   # journal fermé au rôle des comptes : lu par le travail interne
        c.execute("UPDATE securite SET alerte = true WHERE id = %s", (evenement_id,))


def securite_journal(gravite: str | None = None, limite: int = 100, decalage: int = 0) -> tuple[list[dict], int]:
    filtre, params = (sql.SQL("WHERE gravite = %s"), [gravite]) if gravite else (_VIDE, [])
    with sans_compte(), connect() as c:
        total = c.execute(_q("SELECT count(*) AS n FROM securite {filtre}", filtre=filtre), params).fetchone()["n"]
        lignes = c.execute(_q("SELECT * FROM securite {filtre} ORDER BY le DESC, id DESC LIMIT %s OFFSET %s", filtre=filtre),
                           params + [limite, decalage]).fetchall()
    return lignes, total


def securite_bilan() -> dict:
    """Comptes des dernières 24 h et 7 jours, par gravité, et dernière alerte."""
    with sans_compte(), connect() as c:
        r = c.execute("""SELECT
              count(*) FILTER (WHERE le > now() - interval '24 hours' AND gravite = 'alerte') AS alertes_24h,
              count(*) FILTER (WHERE le > now() - interval '24 hours' AND gravite = 'attention') AS attention_24h,
              count(*) FILTER (WHERE le > now() - interval '7 days' AND gravite = 'alerte') AS alertes_7j,
              count(*) FILTER (WHERE le > now() - interval '7 days' AND type IN ('connexion_echec', 'code_echec',
                                                                               'faceid_echec')) AS echecs_7j,
              count(DISTINCT ip) FILTER (WHERE le > now() - interval '7 days' AND internet) AS ips_internet_7j,
              max(le) FILTER (WHERE gravite = 'alerte') AS derniere_alerte
            FROM securite""").fetchone()
    return dict(r)


def securite_nb_alertes_depuis(depuis: str | None) -> int:
    with sans_compte(), connect() as c:
        return c.execute("SELECT count(*) AS n FROM securite WHERE gravite = 'alerte' AND le > COALESCE(%s::timestamptz, "
                         "now() - interval '7 days')", (depuis,)).fetchone()["n"]


def securite_ip_connue(ip: str) -> bool:
    """Cette adresse s'est-elle déjà connectée avec succès (90 derniers jours) ?"""
    with sans_compte(), connect() as c:
        return c.execute("SELECT 1 FROM securite WHERE type = 'connexion_ok' AND ip = %s "
                         "AND le > now() - interval '90 days' LIMIT 1", (ip,)).fetchone() is not None


# --- Comptes et invitations (comptes.py) ----------------------------------------------
# Toujours sans filtre par compte : ces tables servent à la connexion et à l'administration.

COLONNES_COMPTE = {"nom", "hash", "mdp_defaut", "role", "droits", "actif", "generation", "tout_voir", "connecte_le",
                   "expire_le", "conditions_version", "conditions_le", "connexion_appareil", "vu_le", "vu_appareil",
                   "supprime_le", "totp_obligatoire"}


def comptes():
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT k.*, (SELECT count(*) FROM documents d WHERE d.compte_id = k.id) AS nb_documents,
                      (SELECT count(*) FROM revisions r WHERE r.compte_id = k.id) AS nb_revisions
               FROM comptes k ORDER BY k.role = 'admin' DESC, k.id""").fetchall()


def compte(compte_id: int):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM comptes WHERE id = %s", (compte_id,)).fetchone()


def compte_par_identifiant(identifiant: str):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM comptes WHERE identifiant = %s", (identifiant.strip().lower(),)).fetchone()


def creer_compte(identifiant: str, hash_: str, role: str, droits: list[str], nom: str | None = None,
                 cree_par: int | None = None) -> int | None:
    """None si l'identifiant est déjà pris."""
    with sans_compte(), connect() as c:
        r = c.execute("INSERT INTO comptes (identifiant, nom, hash, role, droits, cree_par) VALUES (%s, %s, %s, %s, %s, %s) "
                      "ON CONFLICT (identifiant) DO NOTHING RETURNING id",
                      (identifiant.strip().lower(), nom, hash_, role, droits, cree_par)).fetchone()
        return r["id"] if r else None


def maj_compte(compte_id: int, **champs):
    inconnus = set(champs) - COLONNES_COMPTE
    if inconnus:
        raise ValueError(f"champs inconnus : {inconnus}")
    if not champs:
        return
    cols = _colonnes(champs)
    with sans_compte(), connect() as c:
        c.execute(_q("UPDATE comptes SET {cols} WHERE id = %s", cols=cols), (*champs.values(), compte_id))


def deconnecter_compte(compte_id: int):
    with sans_compte(), connect() as c:
        c.execute("UPDATE comptes SET generation = generation + 1 WHERE id = %s", (compte_id,))


def fermer_compte(compte_id: int):
    """Supprimer un compte : il ne se connecte plus (sessions coupées, plus de notifications), ses données restent.
    Elles ne partent qu'à la demande de la personne, par effacer_compte."""
    with sans_compte(), connect() as c:
        c.execute("UPDATE comptes SET actif = false, tout_voir = false, generation = generation + 1, "
                  "supprime_le = COALESCE(supprime_le, now()) WHERE id = %s", (compte_id,))
        c.execute("DELETE FROM abonnements_push WHERE compte_id = %s", (compte_id,))
        c.execute("DELETE FROM invitations WHERE compte_id = %s AND utilise_le IS NULL", (compte_id,))


def supprimer_compte(compte_id: int):
    """Effacer : le compte et toutes ses données (documents, révisions, cartes…) partent avec lui (ON DELETE CASCADE).
    Les fichiers de ses cours (scan, transcription, variante) et de ses dépôts pas encore triés partent à la corbeille
    (le worker les y envoie) : sans ça, ils restaient sur kDrive ou la VM, rattachés à personne. Ses réglages rangés
    dans `etat` (jeton du raccourci iOS, apparence, Pronote…) partent aussi."""
    with sans_compte(), connect() as c:
        c.execute(
            """INSERT INTO kdrive_corbeille (kdrive_id)
               SELECT f FROM (SELECT unnest(ARRAY[kdrive_id, kdrive_md_id, variante_kdrive_id]) AS f
                              FROM documents WHERE compte_id = %(id)s
                              UNION SELECT kdrive_id FROM depots WHERE compte_id = %(id)s) x
               WHERE f IS NOT NULL ON CONFLICT DO NOTHING""", {"id": compte_id})
        c.execute("DELETE FROM comptes WHERE id = %s", (compte_id,))
        if int(compte_id) != 1:   # clés « nom:<id> » (cle_du_compte) ; celles du compte 1 n'ont pas de suffixe
            c.execute("DELETE FROM etat WHERE cle LIKE %s", (f"%:{int(compte_id)}",))
    _etat_perime()


def nb_admins_actifs(sauf: int | None = None) -> int:
    with sans_compte(), connect() as c:
        return c.execute("SELECT count(*) AS n FROM comptes WHERE role = 'admin' AND actif AND id IS DISTINCT FROM %s",
                         (sauf,)).fetchone()["n"]


def creer_invitation(empreinte: str, genre: str, expire_le, role: str = "invite", droits: list[str] | None = None,
                     note: str | None = None, cree_par: int | None = None, compte_id: int | None = None,
                     appareil: str | None = None) -> int:
    with sans_compte(), connect() as c:
        if genre == "mot_de_passe":   # un seul lien de nouveau mot de passe valable à la fois par compte
            c.execute("DELETE FROM invitations WHERE genre = 'mot_de_passe' AND compte_id = %s AND utilise_le IS NULL",
                      (compte_id,))
        return c.execute(
            "INSERT INTO invitations (empreinte, genre, expire_le, role, droits, note, cree_par, compte_id, appareil) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (empreinte, genre, expire_le, role, droits or [], note, cree_par, compte_id, appareil)).fetchone()["id"]


def invitation(empreinte: str):
    """Invitation encore valable (pas expirée, pas utilisée)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM invitations WHERE empreinte = %s AND utilise_le IS NULL AND expire_le > now()",
                         (empreinte,)).fetchone()


def utiliser_invitation(invitation_id: int, compte_id: int | None) -> bool:
    """Vrai une seule fois : deux envois simultanés du même jeton ne créent pas deux comptes."""
    with sans_compte(), connect() as c:
        return c.execute("UPDATE invitations SET utilise_le = now(), utilise_par = %s WHERE id = %s "
                         "AND utilise_le IS NULL AND expire_le > now() RETURNING id",
                         (compte_id, invitation_id)).fetchone() is not None


def invitations_recentes(limite: int = 20):
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT i.*, k.identifiant AS pour, u.identifiant AS utilise_par_identifiant FROM invitations i
               LEFT JOIN comptes k ON k.id = i.compte_id LEFT JOIN comptes u ON u.id = i.utilise_par
               ORDER BY i.id DESC LIMIT %s""", (limite,)).fetchall()


def annuler_invitation(invitation_id: int):
    with sans_compte(), connect() as c:
        c.execute("UPDATE invitations SET expire_le = now() WHERE id = %s AND utilise_le IS NULL", (invitation_id,))


def noter_depot(kdrive_id: int, compte_id: int | None):
    """Fichier envoyé dans l'inbox par ce compte : le worker lui donnera le document."""
    if compte_id is None:
        return
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO depots (kdrive_id, compte_id) VALUES (%s, %s) ON CONFLICT (kdrive_id) DO UPDATE "
                  "SET compte_id = EXCLUDED.compte_id", (kdrive_id, compte_id))


def proprietaires(kdrive_ids: list[int]) -> dict[int, int]:
    """Compte de chaque fichier de l'inbox : celui qui l'a déposé, sinon l'admin d'origine (1)."""
    if not kdrive_ids:
        return {}
    with sans_compte(), connect() as c:
        lus = {r["kdrive_id"]: r["compte_id"] for r in c.execute(
            "SELECT kdrive_id, compte_id FROM depots WHERE kdrive_id = ANY(%s)", (list(kdrive_ids),)).fetchall()}
    return {i: lus.get(i, 1) for i in kdrive_ids}


def proprietaire_document(doc_id: int) -> int:
    with sans_compte(), connect() as c:
        r = c.execute("SELECT compte_id FROM documents WHERE id = %s", (doc_id,)).fetchone()
        return r["compte_id"] if r else 1


def compte_du_fichier(kdrive_id: int) -> int:
    """Compte d'un fichier kDrive : celui de son document s'il est connu, sinon celui qui l'a déposé, sinon 1."""
    with sans_compte(), connect() as c:
        r = c.execute("SELECT compte_id FROM documents WHERE kdrive_id = %s", (kdrive_id,)).fetchone()
    return r["compte_id"] if r else proprietaires([kdrive_id])[kdrive_id]


def renommer_compte(compte_id: int, identifiant: str) -> bool:
    with sans_compte(), connect() as c:
        return c.execute("UPDATE comptes SET identifiant = %s WHERE id = %s AND NOT EXISTS "
                         "(SELECT 1 FROM comptes WHERE identifiant = %s AND id <> %s) RETURNING id",
                         (identifiant.strip().lower(), compte_id, identifiant.strip().lower(), compte_id)
                         ).fetchone() is not None


# --- Réglages de l'installation (reglages.py) : secrets chiffrés, page admin seulement --------------

def reglages():
    try:
        with sans_compte(), connect() as c:
            return c.execute("SELECT * FROM reglages ORDER BY cle").fetchall()
    except Exception:   # table pas encore créée (tout premier démarrage)
        return []


def reglage_ecrire(cle: str, valeur: str, chiffre: bool, compte_id: int | None):
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO reglages (cle, valeur, chiffre, maj_par) VALUES (%s, %s, %s, %s) ON CONFLICT (cle) DO "
                  "UPDATE SET valeur = EXCLUDED.valeur, chiffre = EXCLUDED.chiffre, maj_le = now(), maj_par = EXCLUDED.maj_par",
                  (cle, valeur, chiffre, compte_id))
        c.execute("INSERT INTO etat VALUES ('reglages_version', %s) ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur",
                  (str(time.time()),))


def reglage_effacer(cle: str):
    with sans_compte(), connect() as c:
        c.execute("DELETE FROM reglages WHERE cle = %s", (cle,))
        c.execute("INSERT INTO etat VALUES ('reglages_version', %s) ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur",
                  (str(time.time()),))


# --- Fichiers sur la VM (stockage_local.py) ------------------------------------------------

def fichier_local_id(chemin: str) -> int:
    with sans_compte(), connect() as c:
        ligne = c.execute("SELECT id FROM fichiers_locaux WHERE chemin = %s", (chemin,)).fetchone()
        if ligne:
            return ligne["id"]
        return c.execute("INSERT INTO fichiers_locaux (chemin) VALUES (%s) ON CONFLICT (chemin) DO UPDATE "
                         "SET chemin = EXCLUDED.chemin RETURNING id", (chemin,)).fetchone()["id"]


def fichier_local_chemin(fichier_id: int) -> str | None:
    with sans_compte(), connect() as c:
        ligne = c.execute("SELECT chemin FROM fichiers_locaux WHERE id = %s", (fichier_id,)).fetchone()
        return ligne["chemin"] if ligne else None


def fichiers_locaux_deplacer(ancien: str, nouveau: str):
    """Un fichier ou un dossier a changé de chemin : lui et tout son contenu gardent leurs identifiants."""
    with sans_compte(), connect() as c:
        c.execute("DELETE FROM fichiers_locaux WHERE chemin = %s OR left(chemin, length(%s) + 1) = %s || '/'",
                  (nouveau, nouveau, nouveau))   # un ancien fichier du même nom, déjà parti
        c.execute("UPDATE fichiers_locaux SET chemin = %s || substr(chemin, length(%s) + 1) "
                  "WHERE chemin = %s OR left(chemin, length(%s) + 1) = %s || '/'",
                  (nouveau, ancien, ancien, ancien, ancien))


def copies_kdrive() -> dict[str, dict]:
    with sans_compte(), connect() as c:
        return {r["chemin"]: r for r in c.execute("SELECT * FROM copies_kdrive").fetchall()}


def copie_kdrive_faite(chemin: str, taille: int, mtime: float, kdrive_id: int | None):
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO copies_kdrive (chemin, taille, mtime, kdrive_id) VALUES (%s, %s, %s, %s) "
                  "ON CONFLICT (chemin) DO UPDATE SET taille = EXCLUDED.taille, mtime = EXCLUDED.mtime, "
                  "kdrive_id = EXCLUDED.kdrive_id, copie_le = now()", (chemin, taille, mtime, kdrive_id))


# --- « kDrive seul » (kdrive_seul.py) ------------------------------------------------------

def pieces_a_ranger(limite: int = 20) -> list[dict]:
    """Pièces jointes encore gardées dans la base (contenu compris), les plus anciennes d'abord."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT id, nom, contenu, compte_id FROM pieces_jointes WHERE contenu IS NOT NULL "
                         "ORDER BY id LIMIT %s", (limite,)).fetchall()


def piece_rangee(piece_id: int, kdrive_id: int) -> bool:
    """La pièce est sur kDrive : la base n'en garde plus les octets. False si elle a été supprimée entre-temps
    (le fichier kDrive part alors à la corbeille)."""
    with sans_compte(), connect() as c:
        fait = c.execute("UPDATE pieces_jointes SET kdrive_id = %s, contenu = NULL WHERE id = %s",
                         (kdrive_id, piece_id)).rowcount == 1
        if not fait:
            c.execute("INSERT INTO kdrive_corbeille (kdrive_id) VALUES (%s) ON CONFLICT DO NOTHING", (kdrive_id,))
        return fait


def place_pieces() -> int:
    """Octets que les pièces jointes occupent encore dans la base (table et TOAST)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT pg_total_relation_size('pieces_jointes') AS n").fetchone()["n"]


def compacter_pieces():
    """Rend au disque la place des octets partis sur kDrive (VACUUM FULL : table verrouillée quelques instants)."""
    with sans_compte(), connect() as c:
        c.execute("VACUUM FULL pieces_jointes")


def notes_a_copier(limite: int = 30) -> list[dict]:
    """Notes jamais copiées sur kDrive, ou modifiées depuis la dernière copie."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT id, compte_id, titre, contenu, niveau, matiere, maj_le, kdrive_id FROM notes "
                         "WHERE kdrive_copie_le IS NULL OR maj_le > kdrive_copie_le ORDER BY maj_le LIMIT %s",
                         (limite,)).fetchall()


def note_copiee(note_id: int, kdrive_id: int, version) -> bool:
    """Copie faite pour la version `version` (maj_le lu avant l'envoi : une frappe pendant l'envoi sera recopiée)."""
    with sans_compte(), connect() as c:
        fait = c.execute("UPDATE notes SET kdrive_id = %s, kdrive_copie_le = %s WHERE id = %s",
                         (kdrive_id, version, note_id)).rowcount == 1
        if not fait:
            c.execute("INSERT INTO kdrive_corbeille (kdrive_id) VALUES (%s) ON CONFLICT DO NOTHING", (kdrive_id,))
        return fait


# --- Public ou privé (visibilite.py) ---------------------------------------------------
# Changer la visibilité : seulement ses propres éléments (même en « Tout voir », l'admin ne choisit pas pour les autres)

TABLES_VISIBILITE = {"documents", "revisions", "campagnes", "notes"}


def changer_visibilite(table: str, element_id: int, public: bool | None) -> bool:
    """public None (documents seulement) : comme sa matière. False si l'élément n'est pas à ce compte."""
    if table not in TABLES_VISIBILITE or (public is None and table != "documents"):
        raise ValueError(table)
    with connect() as c:
        return c.execute(_q("UPDATE {table} SET public = %s WHERE id = %s AND compte_id = claunote_compte() RETURNING id",
                            table=sql.Identifier(table)),
                         (public, element_id)).fetchone() is not None


def matieres_publiques() -> set[tuple[str, str]]:
    """(niveau, matière) rendues publiques par ce compte."""
    with connect() as c:
        return {(r["niveau"], r["matiere"]) for r in c.execute(
            "SELECT niveau, matiere FROM matieres_publiques WHERE compte_id = claunote_compte()").fetchall()}


def rendre_matiere(niveau: str, matiere: str, public: bool):
    with connect() as c:
        if public:
            c.execute("INSERT INTO matieres_publiques (compte_id, niveau, matiere) VALUES (claunote_compte(), %s, %s) "
                      "ON CONFLICT DO NOTHING", (niveau, matiere))
        else:
            c.execute("DELETE FROM matieres_publiques WHERE compte_id = claunote_compte() AND niveau = %s "
                      "AND matiere = %s", (niveau, matiere))


def plusieurs_comptes() -> bool:
    """Le partage n'a de sens qu'à plusieurs : seul sur l'environnement, les boutons restent cachés."""
    with connect() as c:
        return c.execute("SELECT count(*) > 1 AS v FROM comptes WHERE actif").fetchone()["v"]


# Pages « Partagés » : ce que les AUTRES comptes ont rendu public, en lecture seule. Les conditions sont redites
# ici (pas seulement dans la base) : avec « Tout voir », l'admin y voit la même chose que les autres.
_AUTEUR = "coalesce(nullif(a.nom, ''), a.identifiant) AS auteur"
_DOC_PUBLIC = ("d.statut = 'classe' AND d.compte_id <> claunote_compte() "
               "AND claunote_document_public(d.compte_id, d.public, d.niveau, d.matiere)")
_REV_PUBLIQUE = ("r.statut = 'pret' AND r.compte_id <> claunote_compte() "
                 "AND (r.public OR claunote_campagne_publique(r.campagne_id))")


def partages_documents():
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT d.id, d.titre, d.nom, d.niveau, d.matiere, d.type, d.chapitre, d.date_doc, d.compte_id, {_AUTEUR}
                FROM documents d JOIN comptes a ON a.id = d.compte_id WHERE {_DOC_PUBLIC}
                ORDER BY auteur, d.niveau DESC, d.matiere, d.type, d.date_doc DESC NULLS LAST, d.id DESC""", _AUTEUR=sql.SQL(_AUTEUR), _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC))).fetchall()


def partages_revisions():
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT r.id, r.genre, r.sujet, r.niveau, r.matiere, r.cree_le, r.campagne_id, r.compte_id, {_AUTEUR}
                FROM revisions r JOIN comptes a ON a.id = r.compte_id WHERE {_REV_PUBLIQUE}
                ORDER BY r.cree_le DESC, r.id DESC""", _AUTEUR=sql.SQL(_AUTEUR), _REV_PUBLIQUE=sql.SQL(_REV_PUBLIQUE))).fetchall()


def partages_campagnes():
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT k.id, k.titre, k.debut, k.fin, k.compte_id, {_AUTEUR}
                FROM campagnes k JOIN comptes a ON a.id = k.compte_id
                WHERE k.public AND k.compte_id <> claunote_compte() ORDER BY k.debut DESC, k.id DESC""", _AUTEUR=sql.SQL(_AUTEUR))).fetchall()


def document_partage(doc_id: int):
    with partages(), connect() as c:
        return c.execute(_q("SELECT d.*, {_AUTEUR} FROM documents d JOIN comptes a ON a.id = d.compte_id "
                            "WHERE d.id = %s AND {_DOC_PUBLIC}", _AUTEUR=sql.SQL(_AUTEUR), _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC)), (doc_id,)).fetchone()


def revision_partagee(rev_id: int):
    with partages(), connect() as c:
        return c.execute(_q("SELECT r.*, {_AUTEUR} FROM revisions r JOIN comptes a ON a.id = r.compte_id "
                            "WHERE r.id = %s AND {_REV_PUBLIQUE}", _AUTEUR=sql.SQL(_AUTEUR), _REV_PUBLIQUE=sql.SQL(_REV_PUBLIQUE)), (rev_id,)).fetchone()


def cartes_partagees(rev_id: int):
    with partages(), connect() as c:
        return c.execute("SELECT id, recto, verso, source FROM cartes WHERE revision_id = %s AND claunote_revision_publique(%s) "
                         "ORDER BY id", (rev_id, rev_id)).fetchall()


def campagne_partagee(campagne_id: int):
    """La campagne publique et ses révisions prêtes."""
    with partages(), connect() as c:
        k = c.execute(_q("SELECT k.*, {_AUTEUR} FROM campagnes k JOIN comptes a ON a.id = k.compte_id "
                         "WHERE k.id = %s AND k.public AND k.compte_id <> claunote_compte()", _AUTEUR=sql.SQL(_AUTEUR)), (campagne_id,)).fetchone()
        if k is None:
            return None, []
        revs = c.execute("SELECT id, genre, sujet, matiere, niveau FROM revisions WHERE campagne_id = %s "
                         "AND statut = 'pret' ORDER BY matiere NULLS LAST, id", (campagne_id,)).fetchall()
        return k, revs


def documents_partages(ids: list[int]):
    """Sources d'une révision partagée : seulement celles qui sont publiques elles aussi."""
    with partages(), connect() as c:
        rows = c.execute(_q("SELECT d.id, d.titre, d.nom FROM documents d WHERE d.id = ANY(%s) AND {_DOC_PUBLIC}", _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC)),
                         (ids,)).fetchall()
    par_id = {r["id"]: r for r in rows}
    return [par_id[i] for i in ids if i in par_id]


# --- Demandes IA des comptes sans forfait Claude (demandes_ia.py) ------------------------
# Lues et décidées hors du compte de la requête (sans_compte) : l'admin voit celles de tous les invités.

def mettre_en_demande(table: str, item_id: int) -> bool:
    """Marque une révision ou une campagne « chez l'admin » ; vrai si elle ne l'était pas déjà."""
    assert table in ("revisions", "campagnes")
    with sans_compte(), connect() as c:
        ok = c.execute(_q("UPDATE {table} SET validation = 'attente', demande_le = now() "
                          "WHERE id = %s AND validation IS NULL", table=sql.Identifier(table)), (item_id,)).rowcount == 1
        if ok and table == "campagnes":   # ses supports font partie de la même demande
            c.execute("UPDATE revisions SET validation = 'attente', demande_le = now() "
                      "WHERE campagne_id = %s AND statut = 'en_attente' AND validation IS NULL", (item_id,))
        return ok


def demandes_ia():
    """Demandes en attente de l'admin, les plus anciennes d'abord (supports d'une campagne : avec elle)."""
    with sans_compte(), connect() as c:
        revs = c.execute(
            _q("""SELECT 'revision' AS quoi, r.id, r.genre, r.sujet, r.consigne, r.retouche, r.doc_ids, r.niveau,
                       r.matiere, r.demande_le, r.compte_id, {_AUTEUR}
                FROM revisions r JOIN comptes a ON a.id = r.compte_id
                WHERE r.validation = 'attente' AND r.statut = 'en_attente' AND r.campagne_id IS NULL""", _AUTEUR=sql.SQL(_AUTEUR))).fetchall()
        camps = c.execute(
            _q("""SELECT 'campagne' AS quoi, k.id, 'campagne' AS genre, k.titre AS sujet, k.consigne, NULL AS retouche,
                       k.debut, k.fin, k.demande_le, k.compte_id, {_AUTEUR},
                       (SELECT count(*) FROM revisions r WHERE r.campagne_id = k.id) AS nb_supports
                FROM campagnes k JOIN comptes a ON a.id = k.compte_id
                WHERE k.validation = 'attente' AND k.statut = 'en_attente'""", _AUTEUR=sql.SQL(_AUTEUR))).fetchall()
    return sorted([*revs, *camps], key=lambda d: (d["demande_le"] is None, d["demande_le"]))


def nb_demandes_ia() -> int:
    with sans_compte(), connect() as c:
        return c.execute(
            "SELECT (SELECT count(*) FROM revisions WHERE validation = 'attente' AND statut = 'en_attente' "
            "AND campagne_id IS NULL) + (SELECT count(*) FROM campagnes WHERE validation = 'attente' "
            "AND statut = 'en_attente') AS n").fetchone()["n"]


def decider_demande(quoi: str, item_id: int, oui: bool, erreur: str = ""):
    """Oui : la tâche part au prochain tour du worker, sur le forfait de l'admin. Non : en erreur avec la raison
    (une modification refusée garde la version d'avant). Renvoie la ligne décidée, ou None si déjà décidée."""
    with sans_compte(), connect() as c:
        if quoi == "campagne":
            k = c.execute("UPDATE campagnes SET validation = %s, statut = CASE WHEN %s THEN statut ELSE 'erreur' END, "
                          "erreur = CASE WHEN %s THEN erreur ELSE %s END "
                          "WHERE id = %s AND validation = 'attente' RETURNING id, titre AS sujet, compte_id",
                          ("acceptee" if oui else "refusee", oui, oui, erreur, item_id)).fetchone()
            if k:
                c.execute("UPDATE revisions SET validation = %s, statut = CASE WHEN %s THEN statut ELSE 'erreur' END, "
                          "erreur = CASE WHEN %s THEN erreur ELSE %s END "
                          "WHERE campagne_id = %s AND statut = 'en_attente'",
                          ("acceptee" if oui else "refusee", oui, oui, erreur, item_id))
            return k
        if oui:
            return c.execute("UPDATE revisions SET validation = 'acceptee' WHERE id = %s AND validation = 'attente' "
                             "RETURNING id, genre, sujet, compte_id, retouche", (item_id,)).fetchone()
        # Refus d'une modification : la fiche reste prête, avec la raison ; sinon la révision passe en erreur
        return c.execute(
            """UPDATE revisions SET validation = 'refusee', erreur = %(e)s,
                      statut = CASE WHEN retouche IS NOT NULL AND contenu IS NOT NULL THEN 'pret' ELSE 'erreur' END,
                      retouche = NULL
               WHERE id = %(id)s AND validation = 'attente' RETURNING id, genre, sujet, compte_id""",
            {"e": erreur, "id": item_id}).fetchone()


def notifier_compte(compte_id: int | None, cle: str, titre: str, corps: str = "", url: str = "/",
                    statut: str = "attente") -> bool:
    """Notification pour un compte précis (None : les admins), d'où qu'on soit (site ou worker)."""
    with sans_compte(), connect() as c:
        return c.execute("INSERT INTO notifications (cle, titre, corps, url, compte_id, statut) "
                         "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (cle) DO NOTHING RETURNING id",
                         (cle, titre, corps, url, compte_id, statut)).fetchone() is not None


def bibliotheque_partagee():
    """Cours que les autres comptes ont rendus publics, comptés par niveau, matière, type (lecture seule)."""
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT d.niveau, d.matiere, d.type, count(*) AS n, string_agg(DISTINCT coalesce(nullif(a.nom, ''), a.identifiant), ', ') AS auteurs
                FROM documents d JOIN comptes a ON a.id = d.compte_id WHERE {_DOC_PUBLIC}
                GROUP BY d.niveau, d.matiere, d.type ORDER BY d.niveau, d.matiere, d.type""", _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC))).fetchall()


def liste_partagee(niveau: str, matiere: str, type_: str):
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT d.id, d.titre, d.nom, d.chapitre, d.date_doc, d.resume, d.tags, {_AUTEUR}
                FROM documents d JOIN comptes a ON a.id = d.compte_id
                WHERE {_DOC_PUBLIC} AND d.niveau = %s AND d.matiere = %s AND d.type = %s
                ORDER BY d.date_doc DESC NULLS LAST, d.id DESC""", _AUTEUR=sql.SQL(_AUTEUR), _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC)), (niveau, matiere, type_)).fetchall()


def titres_documents_tous(ids: list[int]) -> dict[int, str]:
    """Titres des cours d'une demande IA, quel que soit le compte (page de l'admin)."""
    if not ids:
        return {}
    with sans_compte(), connect() as c:
        return {r["id"]: r["titre"] or r["nom"] for r in
                c.execute("SELECT id, titre, nom FROM documents WHERE id = ANY(%s)", (list(set(ids)),)).fetchall()}


# --- Notes (notes.py) : à chaque compte les siennes ; « Tout voir » de l'admin les montre toutes ---------------
# Seul l'auteur les modifie (compte_id = claunote_compte()), même l'admin avec « Tout voir ».

_NOTE_COLS = ("n.id, n.titre, n.niveau, n.matiere, n.document_id, n.epinglee, n.public, n.archive_le, n.cree_le, "
              "n.maj_le, n.compte_id, left(n.contenu, 600) AS debut, length(n.contenu) AS taille, "
              "coalesce(nullif(a.nom, ''), a.identifiant) AS auteur, "
              "(SELECT coalesce(nullif(d.titre, ''), d.nom) FROM documents d WHERE d.id = n.document_id) AS cours_titre")
_NOTE_DE = "notes n LEFT JOIN comptes a ON a.id = n.compte_id"
_A_L_AUTEUR = "compte_id = claunote_compte()"


def creer_note(titre: str = "", contenu: str = "", niveau: str | None = None, matiere: str | None = None,
               document_id: int | None = None) -> dict:
    with connect() as c:
        return c.execute("INSERT INTO notes (titre, contenu, niveau, matiere, document_id) VALUES (%s, %s, %s, %s, %s) "
                         "RETURNING id, maj_le", (titre, contenu, niveau, matiere, document_id)).fetchone()


def note(note_id: int):
    with connect() as c:
        return c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                            "WHERE n.id = %s", _NOTE_DE=sql.SQL(_NOTE_DE)), (note_id,)).fetchone()


CHAMPS_NOTE = {"titre", "contenu", "niveau", "matiere", "document_id", "epinglee", "archive_le"}


def maj_note(note_id: int, base=None, **champs) -> tuple[str, object]:
    """('ok', maj_le), ('conflit', note actuelle) si elle a changé depuis `base`, ('absente', None) sinon.
    `base` : la version (maj_le) sur laquelle l'éditeur a travaillé ; None : pas de contrôle (actions)."""
    inconnus = set(champs) - CHAMPS_NOTE
    if inconnus or not champs:
        raise ValueError(f"champs : {inconnus or 'aucun'}")
    cols = _colonnes(champs)
    with connect() as c:
        r = c.execute(_q("UPDATE notes SET {cols}, maj_le = clock_timestamp() WHERE id = %s AND {_A_L_AUTEUR} "
                         "AND (%s::timestamptz IS NULL OR maj_le = %s::timestamptz) RETURNING maj_le", cols=cols, _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                      (*champs.values(), note_id, base, base)).fetchone()
        if r:
            return "ok", r["maj_le"]
        actuelle = c.execute(_q("SELECT id, titre, contenu, maj_le FROM notes WHERE id = %s AND {_A_L_AUTEUR}", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                             (note_id,)).fetchone()
    return ("conflit", actuelle) if actuelle else ("absente", None)


def changer_note(note_id: int, **champs) -> bool:
    """Épingler, archiver, restaurer : sans toucher à la date de modification du texte."""
    inconnus = set(champs) - {"epinglee", "archive_le"}
    if inconnus or not champs:
        raise ValueError(f"champs : {inconnus or 'aucun'}")
    cols = _colonnes(champs)
    with connect() as c:
        return c.execute(_q("UPDATE notes SET {cols} WHERE id = %s AND {_A_L_AUTEUR}", cols=cols, _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (*champs.values(), note_id)).rowcount == 1


def ajouter_a_note_titree(titre: str, morceau: str) -> int:
    """Ajoute `morceau` à la fin de SA note (non archivée) nommée `titre`, créée au besoin. Renvoie son id.
    Sert aux extraits surlignés dans Actualités (une seule note « Extraits d'articles » par compte)."""
    with connect() as c:
        r = c.execute(_q("UPDATE notes SET contenu = CASE WHEN contenu = '' THEN %s ELSE contenu || E'\\n\\n' || %s END, "
                         "maj_le = clock_timestamp() WHERE id = (SELECT id FROM notes WHERE {_A_L_AUTEUR} "
                         "AND titre = %s AND archive_le IS NULL ORDER BY id LIMIT 1) RETURNING id", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                      (morceau, morceau, titre)).fetchone()
        if r:
            return r["id"]
        return c.execute("INSERT INTO notes (titre, contenu) VALUES (%s, %s) RETURNING id", (titre, morceau)).fetchone()["id"]


def supprimer_note(note_id: int) -> bool:
    with connect() as c:
        return c.execute(_q("DELETE FROM notes WHERE id = %s AND {_A_L_AUTEUR}", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (note_id,)).rowcount == 1


def versions_note(note_id: int) -> list[dict]:
    """Les versions gardées d'une note, de la plus récente à la plus ancienne (lisibles par son auteur, et par
    l'admin en « Tout voir », comme la note)."""
    with connect() as c:
        return c.execute("SELECT id, titre, contenu, le, raison FROM notes_versions WHERE note_id = %s "
                         "ORDER BY le DESC, id DESC", (note_id,)).fetchall()


def version_note(note_id: int, version_id: int):
    with connect() as c:
        return c.execute("SELECT id, titre, contenu, le, raison FROM notes_versions WHERE id = %s AND note_id = %s",
                         (version_id, note_id)).fetchone()


def revenir_version_note(note_id: int, version_id: int):
    """Remet SA note dans l'état d'une version. L'état actuel est gardé avant (on peut revenir du retour).
    Renvoie la nouvelle date de modification, None si la note ou la version n'est pas à lui."""
    with connect() as c, c.transaction():   # set_config(…, true) ne vaut que pour cette transaction
        c.execute("SELECT set_config('claunote.version_raison', 'avant_retour', true)")
        r = c.execute(_q("UPDATE notes n SET titre = v.titre, contenu = v.contenu, maj_le = clock_timestamp() "
                         "FROM notes_versions v WHERE n.id = %s AND v.id = %s AND v.note_id = n.id "
                         "AND n.{_A_L_AUTEUR} RETURNING n.maj_le", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (note_id, version_id)).fetchone()
    return r["maj_le"] if r else None


def eclaircir_versions_notes(maintenant: dt.datetime | None = None) -> int:
    """Éclaircit les vieilles versions, sans plafond de nombre : tout est gardé pendant 7 jours, puis la dernière
    version de chaque jour jusqu'à 3 mois, puis la dernière de chaque semaine. Renvoie le nombre effacé."""
    with connect() as c:
        return c.execute("""
            DELETE FROM notes_versions WHERE id IN (
                SELECT id FROM (
                    SELECT id, row_number() OVER (PARTITION BY note_id,
                        date_trunc(CASE WHEN le < %(t)s - interval '3 months' THEN 'week' ELSE 'day' END,
                                   le AT TIME ZONE 'Europe/Paris') ORDER BY le DESC, id DESC) AS rang
                    FROM notes_versions WHERE le < %(t)s - interval '7 days') x
                WHERE rang > 1)""", {"t": maintenant or dt.datetime.now(dt.timezone.utc)}).rowcount


TRIS_NOTES = {"modifiee": "n.maj_le DESC, n.id DESC", "creee": "n.cree_le DESC, n.id DESC",
              "titre": "lower(coalesce(nullif(n.titre, ''), ltrim(n.contenu, E'# \\t\\n-*>'))), n.id"}


def notes(q: str = "", niveau: str | None = None, matiere: str | None = None, libres: bool = False,
          archivees: bool = False, publiques_des_autres: bool = False, tri: str = "modifiee"):
    """Les notes (sans leur texte entier), épinglées puis les plus récentes. `q` : recherche pendant la frappe
    (début des mots, titre, matière et texte) ; `libres` : celles sans matière. `publiques_des_autres` : les notes
    que les autres comptes ont rendues publiques (lecture seule), avec les mêmes filtres."""
    from claunote import notes as n_
    conditions = [sql.SQL("n.archive_le IS NOT NULL" if archivees and not publiques_des_autres else "n.archive_le IS NULL")]
    if publiques_des_autres:
        conditions += [sql.SQL("n.public"), sql.SQL("n.compte_id <> claunote_compte()")]
    params: list = []
    if libres:
        conditions.append(sql.SQL("n.matiere IS NULL"))
    elif matiere:
        conditions.append(sql.SQL("n.matiere = %s AND n.niveau IS NOT DISTINCT FROM %s"))
        params += [matiere, niveau]
    requete = n_.requete_prefixe(q)
    if q.strip():
        conditions.append(sql.SQL("(n.recherche @@ to_tsquery('french', %s) OR n.titre ILIKE %s OR n.contenu ILIKE %s)"
                                  if requete else "(n.titre ILIKE %s OR n.contenu ILIKE %s)"))
        motif = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params += ([requete] if requete else []) + [motif, motif]
    ordre = sql.SQL(TRIS_NOTES.get(tri, TRIS_NOTES["modifiee"]))
    ordre = ordre if publiques_des_autres else _q("n.epinglee DESC, {ordre}", ordre=ordre)
    if requete:
        ordre = _q("ts_rank(n.recherche, to_tsquery('french', %s)) DESC, {ordre}", ordre=ordre)
        params.append(requete)
    with partages() if publiques_des_autres else nullcontext(), connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE {conditions} ORDER BY {ordre}",
                            _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), conditions=_et(conditions),
                            ordre=ordre),
                         params).fetchall()


def matieres_notes():
    """(niveau, matière, nombre) des notes en cours (pas archivées), pour les filtres."""
    with connect() as c:
        return c.execute("SELECT niveau, matiere, count(*) AS n FROM notes WHERE archive_le IS NULL AND matiere IS NOT NULL "
                         "GROUP BY niveau, matiere ORDER BY niveau DESC NULLS LAST, matiere").fetchall()


def notes_par_matiere() -> dict:
    """Pour l'onglet Cours : {(niveau, matière): {"miennes": n, "publiques": n}} des notes en cours (pas archivées).
    « miennes » suit la règle du compte (ses notes ; tout en « Tout voir ») ; « publiques » : celles que les AUTRES
    comptes ont rendues publiques (jamais une note privée d'un autre)."""
    par: dict = {}
    with connect() as c:
        for r in c.execute("SELECT niveau, matiere, count(*) AS n FROM notes WHERE archive_le IS NULL "
                           "AND matiere IS NOT NULL GROUP BY niveau, matiere").fetchall():
            par.setdefault((r["niveau"], r["matiere"]), {"miennes": 0, "publiques": 0})["miennes"] = r["n"]
    with partages(), connect() as c:
        for r in c.execute("SELECT niveau, matiere, count(*) AS n FROM notes WHERE archive_le IS NULL AND public "
                           "AND matiere IS NOT NULL AND compte_id <> claunote_compte() GROUP BY niveau, matiere").fetchall():
            par.setdefault((r["niveau"], r["matiere"]), {"miennes": 0, "publiques": 0})["publiques"] = r["n"]
    return par


def nb_notes() -> dict:
    with connect() as c:
        return c.execute("SELECT count(*) FILTER (WHERE archive_le IS NULL) AS actives, "
                         "count(*) FILTER (WHERE archive_le IS NULL AND matiere IS NULL) AS libres, "
                         "count(*) FILTER (WHERE archive_le IS NOT NULL) AS archivees FROM notes").fetchone()


def notes_du_document(doc_id: int):
    """Ses notes sur ce cours (le sien, ou un cours partagé qu'il lit)."""
    with connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.document_id = %s AND n.archive_le IS NULL "
                            "AND n.{_A_L_AUTEUR} ORDER BY n.epinglee DESC, n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (doc_id,)).fetchall()


def notes_matiere(niveau: str, matiere: str):
    """Ses notes d'une matière, à cocher pour une fiche ou un quiz."""
    with connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.matiere = %s AND n.niveau IS NOT DISTINCT FROM %s "
                            "AND n.archive_le IS NULL AND n.{_A_L_AUTEUR} ORDER BY n.epinglee DESC, n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (matiere, niveau)).fetchall()


def notes_publiques_du_document(doc_id: int):
    """Les notes que les autres comptes ont rendues publiques sur ce cours (lecture seule)."""
    with partages(), connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.document_id = %s AND n.public "
                            "AND n.archive_le IS NULL AND n.compte_id <> claunote_compte() ORDER BY n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE)),
                         (doc_id,)).fetchall()


def notes_a_lier(niveau: str | None, matiere: str | None, doc_id: int):
    """Ses notes de la matière d'un cours qui ne sont rattachées à aucun cours : à lier en un appui."""
    if not matiere:
        return []
    with connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.matiere = %s AND n.niveau IS NOT DISTINCT FROM %s "
                            "AND n.document_id IS NULL AND n.archive_le IS NULL AND n.{_A_L_AUTEUR} "
                            "ORDER BY n.epinglee DESC, n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (matiere, niveau)).fetchall()


def lier_note(note_id: int, document_id: int | None, niveau: str | None = None, matiere: str | None = None) -> bool:
    """Rattache sa note à un cours (ou la détache : None). Une note sans matière prend celle du cours : sa copie
    kDrive (« kDrive seul ») change alors de dossier (Notes/Libres → Notes/<année>/<matière>), refaite au prochain
    tour sans toucher à maj_le (la version de l'éditeur)."""
    with connect() as c:
        return c.execute(_q("UPDATE notes SET document_id = %s, niveau = CASE WHEN matiere IS NULL THEN %s ELSE niveau END, "
                            "kdrive_copie_le = CASE WHEN matiere IS NULL AND %s::text IS NOT NULL THEN NULL "
                            "ELSE kdrive_copie_le END, "
                            "matiere = coalesce(matiere, %s) WHERE id = %s AND {_A_L_AUTEUR}", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (document_id, niveau, matiere, matiere, note_id)).rowcount == 1


def notes_pour_revision(doc_ids: list[int], matieres: list[tuple[str | None, str]], sujet: str | None = None,
                        choisies: list[int] | None = None, exclues: list[int] | None = None):
    """Notes que l'IA lit avec les cours d'une révision : les siennes et celles que les autres ont rendues
    publiques (jamais une note privée d'un autre), pas archivées, pas vides.

        cochées dans le formulaire ─┐
        rattachées aux cours lus ───┼─► toujours
        de la matière ──────────────┴─► toutes si la révision couvre la matière entière (`sujet` vide),
                                        sinon celles qui parlent du sujet (un mot du sujet suffit)
    `exclues` : décochées par l'élève, jamais lues. Ordre : cochées et rattachées, puis les plus proches du sujet."""
    from claunote import notes as n_
    requete = n_.requete_prefixe(sujet or "")
    souple = requete.replace(" & ", " | ") if requete else None
    niveaux = [niv or "" for niv, _ in matieres]
    noms = [mat for _, mat in matieres]
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE}
               WHERE n.archive_le IS NULL AND length(btrim(n.contenu)) > 0
                 AND (n.compte_id = claunote_compte() OR n.public) AND NOT (n.id = ANY(%(exclues)s))
                 AND (n.id = ANY(%(choisies)s) OR n.document_id = ANY(%(docs)s)
                      OR (EXISTS (SELECT 1 FROM unnest(%(niveaux)s::text[], %(noms)s::text[]) AS m(niv, mat)
                                  WHERE n.matiere = m.mat AND coalesce(n.niveau, '') = m.niv)
                          AND (%(souple)s::text IS NULL OR n.recherche @@ to_tsquery('french', %(souple)s))))
               ORDER BY coalesce(n.id = ANY(%(choisies)s) OR n.document_id = ANY(%(docs)s), false) DESC,
                        CASE WHEN %(souple)s::text IS NULL THEN 0
                             ELSE ts_rank(n.recherche, to_tsquery('french', %(souple)s)) END DESC,
                        n.compte_id <> claunote_compte(), n.epinglee DESC, n.maj_le DESC, n.id""", _NOTE_DE=sql.SQL(_NOTE_DE)),
            {"exclues": list(exclues or []), "choisies": list(choisies or []), "docs": list(doc_ids or []),
             "niveaux": niveaux, "noms": noms, "souple": souple}).fetchall()


def notes_lisibles(ids: list[int]):
    """Notes citées par une révision : les siennes et les publiques des autres, dans l'ordre demandé."""
    if not ids:
        return []
    with partages(), connect() as c:
        lignes = c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                              "WHERE n.id = ANY(%s) AND (n.compte_id = claunote_compte() OR n.public)", _NOTE_DE=sql.SQL(_NOTE_DE)),
                           (list(ids),)).fetchall()
    par_id = {n["id"]: n for n in lignes}
    return [par_id[i] for i in ids if i in par_id]


def notes_choisies(ids: list[int]):
    """Notes cochées (les siennes seulement), texte compris."""
    if not ids:
        return []
    with connect() as c:
        return c.execute(_q("SELECT * FROM notes WHERE id = ANY(%s) AND {_A_L_AUTEUR} ORDER BY maj_le DESC", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (list(ids),)).fetchall()


def notes_pour_question(q: str, niveau: str | None, matiere: str | None, limite: int = 3):
    """Les notes qui parlent de la question (chat « Une question »), dans la matière choisie s'il y en a une :
    les siennes et celles que les autres ont rendues publiques, les plus proches d'abord."""
    from claunote import notes as n_
    requete = n_.requete_prefixe(q)
    if not requete:
        return []
    conditions = [sql.SQL("(n.compte_id = claunote_compte() OR n.public)"), sql.SQL("n.archive_le IS NULL"),
                  sql.SQL("n.recherche @@ to_tsquery('french', %s)")]
    params = [requete]
    if matiere:
        conditions.append(sql.SQL("n.matiere = %s"))
        params.append(matiere)
    if niveau:
        conditions.append(sql.SQL("n.niveau IS NOT DISTINCT FROM %s"))
        params.append(niveau)
    with partages(), connect() as c:
        # Les mots d'une question ne sont pas tous dans la note : au moins l'un d'eux (|), les meilleures d'abord
        souple = requete.replace(" & ", " | ")
        params[0] = souple
        return c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                            "WHERE {conditions} "
                            "ORDER BY ts_rank(n.recherche, to_tsquery('french', %s)) DESC, n.compte_id <> claunote_compte() "
                            "LIMIT %s", _NOTE_DE=sql.SQL(_NOTE_DE), conditions=_et(conditions)),
                         (*params, requete, limite)).fetchall()


def chercher_notes(q: str, limite: int | None = 10):
    """Recherche du site : ses notes en cours qui contiennent tous les mots, extrait surligné (limite=None : toutes)."""
    with connect() as c:
        return c.execute(
            _q("""SELECT n.id, n.titre, n.niveau, n.matiere, n.maj_le, left(n.contenu, 600) AS debut,
                      ts_headline('french', n.contenu, requete, 'MaxFragments=2, MaxWords=25, MinWords=8') AS extrait
               FROM notes n, websearch_to_tsquery('french', %s) AS requete
               WHERE n.recherche @@ requete AND n.archive_le IS NULL AND n.{_A_L_AUTEUR}
               ORDER BY ts_rank(n.recherche, requete) DESC LIMIT %s""", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (q, limite)).fetchall()


def cours_pour_note(niveau: str, matiere: str):
    """Cours auxquels rattacher une note : les siens et ceux qu'il lit en partage, de cette matière."""
    with partages(), connect() as c:
        lignes = c.execute("SELECT d.id, d.titre, d.nom, d.type, d.date_doc, d.compte_id FROM documents d "
                           "WHERE d.statut = 'classe' AND d.niveau = %s AND d.matiere = %s "
                           "ORDER BY d.compte_id <> claunote_compte(), d.date_doc DESC NULLS LAST, d.id DESC",
                           (niveau, matiere)).fetchall()
    vus, uniques = set(), []
    for d in lignes:                      # même titre en double (scans repris) : un seul, le sien et le plus récent
        cle = " ".join((d["titre"] or d["nom"] or "").casefold().split())
        if cle not in vus:
            vus.add(cle)
            uniques.append(d)
    return uniques


def cours_lisible(doc_id: int):
    """Le cours si ce compte peut le lire (le sien, ou partagé avec lui) : titre, matière, à qui."""
    with partages(), connect() as c:
        return c.execute("SELECT d.id, d.titre, d.nom, d.niveau, d.matiere, d.type, d.compte_id FROM documents d "
                         "WHERE d.id = %s AND (d.compte_id = claunote_compte() OR claunote_tout() OR d.statut = 'classe')",
                         (doc_id,)).fetchone()


def partages_notes():
    with partages(), connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.public AND n.archive_le IS NULL "
                            "AND n.compte_id <> claunote_compte() ORDER BY n.maj_le DESC, n.id DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE))).fetchall()


def note_partagee(note_id: int):
    with partages(), connect() as c:
        return c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                            "WHERE n.id = %s AND n.public AND n.archive_le IS NULL AND n.compte_id <> claunote_compte()", _NOTE_DE=sql.SQL(_NOTE_DE)),
                         (note_id,)).fetchone()


# --- Santé de la VM (sante.py) -----------------------------------------------------------------------------

def taille_base_mo() -> float:
    with sans_compte(), connect() as c:
        return c.execute("SELECT pg_database_size(current_database()) / 1048576.0 AS mo").fetchone()["mo"]


def sante_noter(m: dict):
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO sante_mesures (cpu, ram_pct, ram_mo, ram_total_mo, swap_mo, charge, disque_libre_go, "
                  "base_mo) VALUES (%(cpu)s, %(ram_pct)s, %(ram_mo)s, %(ram_total_mo)s, %(swap_mo)s, %(charge)s, "
                  "%(disque_libre_go)s, %(base_mo)s) ON CONFLICT (le) DO NOTHING", m)


def sante_pages_noter(lignes: list[dict]):
    if not lignes:
        return
    with sans_compte(), connect() as c:
        c.cursor().executemany(
            "INSERT INTO sante_pages (le, chemin, n, moyenne_ms, p95_ms, max_ms) "
            "VALUES (%(le)s, %(chemin)s, %(n)s, %(moyenne_ms)s, %(p95_ms)s, %(max_ms)s)", lignes)


def sante_serie(heures: int = 24, points: int = 96) -> list[dict]:
    """Mesures regroupées en `points` intervalles (graphique de la page État) : moyenne et pic."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT to_timestamp(floor(extract(epoch FROM le) / %(pas)s) * %(pas)s) AS le,
                      avg(cpu) AS cpu, max(cpu) AS cpu_max, avg(ram_pct) AS ram_pct, max(ram_pct) AS ram_max,
                      max(swap_mo) AS swap_mo, avg(charge) AS charge
                 FROM sante_mesures WHERE le > now() - make_interval(hours => %(h)s)
                GROUP BY 1 ORDER BY 1""", {"h": heures, "pas": heures * 3600 / points}).fetchall()


def sante_derniere() -> dict | None:
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM sante_mesures ORDER BY le DESC LIMIT 1").fetchone()


def sante_recentes(minutes: int) -> list[dict]:
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM sante_mesures WHERE le > now() - make_interval(mins => %s) ORDER BY le",
                         (minutes,)).fetchall()


def sante_pages_lentes(heures: int = 24, limite: int = 12) -> list[dict]:
    """Pages les plus lentes côté serveur : moyenne pondérée, pire p95 d'une fenêtre, pire temps."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT chemin, sum(n)::int AS n, sum(moyenne_ms * n) / sum(n) AS moyenne_ms,
                      max(p95_ms) AS p95_ms, max(max_ms) AS max_ms
                 FROM sante_pages WHERE le > now() - make_interval(hours => %s)
                GROUP BY chemin ORDER BY sum(moyenne_ms * n) / sum(n) DESC LIMIT %s""",
            (heures, limite)).fetchall()


def sante_page(chemin: str, minutes: int) -> dict:
    """Ouvertures récentes d'une page : nombre, moyenne, pire temps (alerte « Actualités lente »)."""
    with sans_compte(), connect() as c:
        r = c.execute(
            """SELECT coalesce(sum(n), 0)::int AS n, sum(moyenne_ms * n) / nullif(sum(n), 0) AS moyenne_ms,
                      max(max_ms) AS max_ms
                 FROM sante_pages WHERE chemin = %s AND le > now() - make_interval(mins => %s)""",
            (chemin, minutes)).fetchone()
    return dict(r)


def sante_purger(jours: int = 14) -> int:
    with sans_compte(), connect() as c:
        n = c.execute("DELETE FROM sante_mesures WHERE le < now() - make_interval(days => %s)", (jours,)).rowcount
        return n + c.execute("DELETE FROM sante_pages WHERE le < now() - make_interval(days => %s)",
                             (jours,)).rowcount


# --- Mode duel (duel.py) : toujours sans compte, chaque fonction vérifie que le compte est l'un des deux joueurs ---

_DUEL = """SELECT d.*, coalesce(nullif(a.nom, ''), a.identifiant) AS createur_nom,
                  coalesce(nullif(b.nom, ''), b.identifiant) AS adversaire_nom
           FROM duels d JOIN comptes a ON a.id = d.createur_id JOIN comptes b ON b.id = d.adversaire_id"""


def creer_duel(createur_id: int, adversaire_id: int, revision_id: int | None, sujet: str, questions: list[dict],
               duree: int) -> int:
    with sans_compte(), connect() as c:
        return c.execute("INSERT INTO duels (createur_id, adversaire_id, revision_id, sujet, questions, duree) "
                         "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                         (createur_id, adversaire_id, revision_id, sujet, Jsonb(questions), duree)).fetchone()["id"]


def duel(duel_id: int, compte_id: int):
    """Le duel s'il oppose ce compte, sinon None (même identifiant exact)."""
    with sans_compte(), connect() as c:
        return c.execute(_q("{_DUEL} WHERE d.id = %s AND %s IN (d.createur_id, d.adversaire_id)", _DUEL=sql.SQL(_DUEL)),
                         (duel_id, compte_id)).fetchone()


def duels_du_compte(compte_id: int, limite: int = 30):
    with sans_compte(), connect() as c:
        return c.execute(_q("{_DUEL} WHERE %s IN (d.createur_id, d.adversaire_id) ORDER BY d.cree_le DESC, d.id DESC "
                            "LIMIT %s", _DUEL=sql.SQL(_DUEL)), (compte_id, limite)).fetchall()


def nb_duels_a_jouer(compte_id: int) -> int:
    """Défis reçus pas encore acceptés, et duels prêts ou en cours (pastille, carte sur Réviser)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT count(*) AS n FROM duels WHERE (adversaire_id = %s AND statut = 'invite') "
                         "OR (%s IN (createur_id, adversaire_id) AND statut IN ('pret', 'en_cours'))",
                         (compte_id, compte_id)).fetchone()["n"]


def changer_statut_duel(duel_id: int, avant: tuple[str, ...], apres: str, debut_ms: int | None = None) -> bool:
    """Passe le duel d'un des statuts « avant » à « apres » (rien si un autre l'a déjà changé)."""
    with sans_compte(), connect() as c:
        return c.execute(
            "UPDATE duels SET statut = %s, debut_ms = coalesce(%s, debut_ms), "
            "fini_le = CASE WHEN %s IN ('fini', 'refuse', 'annule', 'expire') THEN now() ELSE fini_le END "
            "WHERE id = %s AND statut = ANY(%s) RETURNING id",
            (apres, debut_ms, apres, duel_id, list(avant))).fetchone() is not None


def noter_presence_duel(duel_id: int, compte_id: int, le_ms: int):
    with sans_compte(), connect() as c:
        c.execute("UPDATE duels SET presence = presence || jsonb_build_object(%s::text, %s::bigint) WHERE id = %s",
                  (str(compte_id), le_ms, duel_id))


def repondre_duel(duel_id: int, compte_id: int, i: int, choix: int, le_ms: int) -> bool:
    """Une seule réponse par question et par joueur : la première compte."""
    j, q = str(compte_id), str(i)
    with sans_compte(), connect() as c:
        return c.execute(
            "UPDATE duels SET reponses = reponses || jsonb_build_object(%s::text, "
            "  coalesce(reponses -> %s, '{}') || jsonb_build_object(%s::text, jsonb_build_object('choix', %s::int, 'le', %s::bigint))) "
            "WHERE id = %s AND statut = 'en_cours' AND NOT coalesce((reponses -> %s) ? %s, false) RETURNING id",
            (j, j, q, choix, le_ms, duel_id, j, q)).fetchone() is not None


def expirer_duels(avant_secondes: int) -> int:
    """Défis restés sans suite (pas acceptés, ou acceptés sans que les deux se retrouvent)."""
    with sans_compte(), connect() as c:
        return c.execute("UPDATE duels SET statut = 'expire', fini_le = now() WHERE statut IN ('invite', 'pret') "
                         "AND cree_le < now() - make_interval(secs => %s)", (avant_secondes,)).rowcount


# --- Recherche globale (recherche.py) ------------------------------------------
# Une barre pour tout : notes, révisions et Actualités par les mots et par le sens (les cours : recherche() et
# chercher_passages() plus haut). Les identifiants se choisissent en propriétaire des tables avec un filtre explicite
# (_ids_sans_rls : sous la règle, la base ne sait pas se servir des index du texte ni des vecteurs), exactement la
# visibilité du compte : les siens, et ce que les autres ont rendu public. Les lignes montrées sont relues ensuite
# sous la règle de la base : rien d'un autre compte ne peut s'afficher, même par erreur.

SENS_ARTICLES_JOURS = 30    # articles vectorisés : le dernier mois (plus vieux : par les mots seulement)
SENS_ARTICLES_GARDES = 40   # vecteurs d'articles effacés au-delà (la table d'articles va jusqu'à 120 jours)
# Textes vectorisés : le début suffit pour le sens (le modèle local lit ~2 000 caractères)
_NOTE_SENS = "left(n.titre || E'\\n' || coalesce(n.matiere, '') || E'\\n' || n.contenu, 2000)"
_REV_SENS = "left(r.sujet || E'\\n' || coalesce(r.matiere, '') || E'\\n' || coalesce(r.contenu, ''), 2000)"
_ART_SENS = "left(coalesce(nullif(a.titre_ia, ''), a.titre) || E'\\n' || a.extrait, 1000)"
# Même expression que l'index revisions_recherche (sinon la base relit chaque révision)
_REV_MOTS = ("(setweight(to_tsvector('french', coalesce(r.sujet, '')), 'A') || "
             "setweight(to_tsvector('french', left(coalesce(r.contenu, ''), 200000)), 'C'))")
_NOTE_VISIBLE = "n.archive_le IS NULL AND (n.compte_id = claunote_compte() OR n.public)"
_REV_VISIBLE = ("r.statut = 'pret' AND r.archive_le IS NULL AND (r.compte_id = claunote_compte() "
                "OR r.public OR claunote_campagne_publique(r.campagne_id))")


def sens_a_calculer(genre: str, limite: int, apres: int = 0) -> list[dict]:
    """Éléments dont le sens manque ou a changé (worker, travail interne) : id, texte, empreinte.
    Une note qu'on est en train d'écrire attend 2 minutes de calme (pas un calcul à chaque sauvegarde)."""
    with connect() as c:
        if genre == "note":
            return c.execute(
                _q("""SELECT n.id, {_NOTE_SENS} AS texte, md5({_NOTE_SENS}) AS empreinte
                    FROM notes n LEFT JOIN sens_notes s ON s.note_id = n.id
                    WHERE n.archive_le IS NULL AND n.maj_le < now() - interval '2 minutes'
                      AND btrim(n.titre || n.contenu) <> '' AND s.empreinte IS DISTINCT FROM md5({_NOTE_SENS})
                    ORDER BY n.maj_le DESC LIMIT %s""", _NOTE_SENS=sql.SQL(_NOTE_SENS)), (limite,)).fetchall()
        if genre == "revision":
            return c.execute(
                _q("""SELECT r.id, {_REV_SENS} AS texte, md5({_REV_SENS}) AS empreinte
                    FROM revisions r LEFT JOIN sens_revisions s ON s.revision_id = r.id
                    WHERE r.statut = 'pret' AND r.contenu IS NOT NULL AND r.archive_le IS NULL
                      AND s.empreinte IS DISTINCT FROM md5({_REV_SENS})
                    ORDER BY r.id DESC LIMIT %s""", _REV_SENS=sql.SQL(_REV_SENS)), (limite,)).fetchall()
        # Articles : dans l'ordre d'arrivée, à partir du dernier vu (le worker garde où il en est)
        return c.execute(
            _q("""SELECT a.id, a.compte_id, a.publie_le, {_ART_SENS} AS texte, md5({_ART_SENS}) AS empreinte
                FROM articles a WHERE a.id > %s AND a.publie_le > now() - make_interval(days => %s)
                  AND NOT EXISTS (SELECT 1 FROM sens_articles s WHERE s.article_id = a.id)
                ORDER BY a.id LIMIT %s""", _ART_SENS=sql.SQL(_ART_SENS)), (apres, SENS_ARTICLES_JOURS, limite)).fetchall()


def sens_articles_debut() -> int:
    """Premier article du dernier mois (id - 1) : là où le worker commence après un démarrage."""
    with connect() as c:
        r = c.execute("SELECT min(id) AS i FROM articles WHERE publie_le > now() - make_interval(days => %s)",
                      (SENS_ARTICLES_JOURS,)).fetchone()
    return (r["i"] or 1) - 1


def sens_articles_connus(empreintes: list[str]) -> dict[str, str]:
    """Vecteurs déjà calculés pour ces textes (le même article recopié dans un fil en miroir)."""
    if not empreintes:
        return {}
    with connect() as c:
        return {r["empreinte"]: r["v"] for r in c.execute(
            "SELECT DISTINCT ON (empreinte) empreinte, vecteur::text AS v FROM sens_articles WHERE empreinte = ANY(%s)",
            (list(set(empreintes)),)).fetchall()}


def sens_poser(genre: str, lignes: list[dict], vecteurs: list) -> None:
    """Enregistre le sens calculé (vecteurs : listes de nombres ou texte pgvector)."""
    v = [str(x) if not isinstance(x, str) else x for x in vecteurs]
    with connect() as c, c.cursor() as cur:
        if genre == "note":
            cur.executemany("INSERT INTO sens_notes (note_id, empreinte, vecteur) VALUES (%s, %s, %s::vector) "
                            "ON CONFLICT (note_id) DO UPDATE SET empreinte = EXCLUDED.empreinte, vecteur = EXCLUDED.vecteur",
                            [(l["id"], l["empreinte"], x) for l, x in zip(lignes, v)])
        elif genre == "revision":
            cur.executemany("INSERT INTO sens_revisions (revision_id, empreinte, vecteur) VALUES (%s, %s, %s::vector) "
                            "ON CONFLICT (revision_id) DO UPDATE SET empreinte = EXCLUDED.empreinte, vecteur = EXCLUDED.vecteur",
                            [(l["id"], l["empreinte"], x) for l, x in zip(lignes, v)])
        else:
            # L'article a pu être effacé entre-temps (nettoyage) : ignoré
            cur.executemany("INSERT INTO sens_articles (article_id, compte_id, publie_le, empreinte, vecteur) "
                            "SELECT %s, %s, %s, %s, %s::vector WHERE EXISTS (SELECT 1 FROM articles WHERE id = %s) "
                            "ON CONFLICT (article_id) DO NOTHING",
                            [(l["id"], l["compte_id"], l["publie_le"], l["empreinte"], x, l["id"])
                             for l, x in zip(lignes, v)])


def sens_articles_purger() -> int:
    with connect() as c:
        return c.execute("DELETE FROM sens_articles WHERE publie_le < now() - make_interval(days => %s)",
                         (SENS_ARTICLES_GARDES,)).rowcount


def sens_global_possible() -> bool:
    """Les tables de vecteurs de la recherche globale existent (pgvector présent)."""
    if _vecteurs.get("global") is None:
        with connect() as c:
            _vecteurs["global"] = c.execute("SELECT to_regclass('sens_notes') IS NOT NULL AS ok").fetchone()["ok"]
    return _vecteurs["global"]


def global_mots(genre: str, q: str, limite: int = 40) -> list[int]:
    """Identifiants qui contiennent tous les mots (les plus pertinents d'abord), puis, s'il y en a peu, au moins
    l'un des mots importants (une question tapée en entier)."""
    from claunote.question import requete as mots_souples   # import ici : question charge l'agent
    q = (q or "").strip()[:200]
    if not q:
        return []
    souple = mots_souples(q)
    if genre == "note":
        table, x, vecteur_mots, visible = "notes", "n", "n.recherche", _NOTE_VISIBLE
    else:
        table, x, vecteur_mots, visible = "revisions", "r", _REV_MOTS, _REV_VISIBLE
    table, x, vecteur_mots, visible = sql.Identifier(table), sql.Identifier(x), sql.SQL(vecteur_mots), sql.SQL(visible)
    trouves: list[int] = []
    with connect() as c, _ids_sans_rls(c):
        for fonction, texte in (("websearch_to_tsquery", q), ("to_tsquery", souple)):
            if len(trouves) >= 5 or not texte:
                break
            try:
                with c.transaction():
                    lignes = c.execute(
                        _q("""SELECT {x}.id FROM {table} {x}, {fonction}('french', %(q)s) AS rq
                            WHERE {vecteur_mots} @@ rq AND {visible} AND NOT ({x}.id = ANY(%(vus)s))
                            ORDER BY ts_rank({vecteur_mots}, rq) DESC, {x}.id DESC LIMIT %(n)s""", x=x, table=table,
                           fonction=sql.Identifier(fonction), vecteur_mots=vecteur_mots, visible=visible),
                        {"q": texte, "vus": trouves, "n": limite - len(trouves)}).fetchall()
            except psycopg.Error:   # requête souple illisible pour PostgreSQL : les mots exacts suffisent
                continue
            trouves += [l["id"] for l in lignes]
    return trouves


def global_sens(genre: str, vecteur: list | None, limite: int = 20) -> list[tuple[int, float]]:
    """(identifiant, distance) des éléments visibles les plus proches par le sens ; rien sans pgvector."""
    if vecteur is None or not sens_global_possible():
        return []
    p = {"v": str(vecteur), "n": limite}
    with connect() as c, _ids_sans_rls(c):
        if genre == "note":
            requete = _q("SELECT n.id, s.vecteur <=> %(v)s::vector AS d FROM sens_notes s JOIN notes n ON n.id = s.note_id "
                         "WHERE {_NOTE_VISIBLE} ORDER BY d LIMIT %(n)s", _NOTE_VISIBLE=sql.SQL(_NOTE_VISIBLE))
        elif genre == "revision":
            requete = _q("SELECT r.id, s.vecteur <=> %(v)s::vector AS d FROM sens_revisions s "
                         "JOIN revisions r ON r.id = s.revision_id WHERE {_REV_VISIBLE} ORDER BY d LIMIT %(n)s",
                         _REV_VISIBLE=sql.SQL(_REV_VISIBLE))
        else:
            # Ses articles seulement (pas ceux des autres comptes, même en « Tout voir ») ; l'index des vecteurs
            # continue de chercher tant qu'il n'a pas assez d'articles de ce compte (pgvector 0.8, sinon ignoré)
            for nom, valeur in (("hnsw.iterative_scan", "relaxed_order"), ("hnsw.ef_search", "100")):
                try:
                    with c.transaction():
                        c.execute("SELECT set_config(%s, %s, true)", (nom, valeur))
                except psycopg.Error:
                    pass
            requete = ("SELECT article_id AS id, vecteur <=> %(v)s::vector AS d FROM sens_articles "
                   "WHERE compte_id = claunote_compte() ORDER BY vecteur <=> %(v)s::vector LIMIT %(n)s")
        lignes = c.execute(requete, p).fetchall()
    return sorted(((l["id"], float(l["d"])) for l in lignes), key=lambda x: x[1])


def global_lignes(genre: str, ids: list[int], q: str = "") -> dict[int, dict]:
    """Ce qu'on montre de chaque élément trouvé, relu sous la règle de la base (ses éléments et les publics)."""
    if not ids:
        return {}
    options = sql.Literal("MaxFragments=2, MaxWords=25, MinWords=8")
    with partages(), connect() as c:
        if genre == "note":
            lignes = c.execute(
                _q("""SELECT n.id, n.titre, n.niveau, n.matiere, n.maj_le, n.compte_id, n.public, left(n.contenu, 600) AS debut,
                           coalesce(nullif(a.nom, ''), a.identifiant) AS auteur,
                           ts_headline('french', left(n.contenu, 20000), websearch_to_tsquery('french', %s), {options}) AS extrait
                    FROM notes n LEFT JOIN comptes a ON a.id = n.compte_id
                    WHERE n.id = ANY(%s) AND {_NOTE_VISIBLE}""", options=options, _NOTE_VISIBLE=sql.SQL(_NOTE_VISIBLE)), (q, list(ids))).fetchall()
        elif genre == "revision":
            # Quiz et flashcards sont du JSON : pas d'extrait (illisible), le titre suffit
            lignes = c.execute(
                _q("""SELECT r.id, r.genre, r.sujet, r.niveau, r.matiere, r.cree_le, r.compte_id, r.public,
                           coalesce(nullif(a.nom, ''), a.identifiant) AS auteur,
                           CASE WHEN left(ltrim(coalesce(r.contenu, '')), 1) IN ('{{', '[') THEN NULL
                                ELSE ts_headline('french', left(r.contenu, 20000), websearch_to_tsquery('french', %s),
                                                 {options}) END AS extrait
                    FROM revisions r LEFT JOIN comptes a ON a.id = r.compte_id
                    WHERE r.id = ANY(%s) AND {_REV_VISIBLE}""", options=options, _REV_VISIBLE=sql.SQL(_REV_VISIBLE)), (q, list(ids))).fetchall()
        else:
            mon = (_compte.get() or (None,))[0]   # ses articles seulement, comme global_sens (pas en « Tout voir »)
            lignes = [_editeur(l) for l in _articles_par_ids(c, ids).values() if mon is None or l["compte_id"] == mon]
    return {l["id"]: l for l in lignes}


# --- Mémoire perso de l'IA (memoire.py) ------------------------------------------------------------------------

def souvenir_retenir(compte_id: int, cle: str, genre: str, texte: str, source: str, matiere: str | None,
                     poids: int, ajouter: bool):
    """Un souvenir effacé par l'élève (oublie) n'est jamais réécrit."""
    with connect() as c:
        c.execute(
            """INSERT INTO souvenirs (compte_id, cle, genre, texte, source, matiere, poids)
               VALUES (%(c)s, %(cle)s, %(g)s, %(t)s, %(s)s, %(m)s, %(p)s)
               ON CONFLICT (compte_id, cle) DO UPDATE SET genre = EXCLUDED.genre, texte = EXCLUDED.texte,
                   matiere = coalesce(EXCLUDED.matiere, souvenirs.matiere), maj_le = now(),
                   poids = CASE WHEN %(a)s THEN souvenirs.poids + EXCLUDED.poids ELSE EXCLUDED.poids END
               WHERE NOT souvenirs.oublie""",
            {"c": compte_id, "cle": cle, "g": genre, "t": texte, "s": source, "m": matiere, "p": poids, "a": ajouter})


def souvenirs_elaguer(compte_id: int, garder: int):
    """Au-delà de `garder`, les moins utiles partent (jamais les épinglés ni ceux écrits par l'élève)."""
    with connect() as c:
        c.execute(
            """DELETE FROM souvenirs WHERE id IN (
                   SELECT id FROM souvenirs WHERE compte_id = %s AND NOT oublie AND NOT epingle AND source <> 'moi'
                   ORDER BY poids DESC, maj_le DESC OFFSET %s)""", (compte_id, garder))


def souvenirs(compte_id: int) -> list[dict]:
    with connect() as c:
        return c.execute("SELECT * FROM souvenirs WHERE compte_id = %s AND NOT oublie "
                         "ORDER BY epingle DESC, poids DESC, maj_le DESC", (compte_id,)).fetchall()


def souvenir_regle(compte_id: int, cle: str):
    with connect() as c:
        c.execute("DELETE FROM souvenirs WHERE compte_id = %s AND cle = %s AND NOT oublie AND NOT epingle",
                  (compte_id, cle))


def souvenirs_regles_prefixe(compte_id: int, prefixe: str):
    with connect() as c:
        c.execute("DELETE FROM souvenirs WHERE compte_id = %s AND starts_with(cle, %s) AND NOT oublie AND NOT epingle",
                  (compte_id, prefixe))


def souvenir_oublier(compte_id: int, souvenir_id: int) -> bool:
    """Ce qu'il a écrit lui-même part vraiment ; un souvenir appris garde seulement sa clé pour ne pas revenir."""
    with connect() as c:
        r = c.execute("DELETE FROM souvenirs WHERE id = %s AND compte_id = %s AND source = 'moi'",
                      (souvenir_id, compte_id))
        if r.rowcount:
            return True
        r = c.execute("UPDATE souvenirs SET oublie = true, texte = '', matiere = NULL, epingle = false, maj_le = now() "
                      "WHERE id = %s AND compte_id = %s", (souvenir_id, compte_id))
        return r.rowcount > 0


def souvenir_epingler(compte_id: int, souvenir_id: int, oui: bool) -> bool:
    with connect() as c:
        return c.execute("UPDATE souvenirs SET epingle = %s WHERE id = %s AND compte_id = %s AND NOT oublie",
                         (bool(oui), souvenir_id, compte_id)).rowcount > 0


def souvenirs_effacer(compte_id: int) -> int:
    with connect() as c:
        return c.execute("DELETE FROM souvenirs WHERE compte_id = %s", (compte_id,)).rowcount


def carte_pour_memoire(carte_id: int, compte_id: int, depuis: dt.datetime) -> dict | None:
    """Recto/verso, matière, « À revoir » des 45 derniers jours et les 3 dernières notes (la plus récente d'abord)."""
    with connect() as c:
        return c.execute(
            """SELECT k.recto, k.verso, r.matiere,
                      (SELECT count(*) FROM revues_cartes v WHERE v.carte_id = k.id AND v.note = 0
                          AND v.le > greatest(now() - interval '45 days', %s)) AS oublis,
                      (SELECT array_agg(note ORDER BY le DESC) FROM (SELECT note, le FROM revues_cartes v
                          WHERE v.carte_id = k.id AND v.le > %s ORDER BY le DESC LIMIT 3) d) AS dernieres
               FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE k.id = %s AND k.compte_id = %s""", (depuis, depuis, carte_id, compte_id)).fetchone()


def scores_quiz_matiere(compte_id: int, matiere: str, depuis: dt.datetime) -> dict:
    """Moyenne des 5 derniers quiz notés de la matière : {"n", "taux"}."""
    with connect() as c:
        lignes = c.execute(
            """SELECT (score->>'bonnes')::int AS bonnes, (score->>'total')::int AS total FROM revisions
               WHERE compte_id = %s AND genre = 'quiz' AND matiere = %s AND score IS NOT NULL
                 AND (score->>'total')::int > 0 AND coalesce(fait_le, cree_le) > %s
               ORDER BY coalesce(fait_le, cree_le) DESC LIMIT 5""", (compte_id, matiere, depuis)).fetchall()
    total = sum(r["total"] for r in lignes)
    return {"n": len(lignes), "taux": (sum(r["bonnes"] for r in lignes) / total) if total else 0.0}


# --- Erreurs regroupées (erreurs.py, page Serveur › Erreurs) -------------------------------------------------

def erreur_noter(empreinte: str, source: str, genre: str, type_: str, message: str, lieu: str, contexte: str,
                 pile: str, compte_id: int | None) -> dict:
    """Une occurrence de plus. Rend nb, lieu, source, fois_heure, revenue_maintenant (elle était marquée résolue)
    et alerte_possible (pas de notification pour elle depuis 24 h)."""
    with sans_compte(), connect() as c, c.transaction():
        avant = c.execute("SELECT resolue_le FROM erreurs WHERE empreinte = %s FOR UPDATE", (empreinte,)).fetchone()
        r = c.execute(
            """INSERT INTO erreurs AS e (empreinte, source, genre, type, message, lieu, contexte, pile, nb, compte_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s)
               ON CONFLICT (empreinte) DO UPDATE SET
                   nb = e.nb + 1, derniere = now(), message = EXCLUDED.message, contexte = EXCLUDED.contexte,
                   pile = EXCLUDED.pile, compte_id = EXCLUDED.compte_id, genre = EXCLUDED.genre,
                   revenue = e.revenue OR e.resolue_le IS NOT NULL, resolue_le = NULL
               RETURNING nb, lieu, source,
                   alerte_le IS NULL OR alerte_le < now() - interval '24 hours' AS alerte_possible""",
            (empreinte, source, genre, type_, message, lieu, contexte, pile, compte_id)).fetchone()
        c.execute("INSERT INTO erreurs_fois (empreinte) VALUES (%s)", (empreinte,))
        fois = c.execute("SELECT count(*) AS n FROM erreurs_fois WHERE empreinte = %s AND le > now() - interval '1 hour'",
                         (empreinte,)).fetchone()["n"]
    return {**r, "fois_heure": fois, "revenue_maintenant": bool(avant and avant["resolue_le"])}


def erreur_alerte_envoyee(empreinte: str, revenue: bool = False) -> bool:
    """Réserve la notification : une par empreinte et par 24 h (même si site et worker notent en même temps),
    sauf `revenue` (elle était marquée résolue : on prévient de toute façon)."""
    with sans_compte(), connect() as c:
        return c.execute("UPDATE erreurs SET alerte_le = now() WHERE empreinte = %s "
                         "AND (%s OR alerte_le IS NULL OR alerte_le < now() - interval '24 hours') RETURNING 1",
                         (empreinte, revenue)).fetchone() is not None


def erreurs_liste(vue: str = "bugs", limite: int = 200) -> list[dict]:
    """vue : bugs (non résolus), pannes (services extérieurs, non résolues), resolues."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT e.*, (SELECT count(*) FROM erreurs_fois f WHERE f.empreinte = e.empreinte
                              AND f.le > now() - interval '24 hours') AS fois_24h, k.identifiant AS compte
               FROM erreurs e LEFT JOIN comptes k ON k.id = e.compte_id
               WHERE CASE %(vue)s WHEN 'resolues' THEN e.resolue_le IS NOT NULL
                                  WHEN 'pannes' THEN e.genre = 'panne' AND e.resolue_le IS NULL
                                  ELSE e.genre = 'bug' AND e.resolue_le IS NULL END
               ORDER BY e.derniere DESC LIMIT %(limite)s""", {"vue": vue, "limite": limite}).fetchall()


def erreurs_compter() -> dict:
    """{"bugs", "pannes", "resolues", "nouveaux"} ; nouveaux : bugs non résolus vus depuis la dernière visite."""
    with sans_compte(), connect() as c:
        vu = c.execute("SELECT valeur FROM etat WHERE cle = 'erreurs_vu'").fetchone()
        return c.execute(
            """SELECT count(*) FILTER (WHERE genre = 'bug' AND resolue_le IS NULL) AS bugs,
                      count(*) FILTER (WHERE genre = 'panne' AND resolue_le IS NULL) AS pannes,
                      count(*) FILTER (WHERE resolue_le IS NOT NULL) AS resolues,
                      count(*) FILTER (WHERE genre = 'bug' AND resolue_le IS NULL
                                       AND derniere > coalesce(%s::timestamptz, '-infinity')) AS nouveaux
               FROM erreurs""", (vu["valeur"] if vu else None,)).fetchone()


def erreur_resoudre(empreinte: str | None = None, genre: str = "bug") -> int:
    """« Résolue » : sort de la liste ; si elle revient, elle y retourne marquée « revenue ».
    Sans empreinte : toutes celles du genre (bug ou panne) pas encore résolues."""
    with sans_compte(), connect() as c:
        if empreinte is None:
            return c.execute("UPDATE erreurs SET resolue_le = now(), revenue = false "
                             "WHERE resolue_le IS NULL AND genre = %s", (genre,)).rowcount
        return c.execute("UPDATE erreurs SET resolue_le = now(), revenue = false WHERE empreinte = %s",
                         (empreinte,)).rowcount


def erreurs_effacer_resolues() -> int:
    with sans_compte(), connect() as c:
        return c.execute("DELETE FROM erreurs WHERE resolue_le IS NOT NULL").rowcount
