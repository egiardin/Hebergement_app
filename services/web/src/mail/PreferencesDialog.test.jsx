import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

/**
 * Tests — **photo de signature** dans les réglages d'adresse.
 *
 * La photo s'**ajoute**, se **remplace** ou se **retire** depuis l'ordinateur :
 * le navigateur n'envoie que le fichier (`POST` / `DELETE …/signature-photo`) et
 * l'API choisit seule le dossier Drive — aucun identifiant Drive n'est transmis.
 * Le réglage n'apparaît que pour une boîte **éligible** (`mail.manage` + accès à
 * la boîte) : un hôtel client ne le voit pas. L'aperçu est chargé par la
 * **session** (`api.downloadBlob`, jamais un `src` nu qui renverrait un 401).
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

/** Boîte **éligible** (équipe Pierre) portant éventuellement une photo active. */
function eligibleAccount(id, address, fileId) {
  return {
    id,
    address,
    display_name: address.split("@")[0],
    signature_html: "<p>Cordialement</p>",
    signature_photo: { eligible: true, file_id: fileId || null },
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
  api.delete.mockResolvedValue(null);
  api.uploadFile.mockResolvedValue({ file_id: "drive-nouvelle", preview_url: null });
  // L'aperçu est récupéré par la session : on renvoie un blob puis on l'expose
  // en URL d'objet (jsdom ne fournit ni `createObjectURL` ni `revokeObjectURL`).
  api.downloadBlob.mockResolvedValue({ blob: new Blob(["png"], { type: "image/png" }) });
  globalThis.URL.createObjectURL = vi.fn(() => "blob:apercu");
  globalThis.URL.revokeObjectURL = vi.fn();
  // Le flux SSE passe par `fetch` : on répond « ouvert mais vide » (aucun push).
  global.fetch = vi.fn(() => Promise.resolve({ ok: true, body: null }));
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe("PreferencesDialog — photo de signature (ordinateur → Drive)", () => {
  it("n'affiche le réglage que pour une boîte éligible et charge l'aperçu par la session", async () => {
    apiState.accounts = [
      eligibleAccount(1, "dany@hotel-a.localhost", "drive-dany"),
      {
        id: 2,
        address: "contact@hotel-client.localhost",
        display_name: "Réception",
        signature_html: "<p>Réception</p>",
        // Hôtel client : l'organisation n'ouvre pas la photo de signature.
        signature_photo: { eligible: false },
      },
    ];

    render(prefsTree());

    const input = await screen.findByLabelText("Photo de signature de dany@hotel-a.localhost");
    expect(input.type).toBe("file");

    // L'aperçu part d'une requête **authentifiée** : le blob est posé en URL
    // d'objet, jamais un `src` direct vers l'API (qui donnerait un 401).
    await waitFor(() =>
      expect(api.downloadBlob).toHaveBeenCalledWith("/mail/accounts/1/signature-photo")
    );
    const preview = await screen.findByAltText("Aperçu de la photo de signature");
    expect(preview.getAttribute("src")).toBe("blob:apercu");

    // Hôtel client : aucun réglage photo — il est absent du formulaire.
    expect(
      screen.queryByLabelText("Photo de signature de contact@hotel-client.localhost")
    ).toBeNull();
  });

  it("ajoute ou remplace la photo depuis l'ordinateur (dépôt multipart, sans identifiant Drive)", async () => {
    apiState.accounts = [eligibleAccount(1, "dany@hotel-a.localhost", "drive-ancienne")];

    render(prefsTree());
    const input = await screen.findByLabelText("Photo de signature de dany@hotel-a.localhost");

    const file = new File(["png"], "photo.png", { type: "image/png" });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() =>
      expect(api.uploadFile).toHaveBeenCalledWith(
        "/mail/accounts/1/signature-photo",
        expect.any(FormData)
      )
    );
    // Seul le fichier est transmis : l'API choisit le dossier Drive elle-même.
    const sent = api.uploadFile.mock.calls[0][1].get("file");
    expect(sent.name).toBe("photo.png");
    expect(sent.type).toBe("image/png");
    // Une photo reste active : le bouton « Retirer » est proposé.
    expect(await screen.findByRole("button", { name: "Retirer" })).toBeTruthy();
  });

  it("retire la photo active (l'original part à la corbeille)", async () => {
    apiState.accounts = [eligibleAccount(1, "dany@hotel-a.localhost", "drive-dany")];

    render(prefsTree());
    const remove = await screen.findByRole("button", { name: "Retirer" });
    fireEvent.click(remove);

    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith("/mail/accounts/1/signature-photo")
    );
  });

  it("conserve l'ancienne photo et signale l'échec si le remplacement échoue", async () => {
    apiState.accounts = [eligibleAccount(1, "dany@hotel-a.localhost", "drive-ancienne")];
    api.uploadFile.mockRejectedValueOnce(
      Object.assign(new Error("refus"), { detail: "Photo refusée par le serveur." })
    );

    render(prefsTree());
    const input = await screen.findByLabelText("Photo de signature de dany@hotel-a.localhost");

    const file = new File(["png"], "photo.png", { type: "image/png" });
    fireEvent.change(input, { target: { files: [file] } });

    // L'échec est signalé et l'ancienne photo reste active (bouton « Retirer »).
    expect(await screen.findByText("Photo refusée par le serveur.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retirer" })).toBeTruthy();
    expect(api.delete).not.toHaveBeenCalled();
  });
});
