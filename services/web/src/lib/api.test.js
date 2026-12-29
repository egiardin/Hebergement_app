import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  SessionReplacedError,
  api,
  currentToken,
  request,
  setSessionToken,
  setUnauthorizedHandler,
  writeToken,
} from "./api.js";

/**
 * Cloisonnement des sessions entre onglets — le transport HTTP ne s'authentifie
 * que sous la **session de l'onglet** qui déclenche la requête.
 *
 * Le jeton est partagé par le poste (`localStorage`). Tant qu'il est **toujours**
 * le titulaire, la requête part avec lui ; dès qu'une autre session du même
 * navigateur l'a remplacé (autre onglet, autre compte, ou reconnexion avec un
 * nouveau jeton), la requête est **bloquée avant tout envoi** : jamais sous le
 * jeton de l'autre session, sans déclencher son gestionnaire de 401.
 */

/** `localStorage` en mémoire : jsdom ne l'expose pas dans cet environnement. */
function fakeStorage() {
  const store = new Map();
  return {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(String(key), String(value)),
    removeItem: (key) => store.delete(key),
    clear: () => store.clear(),
  };
}

/** Réponse `fetch` minimale, conforme au contrat `{ detail }`. */
function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => "application/json" },
    json: async () => body,
  };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", fakeStorage());
  setSessionToken(null);
  setUnauthorizedHandler(null);
});

afterEach(() => {
  setSessionToken(null);
  setUnauthorizedHandler(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("api — une requête authentifiée porte le jeton de la session de l'onglet", () => {
  it("envoie le jeton de session tant qu'il est titulaire du jeton partagé", async () => {
    writeToken("jeton-onglet");
    setSessionToken("jeton-onglet");
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);

    await request("/auth/me");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0];
    expect(init.headers.Authorization).toBe("Bearer jeton-onglet");
  });

  it("n'ajoute pas d'en-tête d'authentification hors session (connexion)", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, {}));
    vi.stubGlobal("fetch", fetchMock);

    await request("/auth/login");

    const [, init] = fetchMock.mock.calls[0];
    expect(init.headers.Authorization).toBeUndefined();
  });
});

describe("api — la session remplacée est bloquée sans utiliser le jeton de l'autre", () => {
  it("refuse une requête de A et n'utilise jamais le jeton de B", async () => {
    // Onglet A : sa session est liée à son jeton.
    writeToken("jeton-a");
    setSessionToken("jeton-a");
    // Un autre onglet B se connecte : le jeton partagé du poste est remplacé.
    writeToken("jeton-b");

    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const unauthorized = vi.fn();
    setUnauthorizedHandler(unauthorized);

    await expect(request("/mail/threads")).rejects.toBeInstanceOf(SessionReplacedError);
    // La requête n'est pas partie : le jeton de B n'est jamais utilisé par A…
    expect(fetchMock).not.toHaveBeenCalled();
    // …et le blocage de A ne déconnecte pas B (aucun signal de 401).
    expect(unauthorized).not.toHaveBeenCalled();
  });

  it("un 401 de la session courante déclenche bien le gestionnaire", async () => {
    writeToken("jeton-a");
    setSessionToken("jeton-a");
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(401, { detail: "expiré" }));
    vi.stubGlobal("fetch", fetchMock);
    const unauthorized = vi.fn();
    setUnauthorizedHandler(unauthorized);

    await expect(request("/auth/me")).rejects.toBeInstanceOf(ApiError);
    expect(unauthorized).toHaveBeenCalledTimes(1);
  });

  it("refuse aussi un dépôt de fichier sous une session remplacée", async () => {
    writeToken("jeton-a");
    setSessionToken("jeton-a");
    writeToken("jeton-b");
    const xhrCtor = vi.fn();
    class FakeXHR {
      constructor() {
        xhrCtor();
      }
    }
    vi.stubGlobal("XMLHttpRequest", FakeXHR);

    await expect(api.uploadFile("/mail/attachments", new FormData())).rejects.toBeInstanceOf(
      SessionReplacedError
    );
    // Aucune requête n'a été ouverte.
    expect(xhrCtor).not.toHaveBeenCalled();
  });

  it("currentToken() ne renvoie le jeton que tant qu'il appartient à la session", () => {
    writeToken("jeton-a");
    setSessionToken("jeton-a");
    expect(currentToken()).toBe("jeton-a");

    // Le jeton partagé change de titulaire : la session de l'onglet est remplacée.
    writeToken("jeton-b");
    expect(currentToken()).toBeNull();

    // Une nouvelle session liée reprend le jeton courant.
    setSessionToken("jeton-b");
    expect(currentToken()).toBe("jeton-b");
  });
});

describe("api — la connexion est une requête anonyme", () => {
  it("n'ajoute pas d'en-tête et n'est jamais bloquée par une session remplacée", async () => {
    // La session de l'onglet a été remplacée (le transport bloque les requêtes
    // protégées). La connexion, elle, doit pouvoir partir sans jeton.
    writeToken("jeton-b");
    setSessionToken("jeton-a");
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(401, { detail: "Identifiants invalides." }));
    vi.stubGlobal("fetch", fetchMock);
    const unauthorized = vi.fn();
    setUnauthorizedHandler(unauthorized);

    let error;
    try {
      await request("/auth/login", {
        method: "POST",
        body: { email: "chef@hotel-a.localhost", password: "mauvais" },
        anonymous: true,
      });
    } catch (caught) {
      error = caught;
    }

    // La requête est bien partie — sans `Authorization` et sans être refusée
    // localement par le remplacement de session.
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0];
    expect(init.headers.Authorization).toBeUndefined();
    expect(error).toBeInstanceOf(ApiError);
    expect(error.replaced).toBeUndefined();
    expect(error.detail).toBe("Identifiants invalides.");
    // Un échec de connexion ne déconnecte pas la session courante d'un autre onglet.
    expect(unauthorized).not.toHaveBeenCalled();
  });
});

describe("api — un 401 tardif ne ferme pas la session courante", () => {
  it("n'appelle pas le gestionnaire pour un 401 d'une session déjà remplacée", async () => {
    // Onglet A : une requête authentifiée part sous le jeton de sa session.
    writeToken("jeton-a");
    setSessionToken("jeton-a");
    let resolveFetch;
    const fetchMock = vi.fn(
      () =>
        new Promise((resolve) => {
          resolveFetch = resolve;
        })
    );
    vi.stubGlobal("fetch", fetchMock);
    const unauthorized = vi.fn();
    setUnauthorizedHandler(unauthorized);

    const pending = request("/mail/threads");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Une **nouvelle** session démarre dans le même onglet avant la réponse.
    writeToken("jeton-a2");
    setSessionToken("jeton-a2");

    // La réponse 401 (tardive) de l'ancienne session arrive : elle remonte à son
    // appelant sans fermer la session courante.
    resolveFetch(jsonResponse(401, { detail: "expiré" }));
    await expect(pending).rejects.toBeInstanceOf(ApiError);
    expect(unauthorized).not.toHaveBeenCalled();
  });
});
