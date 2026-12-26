/**
 * Logique de composition partagée par la fenêtre de rédaction et le lecteur de
 * fil : saisie des destinataires, réponse, « répondre à tous » et transfert.
 * Fonctions pures, sans accès au réseau ni à l'état applicatif.
 */
import { displayName, fullDate } from "./format.js";
import { htmlToText, sanitizeHtml } from "./sanitize.js";

/** Décode une saisie libre (virgules, points-virgules, retours) en liste d'adresses. */
export function parseRecipients(value) {
  return String(value || "")
    .split(/[,;\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/** Supprime les doublons de façon insensible à la casse, en gardant l'ordre. */
function dedupe(emails) {
  const seen = new Set();
  const result = [];
  for (const email of emails) {
    const key = email.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(email);
  }
  return result;
}

/** Adresses d'une liste, dédoublonnées et privées des adresses de l'utilisateur. */
function addresses(list, ownSet) {
  return (list || [])
    .map((item) => (typeof item === "string" ? item : item?.email))
    .filter(Boolean)
    .map((email) => email.trim())
    .filter((email) => email && !ownSet.has(email.toLowerCase()));
}

/**
 * Destinataires d'une réponse. `Reply-To` prime sur l'expéditeur ; en mode
 * « répondre à tous », on reprend To et Cc du message, on retire les adresses de
 * l'utilisateur et on supprime les doublons (une adresse déjà en To ne revient
 * pas en Cc).
 */
export function replyRecipients(message, { all = false, own = [] } = {}) {
  const ownSet = new Set(own.map((value) => String(value).toLowerCase()));
  const primary = addresses(
    message?.reply_to?.length ? message.reply_to : [message?.from],
    ownSet
  );
  if (!all) return { to: dedupe(primary).slice(0, 1), cc: [] };

  const to = dedupe([...primary, ...addresses(message?.to, ownSet)]);
  const inTo = new Set(to.map((email) => email.toLowerCase()));
  const cc = dedupe(addresses(message?.cc, ownSet)).filter(
    (email) => !inTo.has(email.toLowerCase())
  );
  return { to, cc };
}

/** Ajoute un préfixe d'objet s'il n'est pas déjà présent (« Re: », « Fwd: »). */
export function replySubject(subject, prefix) {
  const clean = (subject || "").trim();
  if (!clean) return prefix;
  const pattern = new RegExp(`^${prefix}\\s*:`, "i");
  return pattern.test(clean) ? clean : `${prefix}: ${clean}`;
}

function escapeHtml(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** Convertit un texte simple saisi au clavier en HTML minimal (paragraphes). */
export function textToHtml(text) {
  return String(text || "")
    .split(/\n{2,}/)
    .map((block) => `<p>${escapeHtml(block).replace(/\n/g, "<br/>")}</p>`)
    .join("");
}

/**
 * Corps cité d'une réponse ou d'un transfert.
 *
 * Le corps vient d'un message **reçu** : pour ce MVP, il est cité en **texte
 * échappé**, jamais réinjecté comme HTML. Le contenu du message est d'abord
 * assaini (mêmes règles que la lecture : `script`, `iframe`, attributs
 * d'événement et URL `javascript:` retirés), puis réduit en texte et échappé.
 * Un HTML piégé ne peut donc ni s'exécuter dans la fenêtre de rédaction ni
 * repartir tel quel chez le destinataire, et aucune image distante ne charge.
 * Seule la rédaction de l'utilisateur reste enrichie.
 */
function quoteBody(message) {
  const source = message?.html_body
    ? htmlToText(sanitizeHtml(message.html_body))
    : String(message?.text_body || "");
  return `<p>${escapeHtml(source).replace(/\n/g, "<br/>")}</p>`;
}

/**
 * Date de citation d'une réponse. `fullDate` renvoie « aujourd'hui à 14:57 »
 * pour le jour même : on **capitalise** (« Aujourd'hui à 14:57 ») au lieu de
 * préfixer « Le », qui donnait « Le aujourd'hui à… ». Les autres jours gardent
 * la préposition (« le sam. 21 déc. 10:00 »).
 */
function quoteDate(value) {
  const when = fullDate(value);
  if (!when) return "";
  if (when.startsWith("aujourd")) return when.charAt(0).toUpperCase() + when.slice(1);
  return `le ${when}`;
}

/** Citation d'origine pour une réponse (v1) : auteur, date, puis corps cité. */
export function quoteReply(message) {
  const who = displayName(message?.from) || "?";
  const when = quoteDate(message?.date);
  const intro = when ? `${when}, ${who} a écrit :` : `${who} a écrit :`;
  return `<p></p><p>${escapeHtml(intro)}</p><blockquote>${quoteBody(message)}</blockquote>`;
}

/** En-tête et corps d'origine pour un transfert. */
export function quoteForward(message, subject) {
  const who = displayName(message?.from) || "?";
  const email = message?.from?.email || "";
  const when = message?.date ? fullDate(message.date) : "";
  return (
    "<p></p><p>---------- Message transféré ----------</p>" +
    `<p>De : ${escapeHtml(who)} &lt;${escapeHtml(email)}&gt;<br/>` +
    `Date : ${escapeHtml(when)}<br/>` +
    `Objet : ${escapeHtml(subject || "")}</p>` +
    `<blockquote>${quoteBody(message)}</blockquote>`
  );
}
