/**
 * Mode hors connexion (T18 — tranche B) : cache local et file d'actions.
 *
 * Le cache vit dans **IndexedDB** (`pierre.workspace.offline`) et n'est écrit que
 * si l'utilisateur a **activé** le mode hors connexion dans les Réglages. Chaque
 * enregistrement est cloisonné par **utilisateur → organisation → adresse** : deux
 * membres d'un même poste, ou deux adresses, ne partagent jamais la moindre donnée.
 *
 * Trois familles de données sont conservées : les **listes de conversations** et
 * les **fils ouverts** (lecture hors connexion), les **pièces jointes** déjà
 * ouvertes, et une **file d'actions** de classement + brouillon rejouée à la
 * reconnexion. Les **envois** ne sont jamais mis en file : la remise reste
 * explicite et idempotente (T13).
 *
 * Bornes : **30 jours** et **200 Mo**, avec purge des usages les plus anciens
 * (LRU). Le mode « appareil partagé » bascule le cache **en mémoire seulement** :
 * rien ne subsiste après la fermeture de l'onglet.
 *
 * **Échéance d'accès** : un collaborateur externe porte une date de fin ; une
 * fois atteinte, le cache local **cesse de servir** la moindre donnée (lectures,
 * file d'actions), **même onglet déjà ouvert** — la copie locale ne prolonge
 * jamais un accès terminé. Le serveur reste la référence (il refuse alors les
 * requêtes, y compris celles d'une session ouverte).
 */

const DB_NAME = "pierre.workspace.offline";
const DB_VERSION = 1;
const STORE_CACHE = "cache";
const STORE_QUEUE = "queue";

/** Durée de conservation d'une entrée locale : 30 jours. */
export const MAX_AGE_MS = 30 * 24 * 60 * 60 * 1000;
/** Taille maximale du cache local : 200 Mo (purge LRU au-delà). */
export const MAX_BYTES = 200 * 1024 * 1024;

/** Contexte de session : qui, quelle organisation, quels réglages, quelle fin. */
let session = { userId: null, orgId: null, enabled: false, shared: false, expiresAt: null };

/** Repli **en mémoire** (appareil partagé, ou IndexedDB indisponible). */
const memory = { cache: new Map(), queue: new Map(), seq: 0 };

/** Échéance d'accès (ms) lue de la session ; `null` = accès sans terme. */
function expiresAtMs(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = typeof value === "number" ? value : Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Vrai quand l'échéance d'accès de la session est atteinte. Le cache cesse alors
 * de servir la moindre donnée : la copie locale ne prolonge pas un accès fini.
 */
export function accessExpired() {
  return session.expiresAt !== null && Date.now() >= session.expiresAt;
}

/** Le cache n'est écrit (ni lu) que si le mode est activé, l'utilisateur
 * identifié et son accès **non expiré**. */
function active() {
  if (accessExpired()) return false;
  return session.enabled && session.userId !== null && session.userId !== undefined;
}

/** Cloisonnement : utilisateur → organisation → adresse. */
function scopeFor(mailboxId) {
  return `${session.userId}:${session.orgId ?? 0}:${mailboxId}`;
}

/**
 * Déclare la session courante (utilisateur, organisation, réglages). Appelé par
 * le fournisseur de messagerie à chaque changement d'utilisateur ou de réglage.
 */
export function setSession({ user, enabled, shared }) {
  session = {
    userId: user?.id ?? null,
    orgId: user?.org_id ?? null,
    enabled: Boolean(enabled),
    shared: Boolean(shared),
    expiresAt: expiresAtMs(user?.access_expires_at),
  };
}

let dbPromise = null;

/** Ouvre (une fois) la base IndexedDB ; `null` si IndexedDB est indisponible. */
function openDb() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve) => {
    if (typeof indexedDB === "undefined") {
      resolve(null);
      return;
    }
    let request;
    try {
      request = indexedDB.open(DB_NAME, DB_VERSION);
    } catch {
      resolve(null);
      return;
    }
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_CACHE)) {
        const store = db.createObjectStore(STORE_CACHE, { keyPath: "key" });
        store.createIndex("usedAt", "usedAt");
      }
      if (!db.objectStoreNames.contains(STORE_QUEUE)) {
        db.createObjectStore(STORE_QUEUE, { keyPath: "key", autoIncrement: true });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => resolve(null);
    request.onblocked = () => resolve(null);
  });
  return dbPromise;
}

