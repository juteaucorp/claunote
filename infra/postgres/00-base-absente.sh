# Premier démarrage de PostgreSQL 19 (lu une seule fois par l'image officielle, avant d'accepter des connexions) :
# retire la base vide que l'image vient de créer. C'est le service « conversion » qui la met en place, d'un coup, une
# fois remplie et vérifiée. D'ici là, le site ne trouve AUCUNE base : il ne peut pas démarrer sur une base vide.
dropdb --username "$POSTGRES_USER" --maintenance-db postgres "$POSTGRES_DB"
