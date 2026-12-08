import { useEffect, useState } from "react";

import Icon from "../components/Icon.jsx";
import { fetchAttachment, previewKind, downloadAttachment } from "../lib/attachments.js";
import { formatSize } from "../lib/format.js";

/**
 * Aperçu d'une pièce jointe dans une surcouche, sans quitter la messagerie.
 *
 * Sont rendus uniquement les formats sûrs (image, PDF, texte brut) ; le contenu
 * arrive par un **flux authentifié** puis devient une URL d'objet locale, jamais
 * une URL d'API injectée telle quelle dans le DOM.
 */
export default function AttachmentPreview({ file, mailboxId, onClose }) {
  const kind = previewKind(file.type);
  const [state, setState] = useState({ status: "loading", url: "", text: "", error: "" });

  useEffect(() => {
    let active = true;
    let objectUrl = "";
    const controller = new AbortController();
    (async () => {
      try {
        const { blob } = await fetchAttachment(file.blob_id, mailboxId, {
          inline: true,
          signal: controller.signal,
        });
        if (!active) return;
        if (kind === "text") {
          const text = await blob.text();
          if (active) setState({ status: "ready", url: "", text, error: "" });
          return;
        }
        objectUrl = URL.createObjectURL(blob);
        setState({ status: "ready", url: objectUrl, text: "", error: "" });
      } catch (failure) {
        if (active) {
          setState({
            status: "error",
            url: "",
            text: "",
            error: failure?.detail || "Aperçu indisponible.",
          });
        }
      }
    })();
    return () => {
      active = false;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file.blob_id, kind, mailboxId]);

  useEffect(() => {
    const onKey = (event) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const onDownload = () => {
    downloadAttachment(file.blob_id, mailboxId, file.name).catch(() => {});
  };

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center bg-ink/60 p-4"
      role="dialog"
      aria-modal="true"
      aria-label={`Aperçu de ${file.name}`}
      onClick={onClose}
    >
      <div
        className="flex max-h-[85vh] w-full max-w-3xl flex-col overflow-hidden rounded-card bg-white shadow-chat"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="flex items-center gap-3 border-b border-line px-4 py-3">
          <Icon.Attach size={16} className="flex-none text-muted" />
          <span className="min-w-0 flex-1 truncate text-sm font-bold text-ink">{file.name}</span>
          <span className="flex-none text-xs text-muted">{formatSize(file.size)}</span>
          <button
            type="button"
            onClick={onDownload}
            title="Télécharger"
            aria-label="Télécharger la pièce jointe"
            className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
          >
            <Icon.Download size={17} />
          </button>
          <button
            type="button"
            onClick={onClose}
            title="Fermer"
            aria-label="Fermer l’aperçu"
            className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
          >
            <Icon.Close size={17} />
          </button>
        </header>

        <div className="scroll-thin min-h-0 flex-1 overflow-auto bg-cream p-4">
          {state.status === "loading" ? (
            <p className="py-10 text-center text-sm text-muted">Chargement de l’aperçu…</p>
          ) : state.status === "error" ? (
            <p className="py-10 text-center text-sm text-muted">{state.error}</p>
          ) : kind === "image" ? (
            <img
              src={state.url}
              alt={file.name}
              className="mx-auto max-h-[70vh] w-auto max-w-full rounded-input"
            />
          ) : kind === "pdf" ? (
            <iframe src={state.url} title={file.name} className="h-[70vh] w-full rounded-input bg-white" />
          ) : (
            <pre className="whitespace-pre-wrap break-words rounded-input bg-white p-4 font-sans text-sm text-ink">
              {state.text || "(fichier vide)"}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}
