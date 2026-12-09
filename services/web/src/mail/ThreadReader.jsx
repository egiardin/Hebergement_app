import { useEffect, useMemo, useState } from "react";

import Avatar from "../components/Avatar.jsx";
import Icon from "../components/Icon.jsx";
import { cidToken, downloadAttachment, downloadMessageSource, fetchAttachment, previewKind } from "../lib/attachments.js";
import { displayName, fullDate, formatSize, listDate, recipientsLabel } from "../lib/format.js";
import { collapseQuotes, countRemoteImages, htmlToText, sanitizeHtml } from "../lib/sanitize.js";
import AttachmentPreview from "./AttachmentPreview.jsx";
import SnoozeMenu from "./SnoozeMenu.jsx";
import { useMail } from "./MailProvider.jsx";

const BODY_CLASS =
  "px-4 pb-3 text-sm leading-relaxed text-ink [&_a]:text-forest [&_a]:underline [&_img]:max-w-full [&_img[data-blocked-remote]]:hidden";

/**
 * Pièce jointe d'un message : téléchargement par le flux authentifié (l'API
 * exige l'en-tête `Authorization`, qu'une simple balise `<a download>` ne peut
 * pas porter) et aperçu pour les formats sûrs.
 */
function Attachment({ file, mailboxId, onPreview }) {
  const kind = previewKind(file.type);
  const download = () => downloadAttachment(file.blob_id, mailboxId, file.name).catch(() => {});
  return (
    <div className="flex items-center gap-2 rounded-input border border-line bg-white px-3 py-2 text-xs font-bold text-ink">
      <Icon.Attach size={16} className="flex-none text-muted" />
      <span className="min-w-0 flex-1 truncate" title={file.name}>
        {file.name}
      </span>
      <span className="flex-none text-muted">{formatSize(file.size)}</span>
      {kind ? (
        <button
          type="button"
          onClick={onPreview}
          className="flex-none text-forest transition hover:underline"
        >
          Aperçu
        </button>
      ) : null}
      <button
        type="button"
        onClick={download}
        title="Télécharger"
        aria-label={`Télécharger ${file.name}`}
        className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
      >
        <Icon.Download size={15} />
      </button>
    </div>
  );
}

