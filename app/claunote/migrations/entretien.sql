-- Entretien de la base, rejoué à CHAQUE démarrage du site et du worker (après les migrations) : purges et
-- réparations qui doivent continuer à tourner. Idempotent, rapide, sans changement de schéma.
-- Le compte admin d'origine (installation neuve, ou d'avant les comptes)
INSERT INTO comptes (id, identifiant, role) SELECT 1, 'admin', 'admin' WHERE NOT EXISTS (SELECT 1 FROM comptes);
-- Purges
DELETE FROM controles WHERE le < now() - interval '90 days';
DELETE FROM appels_ia WHERE le < now() - interval '180 days';
DELETE FROM condenses WHERE cree_le < now() - interval '90 days';
DELETE FROM securite WHERE le < now() - interval '180 days';
DELETE FROM invitations WHERE expire_le < now() - interval '30 days';
DELETE FROM erreurs_fois WHERE le < now() - interval '7 days';
DELETE FROM erreurs WHERE derniere < now() - interval '90 days';
-- Réponse interrompue par un redémarrage du site (elle prend 5 min au plus)
UPDATE messages SET statut = 'erreur', erreur = 'Réponse interrompue (redémarrage du site) : renvoie la question.'
 WHERE statut = 'en_attente' AND cree_le < now() - interval '10 minutes';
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
-- Contenu public d'un compte supprimé : privé (db.fermer_compte le fait à la suppression). Ici pour les comptes supprimés
-- avant cette règle : leur contenu restait visible alors que la page Comptes dit le contraire.
UPDATE documents SET public = false WHERE public AND compte_id IN (SELECT id FROM comptes WHERE supprime_le IS NOT NULL);
UPDATE notes SET public = false WHERE public AND compte_id IN (SELECT id FROM comptes WHERE supprime_le IS NOT NULL);
UPDATE revisions SET public = false WHERE public AND compte_id IN (SELECT id FROM comptes WHERE supprime_le IS NOT NULL);
UPDATE campagnes SET public = false WHERE public AND compte_id IN (SELECT id FROM comptes WHERE supprime_le IS NOT NULL);
DELETE FROM matieres_publiques WHERE compte_id IN (SELECT id FROM comptes WHERE supprime_le IS NOT NULL);
-- Le registre des migrations n'est qu'au propriétaire de la base (le GRANT « ON ALL TABLES » du socle l'attrape)
REVOKE ALL ON schema_migrations FROM claunote_compte;
