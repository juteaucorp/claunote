// « Explique-moi ça » (templates/_expliquer.html) : un passage choisi dans un cours.
//   sélection posée ──► petit menu : au doigt en bas de l'écran (celui d'iOS colle à la sélection), à la souris dessous
//        ├─ « Expliquer »          ──► POST /demander (cours + passage) ──► la conversation. Rien ne part avant cet appui.
//        └─ « En faire une carte » ──► formulaire de cartes.js par-dessus le cours, prérempli
(() => {
  const MAX = Number(document.currentScript.dataset.max) || 4000, COURT = 60;
  const modele = document.getElementById("modele-passage");
  if (!modele || document.getElementById("menu-passage")) return;
  // Dans body, pas dans la page : le rafraîchissement sur place (site.js) ne le touche pas
  const menu = modele.content.firstElementChild.cloneNode(true);
  document.body.append(menu);
  const form = menu.querySelector("form"), envoyer = form.querySelector("button"), carte = menu.querySelector("[data-passage-carte]");
  const etat = menu.querySelector(".etat-passage"), fenetre = document.getElementById("fenetre-carte");
  let passage = "", doigt = matchMedia("(pointer: coarse)").matches, appuye = false, tient = 0, minuterie = null, ecarte = "", envoi = false;

  const dire = (texte) => { etat.textContent = texte; etat.hidden = !texte; };
  const nombre = (n) => n.toLocaleString("fr-FR");
  const cacher = () => { if (!envoi) { menu.hidden = true; dire(""); } };

  // Ce qui est choisi, limité au texte du cours ; une formule entamée est prise en entier
  function choisi() {
    const s = getSelection();
    if (!s || !s.rangeCount || s.isCollapsed) return null;
    const r = s.getRangeAt(0).cloneRange();
    const zone = [...document.querySelectorAll(".transcription")].find((z) => r.intersectsNode(z));
    if (!zone) return null;
    if (!zone.contains(r.startContainer)) r.setStart(zone, 0);
    if (!zone.contains(r.endContainer)) r.setEnd(zone, zone.childNodes.length);
    const formule = (n) => (n.nodeType === 1 ? n : n.parentElement).closest(".math");
    const debut = formule(r.startContainer), fin = formule(r.endContainer);
    if (debut) r.setStartBefore(debut);
    if (fin) r.setEndAfter(fin);
    return r.collapsed ? null : r;
  }

  // Son texte : une formule redevient $…$ (KaTeX l'écrit trois fois), sans les dessins ni les boutons
  function lire(r) {
    const boite = document.createElement("div");
    boite.append(r.cloneContents());
    boite.querySelectorAll(".math").forEach((m) => {
      const latex = m.dataset.katex ? m.title : m.textContent, signe = m.classList.contains("bloc") ? "$$" : "$";
      m.replaceWith(signe + latex.trim() + signe);
    });
    boite.querySelectorAll("svg, button, script, style, img").forEach((e) => e.remove());
    // Affichée hors de l'écran : innerText donne les sauts de ligne comme on les voit
    boite.style.cssText = "position:fixed;left:-9999px;top:0;width:600px;white-space:normal";
    boite.setAttribute("aria-hidden", "true");
    document.body.append(boite);
    const texte = boite.innerText;
    boite.remove();
    return texte.replace(/\u00a0/g, " ").replace(/[ ]*\t[ ]*/g, " | ").replace(/[ ]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  }

  function placer(r) {
    menu.classList.toggle("au-doigt", doigt);
    menu.classList.remove("en-haut");
    menu.style.left = menu.style.top = "";
    const rects = [...r.getClientRects()].filter((c) => c.width && c.height);
    if (!rects.length) return;
    const h = menu.offsetHeight, l = menu.offsetWidth, bas = rects.reduce((a, b) => (b.bottom > a.bottom ? b : a));
    const haut = Math.min(...rects.map((c) => c.top));
    if (doigt) {   // fin de sélection sous le menu, et de la place en haut (menu d'iOS compris) : il passe en haut
      menu.classList.toggle("en-haut", bas.bottom > innerHeight - h - 130 && bas.top < innerHeight && haut > h + 190);
      return;
    }
    const bord = (r.startContainer.parentElement.closest(".transcription") || document.body).getBoundingClientRect().left;
    const x = Math.min(Math.max(12, bord, bas.right - l / 2), document.documentElement.clientWidth - l - 12);
    let y = bas.bottom + 8;
    if (y + h > innerHeight - 12) y = haut - h - 8 > 70 ? haut - h - 8 : Math.max(76, innerHeight - h - 16);
    menu.style.left = `${x + scrollX}px`;
    menu.style.top = `${y + scrollY}px`;
  }

  function suivre() {
    if (appuye || envoi || document.querySelector("dialog[open]")) return;
    const r = choisi(), texte = r ? lire(r) : "";
    if (!/[\p{L}\p{N}]/u.test(texte)) {
      const reste = tient - Date.now();   // on vient de toucher le menu : il ne disparaît pas sous le doigt
      if (reste > 0) { bientot(reste + 20); return; }
      ecarte = ""; cacher(); return;
    }
    if (texte === ecarte) return;   // fermé avec Échap : pas de retour tant que la sélection est la même
    ecarte = "";
    if (texte !== passage || menu.hidden) dire("");
    passage = texte;
    const long = texte.length > MAX;
    menu.classList.toggle("trop-long", long);
    if (long) dire(`Passage trop long (${nombre(texte.length)} caractères, ${nombre(MAX)} au plus) : sélectionnes-en moins.`);
    menu.hidden = false;
    placer(r);
  }
  const bientot = (ms) => { clearTimeout(minuterie); minuterie = setTimeout(suivre, ms); };

  document.addEventListener("selectionchange", () => bientot(doigt ? 350 : 120));
  document.addEventListener("pointerdown", (e) => {
    if (menu.contains(e.target)) { tient = Date.now() + 800; return; }   // iOS efface la sélection au toucher : le passage est retenu
    doigt = e.pointerType !== "mouse"; appuye = e.pointerType === "mouse";
  }, true);
  for (const fin of ["pointerup", "pointercancel"]) document.addEventListener(fin, () => { if (appuye) { appuye = false; bientot(60); } }, true);
  addEventListener("blur", () => { appuye = false; });
  menu.addEventListener("mousedown", (e) => e.preventDefault());   // à la souris, la sélection reste visible
  addEventListener("resize", () => { if (!menu.hidden) bientot(150); });

  document.addEventListener("keydown", (e) => {
    if (menu.hidden) return;
    if (e.key === "Escape") { e.preventDefault(); ecarte = passage; if (menu.contains(document.activeElement)) document.activeElement.blur(); cacher(); }
    else if (e.key === "Tab" && !e.shiftKey && !menu.contains(document.activeElement) && !menu.classList.contains("trop-long")) {
      e.preventDefault(); envoyer.focus();   // le menu suit la sélection, pas la fin de la page
    }
  });

  form.addEventListener("submit", async (e) => {
    if (e.defaultPrevented) return;   // « Voir en tant que » : lecture seule (site.js)
    e.preventDefault();
    if (envoi || !passage) return;
    form.elements.passage.value = passage;
    envoi = true; envoyer.disabled = carte.disabled = true; dire("Envoi…");
    try {
      const r = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { "HX-Request": "true" } });
      const suite = r.headers.get("HX-Redirect");
      if (suite) { location.href = suite; return; }   // reste « Envoi… » jusqu'à la page suivante
      const d = await r.json().catch(() => ({}));
      dire(r.redirected ? "Ta session a expiré : recharge la page pour te reconnecter."
        : `Pas envoyé : ${typeof d.detail === "string" ? d.detail : `erreur ${r.status}`}.`);
    } catch (_) {
      dire("Pas de réseau : rien n'est parti. Réessaie quand il revient.");
    }
    envoi = false; envoyer.disabled = carte.disabled = false; tient = Date.now() + 6000; bientot(6050);
  });
  addEventListener("pageshow", (e) => { if (e.persisted) { envoi = false; envoyer.disabled = carte.disabled = false; cacher(); bientot(100); } });

  // ── « En faire une carte » ──
  if (!fenetre) return;
  const saisie = fenetre.querySelector("form[data-carte-main]");
  let prerempli = null;
  const outil = () => CarteMain.brancher(saisie);
  carte.addEventListener("click", async () => {
    const k = outil(), texte = passage, court = texte.length <= COURT && !texte.includes("\n");
    cacher();
    k.brouillon();   // une carte commencée et pas envoyée, ici ou ailleurs : jamais écrasée sans le dire
    const libre = !k.plein() || await demander("Remplacer la carte commencée ? Tu avais écrit une carte sans l'ajouter.", { bouton: "Remplacer", danger: false });
    if (libre) {
      k.remplir(court ? texte : "", court ? "" : texte);
      prerempli = [k.recto.value, k.verso.value];
      k.dire("");
    }
    fenetre.showModal();
    (k.recto.value ? k.verso : k.recto).focus();
  });
  fenetre.querySelector("[data-fermer-carte]").addEventListener("click", () => fenetre.close());
  fenetre.addEventListener("close", () => {
    const k = outil();   // rien écrit de plus que le passage : pas un brouillon à garder
    if (prerempli && k.recto.value === prerempli[0] && k.verso.value === prerempli[1]) k.remplir("", "");
    prerempli = null; k.dire("");
    bientot(200);   // fermé sans ajouter : le passage est encore sélectionné, le menu revient
  });
  saisie.addEventListener("carte:ajoutee", (e) => {
    fenetre.close();
    getSelection().removeAllRanges();
    window.montrerFait && montrerFait(e.detail.texte);
  });
})();
