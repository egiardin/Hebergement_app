import { useRef, useState } from "react";

import Icon from "../components/Icon.jsx";
import { useFocusScope } from "../lib/focus.js";
import { defaultSnoozeInput, isoFromLocalInput, snoozePresets } from "../lib/format.js";

/**
 * Choix de l'échéance d'une mise en attente (T15). Les raccourcis reprennent les
 * usages de Gmail (ce soir, demain, week-end, lundi) ; « Choisir une date… »
 * ouvre une saisie `datetime-local`, convertie en instant **à fuseau explicite**.
 *
 * Le composant ne fait que livrer l'échéance (`onPick`) ; c'est l'appelant qui
 * applique l'action et referme. Le focus entre dans le menu, les flèches le
 * parcourent, « Échap » le referme et le focus revient au bouton déclencheur (T19).
 */
export default function SnoozeMenu({ onPick, onClose, className = "" }) {
  const [value, setValue] = useState(null);
  const ref = useRef(null);
  const presets = snoozePresets();
  useFocusScope(true, ref, onClose, { arrows: true });

  const pickCustom = () => {
    const until = isoFromLocalInput(value);
    if (until) onPick(until);
  };

  return (
    <>
      <div className="fixed inset-0 z-20" onClick={onClose} aria-hidden="true" />
      <div
        ref={ref}
        role="menu"
        aria-label="Mettre en attente jusqu’à"
        className={`absolute z-30 w-64 overflow-hidden rounded-card border border-line bg-white py-1 shadow-card ${className}`}
      >
        <p className="px-3 pb-1 pt-1.5 text-[10px] font-bold uppercase tracking-wide text-muted">
          Mettre en attente jusqu’à
        </p>
        {presets.map((preset) => (
          <button
            key={preset.key}
            type="button"
            role="menuitem"
            onClick={() => onPick(preset.until)}
            className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-bold text-ink transition hover:bg-cream"
          >
            <Icon.Snooze size={14} className="flex-none text-muted" />
            {preset.label}
          </button>
        ))}
        {value === null ? (
          <button
            type="button"
            role="menuitem"
            onClick={() => setValue(defaultSnoozeInput())}
            className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-bold text-ink transition hover:bg-cream"
          >
            <Icon.Clock size={14} className="flex-none text-muted" />
            Choisir une date…
          </button>
        ) : (
          <div className="flex items-center gap-2 px-3 py-2">
            <input
              type="datetime-local"
              value={value}
              onChange={(event) => setValue(event.target.value)}
              className="min-w-0 flex-1 rounded-input border border-border-input bg-white px-2 py-1 text-xs text-ink outline-none focus:border-forest"
            />
            <button
              type="button"
              onClick={pickCustom}
              disabled={!value}
              className="flex-none rounded-full bg-forest px-3 py-1 text-xs font-bold text-white transition hover:opacity-90 disabled:opacity-50"
            >
              OK
            </button>
          </div>
        )}
      </div>
    </>
  );
}
