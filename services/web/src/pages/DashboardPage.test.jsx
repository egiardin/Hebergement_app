import { afterEach, describe, expect, it, vi } from "vitest";
import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const { auth, get } = vi.hoisted(() => ({
  auth: { user: { org_name: "Hôtel A", role: "client" }, isAdmin: false },
  get: vi.fn(),
}));

vi.mock("../auth/AuthProvider.jsx", () => ({ useAuth: () => auth }));
vi.mock("../lib/api.js", () => ({ api: { get } }));

import DashboardPage, {
  axisTicks,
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
 * Axe vertical de la courbe : gradué en **nombres entiers à partir de zéro**,
 * avec une grille horizontale — jamais de décimale, jamais un axe tronqué.
 */
describe("axisTicks — axe en nombres entiers depuis zéro", () => {
  it("commence toujours à 0 et n'utilise que des entiers", () => {
    expect(axisTicks(5)).toEqual([0, 2, 4, 6]);
    expect(axisTicks(3)).toEqual([0, 1, 2, 3]);
    expect(axisTicks(1)).toEqual([0, 1]);
    const ticks = axisTicks(42);
    expect(ticks[0]).toBe(0);
    ticks.forEach((tick) => expect(Number.isInteger(tick)).toBe(true));
  });

  it("couvre toujours le maximum observé", () => {
    expect(axisTicks(42).at(-1)).toBeGreaterThanOrEqual(42);
    expect(axisTicks(9).at(-1)).toBeGreaterThanOrEqual(9);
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

    // Total de visites et comparaison visibles au-dessus de la courbe.
    expect(await screen.findByText(/22 % des visites/)).toBeTruthy();
    expect(screen.getByText("visites mesurées")).toBeTruthy();

    // Courbe : deux séries, axe « Visites », valeur exacte de chaque point.
    const chart = screen.getByRole("img", {
      name: /Courbe journalière des visites et des visites avec action/,
    });
    expect(chart).toBeTruthy();
    // Unité de l'axe vertical « Visites » + série légendée « Visites ».
    expect(screen.getAllByText("Visites").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("04 décembre 2026 : 5 visites, 1 avec action")).toBeTruthy();
    expect(screen.getByText("03 décembre 2026 : non couvert (mesure non démarrée)")).toBeTruthy();
    // Totaux de la période **au-dessus** de la courbe, jamais répétés en dessous.
    expect(screen.getAllByText(/Totaux de la période : 9 visites, 2 avec action/)).toHaveLength(1);

    // Trois barres d'action, échelle 0-100 %, « Réserver » = clic de réservation.
    expect(screen.getByText("Appeler · 2 sur 9 (22 %)")).toBeTruthy();
    expect(screen.getByText("Réserver · 2 sur 9 (22 %)")).toBeTruthy();
    expect(screen.getByText("Formulaire envoyé · 0 sur 9 (0 %)")).toBeTruthy();
    expect(screen.getByText("clic vers le moteur de réservation")).toBeTruthy();
    // Total dédupliqué des visites avec action (une visite peut cumuler).
    const actionsCard = screen
      .getByRole("heading", { name: "Visites avec action" })
      .closest("section");
    expect(within(actionsCard).getByText("2")).toBeTruthy();

    // Provenance unique : une seule ligne lisible.
    expect(screen.getByText(/9 visites · 100 %/)).toBeTruthy();
    expect(screen.getByText(/Accès direct ou origine inconnue/)).toBeTruthy();

    // Services IA : échelle en requêtes et catégorie renvoyée par l'API.
    expect(screen.getByText("Échelle : 0 à 40 requêtes sur la période.")).toBeTruthy();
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

  it("affiche la provenance IA : visites, part et actions Réserver/Appeler", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      cards: {
        ...SUMMARY.cards,
        sources: {
          status: "ok",
          total_sessions: 9,
          channels: [
            {
              channel: "ai",
              label: "Visites issues d'une IA",
              sessions: 3,
              share: 0.3333,
              action_sessions: 2,
              paid_sessions: 0,
              actions_by_type: { book: 2, call: 1 },
            },
            {
              channel: "direct",
              label: "Accès direct ou origine inconnue",
              sessions: 6,
              share: 0.6667,
              action_sessions: 0,
              paid_sessions: 0,
            },
          ],
        },
      },
    });
    render(<DashboardPage />);

    // Phrase du lot : « N visites issues d'une IA · M avec action ».
    expect(await screen.findByText(/3 visites issues d'une IA · 2 avec action/)).toBeTruthy();
    // Part du total, puis le détail des clics « Réserver » / « Appeler ».
    expect(screen.getByText("33 %")).toBeTruthy();
    expect(screen.getByText(/Réserver 2 · Appeler 1/)).toBeTruthy();
  });

  it("affiche « 1 visite issue d'une IA » au singulier", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      cards: {
        ...SUMMARY.cards,
        sources: {
          status: "ok",
          total_sessions: 4,
          channels: [
            {
              channel: "ai",
              label: "Visites issues d'une IA",
              sessions: 1,
              share: 0.25,
              action_sessions: 1,
              paid_sessions: 0,
              actions_by_type: { book: 1, call: 1 },
            },
            {
              channel: "direct",
              label: "Accès direct ou origine inconnue",
              sessions: 3,
              share: 0.75,
              action_sessions: 0,
              paid_sessions: 0,
            },
          ],
        },
      },
    });
    render(<DashboardPage />);

    expect(await screen.findByText(/1 visite issue d'une IA · 1 avec action/)).toBeTruthy();
    expect(screen.getByText(/Réserver 1 · Appeler 1/)).toBeTruthy();
  });

  it("relance une requête après le remontage StrictMode (nettoyage libère la requête)", async () => {
    get.mockResolvedValue(SUMMARY);
    render(
      <StrictMode>
        <DashboardPage />
      </StrictMode>
    );

    // Montage → démontage → remontage : sans libération **immédiate** de la
    // requête annulée, le remontage croirait une requête encore en vol et
    // resterait bloqué sur les squelettes (aucune donnée affichée).
    expect(await screen.findByText(/des 9 visites mesurées/)).toBeTruthy();
    expect(screen.getByText("GPTBot")).toBeTruthy();
  });
});

/** Infobulle unique : la date et **les deux** valeurs exactes, au survol comme au clavier. */
describe("Courbe — infobulle et zone non mesurée", () => {
  it("affiche la date et les deux valeurs dans la même infobulle (survol, clavier)", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("GPTBot");

    const hit = screen.getByRole("button", {
      name: "04 décembre 2026 : 5 visites, 1 avec action",
    });
    fireEvent.mouseEnter(hit);
    let tip = screen.getByRole("tooltip");
    expect(within(tip).getByText("04 décembre 2026")).toBeTruthy();
    expect(within(tip).getByText("Visites :")).toBeTruthy();
    expect(within(tip).getByText("Visites avec action :")).toBeTruthy();
    expect(within(tip).getByText("5")).toBeTruthy();
    expect(within(tip).getByText("1")).toBeTruthy();

    fireEvent.mouseLeave(hit);
    expect(screen.queryByRole("tooltip")).toBeNull();

    // Le focus clavier ouvre la même infobulle.
    const other = screen.getByRole("button", {
      name: "05 décembre 2026 : 4 visites, 2 avec action",
    });
    fireEvent.focus(other);
    tip = screen.getByRole("tooltip");
    expect(within(tip).getByText("05 décembre 2026")).toBeTruthy();
    expect(within(tip).getByText("4")).toBeTruthy();
    fireEvent.blur(other);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("garde l'infobulle après un toucher malgré un survol synthétisé (mobile)", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("GPTBot");

    const hit = screen.getByRole("button", {
      name: "04 décembre 2026 : 5 visites, 1 avec action",
    });
    // Toucher : la sélection tactile ouvre l'infobulle (date + deux valeurs).
    fireEvent.touchStart(hit);
    let tip = screen.getByRole("tooltip");
    expect(within(tip).getByText("04 décembre 2026")).toBeTruthy();
    expect(within(tip).getByText("Visites :")).toBeTruthy();
    expect(within(tip).getByText("Visites avec action :")).toBeTruthy();
    expect(within(tip).getByText("5")).toBeTruthy();
    expect(within(tip).getByText("1")).toBeTruthy();

    // Chromium synthétise ensuite la séquence souris complète :
    // mouseenter → mousedown → **focus** → mouseup → click → mouseleave.
    // Le focus donné au bouton ne doit **pas** lever la garde tactile, sinon la
    // sortie de survol qui suit refermerait l'infobulle.
    fireEvent.mouseEnter(hit);
    fireEvent.mouseDown(hit);
    fireEvent.focus(hit);
    fireEvent.mouseUp(hit);
    fireEvent.click(hit);
    fireEvent.mouseLeave(hit);
    tip = screen.getByRole("tooltip");
    expect(within(tip).getByText("04 décembre 2026")).toBeTruthy();
    expect(within(tip).getByText("5")).toBeTruthy();
    expect(within(tip).getByText("1")).toBeTruthy();

    // Un second toucher sur un autre point déplace l'infobulle.
    const other = screen.getByRole("button", {
      name: "05 décembre 2026 : 4 visites, 2 avec action",
    });
    fireEvent.touchStart(other);
    tip = screen.getByRole("tooltip");
    expect(within(tip).getByText("05 décembre 2026")).toBeTruthy();

    // Un focus **clavier** (sans appui préalable) reprend la main : la sortie de
    // survol referme alors l'infobulle comme d'habitude.
    const third = screen.getByRole("button", {
      name: "04 décembre 2026 : 5 visites, 1 avec action",
    });
    fireEvent.focus(third);
    expect(within(screen.getByRole("tooltip")).getByText("04 décembre 2026")).toBeTruthy();
    fireEvent.mouseLeave(third);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("identifie la zone « avant le début de la mesure » et laisse un jour non mesuré vide", async () => {
    get.mockResolvedValue(SUMMARY);
    render(<DashboardPage />);
    await screen.findByText("GPTBot");

    expect(screen.getByText("Avant le début de la mesure")).toBeTruthy();

    // Un jour sans mesure n'a aucune valeur : l'infobulle le dit explicitement.
    const hit = screen.getByRole("button", {
      name: "03 décembre 2026 : non couvert (mesure non démarrée)",
    });
    fireEvent.click(hit);
    const tip = screen.getByRole("tooltip");
    expect(within(tip).getByText("Non mesuré (avant le début de la mesure)")).toBeTruthy();
  });

  it("garde les deux marqueurs lisibles quand visites = avec action", async () => {
    get.mockResolvedValue({
      ...SUMMARY,
      cards: {
        ...SUMMARY.cards,
        visits: {
          ...SUMMARY.cards.visits,
          series: {
            unit: "visites",
            totals: { visits: 3, action_visits: 3 },
            points: [{ day: "2026-12-04", covered: true, visits: 3, action_visits: 3 }],
          },
        },
      },
    });
    render(<DashboardPage />);
    await screen.findByText("GPTBot");

    const hit = screen.getByRole("button", {
      name: "04 décembre 2026 : 3 visites, 3 avec action",
    });
    fireEvent.mouseEnter(hit);
    const tip = screen.getByRole("tooltip");
    // Les deux séries portent la même valeur : les deux restent affichées.
    expect(within(tip).getAllByText("3")).toHaveLength(2);
  });
});

/**
 * Mode « Aujourd'hui · en direct » : la courbe passe à l'heure et la page se
 * rafraîchit toutes les 10 s **tant que l'onglet est visible**, sans vider la
 * page (aucun état « chargement » pendant le rafraîchissement silencieux).
 */
const LIVE_SUMMARY = {
  ...SUMMARY,
  period: {
    ...SUMMARY.period,
    key: "today",
    label: "Aujourd'hui",
    start: "2026-12-10T00:00:00Z",
    end: "2026-12-10T08:00:00Z",
    granularity: "hour",
    live: true,
    coverage: "full",
    compare: false,
  },
  cards: {
    ...SUMMARY.cards,
    visits: {
      status: "ok",
      sessions: 9,
      top_pages: [{ path: "/chambres", sessions: 3 }],
      series: {
        unit: "visites",
        granularity: "hour",
        totals: { visits: 9, action_visits: 2 },
        points: [
          { hour: "00:00", slot: "2026-12-10T00:00:00+01:00", covered: true, visits: 1, action_visits: 0 },
          { hour: "08:00", slot: "2026-12-10T08:00:00+01:00", covered: true, visits: 3, action_visits: 2 },
        ],
      },
    },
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
    expect(screen.getByText(/des 9 visites mesurées/)).toBeTruthy();

    const before = get.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    // Un rafraîchissement a bien été déclenché au bout de 10 s.
    expect(get.mock.calls.length).toBeGreaterThan(before);
    // La requête est encore en vol : la page **conserve** ses données (pas de clignotement).
    expect(screen.queryByText("visites mesurées")).toBeTruthy();

    // À réception, la nouvelle donnée remplace l'ancienne sans rechargement.
    await act(async () => {
      resolveRefresh({
        ...LIVE_SUMMARY,
        cards: {
          ...LIVE_SUMMARY.cards,
          visits: { ...LIVE_SUMMARY.cards.visits, sessions: 12 },
        },
      });
      await Promise.resolve();
    });
    expect(screen.getByText("12")).toBeTruthy();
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
          visits: { ...LIVE_SUMMARY.cards.visits, sessions: 33 },
        },
      });
      await Promise.resolve();
    });
    expect(screen.getByText("33")).toBeTruthy();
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
    expect(await screen.findByText(/des 9 visites mesurées/)).toBeTruthy();

    // La réponse « 7 j » arrive après coup : elle ne doit pas écraser l'écran.
    await act(async () => {
      resolveWeek({
        ...SUMMARY,
        cards: {
          ...SUMMARY.cards,
          visits: { ...SUMMARY.cards.visits, sessions: 77 },
        },
      });
      await Promise.resolve();
    });
    expect(screen.queryByText("77")).toBeNull();
  });
});
