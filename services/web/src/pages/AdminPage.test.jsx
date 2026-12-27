import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
  catalog: [
    { key: "dashboard.read", label: "Consulter le Dashboard" },
    { key: "mail.read", label: "Lire les messages" },
  ],
  permission_labels: {
    "dashboard.read": "Consulter le Dashboard",
    "mail.read": "Lire les messages",
  },
  users: [
    {
      id: 40,
      email: "membre@hotel-a.localhost",
      full_name: "Membre",
      org_role: "member",
      status: "active",
      permissions: ["dashboard.read"],
      mailbox_ids: [1],
      effective_permissions: ["dashboard.read"],
    },
    {
      id: 41,
      email: "patron@hotel-a.localhost",
      full_name: "Patron",
      org_role: "admin",
      status: "active",
      permissions: [],
      mailbox_ids: [],
      effective_permissions: ["dashboard.read", "mail.read"],
    },
  ],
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

  it("invite le premier admin et n'affiche que le statut d'envoi", async () => {
    apiMock.post.mockResolvedValue({
      id: 5,
      email: "patron@hotel-a.localhost",
      org_role: "admin",
      state: "pending",
      delivery: { status: "captured", channel: "outbox" },
    });
    render(<AdminPage />);
    await screen.findByText("Organisations");

    const section = (await screen.findByText("Inviter le premier admin de Hôtel A")).closest(
      "section"
    );
    fireEvent.change(screen.getByPlaceholderText("direction@hotel-a.localhost"), {
      target: { value: "patron@hotel-a.localhost" },
    });
    fireEvent.click(within(section).getByRole("button", { name: /Envoyer l'invitation/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations/1/invitations", {
        email: "patron@hotel-a.localhost",
        full_name: "",
      })
    );
    // L'opérateur ne voit que le statut d'envoi : ni jeton, ni lien d'activation.
    expect(await within(section).findByText(/Déposée dans la boîte de capture/)).toBeTruthy();
    expect(within(section).queryByText(/invitation\//)).toBeNull();
  });

  it("interdit d'inviter une organisation archivée", async () => {
    mockList([{ ...ORGS[0], status: "archived" }]);
    render(<AdminPage />);
    await screen.findByText("Archivée");

    const section = (await screen.findByText(/réactive-la avant d.inviter/)).closest("section");
    expect(within(section).queryByRole("button", { name: /Envoyer l'invitation/ })).toBeNull();
  });

  it("enregistre les permissions et les boîtes d'un membre", async () => {
    apiMock.put.mockResolvedValue({});
    render(<AdminPage />);
    const logins = (await screen.findByText("Logins et accès")).closest("section");

    // Membre : dashboard.read coché, mail.read non coché, une boîte rattachée.
    fireEvent.click(within(logins).getByRole("checkbox", { name: "Consulter le Dashboard" }));
    fireEvent.click(within(logins).getByRole("checkbox", { name: "Lire les messages" }));
    fireEvent.click(within(logins).getByRole("checkbox", { name: "contact@hotel-a.localhost" }));
    fireEvent.click(within(logins).getByRole("button", { name: "Enregistrer les droits" }));

    await waitFor(() =>
      expect(apiMock.put).toHaveBeenCalledWith("/admin/users/40/access", {
        permissions: ["mail.read"],
        mailbox_ids: [],
      })
    );
  });

  it("affiche les droits dérivés du rôle admin au lieu d'un éditeur", async () => {
    render(<AdminPage />);
    const logins = (await screen.findByText("Logins et accès")).closest("section");

    // Le patron (admin d'hôtel) : droits lisibles, aucune case à cocher.
    expect(within(logins).getByText("Droits dérivés du rôle admin :")).toBeTruthy();
    expect(within(logins).getByText("Consulter le Dashboard, Lire les messages")).toBeTruthy();
    // Seul le membre expose des cases : 2 permissions + 1 boîte.
    expect(within(logins).getAllByRole("checkbox")).toHaveLength(3);
  });
});
