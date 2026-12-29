/**
 * Client HTTP unique vers l'API Pierre (`/api`).
 *
 * - Injecte le jeton JWT de la **session de l'onglet** (voir `setSessionToken`).
 * - Normalise les erreurs : le contrat garantit `{ "detail": "message" }`.
 * - Centralise l'encodage JSON et multipart.
 */
const TOKEN_KEY = "pierre.workspace.token";

/**
 * Gestionnaire appelé quand l'API répond **401** : la session est révoquée
 * (compte désactivé, portée de session périmée). L'`AuthProvider` s'y abonne pour
 * purger le jeton et les données locales devenues inaccessibles.
 */
let unauthorizedHandler = null;

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler;
}

function signalUnauthorized(status) {
  if (status === 401 && unauthorizedHandler) unauthorizedHandler();
}

export function readToken() {
  try {
    return window.localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function writeToken(token) {
  try {
    if (token) window.localStorage.setItem(TOKEN_KEY, token);
    else window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* stockage indisponible : la session reste en mémoire */
  }
}

/**
 * Jeton de la **session de cet onglet**, lié par `AuthProvider` à la connexion
 * (ou au démarrage). Le jeton partagé du poste (`localStorage`) peut être remplacé
 * par une **autre** session : un autre onglet, un autre compte, ou une reconnexion
 * avec un nouveau jeton. Les requêtes authentifiées partent alors avec **ce**
 * jeton — jamais celui d'une autre session — et sont **bloquées** dès que le
 * remplacement est détecté : un onglet ne s'authentifie jamais sous l'identité
 * d'un autre, et ne le déconnecte jamais.
 */
let sessionToken = null;

/** Lie les requêtes de cet onglet à la session portée par `token`. */
export function setSessionToken(token) {
  sessionToken = token || null;
}

/**
 * Jeton à poser sur une requête authentifiée de cet onglet : le jeton de session,
 * tant qu'il est **toujours** le titulaire du jeton partagé ; `null` si la session
 * a été remplacée, ou s'il n'y a pas de session (requête non authentifiée).
 */
export function currentToken() {
  if (!sessionToken) return null;
  return readToken() === sessionToken ? sessionToken : null;
}

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || `Erreur ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

/**
 * Erreur levée quand la session de l'onglet a été **remplacée** par une autre
 * session du poste : la requête est refusée **avant tout envoi** (aucun jeton de
 * l'autre session n'est utilisé) et le gestionnaire de 401 **n'est pas** déclenché
 * — l'autre session n'est jamais concernée.
 */
export class SessionReplacedError extends ApiError {
  constructor() {
    super(401, "Cette session a été remplacée par une autre session du poste.");
    this.name = "SessionReplacedError";
    this.replaced = true;
  }
}

/**
 * Jeton d'authentification de la requête, ou exception si la session de l'onglet a
 * été remplacée entre-temps : une requête ne doit **jamais** partir sous l'identité
 * d'une autre session.
 */
function authToken() {
  const token = currentToken();
  if (sessionToken && token === null) throw new SessionReplacedError();
  return token;
}

/**
 * Délai réseau par défaut d'un appel API : au-delà, la requête est interrompue
 * et transformée en `ApiError` « délai dépassé », plutôt que de laisser
 * l'interface attendre indéfiniment une réponse qui ne viendra pas.
 */
export const REQUEST_TIMEOUT_MS = 30000;

/**
 * Combine le `signal` de l'appelant avec un délai explicite.
 *
 * Le délai est matérialisé par un `AbortController` déclenché par minuterie :
 * l'annulation volontaire de l'appelant (AbortError) reste distinguable d'une
 * expiration (drapeau `timedOut`), pour produire deux messages différents.
 */
function withTimeout(signal, timeoutMs) {
  const controller = new AbortController();
  let timedOut = false;
  const timer =
    timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : null;
  const forward = () => controller.abort();
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener("abort", forward, { once: true });
  }
  return {
    signal: controller.signal,
    isTimeout: () => timedOut,
    cleanup: () => {
      if (timer) clearTimeout(timer);
      signal?.removeEventListener("abort", forward);
    },
  };
}

/** Traduit un échec `fetch` en erreur explicite (délai, annulation, réseau). */
function networkError(error, timedOut, timeoutMs) {
  if (timedOut) {
    return new ApiError(
      408,
      `Le serveur n'a pas répondu dans le délai imparti (${Math.round(timeoutMs / 1000)} s).`
    );
  }
  // Annulation volontaire : laissée telle quelle, l'appelant l'ignore ou la gère.
  if (error && error.name === "AbortError") return error;
  return new ApiError(0, "Le serveur est injoignable (réseau).");
}

async function parse(response) {
  if (response.status === 204) return null;
  const type = response.headers.get("content-type") || "";
  if (!type.includes("application/json")) return response;
  try {
    return await response.json();
  } catch {
    return null;
  }
}

