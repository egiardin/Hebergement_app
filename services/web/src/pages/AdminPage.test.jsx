import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

/**
 * Tests — console Administration Pierre (navigateur).
 *
 * On vérifie ce que Pierre **voit** et **déclenche** : création et modification
 * d'une organisation, archivage **réversible** / réactivation, invitation du
 * **premier admin**. Le serveur reste la source de vérité (gardes `admin.global`,
 * protection du dernier admin, domaine en doublon) ; la page n'en est qu'une
 * représentation, elle nomme donc les bonnes routes et ne fabrique rien.
 */
const { auth, apiMock } = vi.hoisted(() => ({
  auth: { state: {} },
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}));

vi.mock("../auth/AuthProvider.jsx", () => ({ useAuth: () => auth.state }));
vi.mock("../lib/api.js", () => ({ api: apiMock }));

import AdminPage from "./AdminPage.jsx";

const ORGS = [
  {
    id: 1,
    name: "Hôtel A",
    domain: "hotel-a.localhost",
    plan: "heberge",
    status: "active",
    archived_at: null,
    mailbox_count: 3,
    hits_7d: 30,
  },
  {
    id: 2,
    name: "Pierre",
    domain: "pierre-ai.fr",
    plan: "analyse",
    status: "archived",
    archived_at: "2026-12-20T00:00:00Z",
    mailbox_count: 0,
    hits_7d: 0,
  },
];

const ACCESS = {
  organization: { id: 1, name: "Hôtel A", domain: "hotel-a.localhost" },
  mailboxes: [{ id: 1, address: "contact@hotel-a.localhost", display_name: "Réception" }],
  users: [],
};

function mockList(orgs) {
  apiMock.get.mockImplementation((path) => {
    if (path === "/admin/organizations") return Promise.resolve(orgs);
    if (path === "/admin/organizations/1/access") return Promise.resolve(ACCESS);
    return Promise.resolve(null);
  });
}

beforeEach(() => {
  auth.state = { isAdmin: true, ready: true };
  apiMock.get.mockReset();
  apiMock.post.mockReset();
  apiMock.put.mockReset();
  mockList(ORGS);
});

afterEach(() => {
  cleanup();
});

describe("AdminPage — console Administration Pierre", () => {
  it("crée une organisation via la route serveur", async () => {
    apiMock.post.mockResolvedValue({});
    render(<AdminPage />);
    await screen.findByText("Organisations");

    fireEvent.change(screen.getByPlaceholderText("Pierre"), {
      target: { value: "Nouveau Client" },
    });
    fireEvent.change(screen.getByPlaceholderText("pierre-ai.fr"), {
      target: { value: "nouveau.example.fr" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer l'organisation/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations", {
        name: "Nouveau Client",
        domain: "nouveau.example.fr",
        plan: "heberge",
      })
    );
  });

  it("modifie une organisation (nom, domaine, formule)", async () => {
    apiMock.put.mockResolvedValue({});
    render(<AdminPage />);
    await screen.findByText("Organisations");

    fireEvent.click(screen.getAllByRole("button", { name: "Modifier" })[0]);
    fireEvent.change(screen.getByDisplayValue("Hôtel A"), {
      target: { value: "Hôtel A (rénové)" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Enregistrer" }));

    await waitFor(() =>
      expect(apiMock.put).toHaveBeenCalledWith("/admin/organizations/1", {
        name: "Hôtel A (rénové)",
        domain: "hotel-a.localhost",
        plan: "heberge",
      })
    );
  });

  it("affiche l'état de chaque organisation", async () => {
    render(<AdminPage />);
    await screen.findByText("Organisations");

    expect(await screen.findByText("Active")).toBeTruthy();
    expect(screen.getByText("Archivée")).toBeTruthy();
  });

  it("archive une organisation (réversible, rien n'est supprimé)", async () => {
    apiMock.post.mockResolvedValue({});
    render(<AdminPage />);
    await screen.findByText("Organisations");

    fireEvent.click(screen.getByRole("button", { name: "Archiver" }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations/1/archive")
    );
  });

  it("réactive une organisation archivée", async () => {
    mockList([{ ...ORGS[0], status: "archived" }]);
    apiMock.post.mockResolvedValue({});
    render(<AdminPage />);
    await screen.findByText("Archivée");

    fireEvent.click(screen.getByRole("button", { name: "Réactiver" }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations/1/reactivate")
    );
  });

  it("invite le premier admin et montre le lien une seule fois", async () => {
    apiMock.post.mockResolvedValue({
      id: 5,
      email: "patron@hotel-a.localhost",
      org_role: "admin",
      state: "pending",
      delivery: { status: "captured", channel: "outbox" },
      invitation_url: "http://localhost:5173/invitation/jeton-secret",
    });
    render(<AdminPage />);
    await screen.findByText("Organisations");

    fireEvent.change(screen.getByPlaceholderText("direction@hotel-a.localhost"), {
      target: { value: "patron@hotel-a.localhost" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Envoyer l'invitation/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations/1/invitations", {
        email: "patron@hotel-a.localhost",
        full_name: "",
      })
    );
    expect(await screen.findByText(/http:\/\/localhost:5173\/invitation\/jeton-secret/)).toBeTruthy();
  });

  it("interdit d'inviter une organisation archivée", async () => {
    mockList([{ ...ORGS[0], status: "archived" }]);
    render(<AdminPage />);
    await screen.findByText("Archivée");

    expect(await screen.findByText(/réactive-la avant d.inviter/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Envoyer l'invitation/ })).toBeNull();
  });
});
