# Ouvrir Claunote depuis Internet avec Cloudflare Tunnel

Ce guide sert à **ouvrir ton Claunote hors de chez toi** (4G, wifi d'ailleurs) **sur tes appareils seulement**,
sans ouvrir de port sur ta box et sans VPN sur le téléphone. C'est **facultatif** : sans tunnel, Claunote marche
comme avant sur ton réseau local ou ton VPN.

Durée : **20 à 30 minutes** la première fois. Coût : **gratuit** (plan Free de Cloudflare), plus un nom de domaine
si tu n'en as pas (environ 10 € par an).

---

## 1. Comment ça marche

```
   Ton iPhone / ton PC, n'importe où
                │  https://claunote.ton-domaine.fr
                ▼
   ┌──────────────────────── Cloudflare ────────────────────────┐
   │  certificat HTTPS, règle pare-feu « France seulement »     │
   └────────────────────────────┬───────────────────────────────┘
                                │  le tunnel : une connexion SORTANTE
                                │  ouverte par ta machine vers Cloudflare
   ┌────────────── ta machine (docker compose) ─────────────────┐
   │  cloudflared ──► web:8000 (le site Claunote)               │
   │                     │                                      │
   │        ① appareil approuvé ?  non ─► page « Code d'appareil »│
   │        ② connecté ?           non ─► mot de passe / Face ID │
   │                     ▼                                      │
   │                  Claunote                                  │
   └────────────────────────────────────────────────────────────┘

   Réseau local / VPN : http://<ip>:8000 ou https://<CLAUNOTE_HOTE>
   ─► rien ne change, pas de code d'appareil.
```

**Les trois idées à retenir :**

1. **Aucun port ouvert.** C'est le conteneur `cloudflared` qui appelle Cloudflare, jamais l'inverse.
   Ta box et ta machine restent fermées à Internet.
2. **Deux verrous l'un après l'autre.** Un appareil inconnu ne voit **que la page du code**, même s'il connaît
   le mot de passe. Un appareil approuvé doit **encore se connecter** (mot de passe ou Face ID).
3. **Un accès par appareil.** Chaque appareil reçoit son propre accès, que tu **retires en un clic** s'il est
   perdu ou volé.

### Ce qui se passe à la première visite d'un nouvel appareil

```
 Nouvel appareil            Claunote                     Appareil déjà approuvé
       │  ouvre le site        │                        (ou réseau local / VPN)
       │──────────────────────►│                                 │
       │ ◄── « Code d'appareil »│                                 │
       │                       │ ◄── Réglages → Compte →          │
       │                       │     « Ajouter un appareil »      │
       │                       │──── code K7QM-3XPA (15 min) ────►│
       │── tape K7QM-3XPA ────►│                                 │
       │ ◄── cookie d'appareil (400 jours), puis page de connexion│
```

- Le code fait **8 caractères**, vaut **15 minutes** et ne sert **qu'une fois**. Après 20 essais faux, il est
  annulé. Après 5 essais faux depuis la même adresse, cette adresse attend 5 minutes.
- Le cookie d'appareil contient un secret aléatoire. **Le serveur n'en garde que l'empreinte** : même quelqu'un
  qui lirait la base ne pourrait pas refaire le cookie.
- **Les notifications ne passent pas par le tunnel.** C'est le serveur qui les envoie directement à Apple ou
  Google. Elles marchent avec ou sans tunnel.

### Pourquoi un code d'appareil, et pas une option de Cloudflare

| Méthode | Appli iPhone (écran d'accueil) + notifications | Verdict |
|---|---|---|
| **Code d'appareil dans Claunote** | **oui** | **choisi** : gratuit, un accès par appareil, retirable |
| Certificat client (mTLS) de Cloudflare | peu fiable : l'appli d'écran d'accueil ne présente pas toujours le certificat | possible en plus pour un PC |
| WARP + posture d'appareil | l'iPhone n'accepte **qu'un VPN à la fois** : WARP couperait ton VPN | non |
| Cloudflare Access (code par e-mail) | la connexion sort de l'appli, et elle n'est pas liée à un appareil | facultatif, en plus |

---

## 2. Ce qu'il te faut

- [ ] Claunote installé et qui marche en local (voir [infra/SETUP.md](../infra/SETUP.md)).
- [ ] Un **compte Cloudflare** (gratuit) : [dash.cloudflare.com/sign-up](https://dash.cloudflare.com/sign-up).
- [ ] Un **nom de domaine géré par Cloudflare**. Soit un domaine que tu as déjà, soit un domaine acheté chez
      Cloudflare Registrar. Les adresses gratuites `trycloudflare.com` ne conviennent pas : elles changent à
      chaque démarrage et ne se restreignent pas.

Dans la suite, remplace **`ton-domaine.fr`** par ton domaine et **`claunote`** par le sous-domaine de ton choix.

---

## 3. Procédure pas à pas

Les noms de menus de Cloudflare changent parfois ; le principe reste le même.

### Étape 1. Mettre ton domaine sur Cloudflare *(dashboard Cloudflare)*

1. [dash.cloudflare.com](https://dash.cloudflare.com) → **Ajouter un domaine** → tape ton domaine → plan **Free**.
2. Cloudflare affiche **deux serveurs de noms**. Chez ton registraire (OVH, Gandi, Infomaniak…), remplace les
   serveurs de noms du domaine par ces deux-là.
3. Attends que le domaine passe à l'état **Actif** (de quelques minutes à quelques heures).

> Domaine acheté chez Cloudflare : cette étape est déjà faite.

### Étape 2. Créer le tunnel *(dashboard Zero Trust)*

1. [one.dash.cloudflare.com](https://one.dash.cloudflare.com) (Zero Trust). À la première visite, choisis un nom
   d'équipe et le plan **Free** (une carte bancaire peut être demandée, rien n'est facturé).
2. **Réseaux → Tunnels** → **Créer un tunnel** → type **Cloudflared** → nom `claunote` → **Enregistrer**.
3. Cloudflare affiche une commande d'installation. **Ne l'exécute pas** : Docker s'en charge.
   **Copie seulement le jeton**, la longue suite qui commence par `eyJ…` après `--token`.

### Étape 3. Démarrer le tunnel *(sur ta machine)*

Dans le fichier `.env` de Claunote, ajoute :

```
COMPOSE_PROFILES=tunnel
CLOUDFLARE_TUNNEL_TOKEN=eyJ…ton-jeton…
```

Puis :

```bash
git pull && docker compose up -d --build
docker compose logs cloudflared | tail   # doit afficher « Registered tunnel connection »
```

Dans le dashboard, le tunnel passe à **Sain (Healthy)**.

> 🔒 Le jeton donne le contrôle du tunnel : **ne le publie jamais** (il reste dans `.env`, qui n'est pas versionné).

### Étape 4. Donner une adresse au site *(dashboard Zero Trust)*

Dans le tunnel → onglet **Nom d'hôte public** (ou *Published application routes*) → **Ajouter** :

| Champ | Valeur |
|---|---|
| Sous-domaine | `claunote` |
| Domaine | `ton-domaine.fr` |
| Type | **`HTTP`** |
| URL | **`web:8000`** |

⚠️ **Bien `HTTP` et `web:8000`**, pas `https` ni `caddy` : Cloudflare fait déjà le HTTPS, et `web` est le nom du
service du site dans `docker-compose.yml`.

Vérifie : `https://claunote.ton-domaine.fr` doit afficher la page **« Code d'appareil »**. Si tu vois directement
la page de connexion ou le site, arrête-toi et relis l'étape 4.

### Étape 5. Pare-feu « France seulement » *(recommandé, dashboard Cloudflare)*

1. Ton domaine → **Sécurité → Règles WAF → Règles personnalisées** → **Créer une règle**.
2. Nom : `Claunote France seulement`. **Modifier l'expression** :
   ```
   (http.host eq "claunote.ton-domaine.fr" and ip.src.country ne "FR")
   ```
3. Action : **Bloquer** → **Déployer**.
4. Dans **SSL/TLS → Certificats Edge**, active **Toujours utiliser HTTPS**.

> Tu pars à l'étranger ? Désactive la règle le temps du séjour (ou remplace `"FR"` par ton pays).

### Étape 6. Approuver ton premier appareil

1. **Crée un code**, au choix :
   - depuis le réseau local ou ton VPN : `http://<ip-de-la-machine>:8000/compte` → **Ajouter un appareil** ;
   - ou sur la machine :
     ```bash
     docker compose exec web python -m claunote.appareils
     ```
2. Sur l'appareil, ouvre `https://claunote.ton-domaine.fr`, tape le code et le nom de l'appareil.
3. Connecte-toi avec ton identifiant et ton mot de passe Claunote.

### Étape 7. Installer l'appli sur l'iPhone

1. Dans Safari, une fois connecté : **Partager → Sur l'écran d'accueil**.
2. Ouvre l'appli. **Si elle redemande un code**, c'est normal : l'iPhone sépare l'appli de Safari. Crée un nouveau
   code et tape-le **dans l'appli**.
3. Dans l'appli : **Plus → Réglages → Notifications → Activer**, puis **Compte → Ajouter cet appareil** pour Face ID.

> **Une seule appli suffit** : celle installée depuis l'adresse Cloudflare marche aussi à la maison. Une appli
> installée depuis l'adresse du réseau local ou du VPN est une **autre appli** pour l'iPhone, avec ses propres
> notifications et son propre Face ID.

### Étape 8. Les appareils suivants, et ceux des autres comptes

Chaque appareil est **relié à un compte** (les invités n'ont pas le VPN) :

```
 Toi (admin)  Réglages → Comptes → Inviter (nom de son appareil : « iPhone de Camille »)
      │
      ▼  lien d'invitation (15 min, une fois)
 Camille, par Internet ──► crée son compte ──► CET appareil est approuvé, relié à @camille
      │
      ▼  plus tard : Réglages → Compte → Mes appareils par Internet → Ajouter un appareil
 code de 8 caractères (15 min, une fois) ──► tapé sur le nouvel appareil ──► relié à @camille
```

- **Toi** : même chose pour tes appareils (**Réglages → Compte → Mes appareils par Internet → Ajouter un appareil**).
- **Réglages → Comptes** : sous chaque compte, ses **appareils par Internet** (nom, ajout, dernière visite),
  **Retirer**, et **Code pour un nouvel appareil** (téléphone changé, appli iPhone installée après coup).
- **Appareil par défaut** (lien d'invitation, code donné par toi, ou appareil que tu as **déplacé** vers ce compte
  avec **Déplacer vers…**) : l'invité **ne peut pas le retirer**. Il gère lui-même **un seul** appareil en plus
  (son *emplacement libre*) : il le retire pour en mettre un autre. Toi (admin) : sans limite.
- Chaque nouvel appareil t'envoie une **alerte** avec le compte concerné.
- Compte désactivé, expiré ou supprimé : **ses appareils ne passent plus**.
- L'appli ajoutée à l'écran d'accueil de l'iPhone est un **appareil à part** de Safari : il lui faut son code.

### Étape 9. Durcir Cloudflare *(dashboard Cloudflare, 10 minutes)*

Le site se défend déjà seul (appareil approuvé, blocages, pays, alertes : voir **Réglages → Sécurité**).
Ces réglages arrêtent les attaques **avant** qu'elles n'arrivent chez toi :

| # | Où | Réglage |
|---|---|---|
| 1 | **Sécurité → Bots** | **Bot Fight Mode : activé** (robots connus bloqués ; si l'appli iPhone se met à afficher des erreurs, désactive-le) |
| 2 | **Sécurité → Règles WAF → Règles de limitation de débit** | **Modifier l'expression**, colle : `(http.request.uri.path in {"/connexion" "/connexion/code" "/cles/connexion" "/cles/connexion/options" "/appareil" "/invitation" "/verrou" "/verrou/code" "/verrou/cle" "/verrou/cle/options" "/compte" "/compte/export" "/compte/double-auth/confirmer" "/raccourci/jour" "/raccourci/note"})` → caractéristique **IP** → **10 requêtes / 10 s** → **Bloquer** 10 s. Offre gratuite : **1 seule règle**, seuls les champs **Chemin URI** et « Bot vérifié » (pas de méthode ni de nom d'hôte), période et durée fixées à 10 s, pas de `matches`. **Ne mets pas** `/raccourci/envoi` (le raccourci envoie une requête par page scannée) ni de préfixe large comme `/compte` en « commence par » (il prendrait `/comptes/…`). Le site bloque ensuite plus longtemps lui-même. |
| 3 | **Sécurité → Règles WAF → Règles gérées** | **Cloudflare Free Managed Ruleset : activé** |
| 4 | **Sécurité → Paramètres** | **Niveau de sécurité : Moyen** (ou Élevé), **Browser Integrity Check : activé** |
| 5 | **SSL/TLS → Certificats Edge** | **Toujours utiliser HTTPS**, **TLS minimum 1.2**, **TLS 1.3 activé** |
| 6 | **SSL/TLS → Certificats Edge** | **HSTS : activé** (max-age 6 mois, sans « preload ») |
| 7 | **Notifications** (compte Cloudflare) | crée une alerte **« Security Events Alert »** (e-mail quand le pare-feu bloque en masse ; offres payantes seulement, sinon les alertes du site suffisent) |
| 8 | **Mon profil → Authentification** | **2FA activée sur ton compte Cloudflare** : c'est la clé de tout le reste |
| 9 | **Zero Trust → Réseaux → Tunnels** | ne partage jamais le jeton du tunnel ; s'il fuit : **Actualiser le jeton**, puis mets le nouveau dans `.env` |

### Étape 10. Captcha Turnstile *(facultatif, gratuit, 5 minutes)*

Une vérification « je ne suis pas un robot » (le plus souvent **invisible**) sur la **connexion**, le **code
d'appareil** et l'**invitation**, **par Internet seulement** : par le VPN, rien ne change.

1. [dash.cloudflare.com](https://dash.cloudflare.com) → **Turnstile** → **Ajouter un widget**.
2. Nom : `Claunote`. **Nom d'hôte** : **exactement celui du tunnel**, par exemple **`claunote.ton-domaine.fr`**
   (pas l'adresse du VPN, pas une IP). Mode : **Géré**. « Pré-autorisation » : **non**.
3. Copie la **clé du site** et la **clé secrète** dans **Réglages → Configuration du site → Accès par Internet**, puis
   **Tester la clé secrète** et **Enregistrer**. La clé secrète est chiffrée comme les autres jetons.
4. Pour l'éteindre : vide la clé du site.

> Si tu es bloqué par Internet (Cloudflare refuse le captcha), passe par le **VPN** : il n'y a jamais de captcha.

### Étape 11. Supervision Cloudflare *(facultatif, gratuit, 5 minutes)*

Claunote lit **toutes les 15 min** ce que Cloudflare a arrêté **avant ta VM** (règle « France seulement », limite de
débit sur `/connexion`, robots, niveau de sécurité), et l'affiche dans **Réglages → Sécurité → Cloudflare** : règles,
pays, pages visées, trafic, captchas Turnstile. **Notification push** si les blocages des 15 dernières minutes
**venus des pays acceptés** (`CLAUNOTE_PAYS`, `FR` par défaut) dépassent **5 fois l'habitude (au moins 60)**, une seule
fois par vague. Quelques petites requêtes HTTP par relève, pas d'IA.

| D'où vient le pic | Notification | Journal de la page Sécurité |
|---|---|---|
| Un pays accepté | **oui** | « Pic d'attaques arrêté par Cloudflare » |
| D'autres pays seulement | non | « Vague d'attaques d'autres pays » |
| Pays non donnés par Cloudflare | non | « Vague d'attaques d'autres pays », avec la raison |
| `CLAUNOTE_PAYS=*` (tous acceptés) | **oui**, quel que soit le pays | « Pic d'attaques arrêté par Cloudflare » |

1. [dash.cloudflare.com](https://dash.cloudflare.com) → **Mon profil** (en haut à droite) → **Jetons API** →
   **Créer un jeton** → **Créer un jeton personnalisé** → **Commencer**.
2. Nom : `Claunote supervision`. **Autorisations** (toutes en **Lecture**, rien d'autre) :

   | Type | Autorisation | Accès |
   |---|---|---|
   | **Zone** | **Analytics** | **Lecture** |
   | **Compte** | **Account Analytics** | **Lecture** *(facultatif : seulement pour les chiffres Turnstile)* |

3. **Ressources de zone** : *Inclure → Zone spécifique → ton domaine*. **Ressources de compte** (si tu as ajouté la
   2e ligne) : *Inclure → ton compte*. Filtrage IP et durée : facultatifs.
4. **Continuer vers le résumé** → **Créer le jeton** → copie-le (il n'est affiché **qu'une fois**).
5. Ton domaine → **Vue d'ensemble** → colonne de droite, section **API** : copie l'**ID de zone** (et l'**ID de
   compte** pour Turnstile).
6. **Réglages → Configuration du site → Accès par Internet** → colle le jeton et les identifiants → **Tester la supervision**
   → **Enregistrer**. Le jeton est chiffré comme les autres.

> Offre gratuite : certains jeux de données de l'API sont fermés (« does not have access to the path »). Ce n'est
> **pas** un problème de jeton : Claunote lit chaque jeu à part, se rabat sur les événements un par un
> (échantillon) si les totaux sont fermés, et affiche « pas disponible avec ton offre » pour le reste.
> Filtre d'adresses IP sur le jeton : mets l'**adresse publique de la VM** (c'est elle qui appelle Cloudflare).

> Le jeton ne peut **rien modifier** chez Cloudflare. S'il fuit : **Jetons API → Rouler** (ou supprimer), puis colle
> le nouveau. Offre gratuite : événements gardés 31 jours ; Claunote n'affiche que les dernières 24 h.

### Étape 12. Page de maintenance *(facultatif, gratuit, 10 minutes)*

Sans elle, une mise à jour ou un tunnel coupé affiche **« Error 1033 — Cloudflare Tunnel error »**. Avec elle :
**« Claunote revient dans un instant »**, aux couleurs de Claunote, qui se recharge toute seule. Il suffit d'un
**Worker Cloudflare** à coller une fois : pas à pas dans **[page-de-maintenance.md](page-de-maintenance.md)**.

> ❗ **Pas de « Cloudflare Access » ni de WARP** devant le site : l'appli iPhone ne s'en sort pas (voir plus haut).

---

## 4. Au quotidien

| Je veux… | Je fais… |
|---|---|
| Voir mes appareils | **Réglages → Compte → Mes appareils par Internet** (nom, date d'ajout, dernière visite) |
| Voir les appareils de chacun | **Réglages → Comptes** : sous chaque compte, ses appareils, **Retirer**, **Code pour un nouvel appareil** |
| Couper un appareil perdu ou volé | **Retirer** sur cette page (effet immédiat), puis change le mot de passe sur la page Compte |
| Voir qui a essayé d'entrer | **Réglages → Sécurité** : journal, alertes, adresses bannies |
| Tout couper d'un coup (téléphone volé…) | **Réglages → Sécurité → Déconnecter partout** (+ case « retirer les appareils ») |
| Couper tout l'accès par Internet | **Réglages → Configuration du site → Accès par Internet** : décoche « Tunnel allumé ». Si `COMPOSE_PROFILES=tunnel` est dans `.env`, mets d'abord cette ligne en commentaire, lance `docker compose --profile tunnel stop cloudflared`, puis décoche aussi la case (sinon la mise à jour suivante peut le rallumer) |
| Le supprimer pour de bon | supprime aussi le tunnel dans le dashboard Zero Trust |

`CLAUNOTE_TUNNEL_APPAREILS=0` dans `.env` retire le contrôle des appareils. **Ne le fais que** si Cloudflare Access
protège déjà l'adresse.

---

## 5. Dépannage

| Symptôme | Cause probable | Solution |
|---|---|---|
| Erreur Cloudflare **1033** | `cloudflared` arrêté ou jeton faux | `docker compose logs -f cloudflared` ; recopie le jeton. Pour afficher la page de maintenance à la place : étape 12 |
| « Claunote revient dans un instant » qui dure | page de maintenance : le site ou le tunnel ne répond pas | `docker compose ps` puis `docker compose logs --tail=80 web cloudflared` |
| Erreur **502** | mauvaise adresse de service | dans le tunnel : `HTTP` + `web:8000` |
| Erreur **1020** (accès refusé) | règle « France seulement » | désactive-la à l'étranger |
| Le code est redemandé à chaque ouverture | cookies bloqués (navigation privée) ou appareil retiré | navigation normale ; nouveau code |
| « Trop d'essais » | 5 codes faux en 5 min depuis la même adresse | attends 5 minutes |
| « accès refusé (adresse bloquée) » | 20 échecs en 24 h ou 100 requêtes en 10 min sans appareil approuvé | par le VPN : **Réglages → Sécurité → Lever les blocages** |
| « accès refusé (pays non autorisé) » | pays hors de `CLAUNOTE_PAYS` | à l'étranger : `CLAUNOTE_PAYS=FR,XX` dans `.env`, puis `docker compose up -d web` |
| Alerte « faux en-têtes Cloudflare » | cloudflared lancé hors de ce docker-compose | `CLAUNOTE_CLOUDFLARED=<son adresse>` dans `.env` ; sinon, une machine du réseau triche |
| « Vérification anti-robot… » refusée | nom d'hôte du widget Turnstile ≠ adresse du tunnel, ou clés inversées | Turnstile → ton widget → **Noms d'hôte** ; sinon vide la clé du site par le VPN |
| `cloudflared` ne démarre pas | `COMPOSE_PROFILES=tunnel` absent du `.env` | ajoute la ligne, puis `docker compose up -d` |

---

## 6. Questions fréquentes

**Est-ce que Cloudflare voit mes cours ?** Oui, techniquement : Cloudflare déchiffre le HTTPS pour l'acheminer,
comme tout service de ce type. Si tu ne le veux pas, reste sur ton réseau local ou ton VPN.

**Et si quelqu'un trouve l'adresse ?** Il ne voit que la page du code. Sans code valable (15 minutes, une seule
fois), il ne peut rien faire, et le mot de passe reste demandé derrière.

**Ça marche sans nom de domaine ?** Non, pas pour un accès durable : le tunnel nommé a besoin d'un domaine géré
par Cloudflare.

**Ça change quelque chose au réseau local ou au VPN ?** Non. Le contrôle des appareils ne s'applique qu'aux visites
qui passent par Cloudflare.
