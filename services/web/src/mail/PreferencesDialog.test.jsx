import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

/**
 * Tests — réglage de la **photo de signature** dans les réglages d'adresse.
 *
 * Le champ de référence Drive n'est proposé que pour une boîte **éligible**
 * (organisation interne) : un hôtel client ne le voit pas et ne peut donc pas le
 * modifier. Pour une boîte éligible, enregistrer transmet la référence au
 * serveur (`PATCH …/settings`, sous `mail.manage`).
 *
 * On monte le vrai `MailProvider` sur un faux dépôt HTTP et le vrai
 * `PreferencesDialog`.
 */
const { apiState, auth } = vi.hoisted(() => ({
  apiState: { accounts: [], failWith: null },
  auth: { user: { id: 3, org_id: 1, org_name: "Pierre" }, refreshUser: null },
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
    put: vi.fn(),
    postForm: vi.fn(),
    uploadFile: vi.fn(),
    downloadBlob: vi.fn(),
  };
  return { api, ApiError, readToken: () => "jeton", uploadFile: api.uploadFile, downloadBlob: api.downloadBlob };
});

vi.mock("../auth/AuthProvider.jsx", () => ({
  useAuth: () => ({ user: auth.user, refreshUser: auth.refreshUser }),
}));

import { api } from "../lib/api.js";
import { MailProvider } from "./MailProvider.jsx";
import PreferencesDialog from "./PreferencesDialog.jsx";

function prefsTree() {
  return (
    <MemoryRouter initialEntries={["/messagerie/1/inbox"]}>
      <Routes>
        <Route
          path="/messagerie/:mailboxId?/:folderId?"
          element={
            <MailProvider>
              <PreferencesDialog onClose={() => {}} />
            </MailProvider>
          }
        />
      </Routes>
    </MemoryRouter>
  );
}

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
  apiState.accounts = [];
  apiState.failWith = null;
  auth.refreshUser = vi.fn(() => Promise.resolve(auth.user));

  api.get.mockImplementation((path) => {
    if (path === "/mail/accounts") {
      if (apiState.failWith) return Promise.reject(new Error("refus"));
      return Promise.resolve(apiState.accounts);
    }
    if (path.startsWith("/mail/folders")) return Promise.resolve([]);
    if (path.startsWith("/mail/threads")) return Promise.resolve({ total: 0, items: [] });
    if (path.startsWith("/mail/scheduled")) return Promise.resolve({ items: [] });
    return Promise.resolve(null);
  });
  api.patch.mockResolvedValue({});
  api.post.mockResolvedValue({ states: {}, changed: {} });
  // Le flux SSE passe par `fetch` : on répond « ouvert mais vide » (aucun push).
  global.fetch = vi.fn(() => Promise.resolve({ ok: true, body: null }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("PreferencesDialog — photo de signature (référence Drive)", () => {
  it("propose le champ uniquement pour une boîte éligible, jamais pour un hôtel client", async () => {
    apiState.accounts = [
      {
        id: 1,
        address: "dany@hotel-a.localhost",
        display_name: "Dany",
        is_default: true,
        signature_html: "<strong>Dany</strong>",
        signature_photo: { eligible: true, file_id: "drive-dany" },
      },
      {
        id: 2,
        address: "contact@hotel-client.localhost",
        display_name: "Réception",
        signature_html: "<strong>Réception</strong>",
        // Hôtel client : l'organisation n'ouvre pas la photo de signature.
        signature_photo: { eligible: false },
      },
    ];

    render(prefsTree());

    // Boîte interne : le champ de référence Drive est présent, prérempli.
    const field = await screen.findByLabelText("Photo de signature de dany@hotel-a.localhost");
    expect(field.value).toBe("drive-dany");

    // Hôtel client : aucun champ photo — le réglage est absent.
    expect(
      screen.queryByLabelText("Photo de signature de contact@hotel-client.localhost")
    ).toBeNull();
  });

  it("enregistre la référence Drive via PATCH …/settings pour une boîte éligible", async () => {
    apiState.accounts = [
      {
        id: 1,
        address: "dany@hotel-a.localhost",
        display_name: "Dany",
        is_default: true,
        signature_html: "<strong>Dany</strong>",
        signature_photo: { eligible: true, file_id: "drive-dany" },
      },
    ];

    render(prefsTree());
    const field = await screen.findByLabelText("Photo de signature de dany@hotel-a.localhost");

    // Saisie d'une nouvelle référence, puis enregistrement du formulaire.
    fireEvent.change(field, { target: { value: "drive-nouvelle" } });
    const form = field.closest("form");
    fireEvent.submit(form);

    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith(
        "/mail/accounts/1/settings",
        expect.objectContaining({ signature_photo_file_id: "drive-nouvelle" })
      )
    );
  });

  it("un champ vidé envoie une référence vide (retrait de la photo)", async () => {
    apiState.accounts = [
      {
        id: 1,
        address: "dany@hotel-a.localhost",
        display_name: "Dany",
        is_default: true,
        signature_html: "<strong>Dany</strong>",
        signature_photo: { eligible: true, file_id: "drive-dany" },
      },
    ];

    render(prefsTree());
    const field = await screen.findByLabelText("Photo de signature de dany@hotel-a.localhost");

    fireEvent.change(field, { target: { value: "" } });
    const form = field.closest("form");
    fireEvent.submit(form);

    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith(
        "/mail/accounts/1/settings",
        expect.objectContaining({ signature_photo_file_id: "" })
      )
    );
  });
});
