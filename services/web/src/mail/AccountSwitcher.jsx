import { useEffect, useRef, useState } from "react";

import Icon from "../components/Icon.jsx";
import { useFocusScope } from "../lib/focus.js";
import { displayName } from "../lib/format.js";
import { useMail } from "./MailProvider.jsx";

/** Sélecteur de boîte (dropdown) : les adresses + la vue unifiée « Toutes les boîtes ». */
export default function AccountSwitcher() {
  const { accounts, activeMailboxId, activeMailbox, selectMailbox } = useMail();
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  const menuRef = useRef(null);
  // Le focus entre dans la liste, les flèches la parcourent, « Échap » la
  // referme et rend le focus au bouton (T19).
  useFocusScope(open, menuRef, () => setOpen(false), { arrows: true });

  useEffect(() => {
    if (!open) return undefined;
    const onClick = (event) => {
      if (ref.current && !ref.current.contains(event.target)) setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, [open]);

  const current = accounts.find((box) => box.id === activeMailboxId);

  // L'adresse est l'identité de la boîte dont on lit les messages : elle est
  // écrite en premier (le nom convivial vient en appoint).
  const address =
    activeMailboxId === "all"
      ? "Toutes les boîtes"
      : activeMailbox?.address ||
        displayName({ name: activeMailbox?.display_name, email: activeMailbox?.address }) ||
        "Boîte";
  const name =
    activeMailboxId === "all"
      ? `${accounts.length} adresse${accounts.length > 1 ? "s" : ""}`
      : activeMailbox?.display_name || "";

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Boîte d’envoi : ${address}`}
        className="flex w-full items-center gap-2.5 rounded-input border border-border-nav bg-white px-3 py-2 text-left transition hover:border-forest"
      >
        <span
          className="h-2.5 w-2.5 flex-none rounded-full"
          style={{ backgroundColor: current?.color_tag || "#666" }}
        />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-bold text-ink">{address}</span>
          {name ? (
            <span className="block truncate text-[11px] text-muted">{name}</span>
          ) : null}
        </span>
        <Icon.Chevron size={16} className="text-muted" />
      </button>

      {open ? (
        <div
          ref={menuRef}
          role="menu"
          aria-label="Choisir une boîte"
          className="absolute left-0 right-0 top-[calc(100%+6px)] z-20 overflow-hidden rounded-nav border border-line bg-white py-1 shadow-nav"
        >
          {accounts.map((box) => (
            <button
              key={box.id}
              type="button"
              role="menuitem"
              onClick={() => {
                selectMailbox(box.id);
                setOpen(false);
              }}
              className={`flex w-full items-center gap-2.5 px-3 py-2 text-left transition hover:bg-cream ${
                box.id === activeMailboxId ? "bg-soft" : ""
              }`}
            >
              <span
                className="h-2.5 w-2.5 flex-none rounded-full"
                style={{ backgroundColor: box.color_tag || "#666" }}
              />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[13px] font-bold text-ink">
                  {box.display_name || box.address}
                </span>
                <span className="block truncate text-[11px] text-muted">{box.address}</span>
              </span>
              {box.unread_count ? (
                <span className="rounded-full bg-soft px-2 py-0.5 text-[11px] font-bold text-forest-dark">
                  {box.unread_count}
                </span>
              ) : null}
            </button>
          ))}

          <div className="my-1 h-px bg-line" />
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              selectMailbox("all");
              setOpen(false);
            }}
            className={`flex w-full items-center gap-2.5 px-3 py-2 text-left transition hover:bg-cream ${
              activeMailboxId === "all" ? "bg-soft" : ""
            }`}
          >
            <span className="flex h-2.5 w-2.5 flex-none items-center justify-center rounded-full bg-ink" />
            <span className="text-[13px] font-bold text-ink">Toutes les boîtes</span>
          </button>
        </div>
      ) : null}
    </div>
  );
}