export async function request(
  path,
  {
    method = "GET",
    body,
    form,
    headers = {},
    signal,
    timeout = REQUEST_TIMEOUT_MS,
    anonymous = false,
  } = {}
) {
  const finalHeaders = { ...headers };
  // Requête **anonyme** (ex. connexion depuis un onglet verrouillé) : aucun jeton,
  // aucune identité de session — donc jamais bloquée par le remplacement d'une
  // session, et jamais rattachée à la session courante (un échec de connexion ne
  // peut pas fermer la session d'un autre onglet).
  // Sinon, jeton de la **session de l'onglet** : jamais celui d'une autre session,
  // et requête bloquée si la nôtre a été remplacée (`SessionReplacedError`).
  const token = anonymous ? null : authToken();
  if (token) finalHeaders.Authorization = `Bearer ${token}`;

  let payload;
  if (form) {
    payload = form;
  } else if (body !== undefined) {
    finalHeaders["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }

  const watch = withTimeout(signal, timeout);
  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: finalHeaders,
      body: payload,
      signal: watch.signal,
    });
  } catch (error) {
    throw networkError(error, watch.isTimeout(), timeout);
  } finally {
    watch.cleanup();
  }
  const data = await parse(response);
  if (!response.ok) {
    // Un 401 ne ferme la session que s'il provient de la **session encore active**
    // qui a lancé la requête. Un jeton remplacé (ou une requête anonyme) remonte à
    // son appelant **sans** toucher la session courante — ni son jeton, ni ses
    // données : une réponse tardive ne déconnecte jamais la nouvelle session.
    if (token && currentToken() === token) signalUnauthorized(response.status);
    const detail = data && typeof data === "object" ? data.detail : null;
    throw new ApiError(response.status, typeof detail === "string" ? detail : null);
  }
  return data;
}

export const api = {
  get: (path, options) => request(path, { ...options, method: "GET" }),
  post: (path, body, options) => request(path, { ...options, method: "POST", body }),
  postForm: (path, form, options) => request(path, { ...options, method: "POST", form }),
  patch: (path, body, options) => request(path, { ...options, method: "PATCH", body }),
  put: (path, body, options) => request(path, { ...options, method: "PUT", body }),
  delete: (path, options) => request(path, { ...options, method: "DELETE" }),
  uploadFile,
  downloadBlob,
};

/**
 * Dépose un fichier en multipart avec **progression** et **annulation**.
 *
 * `fetch` n'expose pas la progression d'envoi : on passe par `XMLHttpRequest`,
 * seul moyen d'alimenter une barre de progression et d'interrompre un dépôt en
 * cours (`signal`). Le reste du contrat (jeton, `{ detail }`, `ApiError`) est
 * identique à `request`.
 */
export function uploadFile(path, form, { onProgress, signal } = {}) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Dépôt annulé.", "AbortError"));
      return;
    }
    let token;
    try {
      // Même règle que `request` : jeton de la session de l'onglet, ou refus si
      // elle a été remplacée (aucun dépôt sous l'identité d'une autre session).
      token = authToken();
    } catch (error) {
      reject(error);
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api${path}`);
    if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);

    const abort = () => xhr.abort();
    signal?.addEventListener("abort", abort, { once: true });
    const cleanup = () => signal?.removeEventListener("abort", abort);

    if (onProgress) {
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(event.loaded / event.total);
      };
    }
    xhr.onload = () => {
      cleanup();
      const type = xhr.getResponseHeader("content-type") || "";
      let data = null;
      if (xhr.responseText) {
        try {
          data = type.includes("application/json") ? JSON.parse(xhr.responseText) : xhr.responseText;
        } catch {
          data = null;
        }
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
        return;
      }
      const detail = data && typeof data === "object" ? data.detail : null;
      reject(new ApiError(xhr.status, typeof detail === "string" ? detail : null));
    };
    xhr.onerror = () => {
      cleanup();
      reject(new ApiError(0, "Le dépôt du fichier a échoué (réseau)."));
    };
    xhr.onabort = () => {
      cleanup();
      reject(new DOMException("Dépôt annulé.", "AbortError"));
    };
    xhr.send(form);
  });
}

/** Nom de fichier annoncé par `Content-Disposition` (`filename*=UTF-8''…`). */
function filenameFromHeader(header) {
  if (!header) return "";
  const extended = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (extended) {
    try {
      return decodeURIComponent(extended[1].trim());
    } catch {
      return extended[1].trim();
    }
  }
  const simple = /filename="?([^";]+)"?/i.exec(header);
  return simple ? simple[1].trim() : "";
}

/**
 * Récupère une pièce jointe en **flux authentifié** et renvoie son `Blob`.
 *
 * Le corps n'est jamais chargé dans le DOM : l'appelant décide d'enregistrer
 * le fichier ou d'en faire un aperçu (`URL.createObjectURL`).
 */
export async function downloadBlob(path, { signal, timeout = REQUEST_TIMEOUT_MS } = {}) {
  const headers = {};
  const token = authToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const watch = withTimeout(signal, timeout);
  let response;
  try {
    response = await fetch(`/api${path}`, { headers, signal: watch.signal });
  } catch (error) {
    throw networkError(error, watch.isTimeout(), timeout);
  } finally {
    watch.cleanup();
  }
  if (!response.ok) {
    // Même règle que `request` : seul un 401 de la session encore active ferme la
    // session — un téléchargement tardif d'une session remplacée ne déconnecte pas
    // la session courante.
    if (token && currentToken() === token) signalUnauthorized(response.status);
    let detail = null;
    try {
      const data = await response.json();
      detail = data?.detail;
    } catch {
      detail = null;
    }
    throw new ApiError(response.status, typeof detail === "string" ? detail : null);
  }
  return {
    blob: await response.blob(),
    filename: filenameFromHeader(response.headers.get("content-disposition")),
  };
}
