# Bibliothèques embarquées

Copiées telles quelles depuis npm, pour que le site marche sans CDN (VPN, hors ligne).

| Fichier | Paquet | Licence |
| --- | --- | --- |
| `katex/` (js, css, polices woff2, auto-render, mhchem) | `katex@0.19.1` | MIT |
| `d3.min.js` | `d3@7.9.2` | ISC |
| `markmap-view.js` | `markmap-view@0.18.13` (dist/browser) | MIT |
| `anime.min.js` | `animejs@5.1.0`, réduit (voir ci-dessous) | MIT |
| `idiomorph.min.js` | `idiomorph@0.8.0` (dist/idiomorph.min.js) : rafraîchissement invisible sans tout remplacer (base.html) | 0BSD |
| `floating-ui.min.js` | `@floating-ui/core@1.8.1` + `@floating-ui/dom@1.8.1` (umd.min, dans cet ordre) : menus ••• (static/menus.js) | MIT |
| `sortable.min.js` | `sortablejs@1.15.7` (Sortable.min.js) : onglets à glisser (apparence.html) | MIT |
| `overtype.min.js` | `overtype@2.9.0` (dist/overtype.min.js) : éditeur des notes (note.html) | MIT |
| `mathlive.min.js` | `mathlive@0.111.4` (mathlive.min.js, chargé au premier ∑) ; polices = celles de `katex/fonts`, sans sons | MIT |
| `idb-keyval.min.js` | `idb-keyval@6.3.0` (dist/umd.js) : réponses hors ligne aussi dans IndexedDB (hors_ligne.js) | Apache-2.0 |
| `photoswipe/` | `photoswipe@5.4.4` (dist/photoswipe.esm.min.js + photoswipe.css) : zoom au doigt sur les scans et images (static/zoom.js, chargé au premier appui) | MIT |
| `pdfjs/` | `pdfjs-dist@6.5.438` (build/pdf.min.mjs + pdf.worker.min.mjs) : lire les PDF de cours dans l'appli (static/lecteur_pdf.js, chargé au clic) | Apache-2.0 |
| `driver.min.js`, `driver.css` | `driver.js@1.14.0` (dist/driver.js.iife.js + driver.css) : visite guidée des invités (static/visite.js) | MIT |

À côté, dans `static/` : `htmx.min.js` (`htmx.org@2.0.11`, 0BSD) et `jsQR.js` (`jsqr@1.4.0`, Apache-2.0), eux aussi tels quels.

## Anime.js réduit

Le paquet complet pèse 118 Ko ; Claunote n'en garde que ce qu'il utilise (65 Ko, 26 Ko compressé).
Pour le refaire (ou ajouter une fonction, puis l'utiliser dans `static/animations.js`) :

```bash
mkdir /tmp/anime && cd /tmp/anime && npm i animejs@5.1.0 esbuild
cat > entree.js <<'FIN'
export { animate } from 'animejs/animation';
export { createTimeline } from 'animejs/timeline';
export { stagger, set, random, remove } from 'animejs/utils';
export { spring } from 'animejs/easings/spring';
export { splitText, scrambleText } from 'animejs/text';
export { createDrawable, createMotionPath, morphTo } from 'animejs/svg';
FIN
npx esbuild entree.js --bundle --minify --format=iife --global-name=anime --target=es2020 --legal-comments=none --outfile=anime.min.js
```

Puis remettre la ligne de licence en tête du fichier et changer `VERSION` dans `static/sw.js` (il garde ce fichier en cache).
