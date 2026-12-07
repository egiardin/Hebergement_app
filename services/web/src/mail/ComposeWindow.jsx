import { useEffect, useRef } from "react";

import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import { formatSize } from "../lib/format.js";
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

/** Fenêtre de rédaction flottante (bas-droite), avec autosauvegarde et pièces jointes. */
export default function ComposeWindow({ compose }) {
  const { updateCompose, closeCompose, saveCompose, sendCompose, uploadAttachment } = useMail();
  const editorRef = useRef(null);
  const fileRef = useRef(null);

  // Éditeur non contrôlé : on n'écrit dans le DOM qu'au montage pour préserver le curseur.
  useEffect(() => {
    if (editorRef.current && editorRef.current.innerHTML !== compose.htmlBody) {
      editorRef.current.innerHTML = compose.htmlBody;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compose.id]);

  const readBody = () => editorRef.current?.innerHTML ?? "";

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
  }, [compose.id, compose.status, saveCompose, updateCompose]);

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
          onClick={() => updateCompose(compose.id, { minimized: true })}
          className="flex h-6 w-6 items-center justify-center rounded transition hover:bg-white/15"
        >
          <Icon.Chevron size={15} className="rotate-180" />
        </button>
        <button
          type="button"
          aria-label="Fermer"
          onClick={() => closeCompose(compose.id)}
          className="flex h-6 w-6 items-center justify-center rounded transition hover:bg-white/15"
        >
          <Icon.Close size={15} />
        </button>
      </header>

      <div className="flex min-h-0 flex-1 flex-col">
        <Field
          label="À"
          value={compose.to}
          onChange={(value) => updateCompose(compose.id, { to: value })}
          placeholder="destinataire@exemple.fr"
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

        {compose.attachments?.length ? (
          <div className="flex flex-wrap gap-2 px-4 pb-2">
            {compose.attachments.map((file) => (
              <span
                key={file.blob_id}
                className="flex items-center gap-2 rounded-full border border-line bg-cream px-3 py-1 text-[11px] font-bold text-ink"
              >
                <Icon.Attach size={13} /> {file.name}
                <span className="text-muted">{formatSize(file.size)}</span>
              </span>
            ))}
          </div>
        ) : null}

        <div
          ref={editorRef}
          contentEditable
          suppressContentEditableWarning
          role="textbox"
          aria-multiline="true"
          className="scroll-thin min-h-0 flex-1 overflow-y-auto px-4 py-3 text-sm leading-relaxed text-ink outline-none [&_a]:text-forest [&_a]:underline [&_blockquote]:border-l-2 [&_blockquote]:border-line [&_blockquote]:pl-3 [&_blockquote]:text-muted"
        />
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

        <span className="ml-auto text-[11px] text-muted">
          {compose.status === "saving" ? "Enregistrement…" : ""}
          {compose.status === "error" ? compose.error : ""}
        </span>
      </footer>
    </div>
  );
}
