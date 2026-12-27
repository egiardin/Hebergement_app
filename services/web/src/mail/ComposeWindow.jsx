import { useEffect, useMemo, useRef, useState } from "react";

import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import { api } from "../lib/api.js";
import { previewKind } from "../lib/attachments.js";
import { useFocusScope } from "../lib/focus.js";
import { formatSize, fullDate } from "../lib/format.js";
import { htmlToText } from "../lib/sanitize.js";
import { parseRecipients, textToHtml } from "../lib/compose.js";
import { enteredRecipients, recipientSuggestions } from "../lib/recipients.js";
import { templateBodyHtml } from "../lib/templates.js";
import AttachmentPreview from "./AttachmentPreview.jsx";
import { signaturePhotoPath, signaturePhotoPreviewUrl, useMail } from "./MailProvider.jsx";

/**
 * Retire du corps **canonique** l'URL d'objet de l'aperçu de la photo de
 * signature — jamais persistée, elle mourrait à la fermeture. L'image retrouve
 * le chemin API stable (remplacé par la référence `cid:` à l'envoi). Sans
 * marqueur, le corps est renvoyé tel quel.
 */
function stripSignaturePreview(html, mailboxId) {
  if (!html || !html.includes("data-signature-photo")) return html;
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll("img[data-signature-photo]").forEach((image) => {
    if ((image.getAttribute("src") || "").startsWith("blob:")) {
      image.setAttribute("src", signaturePhotoPreviewUrl(mailboxId));
    }
  });
  return doc.body.innerHTML;
}

const AUTOSAVE_MS = 10000;

