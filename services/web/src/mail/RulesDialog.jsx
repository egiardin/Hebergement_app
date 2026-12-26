import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import Icon from "../components/Icon.jsx";
import { api } from "../lib/api.js";
import { useFocusScope } from "../lib/focus.js";
import { folderLabel } from "./FolderList.jsx";
import {
  ACTION_TYPES,
  BLOCK_SCOPES,
  CONDITION_FIELDS,
  CONDITION_OPS,
  actionMeta,
  actionText,
  blockFromServer,
  blocksPayload,
  emptyAction,
  emptyCondition,
  fromServer,
  newBlock,
  newRule,
  rulesPayload,
  usesOperator,
} from "../lib/filters.js";
import { useMail } from "./MailProvider.jsx";

const FIELD_CLASS =
  "rounded-input border border-border-input bg-surface-warm px-2 py-1.5 text-xs text-ink outline-none focus:border-forest";
// Vues virtuelles : ce ne sont pas des boîtes JMAP, elles ne peuvent pas être
// cibles d'un classement.
const VIRTUAL_ROLES = new Set(["starred", "all-mail", "scheduled"]);

function ConditionRow({ condition, onPatch, onRemove, canRemove }) {
  const numeric = !usesOperator(condition.field);
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <select
        value={condition.field}
        onChange={(event) => onPatch({ field: event.target.value, op: "contains" })}
        className={FIELD_CLASS}
        aria-label="Champ du critère"
      >
        {CONDITION_FIELDS.map((field) => (
          <option key={field.value} value={field.value}>
            {field.label}
          </option>
        ))}
      </select>
      {usesOperator(condition.field) ? (
        <select
          value={condition.op}
          onChange={(event) => onPatch({ op: event.target.value })}
          className={FIELD_CLASS}
          aria-label="Opérateur du critère"
        >
          {CONDITION_OPS.map((op) => (
            <option key={op.value} value={op.value}>
              {op.label}
            </option>
          ))}
        </select>
      ) : (
        <span className="text-xs text-muted">octets</span>
      )}
      <input
        type={numeric ? "number" : "text"}
        min={numeric ? 1 : undefined}
        value={condition.value}
        onChange={(event) => onPatch({ value: event.target.value })}
        placeholder={numeric ? "1048576" : "valeur"}
        className={`${FIELD_CLASS} min-w-0 flex-1`}
      />
      <button
        type="button"
        onClick={onRemove}
        disabled={!canRemove}
        aria-label="Retirer ce critère"
        className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-status-err disabled:opacity-30"
      >
        <Icon.Close size={13} />
      </button>
    </div>
  );
}

function ActionRow({ action, folders, onPatch, onRemove, canRemove }) {
  const meta = actionMeta(action.type);
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <select
        value={action.type}
        onChange={(event) => onPatch({ type: event.target.value, value: "" })}
        className={FIELD_CLASS}
        aria-label="Type d’action"
      >
        {ACTION_TYPES.map((item) => (
          <option key={item.value} value={item.value}>
            {item.label}
          </option>
        ))}
      </select>
      {meta.target === "folder" ? (
        <select
          value={action.value}
          onChange={(event) => onPatch({ value: event.target.value })}
          className={`${FIELD_CLASS} min-w-0 flex-1`}
          aria-label="Dossier cible"
        >
          <option value="">Choisir un dossier…</option>
          {folders.map((folder) => (
            <option key={folder.id} value={folder.id}>
              {folderLabel(folder)}
            </option>
          ))}
        </select>
      ) : meta.target === "email" ? (
        <input
          type="email"
          value={action.value}
          onChange={(event) => onPatch({ value: event.target.value })}
          placeholder="adresse@exemple.fr"
          className={`${FIELD_CLASS} min-w-0 flex-1`}
          aria-label="Adresse de transfert"
        />
      ) : (
        <span className="min-w-0 flex-1 text-xs text-muted">{meta.label}</span>
      )}
      <button
        type="button"
        onClick={onRemove}
        disabled={!canRemove}
        aria-label="Retirer cette action"
        className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-status-err disabled:opacity-30"
      >
        <Icon.Close size={13} />
      </button>
    </div>
  );
}

