-- Temps réel (B8) : quand une création ou une analyse d'un compte change d'état, la base prévient le site
-- (NOTIFY claunote_maj, contenu = id du compte, « * » sans compte). Le site le pousse aux pages ouvertes de ce compte
-- (GET /evenements, temps_reel.py), qui se mettent à jour tout de suite au lieu d'attendre leur relecture de 20 s.
-- Seulement les changements d'état (statut, oral rendu ou noté, accord de l'admin) : pas une notification par frappe.
CREATE OR REPLACE FUNCTION claunote_signaler_maj() RETURNS trigger AS $$
BEGIN
    PERFORM pg_notify('claunote_maj', coalesce(NEW.compte_id::text, '*'));
    RETURN NULL;
END $$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER revisions_temps_reel_ajout AFTER INSERT ON revisions
    FOR EACH ROW EXECUTE FUNCTION claunote_signaler_maj();
CREATE OR REPLACE TRIGGER revisions_temps_reel AFTER UPDATE ON revisions FOR EACH ROW
    WHEN (OLD.statut IS DISTINCT FROM NEW.statut OR OLD.oral IS DISTINCT FROM NEW.oral
          OR OLD.validation IS DISTINCT FROM NEW.validation)
    EXECUTE FUNCTION claunote_signaler_maj();

CREATE OR REPLACE TRIGGER campagnes_temps_reel_ajout AFTER INSERT ON campagnes
    FOR EACH ROW EXECUTE FUNCTION claunote_signaler_maj();
CREATE OR REPLACE TRIGGER campagnes_temps_reel AFTER UPDATE ON campagnes FOR EACH ROW
    WHEN (OLD.statut IS DISTINCT FROM NEW.statut OR OLD.validation IS DISTINCT FROM NEW.validation)
    EXECUTE FUNCTION claunote_signaler_maj();

CREATE OR REPLACE TRIGGER formations_temps_reel AFTER INSERT OR UPDATE OF statut ON formations
    FOR EACH ROW EXECUTE FUNCTION claunote_signaler_maj();

CREATE OR REPLACE TRIGGER documents_temps_reel_ajout AFTER INSERT ON documents
    FOR EACH ROW EXECUTE FUNCTION claunote_signaler_maj();
CREATE OR REPLACE TRIGGER documents_temps_reel AFTER UPDATE ON documents FOR EACH ROW
    WHEN (OLD.statut IS DISTINCT FROM NEW.statut)
    EXECUTE FUNCTION claunote_signaler_maj();
