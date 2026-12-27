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

// Accès de l'organisation B (org 2) : un seul login, aucune boîte — de quoi
// distinguer sans ambiguïté les deux établissements.
const ACCESS_B = {
  organization: { id: 2, name: "Pierre", domain: "pierre-ai.fr" },
  mailboxes: [],
  catalog: ACCESS.catalog,
  permission_labels: ACCESS.permission_labels,
  users: [
    {
      id: 90,
      email: "equipe@pierre-ai.fr",
      full_name: "Équipe Pierre",
      org_role: "member",
      status: "active",
      permissions: [],
      mailbox_ids: [],
      effective_permissions: [],
    },
  ],
};

function mockList(orgs) {
  apiMock.get.mockImplementation((path) => {
    if (path === "/admin/organizations") return Promise.resolve(orgs);
    if (path === "/admin/organizations/1/access") return Promise.resolve(ACCESS);
    if (path === "/admin/organizations/2/access") return Promise.resolve(ACCESS_B);
    return Promise.resolve(null);
  });
}

/**
 * Met en attente **chaque** demande d'accès et rend la main sur l'ordre d'arrivée
 * des réponses : c'est la seule façon de rejouer une sélection A → B → A dont les
 * réponses reviennent dans le désordre.
 */
function deferAccess() {
  const pending = { 1: [], 2: [] };
  apiMock.get.mockImplementation((path) => {
    if (path === "/admin/organizations") return Promise.resolve(ORGS);
    const match = path.match(/\/admin\/organizations\/(\d+)\/access$/);
    if (!match) return Promise.resolve(null);
    const id = Number(match[1]);
    return new Promise((resolve, reject) => {
      pending[id].push({ resolve, reject });
    });
  });
  return pending;
}