function BlockRow({ block, onPatch, onRemove }) {
  const placeholder =
    block.scope === "domain" ? "exemple.fr" : "spam@exemple.fr";
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <select
        value={block.scope}
        onChange={(event) => onPatch({ scope: event.target.value })}
        className={FIELD_CLASS}
        aria-label="Portée du blocage"
      >
        {BLOCK_SCOPES.map((scope) => (
          <option key={scope.value} value={scope.value}>
            {scope.label}
          </option>
        ))}
      </select>
      <input
        value={block.value}
        onChange={(event) => onPatch({ value: event.target.value })}
        placeholder={placeholder}
        className={`${FIELD_CLASS} min-w-0 flex-1`}
        aria-label="Expéditeur bloqué"
      />
      <button
        type="button"
        onClick={onRemove}
        aria-label="Retirer ce blocage"
        className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-status-err"
      >
        <Icon.Close size={13} />
      </button>
    </div>
  );
}

function RuleCard({ rule, folders, index, count, onPatch, onMove, onRemove }) {
  const patchCondition = (position, patch) =>
    onPatch({
      conditions: rule.conditions.map((item, i) =>
        i === position ? { ...item, ...patch } : item
      ),
    });
  const patchAction = (position, patch) =>
    onPatch({
      actions: rule.actions.map((item, i) =>
        i === position ? { ...item, ...patch } : item
      ),
    });

  return (
    <article className="rounded-card border border-line bg-white p-3">
      <div className="flex items-center gap-2">
        <label className="flex flex-none items-center gap-1.5 text-[11px] font-bold uppercase tracking-wide text-muted">
          <input
            type="checkbox"
            checked={rule.enabled}
            onChange={(event) => onPatch({ enabled: event.target.checked })}
            className="h-4 w-4 accent-[#568B47]"
          />
          Active
        </label>
        <input
          value={rule.name}
          onChange={(event) => onPatch({ name: event.target.value })}
          placeholder="Nom de la règle"
          className={`${FIELD_CLASS} min-w-0 flex-1`}
          aria-label="Nom de la règle"
        />
        <div className="flex flex-none items-center gap-0.5">
          <button
            type="button"
            onClick={() => onMove(index, -1)}
            disabled={index === 0}
            aria-label="Monter la règle"
            className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink disabled:opacity-30"
          >
            <Icon.Chevron size={15} className="-rotate-90" />
          </button>
          <button
            type="button"
            onClick={() => onMove(index, 1)}
            disabled={index === count - 1}
            aria-label="Descendre la règle"
            className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink disabled:opacity-30"
          >
            <Icon.Chevron size={15} className="rotate-90" />
          </button>
          <button
            type="button"
            onClick={() => onRemove(index)}
            aria-label="Supprimer la règle"
            className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-status-err"
          >
            <Icon.Trash size={15} />
          </button>
        </div>
      </div>

      <div className="mt-3">
        <div className="flex items-center gap-2">
          <span className="pierre-eyebrow">Si</span>
          <select
            value={rule.match}
            onChange={(event) => onPatch({ match: event.target.value })}
            className={FIELD_CLASS}
            aria-label="Mode de correspondance"
          >
            <option value="all">tous les critères</option>
            <option value="any">au moins un critère</option>
          </select>
        </div>
        <div className="mt-2 flex flex-col gap-2">
          {rule.conditions.map((condition, position) => (
            <ConditionRow
              key={position}
              condition={condition}
              canRemove={rule.conditions.length > 1}
              onPatch={(patch) => patchCondition(position, patch)}
              onRemove={() =>
                onPatch({ conditions: rule.conditions.filter((_, i) => i !== position) })
              }
            />
          ))}
        </div>
        <button
          type="button"
          onClick={() => onPatch({ conditions: [...rule.conditions, emptyCondition()] })}
          className="mt-2 flex items-center gap-1 text-[11px] font-bold text-forest transition hover:text-forest-dark"
        >
          <Icon.Plus size={13} /> Ajouter un critère
        </button>
      </div>

      <div className="mt-3 border-t border-line pt-3">
        <span className="pierre-eyebrow">Alors</span>
        <div className="mt-2 flex flex-col gap-2">
          {rule.actions.map((action, position) => (
            <ActionRow
              key={position}
              action={action}
              folders={folders}
              canRemove={rule.actions.length > 1}
              onPatch={(patch) => patchAction(position, patch)}
              onRemove={() =>
                onPatch({ actions: rule.actions.filter((_, i) => i !== position) })
              }
            />
          ))}
        </div>
        <button
          type="button"
          onClick={() => onPatch({ actions: [...rule.actions, emptyAction()] })}
          className="mt-2 flex items-center gap-1 text-[11px] font-bold text-forest transition hover:text-forest-dark"
        >
          <Icon.Plus size={13} /> Ajouter une action
        </button>
      </div>
    </article>
  );
}

