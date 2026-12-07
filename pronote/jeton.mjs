// Secret partagé entre le site/worker et ce service : sans lui, n'importe quel conteneur du réseau Docker (ou une
// SSRF vers http://pronote:3000) pouvait lire l'emploi du temps, les notes et les documents Pronote de chaque compte.
// Le site ou le worker le crée au premier appel dans le volume `pronote-jeton` (lu seulement ici).
import { timingSafeEqual } from "node:crypto";
import { readFileSync } from "node:fs";

export const ENTETE = "x-claunote-jeton";

/** Jeton attendu : relu à chaque appel (créé par le site après le démarrage de ce service) ; "" s'il manque. */
export function lireJeton(fichier) {
  try {
    return readFileSync(fichier, "utf8").trim();
  } catch {
    return "";
  }
}

/** Sans fichier configuré (PRONOTE_JETON_FICHIER, développement) : ouvert. Sinon le bon jeton est exigé, et un
 * fichier absent ou trop court refuse tout (jamais d'ouverture par défaut). Comparaison à temps constant. */
export function autorise(fichier, entetes) {
  if (!fichier) return true;
  const jeton = lireJeton(fichier);
  if (jeton.length < 32) return false;
  const recu = Buffer.from(String(entetes?.[ENTETE] ?? ""));
  const attendu = Buffer.from(jeton);
  return recu.length === attendu.length && timingSafeEqual(recu, attendu);
}
