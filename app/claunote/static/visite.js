// Visite guidée au premier lancement d'un compte invité (Driver.js, chargé seulement quand la visite démarre).
//
//   1re page vue sur cet appareil, compte non admin ──► Driver.js ──► une bulle par rubrique visible
//   Réglages → « Revoir la visite guidée » la relance (bouton [data-visite]).
(() => {
  const script = document.currentScript;
  if (!script) return;
  const d = script.dataset;
  const CLE = "claunote-visite-" + (d.compte || "0");

  // Onglets du bas sur téléphone, menu du haut sur ordinateur : on prend celui qui est visible
  const visible = (...sel) => sel.map((s) => document.querySelector(s)).find((el) => el && el.getClientRects().length);
  const ETAPES = [
    [["#maj-o-actus", "#maj-h-actus"], "Actualités", "L'info tech du jour, triée selon tes sujets. Un appui sur un article l'ouvre sans pub."],
    [["#maj-o-cours", "#maj-h-cours"], "Cours", "Tous les cours rangés par année et par matière, avec la transcription des scans."],
    [["#maj-o-reviser", "#maj-h-reviser"], "Réviser", "Fiches, quiz, flashcards et épreuves blanches faites à partir de tes cours."],
    [["#maj-o-notes", "#maj-h-notes"], "Notes", "Tes notes par matière ou par cours. Elles servent aussi aux révisions."],
    [["#maj-o-agenda", "#maj-h-agenda"], "Scolarité", "Emploi du temps, devoirs et évaluations à venir."],
    [["header a[href='/deposer']", "#maj-o-plus"], "Ajouter", "Dépose une photo ou un scan de cours : il est lu et rangé tout seul."],
    [["#maj-o-plus", "#maj-h-plus"], "Plus", "Réglages (apparence, notifications, ton profil) et la visite à revoir."],
  ];

  const lancer = async () => {
    // « Ajouter » montre le menu Plus sur téléphone : seulement si le menu propose bien d'ajouter (Cours coupés : non)
    const ajout = !!document.querySelector("a[href='/deposer']");
    // « Ranger » n'est annoncé qu'à ceux qui l'ont dans leur menu Plus
    const ranger = !!document.querySelector(".feuille a[href='/a-verifier'], .feuille-haut a[href='/a-verifier']");
    const etapes = ETAPES.map(([sel, titre, texte]) => ({ el: visible(...sel), titre, texte }))
      .filter((e) => e.el && (e.titre !== "Ajouter" || ajout))
      .map((e) => (e.titre === "Plus" && ranger ? { ...e, texte: "Ranger, " + e.texte } : e))
      .map((e) => ({ element: e.el, popover: { title: e.titre, description: e.texte } }));
    if (!etapes.length) return;
    etapes.unshift({ popover: { title: "Bienvenue sur Claunote 👋", description: "Petit tour en 30 secondes des rubriques. Tu peux passer à tout moment." } });
    try {
      if (!window.driver) {
        if (!document.querySelector("link[data-driver]")) {
          const l = document.createElement("link");
          l.rel = "stylesheet"; l.href = d.css; l.dataset.driver = "";
          document.head.appendChild(l);
        }
        await new Promise((ok, ko) => {
          const s = document.createElement("script");
          s.src = d.lib; s.onload = ok; s.onerror = ko;
          document.head.appendChild(s);
        });
      }
      const visite = window.driver.js.driver({
        steps: etapes, showProgress: true, progressText: "{{current}} / {{total}}",
        nextBtnText: "Suivant", prevBtnText: "Retour", doneBtnText: "C'est parti", allowClose: true,
        animate: !matchMedia("(prefers-reduced-motion: reduce)").matches, stagePadding: 4, stageRadius: 14,
        popoverClass: "visite-claunote",
        onDestroyed: () => { try { localStorage.setItem(CLE, "1"); } catch (_) {} },
      });
      visite.drive();
    } catch (_) { /* hors ligne : on réessaiera à la prochaine page */ }
  };

  window.Visite = { lancer };
  document.addEventListener("click", (e) => {
    if (e.target.closest && e.target.closest("[data-visite]")) { e.preventDefault(); lancer(); }
  });
  let deja = true;
  try { deja = !!localStorage.getItem(CLE); } catch (_) {}
  // Pas pendant une saisie ou une page de connexion : seulement quand la page est posée et le menu là
  if (d.auto === "1" && !deja) setTimeout(() => { if (!document.hidden) lancer(); }, 900);
})();
