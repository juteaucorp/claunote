// Lire un PDF de cours dans l'appli (PDF.js, chargé seulement au premier appui sur « Lire le PDF ici »).
//
//   <div class="lecteur-pdf" data-src="/doc/12/fichier" data-lib="…pdf.min.mjs" data-worker="…pdf.worker.min.mjs">
//   appui ──► import PDF.js (~470 Ko + worker ~1,2 Mo, une fois, gardés en cache) ──► pages dessinées à la demande
//                                                                                   └─ recherche : pages qui contiennent le mot
(() => {
  const lancer = async (boite) => {
    if (boite.dataset.ouvert) return;
    boite.dataset.ouvert = "1";
    const bouton = boite.querySelector(".lecteur-pdf-ouvrir");
    if (bouton) { bouton.disabled = true; bouton.textContent = "Chargement du PDF…"; }
    let pdfjs, pdf;
    try {
      pdfjs = await import(boite.dataset.lib);
      pdfjs.GlobalWorkerOptions.workerSrc = boite.dataset.worker;
      pdf = await pdfjs.getDocument({ url: boite.dataset.src, isEvalSupported: false, enableXfa: false }).promise;
    } catch (e) {
      boite.dataset.ouvert = "";
      if (bouton) { bouton.disabled = false; bouton.textContent = "Réessayer"; }
      const p = boite.querySelector(".lecteur-pdf-erreur");
      if (p) p.hidden = false;
      return;
    }
    if (bouton) bouton.remove();

    const outils = document.createElement("div");
    outils.className = "lecteur-pdf-outils";
    outils.innerHTML = '<input type="search" placeholder="Chercher dans le PDF" aria-label="Chercher dans le PDF" enterkeyhint="search">'
      + '<span class="doux lecteur-pdf-info" role="status" aria-live="polite"></span>';
    const pages = document.createElement("div");
    pages.className = "lecteur-pdf-pages";
    boite.append(outils, pages);
    const info = outils.querySelector(".lecteur-pdf-info");
    info.textContent = pdf.numPages + (pdf.numPages > 1 ? " pages" : " page");

    // Un emplacement par page (au bon format tout de suite, pour que le défilement ne saute pas), dessiné quand il approche
    const premiere = await pdf.getPage(1);
    const v1 = premiere.getViewport({ scale: 1 });
    const cases = [];
    for (let n = 1; n <= pdf.numPages; n++) {
      const c = document.createElement("div");
      c.className = "lecteur-pdf-page"; c.dataset.page = n;
      c.style.aspectRatio = v1.width + " / " + v1.height;
      c.setAttribute("aria-label", "Page " + n);
      pages.appendChild(c); cases.push(c);
    }
    const dessiner = async (c) => {
      if (c.dataset.dessinee) return;
      c.dataset.dessinee = "1";
      const page = await pdf.getPage(+c.dataset.page);
      const base = page.getViewport({ scale: 1 });
      c.style.aspectRatio = base.width + " / " + base.height;
      const echelle = Math.min(3, (c.clientWidth || 600) / base.width * Math.min(2.5, devicePixelRatio || 1));
      const vue = page.getViewport({ scale: echelle });
      const toile = document.createElement("canvas");
      toile.width = Math.floor(vue.width); toile.height = Math.floor(vue.height);
      c.appendChild(toile);
      await page.render({ canvas: toile, viewport: vue }).promise;
    };
    const guet = new IntersectionObserver((entrees) => {
      for (const e of entrees) if (e.isIntersecting) { guet.unobserve(e.target); dessiner(e.target); }
    }, { rootMargin: "800px 0px" });
    cases.forEach((c) => guet.observe(c));

    // Recherche : texte de chaque page lu une fois, puis liste des pages qui contiennent le mot
    const textes = [];
    const texteDe = async (n) => {
      if (textes[n] === undefined) {
        const t = await (await pdf.getPage(n)).getTextContent();
        textes[n] = t.items.map((i) => i.str).join(" ").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
      }
      return textes[n];
    };
    const champ = outils.querySelector("input");
    let tour = 0, liste = null;
    const chercher = async () => {
      const q = champ.value.trim().normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
      const moi = ++tour;
      if (liste) { liste.remove(); liste = null; }
      cases.forEach((c) => c.classList.remove("trouvee"));
      if (q.length < 2) { info.textContent = pdf.numPages + (pdf.numPages > 1 ? " pages" : " page"); return; }
      info.textContent = "Recherche…";
      const trouvees = [];
      for (let n = 1; n <= pdf.numPages; n++) {
        if ((await texteDe(n)).includes(q)) trouvees.push(n);
        if (moi !== tour) return;
      }
      if (!trouvees.length) {
        info.textContent = textes.some((t) => t && t.trim()) ? "Introuvable" : "Pas de texte dans ce PDF (scan) : cherche dans la transcription";
        return;
      }
      info.textContent = trouvees.length > 1 ? trouvees.length + " pages :" : "Page :";
      liste = document.createElement("span");
      liste.className = "lecteur-pdf-trouvees";
      for (const n of trouvees.slice(0, 40)) {
        const b = document.createElement("button");
        b.type = "button"; b.textContent = n;
        b.addEventListener("click", () => cases[n - 1].scrollIntoView({ behavior: "smooth", block: "start" }));
        liste.appendChild(b);
        cases[n - 1].classList.add("trouvee");
      }
      info.after(liste);
      cases[trouvees[0] - 1].scrollIntoView({ behavior: "smooth", block: "start" });
    };
    let attente;
    champ.addEventListener("input", () => { clearTimeout(attente); attente = setTimeout(chercher, 350); });
    champ.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); clearTimeout(attente); chercher(); } });
  };

  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".lecteur-pdf-ouvrir");
    if (b) lancer(b.closest(".lecteur-pdf"));
  });
})();
