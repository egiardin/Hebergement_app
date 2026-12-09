/**
 * Aides aux pièces jointes : aperçu, téléchargement authentifié, URL d'image.
 *
 * Les références de pièce jointe sont des **jetons signés** fournis par l'API
 * (`blob_id`) : elles scellent le compte, le nom et le type. Le front ne les
 * interprète jamais, il les transmet telles quelles.
 */
import { downloadBlob } from "./api.js";
import { cacheAttachment, getCachedAttachment } from "./offline.js";

/**
 * Format rendu en aperçu dans le navigateur, ou `null`.
 *
 * Miroir exact de la liste blanche de l'API : jamais de HTML arbitraire, même
 * si le serveur accepte `inline` — la décision d'afficher appartient au client.
 */
export function previewKind(mime) {
  const value = (mime || "").toLowerCase();
  if (value.startsWith("image/")) return "image";
  if (value === "application/pdf") return "pdf";
  if (value === "text/plain") return "text";
  return null;
}

/**
 * Identifiant normalisé d'une image incorporée.
 *
 * Un `src="cid:…"` peut porter le préfixe et des chevrons (`cid:<id@hôte>`) ;
 * la valeur renvoyée par l'API pour une pièce jointe incorporée est nue. La
 * normalisation fait correspondre les deux formes.
 */
export function cidToken(value) {
  return String(value || "")
    .replace(/^\s*cid:/i, "")
    .replace(/^</, "")
    .replace(/>$/, "")
    .trim();
}

/** Chemin API de lecture d'une pièce jointe (référence signée + boîte). */
export function attachmentPath(reference, mailboxId, { inline = false } = {}) {
  const params = new URLSearchParams({ mailbox_id: String(mailboxId) });
  if (inline) params.set("inline", "1");
  return `/mail/attachments/${encodeURIComponent(reference)}?${params.toString()}`;
}

/**
 * Récupère le contenu d'une pièce jointe (flux authentifié) sous forme de `Blob`.
 *
 * Chaque contenu obtenu est **conservé localement** (T18) quand le mode hors
 * connexion est actif ; si le réseau fait défaut, la copie locale est servie à la
 * place — la pièce jointe déjà ouverte reste donc consultable sans connexion.
 */
export async function fetchAttachment(reference, mailboxId, { inline = false, signal } = {}) {
  try {
    const result = await downloadBlob(attachmentPath(reference, mailboxId, { inline }), { signal });
    void cacheAttachment(mailboxId, reference, result.blob, {
      name: result.filename,
      type: result.blob.type,
    });
    return result;
  } catch (failure) {
    if (failure?.name === "AbortError") throw failure;
    const cached = await getCachedAttachment(mailboxId, reference);
    if (cached) return { blob: cached.blob, filename: cached.name || "" };
    throw failure;
  }
}

/** Télécharge la pièce jointe et l'enregistre sous son nom d'origine. */
export async function downloadAttachment(reference, mailboxId, name) {
  const { blob, filename } = await fetchAttachment(reference, mailboxId);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name || filename || "piece-jointe";
  document.body.appendChild(link);
  link.click();
  link.remove();
  // Laisse le navigateur démarrer le téléchargement avant de libérer l'URL.
  window.setTimeout(() => URL.revokeObjectURL(url), 30000);
}

/** Chemin API du message d'origine (`.eml`, RFC 5322) — flux mono-boîte (T20). */
export function messageSourcePath(messageId, mailboxId) {
  const params = new URLSearchParams({ mailbox_id: String(mailboxId) });
  return `/mail/messages/${encodeURIComponent(messageId)}/source?${params.toString()}`;
}

/**
 * Récupère le message d'origine (`.eml`) sous forme de `Blob` + nom de fichier.
 *
 * Sert deux usages de T20 : « télécharger l'original » et « transférer en pièce
 * jointe » (l'octet-source est alors déposé comme une pièce jointe ordinaire).
 */
export async function fetchMessageSource(messageId, mailboxId, { signal } = {}) {
  return downloadBlob(messageSourcePath(messageId, mailboxId), { signal });
}

/** Télécharge « l'original » d'un message et l'enregistre en `.eml`. */
export async function downloadMessageSource(messageId, mailboxId, name) {
  const { blob, filename } = await fetchMessageSource(messageId, mailboxId);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name || filename || "message.eml";
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 30000);
}
