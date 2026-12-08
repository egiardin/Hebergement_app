/**
 * Assainissement du HTML entrant (corps de message fourni par le serveur).
 *
 * Politique de sécurité :
 * - on retire les nœuds exécutables (script, iframe, object, embed…) et les
 *   attributs d'événement, ainsi que les URL `javascript:` / `data:text/html` ;
 * - les liens s'ouvrent dans un nouvel onglet sans fuite de référent ;
 * - **images distantes** bloquées par défaut (pas de fuite de lecture vers
 *   l'expéditeur) : leur `src` est retiré et elles sont marquées
 *   `data-blocked-remote` jusqu'à accord explicite (`allowRemoteImages`) ;
 * - **images incorporées** (`cid:`) résolues vers une pièce jointe du message
 *   (`inlineImages`) sous forme d'URL d'objet locale ; sans correspondance elles
 *   sont supprimées, faute de quoi elles n'afficheraient qu'une icône brisée.
 *
 * Le contenu est ensuite rendu dans le flux normal de l'application.
 */
import { cidToken } from "./attachments.js";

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
const REMOTE_IMAGE = /^\s*https?:\/\//i;
const CID_IMAGE = /^\s*cid:/i;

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

function applyImagePolicy(doc, allowRemoteImages, inlineImages) {
  doc.querySelectorAll("img").forEach((image) => {
    const src = image.getAttribute("src") || "";
    if (CID_IMAGE.test(src)) {
      const url = inlineImages?.[cidToken(src)];
      if (url) image.setAttribute("src", url);
      else image.remove();
      return;
    }
    if (REMOTE_IMAGE.test(src) && !allowRemoteImages) {
      image.removeAttribute("src");
      image.setAttribute("data-blocked-remote", "true");
      if (!image.getAttribute("alt")) image.setAttribute("alt", "Image distante bloquée");
    }
  });
}

export function sanitizeHtml(html, { allowRemoteImages = false, inlineImages = null } = {}) {
  if (!html) return "";
  const parser = new DOMParser();
  const doc = parser.parseFromString(html, "text/html");
  clean(doc.body);
  applyImagePolicy(doc, allowRemoteImages, inlineImages);
  doc.querySelectorAll("a[href]").forEach((link) => {
    link.setAttribute("target", "_blank");
    link.setAttribute("rel", "noopener noreferrer");
  });
  return doc.body.innerHTML;
}

/** Compte les images distantes d'un HTML brut (pour proposer « Afficher les images »). */
export function countRemoteImages(html) {
  if (!html) return 0;
  const doc = new DOMParser().parseFromString(html, "text/html");
  return Array.from(doc.querySelectorAll("img[src]")).filter((image) =>
    REMOTE_IMAGE.test(image.getAttribute("src") || "")
  ).length;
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
