// Claunote : « Ma journée » (widget Scriptable). Avant 18 h : aujourd'hui ; après : demain.
const ADRESSE = "{{ origine|e }}";
const JETON = "Bearer {{ (jeton or "COLLE_TON_JETON_ICI")|e }}";

const fond = Color.dynamic(new Color("#faf9f5"), new Color("#1c1b1a"));
const texte = Color.dynamic(new Color("#1f1e1d"), new Color("#eeebe4"));
const doux = Color.dynamic(new Color("#6f6b63"), new Color("#a7a299"));
const accent = new Color("#d97757");

let d = null;
try {
  const r = new Request(ADRESSE + "/raccourci/jour?format=json");
  r.headers = { Authorization: JETON };
  r.timeoutInterval = 15;
  d = await r.loadJSON();
} catch (e) {}

const w = new ListWidget();
w.backgroundColor = fond;
w.setPadding(14, 14, 14, 14);
w.url = ADRESSE + "/agenda";
const grand = config.widgetFamily === "large", petit = config.widgetFamily === "small";

const titre = w.addText("🦋 " + (d && d.libelle ? d.libelle : "Claunote"));
titre.font = Font.boldSystemFont(petit ? 14 : 16);
titre.textColor = accent;
if (d && d.date_longue && !petit) {
  const sous = w.addText(d.date_longue);
  sous.font = Font.systemFont(11);
  sous.textColor = doux;
}
w.addSpacer(6);

if (!d || !d.libelle) {
  const t = w.addText("Pas de réponse : vérifie le jeton, le VPN ou le réseau.");
  t.font = Font.systemFont(12);
  t.textColor = doux;
} else {
  const ligne = (s, couleur, gras) => {
    const t = w.addText(s);
    t.font = gras ? Font.semiboldSystemFont(13) : Font.systemFont(13);
    t.textColor = couleur || texte;
    t.lineLimit = 1;
  };
  const max = grand ? 9 : petit ? 3 : 4;
  if (d.entreprise) ligne("💼 En entreprise", texte, true);
  else if (!d.lignes.length) ligne("Pas de cours", doux);
  else {
    for (const l of d.lignes.slice(0, max)) {
      const signe = l.genre === "annule" ? "✕ " : l.genre === "controle" ? "📝 " : l.genre === "entreprise" ? "💼 " : "";
      ligne(l.heure + "  " + signe + l.texte + (grand && l.detail ? " · " + l.detail : ""), l.genre === "annule" ? doux : texte);
    }
    if (d.lignes.length > max) ligne("+ " + (d.lignes.length - max) + " autres", doux);
  }
  w.addSpacer();
  const bas = [];
  if (d.controles.length) bas.push("📝 " + d.controles.join(", "));
  if (d.devoirs.length) bas.push("📚 " + d.devoirs.length + " devoir" + (d.devoirs.length > 1 ? "s" : ""));
  if (d.a_revoir) bas.push("🔁 " + d.a_revoir);
  if (bas.length) {
    const t = w.addText(bas.join("   "));
    t.font = Font.semiboldSystemFont(12);
    t.textColor = accent;
    t.lineLimit = 1;
  }
}
w.refreshAfterDate = new Date(Date.now() + 30 * 60 * 1000);
Script.setWidget(w);
if (!config.runsInWidget) await w.presentMedium();
Script.complete();
