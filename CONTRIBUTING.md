# Contribuer à Claunote

Merci de ton intérêt ! *English speakers welcome: issues and PRs in English are fine.*

## Avant de commencer

- **Une faille de sécurité ?** Pas d'issue publique : passe par le [signalement privé](SECURITY.md).
- **Un bug ou une idée ?** Ouvre une [issue](https://github.com/juteaucorp/claunote/issues/new/choose) avec le modèle
  qui correspond.
- **Une PR ?** Pour un gros changement, ouvre d'abord une issue pour en discuter.

## Lancer le projet et les tests

Tout est dans **[docs/developpement.md](docs/developpement.md)**. En bref :

```bash
cd app
pip install -r requirements.txt -r requirements-dev.txt
pytest -n auto                         # tests du site et du worker (kDrive et Claude simulés)
pip-audit -r requirements.txt          # failles connues dans les dépendances
bandit -r claunote -ll -b bandit-base.json
cd ../pronote && npm ci && npm test    # service Pronote
```

## Règles du projet

- **Interface et textes en français**, tutoiement, phrases courtes.
- **Un test pour chaque correction ou fonction** ; la CI doit être verte avant fusion.
- **Pas de plafond** sur le nombre de documents, de supports ou de cours.
- **Le forfait Claude est fermé par défaut** : tout appel à l'IA passe par `comptes.pour(...)` ou
  `agent.forfait(True)` (voir `app/claunote/agent.py`).
- **Schéma de la base** : un nouveau fichier `app/claunote/migrations/00NN_quoi.sql`, qui n'enlève rien (voir `app/claunote/migrations/README.md`).
- **Requêtes SQL** : gabarit écrit dans le code + `psycopg.sql` (`db._q`), jamais de f-string ni de concaténation.
- **Données par compte** : passe par les fonctions de `db.py`, qui appliquent la sécurité au niveau des lignes
  (RLS). Jamais de donnée dans un attribut `on…=` d'un gabarit (XSS) : utilise `data-…`.
- **Réseau** : toute adresse donnée par un utilisateur passe par `claunote/reseau.py` (jamais le réseau local).
- Pas de secret dans le dépôt (`.env` est ignoré).

## Licence

Claunote est sous une [licence d'usage personnel et non commercial](LICENSE) (les entreprises ont besoin d'une
licence commerciale). En contribuant, tu garantis avoir le droit de proposer ton code et tu acceptes que
l'auteur puisse le publier sous cette licence comme sous une licence commerciale (article 5 de la licence).
