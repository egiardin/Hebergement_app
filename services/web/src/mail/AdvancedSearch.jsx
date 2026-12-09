import { useState } from "react";

import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import { buildSearchQuery } from "../lib/mailSearch.js";
import { useMail } from "./MailProvider.jsx";

const IN_OPTIONS = [
  { value: "", label: "Partout" },
  { value: "inbox", label: "Réception" },
  { value: "sent", label: "Envoyés" },
  { value: "drafts", label: "Brouillons" },
  { value: "archive", label: "Archives" },
  { value: "junk", label: "Indésirables" },
  { value: "trash", label: "Corbeille" },
];

const IS_OPTIONS = [
  { value: "unread", label: "Non lu" },
  { value: "read", label: "Lu" },
  { value: "starred", label: "Suivi d’une étoile" },
  { value: "important", label: "Important" },
  { value: "muted", label: "Ignoré" },
  { value: "snoozed", label: "En attente" },
];

const EMPTY = {
  text: "",
  from: "",
  to: "",
  cc: "",
  subject: "",
  label: "",
  in: "",
  is: [],
  has_attachment: false,
  after: "",
  before: "",
  larger: "",
  smaller: "",
  older_than: "",
  newer_than: "",
};

function Field({ label, children }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-[11px] font-bold text-muted">{label}</span>
      {children}
    </label>
  );
}

const inputClass =
  "w-full rounded-input border border-border-input bg-white px-2.5 py-1.5 text-[13px] text-ink outline-none focus:border-forest";

/**
 * Recherche avancée : mêmes critères que la saisie libre, reconstruits en requête
 * texte (`buildSearchQuery`) puis confiés au parseur unique du serveur.
 */
export default function AdvancedSearch({ onClose }) {
  const { labels, setQuery } = useMail();
  const [fields, setFields] = useState(EMPTY);

  const set = (key, value) => setFields((current) => ({ ...current, [key]: value }));
  const toggleIs = (value) =>
    setFields((current) => ({
      ...current,
      is: current.is.includes(value)
        ? current.is.filter((item) => item !== value)
        : [...current.is, value],
    }));

  const submit = () => {
    const query = buildSearchQuery(fields);
    setQuery(query);
    onClose();
  };

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
      className="border-b border-line bg-surface-warm px-4 py-3"
    >
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="Mots-clés">
          <input
            value={fields.text}
            onChange={(event) => set("text", event.target.value)}
            placeholder="Texte libre ou « expression »"
            className={inputClass}
          />
        </Field>
        <Field label="De">
          <input
            value={fields.from}
            onChange={(event) => set("from", event.target.value)}
            placeholder="expéditeur"
            className={inputClass}
          />
        </Field>
        <Field label="À">
          <input
            value={fields.to}
            onChange={(event) => set("to", event.target.value)}
            placeholder="destinataire"
            className={inputClass}
          />
        </Field>
        <Field label="Copie (Cc)">
          <input
            value={fields.cc}
            onChange={(event) => set("cc", event.target.value)}
            className={inputClass}
          />
        </Field>
        <Field label="Objet">
          <input
            value={fields.subject}
            onChange={(event) => set("subject", event.target.value)}
            className={inputClass}
          />
        </Field>
        <Field label="Libellé">
          <select
            value={fields.label}
            onChange={(event) => set("label", event.target.value)}
            className={inputClass}
          >
            <option value="">Tous</option>
            {labels.map((label) => (
              <option key={label.id} value={label.name}>
                {label.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Emplacement">
          <select
            value={fields.in}
            onChange={(event) => set("in", event.target.value)}
            className={inputClass}
          >
            {IN_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Après le">
          <input
            type="date"
            value={fields.after}
            onChange={(event) => set("after", event.target.value)}
            className={inputClass}
          />
        </Field>
        <Field label="Avant le">
          <input
            type="date"
            value={fields.before}
            onChange={(event) => set("before", event.target.value)}
            className={inputClass}
          />
        </Field>
        <Field label="Plus grand que">
          <input
            value={fields.larger}
            onChange={(event) => set("larger", event.target.value)}
            placeholder="ex. 5M (K, M, G)"
            className={inputClass}
          />
        </Field>
        <Field label="Plus petit que">
          <input
            value={fields.smaller}
            onChange={(event) => set("smaller", event.target.value)}
            placeholder="ex. 500K"
            className={inputClass}
          />
        </Field>
        <Field label="Plus vieux que">
          <input
            value={fields.older_than}
            onChange={(event) => set("older_than", event.target.value)}
            placeholder="ex. 1y (d, m, y)"
            className={inputClass}
          />
        </Field>
        <Field label="Plus récent que">
          <input
            value={fields.newer_than}
            onChange={(event) => set("newer_than", event.target.value)}
            placeholder="ex. 7d"
            className={inputClass}
          />
        </Field>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-4">
        {IS_OPTIONS.map((option) => (
          <label key={option.value} className="flex items-center gap-2 text-[13px] font-bold text-ink">
            <input
              type="checkbox"
              checked={fields.is.includes(option.value)}
              onChange={() => toggleIs(option.value)}
              className="h-4 w-4 rounded border-line accent-[#568B47]"
            />
            {option.label}
          </label>
        ))}
        <label className="flex items-center gap-2 text-[13px] font-bold text-ink">
          <input
            type="checkbox"
            checked={fields.has_attachment}
            onChange={(event) => set("has_attachment", event.target.checked)}
            className="h-4 w-4 rounded border-line accent-[#568B47]"
          />
          Avec pièce jointe
        </label>
      </div>

      <div className="mt-3 flex items-center gap-2">
        <Button type="submit">
          <Icon.Search size={16} /> Rechercher
        </Button>
        <button
          type="button"
          onClick={() => setFields(EMPTY)}
          className="rounded-full border border-border-input px-4 py-2 text-xs font-bold text-ink transition hover:border-forest hover:text-forest"
        >
          Réinitialiser
        </button>
        <button
          type="button"
          onClick={onClose}
          className="ml-auto flex items-center gap-1.5 text-xs font-bold text-muted transition hover:text-ink"
        >
          <Icon.Close size={15} /> Fermer
        </button>
      </div>
    </form>
  );
}
