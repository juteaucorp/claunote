# Migrations de la base

```
démarrage du site ou du worker
  └─ db.init()
       ├─ verrou (pg_advisory_xact_lock) : un seul des deux met la base à jour
       ├─ chaque 00NN_quoi.sql pas encore dans schema_migrations → appliqué dans une transaction, puis noté
       └─ entretien.sql (à chaque démarrage) : purges, réparations
```

## Ajouter un changement de schéma

1. Crée `00NN_ce_qui_change.sql` avec le numéro suivant (`0002_…`, `0003_…`). Les numéros se suivent sans trou.
2. **N'enlève jamais rien** : pas de `DROP TABLE`, `DROP COLUMN`, `RENAME`, ni de changement de type. La mise à jour
   peut revenir toute seule à la version d'avant si la nouvelle ne démarre pas (`infra/maj/action.sh`) : l'ancien code
   tourne alors sur la nouvelle base, qui doit lui convenir. Pour retirer une colonne : arrête de t'en servir dans une
   version, puis retire-la dans une migration d'une version suivante, avec le mot `contraction` dans son nom
   (`0012_contraction_ancienne_colonne.sql`) ; `tests/test_migrations.py` refuse sinon les mots qui enlèvent.
3. Une nouvelle table : pense à ses droits (`GRANT … TO claunote_compte` et sa règle de ligne, ou `REVOKE ALL … FROM
   claunote_compte` si elle n'est qu'à l'admin).
4. Ne modifie jamais une migration déjà publiée : elle ne serait pas rejouée sur les bases qui l'ont déjà.
   `0001_socle.sql` (tout le schéma d'avant décembre 2026) est figé par son empreinte dans les tests.

## Sauvegarde avant mise à jour

Quand une mise à jour apporte une nouvelle migration, le service `maj` fait d'abord une copie de la base
(`/maj/sauvegardes/avant-<version>.dump`, les 3 dernières gardées). Pour revenir à cette copie, sur la VM :

```
docker compose stop web worker
sudo cat "$(docker volume inspect -f '{{ .Mountpoint }}' claunote_maj)/sauvegardes/avant-XXXXXXX.dump" \
  | docker compose run --rm -T worker python -m claunote.restauration
docker compose up -d web worker
```

La base d'avant la restauration reste à côté (`<base>_avant_restauration`) ; comment l'effacer :
[docs/installation.md](../../../docs/installation.md). Jamais `pg_restore --clean` sur la vraie base : il n'efface pas
les tables ajoutées depuis la copie, et les données des deux versions se mélangent.

## Ce que protègent les règles de ligne (RLS)

Elles protègent d'une requête qui **oublie de filtrer** par compte. Elles ne protègent pas d'une **injection SQL** :
le site se connecte avec le propriétaire de la base puis prend le rôle `claunote_compte`, et du SQL injecté peut quitter
ce rôle (les commentaires de `0001_socle.sql`, figé, disent le contraire). Contre l'injection, la protection est
`tests/test_requetes_sures.py` : aucune requête fabriquée avec du texte.
