-- Incidents suivis en direct (incidents.py) : une panne repérée dans les Actualités (Microsoft 365, OVH…) est
-- suivie sur la page de statut officielle de l'entreprise et sur les signalements Downdetector, sans IA, jusqu'à
-- sa clôture. Les incidents sont des faits publics, communs à tous les comptes : tables hors règles de ligne,
-- lues et écrites seulement par le site et le worker en propriétaire (comme les duels). Chacun choisit les siens
-- (« Me tenir informé ») dans incidents_suivis.
CREATE TABLE IF NOT EXISTS incidents (
    id            SERIAL PRIMARY KEY,
    service       TEXT NOT NULL,                     -- identifiant court (« microsoft-365 », « ovhcloud »)
    nom           TEXT NOT NULL,                     -- nom affiché (« Microsoft 365 »)
    statut        TEXT NOT NULL DEFAULT 'en_cours',  -- en_cours, retabli (signes de retour à la normale), clos
    debut         TIMESTAMPTZ NOT NULL DEFAULT now(),-- premier article qui en parle
    retabli_le    TIMESTAMPTZ,
    clos_le       TIMESTAMPTZ,
    fin_raison    TEXT,                              -- d'où vient le rétablissement ou la clôture
    pages         JSONB NOT NULL DEFAULT '[]',       -- pages de statut trouvées : [[url, type]] (statuspage, instatus, rss, html)
    pages_le      TIMESTAMPTZ,                       -- dernière recherche des pages de statut
    officiel      JSONB,                             -- dernière lecture : {etat, texte, titre, statut, maj, url}
    signalements  JSONB,                             -- Downdetector : {serie, base, pic, pic_le, actuel, actuel_le, ...}
    downdetector  TEXT,                              -- nom de la page Downdetector (NULL : pas trouvée)
    evenements    TEXT[] NOT NULL DEFAULT '{}',      -- étiquettes de l'IA des articles qui en parlent
    articles      TEXT[] NOT NULL DEFAULT '{}',      -- clés des articles (articles.cle, communes aux comptes)
    dernier_article TIMESTAMPTZ,
    journal       JSONB NOT NULL DEFAULT '[]',       -- [{le, source, texte, genre}] : ce qui a changé, dans l'ordre
    releve_le     TIMESTAMPTZ,
    prochain_le   TIMESTAMPTZ NOT NULL DEFAULT now(),
    cree_le       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS incidents_un_ouvert ON incidents (service) WHERE statut <> 'clos';
CREATE INDEX IF NOT EXISTS incidents_a_relever ON incidents (prochain_le) WHERE statut <> 'clos';
CREATE INDEX IF NOT EXISTS incidents_articles ON incidents USING gin (articles);
REVOKE ALL ON incidents FROM claunote_compte;

CREATE TABLE IF NOT EXISTS incidents_suivis (
    incident_id   INT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    compte_id     INT NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    depuis        TIMESTAMPTZ NOT NULL DEFAULT now(),
    notifie_le    TIMESTAMPTZ,                       -- dernière nouvelle envoyée (au plus une par 30 min)
    vu            INT NOT NULL DEFAULT 0,            -- entrées du journal déjà annoncées à ce compte
    PRIMARY KEY (incident_id, compte_id)
);
REVOKE ALL ON incidents_suivis FROM claunote_compte;

-- Page de statut d'une entreprise, trouvée une fois (ou pas : url NULL) et gardée pour les incidents suivants
CREATE TABLE IF NOT EXISTS pages_statut (
    service       TEXT PRIMARY KEY,
    pages         JSONB NOT NULL DEFAULT '[]',
    cherche_le    TIMESTAMPTZ NOT NULL DEFAULT now()
);
REVOKE ALL ON pages_statut FROM claunote_compte;
