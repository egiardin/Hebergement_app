import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

/**
 * Tests — libellés de dossiers **par rôle JMAP**.
 *
 * Le serveur renvoie souvent les noms en anglais (« Inbox », « Sent ») : la vue
 * Pierre doit les afficher en français d'après leur **rôle**, en vue d'une boîte
 * comme en vue agrégée. Un dossier sans rôle connu (ou un libellé créé par
 * l'utilisateur) garde son nom **tel quel** : casse et accents préservés.
 */
const { mail } = vi.hoisted(() => ({
  mail: {
    folders: [],
    labels: [],
    activeFolderId: null,
    activeMailboxId: 1,
    selectFolder: () => {},
  },
}));

vi.mock("./MailProvider.jsx", () => ({ useMail: () => mail }));

import FolderList from "./FolderList.jsx";

/** Dossiers dont le serveur a envoyé les noms anglais mais les rôles JMAP. */
const ENGLISH_FOLDERS = [
  { id: "inbox_id", name: "Inbox", role: "inbox", unread_count: 2 },
  { id: "sent_id", name: "Sent", role: "sent", unread_count: 0 },
  { id: "drafts_id", name: "Drafts", role: "drafts", unread_count: 0 },
  { id: "trash_id", name: "Trash", role: "trash", unread_count: 0 },
];

function renderFolders(folders, extra = {}) {
  mail.folders = folders;
  mail.labels = [];
  mail.activeFolderId = extra.activeFolderId ?? null;
  mail.activeMailboxId = extra.activeMailboxId ?? 1;
  return render(<FolderList />);
}

afterEach(() => {
  cleanup();
});

describe("FolderList — libellés français par rôle", () => {
  it("affiche les rôles connus en français, malgré des noms anglais (vue d'une boîte)", () => {
    renderFolders(ENGLISH_FOLDERS);

    expect(screen.getByText("Boîte de réception")).toBeTruthy();
    expect(screen.getByText("Envoyés")).toBeTruthy();
    expect(screen.getByText("Brouillons")).toBeTruthy();
    expect(screen.getByText("Corbeille")).toBeTruthy();
    // Les noms anglais du serveur ne percent pas à l'écran.
    expect(screen.queryByText("Inbox")).toBeNull();
    expect(screen.queryByText("Sent")).toBeNull();
  });

  it("affiche les mêmes libellés français en vue agrégée", () => {
    renderFolders(ENGLISH_FOLDERS, { activeMailboxId: "all" });

    expect(screen.getByText("Boîte de réception")).toBeTruthy();
    expect(screen.getByText("Envoyés")).toBeTruthy();
    expect(screen.getByText("Brouillons")).toBeTruthy();
    expect(screen.getByText("Corbeille")).toBeTruthy();
  });

  it("conserve le libellé personnalisé de l'utilisateur, casse et accents compris", () => {
    mail.folders = [{ id: "inbox_id", name: "Boîte de réception", role: "inbox" }];
    mail.labels = [{ id: "l1", name: "Séjours d'Affaires", color: "#0a0", unread_count: 0 }];
    mail.activeFolderId = null;
    mail.activeMailboxId = 1;
    render(<FolderList />);

    expect(screen.getByText("Séjours d'Affaires")).toBeTruthy();
  });
});
