/** Formatage d'affichage des données de messagerie. */

const dateLong = new Intl.DateTimeFormat("fr-FR", {
  weekday: "short",
  day: "numeric",
  month: "short",
});

const dateTime = new Intl.DateTimeFormat("fr-FR", {
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

const dateShort = new Intl.DateTimeFormat("fr-FR", { day: "2-digit", month: "2-digit" });

/** « Marc Dupont » ou repli sur l'adresse si aucun nom. */
export function displayName({ name, email } = {}) {
  const clean = (name || "").trim();
  return clean || email || "";
}

export function initials({ name, email } = {}) {
  const source = (name || email || "?").trim();
  const parts = source.split(/[\s.@]+/).filter(Boolean);
  const letters = parts.slice(0, 2).map((part) => part[0]);
  return (letters.join("") || "?").toUpperCase();
}

/** « 14:32 » aujourd'hui, « 12/11 » cette année, date complète sinon. */
export function listDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const sameDay =
    date.getDate() === now.getDate() &&
    date.getMonth() === now.getMonth() &&
    date.getFullYear() === now.getFullYear();
  if (sameDay) {
    return date.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  }
  if (date.getFullYear() === now.getFullYear()) return dateShort.format(date);
  return date.toLocaleDateString("fr-FR");
}

export function fullDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const sameDay =
    date.getDate() === now.getDate() &&
    date.getMonth() === now.getMonth() &&
    date.getFullYear() === now.getFullYear();
  if (sameDay) {
    return `aujourd'hui à ${date.toLocaleTimeString("fr-FR", {
      hour: "2-digit",
      minute: "2-digit",
    })}`;
  }
  return dateLong.format(date) + " " + dateTime.format(date).split(" ")[1];
}

export function formatSize(bytes) {
  if (!Number.isFinite(bytes)) return "";
  if (bytes < 1024) return `${bytes} o`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} Ko`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} Mo`;
}

/** « 1 destinataire », « 3 destinataires ». */
export function pluralize(count, singular, plural = `${singular}s`) {
  return `${count} ${count > 1 ? plural : singular}`;
}

export function recipientsLabel(list = []) {
  return list.map((item) => displayName(item)).filter(Boolean).join(", ");
}
