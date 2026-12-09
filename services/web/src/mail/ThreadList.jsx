import { useEffect, useMemo, useRef, useState } from "react";

import Icon from "../components/Icon.jsx";
import Avatar from "../components/Avatar.jsx";
import { useFocusScope } from "../lib/focus.js";
import { displayName, listDate, pluralize } from "../lib/format.js";
import { SORT_OPTIONS, sortThreads } from "../lib/prefs.js";
import { useMail } from "./MailProvider.jsx";
import AdvancedSearch from "./AdvancedSearch.jsx";
import PreferencesDialog from "./PreferencesDialog.jsx";
import SnoozeMenu from "./SnoozeMenu.jsx";

function StarMark({ starred }) {
  return (
    <span
      className="mt-0.5 flex h-7 w-7 flex-none items-center justify-center"
      title={starred ? "Marqué d’une étoile" : ""}
    >
      <Icon.Star size={16} filled={starred} className={starred ? "" : "text-line"} />
    </span>
  );
}

/** Case de sélection : n'ouvre pas la conversation (arrêt de la propagation). */
function SelectionCheckbox({ checked, onChange, label }) {
  return (
    <span
      className="flex h-8 w-6 flex-none items-center justify-center"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <input
        type="checkbox"
        checked={checked}
        onChange={onChange}
        aria-label={label}
        className="h-4 w-4 cursor-pointer rounded border-line accent-[#568B47]"
      />
    </span>
  );
}

/** Menu « … » d'une ligne : mêmes commandes métier que la barre d'actions. */
function RowMenu({ item, onCommand, onSnooze, onLabels, onClose }) {
  const snoozed = Boolean(item.snoozed_until);
  const ref = useRef(null);
  useFocusScope(true, ref, onClose, { arrows: true });
  const entries = [
    {
      action: item.is_unread ? "read" : "unread",
      icon: Icon.Inbox,
      label: item.is_unread ? "Marquer comme lu" : "Marquer comme non lu",
    },
    {
      action: item.is_starred ? "unstar" : "star",
      icon: Icon.Star,
      label: item.is_starred ? "Retirer l’étoile" : "Ajouter une étoile",
    },
    { action: "snooze", icon: Icon.Snooze, label: snoozed ? "Modifier la mise en attente" : "Mettre en attente" },
    ...(snoozed
      ? [{ action: "unsnooze", icon: Icon.Snooze, label: "Réactiver maintenant" }]
      : []),
    {
      action: item.is_muted ? "unmute" : "mute",
      icon: Icon.BellOff,
      label: item.is_muted ? "Ne plus ignorer" : "Ignorer",
    },
    {
      action: item.is_important ? "unimportant" : "important",
      icon: Icon.Flag,
      label: item.is_important ? "Ne plus marquer comme important" : "Marquer comme important",
    },
    { action: "label", icon: Icon.Tag, label: "Étiqueter" },
    { action: "archive", icon: Icon.Archive, label: "Archiver" },
    { action: "inbox", icon: Icon.Inbox, label: "Remettre en réception" },
    { action: "trash", icon: Icon.Trash, label: "Mettre à la corbeille" },
    { action: "spam", icon: Icon.Alert, label: "Marquer comme indésirable" },
    { action: "delete", icon: Icon.Trash, label: "Supprimer définitivement", danger: true },
  ];
  return (
    <>
      <div className="fixed inset-0 z-20" onClick={onClose} aria-hidden="true" />
      <div
        ref={ref}
        role="menu"
        aria-label="Autres actions"
        className="absolute right-2 top-11 z-30 w-60 overflow-hidden rounded-card border border-line bg-white py-1 shadow-card"
      >
        {entries.map((entry) => (
          <button
            key={entry.action}
            type="button"
            role="menuitem"
            onClick={() => {
              onClose();
              if (entry.action === "label") onLabels();
              else if (entry.action === "snooze") onSnooze();
              else onCommand(entry.action, [item.thread_id]);
            }}
            className={`flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-bold transition hover:bg-cream ${
              entry.danger ? "text-status-err" : "text-ink"
            }`}
          >
            <entry.icon size={15} className={entry.danger ? "" : "text-muted"} />
            {entry.label}
          </button>
        ))}
      </div>
    </>
  );
}

