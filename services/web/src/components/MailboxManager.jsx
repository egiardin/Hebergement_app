import { useCallback, useEffect, useRef, useState } from "react";

import Button from "./Button.jsx";
import Icon from "./Icon.jsx";
import { api } from "../lib/api.js";

const INPUT =
  "rounded-input border border-border-input bg-surface-warm px-3 py-2.5 text-sm outline-none transition focus:border-forest focus:ring-2 focus:ring-soft";
const CARD = "rounded-card border border-line bg-white p-5 shadow-card";

/** État d'une boîte (`mailboxes.state`) → libellé et style de pastille. */
const STATE_LABELS = {
  provisioning: "Création en cours",
  active: "Active",
  suspending: "Suspension en cours",
  suspended: "Suspendue",
  failed: "Échec — à relancer",
};
const STATE_STYLES = {
  provisioning: "border border-line text-muted",
  active: "bg-status-ok-bg text-status-ok",
  suspending: "border border-status-warn text-status-warn",
  suspended: "bg-status-warn-bg text-status-warn",
  failed: "bg-status-err-bg text-status-err",
};

/**
 * Libellé de l'action d'une boîte **non active**. `suspended` se **réactive**
 * (mot de passe neuf) ; `failed`/`provisioning` **relancent** la création ;
 * `suspending` (coupure Stalwart en attente ou en échec) **relance** la
 * suspension — la relance rappelle réellement Stalwart sans remettre la boîte en
 * service.
 */
const RESUME_LABELS = {
  suspended: "Réactiver",
  failed: "Relancer",
  provisioning: "Reprendre",
  suspending: "Relancer",
};

/**
 * Impact d'une suppression définitive — texte **identique** à celui renvoyé par
 * l'API (`DELETE_IMPACT`), affiché **avant** la confirmation : l'appelant ne
 * découvre pas la conséquence après coup.
 */
const DELETE_WARNING =
  "La boîte est retirée du serveur de messagerie : ses messages, brouillons et " +
  "rattachements sont définitivement perdus. Les personnes qui y avaient accès ne " +
  "la voient plus. Cette action est irréversible.";

/**
 * Alias de boîte (partie locale) : 1 à 64 caractères parmi lettres, chiffres,
 * points, tirets et soulignés. Le point sépare des groupes non vides — interdit
 * au début, à la fin et répété. Contrôle **local**, aligné sur le serveur : il
 * évite un aller-retour et n'est jamais la source de vérité.
 */
const MAILBOX_LOCAL_PATTERN = /^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$/;
const MAILBOX_LOCAL_MAX_LENGTH = 64;

function mailboxLocalProblem(value) {
  const local = (value || "").trim().toLowerCase();
  if (!local) return "Saisis un alias de boîte (ex. contact).";
  if (local.length > MAILBOX_LOCAL_MAX_LENGTH) {
    return `L'alias de boîte ne peut pas dépasser ${MAILBOX_LOCAL_MAX_LENGTH} caractères.`;
  }
  if (!MAILBOX_LOCAL_PATTERN.test(local)) {
    return (
      "Alias invalide : lettres, chiffres, points, tirets ou soulignés, sans " +
      "espace, sans @, sans point au début, à la fin ou répété."
    );
  }
  return "";
}

function StateBadge({ state }) {
  const value = state || "active";
  return (
    <span
      className={`rounded-full px-2.5 py-1 text-[11px] font-bold ${
        STATE_STYLES[value] || "border border-line text-muted"
      }`}
    >
      {STATE_LABELS[value] || value}
    </span>
  );
}

/**
 * Gestion des boîtes mail d'une organisation — **même composant** pour la console
 * Pierre (`/admin`) et « Gérer mon hôtel ». Seules les **routes** diffèrent
 * (`collectionPath`, `quotaPath`, `scopeQuery`) ainsi que la capacité
 * (`canEditQuota`) : la logique d'affichage et les actions, elles, sont communes.
 *
 * Le **domaine autorisé** est résolu par le serveur (`mailbox_domain`) : le
 * formulaire ne saisit que la partie locale. L'**usage** « n sur q » est celui
 * renvoyé par le serveur (boîtes suspendues et réservations comprises).
 *
 * `hideDescription` réserve le texte d'introduction à la console Pierre : la vue
 * « Gérer mon hôtel » n'affiche que le titre, le compteur et les boîtes.
 */