/**
 * Met en attente **chaque** appel de la méthode donnée (`put`/`post`) et rend la
 * main sur le moment où il se termine : une action lancée **pour A** peut ainsi
 * se terminer **après** le passage à B.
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

const orgSelector = () => screen.getByRole("combobox", { name: "Organisation" });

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

  it("n'expose les accès que de l'organisation sélectionnée (réponses décalées A → B → A)", async () => {
    const pending = deferAccess();
    render(<AdminPage />);
    await screen.findByText("Organisations");

    // Chargement initial de A : on le résout.
    await waitFor(() => expect(pending[1]).toHaveLength(1));
    pending[1][0].resolve(ACCESS);
    expect(await screen.findByText("membre@hotel-a.localhost")).toBeTruthy();
    const loginsA = screen.getByText("Logins et accès").closest("section");
    expect(within(loginsA).getByRole("button", { name: "Enregistrer les droits" })).toBeTruthy();

    // On sélectionne B (réponse lente) : les accès de A ne doivent **plus** être
    // visibles ni modifiables pendant le chargement du bon établissement.
    fireEvent.change(orgSelector(), { target: { value: "2" } });
    expect(await screen.findByText("Chargement des accès…")).toBeTruthy();
    expect(screen.queryByText("membre@hotel-a.localhost")).toBeNull();
    expect(screen.queryByRole("button", { name: "Enregistrer les droits" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: /Rôle d'hôtel/ })).toBeNull();

    // Retour sur A avant que B ne réponde : nouvelle demande pour A.
    fireEvent.change(orgSelector(), { target: { value: "1" } });
    await waitFor(() => expect(pending[1]).toHaveLength(2));
    pending[1][1].resolve(ACCESS);
    expect(await screen.findByText("membre@hotel-a.localhost")).toBeTruthy();

    // La réponse **tardive** de B (sélection abandonnée) arrive ensuite : ignorée.
    pending[2][0].resolve(ACCESS_B);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByText("membre@hotel-a.localhost")).toBeTruthy();
    expect(screen.queryByText("equipe@pierre-ai.fr")).toBeNull();
  });

  it("ignore l'erreur tardive d'une sélection abandonnée", async () => {
    const pending = deferAccess();
    render(<AdminPage />);
    await screen.findByText("Organisations");
    await waitFor(() => expect(pending[1]).toHaveLength(1));

    // On abandonne A pour B, puis la demande de A échoue (tardivement).
    fireEvent.change(orgSelector(), { target: { value: "2" } });
    pending[1][0].reject({ detail: "Accès de A indisponibles" });
    await new Promise((resolve) => setTimeout(resolve, 0));
    // L'erreur d'une sélection abandonnée ne s'affiche pas.
    expect(screen.queryByText("Accès de A indisponibles")).toBeNull();

    // La réponse de B, elle, s'affiche normalement.
    pending[2][0].resolve(ACCESS_B);
    expect(await screen.findByText("equipe@pierre-ai.fr")).toBeTruthy();
  });

  it("ignore le retour d'une sauvegarde de A terminée après le passage à B", async () => {
    const saves = deferMethod("put");
    render(<AdminPage />);
    const loginsA = (await screen.findByText("Logins et accès")).closest("section");

    // Sauvegarde lancée pour A : elle reste **en vol**.
    fireEvent.click(within(loginsA).getByRole("checkbox", { name: "Lire les messages" }));
    fireEvent.click(within(loginsA).getByRole("button", { name: "Enregistrer les droits" }));
    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0].path).toBe("/admin/users/40/access");

    // On passe à B : ses accès se chargent normalement.
    fireEvent.change(orgSelector(), { target: { value: "2" } });
    expect(await screen.findByText("equipe@pierre-ai.fr")).toBeTruthy();
    const getCalls = apiMock.get.mock.calls.length;

    // La sauvegarde de A se termine **alors que B est affiché**.
    saves[0].resolve({ id: 40 });
    await new Promise((resolve) => setTimeout(resolve, 0));

    // Ni rechargement de A, ni message : l'écran de B reste **intact**.
    expect(apiMock.get.mock.calls.length).toBe(getCalls);
    expect(screen.getByText("equipe@pierre-ai.fr")).toBeTruthy();
    expect(screen.queryByText("membre@hotel-a.localhost")).toBeNull();
    expect(screen.queryByText("Accès enregistrés.")).toBeNull();

    // B reste **utilisable** : on peut enregistrer les droits de son membre.
    const loginsB = screen.getByText("Logins et accès").closest("section");
    fireEvent.click(within(loginsB).getByRole("button", { name: "Enregistrer les droits" }));
    await waitFor(() => expect(saves).toHaveLength(2));
    expect(saves[1].path).toBe("/admin/users/90/access");
  });

  it("ignore l'échec d'une sauvegarde de A terminée après le passage à B", async () => {
    const saves = deferMethod("put");
    render(<AdminPage />);
    const loginsA = (await screen.findByText("Logins et accès")).closest("section");

    fireEvent.click(within(loginsA).getByRole("button", { name: "Enregistrer les droits" }));
    await waitFor(() => expect(saves).toHaveLength(1));

    fireEvent.change(orgSelector(), { target: { value: "2" } });
    expect(await screen.findByText("equipe@pierre-ai.fr")).toBeTruthy();

    // L'échec de A arrive alors que B est affiché : il ne doit **rien** salir.
    saves[0].reject({ detail: "Enregistrement impossible pour A" });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByText("Enregistrement impossible pour A")).toBeNull();
    expect(screen.getByText("equipe@pierre-ai.fr")).toBeTruthy();
  });

  it("ignore un changement de rôle de A terminé après le passage à B", async () => {
    const saves = deferMethod("put");
    render(<AdminPage />);
    const loginsA = (await screen.findByText("Logins et accès")).closest("section");

    fireEvent.change(within(loginsA).getByRole("combobox", { name: "Rôle d'hôtel de Membre" }), {
      target: { value: "admin" },
    });
    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0].path).toBe("/admin/users/40/org-role");

    fireEvent.change(orgSelector(), { target: { value: "2" } });
    expect(await screen.findByText("equipe@pierre-ai.fr")).toBeTruthy();

    saves[0].resolve({ id: 40 });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByText("Accès enregistrés.")).toBeNull();
    expect(screen.getByText("equipe@pierre-ai.fr")).toBeTruthy();
  });

  it("ignore une invitation lancée pour A terminée après le passage à B", async () => {
    const invites = deferMethod("post");
    render(<AdminPage />);
    await screen.findByText("Organisations");

    const sectionA = (await screen.findByText("Inviter le premier admin de Hôtel A")).closest(
      "section"
    );
    fireEvent.change(screen.getByPlaceholderText("direction@hotel-a.localhost"), {
      target: { value: "patron@hotel-a.localhost" },
    });
    fireEvent.click(within(sectionA).getByRole("button", { name: /Envoyer l'invitation/ }));
    await waitFor(() => expect(invites).toHaveLength(1));
    expect(invites[0].path).toBe("/admin/organizations/1/invitations");

    // On passe à B : la section d'invitation devient celle de Pierre.
    fireEvent.change(orgSelector(), { target: { value: "2" } });
    expect(await screen.findByText("Inviter le premier admin de Pierre")).toBeTruthy();

    // L'invitation de A se termine : rien ne doit s'afficher sous B.
    invites[0].resolve({
      id: 7,
      email: "patron@hotel-a.localhost",
      org_role: "admin",
      state: "pending",
      delivery: { status: "captured", channel: "outbox" },
    });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByText("Invitation envoyée.")).toBeNull();
    const sectionB = screen.getByText("Inviter le premier admin de Pierre").closest("section");
    expect(within(sectionB).queryByText(/patron@hotel-a.localhost/)).toBeNull();
    expect(within(sectionB).queryByText(/Déposée dans la boîte de capture/)).toBeNull();
  });
});

/**
 * Gestion des boîtes mail depuis la console Pierre (lot `feat/organization-mailboxes`).
 *
 * Pierre voit l'**usage** « n sur q » et l'**état** de chaque boîte, crée
 * au-delà du quota (capacité `platform`), **règle le quota** (lui seul) et
 * supprime après **confirmation explicite**. Les routes portent l'organisation.
 */