/**
 * Sélecteur de libellés : coche ceux déjà appliqués à toutes les conversations
 * ciblées ; chaque clic applique ou retire le libellé à l'ensemble de la cible.
 */
function LabelPicker({ applied, targets, onDone, onClose, className = "" }) {
  const { labels, runAction } = useMail();
  const ref = useRef(null);
  useFocusScope(true, ref, onClose, { arrows: true });
  const toggle = (label, checked) => {
    runAction(checked ? "unlabel" : "label", { threads: targets, labelId: label.id });
    onDone?.();
  };
  return (
    <>
      <div className="fixed inset-0 z-20" onClick={onClose} aria-hidden="true" />
      <div
        ref={ref}
        role="menu"
        aria-label="Étiqueter"
        className={`absolute z-30 w-64 overflow-hidden rounded-card border border-line bg-white py-1 shadow-card ${className}`}
      >
        <p className="px-3 pb-1 pt-1.5 text-[10px] font-bold uppercase tracking-wide text-muted">
          Libellés
        </p>
        {labels.length ? (
          labels.map((label) => {
            const checked = applied.has(label.name);
            return (
              <button
                key={label.id}
                type="button"
                role="menuitemcheckbox"
                aria-checked={checked}
                onClick={() => toggle(label, checked)}
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-bold text-ink transition hover:bg-cream"
              >
                <span
                  className="flex h-4 w-4 flex-none items-center justify-center rounded border"
                  style={{
                    borderColor: label.color || "#9ca3af",
                    backgroundColor: checked ? label.color || "#9ca3af" : "transparent",
                  }}
                >
                  {checked ? <Icon.Check size={11} className="text-white" /> : null}
                </span>
                <span className="min-w-0 flex-1 truncate">{label.name}</span>
              </button>
            );
          })
        ) : (
          <p className="px-3 py-2 text-xs text-muted">Aucun libellé. Crée-en dans la navigation.</p>
        )}
      </div>
    </>
  );
}

