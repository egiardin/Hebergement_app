import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "@testing-library/react";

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
  // Jeton **partagé** du poste : la connexion / déconnexion / un autre onglet le
  // remplace ; `bound` est le jeton de la **session de l'onglet** (lié et relâché
  // par `setSessionToken`). Les gardes comparent les deux pour ne jamais rattacher
  // une réponse à une session remplacée.
  session: { token: "jeton-ouvert", bound: null },
}));

vi.mock("../lib/api.js", () => ({
  api: apiMock,
  readToken: () => session.token,
  writeToken: (token) => {
    session.token = token;
  },
  setSessionToken: (token) => {
    session.bound = token || null;
  },
  // Jeton de la session de l'onglet, tant qu'il est encore titulaire du partagé.
  currentToken: () => {
    if (!session.bound) return null;
    return session.token === session.bound ? session.bound : null;
  },
  setUnauthorizedHandler: (handler) => {
    handlers.unauthorized = handler;
  },
  ApiError: class ApiError extends Error {
    constructor(status, detail) {
      super(detail || `Erreur ${status}`);
      this.status = status;
      this.detail = detail;
    }
  },
  SessionReplacedError: class SessionReplacedError extends Error {
    constructor() {
      super("Cette session a été remplacée.");
      this.replaced = true;
    }
  },
}));
vi.mock("../lib/offline.js", () => ({ purgeUser: vi.fn() }));
vi.mock("../lib/sync.js", () => ({ forgetSyncStates: vi.fn() }));
vi.mock("../lib/drafts.js", () => ({ forgetLocalDrafts: vi.fn() }));

import { forgetLocalDrafts } from "../lib/drafts.js";
import { purgeUser } from "../lib/offline.js";
import { AuthProvider, useAuth } from "./AuthProvider.jsx";

beforeEach(() => {
  // Une session ouverte au départ de chaque test ; la connexion la remplace.
  session.token = "jeton-ouvert";
  session.bound = null;
});

// Un seul arbre monté à la fois : sinon les `<p>deconnecte</p>` des tests
// précédents s'accumulent et une requête par texte devient ambiguë.
afterEach(cleanup);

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

describe("AuthProvider — l'échéance d'un onglet n'éteint pas une autre session du poste", () => {
  // Régression : l'onglet A (accès externe) laisse expirer sa session alors qu'un
  // autre onglet B du même navigateur s'est connecté entre-temps. Le minuteur de A
  // ne doit pas effacer le jeton partagé, désormais celui de B (sinon B est
  // déconnecté à tort), ni purger les données locales que B utilise.
  it("ferme l'onglet expiré sans effacer le jeton d'un autre compte connecté", async () => {
    vi.useFakeTimers();
    try {
      forgetLocalDrafts.mockClear();
      purgeUser.mockClear();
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
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText("connecte:presta@agence.fr")).toBeTruthy();

      // Un autre onglet se connecte : le jeton partagé change de propriétaire.
      session.token = "jeton-onglet-b";

      // L'échéance de A est franchie.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });

      // A se ferme (la conversation à l'écran disparaît)…
      expect(screen.queryByText("connecte:presta@agence.fr")).toBeNull();
      // …sans effacer le jeton de B ni ses données locales.
      expect(session.token).toBe("jeton-onglet-b");
      expect(purgeUser).not.toHaveBeenCalled();
      expect(forgetLocalDrafts).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("ne purge pas les données partagées quand le même compte se reconnecte avec un nouveau jeton", async () => {
    vi.useFakeTimers();
    try {
      forgetLocalDrafts.mockClear();
      purgeUser.mockClear();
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
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText("connecte:presta@agence.fr")).toBeTruthy();

      // Reconnexion **du même compte** (id 7) avec un **nouveau** jeton : le
      // jeton de l'ancienne session n'est plus celui du poste.
      session.token = "jeton-reconnecte";

      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });

      expect(screen.queryByText("connecte:presta@agence.fr")).toBeNull();
      // La nouvelle session garde son jeton et ses données locales intactes.
      expect(session.token).toBe("jeton-reconnecte");
      expect(purgeUser).not.toHaveBeenCalled();
      expect(forgetLocalDrafts).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("la déconnexion manuelle de la session courante efface bien le jeton et purge", async () => {
    forgetLocalDrafts.mockClear();
    purgeUser.mockClear();
    apiMock.get.mockResolvedValue({ id: 9, email: "chef@hotel-a.localhost" });
    const expose = {};
    function SessionProbe() {
      const { user, logout } = useAuth();
      expose.logout = logout;
      return <p>{user ? `connecte:${user.email}` : "deconnecte"}</p>;
    }

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>
    );
    expect(await screen.findByText("connecte:chef@hotel-a.localhost")).toBeTruthy();

    // Déconnexion volontaire : la session courante est bien effacée.
    await act(async () => {
      expose.logout();
    });
    expect(await screen.findByText("deconnecte")).toBeTruthy();
    expect(session.token).toBeNull();
    expect(purgeUser).toHaveBeenCalledWith(9);
    expect(forgetLocalDrafts).toHaveBeenCalledWith(9);
  });
});

describe("AuthProvider — le remplacement de session verrouille l'onglet avant l'échéance", () => {
  // Un autre onglet du même profil écrit un nouveau jeton (autre compte, ou
  // reconnexion avec un nouveau jeton). L'événement `storage` n'est reçu que par
  // les **autres** onglets : l'onglet affiché se verrouille immédiatement
  // (conversations masquées, retour à la connexion), **sans** attendre l'échéance,
  // **sans** requête ni 401, et **sans** toucher au jeton ni aux données de l'autre.
  it("ferme l'onglet dès que le jeton partagé change de titulaire", async () => {
    forgetLocalDrafts.mockClear();
    purgeUser.mockClear();
    // Compte **sans échéance** : la fermeture ne peut venir que du remplacement.
    apiMock.get.mockResolvedValue({ id: 4, email: "chef@hotel-a.localhost" });

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    );
    expect(await screen.findByText("connecte:chef@hotel-a.localhost")).toBeTruthy();

    // Un autre onglet se connecte : le jeton partagé change de propriétaire et
    // l'onglet courant en est averti (événement `storage`).
    session.token = "jeton-onglet-b";
    await act(async () => {
      window.dispatchEvent(new Event("storage"));
    });

    // L'onglet se verrouille sans attendre l'échéance…
    expect(screen.queryByText("connecte:chef@hotel-a.localhost")).toBeNull();
    // …en préservant le jeton et les données locales de l'autre session.
    expect(session.token).toBe("jeton-onglet-b");
    expect(purgeUser).not.toHaveBeenCalled();
    expect(forgetLocalDrafts).not.toHaveBeenCalled();
  });
});