const BOXES = {
  organization: { id: 1, name: "Hôtel A", domain: "hotel-a.localhost" },
  mailbox_domain: "hotel-a.localhost",
  mailboxes: [
    { id: 1, address: "contact@hotel-a.localhost", display_name: "Réception", state: "active" },
    { id: 2, address: "resa@hotel-a.localhost", display_name: "", state: "suspended" },
  ],
  usage: { used: 2, quota: 5 },
  capacity: "platform",
};

/** Réponses de la console : organisations, accès, puis boîtes de l'organisation 1. */
function mockWithBoxes(boxes = BOXES) {
  apiMock.get.mockImplementation((path) => {
    if (path === "/admin/organizations") return Promise.resolve(ORGS);
    if (path === "/admin/organizations/1/access") return Promise.resolve(ACCESS);
    if (path === "/admin/organizations/2/access") return Promise.resolve(ACCESS_B);
    if (path === "/admin/organizations/1/mailboxes") return Promise.resolve(boxes);
    if (path === "/admin/organizations/2/mailboxes") {
      return Promise.resolve({
        ...boxes,
        organization: { id: 2, name: "Pierre", domain: "pierre-ai.fr" },
        mailboxes: [],
        usage: { used: 0, quota: null },
      });
    }
    return Promise.resolve(null);
  });
}