/**
 * Écran des règles de classement (T17). Les règles sont écrites **côté serveur**
 * (script Sieve actif) : elles s'appliquent à l'arrivée, navigateur fermé. Cet
 * écran permet de les composer, de les **prévisualiser** sur les derniers
 * messages reçus (sans rien modifier) puis de les appliquer **rétroactivement**.
 */
export default function RulesDialog({ mailboxId, onClose }) {
  const { folders } = useMail();
  const dialogRef = useRef(null);
  const fileRef = useRef(null);
  useFocusScope(true, dialogRef, onClose, { trap: true, initial: '[data-rules-close]' });
  const [rules, setRules] = useState([]);
  const [blocks, setBlocks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState("idle");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [preview, setPreview] = useState(null);

  // Cibles réelles d'action : dossiers et libellés (jamais les vues virtuelles).
  const targets = useMemo(
    () =>
      folders
        .filter((folder) => !VIRTUAL_ROLES.has(folder.role))
        .map((folder) => ({ id: folder.id, name: folder.name })),
    [folders]
  );
  const folderName = useCallback(
    (id) => targets.find((folder) => folder.id === id)?.name || "",
    [targets]
  );

  useEffect(() => {
    let alive = true;
    setLoading(true);
    Promise.all([
      api.get(`/mail/filters?mailbox_id=${mailboxId}`),
      api.get(`/mail/filters/blocks?mailbox_id=${mailboxId}`),
    ])
      .then(([ruleData, blockData]) => {
        if (!alive) return;
        setRules((ruleData.rules || []).map(fromServer));
        setBlocks((blockData.blocks || []).map(blockFromServer));
      })
      .catch((failure) => {
        if (alive) setError(failure?.detail || "Les règles n’ont pas pu être chargées.");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [mailboxId]);

  const busy =
    status === "saving" ||
    status === "previewing" ||
    status === "applying" ||
    status === "blocksaving";

  const patchRule = (key, patch) =>
    setRules((current) =>
      current.map((rule) => (rule.key === key ? { ...rule, ...patch } : rule))
    );

  const patchBlock = (key, patch) =>
    setBlocks((current) =>
      current.map((block) => (block.key === key ? { ...block, ...patch } : block))
    );

  const saveBlocks = async () => {
    setStatus("blocksaving");
    setError("");
    setNotice("");
    try {
      const data = await api.put(
        `/mail/filters/blocks?mailbox_id=${mailboxId}`,
        blocksPayload(blocks)
      );
      setBlocks((data.blocks || []).map(blockFromServer));
      setNotice("Expéditeurs bloqués enregistrés. Les messages reçus de ces adresses seront rejetés.");
    } catch (failure) {
      setError(failure?.detail || "L’enregistrement des blocages a échoué.");
    } finally {
      setStatus("idle");
    }
  };

  const moveRule = (index, delta) =>
    setRules((current) => {
      const next = [...current];
      const target = index + delta;
      if (target < 0 || target >= next.length) return current;
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });

  const save = async () => {
    setStatus("saving");
    setError("");
    setNotice("");
    try {
      const data = await api.put(`/mail/filters?mailbox_id=${mailboxId}`, rulesPayload(rules));
      setRules((data.rules || []).map(fromServer));
      setNotice("Règles enregistrées. Elles s’appliquent aux prochains messages reçus.");
    } catch (failure) {
      setError(failure?.detail || "L’enregistrement des règles a échoué.");
    } finally {
      setStatus("idle");
    }
  };

  const runPreview = async () => {
    setStatus("previewing");
    setError("");
    setNotice("");
    try {
      const data = await api.post(`/mail/filters/preview?mailbox_id=${mailboxId}`, {
        ...rulesPayload(rules),
        sample: 20,
      });
      setPreview(data.messages || []);
    } catch (failure) {
      setError(failure?.detail || "L’aperçu a échoué.");
    } finally {
      setStatus("idle");
    }
  };

  const applyRetroactively = async () => {
    setStatus("applying");
    setError("");
    setNotice("");
    try {
      const result = await api.post(`/mail/filters/apply?mailbox_id=${mailboxId}`, {
        limit: 200,
      });
      setNotice(
        `Application rétroactive : ${result.applied} message(s) modifié(s) sur ${result.matched} correspondant(s) (${result.scanned} examinés).`
      );
    } catch (failure) {
      setError(failure?.detail || "L’application rétroactive a échoué.");
    } finally {
      setStatus("idle");
    }
  };

  /**
   * Exporte les règles courantes en `.json`, au format strict du contrat
   * (`{ "rules": [ … ] }`). Le fichier est **réimportable** tel quel sur une
   * autre adresse, ou conservé comme sauvegarde.
   */
  const exportRules = () => {
    setError("");
    setNotice("");
    const blob = new Blob([JSON.stringify(rulesPayload(rules), null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "regles-classement.json";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
    setNotice(`${rules.length} règle(s) exportée(s).`);
  };

  /**
   * Importe des règles depuis un fichier `.json`. Le contenu **remplace** les
   * règles de l'éditeur ; rien n'est envoyé au serveur avant « Enregistrer ».
   * Un fichier hors format (`{ "rules": [ … ] }`) est refusé sans rien changer.
   */
  const importRules = async (file) => {
    setError("");
    setNotice("");
    try {
      const parsed = JSON.parse(await file.text());
      const list = Array.isArray(parsed?.rules) ? parsed.rules : null;
      if (!list) throw new Error("format");
      setRules(list.map(fromServer));
      setPreview(null);
      setNotice(`${list.length} règle(s) importée(s). Enregistre pour les appliquer.`);
    } catch {
      setError('Fichier invalide : format attendu { "rules": [ … ] }.');
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-ink/40 p-4">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="Règles et filtres"
        className="my-8 w-full max-w-2xl rounded-card border border-line bg-cream shadow-card"
      >
        <header className="flex items-center gap-2 border-b border-line bg-white px-5 py-3">
          <Icon.Filter size={17} className="text-muted" />
          <h2 className="min-w-0 flex-1 text-base font-extrabold tracking-[-0.02em] text-ink">
            Règles et filtres
          </h2>
          <button
            type="button"
            data-rules-close
            onClick={onClose}
            aria-label="Fermer les règles"
            className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
          >
            <Icon.Close size={16} />
          </button>
        </header>

        <div className="scroll-thin max-h-[75vh] overflow-y-auto px-5 py-4">
          <p className="text-xs text-muted">
            Les règles s’exécutent <span className="font-bold">sur le serveur</span>, à l’arrivée
            des messages — même navigateur fermé. Elles sont propres à cette adresse.
          </p>

          {loading ? (
            <p className="mt-4 text-sm text-muted">Chargement des règles…</p>
          ) : (
            <div className="mt-4 flex flex-col gap-3">
              {rules.length ? (
                rules.map((rule, index) => (
                  <RuleCard
                    key={rule.key}
                    rule={rule}
                    index={index}
                    count={rules.length}
                    folders={targets}
                    onPatch={(patch) => patchRule(rule.key, patch)}
                    onMove={moveRule}
                    onRemove={(position) =>
                      setRules((current) => current.filter((_, i) => i !== position))
                    }
                  />
                ))
              ) : (
                <p className="rounded-card border border-dashed border-line bg-white px-3 py-6 text-center text-sm text-muted">
                  Aucune règle. Ajoutes-en une pour trier automatiquement les messages entrants.
                </p>
              )}
              <button
                type="button"
                onClick={() => setRules((current) => [...current, newRule()])}
                className="flex items-center justify-center gap-1.5 rounded-card border border-dashed border-line bg-white px-3 py-2 text-xs font-bold text-forest transition hover:border-forest"
              >
                <Icon.Plus size={14} /> Ajouter une règle
              </button>
            </div>
          )}

          {loading ? null : (
            <section className="mt-6 border-t border-line pt-4">
              <div className="flex items-center gap-2">
                <Icon.BellOff size={15} className="text-muted" />
                <h3 className="min-w-0 flex-1 text-sm font-extrabold tracking-[-0.02em] text-ink">
                  Expéditeurs bloqués
                </h3>
              </div>
              <p className="mt-1 text-xs text-muted">
                Les messages reçus de ces adresses sont <span className="font-bold">rejetés</span> à
                l’arrivée, avant tout classement. Le blocage est propre à cette adresse.
              </p>
              <div className="mt-3 flex flex-col gap-2">
                {blocks.map((block) => (
                  <BlockRow
                    key={block.key}
                    block={block}
                    onPatch={(patch) => patchBlock(block.key, patch)}
                    onRemove={() =>
                      setBlocks((current) => current.filter((item) => item.key !== block.key))
                    }
                  />
                ))}
                <button
                  type="button"
                  onClick={() => setBlocks((current) => [...current, newBlock()])}
                  className="flex items-center justify-center gap-1.5 rounded-card border border-dashed border-line bg-white px-3 py-2 text-xs font-bold text-forest transition hover:border-forest"
                >
                  <Icon.Plus size={14} /> Bloquer un expéditeur
                </button>
              </div>
              <button
                type="button"
                onClick={saveBlocks}
                disabled={busy}
                className="mt-3 rounded-full border border-border-nav bg-forest px-4 py-1.5 text-xs font-bold text-white transition hover:bg-forest-dark disabled:opacity-40"
              >
                {status === "blocksaving" ? "Enregistrement…" : "Enregistrer les blocages"}
              </button>
            </section>
          )}

          {error ? (
            <p className="mt-3 text-xs font-bold text-status-err">{error}</p>
          ) : null}
          {notice ? (
            <p className="mt-3 flex items-center gap-1 text-xs font-bold text-forest-dark">
              <Icon.Check size={13} /> {notice}
            </p>
          ) : null}

          {preview ? (
            <section className="mt-5">
              <h3 className="pierre-eyebrow">Aperçu des 20 derniers messages</h3>
              {preview.length ? (
                <ul className="mt-2 flex flex-col gap-2">
                  {preview.map((message) => (
                    <li
                      key={message.message_id}
                      className="rounded-card border border-line bg-white px-3 py-2"
                    >
                      <div className="flex items-baseline gap-2">
                        <span className="min-w-0 flex-1 truncate text-sm font-bold text-ink">
                          {message.subject || "(sans objet)"}
                        </span>
                        <span className="flex-none text-[11px] text-muted">{message.from}</span>
                      </div>
                      {message.matched_rule_ids.length ? (
                        <p className="mt-1 text-[11px] text-forest-dark">
                          {message.actions
                            .map((action) => actionText(action, folderName, () => "Corbeille"))
                            .join(" · ")}
                        </p>
                      ) : (
                        <p className="mt-1 text-[11px] text-muted">Aucune règle ne correspond.</p>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-2 text-xs text-muted">Aucun message récent à examiner.</p>
              )}
            </section>
          ) : null}
        </div>

        <footer className="flex flex-wrap items-center gap-2 border-t border-line bg-white px-5 py-3">
          <button
            type="button"
            onClick={save}
            disabled={busy}
            className="rounded-full border border-border-nav bg-forest px-4 py-1.5 text-xs font-bold text-white transition hover:bg-forest-dark disabled:opacity-40"
          >
            {status === "saving" ? "Enregistrement…" : "Enregistrer"}
          </button>
          <button
            type="button"
            onClick={runPreview}
            disabled={busy || loading}
            className="rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
          >
            {status === "previewing" ? "Aperçu…" : "Aperçu"}
          </button>
          <button
            type="button"
            onClick={applyRetroactively}
            disabled={busy || loading}
            className="rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
          >
            {status === "applying" ? "Application…" : "Appliquer aux messages reçus"}
          </button>
          <span className="flex-1" />
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) importRules(file);
            }}
          />
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            disabled={loading}
            className="flex items-center gap-1.5 rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
          >
            <Icon.Upload size={14} /> Importer
          </button>
          <button
            type="button"
            onClick={exportRules}
            disabled={loading || !rules.length}
            className="flex items-center gap-1.5 rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
          >
            <Icon.Download size={14} /> Exporter
          </button>
        </footer>
      </div>
    </div>
  );
}
