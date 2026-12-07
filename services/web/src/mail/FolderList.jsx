import Icon from "../components/Icon.jsx";
import { useMail } from "./MailProvider.jsx";

const ROLE_ICON = {
  inbox: Icon.Inbox,
  starred: Icon.Star,
  sent: Icon.Send,
  drafts: Icon.Draft,
  "all-mail": Icon.AllMail,
  trash: Icon.Trash,
  junk: Icon.Archive,
  archive: Icon.Archive,
};

const ROLE_LABEL = {
  junk: "Indésirables",
  archive: "Archives",
};

function FolderButton({ folder, active, onSelect }) {
  const Component = ROLE_ICON[folder.role] || Icon.Archive;
  const label = ROLE_LABEL[folder.role] || folder.name;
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

/** Colonne des dossiers de la boîte sélectionnée. */
export default function FolderList() {
  const { folders, activeFolderId, selectFolder } = useMail();
  if (!folders.length) {
    return <p className="px-3 py-2 text-xs text-muted">Aucun dossier.</p>;
  }
  return (
    <nav className="flex flex-col gap-0.5">
      {folders.map((folder) => (
        <FolderButton
          key={folder.id}
          folder={folder}
          active={folder.id === activeFolderId}
          onSelect={selectFolder}
        />
      ))}
    </nav>
  );
}
