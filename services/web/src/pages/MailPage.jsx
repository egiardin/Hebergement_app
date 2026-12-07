import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import { MailProvider, useMail } from "../mail/MailProvider.jsx";
import AccountSwitcher from "../mail/AccountSwitcher.jsx";
import FolderList from "../mail/FolderList.jsx";
import ThreadList from "../mail/ThreadList.jsx";
import ThreadReader from "../mail/ThreadReader.jsx";
import ComposeWindow from "../mail/ComposeWindow.jsx";

function ComposeDock() {
  const { composes } = useMail();
  if (!composes.length) return null;
  return (
    <div className="pointer-events-none fixed bottom-0 right-5 z-30 flex items-end gap-3">
      {composes.map((compose) => (
        <ComposeWindow key={compose.id} compose={compose} />
      ))}
    </div>
  );
}

function MailRail() {
  const { openCompose } = useMail();
  return (
    <div className="flex w-[244px] flex-none flex-col border-r border-line bg-cream">
      <div className="border-b border-line p-3">
        <Button className="w-full" onClick={() => openCompose()}>
          <Icon.Compose size={17} /> Nouveau message
        </Button>
      </div>
      <div className="p-3">
        <AccountSwitcher />
      </div>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-3 pb-4">
        <FolderList />
      </div>
    </div>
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

function MailWorkspace() {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-center gap-3 border-b border-border-nav px-5 py-4">
        <span className="pierre-eyebrow">Webmail</span>
        <h1 className="text-lg font-extrabold tracking-[-0.03em] text-ink">Messagerie</h1>
      </header>
      <ErrorBanner />
      <div className="flex min-h-0 flex-1">
        <MailRail />
        <ThreadList />
        <ThreadReader />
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
