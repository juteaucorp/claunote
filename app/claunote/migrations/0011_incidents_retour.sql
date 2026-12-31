-- Pannes suivies en direct (incidents.py) : un service coupé exprès avec un retour annoncé (« fermé jusqu'au 4 janvier »)
-- reste ouvert jusqu'à ce jour-là. Un suivi ouvert à tort (« Cyberattaques ») mène à celui qui l'a remplacé.
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS fin_prevue DATE;
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS remplace_par INT REFERENCES incidents(id) ON DELETE SET NULL;