/** Message déplié : en-têtes détaillés, corps HTML assaini (citations repliées) ou texte. */
function MessageCard({
  message,
  mailboxId,
  showText,
  onToggle,
  onReply,
  onReplyAll,
  onForward,
  onDownloadSource,
  onForwardAsAttachment,
}) {
  const [imagesShown, setImagesShown] = useState(false);
  const [previewFile, setPreviewFile] = useState(null);
  // Images incorporées (`cid:`) du corps, résolues en URL d'objet locales via le
  // flux authentifié. Tant qu'une image n'est pas chargée, elle est masquée par
  // l'assainisseur (pas d'icône brisée).
  const [inlineUrls, setInlineUrls] = useState({});
  const remoteImages = useMemo(
    () => countRemoteImages(message.html_body),
    [message.html_body]
  );
  const body = useMemo(
    () =>
      collapseQuotes(
        sanitizeHtml(message.html_body || "<p></p>", {
          allowRemoteImages: imagesShown,
          inlineImages: inlineUrls,
        })
      ),
    [message.html_body, imagesShown, inlineUrls]
  );
  const text = message.text_body?.trim() || htmlToText(message.html_body);

  useEffect(() => {
    const inline = (message.attachments || []).filter((file) => file.cid && file.blob_id);
    if (!inline.length) {
      setInlineUrls({});
      return undefined;
    }
    let active = true;
    const created = [];
    (async () => {
      const pairs = await Promise.all(
        inline.map(async (file) => {
          try {
            const { blob } = await fetchAttachment(file.blob_id, mailboxId, { inline: true });
            const url = URL.createObjectURL(blob);
            created.push(url);
            return [cidToken(file.cid), url];
          } catch {
            return null;
          }
        })
      );
      if (active) setInlineUrls(Object.fromEntries(pairs.filter(Boolean)));
    })();
    return () => {
      active = false;
      created.forEach((url) => URL.revokeObjectURL(url));
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [message.id, mailboxId]);

  return (
    <article className="overflow-hidden rounded-card border border-line bg-white shadow-card">
      <header className="flex items-start gap-3 border-b border-line px-4 py-3">
        <Avatar person={message.from} color="#103d2c" size="md" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-sm font-extrabold text-ink">{displayName(message.from)}</span>
            <span className="text-xs text-muted">&lt;{message.from.email}&gt;</span>
          </div>
          <p className="truncate text-xs text-muted">
            à {recipientsLabel(message.to)}
            {message.cc?.length ? ` · cc ${recipientsLabel(message.cc)}` : ""}
          </p>
          <time className="text-[11px] text-muted">{fullDate(message.date)}</time>
          {message.expires_at ? (
            <span
              className="ml-2 text-[11px] text-muted"
              title="Suppression automatique (rétention Stalwart)"
            >
              · Expire le {listDate(message.expires_at)}
            </span>
          ) : null}
        </div>
        <button
          type="button"
          onClick={onToggle}
          aria-label="Réduire le message"
          title="Réduire le message"
          className="flex h-7 w-7 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
        >
          <Icon.Chevron size={16} className="rotate-180" />
        </button>
      </header>

      {remoteImages > 0 && !imagesShown ? (
        <div className="mx-4 mt-3 flex flex-wrap items-center gap-2 rounded-input border border-line bg-cream px-3 py-2 text-xs text-muted">
          <Icon.Image size={15} className="flex-none text-muted" />
          <span className="min-w-0 flex-1">
            Les images distantes de ce message sont bloquées pour protéger ta confidentialité.
          </span>
          <button
            type="button"
            onClick={() => setImagesShown(true)}
            className="flex-none font-bold text-forest transition hover:underline"
          >
            Afficher les images
          </button>
        </div>
      ) : null}

      <div className={BODY_CLASS}>
        {showText ? (
          <pre className="whitespace-pre-wrap break-words font-sans text-sm text-ink">
            {text || "(message vide)"}
          </pre>
        ) : (
          <div dangerouslySetInnerHTML={{ __html: body }} />
        )}
      </div>

      {message.attachments?.length ? (
        <div className="flex flex-wrap gap-2 border-t border-line px-4 py-3">
          {message.attachments.map((file) => (
            <Attachment
              key={file.blob_id}
              file={file}
              mailboxId={mailboxId}
              onPreview={() => setPreviewFile(file)}
            />
          ))}
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line px-4 py-2">
        <button
          type="button"
          onClick={onReply}
          className="flex items-center gap-1.5 text-xs font-bold text-muted transition hover:text-forest"
        >
          <Icon.Reply size={15} /> Répondre
        </button>
        <button
          type="button"
          onClick={onReplyAll}
          className="flex items-center gap-1.5 text-xs font-bold text-muted transition hover:text-forest"
        >
          <Icon.Reply size={15} /> Répondre à tous
        </button>
        <button
          type="button"
          onClick={onForward}
          className="flex items-center gap-1.5 text-xs font-bold text-muted transition hover:text-forest"
        >
          <Icon.Send size={15} /> Transférer
        </button>
        <button
          type="button"
          onClick={onForwardAsAttachment}
          className="flex items-center gap-1.5 text-xs font-bold text-muted transition hover:text-forest"
        >
          <Icon.Attach size={15} /> Transférer en pièce jointe
        </button>
        <button
          type="button"
          onClick={onDownloadSource}
          className="flex items-center gap-1.5 text-xs font-bold text-muted transition hover:text-forest"
        >
          <Icon.Download size={15} /> Télécharger l’original
        </button>
      </div>

      {previewFile ? (
        <AttachmentPreview
          file={previewFile}
          mailboxId={mailboxId}
          onClose={() => setPreviewFile(null)}
        />
      ) : null}
    </article>
  );
}

/** Message replié : aperçu compact, cliquable pour déplier. */
function CollapsedMessage({ message, onExpand }) {
  const preview = (message.text_body || htmlToText(message.html_body) || "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 140);
  return (
    <button
      type="button"
      onClick={onExpand}
      className="flex items-center gap-3 rounded-card border border-line bg-white px-4 py-3 text-left transition hover:border-forest"
    >
      <Avatar person={message.from} color="#103d2c" size="sm" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-bold text-ink">{displayName(message.from)}</span>
        <span className="block truncate text-xs text-muted">{preview || "(message vide)"}</span>
      </span>
      <time className="flex-none text-xs text-muted">{listDate(message.date)}</time>
      <Icon.Chevron size={16} className="flex-none text-muted" />
    </button>
  );
}

/** Volet de lecture : messages du plus ancien au plus récent, dernier ouvert. */
export default function ThreadReader({ className = "flex" }) {
  const {
    activeThread,
    loadingThread,
    activeMailboxId,
    openReply,
    openForward,
    openForwardAsAttachment,
    closeThread,
    runAction,
    threads,
  } = useMail();
  const [expanded, setExpanded] = useState([]);
  const [showText, setShowText] = useState(false);
  const [snoozeOpen, setSnoozeOpen] = useState(false);

  const messages = activeThread?.messages || [];
  const lastId = messages.length ? messages[messages.length - 1].id : null;

  // À l'ouverture d'une conversation : dernier message déplié, les autres repliés.
  useEffect(() => {
    setExpanded(lastId ? [lastId] : []);
    setShowText(false);
  }, [activeThread?.thread_id, lastId]);

  const toggle = (id) =>
    setExpanded((current) =>
      current.includes(id) ? current.filter((value) => value !== id) : [...current, id]
    );

  const mailboxId =
    activeMailboxId === "all" ? Number((activeThread?.thread_id || "").split(":")[0]) : activeMailboxId;

  // Le détail du fil ne porte ni l'étoile, ni la mise en attente, ni le silence (T15),
  // ni l'importance (T20) : on les lit sur la ligne correspondante de la liste.
  const row = threads.items.find((item) => item.thread_id === activeThread?.thread_id);
  const starred = Boolean(row?.is_starred);
  const snoozed = Boolean(row?.snoozed_until);
  const muted = Boolean(row?.is_muted);
  const important = Boolean(row?.is_important);

  /**
   * Actions du fil : mêmes commandes métier que la barre d'actions et les menus.
   * `until` porte l'échéance d'une mise en attente (instant à fuseau explicite).
   */
  const command = (action, until = null) => {
    if (!activeThread) return;
    runAction(action, { threads: [activeThread.thread_id], until });
  };

  return (
    <section className={`min-w-0 flex-1 flex-col bg-cream ${className}`}>
      {loadingThread && !activeThread ? (
        <div className="flex flex-1 items-center justify-center text-sm text-muted">
          Ouverture de la conversation…
        </div>
      ) : !activeThread ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-2 text-center text-muted">
          <Icon.Inbox size={40} className="text-line" />
          <p className="text-sm">Sélectionne une conversation pour la lire.</p>
        </div>
      ) : (
        <>
          <header className="flex items-center gap-2 border-b border-line bg-white px-3 py-3 sm:px-4">
            <button
              type="button"
              onClick={closeThread}
              aria-label="Fermer la conversation"
              className="flex h-9 w-9 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
            >
              <Icon.Back size={18} />
            </button>
            <h2 className="min-w-0 flex-1 truncate text-base font-extrabold tracking-[-0.02em] text-ink">
              {activeThread.subject || "(sans objet)"}
            </h2>
            <div className="hidden flex-none items-center gap-0.5 sm:flex">
              <button
                type="button"
                onClick={() => command(starred ? "unstar" : "star")}
                aria-label={starred ? "Retirer l’étoile" : "Ajouter une étoile"}
                title={starred ? "Retirer l’étoile" : "Ajouter une étoile"}
                className={`flex h-9 w-9 flex-none items-center justify-center rounded-full transition hover:bg-cream ${
                  starred ? "text-[#f2b705]" : "text-muted hover:text-ink"
                }`}
              >
                <Icon.Star size={17} filled={starred} />
              </button>
              <button
                type="button"
                onClick={() => command(important ? "unimportant" : "important")}
                aria-label={important ? "Ne plus marquer comme important" : "Marquer comme important"}
                title={important ? "Ne plus marquer comme important" : "Marquer comme important"}
                className={`flex h-9 w-9 flex-none items-center justify-center rounded-full transition hover:bg-cream ${
                  important ? "text-[#e0a500]" : "text-muted hover:text-ink"
                }`}
              >
                <Icon.Flag size={17} filled={important} />
              </button>
              <button
                type="button"
                onClick={() => command("archive")}
                aria-label="Archiver la conversation"
                title="Archiver"
                className="flex h-9 w-9 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
              >
                <Icon.Archive size={17} />
              </button>
              <button
                type="button"
                onClick={() => command("trash")}
                aria-label="Mettre à la corbeille"
                title="Mettre à la corbeille"
                className="flex h-9 w-9 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
              >
                <Icon.Trash size={17} />
              </button>
              <button
                type="button"
                onClick={() => command("spam")}
                aria-label="Marquer comme indésirable"
                title="Marquer comme indésirable"
                className="flex h-9 w-9 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
              >
                <Icon.Alert size={17} />
              </button>
              <div className="relative">
                <button
                  type="button"
                  onClick={() => setSnoozeOpen((value) => !value)}
                  aria-label="Mettre en attente"
                  title={snoozed ? "Modifier la mise en attente" : "Mettre en attente"}
                  aria-haspopup="menu"
                  aria-expanded={snoozeOpen}
                  className={`flex h-9 w-9 flex-none items-center justify-center rounded-full transition hover:bg-cream hover:text-ink ${
                    snoozed ? "text-forest" : "text-muted"
                  }`}
                >
                  <Icon.Snooze size={17} />
                </button>
                {snoozeOpen ? (
                  <SnoozeMenu
                    onPick={(until) => {
                      setSnoozeOpen(false);
                      command("snooze", until);
                    }}
                    onClose={() => setSnoozeOpen(false)}
                    className="right-0 top-11"
                  />
                ) : null}
              </div>
              <button
                type="button"
                onClick={() => command(muted ? "unmute" : "mute")}
                aria-label={muted ? "Ne plus ignorer" : "Ignorer"}
                title={muted ? "Ne plus ignorer" : "Ignorer"}
                className={`flex h-9 w-9 flex-none items-center justify-center rounded-full transition hover:bg-cream hover:text-ink ${
                  muted ? "text-forest" : "text-muted"
                }`}
              >
                <Icon.BellOff size={17} />
              </button>
            </div>
            <button
              type="button"
              onClick={() => setShowText((value) => !value)}
              aria-label={showText ? "Afficher en HTML" : "Afficher en texte brut"}
              title={showText ? "Afficher en HTML" : "Afficher en texte brut"}
              className={`flex h-9 w-9 flex-none items-center justify-center rounded-full transition hover:bg-cream hover:text-ink ${
                showText ? "text-forest" : "text-muted"
              }`}
            >
              <Icon.Text size={17} />
            </button>
            <button
              type="button"
              onClick={() => window.print()}
              aria-label="Imprimer la conversation"
              title="Imprimer"
              className="flex h-9 w-9 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
            >
              <Icon.Print size={17} />
            </button>
            <button
              type="button"
              onClick={() => command("unread")}
              className="hidden flex-none rounded-full border border-border-input bg-white px-3 py-2 text-xs font-bold text-muted transition hover:border-forest hover:text-forest sm:block"
            >
              Marquer non lu
            </button>
            {snoozed ? (
              <button
                type="button"
                onClick={() => command("unsnooze")}
                title="Sortir le fil de la mise en attente et le ramener en réception"
                className="hidden flex-none items-center gap-1.5 rounded-full border border-forest bg-white px-3 py-2 text-xs font-bold text-forest transition hover:bg-soft sm:flex"
              >
                <Icon.Snooze size={15} /> Réactiver
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => openReply()}
              className="flex flex-none items-center gap-2 rounded-full border border-border-input bg-white px-3 py-2 text-xs font-bold text-ink transition hover:border-forest hover:text-forest"
            >
              <Icon.Reply size={16} /> Répondre
            </button>
            <button
              type="button"
              onClick={() => openReply(null, true)}
              className="hidden flex-none rounded-full border border-border-input bg-white px-3 py-2 text-xs font-bold text-muted transition hover:border-forest hover:text-forest sm:block"
            >
              Répondre à tous
            </button>
            <button
              type="button"
              onClick={() => openForward()}
              className="hidden flex-none rounded-full border border-border-input bg-white px-3 py-2 text-xs font-bold text-muted transition hover:border-forest hover:text-forest sm:block"
            >
              Transférer
            </button>
          </header>

          <div className="scroll-thin print-area flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4 sm:p-5">
            {messages.map((message) =>
              expanded.includes(message.id) ? (
                <MessageCard
                  key={message.id}
                  message={message}
                  mailboxId={mailboxId}
                  showText={showText}
                  onToggle={() => toggle(message.id)}
                  onReply={() => openReply(message)}
                  onReplyAll={() => openReply(message, true)}
                  onForward={() => openForward(message)}
                  onForwardAsAttachment={() => openForwardAsAttachment(message)}
                  onDownloadSource={() =>
                    downloadMessageSource(message.id, mailboxId).catch(() => {})
                  }
                />
              ) : (
                <CollapsedMessage
                  key={message.id}
                  message={message}
                  onExpand={() => toggle(message.id)}
                />
              )
            )}
          </div>
        </>
      )}
    </section>
  );
}
