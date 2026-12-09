/**
 * Suggestions de destinataires (T17), **bornées au périmètre autorisé**.
 *
 * Deux sources seulement, toutes deux issues de données que l'utilisateur voit
 * déjà : les **adresses de l'organisation** (colleagues) et les **correspondants
 * récents** (expéditeurs des conversations chargées). Aucune adresse extérieure
 * arbitraire n'est proposée. Fonction pure, testable sans réseau.
 */
import { parseRecipients } from "./compose.js";

/**
 * Construit la liste de suggestions, dédoublonnée et privée des adresses déjà
 * saisies (`exclude`) et de l'adresse d'expédition (`own`).
 */
export function recipientSuggestions({
  accounts = [],
  threads = [],
  own = [],
  exclude = [],
  query = "",
  limit = 8,
} = {}) {
  const blocked = new Set(
    [...own, ...exclude].map((value) => String(value || "").trim().toLowerCase())
  );
  const seen = new Set();
  const out = [];

  const push = (email, name, kind) => {
    const clean = String(email || "").trim();
    const key = clean.toLowerCase();
    if (!clean || blocked.has(key) || seen.has(key)) return;
    seen.add(key);
    out.push({ email: clean, name: String(name || "").trim(), kind });
  };

  accounts.forEach((account) => push(account.address, account.display_name, "org"));
  (threads?.items || []).forEach((thread) =>
    push(thread?.from?.email, thread?.from?.name, "recent")
  );

  const needle = String(query || "").trim().toLowerCase();
  const filtered = needle
    ? out.filter(
        (item) =>
          item.email.toLowerCase().includes(needle) ||
          item.name.toLowerCase().includes(needle)
      )
    : out;
  return filtered.slice(0, limit);
}

/**
 * Adresses déjà présentes dans une saisie de destinataires (sert à ne pas
 * re-proposer ce qui est déjà là). Le dernier fragment en cours de frappe est
 * ignoré : il n'a pas encore été validé par une virgule.
 */
export function enteredRecipients(value) {
  const parts = String(value || "").split(/[,;]/);
  return parseRecipients(parts.slice(0, -1).join(","));
}
