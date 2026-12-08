import { useEffect, useState } from "react";

import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import { pluralize } from "../lib/format.js";
import { ACTION_LABELS, MailProvider, useMail } from "../mail/MailProvider.jsx";
import AccountSwitcher from "../mail/AccountSwitcher.jsx";
import FolderList from "../mail/FolderList.jsx";
import ThreadList from "../mail/ThreadList.jsx";
import ThreadReader from "../mail/ThreadReader.jsx";
import ComposeWindow from "../mail/ComposeWindow.jsx";

function ComposeDock() {
  const { composes } = useMail();
  if (!composes.length) return null;
  return (
    <div className="pointer-events-none fixed bottom-0 right-0 z-40 flex items-end gap-3 sm:right-5">
      {composes.map((compose) => (
        <ComposeWindow key={compose.id} compose={compose} />
      ))}
    </div>
  );
}

/**
 * Rail de navigation : colonne fixe sur grand écran (rétractable), tiroir
 * glissant sur petit écran porté par le bouton menu de l'en-tête.
 */
function MailRail({ drawerOpen, railCollapsed, onClose }) {
  const { openCompose } = useMail();
  return (
    <aside
      aria-label="Navigation de la messagerie"
      className={`fixed inset-y-0 left-0 z-40 flex w-[262px] flex-none flex-col border-r border-line bg-cream transition-transform duration-200 lg:static lg:z-auto lg:translate-x-0 lg:transition-none ${
        drawerOpen ? "translate-x-0" : "-translate-x-full"
      } ${railCollapsed ? "lg:hidden" : ""}`}
    >
      <div className="flex items-center justify-between border-b border-line px-3 py-3 lg:hidden">
        <span className="pierre-eyebrow">Navigation</span>
        <button
          type="button"
          onClick={onClose}
          aria-label="Fermer la navigation"
          className="flex h-8 w-8 items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-ink"
        >
          <Icon.Close size={16} />
        </button>
      </div>
      <div className="border-b border-line p-3">
        <Button
          className="w-full"
          onClick={() => {
            openCompose();
            onClose();
          }}
        >
          <Icon.Compose size={17} /> Nouveau message
        </Button>
      </div>
      <div className="p-3">
        <AccountSwitcher />
      </div>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-3 pb-4">
        <FolderList />
      </div>
    </aside>
  );
}

function ErrorBanner() {
  const { error } = useMail();
  if (!error) return null;
  return (
    <div className="flex items-center gap-2 border-b border-status-err-bg bg-status-err-bg px-4 py-2 text-xs font-bold text-status-err">
      <Icon.Alert size={15} />
      {error}
    </div>
  );
}

/**
 * Bilan de la dernière commande : nombre de messages traités, adresses en échec
 * et annulation disponible. Le bilan par adresse vient du serveur, qui traite
 * chaque boîte séparément.
 */
function ActionBanner() {
  const { report, undo, accounts, undoLastAction, dismissReport } = useMail();
  if (!report && !undo) return null;
  const address = (mailboxId) =>
    accounts.find((box) => box.id === mailboxId)?.address || `Boîte ${mailboxId}`;
  const results = report?.results || [];
  const done = results.reduce((sum, entry) => sum + (entry.count || 0), 0);
  const troubles = results.filter((entry) => entry.status !== "ok");
  const reason = troubles.find((entry) => entry.reason)?.reason || "";
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-line bg-soft px-4 py-2 text-xs text-ink"
    >
      {report ? (
        <span className="min-w-0 flex-1">
          {report.action === "undo" ? (
            <>
              <span className="font-bold">{pluralize(done, "message")}</span> rétabli
              {done > 1 ? "s" : ""} dans l’état antérieur.
            </>
          ) : done > 0 ? (
            <>
              Action «&nbsp;{ACTION_LABELS[report.action] || report.action}&nbsp;» appliquée à{" "}
              <span className="font-bold">{pluralize(done, "message")}</span>.
            </>
          ) : (
            "Aucun message n’a été modifié."
          )}
          {troubles.length ? (
            <span className="text-status-err">
              {" "}
              Adresse{troubles.length > 1 ? "s" : ""} en échec :{" "}
              <span className="font-bold">
                {troubles.map((entry) => address(entry.mailbox_id)).join(", ")}
              </span>
              {reason ? ` — ${reason}` : ""}
            </span>
          ) : null}
        </span>
      ) : (
        <span className="min-w-0 flex-1 font-bold">Tu peux annuler la dernière action.</span>
      )}
      {undo ? (
        <button
          type="button"
          onClick={undoLastAction}
          className="flex-none rounded-full border border-border-input px-3 py-1 font-bold text-forest transition hover:bg-white"
        >
          Annuler
        </button>
      ) : null}
      {report ? (
        <button
          type="button"
          onClick={dismissReport}
          aria-label="Masquer le bilan"
          className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-ink"
        >
          <Icon.Close size={15} />
        </button>
      ) : null}
    </div>
  );
}

