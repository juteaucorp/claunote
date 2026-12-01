// Retours haptiques : une petite vibration sous le doigt aux gestes qui « valident » quelque chose
// (onglet du bas, bouton principal, note d'une flashcard, étoile, interrupteur). Rien sur PC.
// - Android : navigator.vibrate (quelques millisecondes).
// - iPhone (iOS 18+) : Safari n'a pas d'API de vibration, mais un interrupteur natif (<input type=checkbox switch>)
//   « clique » sous le doigt quand on le bascule. Un interrupteur caché, basculé par le même toucher, donne ce retour.
// Indépendant de « Réduire les animations » (ce n'est pas un mouvement à l'écran).
(() => {
  if (!matchMedia("(pointer: coarse)").matches) return;
  const ios = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  let label = null, interrupteur = null;
  const vibrer = (ms) => {
    if (!ios) { try { navigator.vibrate && navigator.vibrate(ms); } catch (e) {} return; }
    if (!label) {
      label = document.createElement("label");
      label.setAttribute("aria-hidden", "true");
      label.style.display = "none";
      interrupteur = document.createElement("input");
      interrupteur.type = "checkbox";
      interrupteur.setAttribute("switch", "");
      interrupteur.tabIndex = -1;
      label.append(interrupteur);
      document.body.append(label);
    }
    label.click();
    // Toujours remis comme avant : le rafraîchissement invisible croirait sinon un champ modifié
    interrupteur.checked = interrupteur.defaultChecked;
  };
  window.haptique = (fort) => vibrer(fort ? 14 : 8);

  // Un vrai toucher seulement (les clics simulés par le code ne vibrent pas)
  const CIBLES = "nav.onglets > a, nav.onglets summary, .feuille a, button.principal, a.bouton.principal, .notes-carte button, "
    + "[data-haptique], button.favori, .pastilles a";
  document.addEventListener("click", (e) => {
    if (!e.isTrusted || e.target === interrupteur || label?.contains(e.target)) return;
    const el = e.target.closest && e.target.closest(CIBLES);
    if (!el || el.disabled || el.getAttribute("aria-disabled") === "true") return;
    vibrer(el.matches("button.principal, a.bouton.principal") ? 12 : 8);
  }, true);
  // Interrupteurs dessinés (Réglages, Notifications…) : ils vibrent déjà sur iPhone ; Android seulement
  if (!ios) document.addEventListener("change", (e) => {
    if (e.isTrusted && e.target instanceof HTMLInputElement && e.target.type === "checkbox") vibrer(8);
  });
})();
