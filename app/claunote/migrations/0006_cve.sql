-- Fiches des failles (cve.py) : pour chaque CVE citée dans les Actualités, les données officielles, sans IA :
-- gravité CVSS et produit (CVE.org), exploitation confirmée (catalogue KEV de la CISA, avis SSVC de la CISA),
-- probabilité d'exploitation dans les 30 jours (EPSS, FIRST). Faits publics, communs à tous les comptes : table hors
-- règles de ligne, lue et écrite par le site et le worker en propriétaire (comme les incidents).
CREATE TABLE IF NOT EXISTS cve_infos (
    cve           TEXT PRIMARY KEY,                  -- « CVE-2024-3400 » (majuscules)
    cvss          REAL,                              -- note de base (CVSS 3.1 de préférence, sinon 4.0 ou 3.0)
    severite      TEXT,                              -- CRITICAL, HIGH, MEDIUM, LOW (telle que publiée)
    vecteur       TEXT,                              -- « CVSS:3.1/AV:N/AC:L/… »
    vendeur       TEXT,
    produit       TEXT,
    nom           TEXT,                              -- nom court de la faille (catalogue KEV) ou titre de la fiche
    description   TEXT,                              -- en anglais, comme publiée
    exploitee     TEXT,                              -- 'kev' (catalogue CISA), 'active' (avis SSVC), 'poc', NULL
    kev_le        DATE,                              -- entrée au catalogue KEV
    kev_echeance  DATE,                              -- date limite de correction donnée par la CISA
    rancongiciel  BOOLEAN NOT NULL DEFAULT false,    -- utilisée par des rançongiciels (catalogue KEV)
    epss          REAL,                              -- 0 à 1
    epss_centile  REAL,
    publie_le     TIMESTAMPTZ,
    rejetee       BOOLEAN NOT NULL DEFAULT false,
    fiche_le      TIMESTAMPTZ,                       -- dernière lecture de la fiche CVE.org (trouvée ou non)
    fiche_trouvee BOOLEAN NOT NULL DEFAULT false,
    epss_le       TIMESTAMPTZ,
    vu_le         TIMESTAMPTZ                        -- dernier article qui la cite
);
CREATE INDEX IF NOT EXISTS cve_infos_kev ON cve_infos (kev_le) WHERE kev_le IS NOT NULL;
CREATE INDEX IF NOT EXISTS cve_infos_vu ON cve_infos (vu_le) WHERE vu_le IS NOT NULL;
REVOKE ALL ON cve_infos FROM claunote_compte;