describe("AdminPage — boîtes mail de l'organisation sélectionnée", () => {
  it("affiche l'usage, l'état et la capacité plateforme", async () => {
    mockWithBoxes();

    render(<AdminPage />);

    expect(await screen.findByText("2 sur 5")).toBeTruthy();
    expect(screen.getByText("Suspendue")).toBeTruthy();
    expect(screen.getByText(/peux créer/)).toBeTruthy();
  });

  it("affiche « libre-service fermé » quand le quota n'est pas réglé", async () => {
    mockWithBoxes({ ...BOXES, usage: { used: 0, quota: null } });

    render(<AdminPage />);

    expect(await screen.findByText(/libre-service fermé/)).toBeTruthy();
  });

  it("crée une boîte dans l'organisation sélectionnée (partie locale seule)", async () => {
    mockWithBoxes();
    apiMock.post.mockResolvedValue({ id: 3, address: "compta@hotel-a.localhost" });

    render(<AdminPage />);

    fireEvent.change(await screen.findByPlaceholderText("contact"), {
      target: { value: "compta" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer la boîte/ }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations/1/mailboxes", {
        local_part: "compta",
        display_name: "",
      })
    );
  });

  it("règle le nombre maximal de boîtes de l'organisation", async () => {
    mockWithBoxes();
    apiMock.put.mockResolvedValue({ org_id: 1, mailbox_quota: 8 });

    render(<AdminPage />);

    fireEvent.change(await screen.findByPlaceholderText("Vide = libre-service fermé"), {
      target: { value: "8" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Enregistrer le quota/ }));

    await waitFor(() =>
      expect(apiMock.put).toHaveBeenCalledWith("/admin/organizations/1/mailbox-quota", {
        quota: 8,
      })
    );
  });

  it("exige une confirmation explicite avant la suppression définitive", async () => {
    mockWithBoxes();
    apiMock.post.mockResolvedValue({});

    render(<AdminPage />);

    const deletes = await screen.findAllByRole("button", { name: "Supprimer" });
    fireEvent.click(deletes[0]);

    expect(
      await screen.findByText(/Supprimer définitivement contact@hotel-a.localhost/)
    ).toBeTruthy();
    expect(screen.getByText(/irréversible/)).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Confirmer la suppression" }));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations/1/mailboxes/1/delete", {
        confirm: true,
      })
    );
  });

  it("recharge l'usage et la liste quand la création échoue (502) et montre la ligne reprenable", async () => {
    // Un 502 de création peut avoir **réservé** la place avant de perdre la
    // réponse : le 2ᵉ chargement renvoie une boîte en `failed` (relançable).
    let boxCalls = 0;
    apiMock.get.mockImplementation((path) => {
      if (path === "/admin/organizations") return Promise.resolve(ORGS);
      if (path === "/admin/organizations/1/access") return Promise.resolve(ACCESS);
      if (path === "/admin/organizations/2/access") return Promise.resolve(ACCESS_B);
      if (path === "/admin/organizations/1/mailboxes") {
        boxCalls += 1;
        if (boxCalls === 1) return Promise.resolve(BOXES);
        return Promise.resolve({
          ...BOXES,
          mailboxes: [
            ...BOXES.mailboxes,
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
      return Promise.resolve(null);
    });
    apiMock.post.mockRejectedValue({
      detail: "Le serveur de messagerie n'a pas confirmé la création.",
    });

    render(<AdminPage />);

    fireEvent.change(await screen.findByPlaceholderText("contact"), {
      target: { value: "compta" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Créer la boîte/ }));

    // Le message d'erreur est conservé et l'usage reflète la place **réservée**.
    expect(await screen.findByText(/n'a pas confirmé la création/)).toBeTruthy();
    expect(await screen.findByText("3 sur 5")).toBeTruthy();
    expect(boxCalls).toBeGreaterThanOrEqual(2);
    // La ligne reprenable apparaît avec son action « Relancer ».
    expect(screen.getByText("compta@hotel-a.localhost")).toBeTruthy();
    expect(screen.getByText("Échec — à relancer")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Relancer" })).toBeTruthy();
  });

  it("distingue une suspension en attente et la relance via la route suspend", async () => {
    mockWithBoxes({
      ...BOXES,
      mailboxes: [
        ...BOXES.mailboxes,
        { id: 3, address: "attente@hotel-a.localhost", display_name: "", state: "suspending" },
      ],
    });
    apiMock.post.mockResolvedValue({});

    render(<AdminPage />);

    expect(await screen.findByText("Suspension en cours")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Relancer" }));

    // La relance d'une suspension en attente **rappelle Stalwart** (route
    // `suspend`) sans repasser la boîte en service.
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/admin/organizations/1/mailboxes/3/suspend")
    );
  });

  it("ignore le retour tardif d'une action boîte lancée avant un changement d'organisation", async () => {
    mockWithBoxes();
    const posts = deferMethod("post");

    render(<AdminPage />);

    // Action lancée pour A : elle reste **en vol**.
    fireEvent.click(await screen.findByRole("button", { name: "Suspendre" }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].path).toBe("/admin/organizations/1/mailboxes/1/suspend");

    // Pierre bascule sur B avant que l'action de A ne réponde.
    fireEvent.change(orgSelector(), { target: { value: "2" } });
    expect(await screen.findByText("Aucune boîte pour le moment.")).toBeTruthy();

    // La réponse de A arrive alors que B est affiché : elle ne doit **rien** salir.
    posts[0].resolve({});
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByText("Boîte suspendue.")).toBeNull();
    expect(screen.getByText("Aucune boîte pour le moment.")).toBeTruthy();
  });
});
