import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

/**
 * Tests — retrait d'accès à la messagerie pendant une session **ouverte**.
 *
 * La synchronisation existante (réveil réseau, retour au premier plan, sondage)
 * relit les boîtes accessibles : une **boîte retirée** ferme ses fenêtres de
 * rédaction et purge ses brouillons locaux ; la perte du droit de lire la
 * messagerie (`403`) relit le profil pour rediriger vers un onglet encore
 * autorisé. Le tout **sans recharger la page** : on ne fait que réveiller la
 * synchronisation (événement « focus »), comme le ferait un retour au premier plan.
 *
 * On monte le vrai `MailProvider` (routage, état des brouillons) sur un faux
 * dépôt HTTP : les pages réelles sont remplacées par une sonde qui affiche le
 * nombre de fenêtres de rédaction ouvertes.
 */
const { apiState, auth } = vi.hoisted(() => ({
  apiState: { accounts: [], failWith: null },
  auth: { user: { id: 3, org_id: 1, org_name: "Hôtel A" }, refreshUser: null },
}));

vi.mock("../lib/api.js", () => {
  class ApiError extends Error {
    constructor(status, detail) {
      super(detail || `Erreur ${status}`);
      this.name = "ApiError";
      this.status = status;
      this.detail = detail;
    }
  }
  const api = {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    postForm: vi.fn(),
    uploadFile: vi.fn(),
    downloadBlob: vi.fn(),
  };
  return { api, ApiError, readToken: () => "jeton", uploadFile: api.uploadFile };
});

vi.mock("../auth/AuthProvider.jsx", () => ({
  useAuth: () => ({ user: auth.user, refreshUser: auth.refreshUser }),
}));

import { api, ApiError } from "../lib/api.js";
import { MailProvider, useMail } from "./MailProvider.jsx";

/** Sonde : nombre de fenêtres de rédaction ouvertes et leurs sujets. */
function Probe() {
  const { composes } = useMail();
  return (
    <div>
      <p data-testid="composes">{String(composes.length)}</p>
      {composes.map((compose) => (
        <span key={compose.id}>{compose.subject}</span>
      ))}
    </div>
  );
}

function renderMail(entry = "/messagerie/1/inbox") {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route
          path="/messagerie/:mailboxId?/:folderId?"
          element={
            <MailProvider>
              <Probe />
            </MailProvider>
          }
        />
      </Routes>
    </MemoryRouter>
  );
}

const DRAFT_STORE_KEY = "pierre.workspace.drafts";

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

beforeEach(() => {
  vi.stubGlobal("localStorage", fakeStorage());
  apiState.accounts = [{ id: 1, address: "contact@hotel-a.localhost", is_default: true }];
  apiState.failWith = null;
  auth.user = { id: 3, org_id: 1, org_name: "Hôtel A" };
  auth.refreshUser = vi.fn(() => Promise.resolve(auth.user));

  api.get.mockImplementation((path) => {
    if (path === "/mail/accounts") {
      if (apiState.failWith) return Promise.reject(new ApiError(apiState.failWith, "refus"));
      return Promise.resolve(apiState.accounts);
    }
    if (path.startsWith("/mail/folders")) return Promise.resolve([]);
    if (path.startsWith("/mail/threads")) return Promise.resolve({ total: 0, items: [] });
    if (path.startsWith("/mail/scheduled")) return Promise.resolve({ items: [] });
    return Promise.resolve(null);
  });
  api.post.mockResolvedValue({ states: {}, changed: {} });
  api.patch.mockResolvedValue({});
  api.delete.mockResolvedValue(null);
  api.postForm.mockResolvedValue({});
  api.uploadFile.mockResolvedValue({});
  api.downloadBlob.mockResolvedValue({});
  // Le flux SSE passe par `fetch` : on répond « ouvert mais vide » (aucun push).
  global.fetch = vi.fn(() => Promise.resolve({ ok: true, body: null }));

  // Une copie locale de brouillon, sur la boîte 1, prête à être reprise.
  window.localStorage.setItem(
    DRAFT_STORE_KEY,
    JSON.stringify({
      "3": {
        "compose-1": {
          id: "compose-1",
          mailboxId: 1,
          mode: "new",
          to: "",
          subject: "Brouillon en cours",
          htmlBody: "<p>coucou</p>",
          attachments: [],
          savedAt: Date.now(),
        },
      },
    })
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MailProvider — retrait d'accès pendant une session ouverte", () => {
  it("ferme la fenêtre de rédaction et purge le brouillon quand la boîte est retirée", async () => {
    renderMail();

    // Au chargement, la copie locale est reprise : une fenêtre est ouverte.
    expect(await screen.findByText("Brouillon en cours")).toBeTruthy();
    expect(screen.getByTestId("composes").textContent).toBe("1");

    // La boîte est retirée pendant la session : la synchronisation la relit.
    apiState.accounts = [];

    // « Réveil » de la synchronisation (retour au premier plan), sans reload.
    fireEvent(window, new Event("focus"));

    // La fenêtre liée à la boîte retirée se ferme…
    await waitFor(() => expect(screen.queryByText("Brouillon en cours")).toBeNull());
    expect(screen.getByTestId("composes").textContent).toBe("0");

    // …et son brouillon local est purgé (le poste peut être partagé).
    const store = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    expect(store["3"] ?? {}).toEqual({});
  });

  it("relit les droits quand l'onglet Messagerie entier est retiré (403)", async () => {
    renderMail();
    // La boîte est chargée (le brouillon repris prouve la fin du chargement) :
    // le démarrage, lui, n'a pas relu les droits.
    expect(await screen.findByText("Brouillon en cours")).toBeTruthy();
    expect(auth.refreshUser).not.toHaveBeenCalled();

    // L'accès à la messagerie est retiré : la relecture des boîtes répond 403.
    apiState.failWith = 403;

    fireEvent(window, new Event("focus"));

    // Les droits sont relus pour que les gardes de route redirigent vers un
    // onglet encore autorisé.
    await waitFor(() => expect(auth.refreshUser).toHaveBeenCalled());
  });
});
