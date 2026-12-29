import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import ThreadList from "./ThreadList.jsx";
import { useMail } from "./MailProvider.jsx";

vi.mock("./MailProvider.jsx", () => ({ useMail: vi.fn() }));

afterEach(cleanup);

function renderList() {
  const openThread = vi.fn();
  const runAction = vi.fn();

  vi.mocked(useMail).mockReturnValue({
    accounts: [],
    activeMailboxId: 1,
    activeFolderId: "inbox",
    folders: [],
    labels: [],
    threads: {
      total: 2,
      items: [
        { thread_id: "target", subject: "Message témoin", date: "2026-12-29T10:00:00Z" },
        { thread_id: "other", subject: "Autre message", date: "2026-12-28T10:00:00Z" },
      ],
    },
    page: 1,
    query: "",
    selection: [],
    prefs: { sort: "standard" },
    openThread,
    runAction,
  });
  render(<ThreadList />);

  const row = screen.getByRole("button", { name: /Message témoin/ });
  const openMenu = () => fireEvent.click(within(row).getByRole("button", { name: "Autres actions" }));
  return { row, openMenu, openThread, runAction };
}

describe("Actions d’une conversation", () => {
  it("demande confirmation sans ouvrir la conversation et supprime uniquement la cible", () => {
    const { openMenu, openThread, runAction } = renderList();
    openMenu();
    fireEvent.click(screen.getByRole("menuitem", { name: "Supprimer définitivement" }));

    const dialog = screen.getByRole("alertdialog", { name: "Confirmer la suppression définitive" });
    expect(openThread).not.toHaveBeenCalled();
    expect(runAction).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Annuler" }));
    expect(runAction).not.toHaveBeenCalled();

    openMenu();
    fireEvent.click(screen.getByRole("menuitem", { name: "Supprimer définitivement" }));
    const confirmation = within(screen.getByRole("alertdialog"));
    fireEvent.click(confirmation.getByRole("button", { name: "Supprimer définitivement" }));

    expect(runAction).toHaveBeenCalledTimes(1);
    expect(runAction).toHaveBeenCalledWith("delete", { threads: ["target"] });
    expect(openThread).not.toHaveBeenCalled();
  });

  it.each(["Enter", " "])("laisse le bouton du menu gérer la touche %j sans ouvrir la ligne", (key) => {
    const { openMenu, openThread, runAction } = renderList();
    openMenu();
    const item = screen.getByRole("menuitem", { name: "Archiver" });
    item.focus();

    expect(fireEvent.keyDown(item, { key })).toBe(true);
    fireEvent.click(item);

    expect(runAction).toHaveBeenCalledWith("archive", { threads: ["target"] });
    expect(openThread).not.toHaveBeenCalled();
  });

  it("ouvre toujours la conversation en activant sa ligne", () => {
    const { row, openThread } = renderList();

    fireEvent.click(row);
    fireEvent.keyDown(row, { key: "Enter" });

    expect(openThread.mock.calls).toEqual([["target"], ["target"]]);
  });
});
