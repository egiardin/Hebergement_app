import { describe, expect, it } from "vitest";

import { quoteForward, quoteReply } from "./compose.js";

/**
 * Citation d'un message **reçu** dans une réponse ou un transfert.
 *
 * Pour ce MVP, le corps cité est rendu en **texte échappé** : il n'est jamais
 * réinjecté comme HTML dans la fenêtre de rédaction. Un HTML piégé ne peut donc
 * ni s'exécuter dans l'éditeur ni repartir tel quel chez le destinataire. Seule
 * la rédaction de l'utilisateur reste enrichie.
 */

const MALICIOUS = {
  from: { name: "Client", email: "client@hotel-pilote.pierre-ai.fr" },
  date: "2026-12-21T10:00:00Z",
  html_body:
    "<p>Bonjour</p>" +
    '<img src="x" onerror="window.__xss=1">' +
    "<script>window.__xss=1</script>" +
    '<iframe src="https://exemple.test"></iframe>' +
    '<a href="javascript:alert(1)">lien</a>',
};

describe("citation d'un message reçu", () => {
  it("cite le corps d'une réponse en texte échappé, sans HTML exécutable", () => {
    const html = quoteReply(MALICIOUS);
    expect(html).not.toMatch(/onerror/i);
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/<iframe/i);
    expect(html).not.toMatch(/javascript:/i);
    expect(html).not.toContain("__xss");
    expect(html).toContain("Bonjour");
  });

  it("cite aussi le corps d'un transfert en texte échappé", () => {
    const html = quoteForward(MALICIOUS, "Tarifs 2026");
    expect(html).not.toMatch(/onerror/i);
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/javascript:/i);
    expect(html).not.toContain("__xss");
    expect(html).toContain("Tarifs 2026");
  });

  it("ne reprend aucune balise du message reçu (le texte reste lisible)", () => {
    const html = quoteReply({
      from: { name: "Client", email: "client@exemple.test" },
      date: "2026-12-21T10:00:00Z",
      html_body:
        '<p><strong>Tarifs</strong> : <a href="https://exemple.test/tarifs">voir</a></p>',
    });
    expect(html).toContain("Tarifs");
    expect(html).toContain("voir");
    expect(html).toContain("<blockquote>");
    // Aucun élément du message reçu n'est réinjecté comme balise.
    expect(html).not.toContain("<strong>");
    expect(html).not.toContain("<a ");
    expect(html).not.toContain("<img");
  });

  it("replie sur le texte brut échappé quand il n'y a pas de corps HTML", () => {
    const html = quoteReply({
      from: { name: "Client", email: "client@exemple.test" },
      text_body: "<b>pas du HTML</b>",
    });
    expect(html).toContain("&lt;b&gt;pas du HTML&lt;/b&gt;");
    expect(html).not.toContain("<b>pas du HTML</b>");
  });

  it("date la citation du jour même sans « Le aujourd'hui »", () => {
    const html = quoteReply({
      from: { name: "Accueil", email: "accueil@exemple.test" },
      date: new Date().toISOString(),
      text_body: "Bonjour",
    });
    expect(html).toContain("Aujourd'hui à");
    expect(html).toContain(", Accueil a écrit :");
    expect(html).not.toContain("Le aujourd");
    expect(html).not.toContain("le aujourd");
  });

  it("garde la préposition « le » pour une citation plus ancienne", () => {
    const html = quoteReply({
      from: { name: "Accueil", email: "accueil@exemple.test" },
      date: "2020-01-02T09:30:00Z",
      text_body: "Bonjour",
    });
    expect(html).toContain(", Accueil a écrit :");
    expect(html).toMatch(/le .+/);
    expect(html).not.toContain("Aujourd'hui");
  });
});
