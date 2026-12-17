// Garde-fou commun à TOUS les comptes : Pronote voit une seule adresse IP (celle de la box), il compte donc les
// connexions de tout Claunote ensemble. Chaque nouvelle connexion (loginToken, QR, identifiants) passe ici :
//
//   au moins ESPACE entre deux connexions      ──┐
//   au plus PAR_HEURE sur la dernière heure      ├─→ sinon refus local (HTTP 429, « limite ») : Pronote n'est
//   au plus PAR_JOUR sur les dernières 24 h    ──┘    jamais contacté, rien n'est compté comme un échec
//
// Le journal est gardé sur disque (/data) : un service ou un worker qui redémarre en boucle ne repart pas de zéro.
import { readFileSync } from "node:fs";
import { rename, writeFile } from "node:fs/promises";
import { ErreurPronote } from "./pronote.mjs";

const MINUTE = 60 * 1000;
const HEURE = 60 * MINUTE;

export const LIMITES = {
  espace: Number(process.env.PRONOTE_ESPACE_S ?? 60) * 1000,
  parHeure: Number(process.env.PRONOTE_CONNEXIONS_HEURE ?? 6),
  parJour: Number(process.env.PRONOTE_CONNEXIONS_JOUR ?? 30),
};

export class LimiteAtteinte extends ErreurPronote {
  constructor(message, attendre) {
    super(message, 429);
    this.limite = true;
    this.attendre = Math.ceil(attendre / 1000);   // secondes avant la prochaine connexion possible
  }
}

const enMinutes = (ms) => Math.max(1, Math.ceil(ms / MINUTE));

/** `fichier` : journal des connexions (null = en mémoire seulement, pour les tests). */
export function creerLimiteur({ fichier = null, limites = LIMITES, maintenant = () => Date.now(), journal = console.log } = {}) {
  let connexions = [];
  if (fichier) {
    try {
      const d = JSON.parse(readFileSync(fichier, "utf8"));
      if (Array.isArray(d.connexions)) connexions = d.connexions.filter(Number.isFinite);
    } catch { /* pas encore de journal */ }
  }
  const garder = (t) => { connexions = connexions.filter((c) => t - c < 24 * HEURE); };
  const sauver = async () => {
    if (!fichier) return;
    try {
      await writeFile(`${fichier}.tmp`, JSON.stringify({ connexions }), { mode: 0o600 });
      await rename(`${fichier}.tmp`, fichier);
    } catch (e) {
      journal(`pronote : journal des connexions non écrit (${e.message})`);
    }
  };

  return {
    /** Lève LimiteAtteinte si une connexion maintenant serait de trop ; sinon la note (avant de contacter Pronote). */
    async autoriser(qui = "") {
      const t = maintenant();
      garder(t);
      const derniere = connexions.at(-1) ?? -Infinity;
      const heure = connexions.filter((c) => t - c < HEURE);
      if (t - derniere < limites.espace) {
        const reste = limites.espace - (t - derniere);
        throw new LimiteAtteinte(`Claunote attend ${Math.ceil(reste / 1000)} s entre deux connexions à Pronote.`, reste);
      }
      if (heure.length >= limites.parHeure) {
        const reste = HEURE - (t - heure[0]);
        throw new LimiteAtteinte(`Claunote s'est déjà connecté ${heure.length} fois à Pronote cette heure-ci : `
          + `prochaine connexion dans ${enMinutes(reste)} min (pour ne pas être bloqué).`, reste);
      }
      if (connexions.length >= limites.parJour) {
        const reste = 24 * HEURE - (t - connexions[0]);
        throw new LimiteAtteinte(`Claunote s'est déjà connecté ${connexions.length} fois à Pronote en 24 h : `
          + `prochaine connexion dans ${enMinutes(reste)} min (pour ne pas être bloqué).`, reste);
      }
      connexions.push(t);
      journal(`pronote : nouvelle connexion${qui} (${heure.length + 1} sur l'heure, ${connexions.length} sur 24 h)`);
      await sauver();
    },
    compte() {
      const t = maintenant();
      garder(t);
      return { heure: connexions.filter((c) => t - c < HEURE).length, jour: connexions.length };
    },
  };
}
