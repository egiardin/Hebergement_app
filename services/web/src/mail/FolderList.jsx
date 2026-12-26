import { useRef, useState } from "react";

import Icon from "../components/Icon.jsx";
import { useFocusScope } from "../lib/focus.js";
import { useMail } from "./MailProvider.jsx";

const ROLE_ICON = {
  inbox: Icon.Inbox,
  snoozed: Icon.Snooze,
  starred: Icon.Star,
  sent: Icon.Send,
  drafts: Icon.Draft,
  scheduled: Icon.Clock,
  "all-mail": Icon.AllMail,
  trash: Icon.Trash,
  junk: Icon.Archive,
  archive: Icon.Archive,
};

/**
 * Libellés français des dossiers **par rôle JMAP** : quel que soit le nom
 * renvoyé par le serveur (souvent l'anglais), un dossier de rôle connu porte
 * toujours son libellé français. Un dossier `custom` ou inconnu garde le nom
 * personnalisé par l'utilisateur, tel quel.
 */
export const ROLE_LABEL = {
  inbox: "Boîte de réception",
  sent: "Envoyés",
  drafts: "Brouillons",
  trash: "Corbeille",
  snoozed: "En attente",
  junk: "Indésirables",
  archive: "Archives",
};

/** Libellé affichable d'un dossier : rôle connu → français, sinon nom serveur. */
export function folderLabel(folder) {
  return ROLE_LABEL[folder?.role] || folder?.name || "";
}

function FolderButton({ folder, active, onSelect }) {
  const Component = ROLE_ICON[folder.role] || Icon.Archive;
  const label = folderLabel(folder);
  return (
    <button
      type="button"
      onClick={() => onSelect(folder.id)}
      className={`flex w-full items-center gap-3 rounded-input px-3 py-2 text-left text-[13px] font-bold transition ${
        active ? "bg-soft text-forest-dark" : "text-muted hover:bg-cream hover:text-ink"
      }`}
    >
      <Component size={18} />
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {folder.unread_count ? (
        <span className="rounded-full bg-forest px-2 py-0.5 text-[11px] font-bold text-white">
          {folder.unread_count}
        </span>
      ) : null}
    </button>
  );
}

/** Ordonne les libellés en profondeur : un parent précède toujours ses enfants. */
function flattenLabels(labels) {
  const ids = new Set(labels.map((label) => label.id));
  const rows = [];
  const walk = (parentId, depth) => {
    labels
      .filter((label) => {
        const parent = label.parent_id || null;
        // Une racine orpheline (parent absent de la liste) remonte au premier niveau.
        return parentId === null ? parent === null || !ids.has(parent) : parent === parentId;
      })
      .forEach((label) => {
        rows.push({ label, depth });
        walk(label.id, depth + 1);
      });
  };
  walk(null, 0);
  return rows;
}

/** Saisie en ligne du nom d'un libellé (création ou renommage). */
function NameInput({ initial, placeholder, onCancel, onSubmit }) {
  const [value, setValue] = useState(initial || "");
  const submit = () => {
    const name = value.trim();
    if (name) onSubmit(name);
  };
  return (
    <div className="flex items-center gap-1">
      <input
        autoFocus
        value={value}
        placeholder={placeholder}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            submit();
          } else if (event.key === "Escape") {
            event.preventDefault();
            onCancel();
          }
        }}
        className="min-w-0 flex-1 rounded-input border border-border-input bg-white px-2 py-1 text-[13px] text-ink outline-none focus:border-forest"
      />
      <button
        type="button"
        onClick={submit}
        disabled={!value.trim()}
        aria-label="Valider"
        className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-forest transition hover:bg-soft disabled:opacity-40"
      >
        <Icon.Check size={15} />
      </button>
      <button
        type="button"
        onClick={onCancel}
        aria-label="Annuler"
        className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
      >
        <Icon.Close size={15} />
      </button>
    </div>
  );
}

