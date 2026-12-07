import { useMemo } from "react";

import Avatar from "../components/Avatar.jsx";
import Icon from "../components/Icon.jsx";
import { displayName, fullDate, formatSize, recipientsLabel } from "../lib/format.js";
import { sanitizeHtml } from "../lib/sanitize.js";
import { useMail } from "./MailProvider.jsx";

function Attachment({ file, mailboxId }) {
  const href = `/api/mail/attachments/${encodeURIComponent(file.blob_id)}?mailbox_id=${mailboxId}`;
  return (
    <a
      href={href}
      className="flex items-center gap-2 rounded-input border border-line bg-white px-3 py-2 text-xs font-bold text-ink transition hover:border-forest hover:text-forest"
      download={file.name}
    >
      <Icon.Attach size={16} />
      <span className="truncate">{file.name}</span>
      <span className="text-muted">{formatSize(file.size)}</span>
    </a>
  );
}

function MessageCard({ message, mailboxId }) {
  const body = useMemo(
    () => sanitizeHtml(message.html_body || "<p></p>"),
    [message.html_body]
  );
  return (
    <article className="rounded-card border border-line bg-white p-5 shadow-card">
      <header className="flex items-start gap-3">
        <Avatar person={message.from} color="#103d2c" size="md" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-sm font-extrabold text-ink">
              {displayName(message.from)}
            </span>
            <span className="text-xs text-muted">&lt;{message.from.email}&gt;</span>
          </div>
          <p className="truncate text-xs text-muted">
            à {recipientsLabel(message.to)}
            {message.cc?.length ? ` · cc ${recipientsLabel(message.cc)}` : ""}
          </p>
        </div>
        <time className="flex-none text-xs text-muted">{fullDate(message.date)}</time>
      </header>

      <div
        className="prose-mail mt-4 text-sm leading-relaxed text-ink [&_a]:text-forest [&_a]:underline [&_blockquote]:border-l-2 [&_blockquote]:border-line [&_blockquote]:pl-4 [&_blockquote]:text-muted [&_img]:max-w-full"
        dangerouslySetInnerHTML={{ __html: body }}
      />

      {message.attachments?.length ? (
        <div className="mt-4 flex flex-wrap gap-2 border-t border-line pt-4">
          {message.attachments.map((file) => (
            <Attachment key={file.blob_id} file={file} mailboxId={mailboxId} />
          ))}
        </div>
      ) : null}
    </article>
  );
}

/** Volet de lecture d'une conversation (du plus ancien au plus récent). */
export default function ThreadReader() {
  const { activeThread, loadingThread, activeMailboxId, openCompose, closeThread, patchMessage } =
    useMail();

  if (loadingThread && !activeThread) {
    return (
      <section className="flex flex-1 items-center justify-center text-sm text-muted">
        Ouverture de la conversation…
      </section>
    );
  }

  if (!activeThread) {
    return (
      <section className="flex flex-1 flex-col items-center justify-center gap-2 text-center text-muted">
        <Icon.Inbox size={40} className="text-line" />
        <p className="text-sm">Sélectionne une conversation pour la lire.</p>
      </section>
    );
  }

  const mailboxId =
    activeMailboxId === "all" ? Number(activeThread.thread_id.split(":")[0]) : activeMailboxId;
  const first = activeThread.messages[0];

  const reply = () => {
    openCompose({
      mailboxId,
      to: first?.from?.email || "",
      subject: /^re:/i.test(activeThread.subject)
        ? activeThread.subject
        : `Re: ${activeThread.subject}`,
      inReplyTo: first?.id || null,
    });
  };

  const markUnread = async () => {
    const last = activeThread.messages[activeThread.messages.length - 1];
    await patchMessage(last.id, { is_unread: true }).catch(() => {});
    closeThread();
  };

  return (
    <section className="flex min-w-0 flex-1 flex-col bg-cream">
      <header className="flex items-center gap-3 border-b border-line bg-white px-4 py-3">
        <button
          type="button"
          onClick={closeThread}
          aria-label="Fermer la conversation"
          className="flex h-9 w-9 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
        >
          <Icon.Back size={18} />
        </button>
        <h2 className="min-w-0 flex-1 truncate text-base font-extrabold tracking-[-0.02em] text-ink">
          {activeThread.subject || "(sans objet)"}
        </h2>
        <button
          type="button"
          onClick={markUnread}
          className="rounded-full border border-border-input bg-white px-3 py-2 text-xs font-bold text-muted transition hover:border-forest hover:text-forest"
        >
          Marquer non lu
        </button>
        <button
          type="button"
          onClick={reply}
          className="flex items-center gap-2 rounded-full border border-border-input bg-white px-3 py-2 text-xs font-bold text-ink transition hover:border-forest hover:text-forest"
        >
          <Icon.Reply size={16} /> Répondre
        </button>
      </header>

      <div className="scroll-thin flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-5">
        {activeThread.messages.map((message) => (
          <MessageCard key={message.id} message={message} mailboxId={mailboxId} />
        ))}
      </div>
    </section>
  );
}
