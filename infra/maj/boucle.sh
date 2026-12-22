#!/bin/sh
# Attend les demandes du site, déposées dans le volume partagé /maj (un fichier « demande »).
# Seules les actions de la liste sont exécutées : le site ne peut pas lancer d'autre commande.
# Le script des actions est relu dans le dépôt à chaque fois : il suit les mises à jour du code.
cd "$DEPOT" || { echo "dépôt introuvable : $DEPOT"; exit 1; }
derniere=0
sante=0
# Le site écrit aussi dans /maj : jamais de « > /maj/fichier » qui suivrait un lien posé là (voir infra/maj/sur.sh)
signer() {   # /maj/vu : fichier créé à neuf puis renommé (un lien est remplacé, jamais suivi)
  # lisible par le site (mktemp crée en 600 ; le site ne tourne plus en root)
  [ -L /maj/vu ] && rm -f /maj/vu   # lien vers un dossier : mv rangerait le fichier dedans, le site nous croirait arrêtés
  f=$(mktemp /maj/.vu.XXXXXX) && date -Iseconds > "$f" && chmod 644 "$f" && mv -f "$f" /maj/vu
}
lancer() {
  cp "$DEPOT/infra/maj/action.sh" /tmp/action.sh  # copie : git pull peut réécrire le fichier pendant l'action
  j=$(mktemp /maj/.journal.XXXXXX) || return
  chmod 644 "$j"               # lisible par le site, qui ne tourne plus en root
  exec 3> "$j"                 # ouvert avant le renommage : on écrit dans CE fichier, quoi qu'il arrive au nom
  [ -L /maj/journal.log ] && rm -f /maj/journal.log
  mv -f "$j" /maj/journal.log
  sh /tmp/action.sh "$1" >&3 2>&1
  exec 3>&-
}
while true; do
  signer
  if [ -f /maj/demande ]; then
    action=$(head -c 40 /maj/demande | tr -cd 'a-z_')
    rm -f /maj/demande
    case "$action" in
      verifier|mettre_a_jour|redemarrer|nettoyer) lancer "$action"; derniere=$(date +%s) ;;
      *) echo "action refusée : $action" ;;
    esac
  elif [ $(( $(date +%s) - derniere )) -ge 21600 ]; then
    lancer verifier; derniere=$(date +%s)   # toutes les 6 h : y a-t-il du nouveau sur GitHub ?
  fi
  # Chaque minute : état des conteneurs pour la page État → Santé (lecture seule, script relu dans le dépôt)
  if [ $(( $(date +%s) - sante )) -ge 60 ]; then
    sh "$DEPOT/infra/maj/conteneurs.sh" 2>/dev/null || true; sante=$(date +%s)
  fi
  sleep 3
done
