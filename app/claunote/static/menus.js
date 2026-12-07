/* Menus « ••• » placés par Floating UI : ils s'ouvrent du côté où il y a de la place et restent dans l'écran.

     bouton ••• (summary) ──► computePosition(bouton, feuille)
                                ├─ offset : 6 px sous le bouton
                                ├─ flip   : au-dessus s'il n'y a pas la place en dessous (bas de page, clavier)
                                ├─ shift  : décalé pour ne jamais sortir à gauche ou à droite (390 px)
                                └─ size   : hauteur limitée à la place visible (la feuille défile)
   Suivi pendant qu'il est ouvert (défilement, rotation, clavier) puis arrêté à la fermeture.
   Sans Floating UI (script pas chargé) : la position de la feuille de style, comme avant. */
(() => {
  const MENUS = "details.menu-actions, details.menu-plus";
  const FEUILLES = ".feuille-menu, .feuille-haut";
  const suivis = new WeakMap();

  function placer(details) {
    const F = window.FloatingUIDOM;
    const bouton = details.querySelector(":scope > summary");
    const feuille = details.querySelector(`:scope > ${FEUILLES}`);
    if (!F || !bouton || !feuille) return;
    feuille.classList.add("feuille-flottante");
    const maj = () => F.computePosition(bouton, feuille, {
      strategy: "fixed",
      placement: "bottom-end",
      middleware: [
        F.offset(6),
        F.flip({ padding: 8 }),
        F.shift({ padding: 8 }),
        F.size({ padding: 8, apply({ availableHeight, availableWidth }) {
          feuille.style.maxHeight = `${Math.max(160, availableHeight)}px`;
          feuille.style.maxWidth = `${availableWidth}px`;
        } }),
      ],
    }).then(({ x, y }) => {
      feuille.style.left = `${x}px`;
      feuille.style.top = `${y}px`;
    });
    suivis.set(details, F.autoUpdate(bouton, feuille, maj));
  }

  function liberer(details) {
    const arret = suivis.get(details);
    if (arret) { arret(); suivis.delete(details); }
    const feuille = details.querySelector(`:scope > ${FEUILLES}`);
    if (feuille) {
      feuille.classList.remove("feuille-flottante");
      ["left", "top", "maxHeight", "maxWidth"].forEach((p) => { feuille.style[p] = ""; });
    }
  }

  // toggle ne remonte pas : écouté en capture sur tout le document (menus ajoutés plus tard par htmx compris)
  document.addEventListener("toggle", (e) => {
    const d = e.target;
    if (!(d instanceof HTMLDetailsElement) || !d.matches(MENUS)) return;
    if (d.open) placer(d); else liberer(d);
  }, true);
})();