/** Échappe une valeur destinée à un attribut HTML (`alt` d'une image incorporée). */
function escapeAttr(value) {
  return String(value || "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** Un fichier déposé est une image incorporable si son type MIME l'annonce. */
function isImageFile(file) {
  return (file?.type || "").startsWith("image/");
}

/** `YYYY-MM-DDTHH:mm` (heure locale) d'un `Date`, pour un champ `datetime-local`. */
function localInputValue(date) {
  const pad = (value) => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** Créneau de repli : dans une heure, arrondi à la minute. */
function defaultScheduleValue() {
  const slot = new Date(Date.now() + 60 * 60 * 1000);
  slot.setSeconds(0, 0);
  return localInputValue(slot);
}

/** Ce soir à l'heure dite (demain si l'heure est déjà passée). */
function tonight(hour = 18) {
  const now = new Date();
  const date = new Date(now);
  date.setHours(hour, 0, 0, 0);
  if (date <= now) date.setDate(date.getDate() + 1);
  return date;
}

/** Demain à l'heure dite. */
function tomorrow(hour = 8) {
  const date = new Date();
  date.setDate(date.getDate() + 1);
  date.setHours(hour, 0, 0, 0);
  return date;
}

/** Lundi suivant à l'heure dite. */
function nextMonday(hour = 8) {
  const now = new Date();
  const date = new Date(now);
  date.setDate(now.getDate() + (((1 - now.getDay() + 7) % 7) || 7));
  date.setHours(hour, 0, 0, 0);
  return date;
}

/**
 * Choix d'une date d'envoi différé. La saisie locale est convertie en instant à
 * fuseau explicite (`toISOString` → UTC `…Z`) : le contrat refuse une heure
 * « flottante ».
 */
function SchedulePanel({ compose, onClose }) {
  const { updateCompose } = useMail();
  const [value, setValue] = useState(defaultScheduleValue);

  const apply = (date) => {
    updateCompose(compose.id, { sendAt: date.toISOString() });
    onClose();
  };
  const submit = () => {
    const date = new Date(value);
    if (!Number.isNaN(date.getTime())) apply(date);
  };
  const presets = [
    { label: "Ce soir 18 h", at: tonight() },
    { label: "Demain 8 h", at: tomorrow() },
    { label: "Lundi 8 h", at: nextMonday() },
  ];

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-input border border-[#dadce0] bg-white px-3 py-2">
      <label className="flex items-center gap-2 text-[11px] font-bold text-muted">
        Date et heure
        <input
          type="datetime-local"
          value={value}
          min={localInputValue(new Date())}
          onChange={(event) => setValue(event.target.value)}
          className="rounded-input border border-border-input bg-white px-2 py-1 text-xs text-ink outline-none focus:border-forest"
        />
      </label>
      <button
        type="button"
        onClick={submit}
        disabled={!value}
        className="rounded-full bg-forest px-3 py-1 text-xs font-bold text-white transition hover:opacity-90 disabled:opacity-50"
      >
        Programmer
      </button>
      {presets.map((preset) => (
        <button
          key={preset.label}
          type="button"
          onClick={() => apply(preset.at)}
          className="rounded-full border border-border-input px-3 py-1 text-[11px] font-bold text-ink transition hover:border-forest hover:text-forest"
        >
          {preset.label}
        </button>
      ))}
      <button
        type="button"
        onClick={onClose}
        className="text-xs font-bold text-muted hover:text-ink"
      >
        Fermer
      </button>
      <p className="w-full text-[10px] text-muted">
        L’heure saisie est celle de ton fuseau : elle part avec son décalage, jamais
        comme une heure flottante.
      </p>
    </div>
  );
}

/** Ligne de champ « façon Gmail » : libellé gris, valeur, soulignement fin. */
function Field({ label, value, onChange, placeholder, type = "text" }) {
  return (
    <label
      data-compose-field
      className="flex items-center gap-3 border-b border-[#dadce0] px-5 py-2.5"
    >
      <span className="w-[42px] flex-none text-sm text-[#5f6368]">{label}</span>
      <input
        type={type}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        className="min-w-0 flex-1 bg-transparent text-sm text-[#202124] outline-none placeholder:text-[#9aa0a6]"
      />
    </label>
  );
}

/**
 * Champ de destinataires avec suggestions **bornées** : adresses de
 * l'organisation et correspondants récents. Choisir une suggestion remplace le
 * fragment en cours de frappe et laisse une virgule pour enchaîner — la saisie
 * libre reste toujours possible.
 */
function RecipientField({ label, value, onChange, placeholder, suggestions, primary = false, trailing = null }) {
  const [open, setOpen] = useState(false);
  const tokens = String(value || "").split(/[,;]/);
  const typing = (tokens[tokens.length - 1] || "").trim().toLowerCase();
  const entered = new Set(enteredRecipients(value).map((email) => email.toLowerCase()));
  const available = suggestions.filter((item) => !entered.has(item.email.toLowerCase()));
  const visible = typing
    ? available.filter(
        (item) =>
          item.email.toLowerCase().includes(typing) || item.name.toLowerCase().includes(typing)
      )
    : available;

  const commit = (email) => {
    const kept = tokens.slice(0, -1).map((token) => token.trim()).filter(Boolean);
    onChange(`${[...kept, email].join(", ")}, `);
    setOpen(true);
  };

  return (
    <div data-compose-field className="relative border-b border-[#dadce0]">
      <label className="flex items-center gap-3 px-5 py-2.5">
        <span className="w-[42px] flex-none text-sm text-[#5f6368]">{label}</span>
        <input
          value={value}
          data-compose-primary={primary ? "" : undefined}
          onChange={(event) => {
            onChange(event.target.value);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onKeyDown={(event) => {
            if (event.key === "Escape") setOpen(false);
          }}
          placeholder={placeholder}
          className="min-w-0 flex-1 bg-transparent text-sm text-[#202124] outline-none placeholder:text-[#9aa0a6]"
        />
        {trailing}
      </label>
      {open && visible.length ? (
        <ul className="absolute left-[68px] right-2 top-full z-20 max-h-56 overflow-y-auto rounded-input border border-[#dadce0] bg-white py-1 shadow-card">
          {visible.map((item) => (
            <li key={item.email}>
              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => commit(item.email)}
                className="flex w-full items-center gap-2 px-3 py-1.5 text-left transition hover:bg-[#f2f6fc]"
              >
                <span className="min-w-0 flex-1 truncate text-xs">
                  <span className="font-bold text-ink">{item.name || item.email}</span>
                  {item.name ? <span className="ml-1 text-muted">{item.email}</span> : null}
                </span>
                <span className="flex-none text-[10px] uppercase tracking-wide text-muted">
                  {item.kind === "org" ? "organisation" : "récent"}
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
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
      className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-[#444746] transition hover:bg-black/[.06] hover:text-[#202124]"
    >
      {icon}
    </button>
  );
}

/** Fenêtre de rédaction flottante : expéditeur, mise en forme, texte/HTML, pièces jointes. */
export default function ComposeWindow({ compose }) {
  const {
    accounts,
    threads,
    templates,
    updateCompose,
    closeCompose,
    saveCompose,
    sendCompose,
    addAttachments,
    cancelAttachment,
    retryAttachment,
    removeAttachment,
    prepareSignaturePhoto,
    sendWithoutSignaturePhoto,
  } = useMail();
  const editorRef = useRef(null);
  const textRef = useRef(null);
  // Dernier corps **canonique** (HTML), tenu à jour à chaque frappe sans jamais
  // réécrire le DOM : le curseur ne bouge donc pas. Il sert au nettoyage de
  // démontage, où les `ref` DOM peuvent déjà être détachés.
  const bodyRef = useRef(compose.htmlBody);
  const fileRef = useRef(null);
  const imageRef = useRef(null);
  const paneRef = useRef(null);
  const templateMenuRef = useRef(null);
  // Profondeur des survols : `dragenter`/`dragleave` se déclenchent sur chaque
  // enfant, seul un compteur évite de faire clignoter la surbrillance.
  const dragDepth = useRef(0);
  const [dragging, setDragging] = useState(false);
  const [preview, setPreview] = useState(null);
  const [scheduleOpen, setScheduleOpen] = useState(false);
  const [templateOpen, setTemplateOpen] = useState(false);

  // Fenêtre de rédaction (T19) : à l'ouverture, le focus entre par le champ
  // « À » ; Échap y est **laissé passer** (il ne doit pas fermer la rédaction).
  // Pas de piège à tabulation : sur grand écran la fenêtre flotte au-dessus de
  // la boîte et reste non modale — le focus doit pouvoir en sortir.
  useFocusScope(!compose.minimized, paneRef, () => {}, {
    escape: false,
    initial: "[data-compose-primary]",
  });
  useFocusScope(templateOpen, templateMenuRef, () => setTemplateOpen(false), { arrows: true });

  // Suggestions de destinataires (T17) **bornées au périmètre autorisé** :
  // adresses de l'organisation et correspondants récents. On écarte seulement
  // l'adresse d'expédition courante.
  const suggestions = useMemo(
    () =>
      recipientSuggestions({
        accounts,
        threads,
        own: accounts.filter((box) => box.id === compose.mailboxId).map((box) => box.address),
      }),
    [accounts, threads, compose.mailboxId]
  );

  // Éditeur non contrôlé : on n'écrit dans le DOM qu'au montage (ou au changement
  // de mode) pour préserver le curseur.
  useEffect(() => {
    if (compose.textMode) return;
    if (editorRef.current && editorRef.current.innerHTML !== compose.htmlBody) {
      editorRef.current.innerHTML = compose.htmlBody;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compose.id, compose.textMode]);

  // Aperçu **authentifié** de la photo de signature : l'image du corps est
  // chargée par la **session** (`api.downloadBlob`) puis posée en URL d'objet sur
  // l'image de l'éditeur. Un `src` nu vers l'API déclencherait un GET sans
  // `Authorization` (401, constaté dans Chromium). L'URL d'objet est **libérée**
  // au démontage — donc à la fermeture **ou** au changement de boîte — et une
  // réponse tardive n'est jamais appliquée après coup.
  useEffect(() => {
    if (!/data-signature-photo/.test(compose.htmlBody || "")) return undefined;
    const editor = editorRef.current;
    let active = true;
    let objectUrl = null;
    const apply = (url) => {
      if (!editor) return;
      editor.querySelectorAll("img[data-signature-photo]").forEach((image) => {
        if (url) image.setAttribute("src", url);
        else image.removeAttribute("src");
      });
    };
    apply(null);
    api
      .downloadBlob(signaturePhotoPath(compose.mailboxId))
      .then(({ blob }) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        apply(objectUrl);
      })
      .catch(() => {
        if (active) apply(null);
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compose.id, compose.mailboxId, compose.textMode]);

  /** Corps courant, dans son format canonique HTML ; mémorisé pour le démontage. */
  const readBody = () => {
    const html = compose.textMode
      ? textToHtml(textRef.current?.value ?? "")
      : stripSignaturePreview(editorRef.current?.innerHTML ?? "", compose.mailboxId);
    bodyRef.current = html;
    return html;
  };

  // Synchronise le corps avec la composition **avant le démontage** : changer de
  // boîte range la fenêtre hors de vue sans passer par « Fermer », le texte saisi
  // serait sinon perdu. On lit `bodyRef` (à jour à chaque frappe) et non le DOM,
  // car les `ref` peuvent déjà être détachés au moment du nettoyage ; aucune
  // écriture n'a lieu pendant la frappe, le curseur reste donc stable.
  useEffect(() => {
    return () => {
      const html = bodyRef.current;
      if (html && html !== compose.htmlBody) updateCompose(compose.id, { htmlBody: html });
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Autosauvegarde périodique tant que la fenêtre n'est pas en cours d'envoi.
  useEffect(() => {
    if (compose.status === "sending" || compose.status === "uncertain") return undefined;
    const timer = setInterval(() => {
      const html = readBody();
      if (!html.trim()) return;
      updateCompose(compose.id, { htmlBody: html });
      saveCompose(compose.id);
    }, AUTOSAVE_MS);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compose.id, compose.status, compose.textMode, saveCompose, updateCompose]);

  // Photo de signature : dès qu'une composition attend sa préparation, on la
  // lance **une seule fois** (le fournisseur absorbe les appels concurrents).
  useEffect(() => {
    const photo = compose.signaturePhoto;
    if (photo?.status === "preparing" && !photo.cid) prepareSignaturePhoto(compose.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compose.id, compose.signaturePhoto?.status, compose.signaturePhoto?.cid]);

  const onSend = async () => {
    updateCompose(compose.id, { htmlBody: readBody() });
    await sendCompose(compose.id);
  };

  const onSave = async () => {
    updateCompose(compose.id, { htmlBody: readBody() });
    await saveCompose(compose.id);
  };

  /** Insère une image incorporée au curseur, dans l'éditeur enrichi. */
  const insertInlineImage = (cid, name) => {
    const editor = editorRef.current;
    if (!editor) return;
    editor.focus();
    document.execCommand(
      "insertHTML",
      false,
      `<img src="cid:${escapeAttr(cid)}" alt="${escapeAttr(name)}">`
    );
    updateCompose(compose.id, { htmlBody: readBody() });
  };

  /**
   * Joint une ou plusieurs pièces à la composition et lance leur dépôt.
   * `inline` n'est retenu qu'en éditeur enrichi : une image incorporée est
   * insérée dans le corps dès que le dépôt renvoie son `cid`.
   */
  const attachFiles = (files, { inline = false } = {}) => {
    const list = Array.from(files || []).filter(Boolean);
    if (!list.length) return;
    const asInline = inline && !compose.textMode;
    const promises = addAttachments(compose.id, list, { inline: asInline });
    if (asInline) {
      promises.forEach((promise, index) => {
        promise?.then((result) => {
          if (result?.cid) insertInlineImage(result.cid, list[index].name);
        });
      });
    }
  };

  const onPickFiles = (event) => {
    attachFiles(event.target.files);
    event.target.value = "";
  };

  const onDragEnter = (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) return;
    event.preventDefault();
    dragDepth.current += 1;
    setDragging(true);
  };

  const onDragOver = (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) return;
    event.preventDefault();
  };

  const onDragLeave = () => {
    dragDepth.current = Math.max(0, dragDepth.current - 1);
    if (dragDepth.current === 0) setDragging(false);
  };

  /** Dépôt : les images vont dans le corps, le reste part en pièces jointes. */
  const onDrop = (event) => {
    event.preventDefault();
    dragDepth.current = 0;
    setDragging(false);
    const files = Array.from(event.dataTransfer?.files || []);
    if (!files.length) return;
    const images = files.filter(isImageFile);
    const others = files.filter((file) => !isImageFile(file));
    if (images.length) attachFiles(images, { inline: true });
    if (others.length) attachFiles(others);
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

  /**
   * Insère un **modèle de réponse** dans la composition : l'objet est repris
   * s'il est renseigné, le corps est posé au curseur. Le contenu inséré reste un
   * simple texte, éditable comme n'importe quelle saisie.
   */
  const applyTemplate = (template) => {
    setTemplateOpen(false);
    if (template.subject) updateCompose(compose.id, { subject: template.subject });
    if (compose.textMode) {
      const area = textRef.current;
      const current = area?.value ?? htmlToText(compose.htmlBody);
      const start = area?.selectionStart ?? current.length;
      const end = area?.selectionEnd ?? current.length;
      const inserted = template.body || "";
      const next = `${current.slice(0, start)}${inserted}${current.slice(end)}`;
      if (area) {
        area.value = next;
        area.selectionStart = area.selectionEnd = start + inserted.length;
        // Le menu se referme : le focus lui revient après l'insertion, on le
        // repose donc sur le corps une fois le hook de focus passé.
        requestAnimationFrame(() => area.focus());
      }
      updateCompose(compose.id, { htmlBody: textToHtml(next) });
      return;
    }
    const editor = editorRef.current;
    if (editor) {
      editor.focus();
      document.execCommand("insertHTML", false, templateBodyHtml(template));
      requestAnimationFrame(() => editor.focus());
    }
    updateCompose(compose.id, { htmlBody: readBody() });
  };

  if (compose.minimized) {
    return (
      <div className="compose-window pointer-events-auto w-[320px] overflow-hidden rounded-t-xl border border-[#dadce0] bg-[#f2f6fc] shadow-[0_8px_28px_rgba(0,0,0,.24)]">
        <button
          type="button"
          onClick={() => updateCompose(compose.id, { minimized: false })}
          className="flex w-full items-center gap-3 px-4 py-3 text-left text-[#202124] transition hover:bg-black/[.06]"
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
      ref={paneRef}
      onDragEnter={onDragEnter}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
      className={`compose-window pointer-events-auto relative flex flex-col overflow-hidden bg-white shadow-[0_8px_28px_rgba(0,0,0,.24)] max-lg:fixed max-lg:inset-0 max-lg:z-50 max-lg:rounded-none max-lg:border-0 lg:rounded-t-xl lg:border lg:border-[#dadce0] ${
        compose.maximized
          ? "lg:h-[88vh] lg:w-[92vw] lg:max-w-[1180px]"
          : "lg:h-[76vh] lg:w-[680px] lg:max-w-[92vw]"
      }`}
    >
      {dragging ? (
        <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center bg-white/75 p-6 text-center text-sm font-bold text-forest ring-2 ring-inset ring-forest">
          Dépose ici — les images seront insérées dans le message, les autres fichiers joints.
        </div>
      ) : null}
      <header className="flex items-center gap-1 bg-[#f2f6fc] px-4 py-2.5 text-[#202124]">
        <span className="min-w-0 flex-1 truncate text-sm font-medium">
          {compose.subject || "Nouveau message"}
        </span>
        <button
          type="button"
          aria-label={compose.maximized ? "Réduire" : "Agrandir"}
          onClick={() => updateCompose(compose.id, { maximized: !compose.maximized })}
          className="flex h-7 w-7 items-center justify-center rounded-full text-[#444746] transition hover:bg-black/[.08]"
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
          className="flex h-7 w-7 items-center justify-center rounded-full text-[#444746] transition hover:bg-black/[.08]"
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
          className="flex h-7 w-7 items-center justify-center rounded-full text-[#444746] transition hover:bg-black/[.08]"
        >
          <Icon.Close size={15} />
        </button>
      </header>

      <div className="flex min-h-0 flex-1 flex-col">
        <RecipientField
          label="À"
          value={compose.to}
          onChange={(value) => updateCompose(compose.id, { to: value })}
          placeholder="destinataire@exemple.fr, autre@exemple.fr"
          suggestions={suggestions}
          primary
          trailing={
            !compose.showCc ? (
              <button
                type="button"
                onClick={() => updateCompose(compose.id, { showCc: true })}
                className="flex-none rounded-full px-2 py-1 text-xs font-medium text-[#444746] transition hover:bg-black/[.06]"
              >
                Cc Cci
              </button>
            ) : null
          }
        />
        {compose.showCc ? (
          <>
            <RecipientField
              label="Cc"
              value={compose.cc}
              onChange={(value) => updateCompose(compose.id, { cc: value })}
              placeholder="copie@exemple.fr"
              suggestions={suggestions}
            />
            <RecipientField
              label="Cci"
              value={compose.bcc}
              onChange={(value) => updateCompose(compose.id, { bcc: value })}
              placeholder="copie cachée@exemple.fr"
              suggestions={suggestions}
            />
          </>
        ) : null}
        <Field
          label="Objet"
          value={compose.subject}
          onChange={(value) => updateCompose(compose.id, { subject: value })}
          placeholder="Objet du message"
        />

        {compose.textMode ? (
          <textarea
            key="text"
            ref={textRef}
            defaultValue={htmlToText(compose.htmlBody)}
            onInput={readBody}
            aria-label="Corps du message en texte simple"
            className="scroll-thin min-h-0 flex-1 resize-none px-5 py-4 font-sans text-sm leading-relaxed text-ink outline-none"
          />
        ) : (
          <div
            key="html"
            ref={editorRef}
            contentEditable
            suppressContentEditableWarning
            onInput={readBody}
            role="textbox"
            aria-multiline="true"
            aria-label="Corps du message"
            className="scroll-thin min-h-0 flex-1 overflow-y-auto px-5 py-4 text-sm leading-relaxed text-ink outline-none [&_a]:text-forest [&_a]:underline [&_blockquote]:border-l-2 [&_blockquote]:border-line [&_blockquote]:pl-3 [&_blockquote]:text-muted [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5"
          />
        )}

        {/* Pièces jointes sous le corps et le message cité, juste au-dessus de la
            barre de mise en forme : la liste reste visible pendant que le corps
            défile (ordinateur et mobile), pour le nouveau message comme pour les
            deux transferts. */}
        {compose.attachments?.length ? (
          <div className="scroll-thin flex max-h-28 flex-none flex-wrap gap-2 overflow-y-auto border-t border-[#dadce0] bg-white px-5 py-2">
            {compose.attachments.map((file) => {
              const uploading = file.status === "uploading";
              const preparing = file.status === "preparing";
              const failed = file.status === "error" || file.status === "canceled";
              const ready = !file.status || file.status === "done";
              const kind = ready ? previewKind(file.type) : null;
              const percent = Math.round((file.progress || 0) * 100);
              return (
                <span
                  key={file.key}
                  className="flex max-w-[240px] flex-col gap-1 rounded-input border border-line bg-cream px-3 py-1.5"
                >
                  <span className="flex items-center gap-2 text-[11px] font-bold text-ink">
                    <Icon.Attach size={13} className="flex-none" />
                    <span className="truncate" title={file.name}>
                      {file.name}
                    </span>
                    {file.size ? (
                      <span className="flex-none text-muted">{formatSize(file.size)}</span>
                    ) : null}
                    {file.inline && ready ? (
                      <span className="flex-none text-forest">incorporée</span>
                    ) : null}
                    {uploading ? <span className="flex-none text-muted">{percent} %</span> : null}
                    {preparing ? (
                      <span className="flex-none text-muted">Récupération…</span>
                    ) : null}
                    {kind ? (
                      <button
                        type="button"
                        onClick={() => setPreview(file)}
                        className="flex-none text-forest hover:underline"
                      >
                        Aperçu
                      </button>
                    ) : null}
                    {uploading ? (
                      <button
                        type="button"
                        onClick={() => cancelAttachment(compose.id, file.key)}
                        className="flex-none text-muted hover:text-ink"
                      >
                        Annuler
                      </button>
                    ) : null}
                    {failed ? (
                      <button
                        type="button"
                        onClick={() => retryAttachment(compose.id, file.key)}
                        className="flex-none text-forest hover:underline"
                      >
                        Réessayer
                      </button>
                    ) : null}
                    <button
                      type="button"
                      onClick={() => removeAttachment(compose.id, file.key)}
                      aria-label={`Retirer ${file.name}`}
                      title="Retirer"
                      className="flex h-4 w-4 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-ink"
                    >
                      <Icon.Close size={11} />
                    </button>
                  </span>
                  {uploading ? (
                    <span className="block h-1 w-full overflow-hidden rounded-full bg-line">
                      <span
                        className="block h-1 rounded-full bg-forest transition-[width]"
                        style={{ width: `${percent}%` }}
                      />
                    </span>
                  ) : null}
                  {failed ? <span className="text-[10px] text-[#b45309]">{file.error}</span> : null}
                </span>
              );
            })}
          </div>
        ) : null}
      </div>

      <footer className="flex flex-col gap-2 border-t border-[#dadce0] px-3 pb-3 pt-2">
        {scheduleOpen ? (
          <SchedulePanel compose={compose} onClose={() => setScheduleOpen(false)} />
        ) : null}

        <div
          role="toolbar"
          aria-label="Mise en forme"
          className="flex flex-wrap items-center gap-0.5 rounded-full bg-[#f2f6fc] px-2 py-1"
        >
          {!compose.textMode ? (
            <>
              <ToolButton icon={<Icon.Bold size={16} />} label="Gras" onClick={() => format("bold")} />
              <ToolButton
                icon={<Icon.Italic size={16} />}
                label="Italique"
                onClick={() => format("italic")}
              />
              <ToolButton
                icon={<Icon.Underline size={16} />}
                label="Souligné"
                onClick={() => format("underline")}
              />
              <span className="mx-1 h-5 w-px flex-none bg-[#c4c7c5]" aria-hidden="true" />
              <ToolButton icon={<Icon.Link size={16} />} label="Insérer un lien" onClick={insertLink} />
              <ToolButton
                icon={<Icon.Bullets size={16} />}
                label="Liste à puces"
                onClick={() => format("insertUnorderedList")}
              />
              <ToolButton
                icon={<Icon.Numbered size={16} />}
                label="Liste numérotée"
                onClick={() => format("insertOrderedList")}
              />
              <span className="mx-1 h-5 w-px flex-none bg-[#c4c7c5]" aria-hidden="true" />
              <ToolButton icon={<Icon.Undo size={16} />} label="Annuler" onClick={() => format("undo")} />
              <ToolButton icon={<Icon.Redo size={16} />} label="Rétablir" onClick={() => format("redo")} />
            </>
          ) : null}
          <button
            type="button"
            onClick={toggleTextMode}
            aria-pressed={compose.textMode}
            title={compose.textMode ? "Revenir au format enrichi" : "Écrire en texte simple"}
            className={`ml-auto flex-none rounded-full px-3 py-1 text-xs font-medium transition hover:bg-black/[.06] ${
              compose.textMode ? "text-forest" : "text-[#444746]"
            }`}
          >
            Texte simple
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={onSend} disabled={sending}>
            <Icon.Send size={16} />
            {sending ? "Envoi…" : compose.sendAt ? "Programmer" : "Envoyer"}
          </Button>
          {compose.sendAt ? (
            <span className="flex items-center gap-2 text-xs font-bold text-forest-dark">
              <Icon.Clock size={14} />
              Envoi programmé {fullDate(compose.sendAt)}
              <button
                type="button"
                onClick={() => updateCompose(compose.id, { sendAt: null })}
                className="font-bold text-muted hover:text-ink"
              >
                Envoyer maintenant
              </button>
            </span>
          ) : (
            <>
              <label className="flex items-center gap-1.5 text-xs font-bold text-muted">
                <Icon.Clock size={14} />
                Annuler après
                <select
                  value={compose.undoDelay ?? 5}
                  onChange={(event) =>
                    updateCompose(compose.id, { undoDelay: Number(event.target.value) })
                  }
                  className="rounded-input border border-border-input bg-white px-1.5 py-1 text-xs text-ink outline-none focus:border-forest"
                >
                  {[5, 10, 20, 30].map((seconds) => (
                    <option key={seconds} value={seconds}>
                      {seconds} s
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                onClick={() => setScheduleOpen((value) => !value)}
                aria-expanded={scheduleOpen}
                className="text-xs font-bold text-muted hover:text-forest"
              >
                Programmer l’envoi
              </button>
            </>
          )}
          <button
            type="button"
            onClick={onSave}
            className="text-xs font-bold text-muted hover:text-forest"
          >
            Enregistrer le brouillon
          </button>

          <span className="ml-auto flex items-center gap-0.5">
            <input ref={fileRef} type="file" multiple hidden onChange={onPickFiles} />
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              title="Joindre un fichier"
              aria-label="Joindre un fichier"
              className="flex h-9 w-9 items-center justify-center rounded-full text-[#444746] transition hover:bg-black/[.06]"
            >
              <Icon.Attach size={18} />
            </button>
            <input
              ref={imageRef}
              type="file"
              accept="image/*"
              multiple
              hidden
              onChange={(event) => {
                attachFiles(event.target.files, { inline: true });
                event.target.value = "";
              }}
            />
            {!compose.textMode ? (
              <button
                type="button"
                onClick={() => imageRef.current?.click()}
                title="Insérer une image"
                aria-label="Insérer une image"
                className="flex h-9 w-9 items-center justify-center rounded-full text-[#444746] transition hover:bg-black/[.06]"
              >
                <Icon.Image size={18} />
              </button>
            ) : null}
            <div className="relative">
              <button
                type="button"
                onClick={() => setTemplateOpen((value) => !value)}
                disabled={!templates.length}
                aria-expanded={templateOpen}
                title={
                  templates.length
                    ? "Insérer un modèle de réponse"
                    : "Aucun modèle — ajoutes-en dans les Réglages"
                }
                aria-label="Insérer un modèle de réponse"
                className="flex h-9 w-9 items-center justify-center rounded-full text-[#444746] transition hover:bg-black/[.06] disabled:opacity-40"
              >
                <Icon.Draft size={18} />
              </button>
              {templateOpen && templates.length ? (
                <>
                  <button
                    type="button"
                    tabIndex={-1}
                    aria-hidden="true"
                    onClick={() => setTemplateOpen(false)}
                    className="fixed inset-0 z-10 cursor-default"
                  />
                  <ul
                    ref={templateMenuRef}
                    role="menu"
                    aria-label="Insérer un modèle de réponse"
                    className="absolute bottom-full right-0 z-20 mb-2 w-64 rounded-input border border-[#dadce0] bg-white py-1 shadow-card"
                  >
                    {templates.map((template) => (
                      <li key={template.id}>
                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => applyTemplate(template)}
                          className="block w-full px-3 py-1.5 text-left transition hover:bg-[#f2f6fc]"
                        >
                          <span className="block truncate text-xs font-bold text-ink">
                            {template.name || "Modèle sans nom"}
                          </span>
                          {template.subject ? (
                            <span className="block truncate text-[10px] text-muted">
                              {template.subject}
                            </span>
                          ) : null}
                        </button>
                      </li>
                    ))}
                  </ul>
                </>
              ) : null}
            </div>
          </span>
        </div>

        <span
          role="status"
          aria-live="polite"
          className="flex flex-wrap items-center gap-2 text-[11px] text-muted"
        >
          {compose.status === "saving" ? <span>Enregistrement…</span> : null}
          {compose.status === "saved" ? <span>Enregistré</span> : null}
          {compose.status === "pending" ? (
            <span>En attente réseau — sera enregistré à la reconnexion</span>
          ) : null}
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
          {compose.status === "uncertain" ? <span>{compose.error}</span> : null}
          {compose.status === "uncertain" ? (
            <button
              type="button"
              onClick={onSend}
              className="font-bold text-forest hover:underline"
            >
              Revérifier l’envoi
            </button>
          ) : null}
          {compose.signaturePhoto?.status === "preparing" ? (
            <span className="flex items-center gap-1">
              <Icon.Clock size={12} /> Préparation de la photo de signature…
            </span>
          ) : null}
          {compose.signaturePhoto?.status === "error" ? (
            <span className="flex flex-wrap items-center gap-2">
              <span className="text-[#b45309]">
                {compose.signaturePhoto.error || "La photo de signature n’a pas pu être préparée."}
              </span>
              <button
                type="button"
                onClick={() => prepareSignaturePhoto(compose.id)}
                className="font-bold text-forest hover:underline"
              >
                Réessayer
              </button>
              <button
                type="button"
                onClick={() => sendWithoutSignaturePhoto(compose.id)}
                className="font-bold text-forest hover:underline"
              >
                Envoyer sans photo
              </button>
            </span>
          ) : null}
        </span>
      </footer>

      {preview ? (
        <AttachmentPreview
          file={preview}
          mailboxId={compose.mailboxId}
          onClose={() => setPreview(null)}
        />
      ) : null}
    </div>
  );
}
