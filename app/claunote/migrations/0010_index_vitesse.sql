-- Des années de données sans ralentir : index mesurés sur une base de 7 000 documents, 110 000 révisions de flashcards,
-- 5 000 évènements. Rien que des ajouts ; chaque index est rejouable.

-- Compteurs du menu, matières et années des cours : lus dans l'index, sans ouvrir chaque document (ses textes)
-- (un nom de matière démesuré, trop long pour un index, ne doit pas empêcher le site de démarrer : on s'en passe alors)
DO $$ BEGIN
    CREATE INDEX IF NOT EXISTS documents_apercu ON documents (statut, niveau, matiere) INCLUDE (type, compte_id, public, relire);
EXCEPTION WHEN program_limit_exceeded THEN
    RAISE WARNING 'index documents_apercu non créé : %', SQLERRM;
END $$;

-- Progression, nouvelles flashcards du jour, points faibles ; effacer un paquet ne relit plus tout l'historique
CREATE INDEX IF NOT EXISTS revues_cartes_carte ON revues_cartes (carte_id, le);
CREATE INDEX IF NOT EXISTS revues_cartes_compte_le ON revues_cartes (compte_id, le) INCLUDE (carte_id, note);
CREATE INDEX IF NOT EXISTS reponses_quiz_revision ON reponses_quiz (revision_id);

-- Campagnes et leurs supports, Scolarité par date, révision préparée pour un contrôle
CREATE INDEX IF NOT EXISTS revisions_campagne ON revisions (campagne_id) WHERE campagne_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS pronote_evenements_compte_le ON pronote_evenements (compte_id, le);
CREATE INDEX IF NOT EXISTS pronote_evenements_revision ON pronote_evenements (revision_id) WHERE revision_id IS NOT NULL;