describe("AuthProvider — reconnexion explicite depuis un onglet verrouillé", () => {
  // Régression A : après le remplacement de la session de A, A affiche l'écran de
  // connexion mais le transport gardait l'ancienne session liée et refusait aussi
  // `POST /auth/login`. La connexion doit partir **sans** jeton (ni l'ancien ni
  // celui de B), relier A à la nouvelle session, et un échec ne doit pas toucher B.
  it("se reconnecte depuis un onglet verrouillé sans joindre l'ancien jeton", async () => {
    forgetLocalDrafts.mockClear();
    purgeUser.mockClear();
    apiMock.get.mockResolvedValue({ id: 4, email: "chef@hotel-a.localhost" });
    const expose = {};
    function SessionProbe() {
      const { user, login } = useAuth();
      expose.login = login;
      return <p>{user ? `connecte:${user.email}` : "deconnecte"}</p>;
    }

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>
    );
    expect(await screen.findByText("connecte:chef@hotel-a.localhost")).toBeTruthy();

    // Un autre onglet remplace la session : l'onglet se verrouille.
    session.token = "jeton-onglet-b";
    await act(async () => {
      window.dispatchEvent(new Event("storage"));
    });
    expect(screen.getByText("deconnecte")).toBeTruthy();

    // Connexion depuis l'onglet verrouillé : requête **anonyme**, sans jeton.
    apiMock.post.mockResolvedValue({
      access_token: "jeton-a2",
      user: { id: 4, email: "chef@hotel-a.localhost" },
    });
    await act(async () => {
      await expose.login("chef@hotel-a.localhost", "secret");
    });

    // La connexion ne joint aucun jeton…
    expect(apiMock.post).toHaveBeenCalledWith(
      "/auth/login",
      { email: "chef@hotel-a.localhost", password: "secret" },
      { anonymous: true }
    );
    // …et relie l'onglet à la nouvelle session.
    expect(screen.getByText("connecte:chef@hotel-a.localhost")).toBeTruthy();
    expect(session.token).toBe("jeton-a2");
  });

  it("un échec de connexion depuis l'onglet verrouillé laisse la session de l'autre onglet intacte", async () => {
    forgetLocalDrafts.mockClear();
    purgeUser.mockClear();
    apiMock.get.mockResolvedValue({ id: 4, email: "chef@hotel-a.localhost" });
    const expose = {};
    function SessionProbe() {
      const { user, login } = useAuth();
      expose.login = login;
      return <p>{user ? `connecte:${user.email}` : "deconnecte"}</p>;
    }

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>
    );
    expect(await screen.findByText("connecte:chef@hotel-a.localhost")).toBeTruthy();

    session.token = "jeton-onglet-b";
    await act(async () => {
      window.dispatchEvent(new Event("storage"));
    });
    expect(screen.getByText("deconnecte")).toBeTruthy();

    // Mot de passe invalide : l'échec remonte à l'appelant (affichage d'erreur).
    apiMock.post.mockRejectedValue(
      Object.assign(new Error("Identifiants invalides."), { detail: "Identifiants invalides." })
    );
    await act(async () => {
      await expect(expose.login("chef@hotel-a.localhost", "mauvais")).rejects.toBeTruthy();
    });

    // L'onglet reste verrouillé ; la session de B n'est ni effacée ni purgée.
    expect(screen.getByText("deconnecte")).toBeTruthy();
    expect(session.token).toBe("jeton-onglet-b");
    expect(purgeUser).not.toHaveBeenCalled();
    expect(forgetLocalDrafts).not.toHaveBeenCalled();
  });
});

