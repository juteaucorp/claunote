-- Quel modèle a calculé le vecteur de chaque passage (modele_sens.SIGNATURE). Deux modèles ne se comparent pas : la recherche
-- ne lit que les vecteurs du modèle actuel, le worker recalcule les autres. Vide = calculé avant cette colonne, ou par une
-- version plus ancienne revenue après une mise à jour ratée : à refaire aussi.
-- (Notes, révisions, articles : la signature est au début de leur « empreinte », pas de colonne à ajouter.)
ALTER TABLE passages ADD COLUMN IF NOT EXISTS sens_par TEXT;
CREATE INDEX IF NOT EXISTS passages_sens_par ON passages (sens_par, id DESC);