/** Attente de la fin d'une transaction (écriture ou suppression). */
function committed(transaction) {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error);
    transaction.onabort = () => reject(transaction.error);
  });
}

/** Résultat d'une requête `IDBRequest` sous forme de promesse. */
function result(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

/** Taille approximative d'une entrée, en octets. */
function byteSize(value) {
  try {
    return new Blob([JSON.stringify(value)]).size;
  } catch {
    return 0;
  }
}

async function putRecord(record) {
  if (session.shared) {
    memory.cache.set(record.key, record);
    return;
  }
  const db = await openDb();
  if (!db) {
    memory.cache.set(record.key, record);
    return;
  }
  const transaction = db.transaction(STORE_CACHE, "readwrite");
  transaction.objectStore(STORE_CACHE).put(record);
  await committed(transaction);
}

async function getRecord(key) {
  if (session.shared) return memory.cache.get(key) || null;
  const db = await openDb();
  if (!db) return memory.cache.get(key) || null;
  const transaction = db.transaction(STORE_CACHE, "readonly");
  return (await result(transaction.objectStore(STORE_CACHE).get(key))) || null;
}

async function allRecords() {
  if (session.shared) return [...memory.cache.values()];
  const db = await openDb();
  if (!db) return [...memory.cache.values()];
  const transaction = db.transaction(STORE_CACHE, "readonly");
  return (await result(transaction.objectStore(STORE_CACHE).getAll())) || [];
}

async function deleteRecords(keys) {
  if (!keys.length) return;
  keys.forEach((key) => memory.cache.delete(key));
  if (session.shared) return;
  const db = await openDb();
  if (!db) return;
  const transaction = db.transaction(STORE_CACHE, "readwrite");
  const store = transaction.objectStore(STORE_CACHE);
  keys.forEach((key) => store.delete(key));
  await committed(transaction);
}

/** Purge les entrées expirées (30 j) puis les plus anciennes jusqu'à la borne. */
async function prune() {
  const records = await allRecords();
  const now = Date.now();
  const doomed = [];
  const live = [];
  for (const record of records) {
    if (now - (record.usedAt || record.savedAt || 0) > MAX_AGE_MS) doomed.push(record.key);
    else live.push(record);
  }
  let total = live.reduce((sum, record) => sum + (record.size || 0), 0);
  if (total > MAX_BYTES) {
    live.sort((left, right) => (left.usedAt || 0) - (right.usedAt || 0));
    for (const record of live) {
      if (total <= MAX_BYTES) break;
      total -= record.size || 0;
      doomed.push(record.key);
    }
  }
  await deleteRecords(doomed);
}

async function writeEntry(mailboxId, kind, key, payload, size) {
  if (!active()) return;
  const now = Date.now();
  const scope = scopeFor(mailboxId);
  await putRecord({
    key: `${scope}|${kind}|${key}`,
    scope,
    userId: session.userId,
    kind,
    payload,
    size: size ?? byteSize(payload),
    savedAt: now,
    usedAt: now,
  });
  await prune();
}

async function readEntry(mailboxId, kind, key) {
  if (!active()) return null;
  const fullKey = `${scopeFor(mailboxId)}|${kind}|${key}`;
  const record = await getRecord(fullKey);
  if (!record) return null;
  if (Date.now() - (record.savedAt || 0) > MAX_AGE_MS) {
    await deleteRecords([fullKey]);
    return null;
  }
  // Marque l'usage récent pour la purge LRU, sans retarder la lecture.
  void putRecord({ ...record, usedAt: Date.now() });
  return record.payload || null;
}

// --- Lecture hors connexion : listes et fils --------------------------------

/** Conserve la liste de conversations d'une portée (dossier, page, recherche). */
export function cacheThreadsList(mailboxId, { folderId, page, query }, data) {
  return writeEntry(mailboxId, "list", `list|${folderId}|${page}|${query || ""}`, data);
}

/** Liste de conversations conservée, ou `null`. */
export function getCachedThreadsList(mailboxId, { folderId, page, query }) {
  return readEntry(mailboxId, "list", `list|${folderId}|${page}|${query || ""}`);
}

/** Conserve le détail d'un fil (messages et corps) pour la lecture hors connexion. */
export function cacheThread(mailboxId, threadId, data) {
  return writeEntry(mailboxId, "thread", `thread|${threadId}`, data);
}

/** Détail d'un fil conservé, ou `null`. */
export function getCachedThread(mailboxId, threadId) {
  return readEntry(mailboxId, "thread", `thread|${threadId}`);
}

/** Conserve une pièce jointe déjà récupérée (contenu binaire compris). */
export function cacheAttachment(mailboxId, reference, blob, meta = {}) {
  return writeEntry(
    mailboxId,
    "blob",
    `blob|${reference}`,
    { blob, name: meta.name || "", type: meta.type || blob?.type || "" },
    blob?.size || 0
  );
}

/** Pièce jointe conservée (`{ blob, name, type }`), ou `null`. */
export async function getCachedAttachment(mailboxId, reference) {
  const payload = await readEntry(mailboxId, "blob", `blob|${reference}`);
  return payload && payload.blob ? payload : null;
}

// --- File d'actions rejouée à la reconnexion --------------------------------

/** Met une action en file (classement ou brouillon) pour rejeu à la reconnexion. */
export async function enqueueAction(mailboxId, entry) {
  if (!active()) return null;
  const record = {
    userId: session.userId,
    scope: scopeFor(mailboxId),
    mailboxId,
    kind: entry.kind,
    body: entry.body,
    label: entry.label || "",
    at: Date.now(),
  };
  if (session.shared) {
    memory.seq += 1;
    const key = `mem-${memory.seq}`;
    memory.queue.set(key, { key, ...record });
    return key;
  }
  const db = await openDb();
  if (!db) {
    memory.seq += 1;
    const key = `mem-${memory.seq}`;
    memory.queue.set(key, { key, ...record });
    return key;
  }
  const transaction = db.transaction(STORE_QUEUE, "readwrite");
  const key = await result(transaction.objectStore(STORE_QUEUE).add(record));
  await committed(transaction);
  return key;
}

/** Toutes les actions en file (tous utilisateurs confondus), ordre d'ajout. */
async function readAllQueue() {
  let entries;
  if (session.shared) {
    entries = [...memory.queue.values()];
  } else {
    const db = await openDb();
    if (!db) entries = [...memory.queue.values()];
    else {
      const transaction = db.transaction(STORE_QUEUE, "readonly");
      entries = (await result(transaction.objectStore(STORE_QUEUE).getAll())) || [];
    }
  }
  return entries.sort((left, right) => (left.at || 0) - (right.at || 0));
}

/** Actions en attente pour la session courante, dans l'ordre d'ajout. */
export async function listQueued() {
  if (accessExpired()) return [];
  const all = await readAllQueue();
  return all.filter((entry) => entry.userId === session.userId);
}

/** Nombre d'actions en attente pour la session courante. */
export async function countQueued() {
  return (await listQueued()).length;
}

/** Retire des actions de la file (rejouées avec succès, ou abandonnées). */
export async function clearQueued(keys) {
  if (!keys.length) return;
  keys.forEach((key) => memory.queue.delete(key));
  if (session.shared) return;
  const db = await openDb();
  if (!db) return;
  const transaction = db.transaction(STORE_QUEUE, "readwrite");
  const store = transaction.objectStore(STORE_QUEUE);
  keys.forEach((key) => store.delete(key));
  await committed(transaction);
}

// --- Purge et statistiques ---------------------------------------------------

/**
 * Efface toute donnée locale d'un utilisateur (cache + file), en mémoire comme
 * dans IndexedDB. Appelé à la déconnexion et quand le mode est désactivé.
 */
export async function purgeUser(userId) {
  const target = userId ?? session.userId;
  if (target === null || target === undefined) return;
  // Cache : enregistrements persistants **et** replis en mémoire (même clé).
  const persistent = (await allRecords()).filter((r) => r.userId === target);
  const volatile = [...memory.cache.values()].filter((r) => r.userId === target);
  await deleteRecords([...persistent, ...volatile].map((r) => r.key));
  // File : purgée explicitement dans les deux stockages.
  const doomedQueue = (await readAllQueue()).filter((entry) => entry.userId === target);
  await clearQueued(doomedQueue.map((entry) => entry.key));
  const volatileQueue = [...memory.queue.values()].filter((entry) => entry.userId === target);
  await clearQueued(volatileQueue.map((entry) => entry.key));
}

/** Occupation du cache pour la session courante : `{ count, bytes }`. */
export async function cacheStats() {
  // Accès expiré : rien n'est servi ni compté (la copie locale est neutralisée).
  if (accessExpired()) return { count: 0, bytes: 0 };
  const records = (await allRecords()).filter((r) => r.userId === session.userId);
  return {
    count: records.length,
    bytes: records.reduce((sum, record) => sum + (record.size || 0), 0),
  };
}
