import { useCallback, useEffect, useState } from "react";
import { Navigate } from "react-router-dom";

import { useAuth } from "../auth/AuthProvider.jsx";
import Icon from "../components/Icon.jsx";
import Button from "../components/Button.jsx";
import { api } from "../lib/api.js";

const INPUT =
  "rounded-input border border-border-input bg-surface-warm px-3 py-2.5 text-sm outline-none transition focus:border-forest focus:ring-2 focus:ring-soft";

/**
 * Administration des accès (Lot 8) : pour chaque organisation, on rattache des
 * logins aux adresses qu'ils peuvent consulter. Un login **sans adresse
 * rattachée n'a aucune boîte** : l'accès se donne par attribution explicite
 * (l'ancien « propriétaire = toutes les adresses » a été corrigé par la
 * migration 003). C'est aussi ici que Pierre nomme explicitement le premier
 * administrateur d'un hôtel (distinct des droits de consultation).
 */
export default function AdminPage() {
  const { isAdmin, ready } = useAuth();

  const [orgs, setOrgs] = useState([]);
  const [orgId, setOrgId] = useState(null);
  const [access, setAccess] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const loadAccess = useCallback(async (id) => {
    if (!id) return;
    try {
      setError("");
      setAccess(await api.get(`/admin/organizations/${id}/access`));
    } catch (failure) {
      setError(failure?.detail || "Chargement des accès impossible.");
    }
  }, []);

  useEffect(() => {
    if (!ready || !isAdmin) return;
    let active = true;
    api
      .get("/admin/organizations")
      .then((list) => {
        if (!active) return;
        setOrgs(list);
        if (list.length) setOrgId(list[0].id);
      })
      .catch((failure) => {
        if (active) setError(failure?.detail || "Chargement des organisations impossible.");
      });
    return () => {
      active = false;
    };
  }, [ready, isAdmin]);

  useEffect(() => {
    loadAccess(orgId);
  }, [orgId, loadAccess]);

  if (!ready) {
    return <div className="flex h-full items-center justify-center text-muted">Chargement…</div>;
  }
  if (!isAdmin) return <Navigate to="/messagerie" replace />;

  const flash = (message) => {
    setNotice(message);
    window.setTimeout(() => setNotice(""), 3000);
  };

  return (
    <div className="flex h-full flex-col overflow-hidden bg-cream">
      <header className="flex items-center gap-3 border-b border-line bg-white px-6 py-4">
        <span className="flex h-9 w-9 items-center justify-center rounded-full bg-soft text-forest-dark">
          <Icon.Settings size={18} />
        </span>
        <div>
          <h1 className="text-lg font-extrabold tracking-[-0.03em] text-ink">Accès messagerie</h1>
          <p className="text-xs text-muted">
            Rattache chaque login aux adresses qu'il peut consulter.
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

            {access ? (
              <div className="mt-4 flex flex-wrap gap-2">
                {access.mailboxes.length ? (
                  access.mailboxes.map((box) => (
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

          {access ? (
            <>
              <section className="rounded-card border border-line bg-white p-5 shadow-card">
                <h2 className="text-sm font-extrabold text-ink">Logins et accès</h2>
                <p className="mt-1 text-xs text-muted">
                  Aucune adresse cochée = <strong>aucune boîte attribuée</strong>.
                </p>
                <div className="mt-4 flex flex-col divide-y divide-line">
                  {access.users.map((user) => (
                    <UserAccess
                      key={user.id}
                      user={user}
                      mailboxes={access.mailboxes}
                      onSaved={() => {
                        loadAccess(orgId);
                        flash("Accès enregistrés.");
                      }}
                      onError={setError}
                    />
                  ))}
                  {access.users.length === 0 ? (
                    <p className="py-3 text-xs text-muted">Aucun login pour le moment.</p>
                  ) : null}
                </div>
              </section>

              <CreateUser
                orgId={orgId}
                mailboxes={access.mailboxes}
                onCreated={() => {
                  loadAccess(orgId);
                  flash("Login créé.");
                }}
                onError={setError}
              />
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function UserAccess({ user, mailboxes, onSaved, onError }) {
  const [selected, setSelected] = useState(() => new Set(user.mailbox_ids));
  const [role, setRole] = useState(user.org_role || "member");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setSelected(new Set(user.mailbox_ids));
    setRole(user.org_role || "member");
  }, [user.id, user.mailbox_ids, user.org_role]);

  const toggle = (mailboxId) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(mailboxId)) next.delete(mailboxId);
      else next.add(mailboxId);
      return next;
    });
  };

  const save = async () => {
    setBusy(true);
    onError("");
    try {
      await api.put(`/admin/users/${user.id}/mailboxes`, {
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
    <div className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center">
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
      <div className="flex flex-1 flex-wrap gap-2">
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
      <Button variant="ghost" onClick={save} disabled={busy} className="sm:ml-auto">
        {busy ? "…" : "Enregistrer"}
      </Button>
    </div>
  );
}

function CreateUser({ orgId, mailboxes, onCreated, onError }) {
  const [form, setForm] = useState({ full_name: "", email: "", password: "", mailbox_ids: [] });
  const [busy, setBusy] = useState(false);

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
    try {
      await api.post(`/admin/organizations/${orgId}/users`, {
        full_name: form.full_name.trim(),
        email: form.email.trim(),
        password: form.password,
        mailbox_ids: [...form.mailbox_ids].sort((a, b) => a - b),
      });
      setForm({ full_name: "", email: "", password: "", mailbox_ids: [] });
      onCreated();
    } catch (failure) {
      onError(failure?.detail || "Création impossible.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="rounded-card border border-line bg-white p-5 shadow-card">
      <h2 className="flex items-center gap-2 text-sm font-extrabold text-ink">
        <Icon.Plus size={16} /> Nouveau login
      </h2>
      <form className="mt-4 flex flex-col gap-4" onSubmit={submit}>
        <div className="grid gap-4 sm:grid-cols-3">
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
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-bold text-ink">Mot de passe (8 caractères min.)</span>
            <input
              required
              type="password"
              minLength={8}
              value={form.password}
              onChange={(event) => update("password", event.target.value)}
              className={INPUT}
              placeholder="••••••••"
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
            {busy ? "Création…" : "Créer le login"}
          </Button>
        </div>
      </form>
    </section>
  );
}
