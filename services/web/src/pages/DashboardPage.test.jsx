import { afterEach, describe, expect, it, vi } from "vitest";
import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const { auth, get } = vi.hoisted(() => ({
  auth: { user: { org_name: "Hôtel A", role: "client" }, isAdmin: false },
  get: vi.fn(),
}));

vi.mock("../auth/AuthProvider.jsx", () => ({ useAuth: () => auth }));
vi.mock("../lib/api.js", () => ({ api: { get } }));

import DashboardPage, { previousDayLabel } from "./DashboardPage.jsx";

afterEach(() => {
  cleanup();
  auth.isAdmin = false;
  auth.user = { org_name: "Hôtel A", role: "client" };
});

/**
 * Régression n°7 : l'affichage de la **borne de fin** de période doit retrancher
 * un **jour calendaire**, jamais 24 h — sinon le passage à l'heure d'été décale
 * le libellé d'un jour.
 */
describe("previousDayLabel — affichage des dates au changement d'heure", () => {
  it("retranche un jour calendaire au passage à l'heure d'été (Paris)", () => {
    // 2026-03-29T22:00Z = 30 mars 2026 00:00 à Paris (UTC+2 après le changement).
    // Un retranchement de 24 h afficherait « 28 mars » : la journée ne fait pas 24 h.
    expect(previousDayLabel("2026-03-29T22:00:00Z", "Europe/Paris")).toBe("29 mars 2026");
  });

  it("retranche un jour calendaire en heure d'hiver (Paris)", () => {
    // 2026-12-07T23:00Z = 8 décembre 2026 00:00 à Paris (UTC+1).
    expect(previousDayLabel("2026-12-07T23:00:00Z", "Europe/Paris")).toBe("07 décembre 2026");
  });

  it("tolère une entrée absente ou invalide", () => {
    expect(previousDayLabel("", "Europe/Paris")).toBe("");
    expect(previousDayLabel("pas-une-date", "Europe/Paris")).toBe("");
  });
});

/**
 * Résumé de référence — l'exemple du lot : 9 visites, 2 avec action (22 %), les
 * trois actions dont un formulaire à zéro, deux services IA et trois contenus
 * consultés (dont « / », la page d'accueil). Les cartes 1-2 viennent de la
 * source `actions`, les cartes 3-4 de la source `ai`.
 */
const SUMMARY = {
  scope: {
    role: "client",
    org_id: 1,
    hotel: "Hôtel A",
    domain: "hotel-a.localhost",
    impersonating: false,
  },
  period: {
    key: "7d",
    label: "7 derniers jours",
    start: "2026-12-03T00:00:00Z",
    end: "2026-12-10T00:00:00Z",
    previous_start: "2026-11-26T00:00:00Z",
    previous_end: "2026-12-03T00:00:00Z",
    days: 7,
    timezone: "Europe/Paris",
    coverage: "partial",
    compare: true,
  },
  cards: {
    actions: {
      status: "ok",
      action_sessions: 2,
      share: 0.2222,
      sessions: 9,
      lines: [
        { action: "call", label: "Appeler", measure: "clic sur le lien téléphonique", sessions: 2 },
        {
          action: "book",
          label: "Réserver",
          measure: "clic vers le moteur de réservation",
          sessions: 2,
        },
        {
          action: "form",
          label: "Formulaire envoyé",
          measure: "envoi confirmé par le serveur du formulaire",
          sessions: 0,
        },
      ],
      overlap_note: "Une même visite peut cumuler plusieurs actions.",
    },
    ai: {
      status: "ok",
      services: [
        { name: "GPTBot", category: "training", category_label: "entraînement", requests: 40 },
        { name: "OAI-SearchBot", category: "search", category_label: "recherche", requests: 4 },
      ],
      top_content: [
        { path: "/", requests: 12, ok: 10, services: ["GPTBot"] },
        { path: "/tarifs", requests: 10, ok: 8, services: ["GPTBot"] },
        { path: "/chambres-spa", requests: 6, ok: 3, services: ["OAI-SearchBot"] },
      ],
      category_labels: { search: "recherche", training: "entraînement" },
    },
  },
  generated_at: "2026-12-10T08:00:00Z",
};

