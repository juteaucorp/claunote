// Zoom au doigt sur les scans et les images des cours et des notes (PhotoSwipe, chargé au premier appui).
//
//   appui sur une image ──► import PhotoSwipe (54 Ko, une fois) ──► plein écran : pincer, glisser, double-tap
//                                                                  └─ plusieurs images dans la page : on passe de l'une à l'autre
(() => {
  const CIBLES = "img.scan-image, .transcription img, img[data-zoom]";
  const script = document.currentScript;
  const urlLib = script && script.dataset.lib, urlCss = script && script.dataset.css;
  let lib = null;

  const charger = () => {
    if (!lib) {
      if (urlCss && !document.querySelector("link[data-photoswipe]")) {
        const l = document.createElement("link");
        l.rel = "stylesheet"; l.href = urlCss; l.dataset.photoswipe = "";
        document.head.appendChild(l);
      }
      lib = import(urlLib).then((m) => m.default).catch((e) => { lib = null; throw e; });
    }
    return lib;
  };

  const prete = (img) => img.complete && img.naturalWidth;
  const taille = (img) => new Promise((ok) => {
    if (prete(img)) return ok(img);
    img.loading = "eager";   // image plus bas dans la page, pas encore demandée : sans ça, elle n'arriverait jamais
    img.addEventListener("load", () => ok(img), { once: true });
    img.addEventListener("error", () => ok(img), { once: true });
  });

  document.addEventListener("click", async (e) => {
    const img = e.target.closest && e.target.closest(CIBLES);
    if (!img || !urlLib || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey) return;
    if (img.closest(".rendu-note") && img.closest("#apercu-note")) return;   // aperçu de l'éditeur : on édite
    e.preventDefault();
    const toutes = [...document.querySelectorAll(CIBLES)].filter((i) => i.getClientRects().length);
    const index = Math.max(0, toutes.indexOf(img));
    try {
      const [PhotoSwipe] = await Promise.all([charger(), taille(img)]);   // les autres images n'ont pas à être là
      const pswp = new PhotoSwipe({
        dataSource: toutes.map((i) => ({
          src: i.currentSrc || i.src, alt: i.alt || "",
          width: i.naturalWidth || 1600, height: i.naturalHeight || 1200, element: i,
        })),
        index, bgOpacity: 0.92, showHideAnimationType: matchMedia("(prefers-reduced-motion: reduce)").matches ? "none" : "zoom",
        closeTitle: "Fermer", zoomTitle: "Zoomer", arrowPrevTitle: "Précédente", arrowNextTitle: "Suivante",
        errorMsg: "Image introuvable", indexIndicatorSep: " / ",
      });
      pswp.addFilter("thumbEl", (el, data) => data.element || el);
      pswp.init();
      toutes.forEach((im, i) => {
        if (prete(im)) return;
        taille(im).then(() => {   // arrivée après l'ouverture : sa vraie taille
          Object.assign(pswp.options.dataSource[i], { src: im.currentSrc || im.src, width: im.naturalWidth || 1600, height: im.naturalHeight || 1200 });
          if (!pswp.isDestroying) pswp.refreshSlideContent(i);
        });
      });
    } catch (_) {
      // Lib introuvable (hors ligne…) : comportement d'avant, l'image seule dans un nouvel onglet
      window.open(img.currentSrc || img.src, "_blank", "noopener");
    }
  });
})();
