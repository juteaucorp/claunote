-- Tout ce qui doit être identique avant et après la conversion, une ligne par fait, triées. Lancé sur la copie en
-- PostgreSQL 16 puis sur la base neuve en 19 (convertir.sh) : la moindre différence arrête tout.
-- Laissé de côté parce que ça change d'une version à l'autre sans rien perdre : versions des extensions et ce qu'elles
-- contiennent, contraintes NOT NULL (rangées avec les autres depuis la 18), colonnes calculées (refaites par la base).
\set QUIET on
\pset format unaligned
\pset tuples_only on
SET timezone = 'UTC'; SET datestyle = 'ISO'; SET intervalstyle = 'postgres'; SET bytea_output = 'hex';
SET extra_float_digits = 1; SET search_path = pg_catalog; SET row_security = off; SET jit = off;
SET max_parallel_workers_per_gather = 0;
CREATE TEMP TABLE faits (fait text);
CREATE TEMP VIEW a_nous AS
    SELECT c.*, n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
      AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e');
-- Tables : nombre de lignes et empreinte de leur contenu (md5 de chaque ligne, réunis dans n'importe quel ordre)
SELECT format('INSERT INTO faits SELECT %L || count(*) || '' lignes, empreinte '' || '
              'coalesce(sum((''x'' || left(md5(ROW(%s)::text), 15))::bit(60)::bigint::numeric), 0) FROM ONLY %I.%I',
              format('table %I.%I : ', t.nspname, t.relname),
              (SELECT coalesce(string_agg(quote_ident(a.attname), ', ' ORDER BY a.attname), 'NULL') FROM pg_attribute a
               WHERE a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = ''),
              t.nspname, t.relname)
FROM a_nous t WHERE t.relkind = 'r' ORDER BY t.nspname, t.relname
\gexec
INSERT INTO faits
SELECT format('colonne %I.%I.%I : %s%s%s', t.nspname, t.relname, a.attname, format_type(a.atttypid, a.atttypmod),
              CASE WHEN a.attnotnull THEN ' obligatoire' END, CASE WHEN a.atthasdef THEN ' avec défaut' END)
FROM a_nous t JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped WHERE t.relkind IN ('r', 'p', 'v', 'm')
UNION ALL SELECT format('séquence %I.%I : %s', schemaname, sequencename, coalesce(last_value::text, 'jamais servie')) FROM pg_sequences
UNION ALL SELECT format('vue %I.%I', nspname, relname) FROM a_nous WHERE relkind IN ('v', 'm')
UNION ALL SELECT format('index %I.%I sur %s, valide : %s', c.nspname, c.relname, i.indrelid::regclass, i.indisvalid)
          FROM a_nous c JOIN pg_index i ON i.indexrelid = c.oid
UNION ALL SELECT format('contrainte %s sur %s, type %s, vérifiée : %s', k.conname, k.conrelid::regclass, k.contype, k.convalidated)
          FROM pg_constraint k JOIN a_nous t ON t.oid = k.conrelid WHERE k.contype <> 'n'
UNION ALL SELECT format('déclencheur %s sur %s, actif : %s', g.tgname, g.tgrelid::regclass, g.tgenabled)
          FROM pg_trigger g JOIN a_nous t ON t.oid = g.tgrelid WHERE NOT g.tgisinternal
UNION ALL SELECT format('extension %s', extname) FROM pg_extension
UNION ALL SELECT format('fonction %s, sous son propriétaire : %s, réglages : %s, droits : %s', p.oid::regprocedure, p.prosecdef,
                        coalesce(p.proconfig::text, '-'), coalesce(p.proacl::text, '-'))
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
          WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
            AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
-- Séparation des comptes : règles de ligne et droits du rôle claunote_compte
UNION ALL SELECT format('règles de ligne sur %I.%I : %s, même pour le propriétaire : %s', nspname, relname, relrowsecurity, relforcerowsecurity)
          FROM a_nous WHERE relkind = 'r'
UNION ALL SELECT format('règle %s sur %I.%I : %s, %s, %s, lecture : %s, écriture : %s', policyname, schemaname, tablename, permissive, roles, cmd,
                        qual IS NOT NULL, with_check IS NOT NULL) FROM pg_policies
UNION ALL SELECT format('droit %s sur %I.%I pour %s', d.privilege_type, t.nspname, t.relname, coalesce(r.rolname, 'tous'))
          FROM a_nous t CROSS JOIN LATERAL aclexplode(t.relacl) d LEFT JOIN pg_roles r ON r.oid = d.grantee WHERE d.grantee <> t.relowner
UNION ALL SELECT format('droit %s sur %I.%I.%I pour %s', d.privilege_type, t.nspname, t.relname, a.attname, coalesce(r.rolname, 'tous'))
          FROM a_nous t JOIN pg_attribute a ON a.attrelid = t.oid CROSS JOIN LATERAL aclexplode(a.attacl) d
          LEFT JOIN pg_roles r ON r.oid = d.grantee WHERE d.grantee <> t.relowner
UNION ALL SELECT format('droit %s sur le schéma %I pour %s', d.privilege_type, n.nspname, coalesce(r.rolname, 'tous'))
          FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) d LEFT JOIN pg_roles r ON r.oid = d.grantee
          WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema' AND d.grantee <> n.nspowner
UNION ALL SELECT format('rôle %s : admin %s, hérite %s, se connecte %s, passe les règles de ligne %s', rolname, rolsuper, rolinherit, rolcanlogin,
                        rolbypassrls) FROM pg_roles WHERE rolname NOT LIKE 'pg\_%'
UNION ALL SELECT format('rôle %s donné à %s', pg_get_userbyid(roleid), pg_get_userbyid(member)) FROM pg_auth_members
          WHERE pg_get_userbyid(roleid) NOT LIKE 'pg\_%'
UNION ALL SELECT format('gros objets : %s', count(*)) FROM pg_largeobject_metadata;
SELECT fait FROM faits ORDER BY fait COLLATE "C";