/** Section d'une carte à partir de son titre. */
function card(title) {
  return screen.getByRole("heading", { name: title }).closest("section");
}

describe("DashboardPage — en-tête et catalogue", () => {
  it("affiche l'hôtel courant, la période, la couverture et les quatre cartes dans l'ordre", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);

    expect(await screen.findByText("visites mesurées")).toBeTruthy();

    // Nom de l'hôtel courant + sous-titre.
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Hôtel A");
    expect(screen.getByText("Activité du site et services IA.")).toBeTruthy();

    // Ligne de période : libellé, bornes et indication de couverture partielle.
    expect(screen.getByText("7 derniers jours")).toBeTruthy();
    expect(screen.getByText("du 03 décembre 2026 au 09 décembre 2026")).toBeTruthy();
    expect(screen.getByText(/Couverture partielle/)).toBeTruthy();
    expect(screen.getByText(/Mis à jour le/)).toBeTruthy();

    // Les quatre cartes, dans l'ordre exigé.
    const titles = screen
      .getAllByRole("heading", { level: 2 })
      .map((heading) => heading.textContent);
    expect(titles).toEqual([
      "Visites avec action",
      "Actions sur le site",
      "Services IA observés",
      "Contenus consultés par les IA",
    ]);
  });

  it("affiche des squelettes pendant le chargement", async () => {
    let resolve = null;
    get.mockImplementation(() => new Promise((r) => { resolve = r; }));
    const { container } = render(<DashboardPage />);

    // Les quatre cartes sont présentes, mais leur contenu est un squelette.
    expect(screen.getAllByRole("heading", { level: 2 })).toHaveLength(4);
    expect(container.querySelectorAll(".animate-pulse")).toHaveLength(4);

    await act(async () => {
      resolve(SUMMARY);
      await Promise.resolve();
    });
    expect(screen.getByText("GPTBot")).toBeTruthy();
  });
});

describe("DashboardPage — carte 1 « Visites avec action »", () => {
  it("affiche le total, le pourcentage au centre de l'anneau et les deux volumes", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("visites mesurées");

    const activity = card("Visites avec action");
    expect(within(activity).getByText("9")).toBeTruthy();
    expect(within(activity).getByText("visites mesurées")).toBeTruthy();
    // Pourcentage au centre de l'anneau.
    expect(within(activity).getByText("22 %")).toBeTruthy();
    // Légende : les deux volumes, avec les teintes #58894B et #A8C1A4.
    expect(within(activity).getByText("Avec action")).toBeTruthy();
    expect(within(activity).getByText("Sans action")).toBeTruthy();
    expect(within(activity).getByText("2")).toBeTruthy(); // avec action
    expect(within(activity).getByText("7")).toBeTruthy(); // sans action
    // Repères de légende aux teintes demandées : #58894B (avec), #A8C1A4 (sans).
    expect(activity.innerHTML).toContain("bg-[#58894B]");
    expect(activity.innerHTML).toContain("bg-[#A8C1A4]");
  });
});

