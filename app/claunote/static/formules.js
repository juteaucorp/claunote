// Formules $…$ (spans .math, voir formules.py) : KaTeX, chargé seulement sur les pages qui en ont (sorti de base.html, A6)
(() => {
  let chargement = null;
  const script = (src) => new Promise((ok, ko) => {
    const s = document.createElement("script"); s.src = src; s.onload = ok; s.onerror = ko; document.head.append(s);
  });
  window.chargerKatex = () => chargement || (chargement = (() => {
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = "/static/vendor/katex/katex.min.css"; document.head.append(css);
    return script("/static/vendor/katex/katex.min.js").then(() => script("/static/vendor/katex/mhchem.min.js"));
  })());
  const dessiner = () => {
    const restantes = document.querySelectorAll(".math:not([data-katex])");
    if (!restantes.length) return;
    chargerKatex().then(() => restantes.forEach((el) => {
      if (el.dataset.katex) return;
      const latex = el.textContent;
      el.dataset.katex = "1";
      try {
        katex.render(latex, el, { displayMode: el.classList.contains("bloc"), throwOnError: false });
        el.title = latex;
      } catch (e) { /* formule invalide : le LaTeX reste affiché tel quel */ }
    })).catch(() => {});
  };
  document.addEventListener("DOMContentLoaded", () => {
    dessiner();
    new MutationObserver(dessiner).observe(document.body, { childList: true, subtree: true });
  });
})();
