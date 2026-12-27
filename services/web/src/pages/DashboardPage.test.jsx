import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

const { auth, get } = vi.hoisted(() => ({
  auth: { user: { org_name: "Hôtel A", role: "client" }, isAdmin: false },
  get: vi.fn(),
}));

vi.mock("../auth/AuthProvider.jsx", () => ({ useAuth: () => auth }));
vi.mock("../lib/api.js", () => ({ api: { get } }));

import DashboardPage, {
  formatSeriesDay,
  previousDayLabel,
  selectLabelIndices,
  seriesPointLabel,
} from "./DashboardPage.jsx";

afterEach(cleanup);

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

/** Libellés de la courbe journalière : dates espacées sur 3 mois, jamais collées. */
describe("selectLabelIndices — libellés de dates espacés", () => {
  it("affiche tous les jours quand la période est courte", () => {
    expect(selectLabelIndices(7)).toEqual([0, 1, 2, 3, 4, 5, 6]);
  });

  it("espace les libellés et garde toujours le premier et le dernier (3 mois)", () => {
    const indices = selectLabelIndices(92, 6);
    expect(indices).toHaveLength(6);
    expect(indices[0]).toBe(0);
    expect(indices.at(-1)).toBe(91);
    // Triés, uniques : jamais deux libellés sur le même jour.
    expect([...new Set(indices)]).toEqual(indices);
    expect([...indices].sort((a, b) => a - b)).toEqual(indices);
  });

  it("ne produit aucun libellé sur une série vide", () => {
    expect(selectLabelIndices(0)).toEqual([]);
  });
});

describe("formatSeriesDay — libellé court d'un jour civil", () => {
  it("formate « AAAA-MM-JJ » en « JJ/MM » sans glissement de fuseau", () => {
    expect(formatSeriesDay("2026-12-05")).toBe("05/12");
    expect(formatSeriesDay("2026-01-09")).toBe("09/01");
  });

  it("tolère une entrée absente ou invalide", () => {
    expect(formatSeriesDay("")).toBe("");
    expect(formatSeriesDay("pas-une-date")).toBe("pas-une-date");
  });
});

describe("seriesPointLabel — valeur exacte accessible de chaque point", () => {
  it("donne les deux séries d'un jour couvert, au singulier comme au pluriel", () => {
    expect(
      seriesPointLabel({ day: "2026-12-15", covered: true, visits: 9, action_visits: 2 })
    ).toBe("15 décembre 2026 : 9 visites, 2 avec action");
    expect(
      seriesPointLabel({ day: "2026-12-16", covered: true, visits: 1, action_visits: 0 })
    ).toBe("16 décembre 2026 : 1 visite, 0 avec action");
  });

  it("distingue un zéro mesuré d'un jour non couvert", () => {
    expect(
      seriesPointLabel({ day: "2026-12-17", covered: true, visits: 0, action_visits: 0 })
    ).toBe("17 décembre 2026 : 0 visite, 0 avec action");
    expect(
      seriesPointLabel({ day: "2026-12-03", covered: false, visits: null, action_visits: null })
    ).toBe("03 décembre 2026 : non couvert (mesure non démarrée)");
  });
});

/**
 * Recette : l'exemple du lot — 9 visites, 2 avec action (2 Appeler, 2 Réserver,
 * 0 formulaire) soit 22 %. On vérifie aussi la courbe, la provenance unique et
 * les barres de services IA (« requêtes », catégorie de l'API).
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
    visits: {
      status: "ok",
      sessions: 9,
      top_pages: [{ path: "/chambres", sessions: 3 }],
      previous_sessions: 4,
      delta: 5,
      series: {
        unit: "visites",
        totals: { visits: 9, action_visits: 2 },
        points: [
          { day: "2026-12-03", covered: false, visits: null, action_visits: null },
          { day: "2026-12-04", covered: true, visits: 5, action_visits: 1 },
          { day: "2026-12-05", covered: true, visits: 4, action_visits: 2 },
        ],
      },
    },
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
    sources: {
      status: "ok",
      total_sessions: 9,
      channels: [
        {
          channel: "direct",
          label: "Accès direct ou origine inconnue",
          sessions: 9,
          share: 1,
          action_sessions: 2,
          paid_sessions: 0,
        },
      ],
    },
    ai: {
      status: "ok",
      services: [
        { name: "GPTBot", category: "training", category_label: "entraînement", requests: 40 },
        {
          name: "OAI-SearchBot",
          category: "search",
          category_label: "recherche",
          requests: 4,
        },
      ],
      top_content: [{ path: "/tarifs", requests: 10, ok: 8, services: ["GPTBot"] }],
      category_labels: { search: "recherche", training: "entraînement" },
    },
  },
  generated_at: "2026-12-10T08:00:00Z",
};

describe("DashboardPage — rendu du résumé", () => {
  it("rend la courbe, les actions, la provenance unique et les services IA", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);

    // Totaux visibles en haut, dont le 22 % de l'exemple de recette.
    expect(await screen.findByText(/22 %/)).toBeTruthy();
    expect(screen.getByText("visites mesurées")).toBeTruthy();

    // Courbe journalière : deux séries, valeur exacte de chaque point accessible.
    const chart = screen.getByRole("img", {
      name: /Courbe journalière des visites et des visites avec action/,
    });
    expect(chart).toBeTruthy();
    expect(screen.getByText("04 décembre 2026 : 5 visites, 1 avec action")).toBeTruthy();
    expect(screen.getByText("03 décembre 2026 : non couvert (mesure non démarrée)")).toBeTruthy();
    expect(screen.getByText(/Totaux de la période : 9 visites, 2 avec action/)).toBeTruthy();

    // Trois barres d'action, dont « Réserver » décrit comme un clic de réservation.
    expect(screen.getByText("Appeler")).toBeTruthy();
    expect(screen.getByText("Réserver")).toBeTruthy();
    expect(screen.getByText("Formulaire envoyé")).toBeTruthy();
    expect(screen.getByText("clic vers le moteur de réservation")).toBeTruthy();

    // Provenance unique : une seule ligne lisible.
    expect(screen.getByText(/9 visites · 100 %/)).toBeTruthy();
    expect(screen.getByText(/Accès direct ou origine inconnue/)).toBeTruthy();

    // Services IA : unité « requêtes » et catégorie renvoyée par l'API.
    expect(screen.getAllByText("requêtes")).toHaveLength(2);
    expect(screen.getByText("entraînement")).toBeTruthy();
    expect(screen.getByText("recherche")).toBeTruthy();
    expect(screen.getByText("GPTBot")).toBeTruthy();
  });

  it("laisse la carte IA lisible quand la série Audience tombe", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      cards: {
        ...SUMMARY.cards,
        visits: { status: "unavailable" },
      },
    });
    render(<DashboardPage />);

    // La courbe n'est plus là, mais la carte IA et ses barres restent affichées.
    expect(await screen.findByText("GPTBot")).toBeTruthy();
    expect(screen.getAllByText("requêtes")).toHaveLength(2);
    expect(
      screen.queryByRole("img", { name: /Courbe journalière/ })
    ).toBeNull();
  });
});
