import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

/**
 * Test — Section 5 : révocation **pendant que la session est ouverte**.
 *
 * Le serveur rejette une requête protégée (401 : compte désactivé ou portée de
 * session périmée). Le client centralise ce signal (`setUnauthorizedHandler`) :
 * l'`AuthProvider` purge alors la session ouverte, sans attendre un rechargement.
 */
const { apiMock, handlers } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn() },
  handlers: { unauthorized: null },
}));

vi.mock("../lib/api.js", () => ({
  api: apiMock,
  readToken: () => "jeton-ouvert",
  writeToken: vi.fn(),
  setUnauthorizedHandler: (handler) => {
    handlers.unauthorized = handler;
  },
  ApiError: class ApiError extends Error {},
}));
vi.mock("../lib/offline.js", () => ({ purgeUser: vi.fn() }));
vi.mock("../lib/sync.js", () => ({ forgetSyncStates: vi.fn() }));
vi.mock("../lib/drafts.js", () => ({ forgetLocalDrafts: vi.fn() }));

import { forgetLocalDrafts } from "../lib/drafts.js";
import { AuthProvider, useAuth } from "./AuthProvider.jsx";

function Probe() {
  const { user } = useAuth();
  return <p>{user ? `connecte:${user.email}` : "deconnecte"}</p>;
}

describe("AuthProvider — une révocation purge la session ouverte", () => {
  it("déconnecte la personne dès que le serveur signale un 401", async () => {
    apiMock.get.mockResolvedValue({ id: 3, email: "luca@hotel-a.localhost" });

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    );

    expect(await screen.findByText("connecte:luca@hotel-a.localhost")).toBeTruthy();

    // Le serveur signale une révocation en cours de session : le gestionnaire
    // enregistré par l'`AuthProvider` est appelé.
    handlers.unauthorized();

    expect(await screen.findByText("deconnecte")).toBeTruthy();
    // Rien ne survit à la révocation : les brouillons locaux du compte sont
    // oubliés (le poste peut être partagé).
    expect(forgetLocalDrafts).toHaveBeenCalledWith(3);
  });
});
