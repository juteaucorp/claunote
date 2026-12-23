-- Le contenu public d'un compte désactivé ou dont l'accès a expiré (plus « utilisable ») disparaît des
-- « Partagés » : un compte coupé ne continue pas d'exposer ses cours, notes, fiches et campagnes aux autres.
-- « Supprimer » un compte le repasse déjà en privé (db.fermer_compte, UPDATE public = false) ; mais la
-- désactivation simple et la fin d'accès (pages/administration : « Sécurité du compte », date de fin) ne
-- touchaient pas au partage, et un compte seulement désactivé restait lisible. Cette règle couvre les deux cas
-- sans rien effacer : réactiver le compte rend de nouveau visible ce qu'il partageait. « Tout voir » de l'admin
-- passe par par_compte, pas par cette politique : il voit toujours tout.
CREATE OR REPLACE FUNCTION claunote_compte_actif(proprio INT) RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = public AS
$$ SELECT EXISTS (SELECT 1 FROM comptes WHERE id = proprio AND actif
                  AND (expire_le IS NULL OR expire_le > now())) $$;

DROP POLICY IF EXISTS partage ON documents;
CREATE POLICY partage ON documents FOR SELECT
    USING (claunote_partages() AND statut = 'classe' AND claunote_compte_actif(compte_id)
           AND claunote_document_public(compte_id, public, niveau, matiere));
DROP POLICY IF EXISTS partage ON passages;
CREATE POLICY partage ON passages FOR SELECT
    USING (claunote_partages() AND claunote_compte_actif(compte_id) AND claunote_cours_lisible(document_id));
DROP POLICY IF EXISTS partage ON revisions;
CREATE POLICY partage ON revisions FOR SELECT
    USING (claunote_partages() AND statut = 'pret' AND claunote_compte_actif(compte_id)
           AND (public OR claunote_campagne_publique(campagne_id)));
DROP POLICY IF EXISTS partage ON campagnes;
CREATE POLICY partage ON campagnes FOR SELECT
    USING (claunote_partages() AND public AND claunote_compte_actif(compte_id));
DROP POLICY IF EXISTS partage ON cartes;
CREATE POLICY partage ON cartes FOR SELECT
    USING (claunote_partages() AND claunote_compte_actif(compte_id) AND claunote_revision_publique(revision_id));
DROP POLICY IF EXISTS partage ON notes;
CREATE POLICY partage ON notes FOR SELECT
    USING (claunote_partages() AND public AND archive_le IS NULL AND claunote_compte_actif(compte_id));
