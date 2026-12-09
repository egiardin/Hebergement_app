import { useRef } from "react";

import Icon from "./Icon.jsx";
import { useFocusScope } from "../lib/focus.js";
import { SHORTCUT_GROUPS } from "../lib/shortcuts.js";

/**
 * Aide intégrée aux raccourcis (T19), ouverte par « ? » ou depuis les Réglages.
 * Elle se nomme, se ferme sur « Échap » et rend le focus à son déclencheur.
 */
export default function ShortcutsHelp({ onClose }) {
  const ref = useRef(null);
  useFocusScope(true, ref, onClose, { trap: true });

  return (
    <div
      className="fixed inset-0 z-[70] flex items-start justify-center overflow-y-auto bg-ink/40 p-4"
      onClick={onClose}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label="Raccourcis clavier"
        tabIndex={-1}
        onClick={(event) => event.stopPropagation()}
        className="my-8 w-full max-w-lg rounded-card border border-line bg-cream shadow-card outline-none"
      >
        <header className="flex items-center gap-2 border-b border-line bg-white px-5 py-3">
          <Icon.Text size={17} className="text-muted" />
          <h2 className="min-w-0 flex-1 text-base font-extrabold tracking-[-0.02em] text-ink">
            Raccourcis clavier
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Fermer l’aide"
            className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
          >
            <Icon.Close size={16} />
          </button>
        </header>

        <div className="scroll-thin max-h-[70vh] overflow-y-auto px-5 py-4">
          <div className="flex flex-col gap-5">
            {SHORTCUT_GROUPS.map((group) => (
              <section key={group.title}>
                <h3 className="pierre-eyebrow">{group.title}</h3>
                <dl className="mt-2 flex flex-col gap-1.5">
                  {group.items.map((item) => (
                    <div key={`${group.title}-${item.label}`} className="flex items-center gap-3">
                      <dt className="flex flex-none items-center gap-1">
                        {item.keys.map((key) => (
                          <kbd
                            key={key}
                            className="rounded border border-border-input bg-white px-1.5 py-0.5 text-[11px] font-bold text-ink"
                          >
                            {key}
                          </kbd>
                        ))}
                      </dt>
                      <dd className="min-w-0 flex-1 text-xs text-muted">{item.label}</dd>
                    </div>
                  ))}
                </dl>
              </section>
            ))}
          </div>
          <p className="mt-5 border-t border-line pt-3 text-[11px] text-muted">
            Aucune commande globale ne s’exécute pendant la saisie dans un champ. Les raccourcis
            se désactivent dans Réglages › Raccourcis et accessibilité.
          </p>
        </div>
      </div>
    </div>
  );
}
