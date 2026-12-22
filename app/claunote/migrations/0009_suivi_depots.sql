-- « Mes derniers dépôts » (depots.py, page Ajouter) : le nom du fichier déposé, pour le suivre jusqu'à son rangement.
-- NULL : dépôts d'avant, morceaux d'un gros scan, documents Pronote, fichiers supprimés : jamais montrés dans la liste.
ALTER TABLE depots ADD COLUMN IF NOT EXISTS nom TEXT;
CREATE INDEX IF NOT EXISTS depots_suivis ON depots (compte_id, le DESC) WHERE nom IS NOT NULL;
-- La table n'était lue que hors compte (worker) ; lue maintenant par une page : chacun les siens, comme les tables voisines
ALTER TABLE depots ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS par_compte ON depots;
CREATE POLICY par_compte ON depots USING (compte_id = claunote_compte() OR claunote_tout())
    WITH CHECK (compte_id = claunote_compte() OR claunote_tout());
