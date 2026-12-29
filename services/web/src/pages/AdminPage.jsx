import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate } from "react-router-dom";

import { useAuth } from "../auth/AuthProvider.jsx";
import Icon from "../components/Icon.jsx";
import Button from "../components/Button.jsx";
import MailboxManager from "../components/MailboxManager.jsx";
import { api } from "../lib/api.js";

const INPUT =
  "rounded-input border border-border-input bg-surface-warm px-3 py-2.5 text-sm outline-none transition focus:border-forest focus:ring-2 focus:ring-soft";

const PLAN_LABELS = { heberge: "Hébergé", analyse: "Analyse" };
const STATUS_LABELS = { active: "Active", archived: "Archivée" };

/**
 * Console Administration Pierre : création et modification d'une organisation,
 * archivage **réversible** / réactivation, invitation de son premier admin, puis
 * réglage des rôles et rattachements de boîtes. Pierre est une organisation
 * ordinaire : le créateur d'une organisation ou d'une boîte ne reçoit **aucun**
 * rattachement automatique. Un login **sans adresse rattachée n'a aucune boîte**
 * (l'ancien « propriétaire = toutes les adresses » a été corrigé par la
 * migration 003).
 */
export default function AdminPage() {
  const { isAdmin, ready } = useAuth();

  const [orgs, setOrgs] = useState([]);
  const [orgId, setOrgId] = useState(null);
  // Les accès portent l'identifiant de l'organisation dont ils proviennent : une
  // réponse (ou une erreur) arrivée après un changement de sélection ne peut donc
  // jamais s'afficher sous une autre organisation.
  const [access, setAccess] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Numéro de la dernière demande d'accès : une réponse dont le numéro n'est plus
  // le courant vient d'une sélection **abandonnée** et doit être ignorée.
  const accessRequest = useRef(0);

  // Dernière organisation **sélectionnée**, tenue à jour à chaque rendu (jamais
  // lue pendant le rendu). Les retours d'action asynchrones y comparent leur
  // organisation d'origine : une action lancée pour A qui se termine après le
  // passage à B ne doit toucher ni les accès, ni le chargement, ni les messages
  // affichés pour B.
  const selectedOrgRef = useRef(orgId);
  selectedOrgRef.current = orgId;

  const loadAccess = useCallback(async (id) => {
    if (!id) {
      setAccess(null);
      return;
    }
    const request = accessRequest.current + 1;
    accessRequest.current = request;
    try {
      setError("");
      const data = await api.get(`/admin/organizations/${id}/access`);
      if (request !== accessRequest.current) return; // réponse tardive d'une sélection abandonnée
      setAccess({ orgId: id, ...data });
    } catch (failure) {
      if (request !== accessRequest.current) return; // erreur tardive d'une sélection abandonnée
      setError(failure?.detail || "Chargement des accès impossible.");
    }
  }, []);

  const loadOrgs = useCallback(async () => {
    try {
      setError("");
      const list = await api.get("/admin/organizations");
      setOrgs(list);
      // Conserve l'organisation choisie tant qu'elle existe ; sinon la première.
      setOrgId((current) =>
        list.some((org) => org.id === current) ? current : list[0]?.id ?? null
      );
    } catch (failure) {
      setError(failure?.detail || "Chargement des organisations impossible.");
    }
  }, []);

  useEffect(() => {
    if (!ready || !isAdmin) return;
    loadOrgs();
  }, [ready, isAdmin, loadOrgs]);

  useEffect(() => {
    loadAccess(orgId);
  }, [orgId, loadAccess]);

  if (!ready) {
    return <div className="flex h-full items-center justify-center text-muted">Chargement…</div>;
  }
  if (!isAdmin) return <Navigate to="/messagerie" replace />;

  const selectedOrg = orgs.find((org) => org.id === orgId) || null;

  // Les accès ne s'affichent que s'ils proviennent de **l'organisation
  // sélectionnée**. Tant que la réponse du bon établissement n'est pas arrivée,
  // aucune action sur les accès n'est ouverte (ni rôle, ni permissions, ni boîtes).
  const currentAccess = access && access.orgId === orgId ? access : null;
  const accessLoading = Boolean(orgId) && !currentAccess;

  const flash = (message) => {
    setNotice(message);
    window.setTimeout(() => setNotice(""), 3000);
  };

  // Une action (sauvegarde de droits, changement de rôle, invitation) est lancée
  // **pour une organisation**. Son retour ne s'applique que si cette organisation
  // est encore celle affichée : sinon on laisse intacts les accès, le chargement
  // et les messages de l'organisation désormais sélectionnée.
  const stillShowing = (actionOrgId) => actionOrgId === selectedOrgRef.current;
  const settle = (actionOrgId, message) => {
    if (!stillShowing(actionOrgId)) return;
    loadAccess(actionOrgId);
    flash(message);
  };
  const scopedError = (actionOrgId) => (detail) => {
    if (!stillShowing(actionOrgId)) return; // échec tardif d'une autre organisation
    setError(detail || "");
  };

  return (
    <div className="flex h-full flex-col overflow-hidden bg-cream">
      <header className="flex items-center gap-3 border-b border-line bg-white px-6 py-4">
        <span className="flex h-9 w-9 items-center justify-center rounded-full bg-soft text-forest-dark">
          <Icon.Settings size={18} />
        </span>
        <div>
          <h1 className="text-lg font-extrabold tracking-[-0.03em] text-ink">
            Administration Pierre
          </h1>
          <p className="text-xs text-muted">
            Organisations, premiers admins, rôles et rattachements de boîtes.
          </p>
        </div>
        {notice ? (
          <span className="ml-auto rounded-full bg-status-ok-bg px-3 py-1 text-xs font-bold text-status-ok">
            {notice}
          </span>
        ) : null}
      </header>

      <div className="scroll-thin flex-1 overflow-y-auto p-6">
        <div className="mx-auto flex max-w-4xl flex-col gap-6">
          {error ? (
            <p className="rounded-input border border-status-err-bg bg-status-err-bg px-3 py-2 text-xs font-bold text-status-err">
              {error}
            </p>
          ) : null}

          <section className="rounded-card border border-line bg-white p-5 shadow-card">
            <h2 className="flex items-center gap-2 text-sm font-extrabold text-ink">
              <Icon.Plus size={16} /> Nouvelle organisation
            </h2>
            <p className="mt-1 text-xs text-muted">
              Pierre est une organisation ordinaire. Le créateur ne reçoit
              <strong> aucun accès automatique</strong> : on invite ensuite son premier admin.
            </p>
            <CreateOrganization
              onCreated={async () => {
                await loadOrgs();
                flash("Organisation créée.");
              }}
              onError={setError}
            />
          </section>

          <section className="rounded-card border border-line bg-white p-5 shadow-card">
            <h2 className="text-sm font-extrabold text-ink">Organisations</h2>
            <div className="mt-4 flex flex-col divide-y divide-line">
              {orgs.map((org) => (
                <OrganizationRow
                  key={org.id}
                  org={org}
                  onChanged={async () => {
                    await loadOrgs();
                    flash("Organisation mise à jour.");
                  }}
                  onError={setError}
                />
              ))}
              {orgs.length === 0 ? (
                <p className="py-3 text-xs text-muted">Aucune organisation pour le moment.</p>
              ) : null}
            </div>
          </section>

          {selectedOrg ? (
            <InviteAdmin
              key={selectedOrg.id}
              org={selectedOrg}
              onInvited={() => settle(orgId, "Invitation envoyée.")}
              onError={scopedError(orgId)}
            />
          ) : null}

          <section className="rounded-card border border-line bg-white p-5 shadow-card">
            <label className="flex flex-col gap-1.5">
              <span className="pierre-eyebrow text-muted">Organisation</span>
              <select
                value={orgId ?? ""}
                onChange={(event) => setOrgId(Number(event.target.value))}
                className={INPUT}
              >
                {orgs.map((org) => (
                  <option key={org.id} value={org.id}>
                    {org.name} — {org.domain}
                  </option>
                ))}
              </select>
            </label>

            {accessLoading ? (
              <p className="mt-4 text-xs text-muted">Chargement des accès…</p>
            ) : currentAccess ? (
              <div className="mt-4 flex flex-wrap gap-2">
                {currentAccess.mailboxes.length ? (
                  currentAccess.mailboxes.map((box) => (
                    <span
                      key={box.id}
                      className="rounded-full border border-line bg-cream px-3 py-1 text-xs font-bold text-ink"
                    >
                      {box.address}
                    </span>
                  ))
                ) : (
                  <p className="text-xs text-muted">Aucune adresse pour cette organisation.</p>
                )}
              </div>
            ) : null}
          </section>

          {orgId ? (
            <MailboxManager
              key={`mailboxes-${orgId}`}
              collectionPath={`/admin/organizations/${orgId}/mailboxes`}
              quotaPath={`/admin/organizations/${orgId}/mailbox-quota`}
              canEditQuota
              onChanged={(message) => settle(orgId, message)}
              onError={scopedError(orgId)}
            />
          ) : null}

          {currentAccess ? (
            <>
              <section className="rounded-card border border-line bg-white p-5 shadow-card">
                <h2 className="text-sm font-extrabold text-ink">Logins et accès</h2>
                <p className="mt-1 text-xs text-muted">
                  Aucune adresse cochée = <strong>aucune boîte attribuée</strong>.
                </p>
                <div className="mt-4 flex flex-col divide-y divide-line">
                  {currentAccess.users.map((user) => (
                    <UserAccess
                      key={user.id}
                      user={user}
                      mailboxes={currentAccess.mailboxes}
                      catalog={currentAccess.catalog}
                      permissionLabels={currentAccess.permission_labels}
                      onSaved={() => settle(orgId, "Accès enregistrés.")}
                      onError={scopedError(orgId)}
                    />
                  ))}
                  {currentAccess.users.length === 0 ? (
                    <p className="py-3 text-xs text-muted">Aucun login pour le moment.</p>
                  ) : null}
                </div>
              </section>

              <CreateUser
                key={orgId}
                orgId={orgId}
                mailboxes={currentAccess.mailboxes}
                onCreated={() => settle(orgId, "Login créé.")}
                onError={scopedError(orgId)}
              />
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function UserAccess({ user, mailboxes, catalog, permissionLabels, onSaved, onError }) {
  const [selected, setSelected] = useState(() => new Set(user.mailbox_ids));
  const [role, setRole] = useState(user.org_role || "member");
  const [permissions, setPermissions] = useState(() => new Set(user.permissions));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setSelected(new Set(user.mailbox_ids));
    setRole(user.org_role || "member");
    setPermissions(new Set(user.permissions));
  }, [user.id, user.mailbox_ids, user.org_role, user.permissions]);

  const isHotelAdmin = (user.org_role || "member") === "admin";
  const labels = permissionLabels || {};
  const labelOf = (key) => labels[key] || key;

  const toggle = (mailboxId) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(mailboxId)) next.delete(mailboxId);
      else next.add(mailboxId);
      return next;
    });
  };

  const togglePermission = (key) => {
    setPermissions((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const save = async () => {
    setBusy(true);
    onError("");
    try {
      await api.put(`/admin/users/${user.id}/access`, {
        permissions: [...permissions].sort(),
        mailbox_ids: [...selected].sort((a, b) => a - b),
      });
      onSaved();
    } catch (failure) {
      onError(failure?.detail || "Enregistrement impossible.");
    } finally {
      setBusy(false);
    }
  };

  // Désignation (ou retrait) de l'administrateur d'hôtel : réservé à Pierre.
  // Le serveur protège le dernier administrateur (409).
  const saveRole = async (nextRole) => {
    setBusy(true);
    onError("");
    try {
      await api.put(`/admin/users/${user.id}/org-role`, { org_role: nextRole });
      setRole(nextRole);
      onSaved();
    } catch (failure) {
      onError(failure?.detail || "Changement de rôle impossible.");
      setRole(user.org_role || "member");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-3 py-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 sm:w-56">
          <p className="truncate text-sm font-bold text-ink">{user.full_name}</p>
          <p className="truncate text-xs text-muted">{user.email}</p>
          <select
            value={role}
            onChange={(event) => saveRole(event.target.value)}
            disabled={busy}
            aria-label={`Rôle d'hôtel de ${user.full_name}`}
            className="mt-1.5 w-full rounded-input border border-line bg-white px-2 py-1 text-xs font-bold text-ink outline-none transition focus:border-forest"
          >
            <option value="member">Membre</option>
            <option value="admin">Admin d'hôtel</option>
          </select>
        </div>
        {isHotelAdmin ? (
          <span className="rounded-full bg-soft px-2.5 py-1 text-[11px] font-bold text-forest-dark">
            Admin d'hôtel
          </span>
        ) : null}
      </div>

      {isHotelAdmin ? (
        <div className="rounded-input border border-line bg-cream px-3 py-2 text-xs text-ink">
          <p className="font-bold">Droits dérivés du rôle admin :</p>
          <p className="mt-1 text-muted">
            {(user.effective_permissions || []).map(labelOf).join(", ") || "—"}
          </p>
        </div>
      ) : (
        <>
          <div>
            <span className="text-xs font-bold text-ink">Permissions</span>
            <div className="mt-2 flex flex-wrap gap-2">
              {catalog.map((permission) => {
                const checked = permissions.has(permission.key);
                return (
                  <label
                    key={permission.key}
                    className={`flex cursor-pointer items-center gap-2 rounded-input border px-3 py-1.5 text-xs font-bold transition ${
                      checked
                        ? "border-forest bg-soft text-forest-dark"
                        : "border-line bg-white text-muted hover:border-forest"
                    }`}
                  >
                    <input
                      type="checkbox"
                      className="accent-forest"
                      checked={checked}
                      onChange={() => togglePermission(permission.key)}
                    />
                    {permission.label}
                  </label>
                );
              })}
            </div>
          </div>

          <div>
            <span className="text-xs font-bold text-ink">Boîtes attribuées</span>
            <div className="mt-2 flex flex-wrap gap-2">
              {mailboxes.map((box) => {
                const checked = selected.has(box.id);
                return (
                  <label
                    key={box.id}
                    className={`flex cursor-pointer items-center gap-2 rounded-input border px-3 py-1.5 text-xs font-bold transition ${
                      checked
                        ? "border-forest bg-soft text-forest-dark"
                        : "border-line bg-white text-muted hover:border-forest"
                    }`}
                  >
                    <input
                      type="checkbox"
                      className="accent-forest"
                      checked={checked}
                      onChange={() => toggle(box.id)}
                    />
                    {box.address}
                  </label>
                );
              })}
            </div>
            {!mailboxes.length ? (
              <p className="mt-2 text-xs text-muted">Aucune adresse pour cette organisation.</p>
            ) : null}
          </div>

          <div>
            <Button variant="ghost" onClick={save} disabled={busy}>
              {busy ? "…" : "Enregistrer les droits"}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}

function CreateUser({ orgId, mailboxes, onCreated, onError }) {
  const [form, setForm] = useState({ full_name: "", email: "", mailbox_ids: [] });
  const [busy, setBusy] = useState(false);
  const [invitation, setInvitation] = useState(null);

  const update = (field, value) => setForm((current) => ({ ...current, [field]: value }));

  const toggle = (mailboxId) => {
    setForm((current) => {
      const ids = new Set(current.mailbox_ids);
      if (ids.has(mailboxId)) ids.delete(mailboxId);
      else ids.add(mailboxId);
      return { ...current, mailbox_ids: [...ids] };
    });
  };

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    onError("");
    setInvitation(null);
    try {
      const result = await api.post(`/admin/organizations/${orgId}/users`, {
        full_name: form.full_name.trim(),
        email: form.email.trim(),
        mailbox_ids: [...form.mailbox_ids].sort((a, b) => a - b),
      });
      setInvitation(result);
      setForm({ full_name: "", email: "", mailbox_ids: [] });
      onCreated();
    } catch (failure) {
      onError(failure?.detail || "Invitation impossible.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="rounded-card border border-line bg-white p-5 shadow-card">
      <h2 className="flex items-center gap-2 text-sm font-extrabold text-ink">
        <Icon.Send size={16} /> Inviter un compte
      </h2>
      <p className="mt-1 text-xs text-muted">
        Le client choisit son <strong>propre mot de passe</strong> à l'activation : un lien
        d'activation lui est envoyé. L'opérateur ne voit que le <strong>statut d'envoi</strong>.
      </p>
      <form className="mt-4 flex flex-col gap-4" onSubmit={submit}>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-bold text-ink">Nom complet</span>
            <input
              required
              value={form.full_name}
              onChange={(event) => update("full_name", event.target.value)}
              className={INPUT}
              placeholder="Réception"
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-bold text-ink">Adresse e-mail</span>
            <input
              required
              type="email"
              value={form.email}
              onChange={(event) => update("email", event.target.value)}
              className={INPUT}
              placeholder="reception@hotel-a.localhost"
            />
          </label>
        </div>

        <div>
          <span className="text-xs font-bold text-ink">Adresses autorisées</span>
          <div className="mt-2 flex flex-wrap gap-2">
            {mailboxes.map((box) => {
              const checked = form.mailbox_ids.includes(box.id);
              return (
                <label
                  key={box.id}
                  className={`flex cursor-pointer items-center gap-2 rounded-input border px-3 py-1.5 text-xs font-bold transition ${
                    checked
                      ? "border-forest bg-soft text-forest-dark"
                      : "border-line bg-white text-muted hover:border-forest"
                  }`}
                >
                  <input
                    type="checkbox"
                    className="accent-forest"
                    checked={checked}
                    onChange={() => toggle(box.id)}
                  />
                  {box.address}
                </label>
              );
            })}
          </div>
          <p className="mt-2 text-xs text-muted">
            Aucune adresse cochée = aucune boîte attribuée.
          </p>
        </div>

        <div>
          <Button type="submit" disabled={busy}>
            {busy ? "Envoi…" : "Envoyer l'invitation"}
          </Button>
        </div>
      </form>

      {invitation ? (
        <div className="mt-4 rounded-input border border-line bg-cream px-3 py-2 text-xs text-ink">
          Invitation <strong>en attente</strong> pour {invitation.email}.{" "}
          {invitation.delivery?.status === "captured"
            ? "Déposée dans la boîte de capture."
            : `Envoi : ${invitation.delivery?.status || "inconnu"}.`}
        </div>
      ) : null}
    </section>
  );
}

function OrganizationForm({
  value,
  onChange,
  submitLabel,
  busy,
  onSubmit,
  onCancel,
  domainLocked = false,
  lockReasons = [],
}) {
  const update = (field) => (event) => onChange({ ...value, [field]: event.target.value });
  return (
    <form className="flex flex-col gap-3" onSubmit={onSubmit}>
      <div className="grid gap-3 sm:grid-cols-3">
        <label className="flex flex-col gap-1.5">
          <span className="text-xs font-bold text-ink">Nom</span>
          <input
            required
            value={value.name}
            onChange={update("name")}
            className={INPUT}
            placeholder="Pierre"
          />
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-xs font-bold text-ink">Domaine</span>
          <input
            required
            value={value.domain}
            onChange={update("domain")}
            className={INPUT}
            placeholder="pierre-ai.fr"
            disabled={domainLocked}
          />
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-xs font-bold text-ink">Formule</span>
          <select value={value.plan} onChange={update("plan")} className={INPUT}>
            <option value="heberge">Hébergé</option>
            <option value="analyse">Analyse</option>
          </select>
        </label>
      </div>
      {domainLocked ? (
        <p className="rounded-input border border-line bg-cream px-3 py-2 text-xs text-muted">
          Domaine verrouillé : cette organisation a {lockReasons.join(", ")}. Le changer
          orphelinerait ces données — le <strong>nom</strong> et la <strong>formule</strong> restent
          modifiables.
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" disabled={busy}>
          {busy ? "…" : submitLabel}
        </Button>
        {onCancel ? (
          <Button type="button" variant="ghost" onClick={onCancel} disabled={busy}>
            Annuler
          </Button>
        ) : null}
      </div>
    </form>
  );
}

function CreateOrganization({ onCreated, onError }) {
  const [form, setForm] = useState({ name: "", domain: "", plan: "heberge" });
  const [busy, setBusy] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    onError("");
    try {
      await api.post("/admin/organizations", {
        name: form.name.trim(),
        domain: form.domain.trim(),
        plan: form.plan,
      });
      setForm({ name: "", domain: "", plan: "heberge" });
      await onCreated();
    } catch (failure) {
      onError(failure?.detail || "Création impossible.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-4">
      <OrganizationForm
        value={form}
        onChange={setForm}
        submitLabel="Créer l'organisation"
        busy={busy}
        onSubmit={submit}
      />
    </div>
  );
}

function OrganizationRow({ org, onChanged, onError }) {
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({ name: org.name, domain: org.domain, plan: org.plan });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setForm({ name: org.name, domain: org.domain, plan: org.plan });
  }, [org.id, org.name, org.domain, org.plan]);

  const archived = org.status === "archived";

  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    onError("");
    try {
      await api.put(`/admin/organizations/${org.id}`, {
        name: form.name.trim(),
        domain: form.domain.trim(),
        plan: form.plan,
      });
      setEditing(false);
      await onChanged();
    } catch (failure) {
      onError(failure?.detail || "Modification impossible.");
    } finally {
      setBusy(false);
    }
  };

  // Archivage **réversible** : l'archivage ne supprime rien, la réactivation
  // repasse l'organisation à l'état actif.
  const toggleStatus = async () => {
    setBusy(true);
    onError("");
    try {
      await api.post(`/admin/organizations/${org.id}/${archived ? "reactivate" : "archive"}`);
      await onChanged();
    } catch (failure) {
      onError(failure?.detail || "Opération impossible.");
    } finally {
      setBusy(false);
    }
  };

  if (editing) {
    return (
      <div className="py-4">
        <OrganizationForm
          value={form}
          onChange={setForm}
          submitLabel="Enregistrer"
          busy={busy}
          onSubmit={save}
          domainLocked={!!org.domain_locked}
          lockReasons={org.domain_lock_reasons || []}
          onCancel={() => {
            setForm({ name: org.name, domain: org.domain, plan: org.plan });
            setEditing(false);
          }}
        />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-bold text-ink">{org.name}</p>
        <p className="truncate text-xs text-muted">
          {org.domain} — {PLAN_LABELS[org.plan] || org.plan}
        </p>
        {org.domain_locked ? (
          <p className="mt-0.5 truncate text-[11px] text-muted">
            Domaine verrouillé : {(org.domain_lock_reasons || []).join(", ")}.
          </p>
        ) : null}
      </div>
      <span
        className={`self-start rounded-full px-3 py-1 text-xs font-bold ${
          archived ? "bg-status-err-bg text-status-err" : "bg-status-ok-bg text-status-ok"
        }`}
      >
        {STATUS_LABELS[org.status] || org.status}
      </span>
      <div className="flex gap-2 sm:ml-auto">
        <Button type="button" variant="ghost" onClick={() => setEditing(true)} disabled={busy}>
          Modifier
        </Button>
        <Button type="button" variant="ghost" onClick={toggleStatus} disabled={busy}>
          {archived ? "Réactiver" : "Archiver"}
        </Button>
      </div>
    </div>
  );
}

function InviteAdmin({ org, onInvited, onError }) {
  const [form, setForm] = useState({ email: "", full_name: "" });
  const [busy, setBusy] = useState(false);
  const [invitation, setInvitation] = useState(null);

  useEffect(() => {
    setForm({ email: "", full_name: "" });
    setInvitation(null);
  }, [org.id]);

  const archived = org.status === "archived";

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    onError("");
    setInvitation(null);
    try {
      // Le client choisit son mot de passe à l'activation : on n'envoie jamais de
      // mot de passe ici. Le lien n'est montré qu'une fois (seule l'empreinte du
      // jeton est stockée côté serveur).
      const result = await api.post(`/admin/organizations/${org.id}/invitations`, {
        email: form.email.trim(),
        full_name: form.full_name.trim(),
      });
      setInvitation(result);
      setForm({ email: "", full_name: "" });
      onInvited();
    } catch (failure) {
      onError(failure?.detail || "Invitation impossible.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="rounded-card border border-line bg-white p-5 shadow-card">
      <h2 className="flex items-center gap-2 text-sm font-extrabold text-ink">
        <Icon.Send size={16} /> Inviter le premier admin de {org.name}
      </h2>
      {archived ? (
        <p className="mt-2 rounded-input border border-status-err-bg bg-status-err-bg px-3 py-2 text-xs font-bold text-status-err">
          Organisation archivée : réactive-la avant d'inviter.
        </p>
      ) : (
        <form className="mt-4 flex flex-col gap-4" onSubmit={submit}>
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5">
              <span className="text-xs font-bold text-ink">Adresse e-mail</span>
              <input
                required
                type="email"
                value={form.email}
                onChange={(event) => setForm((c) => ({ ...c, email: event.target.value }))}
                className={INPUT}
                placeholder="direction@hotel-a.localhost"
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-xs font-bold text-ink">Nom complet</span>
              <input
                value={form.full_name}
                onChange={(event) => setForm((c) => ({ ...c, full_name: event.target.value }))}
                className={INPUT}
                placeholder="Direction Hôtel A"
              />
            </label>
          </div>
          <div>
            <Button type="submit" disabled={busy}>
              {busy ? "Envoi…" : "Envoyer l'invitation"}
            </Button>
          </div>
        </form>
      )}

      {invitation ? (
        <div className="mt-4 rounded-input border border-line bg-cream px-3 py-2 text-xs text-ink">
          Invitation <strong>en attente</strong> pour {invitation.email} (rôle admin).{" "}
          {invitation.delivery?.status === "captured"
            ? "Déposée dans la boîte de capture."
            : `Envoi : ${invitation.delivery?.status || "inconnu"}.`}
        </div>
      ) : null}
    </section>
  );
}
