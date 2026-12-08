import { useEffect, useRef } from "react";

import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import { formatSize } from "../lib/format.js";
import { htmlToText } from "../lib/sanitize.js";
import { textToHtml } from "../lib/compose.js";
import { useMail } from "./MailProvider.jsx";

const AUTOSAVE_MS = 10000;

function Field({ label, value, onChange, placeholder, type = "text" }) {
  return (
    <label className="flex items-center gap-2 border-b border-line px-4 py-2">
      <span className="w-8 flex-none text-xs font-bold text-muted">{label}</span>
      <input
        type={type}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted"
      />
    </label>
  );
}

/** Bouton de la barre de mise en forme : n'arrache pas la sélection de l'éditeur. */
function ToolButton({ icon, label, onClick }) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      onMouseDown={(event) => event.preventDefault()}
      onClick={onClick}
      className="flex h-7 w-7 flex-none items-center justify-center rounded text-muted transition hover:bg-cream hover:text-ink"
    >
      {icon}
    </button>
  );
}

/** Fenêtre de rédaction flottante : expéditeur, mise en forme, texte/HTML, pièces jointes. */
export default function ComposeWindow({ compose }) {
  const {
    accounts,
    updateCompose,
    closeCompose,
    saveCompose,
    sendCompose,
    uploadAttachment,
  } = useMail();
  const editorRef = useRef(null);
  const textRef = useRef(null);
  const fileRef = useRef(null);

  // Éditeur non contrôlé : on n'écrit dans le DOM qu'au montage (ou au changement
  // de mode) pour préserver le curseur.
  useEffect(() => {
    if (compose.textMode) return;
    if (editorRef.current && editorRef.current.innerHTML !== compose.htmlBody) {
      editorRef.current.innerHTML = compose.htmlBody;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compose.id, compose.textMode]);

  /** Corps courant, dans son format canonique HTML. */
  const readBody = () =>
    compose.textMode
      ? textToHtml(textRef.current?.value ?? "")
      : editorRef.current?.innerHTML ?? "";

  // Autosauvegarde périodique tant que la fenêtre n'est pas en cours d'envoi.
  useEffect(() => {
    if (compose.status === "sending") return undefined;
    const timer = setInterval(() => {
      const html = readBody();
      if (!html.trim()) return;
      updateCompose(compose.id, { htmlBody: html });
      saveCompose(compose.id);
    }, AUTOSAVE_MS);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compose.id, compose.status, compose.textMode, saveCompose, updateCompose]);

  const onSend = async () => {
    updateCompose(compose.id, { htmlBody: readBody() });
    await sendCompose(compose.id);
  };

  const onSave = async () => {
    updateCompose(compose.id, { htmlBody: readBody() });
    await saveCompose(compose.id);
  };

  const onAttach = (event) => {
    const file = event.target.files?.[0];
    if (file) uploadAttachment(compose.id, file);
    event.target.value = "";
  };

  /** Applique une commande de mise en forme (`execCommand`) puis fige le corps. */
  const format = (command, value = null) => {
    editorRef.current?.focus();
    document.execCommand(command, false, value);
    updateCompose(compose.id, { htmlBody: readBody() });
  };

  const insertLink = () => {
    const url = window.prompt("Adresse du lien (https://…)", "https://");
    if (url) format("createLink", url);
  };

  /** Bascule HTML ↔ texte simple en conservant le contenu dans son format canonique. */
  const toggleTextMode = () => {
    updateCompose(compose.id, { htmlBody: readBody(), textMode: !compose.textMode });
  };

  if (compose.minimized) {
    return (
      <div className="pointer-events-auto w-[320px] overflow-hidden rounded-t-card border border-line bg-ink shadow-chat">
        <button
          type="button"
          onClick={() => updateCompose(compose.id, { minimized: false })}
          className="flex w-full items-center gap-3 px-4 py-3 text-left text-white"
        >
          <Icon.Compose size={16} />
          <span className="min-w-0 flex-1 truncate text-sm font-bold">
            {compose.subject || "Nouveau message"}
          </span>
          <Icon.Chevron size={16} className="rotate-180" />
        </button>
      </div>
    );
  }

  const sending = compose.status === "sending";
  const senderKnown = accounts.some((box) => box.id === compose.mailboxId);
  const canChangeSender = compose.mode === "new";

  return (
    <div
      className={`pointer-events-auto flex flex-col overflow-hidden bg-white shadow-chat max-lg:fixed max-lg:inset-0 max-lg:z-50 max-lg:rounded-none max-lg:border-0 lg:rounded-t-card lg:border lg:border-line ${
        compose.maximized ? "lg:h-[70vh] lg:w-[560px]" : "lg:h-[460px] lg:w-[460px]"
      }`}
    >
      <header className="flex items-center gap-2 bg-ink px-4 py-3 text-white">
        <span className="min-w-0 flex-1 truncate text-sm font-bold">
          {compose.subject || "Nouveau message"}
        </span>
        <button
          type="button"
          aria-label={compose.maximized ? "Réduire" : "Agrandir"}
          onClick={() => updateCompose(compose.id, { maximized: !compose.maximized })}
          className="flex h-6 w-6 items-center justify-center rounded transition hover:bg-white/15"
        >
          {compose.maximized ? <Icon.Minimize size={15} /> : <Icon.Maximize size={15} />}
        </button>
        <button
          type="button"
          aria-label="Réduire la fenêtre"
          onClick={() => {
            updateCompose(compose.id, { htmlBody: readBody() });
            saveCompose(compose.id);
            updateCompose(compose.id, { minimized: true });
          }}
          className="flex h-6 w-6 items-center justify-center rounded transition hover:bg-white/15"
        >
          <Icon.Chevron size={15} className="rotate-180" />
        </button>
        <button
          type="button"
          aria-label="Fermer"
          onClick={() => {
            updateCompose(compose.id, { htmlBody: readBody() });
            closeCompose(compose.id);
          }}
          className="flex h-6 w-6 items-center justify-center rounded transition hover:bg-white/15"
        >
          <Icon.Close size={15} />
        </button>
      </header>

      <div className="flex min-h-0 flex-1 flex-col">
        <label className="flex items-center gap-2 border-b border-line px-4 py-2">
          <span className="w-8 flex-none text-xs font-bold text-muted">De</span>
          <select
            value={senderKnown ? compose.mailboxId : ""}
            disabled={!canChangeSender}
            onChange={(event) =>
              updateCompose(compose.id, { mailboxId: Number(event.target.value) })
            }
            title={canChangeSender ? "Adresse d’expédition" : "Expéditeur imposé par la conversation"}
            className="min-w-0 flex-1 truncate bg-transparent text-sm outline-none disabled:text-muted"
          >
            {!senderKnown ? <option value="">Adresse d’expédition indisponible</option> : null}
            {accounts.map((box) => (
              <option key={box.id} value={box.id}>
                {box.display_name ? `${box.display_name} <${box.address}>` : box.address}
              </option>
            ))}
          </select>
        </label>
        <Field
          label="À"
          value={compose.to}
          onChange={(value) => updateCompose(compose.id, { to: value })}
          placeholder="destinataire@exemple.fr, autre@exemple.fr"
        />
        {compose.showCc ? (
          <>
            <Field
              label="Cc"
              value={compose.cc}
              onChange={(value) => updateCompose(compose.id, { cc: value })}
            />
            <Field
              label="Cci"
              value={compose.bcc}
              onChange={(value) => updateCompose(compose.id, { bcc: value })}
            />
          </>
        ) : null}
        <Field
          label="Objet"
          value={compose.subject}
          onChange={(value) => updateCompose(compose.id, { subject: value })}
          placeholder="Objet du message"
        />

        <div className="flex items-center gap-3 px-4 py-1.5">
          {!compose.showCc ? (
            <button
              type="button"
              onClick={() => updateCompose(compose.id, { showCc: true })}
              className="text-xs font-bold text-muted hover:text-forest"
            >
              Cc / Cci
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="flex items-center gap-1.5 text-xs font-bold text-muted hover:text-forest"
          >
            <Icon.Attach size={15} /> Joindre
          </button>
          <input ref={fileRef} type="file" hidden onChange={onAttach} />
        </div>

        <div
          role="toolbar"
          aria-label="Mise en forme"
          className="flex flex-wrap items-center gap-0.5 border-y border-line px-2 py-1"
        >
          {!compose.textMode ? (
            <>
              <ToolButton icon={<Icon.Bold size={15} />} label="Gras" onClick={() => format("bold")} />
              <ToolButton
                icon={<Icon.Italic size={15} />}
                label="Italique"
                onClick={() => format("italic")}
              />
              <ToolButton
                icon={<Icon.Underline size={15} />}
                label="Souligné"
                onClick={() => format("underline")}
              />
              <span className="mx-1 h-5 w-px flex-none bg-line" aria-hidden="true" />
              <ToolButton icon={<Icon.Link size={15} />} label="Insérer un lien" onClick={insertLink} />
              <ToolButton
                icon={<Icon.Bullets size={15} />}
                label="Liste à puces"
                onClick={() => format("insertUnorderedList")}
              />
              <ToolButton
                icon={<Icon.Numbered size={15} />}
                label="Liste numérotée"
                onClick={() => format("insertOrderedList")}
              />
              <span className="mx-1 h-5 w-px flex-none bg-line" aria-hidden="true" />
              <ToolButton icon={<Icon.Undo size={15} />} label="Annuler" onClick={() => format("undo")} />
              <ToolButton icon={<Icon.Redo size={15} />} label="Rétablir" onClick={() => format("redo")} />
            </>
          ) : null}
          <button
            type="button"
            onClick={toggleTextMode}
            aria-pressed={compose.textMode}
            title={compose.textMode ? "Revenir au format enrichi" : "Écrire en texte simple"}
            className={`ml-auto flex-none rounded px-2 py-1 text-xs font-bold transition hover:bg-cream ${
              compose.textMode ? "text-forest" : "text-muted hover:text-ink"
            }`}
          >
            Texte simple
          </button>
        </div>

        {compose.attachments?.length ? (
          <div className="flex flex-wrap gap-2 px-4 pb-2 pt-2">
            {compose.attachments.map((file, index) => (
              <span
                key={file.blob_id || file.blobId || index}
                className="flex items-center gap-2 rounded-full border border-line bg-cream px-3 py-1 text-[11px] font-bold text-ink"
              >
                <Icon.Attach size={13} /> {file.name}
                {file.size ? <span className="text-muted">{formatSize(file.size)}</span> : null}
              </span>
            ))}
          </div>
        ) : null}

        {compose.textMode ? (
          <textarea
            key="text"
            ref={textRef}
            defaultValue={htmlToText(compose.htmlBody)}
            aria-label="Corps du message en texte simple"
            className="scroll-thin min-h-0 flex-1 resize-none px-4 py-3 font-sans text-sm leading-relaxed text-ink outline-none"
          />
        ) : (
          <div
            key="html"
            ref={editorRef}
            contentEditable
            suppressContentEditableWarning
            role="textbox"
            aria-multiline="true"
            aria-label="Corps du message"
            className="scroll-thin min-h-0 flex-1 overflow-y-auto px-4 py-3 text-sm leading-relaxed text-ink outline-none [&_a]:text-forest [&_a]:underline [&_blockquote]:border-l-2 [&_blockquote]:border-line [&_blockquote]:pl-3 [&_blockquote]:text-muted [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5"
          />
        )}
      </div>

      <footer className="flex items-center gap-3 border-t border-line px-4 py-3">
        <Button onClick={onSend} disabled={sending}>
          <Icon.Send size={16} />
          {sending ? "Envoi…" : "Envoyer"}
        </Button>
        <button
          type="button"
          onClick={onSave}
          className="text-xs font-bold text-muted hover:text-forest"
        >
          Enregistrer le brouillon
        </button>

        <span className="ml-auto flex items-center gap-2 text-[11px] text-muted">
          {compose.status === "saving" ? <span>Enregistrement…</span> : null}
          {compose.status === "saved" ? <span>Enregistré</span> : null}
          {compose.status === "conflict" ? <span>{compose.error}</span> : null}
          {compose.status === "conflict" ? (
            <button
              type="button"
              onClick={onSave}
              className="font-bold text-forest hover:underline"
            >
              Reprendre
            </button>
          ) : null}
          {compose.status === "error" ? <span>{compose.error}</span> : null}
        </span>
      </footer>
    </div>
  );
}
