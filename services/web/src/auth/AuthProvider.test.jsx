import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";

/**
 * Test — Section 5 : révocation **pendant que la session est ouverte**.
 *
 * Le serveur rejette une requête protégée (401 : compte désactivé ou portée de
 * session périmée). Le client centralise ce signal (`setUnauthorizedHandler`) :
 * l'`AuthProvider` purge alors la session ouverte, sans attendre un rechargement.
 */
const { apiMock, handlers, session } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn() },
  handlers: { unauthorized: null },
  // Jeton **actif** de la session : la connexion / déconnexion le remplace, et
  // les lectures de profil s'y raccrochent pour détecter un changement de session.
  session: { token: "jeton-ouvert" },
}));

vi.mock("../lib/api.js", () => ({
  api: apiMock,
  readToken: () => session.token,
  writeToken: (token) => {
    session.token = token;
  },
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

beforeEach(() => {
  // Une session ouverte au départ de chaque test ; la connexion la remplace.
  session.token = "jeton-ouvert";
});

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

describe("AuthProvider — une lecture de profil en retard n'écrase pas la session suivante", () => {
  it("garde le profil du compte B quand la réponse du compte A arrive après la connexion de B", async () => {
    // Le compte A est connecté au démarrage : la relecture initiale renvoie A.
    apiMock.get.mockResolvedValue({ id: 1, email: "a@hotel-a.localhost" });
    const expose = {};
    function SessionProbe() {
      const { user, refreshUser, login } = useAuth();
      expose.refreshUser = refreshUser;
      expose.login = login;
      return <p>{user ? `connecte:${user.email}` : "deconnecte"}</p>;
    }

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>
    );
    expect(await screen.findByText("connecte:a@hotel-a.localhost")).toBeTruthy();

    // Le compte A relance une lecture de son profil : la réponse est retenue
    // (elle n'arrivera qu'après la connexion du compte B).
    let answerA;
    apiMock.get.mockImplementation(
      () =>
        new Promise((resolve) => {
          answerA = resolve;
        })
    );
    let pendingA;
    await act(async () => {
      pendingA = expose.refreshUser();
    });

    // Le compte B se connecte pendant que la lecture de A est encore en vol :
    // le jeton actif change.
    apiMock.post.mockResolvedValue({
      access_token: "jeton-b",
      user: { id: 2, email: "b@hotel-a.localhost" },
    });
    await act(async () => {
      await expose.login("b@hotel-a.localhost", "secret");
    });
    expect(screen.getByText("connecte:b@hotel-a.localhost")).toBeTruthy();

    // La réponse (tardive) du compte A arrive enfin : elle est ignorée, car le
    // jeton capturé au départ n'est plus celui de la session active.
    await act(async () => {
      answerA({ id: 1, email: "a@hotel-a.localhost" });
      await pendingA;
    });

    expect(screen.getByText("connecte:b@hotel-a.localhost")).toBeTruthy();
    expect(screen.queryByText("connecte:a@hotel-a.localhost")).toBeNull();
  });
});

describe("AuthProvider — l'échéance d'accès ferme la session en local", () => {
  it("déconnecte à l'échéance sans réponse 401 et purge la session", async () => {
    // Un **collaborateur externe** porte une date de fin : arrivé à l'échéance,
    // la session se ferme **d'elle-même** (aucun 401 serveur), ce qui fait
    // disparaître la conversation à l'écran (garde de route → connexion).
    vi.useFakeTimers();
    try {
      const soon = new Date(Date.now() + 60_000).toISOString();
      apiMock.get.mockResolvedValue({
        id: 7,
        email: "presta@agence.fr",
        access_expires_at: soon,
      });

      render(
        <AuthProvider>
          <Probe />
        </AuthProvider>
      );

      // Fin de la lecture initiale du profil.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText("connecte:presta@agence.fr")).toBeTruthy();

      // L'échéance est franchie : la session ouverte est purgée sans intervention.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });
      expect(screen.queryByText("connecte:presta@agence.fr")).toBeNull();
      expect(forgetLocalDrafts).toHaveBeenCalledWith(7);
    } finally {
      vi.useRealTimers();
    }
  });
});
