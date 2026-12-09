/**
 * Modèles de réponse **personnels** (T17), propres à chaque utilisateur.
 *
 * Comme les préférences d'affichage (T16), ils vivent dans le stockage local,
 * sous une clé par identifiant d'utilisateur : deux membres d'une même
 * organisation sur un même poste gardent des modèles **distincts**. Un modèle
 * inséré dans une rédaction reste éditable — c'est un simple point de départ.
 */
import { textToHtml } from "./compose.js";

const STORE_KEY = "pierre.workspace.templates";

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
    /* stockage indisponible : les modèles restent en mémoire pour la session */
  }
}

/** Normalise un enregistrement lu du stockage (tolère une entrée abîmée). */
function asTemplate(raw, index) {
  return {
    id: raw?.id || `tpl-${index}-${Math.random().toString(36).slice(2, 8)}`,
    name: String(raw?.name ?? ""),
    subject: String(raw?.subject ?? ""),
    body: String(raw?.body ?? ""),
  };
}

/** Modèles de l'utilisateur ; liste vide si rien n'est enregistré. */
export function loadTemplates(userId) {
  if (userId === null || userId === undefined) return [];
  const saved = readStore()[String(userId)];
  return Array.isArray(saved) ? saved.map(asTemplate) : [];
}

/** Enregistre la liste complète des modèles pour l'utilisateur. */
export function saveTemplates(userId, templates) {
  if (userId === null || userId === undefined) return;
  const store = readStore();
  store[String(userId)] = templates.map((template) => ({
    id: template.id,
    name: template.name,
    subject: template.subject,
    body: template.body,
  }));
  writeStore(store);
}

/** Nouveau modèle vierge (identifiant local stable). */
export function newTemplate() {
  return {
    id: `tpl-${Math.random().toString(36).slice(2, 10)}`,
    name: "",
    subject: "",
    body: "",
  };
}

/** Corps HTML du modèle, prêt à être inséré dans l'éditeur enrichi. */
export function templateBodyHtml(template) {
  return textToHtml(template?.body || "");
}
