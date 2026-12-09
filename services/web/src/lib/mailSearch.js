/**
 * Formulaire de recherche avancée → requête texte du webmail.
 *
 * Ce miroir de `build_query` (`services/api/app/services/mail_search.py`) garantit
 * que la saisie libre et le formulaire produisent **la même requête**, donc les
 * mêmes identifiants de résultats : le serveur n'a qu'un seul parseur.
 */

// Valeurs du formulaire, dans l'ordre de la requête reconstruite.
const FIELDS = ["from", "to", "cc", "subject", "label", "in"];
const INSTANTS = ["after", "before"];
const SIZES = ["larger", "smaller"];
const RELATIVES = ["older_than", "newer_than"];
const IS_VALUES = ["read", "unread", "starred", "important", "muted", "snoozed"];

const NEEDS_QUOTE = /\s|"/;

/** Entoure de guillemets quand la valeur contient un espace ou un guillemet. */
function quote(value) {
  return NEEDS_QUOTE.test(value) ? `"${value}"` : value;
}

/** Construit la requête texte équivalente aux critères du formulaire avancé. */
export function buildSearchQuery(fields) {
  const parts = [];
  const text = String(fields.text || "").trim();
  if (text) parts.push(quote(text));
  for (const name of FIELDS) {
    const value = String(fields[name] || "").trim();
    if (value) parts.push(`${name}:${quote(value)}`);
  }
  for (const name of [...INSTANTS, ...SIZES, ...RELATIVES]) {
    const value = String(fields[name] || "").trim();
    if (value) parts.push(`${name}:${value}`);
  }
  const states = Array.isArray(fields.is) ? fields.is : [fields.is];
  for (const state of states) {
    const value = String(state || "").trim();
    if (value && IS_VALUES.includes(value)) parts.push(`is:${value}`);
  }
  if (fields.has_attachment) parts.push("has:attachment");
  return parts.join(" ");
}