function ThreadRow({
  item,
  account,
  active,
  selected,
  unified,
  colorFor,
  onOpen,
  onToggleSelect,
  onCommand,
  onSnooze,
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [labelOpen, setLabelOpen] = useState(false);
  const [snoozeOpen, setSnoozeOpen] = useState(false);
  const appliedLabels = useMemo(() => new Set(item.labels || []), [item.labels]);

  // « Menu clavier » : la ligne focalisée répond aux mêmes commandes.
  const shortcuts = {
    x: () => onToggleSelect(item.thread_id),
    e: () => onCommand("archive", [item.thread_id]),
    s: () => onCommand(item.is_starred ? "unstar" : "star", [item.thread_id]),
    u: () => onCommand(item.is_unread ? "read" : "unread", [item.thread_id]),
    "#": () => onCommand("delete", [item.thread_id]),
    Delete: () => onCommand("delete", [item.thread_id]),
  };

  return (
    <li>
      <div
        role="button"
        tabIndex={0}
        data-thread-row={item.thread_id}
        aria-selected={selected}
        aria-label={`${item.is_unread ? "Non lu. " : ""}${displayName(item.from) || "Expéditeur inconnu"}, ${
          item.subject || "sans objet"
        }, ${listDate(item.date)}`}
        onClick={() => onOpen(item.thread_id)}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onOpen(item.thread_id);
            return;
          }
          const command = shortcuts[event.key];
          if (command) {
            event.preventDefault();
            command();
          }
        }}
        className={`relative flex cursor-pointer items-start gap-2 border-b border-line px-2 py-3 transition ${
          active ? "bg-soft" : selected ? "bg-cream" : "bg-white hover:bg-cream"
        }`}
      >
        <SelectionCheckbox
          checked={selected}
          onChange={() => onToggleSelect(item.thread_id)}
          label={`Sélectionner ${displayName(item.from) || "cette conversation"}`}
        />
        <Avatar person={item.from} color={account?.color_tag || "#568b47"} size="md" className="mt-0.5" />

        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-2">
            <span
              className={`truncate text-sm ${
                item.is_unread ? "font-extrabold text-ink" : "font-bold text-ink"
              }`}
            >
              {displayName(item.from)}
            </span>
            {item.message_count > 1 ? (
              <span
                className="flex-none rounded-full bg-soft px-2 py-0.5 text-[10px] font-bold text-forest-dark"
                title={`${item.message_count} messages dans cette conversation`}
              >
                {item.message_count}
              </span>
            ) : null}
            <span className="ml-auto flex-none text-[11px] text-muted">{listDate(item.date)}</span>
          </div>

          <div className="mt-0.5 flex items-center gap-2">
            {item.is_unread ? (
              <span className="h-2 w-2 flex-none rounded-full bg-forest" aria-label="Non lu" />
            ) : null}
            <span
              className={`truncate text-[13px] ${
                item.is_unread ? "font-bold text-ink" : "text-ink"
              }`}
            >
              {item.subject || "(sans objet)"}
            </span>
            {item.has_attachments ? <Icon.Attach size={14} className="flex-none text-muted" /> : null}
          </div>

          <p className="mt-0.5 truncate text-xs text-muted">{item.snippet}</p>

          {account || item.labels?.length || item.is_muted || item.is_important || item.snoozed_until || item.expires_at ? (
            <div className="mt-1.5 flex flex-wrap items-center gap-1">
              {item.is_important ? (
                <span
                  className="flex items-center gap-1 rounded-full border border-line bg-soft px-2 py-0.5 text-[10px] font-bold text-amber-700"
                  title="Conversation marquée importante"
                >
                  <Icon.Flag size={11} filled />
                  Important
                </span>
              ) : null}
              {item.snoozed_until ? (
                <span
                  className="flex items-center gap-1 rounded-full border border-line bg-soft px-2 py-0.5 text-[10px] font-bold text-forest-dark"
                  title="Réveil automatique à cette échéance"
                >
                  <Icon.Snooze size={11} />
                  En attente jusqu’au {listDate(item.snoozed_until)}
                </span>
              ) : null}
              {item.is_muted ? (
                <span
                  className="flex items-center gap-1 rounded-full border border-line bg-cream px-2 py-0.5 text-[10px] font-bold text-muted"
                  title="Conversation ignorée : les nouvelles réponses n’alertent pas"
                >
                  <Icon.BellOff size={11} />
                  Ignoré
                </span>
              ) : null}
              {item.expires_at ? (
                <span
                  className="flex items-center gap-1 rounded-full border border-line bg-cream px-2 py-0.5 text-[10px] font-bold text-muted"
                  title="Suppression automatique (rétention Stalwart)"
                >
                  <Icon.Trash size={11} />
                  Expire le {listDate(item.expires_at)}
                </span>
              ) : null}
              {account ? (
                <span
                  className="flex items-center gap-1.5 rounded-full border border-line bg-cream px-2 py-0.5 text-[10px] font-bold text-muted"
                  title={account.address}
                >
                  <span
                    className="h-1.5 w-1.5 flex-none rounded-full"
                    style={{ backgroundColor: account.color_tag || "#666" }}
                  />
                  {account.display_name || account.address}
                </span>
              ) : null}
              {item.labels?.map((label) => (
                <span
                  key={label}
                  className="flex items-center gap-1.5 rounded-full border border-line bg-cream px-2 py-0.5 text-[10px] font-bold text-muted"
                >
                  <span
                    className="h-1.5 w-1.5 flex-none rounded-sm"
                    style={{ backgroundColor: colorFor(label) || "#9ca3af" }}
                  />
                  {label}
                </span>
              ))}
            </div>
          ) : null}
        </div>

        <StarMark starred={item.is_starred} />

        <button
          type="button"
          aria-label="Autres actions"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          title="Autres actions"
          onClick={(event) => {
            event.stopPropagation();
            setMenuOpen((value) => !value);
          }}
          onKeyDown={(event) => event.stopPropagation()}
          className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-ink"
        >
          <Icon.Menu size={16} />
        </button>

        {menuOpen ? (
          <RowMenu
            item={item}
            onCommand={onCommand}
            onSnooze={() => {
              setMenuOpen(false);
              setSnoozeOpen(true);
            }}
            onLabels={() => setLabelOpen(true)}
            onClose={() => setMenuOpen(false)}
          />
        ) : null}

        {snoozeOpen ? (
          <SnoozeMenu
            onPick={(until) => {
              setSnoozeOpen(false);
              onSnooze(until);
            }}
            onClose={() => setSnoozeOpen(false)}
            className="right-11 top-11"
          />
        ) : null}

        {labelOpen ? (
          <LabelPicker
            applied={appliedLabels}
            targets={[item.thread_id]}
            onDone={() => setLabelOpen(false)}
            onClose={() => setLabelOpen(false)}
            className="right-11 top-11"
          />
        ) : null}
      </div>
    </li>
  );
}