/**
 * Une ligne de libellé : sélection, pastille de couleur, compteur et menu
 * (renommer, sous-libellé, déplacer à la racine, supprimer).
 */
function LabelRow({ label, depth, active, canEdit, onSelect }) {
  const { createLabel, renameLabel, moveLabel, deleteLabel } = useMail();
  const [menuOpen, setMenuOpen] = useState(false);
  const [draft, setDraft] = useState(null); // { mode: "rename" | "child", value }
  const [confirming, setConfirming] = useState(false);

  const closeMenus = () => {
    setMenuOpen(false);
    setConfirming(false);
  };

  const menuRef = useRef(null);
  useFocusScope(menuOpen, menuRef, closeMenus, { arrows: true });

  const entries = [
    { key: "child", icon: Icon.Plus, label: "Nouveau sous-libellé" },
    { key: "rename", icon: Icon.Pencil, label: "Renommer" },
    ...(label.parent_id
      ? [{ key: "root", icon: Icon.Tag, label: "Déplacer à la racine" }]
      : []),
    { key: "delete", icon: Icon.Trash, label: "Supprimer", danger: true },
  ];

  const run = (key) => {
    setMenuOpen(false);
    if (key === "child") setDraft({ mode: "child", value: "" });
    else if (key === "rename") setDraft({ mode: "rename", value: label.name });
    else if (key === "root") moveLabel(label.id, null);
    else if (key === "delete") setConfirming(true);
  };

  const submitDraft = (name) => {
    if (draft.mode === "rename") renameLabel(label.id, name);
    else createLabel(name, label.id);
    setDraft(null);
  };

  return (
    <div>
      <div
        className={`group flex items-center rounded-input pr-1 transition ${
          active ? "bg-soft text-forest-dark" : "text-muted hover:bg-cream hover:text-ink"
        }`}
        style={{ paddingLeft: `${12 + depth * 14}px` }}
      >
        {draft?.mode === "rename" ? (
          <div className="flex-1 py-0.5 pr-1">
            <NameInput
              initial={draft.value}
              placeholder="Nom du libellé"
              onCancel={() => setDraft(null)}
              onSubmit={submitDraft}
            />
          </div>
        ) : (
          <>
            <button
              type="button"
              onClick={() => onSelect(label.id)}
              className="flex min-w-0 flex-1 items-center gap-2.5 py-2 text-left text-[13px] font-bold"
            >
              <span
                className="h-2.5 w-2.5 flex-none rounded-sm"
                style={{ backgroundColor: label.color || "#9ca3af" }}
              />
              <span className="min-w-0 flex-1 truncate">{label.name}</span>
              {label.unread_count ? (
                <span className="flex-none text-[11px] font-bold text-forest">
                  {label.unread_count}
                </span>
              ) : null}
            </button>
            {canEdit ? (
              <button
                type="button"
                aria-label={`Actions pour ${label.name}`}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                onClick={() => setMenuOpen((value) => !value)}
                className={`flex h-7 w-7 flex-none items-center justify-center rounded-full transition hover:bg-white hover:text-ink ${
                  menuOpen ? "text-ink" : "text-muted opacity-0 group-hover:opacity-100"
                }`}
              >
                <Icon.Menu size={15} />
              </button>
            ) : null}
          </>
        )}
      </div>

      {menuOpen ? (
        <>
          <div className="fixed inset-0 z-30" onClick={closeMenus} aria-hidden="true" />
          <div
            ref={menuRef}
            role="menu"
            aria-label={`Actions pour ${label.name}`}
            className="relative z-40 ml-3 w-56 overflow-hidden rounded-card border border-line bg-white py-1 shadow-card"
          >
            {entries.map((entry) => (
              <button
                key={entry.key}
                type="button"
                role="menuitem"
                onClick={() => run(entry.key)}
                className={`flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-bold transition hover:bg-cream ${
                  entry.danger ? "text-status-err" : "text-ink"
                }`}
              >
                <entry.icon size={14} className={entry.danger ? "" : "text-muted"} />
                {entry.label}
              </button>
            ))}
          </div>
        </>
      ) : null}

      {confirming ? (
        <div className="mx-3 my-1 rounded-card border border-status-err/40 bg-status-err-bg px-3 py-2 text-xs text-status-err">
          <p className="font-bold">Supprimer «&nbsp;{label.name}&nbsp;» ?</p>
          <p className="mt-0.5 text-[11px] text-status-err/80">
            Les messages sont conservés. Les sous-libellés sont aussi supprimés.
          </p>
          <div className="mt-1.5 flex justify-end gap-1.5">
            <button
              type="button"
              onClick={() => setConfirming(false)}
              className="rounded-full border border-border-input px-3 py-1 font-bold text-ink transition hover:border-forest"
            >
              Annuler
            </button>
            <button
              type="button"
              onClick={() => {
                deleteLabel(label.id);
                setConfirming(false);
              }}
              className="rounded-full bg-status-err px-3 py-1 font-bold text-white transition hover:opacity-90"
            >
              Supprimer
            </button>
          </div>
        </div>
      ) : null}

      {draft?.mode === "child" ? (
        <div className="ml-3" style={{ paddingLeft: `${12 + depth * 14}px` }}>
          <NameInput
            placeholder="Nom du sous-libellé"
            onCancel={() => setDraft(null)}
            onSubmit={submitDraft}
          />
        </div>
      ) : null}
    </div>
  );
}

