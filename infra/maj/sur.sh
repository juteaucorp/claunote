# Écriture dans le volume /maj sans jamais suivre un lien symbolique.
# Le site écrit aussi dans ce volume (ses demandes) : s'il était piraté, il pourrait y poser un lien
# « etat.json.tmp → script du dépôt » pour que ce service (root, avec le socket Docker) écrase un script qu'il
# exécute ensuite. Ici, le contenu va dans un fichier créé à neuf (mktemp, jamais un lien existant), puis prend
# la place de la cible par un renommage, qui remplace un lien au lieu de l'ouvrir.
# Cela ne tient que parce que /maj est à root et « collant » (infra/permissions.sh) : sinon, le site pourrait échanger le
# dossier provisoire lui-même contre un lien, entre sa création et l'écriture.
sur() {  # commande | sur /maj/fichier
  _d=$(mktemp -d /maj/.ecriture.XXXXXX) || return 1
  if cat > "$_d/f"; then
    if [ -L "$1" ] || [ -d "$1" ]; then rm -rf "$1"; fi   # un lien est retiré lui-même, jamais sa cible
    # -T : un lien vers un dossier, reposé par le site entre ces deux lignes, est remplacé ; sans -T, mv rangerait le
    # fichier DANS ce dossier. Essayé d'abord : un mv trop ancien pour -T garde l'écriture simple.
    : > "$_d/a"
    if mv -fT "$_d/a" "$_d/b" 2>/dev/null; then mv -fT "$_d/f" "$1"; else mv -f "$_d/f" "$1"; fi
  fi
  rm -rf "$_d"
}