function EmptyState({ loading, query }) {
  if (loading) {
    return (
      <div className="flex flex-col items-center gap-3 px-5 py-16 text-muted">
        <Icon.Refresh size={26} className="animate-spin text-line" />
        <p className="text-sm">Chargement des conversations…</p>
      </div>
    );
  }
  if (query) {
    return (
      <div className="flex flex-col items-center gap-2 px-5 py-16 text-center text-muted">
        <Icon.Search size={30} className="text-line" />
        <p className="text-sm">Aucun résultat pour « {query} ».</p>
      </div>
    );
  }
  return (
    <div className="flex flex-col items-center gap-2 px-5 py-16 text-center text-muted">
      <Icon.Inbox size={32} className="text-line" />
      <p className="text-sm">Aucune conversation dans ce dossier.</p>
    </div>
  );
}

/** Bandeau d'indisponibilité partielle : nomme les adresses en panne, propose la reprise. */
function UnavailableBanner({ entries, accounts, onRetry, loading }) {
  const label = (mailboxId) =>
    accounts.find((box) => box.id === mailboxId)?.address || `Boîte ${mailboxId}`;
  const names = entries.map((entry) => label(entry.mailbox_id)).join(", ");
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-line bg-[#fff7ed] px-4 py-2 text-xs text-[#9a3412]"
    >
      <Icon.Alert size={15} className="flex-none" />
      <span className="min-w-0 flex-1">
        {entries.length > 1 ? "Adresses indisponibles : " : "Adresse indisponible : "}
        <span className="font-bold">{names}</span>. Les messages disponibles restent affichés.
      </span>
      <button
        type="button"
        onClick={onRetry}
        disabled={loading}
        className="flex-none rounded-full border border-[#fdba74] px-3 py-1 font-bold transition hover:bg-[#ffedd5] disabled:opacity-50"
      >
        Réessayer
      </button>
    </div>
  );
}

/** Confirmation d'un niveau supérieur pour la suppression définitive (irréversible). */
function ConfirmDelete({ count, onCancel, onConfirm }) {
  const ref = useRef(null);
  useFocusScope(true, ref, onCancel, { trap: true, initial: '[data-confirm-cancel]' });
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4">
      <div
        ref={ref}
        role="alertdialog"
        aria-modal="true"
        aria-label="Confirmer la suppression définitive"
        className="w-full max-w-sm rounded-card border border-line bg-white p-5 shadow-card"
      >
        <h2 className="text-base font-extrabold tracking-[-0.02em] text-ink">
          Supprimer définitivement ?
        </h2>
        <p className="mt-2 text-sm text-muted">
          {pluralize(count, "conversation")} ser{count > 1 ? "ont" : "a"} retiré
          {count > 1 ? "es" : "e"} pour de bon. Cette action ne peut pas être annulée.
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button
            type="button"
            data-confirm-cancel
            onClick={onCancel}
            className="rounded-full border border-border-input px-4 py-2 text-xs font-bold text-ink transition hover:border-forest hover:text-forest"
          >
            Annuler
          </button>
          <button
            type="button"
            onClick={onConfirm}
            className="rounded-full bg-status-err px-4 py-2 text-xs font-bold text-white transition hover:opacity-90"
          >
            Supprimer définitivement
          </button>
        </div>
      </div>
    </div>
  );
}

/** Bouton compact de la barre d'actions de masse. */
function ToolbarButton({ icon: Glyph, label, danger, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`flex flex-none items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-bold transition ${
        danger
          ? "border-status-err/40 text-status-err hover:bg-status-err-bg"
          : "border-border-nav text-ink hover:border-forest hover:text-forest"
      }`}
    >
      {Glyph ? <Glyph size={15} /> : null}
      {label}
    </button>
  );
}

