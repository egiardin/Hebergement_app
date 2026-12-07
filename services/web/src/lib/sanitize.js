/**
 * Assainissement minimal du HTML entrant (corps de message fourni par le serveur).
 *
 * On retire les nœuds exécutables et les attributs d'événement ainsi que les URL
 * `javascript:`. Le contenu est ensuite rendu dans le flux normal de l'application.
 */
const BLOCKED_TAGS = new Set([
  "script",
  "iframe",
  "object",
  "embed",
  "link",
  "meta",
  "base",
  "form",
  "input",
  "button",
  "textarea",
  "select",
]);

const URL_ATTRIBUTES = ["href", "src", "xlink:href", "action", "formaction"];

function isUnsafeUrl(value) {
  const normalized = value.replace(/\s+/g, "").toLowerCase();
  return normalized.startsWith("javascript:") || normalized.startsWith("data:text/html");
}

function clean(node) {
  const children = Array.from(node.childNodes);
  for (const child of children) {
    if (child.nodeType === Node.ELEMENT_NODE) {
      if (BLOCKED_TAGS.has(child.tagName.toLowerCase())) {
        child.remove();
        continue;
      }
      for (const attribute of Array.from(child.attributes)) {
        const name = attribute.name.toLowerCase();
        if (name.startsWith("on")) {
          child.removeAttribute(attribute.name);
          continue;
        }
        if (URL_ATTRIBUTES.includes(name) && isUnsafeUrl(attribute.value)) {
          child.removeAttribute(attribute.name);
        }
      }
      clean(child);
    }
  }
}

export function sanitizeHtml(html) {
  if (!html) return "";
  const parser = new DOMParser();
  const doc = parser.parseFromString(html, "text/html");
  clean(doc.body);
  // Les liens de messages s'ouvrent dans un nouvel onglet sans fuite de référent.
  doc.querySelectorAll("a[href]").forEach((link) => {
    link.setAttribute("target", "_blank");
    link.setAttribute("rel", "noopener noreferrer");
  });
  return doc.body.innerHTML;
}

/** Convertit un HTML assaini en texte brut lisible (aperçu, repli). */
export function htmlToText(html) {
  if (!html) return "";
  const doc = new DOMParser().parseFromString(html, "text/html");
  return doc.body.textContent || "";
}

/**
 * Replie chaque citation (`blockquote`) dans un bloc `details/summary` natif,
 * pour que les réponses citées restent masquées jusqu'au clic, sans script.
 */
export function collapseQuotes(html) {
  if (!html) return "";
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll("blockquote").forEach((quote) => {
    if (quote.closest("details")) return;
    const details = doc.createElement("details");
    details.className = "mail-quote";
    const summary = doc.createElement("summary");
    summary.textContent = "Afficher la citation";
    details.appendChild(summary);
    quote.replaceWith(details);
    details.appendChild(quote);
  });
  return doc.body.innerHTML;
}
