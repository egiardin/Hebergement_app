import { useEffect, useState } from "react";

import Icon from "../components/Icon.jsx";
import { SORT_OPTIONS } from "../lib/prefs.js";
import { useMail } from "./MailProvider.jsx";

/**
 * Réglages d'une **adresse** : nom affiché, couleur d'étiquette et signature.
 * Chaque adresse est indépendante — enregistrer ici ne touche aucune autre
 * (`PATCH /mail/accounts/{id}/settings`, persisté côté serveur).
 */
function AddressForm({ account, onSave }) {
  const [name, setName] = useState(account.display_name || "");
  const [color, setColor] = useState(account.color_tag || "#18181b");
  const [signature, setSignature] = useState(account.signature_html || "");
  const [status, setStatus] = useState("idle");
  const [message, setMessage] = useState("");

  // L'adresse a changé (rechargement) : on réactualise le formulaire.
  useEffect(() => {
    setName(account.display_name || "");
    setColor(account.color_tag || "#18181b");
    setSignature(account.signature_html || "");
    setStatus("idle");
    setMessage("");
  }, [account.id, account.display_name, account.color_tag, account.signature_html]);

  const currentName = account.display_name || "";
  const currentColor = (account.color_tag || "").toLowerCase();
  const currentSignature = account.signature_html || "";
  const dirty =
    name !== currentName ||
    color.toLowerCase() !== currentColor ||
    signature !== currentSignature;

  const save = async (event) => {
    event.preventDefault();
    if (!name.trim()) {
      setStatus("error");
      setMessage("Le nom d’affichage est obligatoire.");
      return;
    }
    setStatus("saving");
    setMessage("");
    try {
      await onSave(account.id, {
        display_name: name.trim(),
        color_tag: color,
        signature_html: signature,
      });
      setStatus("saved");
    } catch (failure) {
      setStatus("error");
      setMessage(failure?.detail || "L’enregistrement a échoué.");
    }
  };

  return (
    <form onSubmit={save} className="rounded-card border border-line bg-white p-3">
      <div className="flex items-center gap-2">
        <span
          className="h-3 w-3 flex-none rounded-full"
          style={{ backgroundColor: color }}
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1 truncate text-xs font-bold text-ink">
          {account.address}
        </span>
      </div>

      <label className="mt-3 block text-[11px] font-bold uppercase tracking-wide text-muted">
        Nom affiché
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          className="mt-1 w-full rounded-input border border-border-input bg-surface-warm px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink outline-none focus:border-forest"
        />
      </label>

      <div className="mt-3 flex items-end gap-3">
        <label className="block text-[11px] font-bold uppercase tracking-wide text-muted">
          Couleur
          <input
            type="color"
            value={color}
            onChange={(event) => setColor(event.target.value)}
            aria-label={`Couleur de ${account.address}`}
            className="mt-1 block h-9 w-14 cursor-pointer rounded-input border border-border-input bg-surface-warm"
          />
        </label>
        <span className="pb-1 text-[11px] text-muted">{color}</span>
      </div>

      <label className="mt-3 block text-[11px] font-bold uppercase tracking-wide text-muted">
        Signature (HTML)
        <textarea
          value={signature}
          onChange={(event) => setSignature(event.target.value)}
          rows={3}
          placeholder="<p>Cordialement,</p>"
          className="mt-1 w-full rounded-input border border-border-input bg-surface-warm px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink outline-none focus:border-forest"
        />
      </label>

      <div className="mt-3 flex items-center gap-2">
        <button
          type="submit"
          disabled={!dirty || status === "saving"}
          className="rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
        >
          {status === "saving" ? "Enregistrement…" : "Enregistrer"}
        </button>
        {status === "saved" ? (
          <span className="flex items-center gap-1 text-xs font-bold text-forest-dark">
            <Icon.Check size={13} /> Enregistré
          </span>
        ) : null}
        {status === "error" ? (
          <span className="text-xs font-bold text-status-err">{message}</span>
        ) : null}
      </div>
    </form>
  );
}

/**
 * Fenêtre de réglages (T16) : préférences **personnelles** d'affichage (tri de
 * la liste, stockées localement par utilisateur) et **identités** par adresse
 * (nom, couleur, signature — persistées côté serveur).
 */
export default function PreferencesDialog({ onClose }) {
  const { accounts, prefs, setPref, updateAccount } = useMail();

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-ink/40 p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Réglages"
        className="my-8 w-full max-w-lg rounded-card border border-line bg-cream shadow-card"
      >
        <header className="flex items-center gap-2 border-b border-line bg-white px-5 py-3">
          <Icon.Settings size={17} className="text-muted" />
          <h2 className="min-w-0 flex-1 text-base font-extrabold tracking-[-0.02em] text-ink">
            Réglages
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Fermer les réglages"
            className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
          >
            <Icon.Close size={16} />
          </button>
        </header>

        <div className="scroll-thin max-h-[75vh] overflow-y-auto px-5 py-4">
          <section>
            <h3 className="pierre-eyebrow">Affichage</h3>
            <p className="mt-1 text-xs text-muted">
              Ces préférences sont personnelles&nbsp;: elles suivent ton compte sur ce poste.
            </p>
            <fieldset className="mt-3 flex flex-col gap-1">
              <legend className="sr-only">Tri de la liste des conversations</legend>
              {SORT_OPTIONS.map((option) => (
                <label
                  key={option.value}
                  className="flex cursor-pointer items-center gap-2.5 rounded-input px-2 py-2 text-sm text-ink transition hover:bg-white"
                >
                  <input
                    type="radio"
                    name="sort"
                    value={option.value}
                    checked={prefs.sort === option.value}
                    onChange={() => setPref("sort", option.value)}
                    className="h-4 w-4 accent-[#568B47]"
                  />
                  {option.label}
                </label>
              ))}
            </fieldset>
          </section>

          <section className="mt-6">
            <h3 className="pierre-eyebrow">Adresses</h3>
            <p className="mt-1 text-xs text-muted">
              Nom affiché, couleur et signature de chaque adresse, pris en compte dans toute
              l’application (vue unifiée comprise). Chaque adresse est indépendante.
            </p>
            <div className="mt-3 flex flex-col gap-3">
              {accounts.length ? (
                accounts.map((account) => (
                  <AddressForm key={account.id} account={account} onSave={updateAccount} />
                ))
              ) : (
                <p className="text-xs text-muted">Aucune adresse rattachée à cette organisation.</p>
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