/** Liste des conversations de la portée courante + sélection, actions, pagination. */
export default function ThreadList({ className = "flex" }) {
  const {
    accounts,
    activeMailboxId,
    activeFolderId,
    folders,
    labels,
    threads,
    loadingThreads,
    page,
    query,
    setQuery,
    goToPage,
    activeThread,
    openThread,
    refresh,
    selection,
    toggleSelected,
    setSelectionTo,
    clearSelection,
    runAction,
    prefs,
    setPref,
  } = useMail();

  const [scopeExtended, setScopeExtended] = useState(false);
  const [pendingDelete, setPendingDelete] = useState(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [toolbarLabels, setToolbarLabels] = useState(false);
  const [toolbarSnooze, setToolbarSnooze] = useState(false);

  const unified = activeMailboxId === "all";
  // Dossier purgé automatiquement par Stalwart (Corbeille, Indésirables) : l'API
  // annonce sa rétention, qu'on affiche sans promettre plus que le serveur.
  const retentionFolder = folders.find((folder) => folder.id === activeFolderId && folder.retention_days);
  const totalPages = Math.max(1, Math.ceil(threads.total / 30));
  const hasItems = threads.items.length > 0;
  const unavailable = threads.unavailable || [];
  const accountById = (mailboxId) => accounts.find((box) => box.id === mailboxId);

  const colorByName = useMemo(
    () => new Map(labels.map((label) => [label.name, label.color])),
    [labels]
  );
  const colorFor = (name) => colorByName.get(name);

  // Tri d'affichage (T16) : préférence personnelle appliquée par-dessus l'ordre
  // du serveur (date décroissante), de façon **stable**.
  const items = useMemo(() => sortThreads(threads.items, prefs.sort), [threads.items, prefs.sort]);
  const pageIds = items.map((item) => item.thread_id);
  const allSelected = hasItems && pageIds.every((id) => selection.includes(id));
  const selecting = selection.length > 0 || scopeExtended;
  const selectedCount = scopeExtended ? threads.total : selection.length;
  const canExtend = allSelected && !scopeExtended && threads.total > threads.items.length;

  // Libellés communs à toute la sélection (pour cocher le sélecteur) : on ne
  // dispose que des conversations de la page courante.
  const commonLabels = useMemo(() => {
    const rows = threads.items.filter((item) => selection.includes(item.thread_id));
    if (!rows.length) return new Set();
    let common = new Set(rows[0].labels || []);
    for (const row of rows.slice(1)) {
      const names = new Set(row.labels || []);
      common = new Set([...common].filter((name) => names.has(name)));
    }
    return common;
  }, [threads.items, selection]);

  // Vider la sélection remet l'extension « tous les résultats » à zéro.
  useEffect(() => {
    if (!selection.length) setScopeExtended(false);
  }, [selection.length]);

  const requestCommand = (action, targets) => {
    if (action === "delete") setPendingDelete({ action, targets, scope: false });
    else runAction(action, { threads: targets });
  };

  /** Met en attente une conversation jusqu'à `until` (échéance à fuseau explicite). */
  const snoozeThread = (threadId, until) => runAction("snooze", { threads: [threadId], until });

  /** Met en attente la sélection — ou tous les résultats — jusqu'à `until`. */
  const snoozeSelection = (until) => {
    setToolbarSnooze(false);
    if (scopeExtended) runAction("snooze", { scope: true, until });
    else runAction("snooze", { threads: selection, until });
  };

  /** Commandes de la barre : elles portent soit la page, soit tous les résultats. */
  const runSelection = (action) => {
    if (action === "delete") {
      setPendingDelete({ action, targets: selection, scope: scopeExtended });
    } else if (scopeExtended) {
      runAction(action, { scope: true });
    } else {
      runAction(action, { threads: selection });
    }
  };

  const confirmDelete = () => {
    const pending = pendingDelete;
    setPendingDelete(null);
    if (!pending) return;
    runAction("delete", pending.scope ? { scope: true } : { threads: pending.targets });
    // La ligne visée disparaît : on repose le focus en tête de liste (T19).
    requestAnimationFrame(() => {
      document.querySelector("[data-thread-row]")?.focus();
    });
  };

  const togglePage = () => {
    if (allSelected) clearSelection();
    else setSelectionTo(pageIds);
  };

  return (
    <section className={`min-w-0 flex-1 flex-col border-r border-line bg-white ${className}`}>
      <header className="flex items-center gap-3 border-b border-border-nav px-4 py-3">
        <button
          type="button"
          onClick={() => refresh()}
          aria-label="Rafraîchir"
          className="flex h-9 w-9 flex-none items-center justify-center rounded-full border border-border-nav text-muted transition hover:border-forest hover:text-forest"
        >
          <Icon.Refresh size={17} className={loadingThreads ? "animate-spin" : ""} />
        </button>
        <div className="flex min-w-0 max-w-[420px] flex-1 items-center gap-2 rounded-full border border-border-nav bg-surface-warm px-3 py-2">
          <Icon.Search size={17} className="flex-none text-muted" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Rechercher dans les messages"
            data-search-input=""
            aria-label="Rechercher dans les messages"
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted"
          />
          {query ? (
            <button
              type="button"
              aria-label="Effacer la recherche"
              onClick={() => setQuery("")}
              className="flex-none text-muted hover:text-ink"
            >
              <Icon.Close size={16} />
            </button>
          ) : null}
        </div>
        <button
          type="button"
          onClick={() => setAdvancedOpen((value) => !value)}
          aria-label="Recherche avancée"
          aria-expanded={advancedOpen}
          title="Recherche avancée"
          className={`flex h-9 w-9 flex-none items-center justify-center rounded-full border transition hover:border-forest hover:text-forest ${
            advancedOpen ? "border-forest text-forest" : "border-border-nav text-muted"
          }`}
        >
          <Icon.Filter size={17} />
        </button>
        <button
          type="button"
          onClick={() => setSettingsOpen(true)}
          aria-label="Réglages"
          title="Réglages"
          className="ml-auto flex h-9 w-9 flex-none items-center justify-center rounded-full border border-border-nav text-muted transition hover:border-forest hover:text-forest"
        >
          <Icon.Settings size={17} />
        </button>
      </header>

      {advancedOpen ? <AdvancedSearch onClose={() => setAdvancedOpen(false)} /> : null}

      {retentionFolder ? (
        <div className="flex items-center gap-2 border-b border-line bg-surface-warm px-4 py-2 text-[11px] text-muted">
          <Icon.Trash size={14} className="flex-none" />
          <span className="min-w-0 flex-1">
            Ce dossier est purgé automatiquement par le serveur après{" "}
            <span className="font-bold">{retentionFolder.retention_days} jours</span>. Délai
            indicatif&nbsp;: c’est Stalwart qui décide, l’application ne le garantit pas.
          </span>
        </div>
      ) : null}

      <div className="flex items-center gap-2 border-b border-line px-4 py-2">
        <label className="flex h-7 w-7 flex-none items-center justify-center">
          <input
            type="checkbox"
            checked={allSelected}
            ref={(node) => {
              if (node) node.indeterminate = selection.length > 0 && !allSelected;
            }}
            onChange={togglePage}
            disabled={!hasItems}
            aria-label="Sélectionner la page"
            className="h-4 w-4 cursor-pointer rounded border-line accent-[#568B47] disabled:opacity-40"
          />
        </label>
        <span className="text-xs text-muted">
          {loadingThreads
            ? hasItems
              ? "Actualisation…"
              : "Chargement…"
            : pluralize(threads.total, "conversation")}
        </span>
        <div className="ml-auto flex items-center gap-1 text-xs">
          <label className="mr-1 flex items-center gap-1 text-muted">
            <Icon.Sort size={14} className="flex-none" />
            <span className="sr-only">Trier les conversations</span>
            <select
              value={prefs.sort}
              onChange={(event) => setPref("sort", event.target.value)}
              aria-label="Trier les conversations"
              className="rounded-full border border-border-nav bg-surface-warm py-1 pl-2 pr-5 font-bold text-ink outline-none transition hover:border-forest focus:border-forest"
            >
              {SORT_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            disabled={page <= 1}
            onClick={() => goToPage(page - 1)}
            className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-cream disabled:opacity-40"
            aria-label="Page précédente"
          >
            <Icon.Back size={15} />
          </button>
          <span className="text-muted">
            {page} / {totalPages}
          </span>
          <button
            type="button"
            disabled={page >= totalPages}
            onClick={() => goToPage(page + 1)}
            className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-cream disabled:opacity-40"
            aria-label="Page suivante"
          >
            <Icon.Back size={15} className="rotate-180" />
          </button>
        </div>
      </div>

      {selecting ? (
        <div className="flex flex-wrap items-center gap-2 border-b border-line bg-soft px-4 py-2">
          <button
            type="button"
            onClick={() => (scopeExtended ? setScopeExtended(false) : clearSelection())}
            aria-label="Vider la sélection"
            className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-ink"
          >
            <Icon.Close size={15} />
          </button>
          <span className="text-xs font-bold text-ink">
            {pluralize(selectedCount, "conversation")} sélectionnée
            {selectedCount > 1 ? "s" : ""}
            {scopeExtended ? " (tous les résultats)" : ""}
          </span>
          <div className="relative ml-auto flex flex-wrap items-center gap-1.5">
            <ToolbarButton icon={Icon.Inbox} label="Lu" onClick={() => runSelection("read")} />
            <ToolbarButton icon={Icon.Inbox} label="Non lu" onClick={() => runSelection("unread")} />
            <ToolbarButton icon={Icon.Star} label="Étoile" onClick={() => runSelection("star")} />
            <ToolbarButton icon={Icon.Flag} label="Important" onClick={() => runSelection("important")} />
            {labels.length && !scopeExtended ? (
              <ToolbarButton
                icon={Icon.Tag}
                label="Étiqueter"
                onClick={() => setToolbarLabels((value) => !value)}
              />
            ) : null}
            <ToolbarButton icon={Icon.Archive} label="Archiver" onClick={() => runSelection("archive")} />
            <ToolbarButton icon={Icon.Inbox} label="Réception" onClick={() => runSelection("inbox")} />
            <ToolbarButton
              icon={Icon.Snooze}
              label="En attente"
              onClick={() => setToolbarSnooze((value) => !value)}
            />
            <ToolbarButton icon={Icon.Alert} label="Indésirable" onClick={() => runSelection("spam")} />
            <ToolbarButton icon={Icon.Trash} label="Corbeille" onClick={() => runSelection("trash")} />
            <ToolbarButton icon={Icon.Trash} label="Supprimer" danger onClick={() => runSelection("delete")} />

            {toolbarSnooze ? (
              <SnoozeMenu
                onPick={snoozeSelection}
                onClose={() => setToolbarSnooze(false)}
                className="right-0 top-10"
              />
            ) : null}

            {toolbarLabels ? (
              <LabelPicker
                applied={commonLabels}
                targets={selection}
                onDone={() => setToolbarLabels(false)}
                onClose={() => setToolbarLabels(false)}
                className="right-0 top-10"
              />
            ) : null}
          </div>
        </div>
      ) : null}

      {canExtend ? (
        <button
          type="button"
          onClick={() => setScopeExtended(true)}
          className="border-b border-line bg-surface-warm px-4 py-2 text-left text-xs font-bold text-forest-dark transition hover:bg-cream"
        >
          Sélectionner les {threads.total} conversations correspondant à cette vue
          {query ? ` (recherche « ${query} »)` : ""}
        </button>
      ) : null}

      {unavailable.length ? (
        <UnavailableBanner
          entries={unavailable}
          accounts={accounts}
          onRetry={() => refresh()}
          loading={loadingThreads}
        />
      ) : null}

      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {hasItems ? (
          <>
            <ul>
              {items.map((item) => (
                <ThreadRow
                  key={item.thread_id}
                  item={item}
                  account={unified ? accountById(item.mailbox_id) : null}
                  active={activeThread?.thread_id === item.thread_id}
                  selected={selection.includes(item.thread_id)}
                  unified={unified}
                  colorFor={colorFor}
                  onOpen={openThread}
                  onToggleSelect={toggleSelected}
                  onCommand={requestCommand}
                  onSnooze={(until) => snoozeThread(item.thread_id, until)}
                />
              ))}
            </ul>
            <p className="px-4 py-3 text-center text-[11px] text-muted">
              {page >= totalPages ? "Fin de la liste." : ""}
            </p>
          </>
        ) : (
          <EmptyState loading={loadingThreads} query={query} />
        )}
      </div>

      {pendingDelete ? (
        <ConfirmDelete
          count={pendingDelete.scope ? threads.total : pendingDelete.targets.length}
          onCancel={() => setPendingDelete(null)}
          onConfirm={confirmDelete}
        />
      ) : null}

      {settingsOpen ? <PreferencesDialog onClose={() => setSettingsOpen(false)} /> : null}
    </section>
  );
}
