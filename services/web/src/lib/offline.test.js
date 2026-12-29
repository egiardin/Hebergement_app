import { describe, expect, it } from "vitest";

import {
  cacheStats,
  cacheThreadsList,
  enqueueAction,
  getCachedThreadsList,
  listQueued,
  purgeUser,
  setSession,
} from "./offline.js";

/**
 * Échéance d'accès d'un **collaborateur externe** dans la copie locale.
 *
 * Le mode hors connexion ne doit **jamais** prolonger un accès terminé : une fois
 * la date de fin atteinte, la copie locale cesse de servir listes, fils et actions
 * en attente — **même onglet déjà ouvert**. Le serveur reste la référence.
 */
const MAILBOX = 7;
const SCOPE = { folderId: "inbox", page: 1, query: "" };
const LIST = { messages: [{ id: "m1" }] };

/** Utilisateur de session ; `accessExpiresAt` en ISO ou `null` (sans terme). */
function user(id, accessExpiresAt = null) {
  return { id, org_id: 1, access_expires_at: accessExpiresAt };
}

describe("offline — échéance d'accès d'un collaborateur externe", () => {
  it("sert la copie locale tant que l'accès est valide (sans terme)", async () => {
    setSession({ user: user(101), enabled: true, shared: false });

    await cacheThreadsList(MAILBOX, SCOPE, LIST);

    expect(await getCachedThreadsList(MAILBOX, SCOPE)).toEqual(LIST);
    await purgeUser(101);
  });

  it("neutralise la copie locale une fois l'échéance atteinte, même session ouverte", async () => {
    // Accès encore valide : la liste est mise en cache, lisible, et une action
    // est mise en file.
    setSession({
      user: user(102, new Date(Date.now() + 3_600_000).toISOString()),
      enabled: true,
      shared: false,
    });
    await cacheThreadsList(MAILBOX, SCOPE, LIST);
    expect(await getCachedThreadsList(MAILBOX, SCOPE)).toEqual(LIST);
    await enqueueAction(MAILBOX, { kind: "action", body: {} });
    expect((await listQueued()).length).toBe(1);

    // Échéance dépassée (même utilisateur, même onglet) : plus rien n'est servi.
    setSession({
      user: user(102, new Date(Date.now() - 1000).toISOString()),
      enabled: true,
      shared: false,
    });
    expect(await getCachedThreadsList(MAILBOX, SCOPE)).toBeNull();
    expect(await listQueued()).toEqual([]);
    expect(await cacheStats()).toEqual({ count: 0, bytes: 0 });

    // Et aucune nouvelle entrée n'est acceptée (ni cache, ni file d'actions).
    await cacheThreadsList(MAILBOX, SCOPE, LIST);
    expect(await getCachedThreadsList(MAILBOX, SCOPE)).toBeNull();
    expect(await enqueueAction(MAILBOX, { kind: "action", body: {} })).toBeNull();

    await purgeUser(102);
  });
});