function MailWorkspace() {
  const { activeMailboxId, activeFolderId, activeThread } = useMail();
  const [railOpen, setRailOpen] = useState(false);
  const [railCollapsed, setRailCollapsed] = useState(false);
  const [readerPaneOn, setReaderPaneOn] = useState(true);

  // Toute navigation referme le tiroir mobile.
  useEffect(() => {
    setRailOpen(false);
  }, [activeMailboxId, activeFolderId, activeThread]);

  const showReader = Boolean(activeThread) || readerPaneOn;
  const listColumn = activeThread ? "hidden lg:flex" : "flex";
  const readerColumn = activeThread ? "flex" : "hidden lg:flex";

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-center gap-3 border-b border-border-nav px-4 py-3 sm:px-5 sm:py-4">
        <button
          type="button"
          onClick={() => setRailOpen(true)}
          aria-label="Ouvrir la navigation"
          className="flex h-9 w-9 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink lg:hidden"
        >
          <Icon.Menu size={20} />
        </button>
        <button
          type="button"
          onClick={() => setRailCollapsed((value) => !value)}
          aria-label={railCollapsed ? "Afficher la navigation" : "Masquer la navigation"}
          title={railCollapsed ? "Afficher la navigation" : "Masquer la navigation"}
          className="hidden h-9 w-9 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink lg:flex"
        >
          <Icon.Panel size={18} />
        </button>
        <span className="pierre-eyebrow">Webmail</span>
        <h1 className="text-lg font-extrabold tracking-[-0.03em] text-ink">Messagerie</h1>
        <button
          type="button"
          onClick={() => setReaderPaneOn((value) => !value)}
          aria-label={readerPaneOn ? "Masquer le volet de lecture" : "Afficher le volet de lecture"}
          title={readerPaneOn ? "Masquer le volet de lecture" : "Afficher le volet de lecture"}
          className={`ml-auto hidden h-9 w-9 items-center justify-center rounded-full transition hover:bg-cream hover:text-ink lg:flex ${
            readerPaneOn ? "text-forest" : "text-muted"
          }`}
        >
          <Icon.Panel size={18} className="rotate-180" />
        </button>
      </header>
      <ErrorBanner />
      <ActionBanner />
      <div className="relative flex min-h-0 flex-1">
        {railOpen ? (
          <div
            className="fixed inset-0 z-30 bg-ink/30 lg:hidden"
            onClick={() => setRailOpen(false)}
            aria-hidden="true"
          />
        ) : null}
        <MailRail
          drawerOpen={railOpen}
          railCollapsed={railCollapsed}
          onClose={() => setRailOpen(false)}
        />
        <ThreadList className={listColumn} />
        {showReader ? <ThreadReader className={readerColumn} /> : null}
      </div>
      <ComposeDock />
    </div>
  );
}

/** Page Messagerie : fournit l'état du webmail puis compose les trois volets. */
export default function MailPage() {
  return (
    <MailProvider>
      <MailWorkspace />
    </MailProvider>
  );
}