describe("AuthProvider — une réponse tardive de /auth/me ne réaffiche pas l'ancien profil", () => {
  // Régression C : le composant reste monté quand l'onglet est verrouillé ou qu'une
  // nouvelle session démarre ; la réponse de démarrage de /auth/me ne doit être
  // appliquée que si la session qui l'a lancée est **toujours active**.
  it("ignore une réponse tardive de /auth/me après le verrouillage de l'onglet", async () => {
    purgeUser.mockClear();
    forgetLocalDrafts.mockClear();
    let answerGet;
    apiMock.get.mockImplementation(
      () =>
        new Promise((resolve) => {
          answerGet = resolve;
        })
    );
    function SessionProbe() {
      const { user, ready } = useAuth();
      return (
        <>
          <p>{user ? `connecte:${user.email}` : "deconnecte"}</p>
          <p>{ready ? "pret" : "chargement"}</p>
        </>
      );
    }

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>
    );
    expect(screen.getByText("chargement")).toBeTruthy();

    // Un autre onglet remplace la session pendant que la lecture de profil est en vol.
    session.token = "jeton-onglet-b";
    await act(async () => {
      window.dispatchEvent(new Event("storage"));
    });

    // La réponse (tardive) du profil de l'ancienne session arrive enfin : ignorée.
    await act(async () => {
      answerGet({ id: 4, email: "chef@hotel-a.localhost" });
      await Promise.resolve();
    });

    expect(screen.queryByText("connecte:chef@hotel-a.localhost")).toBeNull();
    expect(screen.getByText("deconnecte")).toBeTruthy();
    // L'écran de connexion reste utilisable, et la session de B intacte.
    expect(screen.getByText("pret")).toBeTruthy();
    expect(session.token).toBe("jeton-onglet-b");
  });

  it("une réponse ancienne ne remplace pas un profil déjà reconnecté", async () => {
    let answerGet;
    apiMock.get.mockImplementation(
      () =>
        new Promise((resolve) => {
          answerGet = resolve;
        })
    );
    const expose = {};
    function SessionProbe() {
      const { user, login } = useAuth();
      expose.login = login;
      return <p>{user ? `connecte:${user.email}` : "deconnecte"}</p>;
    }

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>
    );

    // Une nouvelle connexion démarre dans le même onglet pendant la lecture initiale.
    apiMock.post.mockResolvedValue({
      access_token: "jeton-b2",
      user: { id: 2, email: "b@hotel-a.localhost" },
    });
    await act(async () => {
      await expose.login("b@hotel-a.localhost", "secret");
    });
    expect(screen.getByText("connecte:b@hotel-a.localhost")).toBeTruthy();

    // La réponse de l'ancienne lecture arrive enfin : le profil de B est conservé.
    await act(async () => {
      answerGet({ id: 4, email: "chef@hotel-a.localhost" });
      await Promise.resolve();
    });
    expect(screen.getByText("connecte:b@hotel-a.localhost")).toBeTruthy();
    expect(screen.queryByText("connecte:chef@hotel-a.localhost")).toBeNull();
  });
});
