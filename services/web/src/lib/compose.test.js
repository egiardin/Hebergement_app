import { describe, expect, it } from "vitest";

import { quoteForward, quoteReply } from "./compose.js";

/**
 * Le corps cité d'une réponse ou d'un transfert vient d'un message **reçu** : il
 * est assaini avant d'être réinjecté dans la fenêtre de rédaction. Sans ce
 * filtre, un HTML piégé s'exécuterait dans l'éditeur et repartirait tel quel
 * chez le destinataire.
 */

const MALICIOUS = {
  from: { name: "Client", email: "client@hotel-pilote.hotel-ai.com" },
  date: "2026-12-21T10:00:00Z",
  html_body:
    "<p>Bonjour</p>" +
    '<img src="x" onerror="window.__xss=1">' +
    "<script>window.__xss=1</script>" +
    '<iframe src="https://exemple.test"></iframe>' +
    '<a href="javascript:alert(1)">lien</a>',
};

describe("citation d'un message reçu", () => {
  it("retire le HTML exécutable du corps cité d'une réponse", () => {
    const html = quoteReply(MALICIOUS);
    expect(html).not.toMatch(/onerror/i);
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/<iframe/i);
    expect(html).not.toMatch(/javascript:/i);
    expect(html).not.toContain("__xss");
    expect(html).toContain("Bonjour");
  });

  it("retire aussi le HTML exécutable d'un transfert", () => {
    const html = quoteForward(MALICIOUS, "Tarifs 2026");
    expect(html).not.toMatch(/onerror/i);
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/javascript:/i);
    expect(html).not.toContain("__xss");
    expect(html).toContain("Tarifs 2026");
  });

  it("conserve la mise en forme et les liens légitimes", () => {
    const html = quoteReply({
      from: { name: "Client", email: "client@exemple.test" },
      date: "2026-12-21T10:00:00Z",
      html_body: '<p><strong>Tarifs</strong> : <a href="https://exemple.test/tarifs">voir</a></p>',
    });
    expect(html).toContain("<strong>Tarifs</strong>");
    expect(html).toContain("https://exemple.test/tarifs");
    expect(html).toContain("<blockquote>");
  });

  it("replie sur le texte brut échappé quand il n'y a pas de corps HTML", () => {
    const html = quoteReply({
      from: { name: "Client", email: "client@exemple.test" },
      text_body: "<b>pas du HTML</b>",
    });
    expect(html).toContain("&lt;b&gt;pas du HTML&lt;/b&gt;");
    expect(html).not.toContain("<b>pas du HTML</b>");
  });
});