describe("DashboardPage — carte 2 « Actions sur le site »", () => {
  it("trie par volume décroissant, affiche les zéros et garde la note sur le chevauchement", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("visites mesurées");

    const actions = card("Actions sur le site");
    const items = within(actions).getAllByRole("listitem");
    expect(items).toHaveLength(3);

    // Ordre décroissant : 2, 2 puis 0 (le zéro reste affiché, en dernier).
    expect(within(items[0]).getByText("Clic sur le numéro")).toBeTruthy();
    expect(within(items[0]).getByText("2")).toBeTruthy();
    expect(within(items[1]).getByText("Clic vers la réservation")).toBeTruthy();
    expect(within(items[1]).getByText("2")).toBeTruthy();
    expect(within(items[2]).getByText("Formulaire envoyé")).toBeTruthy();
    expect(within(items[2]).getByText("0")).toBeTruthy();
    // Singulier pour zéro visite, pluriel au-delà.
    expect(within(items[0]).getByText("visites")).toBeTruthy();
    expect(within(items[2]).getByText("visite")).toBeTruthy();
    // Note sur le chevauchement des actions.
    expect(
      within(actions).getByText("Une même visite peut cumuler plusieurs actions.")
    ).toBeTruthy();
  });

  it("garde les trois actions lisibles quand tout est à zéro", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      cards: {
        ...SUMMARY.cards,
        actions: {
          ...SUMMARY.cards.actions,
          action_sessions: 0,
          share: 0,
          lines: SUMMARY.cards.actions.lines.map((line) => ({ ...line, sessions: 0 })),
        },
      },
    });
    render(<DashboardPage />);
    await screen.findByText("visites mesurées");

    const actions = card("Actions sur le site");
    const items = within(actions).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    items.forEach((item) => expect(within(item).getByText("0")).toBeTruthy());
    // L'anneau affiche alors 0 %.
    expect(within(card("Visites avec action")).getByText("0 %")).toBeTruthy();
  });
});

describe("DashboardPage — carte 3 « Services IA observés »", () => {
  it("affiche le service, son volume de requêtes et son type", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("GPTBot");

    const services = card("Services IA observés");
    const items = within(services).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText("GPTBot")).toBeTruthy();
    expect(within(items[0]).getByText("40")).toBeTruthy();
    expect(within(items[0]).getByText("entraînement")).toBeTruthy();
    expect(within(items[1]).getByText("OAI-SearchBot")).toBeTruthy();
    expect(within(items[1]).getByText("recherche")).toBeTruthy();
    expect(within(services).getAllByText("requêtes")).toHaveLength(2);
  });
});

describe("DashboardPage — carte 4 « Contenus consultés par les IA »", () => {
  it("liste libellé, chemin et requêtes réussies, en ordre décroissant", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("GPTBot");

    const contents = card("Contenus consultés par les IA");
    const items = within(contents).getAllByRole("listitem");
    expect(items).toHaveLength(3);

    // Décroissant : 10, 8 puis 3 requêtes réussies.
    expect(within(items[0]).getByText("10")).toBeTruthy();
    expect(within(items[1]).getByText("8")).toBeTruthy();
    expect(within(items[2]).getByText("3")).toBeTruthy();
    // « / » est présenté comme « Page d'accueil ».
    expect(within(items[0]).getByText("Page d'accueil")).toBeTruthy();
    expect(within(items[0]).getByText("/")).toBeTruthy();
    // Libellé lisible à partir du chemin, et chemin brut conservé.
    expect(within(items[2]).getByText("Chambres spa")).toBeTruthy();
    expect(within(items[2]).getByText("/chambres-spa")).toBeTruthy();
    expect(within(items[0]).getByText("requêtes réussies")).toBeTruthy();
  });

  it("reste lisible avec une seule page servie (singulier)", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      cards: {
        ...SUMMARY.cards,
        ai: {
          ...SUMMARY.cards.ai,
          top_content: [{ path: "/tarifs", requests: 1, ok: 1, services: ["GPTBot"] }],
        },
      },
    });
    render(<DashboardPage />);
    await screen.findByText("GPTBot");

    const contents = card("Contenus consultés par les IA");
    const items = within(contents).getAllByRole("listitem");
    expect(items).toHaveLength(1);
    expect(within(items[0]).getByText("/tarifs")).toBeTruthy();
    expect(within(items[0]).getByText("requête réussie")).toBeTruthy();
  });
});

