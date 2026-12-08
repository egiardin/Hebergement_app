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

/** Valeur `datetime-local` (`YYYY-MM-DDTHH:mm`) d'un `Date`, en heure locale. */
export function localDateTimeValue(date) {
  const pad = (value) => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** Valeur `datetime-local` pré-remplie : dans une heure, arrondie à la minute. */
export function defaultSnoozeInput() {
  const slot = new Date(Date.now() + 60 * 60 * 1000);
  slot.setSeconds(0, 0);
  return localDateTimeValue(slot);
}

/**
 * Traduit une saisie `datetime-local` (sans fuseau) en instant **à fuseau
 * explicite** : le navigateur applique l'heure du poste et l'ISO part en UTC
 * (`…Z`) — le contrat de mise en attente exige un instant, jamais une heure
 * « flottante ».
 */
export function isoFromLocalInput(value) {
  const moment = new Date(value);
  return Number.isNaN(moment.getTime()) ? null : moment.toISOString();
}

function atHour(date, hour) {
  const copy = new Date(date);
  copy.setHours(hour, 0, 0, 0);
  return copy;
}

function addDays(date, days) {
  const copy = new Date(date);
  copy.setDate(copy.getDate() + days);
  return copy;
}

/**
 * Raccourcis de mise en attente (T15), calés sur les usages de Gmail : ce soir,
 * demain matin, le week-end, lundi prochain. Chaque échéance est un instant à
 * fuseau explicite, toujours dans le futur.
 */
export function snoozePresets(now = new Date()) {
  const presets = [];
  const evening = atHour(now, 18);
  if (evening > now) {
    presets.push({ key: "tonight", label: "Ce soir (18 h)", until: evening.toISOString() });
  }
  presets.push({
    key: "tomorrow",
    label: "Demain (8 h)",
    until: atHour(addDays(now, 1), 8).toISOString(),
  });
  // `|| 7` couvre le jour même (sinon « ce week-end » vaudrait « maintenant »).
  const saturday = addDays(now, (6 - now.getDay() + 7) % 7 || 7);
  presets.push({ key: "weekend", label: "Ce week-end (samedi 8 h)", until: atHour(saturday, 8).toISOString() });
  const monday = addDays(now, (1 - now.getDay() + 7) % 7 || 7);
  presets.push({ key: "next-week", label: "Lundi prochain (8 h)", until: atHour(monday, 8).toISOString() });
  return presets;
}
