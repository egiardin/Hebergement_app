/**
 * Préférences d'affichage **personnelles**, propres à chaque utilisateur (T16).
 *
 * Elles vivent dans le stockage local, sous une clé par identifiant
 * d'utilisateur : deux membres d'une même organisation sur un même poste
 * gardent donc des réglages **distincts** (la recette l'exige). Les réglages
 * d'**adresse** (nom affiché, couleur, signature) ne sont pas ici : ils sont
 * persistés côté serveur (`PATCH /mail/accounts/{id}/settings`).
 */

const STORE_KEY = "pierre.workspace.prefs";

/** Choix de tri de la liste des conversations. */
export const SORT_OPTIONS = [
  { value: "standard", label: "Plus récent d’abord" },
  { value: "unread", label: "Non lus d’abord" },
  { value: "starred", label: "Suivis d’abord" },
];

/** Choix de densité d'affichage des listes (confort de lecture, T19). */
export const DENSITY_OPTIONS = [
  { value: "comfort", label: "Confortable" },
  { value: "compact", label: "Compacte" },
];

export const DEFAULT_PREFS = {
  sort: "standard",
  // Mode hors connexion (T18) : désactivé par défaut (le cahier le veut
  // « activable »). `sharedDevice` empêche toute conservation après fermeture.
  offline: false,
  sharedDevice: false,
  // Raccourcis clavier (T19) : **activés par défaut** (schéma type Gmail),
  // désactivables depuis Réglages pour respecter WCAG 2.2 SC 2.1.4 (les
  // raccourcis sur lettre seule doivent pouvoir être coupés).
  shortcuts: true,
  // Densité des listes : « comfort » (défaut) ou « compact ».
  density: "comfort",
  // Notifications bureau (T20) : **désactivées par défaut** (opt-in). Le
  // navigateur demande son autorisation à l'activation ; rien ne s'affiche
  // tant qu'elle n'est pas accordée.
  notifications: false,
};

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
    /* stockage indisponible : les préférences retombent sur les valeurs par défaut */
  }
}

/** Préférences de l'utilisateur ; valeurs par défaut si rien n'est enregistré. */
export function loadPrefs(userId) {
  if (userId === null || userId === undefined) return { ...DEFAULT_PREFS };
  const saved = readStore()[String(userId)];
  return saved && typeof saved === "object"
    ? { ...DEFAULT_PREFS, ...saved }
    : { ...DEFAULT_PREFS };
}

/** Enregistre un ou plusieurs réglages pour l'utilisateur. */
export function savePrefs(userId, patch) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  const key = String(userId);
  store[key] = { ...DEFAULT_PREFS, ...(store[key] || {}), ...patch };
  writeStore(store);
}

/**
 * Ordonne les conversations selon la préférence : « non lus d'abord » remonte
 * les conversations non lues, « suivis d'abord » celles marquées d'une étoile.
 * Le tri est **stable** — à critère égal, l'ordre du serveur (date décroissante)
 * est conservé, donc rien n'est mélangé.
 */
export function sortThreads(items, sort) {
  if (sort !== "unread" && sort !== "starred") return items;
  const rank = (item) => {
    if (sort === "unread") return item.is_unread ? 0 : 1;
    return item.is_starred ? 0 : 1;
  };
  return [...items].sort((left, right) => rank(left) - rank(right));
}
