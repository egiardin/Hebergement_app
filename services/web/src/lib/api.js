/**
 * Client HTTP unique vers l'API Pierre (`/api`).
 *
 * - Injecte le jeton JWT conservé par `AuthProvider`.
 * - Normalise les erreurs : le contrat garantit `{ "detail": "message" }`.
 * - Centralise l'encodage JSON et multipart.
 */
const TOKEN_KEY = "pierre.workspace.token";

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

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || `Erreur ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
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

export async function request(path, { method = "GET", body, form, headers = {}, signal } = {}) {
  const finalHeaders = { ...headers };
  const token = readToken();
  if (token) finalHeaders.Authorization = `Bearer ${token}`;

  let payload;
  if (form) {
    payload = form;
  } else if (body !== undefined) {
    finalHeaders["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }

  const response = await fetch(`/api${path}`, {
    method,
    headers: finalHeaders,
    body: payload,
    signal,
  });
  const data = await parse(response);
  if (!response.ok) {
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
  delete: (path, options) => request(path, { ...options, method: "DELETE" }),
};
