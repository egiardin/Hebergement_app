import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

/**
 * Tests — Section 5 : garde de **module** côté navigateur.
 *
 * Le menu et la page d'arrivée ne sont qu'une représentation des droits
 * renvoyés par le serveur (`user.modules`, `user.landing`). Une URL ouverte
 * directement est soumise aux mêmes droits : un module non autorisé ne
 * s'affiche jamais, il renvoie vers la première page autorisée — ou vers l'écran
 * « aucun module » plutôt que de boucler.
 *
 * Les pages réelles sont remplacées par des sondes : on teste le routage, pas le
 * contenu des briques.
 */
const { auth } = vi.hoisted(() => ({ auth: { state: {} } }));

vi.mock("./auth/AuthProvider.jsx", () => ({ useAuth: () => auth.state }));
vi.mock("./pages/LoginPage.jsx", () => ({ default: () => <p>page-connexion</p> }));
vi.mock("./pages/InvitationPage.jsx", () => ({ default: () => <p>page-invitation</p> }));
vi.mock("./pages/DashboardPage.jsx", () => ({ default: () => <p>page-dashboard</p> }));
vi.mock("./pages/MailPage.jsx", () => ({ default: () => <p>page-messagerie</p> }));
vi.mock("./pages/AdminPage.jsx", () => ({ default: () => <p>page-admin</p> }));
vi.mock("./pages/HotelPage.jsx", () => ({ default: () => <p>page-hotel</p> }));

import App from "./App.jsx";

function renderApp(entry) {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <App />
    </MemoryRouter>
  );
}

beforeEach(() => {
  auth.state = {
    user: { id: 2, email: "luca@hotel-a.localhost", full_name: "Luca", org_name: "Hôtel A" },
    ready: true,
    modules: [],
    landing: null,
    permissions: [],
    isAdmin: false,
    hotelAdmin: false,
    logout: vi.fn(),
  };
});

afterEach(() => {
  cleanup();
});

describe("App — droits renvoyés par le serveur pilotent le menu et les routes", () => {
  it("affiche la première page autorisée à l'ouverture de la racine", async () => {
    auth.state.modules = [
      { key: "dashboard", path: "/dashboard" },
      { key: "messagerie", path: "/messagerie" },
    ];
    auth.state.landing = "/dashboard";

    renderApp("/");

    expect(await screen.findByText("page-dashboard")).toBeTruthy();
  });

  it("n'expose dans le menu que les modules autorisés (réception = messagerie seule)", async () => {
    auth.state.modules = [{ key: "messagerie", path: "/messagerie" }];
    auth.state.landing = "/messagerie";

    renderApp("/messagerie");

    expect(await screen.findByText("page-messagerie")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Messagerie" })).toBeTruthy();
    // Le Tableau de bord n'est pas un droit de cette personne : il n'apparaît pas.
    expect(screen.queryByRole("link", { name: "Tableau de bord" })).toBeNull();
  });

  it("refuse une URL directe d'un module non autorisé et renvoie vers la page d'arrivée", async () => {
    auth.state.modules = [{ key: "dashboard", path: "/dashboard" }];
    auth.state.landing = "/dashboard";

    // On ouvre directement l'onglet Messagerie, sans droit.
    renderApp("/messagerie");

    expect(await screen.findByText("page-dashboard")).toBeTruthy();
    expect(screen.queryByText("page-messagerie")).toBeNull();
  });

  it("réserve « Gérer mon hôtel » au module accordé par le serveur", async () => {
    auth.state.modules = [{ key: "messagerie", path: "/messagerie" }];
    auth.state.landing = "/messagerie";

    renderApp("/mon-hotel");

    expect(await screen.findByText("page-messagerie")).toBeTruthy();
    expect(screen.queryByText("page-hotel")).toBeNull();
  });

  it("affiche un écran clair quand aucun module n'est autorisé (zéro boucle)", async () => {
    auth.state.modules = [];
    auth.state.landing = null;

    renderApp("/");

    expect(await screen.findByText("Aucun module disponible")).toBeTruthy();
  });

  it("ne renvoie jamais vers un onglet non livré (Analytics sans écran)", async () => {
    // Le serveur liste le droit (analytics.read) mais `landing` reste `null` :
    // l'arrivée ne doit pas pointer vers /analytics (route React inexistante).
    auth.state.modules = [{ key: "analytics", path: "/analytics", permission: "analytics.read" }];
    auth.state.landing = null;

    renderApp("/");

    expect(await screen.findByText("Aucun module disponible")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Analytics" })).toBeNull();
  });

  it("affiche l'écran explicite pour une URL d'un module non livré, sans boucler", async () => {
    auth.state.modules = [{ key: "documents", path: "/documents", permission: "documents.read" }];
    auth.state.landing = null;

    // L'ancien comportement y redirigeait en boucle (catch-all → Landing → /documents).
    renderApp("/documents");

    expect(await screen.findByText("Aucun module disponible")).toBeTruthy();
  });

  it("renvoie vers la connexion sans session", async () => {
    auth.state.user = null;

    renderApp("/dashboard");

    expect(await screen.findByText("page-connexion")).toBeTruthy();
  });
});
