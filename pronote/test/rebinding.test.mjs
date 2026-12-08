// DNS rebinding : l'adresse est vérifiée au moment de la connexion, pas seulement avant (lookupPublic).
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { test } from "node:test";
import { fetchInternet, lookupPublic } from "../pronote.mjs";

test("lookupPublic refuse un nom qui mène au réseau local", async () => {
  const err = await new Promise((ok) => lookupPublic("localhost", {}, (e) => ok(e)));
  assert.match(String(err?.message), /réseau local/u);
});

test("fetchInternet ne se connecte jamais à la machine elle-même, même par un nom", async () => {
  const serveur = createServer((_, r) => r.end("secret interne")).listen(0);
  const port = serveur.address().port;
  try {
    await assert.rejects(fetchInternet(`http://localhost:${port}/`), (e) => /réseau local/u.test(String(e.cause?.message)));
  } finally {
    serveur.close();
  }
});
