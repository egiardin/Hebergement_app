import { describe, expect, it } from "vitest";

import { countRemoteImages, htmlToText, sanitizeHtml } from "./sanitize.js";

/**
 * Assainissement du HTML **lu** (corps d'un message affiché dans le lecteur de
 * fil). C'est la politique commune à toutes les insertions de HTML reçu : le
 * contenu exécutable est retiré et les images distantes restent bloquées par
 * défaut (pas de fuite de lecture vers l'expéditeur).
 */

describe("assainissement du HTML lu", () => {
  it("retire les nœuds exécutables, les attributs d'événement et les URL dangereuses", () => {
    const html = sanitizeHtml(
      "<p>Bonjour</p>" +
        "<script>window.__xss=1</script>" +
        '<iframe src="https://exemple.test"></iframe>' +
        '<a href="javascript:alert(1)">lien</a>' +
        '<img src="x" onerror="window.__xss=1">'
    );
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/<iframe/i);
    expect(html).not.toMatch(/onerror/i);
    expect(html).not.toMatch(/javascript:/i);
    expect(html).not.toContain("__xss");
    expect(html).toContain("Bonjour");
  });

  it("bloque les images distantes par défaut", () => {
    const html = sanitizeHtml('<img src="https://pistage.test/p.gif" alt="suivi">');
    expect(html).not.toContain("pistage.test");
    expect(html).toContain("data-blocked-remote");
    expect(countRemoteImages('<img src="https://pistage.test/p.gif">')).toBe(1);
  });

  it("affiche les images distantes seulement sur accord explicite", () => {
    const html = sanitizeHtml('<img src="https://exemple.test/p.gif">', {
      allowRemoteImages: true,
    });
    expect(html).toContain("https://exemple.test/p.gif");
    expect(html).not.toContain("data-blocked-remote");
  });

  it("ouvre les liens dans un nouvel onglet sans fuite de référent", () => {
    const html = sanitizeHtml('<a href="https://exemple.test">lien</a>');
    expect(html).toContain('target="_blank"');
    expect(html).toContain("noopener noreferrer");
  });

  it("convertit le HTML assaini en texte lisible", () => {
    expect(htmlToText("<p>Bonjour<br/>le monde</p>")).toContain("Bonjour");
  });
});
