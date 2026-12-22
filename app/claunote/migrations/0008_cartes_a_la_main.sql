-- Flashcards à la main (pages/reviser.py, « Flashcards ») et « Explique-moi ça » (question.py).
-- Rien de nouveau côté droits : ces colonnes suivent les règles de ligne (RLS) de leurs tables, par compte.
-- cartes.a_la_main : écrite ou corrigée par la personne ; régénérer le paquet ou relire la fiche n'y touche plus.
ALTER TABLE cartes ADD COLUMN IF NOT EXISTS a_la_main BOOLEAN NOT NULL DEFAULT false;
-- cartes.point : point de fiche corrigé, son texte d'origine (points.py le reconnaît à ce texte, pas au nouveau)
ALTER TABLE cartes ADD COLUMN IF NOT EXISTS point TEXT;
-- revisions.a_la_main : paquet créé par la personne (un par matière) ; il ne se régénère pas
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS a_la_main BOOLEAN NOT NULL DEFAULT false;
-- revisions.points_retires : points de fiche supprimés, pour qu'ils ne reviennent pas au prochain « Me tester »
ALTER TABLE revisions ADD COLUMN IF NOT EXISTS points_retires TEXT[] NOT NULL DEFAULT '{}';
CREATE INDEX IF NOT EXISTS revisions_a_la_main ON revisions (compte_id, niveau, matiere) WHERE a_la_main;
-- messages.passage : passage d'un cours que la personne demande d'expliquer, gardé à part de sa question :
-- {"doc": id, "titre": "…", "texte": "…"}. C'est une donnée, jamais une consigne.
ALTER TABLE messages ADD COLUMN IF NOT EXISTS passage JSONB;
