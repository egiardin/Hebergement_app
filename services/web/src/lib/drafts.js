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

/** Copies locales encore valides, de la plus ancienne à la plus récente. */
export function listLocalDrafts() {
  const map = readStore();
  if (dropExpired(map, Date.now())) writeStore(map);
  return Object.values(map).sort((a, b) => (a.savedAt || 0) - (b.savedAt || 0));
}

/** Écrit la copie locale d'une composition (remplace la précédente). */
export function saveLocalDraft(compose) {
  const map = readStore();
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
    // Seules les pièces jointes **déposées** sont conservées, sous forme de
    // références : un dépôt en cours (avec son `File`) ne survit pas au
    // rechargement et ne doit pas bloquer la reprise.
    attachments: (compose.attachments || [])
      .filter((item) => !item.status || item.status === "done")
      .map((item) => ({
        key: item.key,
        name: item.name,
        size: item.size,
        type: item.type,
        blob_id: item.blob_id,
        blobId: item.blobId,
        cid: item.cid || null,
        inline: Boolean(item.inline),
        status: "done",
      })),
    textMode: compose.textMode,
    savedAt: Date.now(),
  };
  writeStore(map);
}

/** Purge la copie locale d'une composition (envoi réussi ou confirmation propre). */
export function clearLocalDraft(id) {
  const map = readStore();
  if (id in map) {
    delete map[id];
    writeStore(map);
  }
}
