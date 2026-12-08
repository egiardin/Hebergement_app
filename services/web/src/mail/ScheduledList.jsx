import { useEffect, useState } from "react";

import Icon from "../components/Icon.jsx";
import { fullDate, recipientsLabel } from "../lib/format.js";
import { useMail } from "./MailProvider.jsx";

/** Valeur `datetime-local` (`YYYY-MM-DDTHH:mm`) d'un `Date`, en heure locale. */
function localInputValue(date) {
  const pad = (value) => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** Date future pré-remplie : dans une heure, arrondie à la minute. */
function defaultSlot() {
  const slot = new Date(Date.now() + 60 * 60 * 1000);
  slot.setSeconds(0, 0);
  return localInputValue(slot);
}

/**
 * Traduit la saisie locale (`datetime-local`, sans fuseau) en instant **à fuseau
 * explicite** : le navigateur applique l'heure locale du poste, et l'ISO part en
 * UTC (`…Z`) — le contrat exige un fuseau, jamais une heure « flottante ».
 */
function isoFromLocal(value) {
  const moment = new Date(value);
  if (Number.isNaN(moment.getTime())) return null;
  return moment.toISOString();
}

/** Éditeur de replanification d'une remise retenue. */
function RescheduleEditor({ item, onClose }) {
  const { activeMailboxId, rescheduleScheduled } = useMail();
  const [value, setValue] = useState(() => defaultSlot());
  const [saving, setSaving] = useState(false);

  const submit = async () => {
    const sendAt = isoFromLocal(value);
    if (!sendAt) return;
    setSaving(true);
    const ok = await rescheduleScheduled(activeMailboxId, item.submission_id, sendAt);
    setSaving(false);
    if (ok) onClose();
  };

  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 rounded-input border border-line bg-cream px-3 py-2">
      <label className="flex items-center gap-2 text-[11px] font-bold text-muted">
        Nouvelle date
        <input
          type="datetime-local"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          className="rounded-input border border-border-input bg-white px-2 py-1 text-xs text-ink outline-none focus:border-forest"
        />
      </label>
      <button
        type="button"
        onClick={submit}
        disabled={saving || !value}
        className="rounded-full bg-forest px-3 py-1 text-xs font-bold text-white transition hover:opacity-90 disabled:opacity-50"
      >
        {saving ? "Enregistrement…" : "Replanifier"}
      </button>
      <button
        type="button"
        onClick={onClose}
        className="rounded-full border border-border-input px-3 py-1 text-xs font-bold text-ink transition hover:border-forest"
      >
        Fermer
      </button>
    </div>
  );
}

function ScheduledRow({ item }) {
  const { activeMailboxId, cancelScheduledSend } = useMail();
  const [editing, setEditing] = useState(false);
  const [cancelling, setCancelling] = useState(false);

  const cancel = async () => {
    setCancelling(true);
    await cancelScheduledSend(activeMailboxId, item.submission_id);
    setCancelling(false);
  };

  return (
    <li className="border-b border-line px-4 py-3">
      <div className="flex items-start gap-3">
        <span className="mt-0.5 flex h-8 w-8 flex-none items-center justify-center rounded-full bg-soft text-forest">
          <Icon.Clock size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-2">
            <span className="truncate text-sm font-bold text-ink">
              {recipientsLabel(item.to) || "(sans destinataire)"}
            </span>
            <span className="ml-auto flex-none text-[11px] font-bold text-forest-dark">
              {item.send_at ? `Envoi prévu ${fullDate(item.send_at)}` : "Envoi retenu"}
            </span>
          </div>
          <p className="mt-0.5 truncate text-[13px] text-ink">
            {item.subject || "(sans objet)"}
          </p>
          <div className="mt-1.5 flex flex-wrap items-center gap-3 text-xs font-bold">
            <button
              type="button"
              onClick={() => setEditing((value) => !value)}
              className="text-forest hover:underline"
            >
              Modifier la date
            </button>
            {item.can_cancel === false ? (
              <span className="text-muted">Déjà parti — non annulable</span>
            ) : (
              <button
                type="button"
                onClick={cancel}
                disabled={cancelling}
                className="text-status-err hover:underline disabled:opacity-50"
              >
                {cancelling ? "Annulation…" : "Annuler et remettre en brouillon"}
              </button>
            )}
          </div>
          {editing ? <RescheduleEditor item={item} onClose={() => setEditing(false)} /> : null}
        </div>
      </div>
    </li>
  );
}

/** Vue « Programmés » : envois retenus (délai d'annulation ou date future). */
export default function ScheduledList({ className = "flex" }) {
  const { scheduled, loadingScheduled, loadScheduled } = useMail();

  // Rafraîchit l'échéance affichée au fil du temps (une remise peut partir).
  useEffect(() => {
    const timer = setInterval(() => loadScheduled(), 30000);
    return () => clearInterval(timer);
  }, [loadScheduled]);

  const items = scheduled.items || [];

  return (
    <section className={`min-w-0 flex-1 flex-col border-r border-line bg-white ${className}`}>
      <header className="flex items-center gap-3 border-b border-border-nav px-4 py-3">
        <Icon.Clock size={18} className="flex-none text-muted" />
        <h2 className="min-w-0 flex-1 text-sm font-extrabold text-ink">Envois programmés</h2>
        <button
          type="button"
          onClick={() => loadScheduled()}
          aria-label="Rafraîchir"
          className="flex h-9 w-9 flex-none items-center justify-center rounded-full border border-border-nav text-muted transition hover:border-forest hover:text-forest"
        >
          <Icon.Refresh size={17} className={loadingScheduled ? "animate-spin" : ""} />
        </button>
      </header>

      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {items.length ? (
          <ul>
            {items.map((item) => (
              <ScheduledRow key={item.submission_id} item={item} />
            ))}
          </ul>
        ) : loadingScheduled ? (
          <div className="flex flex-col items-center gap-3 px-5 py-16 text-muted">
            <Icon.Refresh size={26} className="animate-spin text-line" />
            <p className="text-sm">Chargement des envois programmés…</p>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-2 px-5 py-16 text-center text-muted">
            <Icon.Clock size={32} className="text-line" />
            <p className="text-sm">Aucun envoi programmé.</p>
            <p className="text-xs">
              Les messages retenus par le délai d’annulation ou par une date future apparaissent ici.
            </p>
          </div>
        )}
      </div>
    </section>
  );
}
