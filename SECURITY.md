# Sécurité

Tu as trouvé une faille dans Claunote ? **N'ouvre pas d'issue publique.**
Signale-la en privé par l'onglet **Security → Report a vulnerability** de ce dépôt
(GitHub « Private vulnerability reporting »). Merci !

Rappels pour ceux qui l'installent :

- change le mot de passe par défaut (`admin` / `claunote`) dès la première connexion (Réglages → Compte) ;
- n'expose jamais le port 8000 directement sur Internet : VPN, ou Cloudflare Tunnel avec appareils approuvés
  (voir `docs/cloudflare-tunnel.md`) ;
- ne commite jamais ton `.env` (il est dans `.gitignore`).

Ce que Claunote fait de son côté (pour ceux qui relisent le code) :

- `claude -p` ne lit que **son dossier de travail** (`Read(./**)`), sans les secrets de `.env`, sans écrire ni
  exécuter (voir `app/claunote/agent.py`) : un document piégé ne peut pas lui faire lire les fichiers d'un autre compte ;
- flux RSS, lien iCal, pages « Lire ici » et vignettes : **jamais le réseau local**, adresse vérifiée au moment de
  la connexion, redirections comprises (`app/claunote/reseau.py`, contre le « DNS rebinding ») ;
- pages ouvertes sans connexion : formulaires de 1 Mo au plus.
- conteneurs durcis selon l'ANSSI : site, worker et lecture sans root, aucun privilège système, réseaux séparés
  (la base n'a pas Internet), voir `docs/securite-conteneurs.md`.