describe("DashboardPage — sources indisponibles ou non mesurées", () => {
  it("signale une source tombée sans masquer les autres cartes", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      cards: { ...SUMMARY.cards, actions: { status: "unavailable" } },
    });
    render(<DashboardPage />);

    // Les deux cartes issues de la source `actions` signalent l'indisponibilité.
    expect(await screen.findAllByText("Indisponible")).toHaveLength(2);
    // Les cartes IA restent affichées.
    expect(screen.getByText("GPTBot")).toBeTruthy();
  });

  it("invite à connecter la source quand la période n'a aucune mesure", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      period: { ...SUMMARY.period, coverage: "none" },
    });
    render(<DashboardPage />);

    // Cartes 1 et 2 : aucune mesure reçue pour cet hôtel.
    expect(await screen.findAllByText("Source à connecter")).toHaveLength(2);
  });
});

describe("DashboardPage — filtres et sélecteur d'hôtel", () => {
  it("recharge le résumé à chaque changement de période", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("visites mesurées");

    const calls = () => get.mock.calls.map(([url]) => String(url));

    fireEvent.click(screen.getByRole("button", { name: "1 mois" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(calls().some((url) => url.includes("period=1m"))).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "3 mois" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(calls().some((url) => url.includes("period=3m"))).toBe(true);
  });

  it("laisse un admin choisir l'hôtel et recharge avec le domaine choisi", async () => {
    auth.isAdmin = true;
    auth.user = { org_name: "Admin", role: "admin" };
    get.mockImplementation((url) => {
      if (String(url).includes("/admin/organizations")) {
        return Promise.resolve([
          { id: 1, name: "Hôtel Pilote", domain: "hotel-pilote.pierre-ai.fr" },
          { id: 2, name: "Hôtel B", domain: "hotel-b.localhost" },
        ]);
      }
      return Promise.resolve(SUMMARY);
    });
    render(<DashboardPage />);

    // Le sélecteur est présent et le premier hôtel est chargé par défaut.
    const select = await screen.findByRole("combobox");
    await screen.findByText("visites mesurées");

    fireEvent.change(select, { target: { value: "hotel-b.localhost" } });
    await act(async () => {
      await Promise.resolve();
    });
    expect(
      get.mock.calls.some(([url]) => String(url).includes("domain=hotel-b.localhost"))
    ).toBe(true);
  });
});

describe("DashboardPage — remontage StrictMode", () => {
  it("relance une requête après le remontage (le nettoyage libère la requête)", async () => {
    get.mockResolvedValue(SUMMARY);
    render(
      <StrictMode>
        <DashboardPage />
      </StrictMode>
    );

    // Montage → démontage → remontage : sans libération **immédiate** de la
    // requête annulée, le remontage croirait une requête encore en vol et
    // resterait bloqué sur les squelettes (aucune donnée affichée).
    expect(await screen.findByText("visites mesurées")).toBeTruthy();
    expect(screen.getByText("GPTBot")).toBeTruthy();
  });
});

/**
 * Mode « Aujourd'hui · en direct » : la page se rafraîchit toutes les 10 s
 * **tant que l'onglet est visible**, sans vider la page (aucun état
 * « chargement » pendant le rafraîchissement silencieux), et une réponse tardive
 * d'une période abandonnée est écartée.
 */
const LIVE_SUMMARY = {
  ...SUMMARY,
  period: {
    ...SUMMARY.period,
    key: "today",
    label: "Aujourd'hui",
    start: "2026-12-10T00:00:00Z",
    end: "2026-12-10T08:00:00Z",
    live: true,
    coverage: "full",
    compare: false,
  },
};

describe("DashboardPage — mode « Aujourd'hui · en direct »", () => {
  afterEach(() => vi.useRealTimers());

  it("rafraîchit toutes les 10 s, onglet visible, sans vider la page", async () => {
    vi.useFakeTimers();
    let resolveRefresh = null;
    let todayCalls = 0;
    get.mockImplementation((url) => {
      if (String(url).includes("today")) {
        todayCalls += 1;
        if (todayCalls === 1) return Promise.resolve(LIVE_SUMMARY);
        return new Promise((resolve) => {
          resolveRefresh = resolve;
        });
      }
      return Promise.resolve(SUMMARY);
    });

    render(<DashboardPage />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("GPTBot")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Aujourd'hui · en direct" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("En direct · actualisation 10 s")).toBeTruthy();
    // Les quatre cartes sont reconstruites depuis la nouvelle période.
    expect(within(card("Visites avec action")).getByText("9")).toBeTruthy();
    expect(within(card("Visites avec action")).getByText("22 %")).toBeTruthy();

    const before = get.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    // Un rafraîchissement a bien été déclenché au bout de 10 s.
    expect(get.mock.calls.length).toBeGreaterThan(before);
    // La requête est encore en vol : la page **conserve** ses données (pas de clignotement).
    expect(screen.getByText("visites mesurées")).toBeTruthy();

    // À réception, la nouvelle donnée remplace l'ancienne sans rechargement.
    await act(async () => {
      resolveRefresh({
        ...LIVE_SUMMARY,
        cards: {
          ...LIVE_SUMMARY.cards,
          actions: { ...LIVE_SUMMARY.cards.actions, sessions: 12 },
        },
      });
      await Promise.resolve();
    });
    expect(within(card("Visites avec action")).getByText("12")).toBeTruthy();
  });

  it("n'invalide pas une requête lente et n'empile pas deux requêtes identiques", async () => {
    vi.useFakeTimers();
    let resolveSlow = null;
    let todayCalls = 0;
    get.mockImplementation((url) => {
      if (String(url).includes("today")) {
        todayCalls += 1;
        return new Promise((resolve) => {
          resolveSlow = resolve;
        });
      }
      return Promise.resolve(SUMMARY);
    });

    render(<DashboardPage />);
    await act(async () => {
      await Promise.resolve();
    });

    fireEvent.click(screen.getByRole("button", { name: "Aujourd'hui · en direct" }));
    await act(async () => {
      await Promise.resolve();
    });
    // La requête « today » est en vol et n'a pas encore répondu.
    expect(todayCalls).toBe(1);

    // 10 s plus tard, l'intervalle tique : aucune requête simultanée n'est
    // lancée pour la **même** sélection — la requête en vol garde la main.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(todayCalls).toBe(1);

    // La réponse lente (arrivée bien après 10 s) n'est pas écartée par le tic.
    await act(async () => {
      resolveSlow({
        ...LIVE_SUMMARY,
        cards: {
          ...LIVE_SUMMARY.cards,
          actions: { ...LIVE_SUMMARY.cards.actions, sessions: 33 },
        },
      });
      await Promise.resolve();
    });
    expect(within(card("Visites avec action")).getByText("33")).toBeTruthy();
  });

  it("écarte la réponse tardive d'une période abandonnée", async () => {
    let resolveWeek = null;
    get.mockImplementation((url) => {
      if (String(url).includes("period=7d")) {
        return new Promise((resolve) => {
          resolveWeek = resolve;
        });
      }
      return Promise.resolve(LIVE_SUMMARY);
    });

    render(<DashboardPage />);
    // Le résumé « 7 j » est en vol ; on bascule vers « Aujourd'hui ».
    fireEvent.click(screen.getByRole("button", { name: "Aujourd'hui · en direct" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(await screen.findByText("visites mesurées")).toBeTruthy();

    // La réponse « 7 j » arrive après coup : elle ne doit pas écraser l'écran.
    await act(async () => {
      resolveWeek({
        ...SUMMARY,
        cards: {
          ...SUMMARY.cards,
          actions: { ...SUMMARY.cards.actions, sessions: 77 },
        },
      });
      await Promise.resolve();
    });
    expect(screen.queryByText("77")).toBeNull();
  });
});
