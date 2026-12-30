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

/**
 * Ouvre un onglet de l'écran. La barre d'onglets n'apparaît qu'une fois la vue
 * de l'hôtel chargée : `findByRole` attend donc l'arrivée des données.
 */
async function openTab(name) {
  fireEvent.click(await screen.findByRole("tab", { name }));
}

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
    await openTab("Invitations");

    // Parcours salarié (défaut) : prénom, nom et adresse qui reçoit le mail.
    fireEvent.change(screen.getByPlaceholderText("Camille"), { target: { value: "Camille" } });
    fireEvent.change(screen.getByPlaceholderText("Dupont"), { target: { value: "Dupont" } });
    fireEvent.change(screen.getByPlaceholderText("camille.dupont@gmail.com"), {
      target: { value: "camille.dupont@gmail.com" },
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
    await openTab("Invitations");

    fireEvent.change(screen.getByPlaceholderText("Camille"), { target: { value: "Camille" } });
    fireEvent.change(screen.getByPlaceholderText("Dupont"), { target: { value: "Dupont" } });
    fireEvent.change(screen.getByPlaceholderText("camille.dupont@gmail.com"), {
      target: { value: "camille.dupont@gmail.com" },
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

/**
 * Gestion des boîtes mail depuis « Gérer mon hôtel » (lot `feat/organization-mailboxes`).
 *
 * On vérifie ce que l'admin d'hôtel **voit** (usage « n sur q », état) et
 * **déclenche** : création sur la **seule partie locale** (le domaine est résolu
 * côté serveur), suspension, réactivation, suppression après **confirmation
 * explicite**. Le refus de quota (409) doit rester lisible.
 */
const MAILBOXES = {
  organization: { id: 1, name: "Hôtel A", domain: "hotel-a.localhost" },
  mailbox_domain: "hotel-a.localhost",
  mailboxes: [
    { id: 1, address: "contact@hotel-a.localhost", display_name: "Réception", state: "active" },
    { id: 2, address: "resa@hotel-a.localhost", display_name: "", state: "suspended" },
  ],
  usage: { used: 2, quota: 5 },
  capacity: "hotel",
};

/** `/hotel` renvoie la vue de gestion ; `/hotel/mailboxes` la liste des boîtes. */
function mockHotel(boxes = MAILBOXES) {
  apiMock.get.mockImplementation((path) => {
    if (path === "/hotel/mailboxes") return Promise.resolve(boxes);
    return Promise.resolve(DATA);
  });
}

/**
 * Met en attente **chaque** appel de la méthode donnée (`post`) et rend la main
 * sur le moment où il se termine : une action lancée **pour un hôtel** peut ainsi
 * se terminer **après** le passage à un autre hôtel.
 */
function deferMethod(name) {
  const calls = [];
  apiMock[name].mockImplementation((path, body) => {
    return new Promise((resolve, reject) => {
      calls.push({ path, body, resolve, reject });
    });
  });
  return calls;
}

describe("HotelPage — gestion des boîtes mail", () => {
  it("affiche l'usage « 2 sur 5 » et l'état de chaque boîte", async () => {
    mockHotel();

    render(<HotelPage />);
    await openTab("Boîtes mail");

    expect(await screen.findByText("2 sur 5")).toBeTruthy();
    expect(screen.getByText("Suspendue")).toBeTruthy();
  });

  it("affiche « libre-service fermé » quand le quota n'est pas réglé", async () => {
    mockHotel({ ...MAILBOXES, usage: { used: 2, quota: null } });

    render(<HotelPage />);
    await openTab("Boîtes mail");

    expect(await screen.findByText(/libre-service fermé/)).toBeTruthy();
  });

  it("crée une boîte avec la seule partie locale (domaine résolu côté serveur)", async () => {
    mockHotel();
    apiMock.post.mockResolvedValue({ id: 3, address: "compta@hotel-a.localhost" });

    render(<HotelPage />);
    await openTab("Boîtes mail");

    fireEvent.change(await screen.findByPlaceholderText("contact"), {
      target: { value: "compta" },
    });
    fireEvent.change(screen.getByPlaceholderText("Réception"), {
      target: { value: "Comptabilité" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer la boîte/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/mailboxes", {
        local_part: "compta",
        display_name: "Comptabilité",
      })
    );
  });

  it("refuse un alias invalide sous le champ sans appeler le serveur", async () => {
    mockHotel();

    render(<HotelPage />);
    await openTab("Boîtes mail");

    // Points consécutifs : refusé localement, avant tout envoi.
    fireEvent.change(await screen.findByPlaceholderText("contact"), {
      target: { value: "resa..2026" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer la boîte/ }));

    expect(await screen.findByText(/Alias invalide/)).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();
  });

  it("accepte un alias valide (minuscules, points, chiffres) et l'envoie au serveur", async () => {
    mockHotel();
    apiMock.post.mockResolvedValue({ id: 3, address: "resa.2026@hotel-a.localhost" });

    render(<HotelPage />);
    await openTab("Boîtes mail");

    fireEvent.change(await screen.findByPlaceholderText("contact"), {
      target: { value: "resa.2026" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer la boîte/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/mailboxes", {
        local_part: "resa.2026",
        display_name: "",
      })
    );
    expect(screen.queryByText(/Alias invalide/)).toBeNull();
  });

  it("affiche un refus de quota (409) lisible sans toucher aux boîtes existantes", async () => {
    mockHotel();
    apiMock.post.mockRejectedValue({
      detail: "Le nombre maximal de boîtes de cet établissement est atteint.",
    });

    render(<HotelPage />);
    await openTab("Boîtes mail");

    fireEvent.change(await screen.findByPlaceholderText("contact"), {
      target: { value: "trop" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer la boîte/ }));

    expect(await screen.findByText(/nombre maximal de boîtes/)).toBeTruthy();
    // Les boîtes existantes restent visibles (liste de gestion + cases d'attribution).
    expect(screen.getAllByText("contact@hotel-a.localhost").length).toBeGreaterThan(0);
  });

  it("suspend puis réactive une boîte via les routes serveur", async () => {
    mockHotel();
    apiMock.post.mockResolvedValue({});

    render(<HotelPage />);
    await openTab("Boîtes mail");

    fireEvent.click(await screen.findByRole("button", { name: "Suspendre" }));
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/mailboxes/1/suspend")
    );

    fireEvent.click(screen.getByRole("button", { name: "Réactiver" }));
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/mailboxes/2/reactivate")
    );
  });

  it("exige une confirmation explicite avant la suppression définitive", async () => {
    mockHotel();
    apiMock.post.mockResolvedValue({});

    render(<HotelPage />);
    await openTab("Boîtes mail");

    const deletes = await screen.findAllByRole("button", { name: "Supprimer" });
    fireEvent.click(deletes[0]);

    // L'adresse ciblée et l'impact sont affichés **avant** toute action serveur.
    expect(
      await screen.findByText(/Supprimer définitivement contact@hotel-a.localhost/)
    ).toBeTruthy();
    expect(screen.getByText(/irréversible/)).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Confirmer la suppression" }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/mailboxes/1/delete", { confirm: true })
    );
  });

  it("en Admin Pierre, borne les boîtes à l'hôtel choisi (org_id transmis)", async () => {
    auth.state = { isAdmin: true };
    apiMock.get.mockImplementation((path) => {
      if (path === "/admin/organizations") {
        return Promise.resolve([{ id: 7, name: "Hôtel G", domain: "hotel-g.localhost" }]);
      }
      if (path === "/hotel?org_id=7") return Promise.resolve(DATA);
      if (path === "/hotel/mailboxes?org_id=7") {
        return Promise.resolve({ ...MAILBOXES, mailbox_domain: "hotel-g.localhost" });
      }
      return Promise.resolve(null);
    });
    apiMock.post.mockResolvedValue({});

    render(<HotelPage />);
    await openTab("Boîtes mail");

    fireEvent.click(await screen.findByRole("button", { name: "Suspendre" }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/mailboxes/1/suspend?org_id=7")
    );
  });

  it("recharge la liste après une création en échec (502) et montre la ligne reprenable", async () => {
    // Un 502 de création peut avoir **réservé** la place : le 2ᵉ chargement
    // renvoie une boîte en `failed`, relançable depuis « Gérer mon hôtel ».
    let boxCalls = 0;
    apiMock.get.mockImplementation((path) => {
      if (path === "/hotel/mailboxes") {
        boxCalls += 1;
        if (boxCalls === 1) return Promise.resolve(MAILBOXES);
        return Promise.resolve({
          ...MAILBOXES,
          mailboxes: [
            ...MAILBOXES.mailboxes,
            {
              id: 3,
              address: "compta@hotel-a.localhost",
              display_name: "",
              state: "failed",
              last_error: "Réponse Stalwart non confirmée.",
            },
          ],
          usage: { used: 3, quota: 5 },
        });
      }
      return Promise.resolve(DATA);
    });
    apiMock.post.mockRejectedValue({
      detail: "Le serveur de messagerie n'a pas confirmé la création.",
    });

    render(<HotelPage />);
    await openTab("Boîtes mail");

    fireEvent.change(await screen.findByPlaceholderText("contact"), {
      target: { value: "compta" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer la boîte/ }));

    expect(await screen.findByText(/n'a pas confirmé la création/)).toBeTruthy();
    expect(await screen.findByText("3 sur 5")).toBeTruthy();
    expect(boxCalls).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("Échec — à relancer")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Relancer" })).toBeTruthy();
  });

  it("affiche une suspension en attente et la relance via la route suspend", async () => {
    mockHotel({
      ...MAILBOXES,
      mailboxes: [
        ...MAILBOXES.mailboxes,
        { id: 3, address: "attente@hotel-a.localhost", display_name: "", state: "suspending" },
      ],
    });
    apiMock.post.mockResolvedValue({});

    render(<HotelPage />);
    await openTab("Boîtes mail");

    expect(await screen.findByText("Suspension en cours")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Relancer" }));

    // La relance rappelle Stalwart sans remettre la boîte en service.
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/hotel/mailboxes/3/suspend")
    );
  });

  it("ignore le retour tardif d'une action boîte après un changement d'hôtel (admin Pierre)", async () => {
    auth.state = { isAdmin: true };
    apiMock.get.mockImplementation((path) => {
      if (path === "/admin/organizations") {
        return Promise.resolve([
          { id: 7, name: "Hôtel G", domain: "hotel-g.localhost" },
          { id: 8, name: "Hôtel H", domain: "hotel-h.localhost" },
        ]);
      }
      if (path === "/hotel?org_id=7" || path === "/hotel?org_id=8") {
        return Promise.resolve(DATA);
      }
      if (path === "/hotel/mailboxes?org_id=7") {
        return Promise.resolve({ ...MAILBOXES, mailbox_domain: "hotel-g.localhost" });
      }
      if (path === "/hotel/mailboxes?org_id=8") {
        return Promise.resolve({
          ...MAILBOXES,
          mailbox_domain: "hotel-h.localhost",
          mailboxes: [],
          usage: { used: 0, quota: null },
        });
      }
      return Promise.resolve(null);
    });
    const posts = deferMethod("post");

    render(<HotelPage />);
    await openTab("Boîtes mail");

    // Action lancée pour l'hôtel G : elle reste **en vol**.
    fireEvent.click(await screen.findByRole("button", { name: "Suspendre" }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].path).toBe("/hotel/mailboxes/1/suspend?org_id=7");

    // Bascule sur l'hôtel H avant que l'action de G ne réponde.
    fireEvent.change(screen.getByRole("combobox", { name: "Hôtel administré" }), {
      target: { value: "8" },
    });
    expect(await screen.findByText("Aucune boîte pour le moment.")).toBeTruthy();

    // La réponse de G arrive alors que H est affiché : elle ne doit **rien** salir.
    posts[0].resolve({});
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByText("Boîte suspendue.")).toBeNull();
    expect(screen.getByText("Aucune boîte pour le moment.")).toBeTruthy();
  });
});

/**
 * Invitations au Workspace (lot `feat/hotel-staff-invitations`).
 *
 * Deux parcours distincts : **salarié** (identifiant de connexion proposé à
 * partir du prénom et du nom, invitation reçue sur l'adresse indiquée) et
 * **collaborateur externe** (destination et identifiant confondus, durée d'accès
 * positive). L'onglet est ouvert explicitement : il n'est pas celui par défaut.
 */
describe("HotelPage — invitations Workspace (salarié / externe)", () => {
  it("propose un identifiant de connexion et l'adresse qui recevra le mail (accents, nom composé)", async () => {
    apiMock.get.mockResolvedValue(DATA);

    render(<HotelPage />);
    await openTab("Invitations");

    fireEvent.change(screen.getByPlaceholderText("Camille"), { target: { value: "Léa" } });
    fireEvent.change(screen.getByPlaceholderText("Dupont"), { target: { value: "Le Gall" } });
    fireEvent.change(screen.getByPlaceholderText("camille.dupont@gmail.com"), {
      target: { value: "lea.le-gall@gmail.com" },
    });

    // Identifiant résolu localement (accents + nom composé), suffixé du domaine.
    expect(screen.getByPlaceholderText("lea.le-gall")).toBeTruthy();
    expect(screen.getByText("@hotel-a.localhost")).toBeTruthy();
    expect(screen.getByDisplayValue("lea.le-gall@gmail.com")).toBeTruthy();
  });

  it("envoie une invitation externe avec une durée positive", async () => {
    apiMock.get.mockResolvedValue(DATA);
    apiMock.post.mockResolvedValue({ delivery: { status: "captured", channel: "outbox" } });

    render(<HotelPage />);
    await openTab("Invitations");

    fireEvent.click(screen.getByRole("radio", { name: "Collaborateur externe" }));
    fireEvent.change(screen.getByPlaceholderText("collaborateur@exemple.com"), {
      target: { value: "prestataire@exemple.com" },
    });
    fireEvent.change(screen.getAllByPlaceholderText("0")[0], { target: { value: "30" } });

    // Destination et identifiant coïncident pour un externe.
    expect(screen.getByDisplayValue("prestataire@exemple.com")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Envoyer l'invitation/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith(
        "/hotel/invitations",
        expect.objectContaining({
          kind: "external",
          email: "prestataire@exemple.com",
          duration_days: 30,
        })
      )
    );
  });

  it("affiche la date de fin d'accès d'un collaborateur externe", async () => {
    apiMock.get.mockResolvedValue({
      ...DATA,
      members: [{ ...DATA.members[0], access_expires_at: "2027-03-15T00:00:00Z" }],
    });

    render(<HotelPage />);

    expect(await screen.findByText(/Accès jusqu'au/)).toBeTruthy();
  });
});
