import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

/**
 * Tests — Section 5 : page « Gérer mon hôtel » (navigateur).
 *
 * On vérifie ce que l'admin d'hôtel **voit** et **déclenche** : l'absence de
 * boîte attribuée est explicite (zéro boîte), une invitation dont l'envoi échoue
 * reste affichée fidèlement et relançable, et révoquer un accès appelle bien la
 * route serveur. Le serveur reste la source de vérité ; la page n'en est qu'une
 * représentation.
 */
const { auth, apiMock } = vi.hoisted(() => ({
  auth: { state: {} },
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}));

vi.mock("../auth/AuthProvider.jsx", () => ({ useAuth: () => auth.state }));
vi.mock("../lib/api.js", () => ({ api: apiMock }));

import HotelPage from "./HotelPage.jsx";

const DATA = {
  organization: { id: 1, name: "Hôtel A", domain: "hotel-a.localhost" },
  actor: { id: 2, email: "lea@hotel-a.localhost" },
  catalog: [
    { key: "dashboard.read", label: "Dashboard" },
    { key: "mail.read", label: "Lire les messages" },
  ],
  mailboxes: [{ id: 1, address: "contact@hotel-a.localhost" }],
  members: [
    {
      id: 3,
      email: "luca@hotel-a.localhost",
      full_name: "Luca",
      org_role: "member",
      status: "active",
      permissions: ["mail.read"],
      mailbox_ids: [1],
    },
  ],
  invitations: [],
  audit: [],
};

beforeEach(() => {
  auth.state = { isAdmin: false };
  apiMock.get.mockReset();
  apiMock.post.mockReset();
  apiMock.put.mockReset();
});

afterEach(() => {
  cleanup();
});

describe("HotelPage — zéro boîte et actions de l'admin d'hôtel", () => {
  it("affiche « Aucune boîte attribuée. » quand un collaborateur n'a aucune boîte", async () => {
    apiMock.get.mockResolvedValue({
      ...DATA,
      members: [{ ...DATA.members[0], mailbox_ids: [] }],
    });

    render(<HotelPage />);

    expect(await screen.findByText("Aucune boîte attribuée.")).toBeTruthy();
  });

  it("affiche un message dédié quand l'hôtel n'a aucune adresse à confier", async () => {
    apiMock.get.mockResolvedValue({ ...DATA, mailboxes: [], members: [] });

    render(<HotelPage />);

    expect(await screen.findByText(/Aucune boîte attribuée : cet hôtel/)).toBeTruthy();
  });

  it("affiche fidèlement une invitation déposée dans la boîte de capture", async () => {
    apiMock.get.mockResolvedValue(DATA);
    apiMock.post.mockResolvedValue({ delivery: { status: "captured", channel: "outbox" } });

    render(<HotelPage />);
    await screen.findByText("Collaborateurs");

    fireEvent.change(screen.getByPlaceholderText("reception@hotel-a.localhost"), {
      target: { value: "nouveau@hotel-a.localhost" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Envoyer l'invitation/ }));

    expect(await screen.findByText(/boîte de capture/)).toBeTruthy();
  });

  it("affiche un échec d'envoi et laisse la relance possible", async () => {
    apiMock.get.mockResolvedValue(DATA);
    apiMock.post.mockResolvedValue({
      delivery: { status: "failed", error: "relais SMTP indisponible" },
    });

    render(<HotelPage />);
    await screen.findByText("Collaborateurs");

    fireEvent.change(screen.getByPlaceholderText("reception@hotel-a.localhost"), {
      target: { value: "nouveau@hotel-a.localhost" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Envoyer l'invitation/ }));

    expect(await screen.findByText(/Envoi en échec/)).toBeTruthy();
  });

  it("révoque l'accès d'un collaborateur via la route serveur", async () => {
    apiMock.get.mockResolvedValue(DATA);
    apiMock.post.mockResolvedValue({});

    render(<HotelPage />);

    const revoke = await screen.findByRole("button", { name: /Révoquer l.accès/ });
    fireEvent.click(revoke);

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/members/3/disable")
    );
  });

  it("enregistre les droits d'un collaborateur (liste de boîtes explicite)", async () => {
    apiMock.get.mockResolvedValue(DATA);
    apiMock.put.mockResolvedValue({});

    render(<HotelPage />);

    const save = await screen.findByRole("button", { name: /Enregistrer les droits/ });
    fireEvent.click(save);

    await waitFor(() =>
      expect(apiMock.put).toHaveBeenCalledWith(
        "/hotel/members/3/access",
        expect.objectContaining({ permissions: ["mail.read"], mailbox_ids: [1] })
      )
    );
  });

  it("en Admin Pierre, transmet l'hôtel sélectionné aux trois actions", async () => {
    auth.state = { isAdmin: true };
    // L'hôtel administré (7) diffère de celui de la session : c'est bien le
    // choix explicite qui doit être transmis au serveur (`hotel_scope`).
    let status = "active";
    apiMock.get.mockImplementation((path) => {
      if (path === "/admin/organizations") {
        return Promise.resolve([{ id: 7, name: "Hôtel G", domain: "hotel-g.localhost" }]);
      }
      if (path === "/hotel?org_id=7") {
        return Promise.resolve({ ...DATA, members: [{ ...DATA.members[0], status }] });
      }
      return Promise.resolve(null);
    });
    apiMock.put.mockResolvedValue({});
    apiMock.post.mockResolvedValue({});

    const { unmount } = render(<HotelPage />);

    // 1) Enregistrer les droits.
    fireEvent.click(await screen.findByRole("button", { name: /Enregistrer les droits/ }));
    await waitFor(() =>
      expect(apiMock.put).toHaveBeenCalledWith(
        "/hotel/members/3/access?org_id=7",
        expect.objectContaining({ permissions: ["mail.read"], mailbox_ids: [1] })
      )
    );

    // 2) Révoquer l'accès.
    fireEvent.click(screen.getByRole("button", { name: /Révoquer l.accès/ }));
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/members/3/disable?org_id=7")
    );

    // 3) Réactiver un accès révoqué (le collaborateur est désormais désactivé).
    unmount();
    status = "disabled";
    render(<HotelPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Réactiver l.accès/ }));
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/members/3/enable?org_id=7")
    );
  });

  it("en admin d'hôtel, les actions restent bornées à sa session (sans paramètre d'hôtel)", async () => {
    // Le parcours de l'admin d'hôtel ne change pas : aucun `org_id` n'est ajouté.
    apiMock.get.mockResolvedValue({
      ...DATA,
      members: [{ ...DATA.members[0], status: "disabled" }],
    });
    apiMock.post.mockResolvedValue({});

    render(<HotelPage />);

    fireEvent.click(await screen.findByRole("button", { name: /Réactiver l.accès/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/members/3/enable")
    );
  });
});
