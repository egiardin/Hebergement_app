import { describe, expect, it } from "vitest";

import { previousDayLabel } from "./DashboardPage.jsx";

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