export default function MailboxManager({
  collectionPath,
  scopeQuery = "",
  quotaPath = null,
  canEditQuota = false,
  hideDescription = false,
  onChanged,
  onError,
}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ local_part: "", display_name: "" });
  const [aliasError, setAliasError] = useState("");
  const [quotaInput, setQuotaInput] = useState("");
  const [pendingDelete, setPendingDelete] = useState(null);

  // Retours vers l'appelant : gardés dans une `ref` pour que le chargement ne
  // dépende pas de leur identité (un rappel redéfini à chaque rendu ne doit pas
  // relancer la requête).
  const callbacks = useRef({ onChanged, onError });
  callbacks.current = { onChanged, onError };

  // Ignore les réponses arrivées après le démontage (changement d'organisation).
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    try {
      const result = await api.get(`${collectionPath}${scopeQuery}`);
      if (!mounted.current) return;
      setData(result);
    } catch (failure) {
      if (mounted.current) {
        callbacks.current.onError?.(failure?.detail || "Chargement des boîtes impossible.");
      }
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, [collectionPath, scopeQuery]);

  useEffect(() => {
    load();
  }, [load]);

  // Le champ de quota part de la valeur serveur (vide = libre-service fermé).
  useEffect(() => {
    const quota = data?.usage?.quota;
    setQuotaInput(quota === null || quota === undefined ? "" : String(quota));
  }, [data]);

  const afterMutation = async (message) => {
    await load();
    if (!mounted.current) return;
    callbacks.current.onChanged?.(message);
  };

  const create = async (event) => {
    event.preventDefault();
    // Contrôle **local** de l'alias : un refus lisible vaut mieux qu'un
    // aller-retour, et rien n'est envoyé (aucune réservation de quota, aucun
    // appel Stalwart) tant que l'alias est invalide.
    const problem = mailboxLocalProblem(form.local_part);
    setAliasError(problem);
    if (problem) return;
    setBusy(true);
    callbacks.current.onError?.("");
    try {
      await api.post(`${collectionPath}${scopeQuery}`, {
        local_part: form.local_part.trim(),
        display_name: form.display_name.trim(),
      });
      setForm({ local_part: "", display_name: "" });
      await afterMutation("Boîte créée.");
    } catch (failure) {
      if (!mounted.current) return;
      callbacks.current.onError?.(failure?.detail || "Création impossible.");
      // Un échec (502) peut avoir **réservé** la place avant de perdre la réponse :
      // on recharge l'usage et les boîtes de l'organisation pour montrer la ligne
      // **reprenable** (état `failed`) et son action « Relancer ».
      await load();
    } finally {
      setBusy(false);
    }
  };

  const act = async (mailbox) => {
    const state = mailbox.state || "active";
    // `active` et `suspending` relancent la **suspension** (`suspend_mailbox`
    // rappelle Stalwart) ; les autres états repassent par la **réactivation**.
    const action = state === "active" || state === "suspending" ? "suspend" : "reactivate";
    setBusy(true);
    callbacks.current.onError?.("");
    try {
      await api.post(`${collectionPath}/${mailbox.id}/${action}${scopeQuery}`);
      await afterMutation(action === "suspend" ? "Boîte suspendue." : "Boîte réactivée.");
    } catch (failure) {
      if (!mounted.current) return;
      callbacks.current.onError?.(failure?.detail || "Action impossible.");
      // Coupure Stalwart non confirmée : la boîte reste `suspending` (accès déjà
      // bloqué, jamais remise en service) — on recharge pour afficher l'état réel
      // et proposer la relance.
      await load();
    } finally {
      setBusy(false);
    }
  };

  const remove = async (mailbox) => {
    setBusy(true);
    callbacks.current.onError?.("");
    try {
      // `confirm: true` : la suppression est **irréversible** côté serveur.
      await api.post(`${collectionPath}/${mailbox.id}/delete${scopeQuery}`, { confirm: true });
      setPendingDelete(null);
      await afterMutation(`Boîte ${mailbox.address} supprimée.`);
    } catch (failure) {
      if (!mounted.current) return;
      callbacks.current.onError?.(failure?.detail || "Suppression impossible.");
      // Destruction non confirmée : la boîte et sa place sont **conservées** —
      // on recharge pour l'afficher telle quelle (relançable).
      await load();
    } finally {
      setBusy(false);
    }
  };

  const saveQuota = async (event) => {
    event.preventDefault();
    setBusy(true);
    callbacks.current.onError?.("");
    try {
      const raw = quotaInput.trim();
      const quota = raw === "" ? null : Number(raw);
      await api.put(`${quotaPath}${scopeQuery}`, { quota });
      await afterMutation("Quota enregistré.");
    } catch (failure) {
      callbacks.current.onError?.(failure?.detail || "Enregistrement du quota impossible.");
    } finally {
      setBusy(false);
    }
  };

  const usage = data?.usage || { used: 0, quota: null };
  const mailboxes = data?.mailboxes || [];
  const domain = data?.mailbox_domain || "";
  const usageLabel =
    usage.quota === null || usage.quota === undefined
      ? `${usage.used} ${usage.used === 1 ? "boîte" : "boîtes"} — libre-service fermé`
      : `${usage.used} sur ${usage.quota}`;

  return (
    <section className={CARD}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-extrabold text-ink">
            <Icon.Inbox size={16} /> Boîtes mail
          </h2>
          {hideDescription ? null : (
            <p className="mt-1 text-xs text-muted">
              Crée, suspends, réactives ou supprimes les boîtes de cet établissement. Le
              domaine autorisé est résolu côté serveur.
            </p>
          )}
        </div>
        <span className="rounded-full border border-line bg-cream px-3 py-1 text-xs font-bold text-ink">
          {usageLabel}
        </span>
      </div>

      {loading ? (
        <p className="mt-4 text-xs text-muted">Chargement des boîtes…</p>
      ) : (
        <>
          {data?.capacity === "platform" ? (
            <p className="mt-3 text-xs text-muted">
              En tant qu'administration Pierre, tu peux créer <strong>au-delà</strong> du
              quota ; chaque boîte compte dans l'usage de l'organisation.
            </p>
          ) : null}

          <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={create}>
            <label className="flex flex-col gap-1.5">
              <span className="text-xs font-bold text-ink">Adresse de la boîte</span>
              <span className="flex items-center gap-2">
                <input
                  required
                  value={form.local_part}
                  onChange={(event) => {
                    setAliasError("");
                    setForm((current) => ({ ...current, local_part: event.target.value }));
                  }}
                  aria-invalid={aliasError ? "true" : undefined}
                  className={
                    aliasError
                      ? `${INPUT} border-status-err focus:border-status-err focus:ring-status-err-bg`
                      : INPUT
                  }
                  placeholder="contact"
                />
                {domain ? <span className="text-sm font-bold text-muted">@{domain}</span> : null}
              </span>
              {aliasError ? (
                <span className="text-[11px] font-bold text-status-err">{aliasError}</span>
              ) : null}
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-xs font-bold text-ink">Nom affiché</span>
              <input
                value={form.display_name}
                onChange={(event) =>
                  setForm((current) => ({ ...current, display_name: event.target.value }))
                }
                className={INPUT}
                placeholder="Réception"
              />
            </label>
            <Button type="submit" disabled={busy}>
              {busy ? "…" : "Créer la boîte"}
            </Button>
          </form>

          <div className="mt-4 flex flex-col divide-y divide-line border-t border-line">
            {mailboxes.map((mailbox) => {
              const state = mailbox.state || "active";
              return (
                <div
                  key={mailbox.id}
                  className="flex flex-col gap-3 py-3 sm:flex-row sm:items-center"
                >
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-bold text-ink">{mailbox.address}</p>
                    {mailbox.display_name ? (
                      <p className="truncate text-xs text-muted">{mailbox.display_name}</p>
                    ) : null}
                    {state === "failed" && mailbox.last_error ? (
                      <p className="truncate text-xs text-status-err">{mailbox.last_error}</p>
                    ) : null}
                  </div>
                  <StateBadge state={state} />
                  <div className="flex gap-2 sm:ml-auto">
                    <Button variant="ghost" onClick={() => act(mailbox)} disabled={busy}>
                      {state === "active" ? "Suspendre" : RESUME_LABELS[state] || "Réactiver"}
                    </Button>
                    <Button variant="quiet" onClick={() => setPendingDelete(mailbox)} disabled={busy}>
                      Supprimer
                    </Button>
                  </div>
                </div>
              );
            })}
            {!mailboxes.length ? (
              <p className="py-3 text-xs text-muted">Aucune boîte pour le moment.</p>
            ) : null}
          </div>

          {pendingDelete ? (
            <div className="mt-4 rounded-input border border-status-err-bg bg-status-err-bg px-3 py-3 text-xs text-ink">
              <p className="font-bold text-status-err">
                Supprimer définitivement {pendingDelete.address} ?
              </p>
              <p className="mt-1 text-muted">{DELETE_WARNING}</p>
              <div className="mt-3 flex flex-wrap gap-2">
                <Button
                  variant="ghost"
                  className="border-status-err text-status-err"
                  onClick={() => remove(pendingDelete)}
                  disabled={busy}
                >
                  {busy ? "…" : "Confirmer la suppression"}
                </Button>
                <Button variant="quiet" onClick={() => setPendingDelete(null)} disabled={busy}>
                  Annuler
                </Button>
              </div>
            </div>
          ) : null}

          {canEditQuota && quotaPath ? (
            <form className="mt-5 border-t border-line pt-4" onSubmit={saveQuota}>
              <label className="flex max-w-xs flex-col gap-1.5">
                <span className="text-xs font-bold text-ink">
                  Nombre maximal de boîtes (libre-service)
                </span>
                <input
                  type="number"
                  min="0"
                  value={quotaInput}
                  onChange={(event) => setQuotaInput(event.target.value)}
                  className={INPUT}
                  placeholder="Vide = libre-service fermé"
                />
              </label>
              <div className="mt-3 flex flex-wrap items-center gap-3">
                <Button type="submit" disabled={busy}>
                  {busy ? "…" : "Enregistrer le quota"}
                </Button>
                <span className="text-xs text-muted">
                  Vide referme le libre-service ; abaisser le quota sous l'usage ne touche pas
                  les boîtes existantes.
                </span>
              </div>
            </form>
          ) : null}
        </>
      )}
    </section>
  );
}
