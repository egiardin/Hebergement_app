import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  LOCAL_DRAFT_TTL_MS,
  clearLocalDraft,
  forgetLocalDrafts,
  listLocalDrafts,
  purgeLocalDrafts,
  saveLocalDraft,
} from "./drafts.js";

/**
 * Brouillons locaux sur un **poste partagé** : le stockage est indexé par compte
 * et par boîte. Deux personnes sur le même navigateur ne se voient jamais, et le
 * texte d'une boîte retirée ne réapparaît pas.
 */

/** `localStorage` en mémoire : jsdom ne l'expose pas dans cet environnement de test. */
function fakeStorage() {
  const store = new Map();
  return {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(String(key), String(value)),
    removeItem: (key) => store.delete(key),
    clear: () => store.clear(),
  };
}

function compose(overrides = {}) {
  return {
    id: "compose-1",
    mailboxId: 1,
    mode: "new",
    to: "client@hotel-a.fr",
    cc: "",
    bcc: "",
    showCc: false,
    subject: "Réservation",
    htmlBody: "<p>Bonjour</p>",
    inReplyTo: null,
    draftId: null,
    clientKey: "cle-1",
    undoDelay: 5,
    sendAt: null,
    attachments: [],
    textMode: false,
    ...overrides,
  };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", fakeStorage());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("drafts — brouillons locaux indexés par compte", () => {
  it("ne laisse pas deux comptes se voir sur le même poste", () => {
    saveLocalDraft(1, compose({ id: "compose-1", subject: "Compte 1" }));
    saveLocalDraft(2, compose({ id: "compose-2", subject: "Compte 2" }));

    expect(listLocalDrafts(1).map((entry) => entry.subject)).toEqual(["Compte 1"]);
    expect(listLocalDrafts(2).map((entry) => entry.subject)).toEqual(["Compte 2"]);
  });

  it("oublie les brouillons d'un seul compte à la déconnexion", () => {
    saveLocalDraft(1, compose({ id: "compose-1" }));
    saveLocalDraft(2, compose({ id: "compose-2" }));

    forgetLocalDrafts(1);

    expect(listLocalDrafts(1)).toEqual([]);
    expect(listLocalDrafts(2)).toHaveLength(1);
  });

  it("purge les brouillons d'une boîte retirée et le signale", () => {
    saveLocalDraft(1, compose({ id: "compose-1", mailboxId: 1 }));
    saveLocalDraft(1, compose({ id: "compose-2", mailboxId: 2 }));

    // La boîte 2 est retirée : seul le brouillon de la boîte 1 reste.
    const purged = purgeLocalDrafts(1, [1]);

    expect(purged).toEqual(["compose-2"]);
    expect(listLocalDrafts(1).map((entry) => entry.id)).toEqual(["compose-1"]);
  });

  it("ne restaure pas un brouillon dont la boîte n'est plus accessible", () => {
    saveLocalDraft(1, compose({ id: "compose-1", mailboxId: 1 }));
    // Aucune boîte accessible : tout est purgé, la liste est vide.
    purgeLocalDrafts(1, []);
    expect(listLocalDrafts(1)).toEqual([]);
  });

  it("purge une copie trop ancienne (TTL dépassé)", () => {
    const now = Date.now();
    saveLocalDraft(1, compose({ id: "compose-1" }));
    // On recule la date d'écriture au-delà du TTL.
    const raw = JSON.parse(localStorage.getItem("pierre.workspace.drafts"));
    raw["1"]["compose-1"].savedAt = now - LOCAL_DRAFT_TTL_MS - 1000;
    localStorage.setItem("pierre.workspace.drafts", JSON.stringify(raw));

    expect(listLocalDrafts(1)).toEqual([]);
  });

  it("efface une copie après un envoi confirmé", () => {
    saveLocalDraft(1, compose({ id: "compose-1" }));
    clearLocalDraft(1, "compose-1");
    expect(listLocalDrafts(1)).toEqual([]);
  });
});