/** Section « Libellés » : arbre coloré + création à la racine. */
function LabelSection({ labels, activeFolderId, canEdit, onSelect }) {
  const { createLabel } = useMail();
  const [creating, setCreating] = useState(false);
  const rows = flattenLabels(labels);

  return (
    <div className="mt-3">
      <div className="flex items-center gap-2 px-3 pb-1">
        <span className="pierre-eyebrow flex-1">Libellés</span>
        {canEdit ? (
          <button
            type="button"
            onClick={() => setCreating(true)}
            aria-label="Nouveau libellé"
            title="Nouveau libellé"
            className="flex h-6 w-6 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
          >
            <Icon.Plus size={15} />
          </button>
        ) : null}
      </div>

      {creating ? (
        <div className="px-3 pb-1">
          <NameInput
            placeholder="Nom du libellé"
            onCancel={() => setCreating(false)}
            onSubmit={(name) => {
              createLabel(name, null);
              setCreating(false);
            }}
          />
        </div>
      ) : null}

      {rows.length ? (
        <div className="flex flex-col gap-0.5">
          {rows.map((row) => (
            <LabelRow
              key={row.label.id}
              label={row.label}
              depth={row.depth}
              active={row.label.id === activeFolderId}
              canEdit={canEdit}
              onSelect={onSelect}
            />
          ))}
        </div>
      ) : !creating ? (
        <p className="px-3 py-1 text-[11px] text-muted">
          {canEdit ? "Aucun libellé. Utilise « + » pour en créer." : "Aucun libellé."}
        </p>
      ) : null}
    </div>
  );
}

/** Colonne des dossiers et des libellés de la boîte sélectionnée. */
export default function FolderList() {
  const { folders, labels, activeFolderId, activeMailboxId, selectFolder } = useMail();
  const standard = folders.filter((folder) => folder.role !== "custom");

  if (!folders.length) {
    return <p className="px-3 py-2 text-xs text-muted">Aucun dossier.</p>;
  }

  return (
    <nav className="flex flex-col gap-0.5">
      {standard.map((folder) => (
        <FolderButton
          key={folder.id}
          folder={folder}
          active={folder.id === activeFolderId}
          onSelect={selectFolder}
        />
      ))}
      <LabelSection
        labels={labels}
        activeFolderId={activeFolderId}
        canEdit={activeMailboxId !== "all"}
        onSelect={selectFolder}
      />
    </nav>
  );
}
