-- Points faibles par notion (B4, points_faibles.py) : chaque réponse à un quiz, question par question. Avant, seul
-- le score du dernier passage restait (revisions.score) : impossible de dire QUELLE notion revient en erreur.
-- Les flashcards ont déjà leur journal (revues_cartes) ; les deux sont lus ensemble.
CREATE TABLE IF NOT EXISTS reponses_quiz (
    id           BIGSERIAL PRIMARY KEY,
    compte_id    INT NOT NULL DEFAULT claunote_compte() REFERENCES comptes(id) ON DELETE CASCADE,
    revision_id  INT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    question     INT NOT NULL,                  -- rang de la question dans le quiz
    juste        BOOLEAN NOT NULL,
    doc_id       INT,                           -- cours cité par la question (repère D1… → documents.id), sinon NULL
    matiere      TEXT,
    notion       TEXT NOT NULL DEFAULT '',      -- repli quand la question ne cite aucun cours : sujet du quiz
    le           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS reponses_quiz_compte_le ON reponses_quiz (compte_id, le);
GRANT SELECT, INSERT, DELETE ON reponses_quiz TO claunote_compte;
GRANT USAGE, SELECT ON SEQUENCE reponses_quiz_id_seq TO claunote_compte;
ALTER TABLE reponses_quiz ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS par_compte ON reponses_quiz;   -- rejouable (base d'avant le registre des migrations)
CREATE POLICY par_compte ON reponses_quiz USING (compte_id = claunote_compte() OR claunote_tout())
    WITH CHECK (compte_id = claunote_compte() OR claunote_tout());
