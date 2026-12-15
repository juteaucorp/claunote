-- Carnet de configs SISR (B6, configs.py) : une note peut être une configuration d'équipement (switch, routeur,
-- pare-feu…). Même éditeur, mêmes versions (#216) ; en plus : couleurs Cisco IOS, « Explique cette config »,
-- flashcards des commandes. 'note' par défaut : toutes les notes existantes restent des notes.
ALTER TABLE notes ADD COLUMN IF NOT EXISTS genre TEXT NOT NULL DEFAULT 'note';
CREATE INDEX IF NOT EXISTS notes_configs ON notes (compte_id, maj_le DESC) WHERE genre = 'config';
