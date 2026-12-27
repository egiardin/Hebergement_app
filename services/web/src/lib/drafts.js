/**
 * Copie locale récupérable des brouillons en cours de rédaction.
 *
 * Elle est volontairement **séparée** de la version confirmée par le serveur
 * (identifiée par `draftId`) : écrite à chaque sauvegarde, à chaque cycle de
 * copie et à la fermeture, elle survit au rechargement de la page et permet de
 * « reprendre » un texte que le serveur n'a pas encore confirmé. Elle n'est
 * purgée qu'après un envoi réussi (`clearLocalDraft`) ou lorsque son âge dépasse
 * `LOCAL_DRAFT_TTL_MS` (7 jours).
 *
 * Le stockage est **indexé par compte** (identifiant d'utilisateur), puis par
 * identifiant de composition : sur un poste partagé, deux personnes n'héritent
 * jamais des brouillons l'une de l'autre. Chaque copie porte la **boîte**
 * (`mailboxId`) à laquelle elle appartient ; `purgeLocalDrafts` retire celles
 * dont la boîte n'est plus accessible (retrait de droit en cours de session).
 *
 * La clé d'une copie est l'identifiant **stable côté application** de la
 * composition (`compose-<n>`), et non l'identifiant JMAP du brouillon, qui
 * change à chaque enregistrement.
 */

const STORE_KEY = "pierre.workspace.drafts";

/** Durée de conservation d'une copie locale non confirmée : 7 jours. */
export const LOCAL_DRAFT_TTL_MS = 7 * 24 * 60 * 60 * 1000;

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
    /* stockage indisponible : la reprise locale est simplement désactivée */
  }
}

/** Retire une entrée expirée ; renvoie `true` si la carte a changé. */
function dropExpired(map, now) {
  let changed = false;
  for (const [id, entry] of Object.entries(map)) {
    if (!entry || typeof entry !== "object" || now - (entry.savedAt || 0) > LOCAL_DRAFT_TTL_MS) {
      delete map[id];
      changed = true;
    }
  }
  return changed;
}

/** Brouillons de l'utilisateur (sous sa propre clé), expirés retirés au passage. */
export function listLocalDrafts(userId) {
  if (userId === null || userId === undefined) return [];
  const store = readStore();
  const key = String(userId);
  const map = store[key];
  if (!map || typeof map !== "object") return [];
  const copy = { ...map };
  if (dropExpired(copy, Date.now())) {
    store[key] = copy;
    writeStore(store);
  }
  return Object.values(copy).sort((a, b) => (a.savedAt || 0) - (b.savedAt || 0));
}

/** Écrit la copie locale d'une composition (remplace la précédente). */
export function saveLocalDraft(userId, compose) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  const key = String(userId);
  const map = { ...(store[key] || {}) };
  dropExpired(map, Date.now());
  map[compose.id] = {
    id: compose.id,
    mailboxId: compose.mailboxId,
    mode: compose.mode,
    to: compose.to,
    cc: compose.cc,
    bcc: compose.bcc,
    showCc: compose.showCc,
    subject: compose.subject,
    htmlBody: compose.htmlBody,
    inReplyTo: compose.inReplyTo,
    draftId: compose.draftId,
    // Clé d'idempotence d'envoi : conservée pour qu'une reprise après un
    // rechargement réutilise la **même** intention (pas de seconde remise).
    clientKey: compose.clientKey,
    // Envoi retenu (T14) : délai d'annulation ou date programmée, conservés pour
    // que la reprise reparte du même réglage.
    undoDelay: compose.undoDelay ?? 5,
    sendAt: compose.sendAt ?? null,
    // Pièces jointes conservées sous forme de références : un dépôt en cours
    // (avec son `File`) ne survit pas au rechargement et ne doit pas bloquer la
    // reprise. On garde les pièces **déposées** (`done`) et **toute pièce non
    // prête encore porteuse de sa `source`** (`.eml` en récupération `preparing`,
    // en dépôt `uploading`, ou en échec `error`/`canceled`) : sans elle, une
    // reprise perdrait le message d'origine — plus rien ne relancerait sa
    // récupération et l'envoi resterait bloqué. La référence n'est effacée qu'à
    // la **confirmation du dépôt**.
    attachments: (compose.attachments || [])
      .filter((item) => !item.status || item.status === "done" || Boolean(item.source))
      .map((item) => {
        const pending = item.status !== "done" && Boolean(item.source);
        return {
          key: item.key,
          name: item.name,
          size: item.size,
          type: item.type,
          blob_id: item.blob_id,
          blobId: item.blobId,
          cid: item.cid || null,
          inline: Boolean(item.inline),
          // Référence du message à récupérer, tant que la pièce n'est pas prête.
          source: pending ? item.source : null,
          status: pending ? item.status : "done",
        };
      }),
    textMode: compose.textMode,
    // Photo de signature : la **référence préparée** (`cid`/`blob_id`, état) est
    // conservée pour qu'une reprise après fermeture ou actualisation réutilise le
    // dépôt valide au lieu de redéposer la photo. L'URL d'aperçu locale (objet
    // navigateur) n'est **jamais** persistée : elle meurt à la fermeture.
    signaturePhoto: compose.signaturePhoto
      ? {
          status: compose.signaturePhoto.status,
          cid: compose.signaturePhoto.cid || null,
          blob_id: compose.signaturePhoto.blob_id || null,
          name: compose.signaturePhoto.name || "",
          size: compose.signaturePhoto.size || 0,
          type: compose.signaturePhoto.type || "",
        }
      : null,
    savedAt: Date.now(),
  };
  store[key] = map;
  writeStore(store);
}

/**
 * Applique le `draft_id` confirmé par le serveur à la copie locale **la plus
 * récente**, sans toucher à son contenu : une fermeture a pu enregistrer un
 * texte plus récent pendant que la requête était en vol. On ne réécrit donc que
 * l'identifiant — le corps, les destinataires et les pièces d'une version
 * postérieure sont préservés. Sans entrée existante, rien à faire.
 */
export function markLocalDraftConfirmed(userId, id, draftId) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  const entry = store[String(userId)]?.[id];
  if (!entry || typeof entry !== "object") return;
  entry.draftId = draftId;
  writeStore(store);
}

/** Purge la copie locale d'une composition (envoi réussi ou confirmation propre). */
export function clearLocalDraft(userId, id) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  const map = store[String(userId)];
  if (map && id in map) {
    delete map[id];
    writeStore(store);
  }
}

/** Oublie toutes les copies d'un utilisateur (déconnexion/révocation). */
export function forgetLocalDrafts(userId) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  if (String(userId) in store) {
    delete store[String(userId)];
    writeStore(store);
  }
}

/**
 * Retire les copies dont la boîte (`mailboxId`) n'est plus dans la liste
 * accessible : le texte d'une boîte retirée ne doit pas réapparaître. Renvoie
 * les identifiants de composition purgés (pour fermer les fenêtres ouvertes).
 */
export function purgeLocalDrafts(userId, allowedMailboxIds) {
  if (userId === null || userId === undefined) return [];
  const store = readStore();
  const key = String(userId);
  const map = store[key];
  if (!map || typeof map !== "object") return [];
  const allowed = new Set((allowedMailboxIds || []).map(Number));
  const removed = [];
  for (const [id, entry] of Object.entries(map)) {
    if (!entry || !allowed.has(Number(entry.mailboxId))) {
      delete map[id];
      removed.push(id);
    }
  }
  if (removed.length) writeStore(store);
  return removed;
}
