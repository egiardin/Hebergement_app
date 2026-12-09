/**
 * États de synchronisation JMAP, conservés **par utilisateur** (T18).
 *
 * Chaque état (`Email`, `Mailbox`, `Thread`, `EmailSubmission`) sert au
 * **rattrapage** : au retour d'une coupure ou d'une longue absence, on demande au
 * serveur ce qui a changé *depuis cet état* au lieu de tout recharger. Un état
 * trop ancien fait répondre `resync` : le client repart alors de zéro.
 *
 * Le stockage est indexé par identifiant d'utilisateur, puis par **adresse**
 * (identifiant de boîte) : deux membres d'une même organisation sur le même poste
 * n'héritent jamais des états l'un de l'autre.
 */

const STORE_KEY = "pierre.workspace.sync";

function readStore() {
  try {
    const raw = window.localStorage.getItem(STORE_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function writeStore(map) {
  try {
    window.localStorage.setItem(STORE_KEY, JSON.stringify(map));
  } catch {
    /* stockage indisponible : la synchronisation reste en mémoire seulement */
  }
}

/** États connus de l'utilisateur, indexés par identifiant de boîte (adresse). */
export function loadSyncStates(userId) {
  if (userId === null || userId === undefined) return {};
  const saved = readStore()[String(userId)];
  return saved && typeof saved === "object" ? saved : {};
}

/** Enregistre les états de l'utilisateur (par boîte) sous sa clé propre. */
export function saveSyncStates(userId, states) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  store[String(userId)] = states && typeof states === "object" ? states : {};
  writeStore(store);
}

/** Oublie les états d'un utilisateur (déconnexion) — aucune donnée résiduelle. */
export function forgetSyncStates(userId) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  delete store[String(userId)];
  writeStore(store);
}
