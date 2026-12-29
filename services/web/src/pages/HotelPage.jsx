import { useCallback, useEffect, useState } from "react";

import { useAuth } from "../auth/AuthProvider.jsx";
import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import MailboxManager from "../components/MailboxManager.jsx";
import { api } from "../lib/api.js";

const INPUT =
  "rounded-input border border-border-input bg-surface-warm px-3 py-2.5 text-sm outline-none transition focus:border-forest focus:ring-2 focus:ring-soft";
const CARD = "rounded-card border border-line bg-white p-5 shadow-card";

const STATE_LABELS = {
  pending: "En attente",
  consumed: "Utilisée",
  revoked: "Révoquée",
  expired: "Expirée",
};

/** Vignette de choix (permission ou boîte) : même style que les cases de l'admin. */
function Choice({ checked, label, onToggle }) {
  return (
    <label
      className={`flex cursor-pointer items-center gap-2 rounded-input border px-3 py-1.5 text-xs font-bold transition ${
        checked
          ? "border-forest bg-soft text-forest-dark"
          : "border-line bg-white text-muted hover:border-forest"
      }`}
    >
      <input type="checkbox" className="accent-forest" checked={checked} onChange={onToggle} />
      {label}
    </label>
  );
}

/**
 * « Gérer mon hôtel » — l'admin de l'établissement invite, règle les droits et
 * révoque les accès, **borné à son seul hôtel**. L'admin Pierre (ou une
 * assistance) choisit explicitement l'hôtel à administrer. Le serveur renvoie la
 * vue complète (collaborateurs, invitations, catalogue, journal) : cette page
 * n'est qu'une représentation fidèle de ces droits.
 */
export default function HotelPage() {
  const { isAdmin } = useAuth();
  const [orgs, setOrgs] = useState([]);
  const [orgId, setOrgId] = useState(null);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const flash = (message) => {
    setNotice(message);
    window.setTimeout(() => setNotice(""), 3000);
  };

  // Admin Pierre : l'hôtel n'est pas déduit de sa session, il le choisit.
  useEffect(() => {
    if (!isAdmin) return undefined;
    let active = true;
    api
      .get("/admin/organizations")
      .then((list) => {
        if (!active) return;
        setOrgs(list);
        if (list.length) setOrgId(list[0].id);
      })
      .catch((failure) => {
        if (active) setError(failure?.detail || "Chargement des hôtels impossible.");
      });
    return () => {
      active = false;
    };
  }, [isAdmin]);

  const load = useCallback(async () => {
    if (isAdmin && !orgId) return;
    try {
      setError("");
      setData(await api.get(isAdmin ? `/hotel?org_id=${orgId}` : "/hotel"));
    } catch (failure) {
      setError(failure?.detail || "Chargement de l'hôtel impossible.");
    }
  }, [isAdmin, orgId]);

  useEffect(() => {
    load();
  }, [load]);

  const refresh = () => {
    load();
  };

  return (
    <div className="flex h-full flex-col overflow-hidden bg-cream">
      <header className="flex items-center gap-3 border-b border-line bg-white px-6 py-4">
        <span className="flex h-9 w-9 items-center justify-center rounded-full bg-soft text-forest-dark">
          <Icon.Settings size={18} />
        </span>
        <div className="min-w-0">
          <h1 className="truncate text-lg font-extrabold tracking-[-0.03em] text-ink">
            {data?.organization?.name || "Gérer mon hôtel"}
          </h1>
          <p className="truncate text-xs text-muted">
            Invite les collaborateurs, règle leurs droits et révoque les accès.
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

          {isAdmin ? (
            <section className={CARD}>
              <label className="flex flex-col gap-1.5">
                <span className="pierre-eyebrow text-muted">Hôtel administré</span>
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
            </section>
          ) : null}

          {data ? (
            <>
              <Members
                data={data}
                orgId={isAdmin ? orgId : null}
                onChanged={(message) => {
                  refresh();
                  if (message) flash(message);
                }}
                onError={setError}
              />
              <MailboxManager
                key={isAdmin ? `org-${orgId}` : "self"}
                collectionPath="/hotel/mailboxes"
                scopeQuery={isAdmin ? `?org_id=${orgId}` : ""}
                onChanged={(message) => {
                  refresh();
                  if (message) flash(message);
                }}
                onError={setError}
              />
              <Invitations data={data} orgId={isAdmin ? orgId : null} onChanged={refresh} onError={setError} />
              <Journal events={data.audit} />
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function Members({ data, orgId, onChanged, onError }) {
  const mailboxes = data.mailboxes || [];
  return (
    <section className={CARD}>
      <h2 className="text-sm font-extrabold text-ink">Collaborateurs</h2>
      <p className="mt-1 text-xs text-muted">
        Le rôle d'administration de l'hôtel se distingue des droits de lecture et de
        consultation des boîtes : il est désigné par l'administration Pierre.
      </p>
      {!mailboxes.length ? (
        <p className="mt-3 rounded-input border border-line bg-cream px-3 py-2 text-xs font-bold text-muted">
          Aucune boîte attribuée : cet hôtel n'a encore aucune adresse à confier.
        </p>
      ) : null}
      <div className="mt-4 flex flex-col divide-y divide-line">
        {data.members.map((member) => (
          <MemberRow
            key={member.id}
            member={member}
            mailboxes={mailboxes}
            catalog={data.catalog}
            isSelf={member.id === data.actor.id}
            orgId={orgId}
            onChanged={onChanged}
            onError={onError}
          />
        ))}
        {!data.members.length ? (
          <p className="py-3 text-xs text-muted">Aucun collaborateur pour le moment.</p>
        ) : null}
      </div>
    </section>
  );
}

function MemberRow({ member, mailboxes, catalog, isSelf, orgId, onChanged, onError }) {
  const [permissions, setPermissions] = useState(() => new Set(member.permissions));
  const [boxes, setBoxes] = useState(() => new Set(member.mailbox_ids));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setPermissions(new Set(member.permissions));
    setBoxes(new Set(member.mailbox_ids));
  }, [member.id, member.permissions, member.mailbox_ids]);

  const isHotelAdmin = member.org_role === "admin";
  const disabled = member.status === "disabled";

  // Admin Pierre : l'hôtel administré n'est pas déduit de sa session, il est
  // transmis explicitement au serveur (contrôle `hotel_scope`).
  const query = orgId ? `?org_id=${orgId}` : "";

  const togglePermission = (key) => {
    setPermissions((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const toggleBox = (id) => {
    setBoxes((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const save = async () => {
    setBusy(true);
    onError("");
    try {
      await api.put(`/hotel/members/${member.id}/access${query}`, {
        permissions: [...permissions].sort(),
        mailbox_ids: [...boxes].sort((a, b) => a - b),
      });
      onChanged("Droits enregistrés.");
    } catch (failure) {
      onError(failure?.detail || "Enregistrement impossible.");
    } finally {
      setBusy(false);
    }
  };

  const toggleStatus = async () => {
    setBusy(true);
    onError("");
    try {
      const action = disabled ? "enable" : "disable";
      await api.post(`/hotel/members/${member.id}/${action}${query}`);
      onChanged(disabled ? "Accès réactivé." : "Accès révoqué.");
    } catch (failure) {
      onError(failure?.detail || "Action impossible.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-3 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-bold text-ink">{member.full_name || member.email}</p>
          <p className="truncate text-xs text-muted">{member.email}</p>
        </div>
        {isHotelAdmin ? (
          <span className="rounded-full bg-soft px-2.5 py-1 text-[11px] font-bold text-forest-dark">
            Admin d'hôtel
          </span>
        ) : null}
        {isSelf ? (
          <span className="rounded-full border border-line px-2.5 py-1 text-[11px] font-bold text-muted">
            Toi
          </span>
        ) : null}
        {disabled ? (
          <span className="rounded-full bg-status-err-bg px-2.5 py-1 text-[11px] font-bold text-status-err">
            Révoqué
          </span>
        ) : null}
      </div>

      {isHotelAdmin ? (
        <p className="text-xs text-muted">
          Les droits d'un administrateur d'hôtel relèvent de l'administration Pierre.
        </p>
      ) : (
        <>
          <div>
            <span className="text-xs font-bold text-ink">Droits</span>
            <div className="mt-2 flex flex-wrap gap-2">
              {catalog.map((permission) => (
                <Choice
                  key={permission.key}
                  checked={permissions.has(permission.key)}
                  label={permission.label}
                  onToggle={() => togglePermission(permission.key)}
                />
              ))}
            </div>
          </div>

          <div>
            <span className="text-xs font-bold text-ink">Boîtes attribuées</span>
            <div className="mt-2 flex flex-wrap gap-2">
              {mailboxes.map((box) => (
                <Choice
                  key={box.id}
                  checked={boxes.has(box.id)}
                  label={box.address}
                  onToggle={() => toggleBox(box.id)}
                />
              ))}
            </div>
            {!boxes.size ? (
              <p className="mt-2 text-xs font-bold text-muted">Aucune boîte attribuée.</p>
            ) : null}
          </div>
        </>
      )}

      {!isSelf && !isHotelAdmin ? (
        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" onClick={save} disabled={busy || disabled}>
            {busy ? "…" : "Enregistrer les droits"}
          </Button>
          <Button variant="quiet" onClick={toggleStatus} disabled={busy}>
            {disabled ? "Réactiver l'accès" : "Révoquer l'accès"}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function Invitations({ data, orgId, onChanged, onError }) {
  const mailboxes = data.mailboxes || [];
  const [form, setForm] = useState({
    email: "",
    full_name: "",
    permissions: new Set(),
    mailbox_ids: new Set(),
  });
  const [busy, setBusy] = useState(false);
  const [delivery, setDelivery] = useState(null);

  const update = (field, value) => setForm((current) => ({ ...current, [field]: value }));
  const toggle = (field, value) =>
    setForm((current) => {
      const next = new Set(current[field]);
      if (next.has(value)) next.delete(value);
      else next.add(value);
      return { ...current, [field]: next };
    });

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    setDelivery(null);
    onError("");
    try {
      const query = orgId ? `?org_id=${orgId}` : "";
      const created = await api.post(`/hotel/invitations${query}`, {
        email: form.email.trim(),
        full_name: form.full_name.trim(),
        permissions: [...form.permissions].sort(),
        mailbox_ids: [...form.mailbox_ids].sort((a, b) => a - b),
      });
      // Un échec d'envoi n'annule pas l'invitation : l'état est affiché fidèlement
      // et une relance reste possible sur la même invitation.
      setDelivery(created.delivery);
      setForm({ email: "", full_name: "", permissions: new Set(), mailbox_ids: new Set() });
      onChanged();
    } catch (failure) {
      onError(failure?.detail || "Invitation impossible.");
    } finally {
      setBusy(false);
    }
  };

  const act = async (invitation, action) => {
    setBusy(true);
    onError("");
    try {
      const query = orgId ? `?org_id=${orgId}` : "";
      const result = await api.post(`/hotel/invitations/${invitation.id}/${action}${query}`);
      if (result?.delivery) setDelivery(result.delivery);
      onChanged();
    } catch (failure) {
      onError(failure?.detail || "Action impossible.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={CARD}>
      <h2 className="text-sm font-extrabold text-ink">Invitations</h2>
      <p className="mt-1 text-xs text-muted">
        Une invitation lie une adresse déjà utilisée par la personne à son hôtel et à ses
        droits. Le lien est à usage unique et expire.
      </p>

      <form className="mt-4 flex flex-col gap-4" onSubmit={submit}>
        <div className="grid gap-4 sm:grid-cols-2">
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
            <span className="text-xs font-bold text-ink">Nom complet</span>
            <input
              value={form.full_name}
              onChange={(event) => update("full_name", event.target.value)}
              className={INPUT}
              placeholder="Luca"
            />
          </label>
        </div>

        <div>
          <span className="text-xs font-bold text-ink">Droits à l'activation</span>
          <div className="mt-2 flex flex-wrap gap-2">
            {data.catalog.map((permission) => (
              <Choice
                key={permission.key}
                checked={form.permissions.has(permission.key)}
                label={permission.label}
                onToggle={() => toggle("permissions", permission.key)}
              />
            ))}
          </div>
        </div>

        <div>
          <span className="text-xs font-bold text-ink">Boîtes attribuées</span>
          <div className="mt-2 flex flex-wrap gap-2">
            {mailboxes.length ? (
              mailboxes.map((box) => (
                <Choice
                  key={box.id}
                  checked={form.mailbox_ids.has(box.id)}
                  label={box.address}
                  onToggle={() => toggle("mailbox_ids", box.id)}
                />
              ))
            ) : (
              <p className="text-xs font-bold text-muted">Aucune boîte attribuée.</p>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={busy}>
            {busy ? "Envoi…" : "Envoyer l'invitation"}
          </Button>
          {delivery ? (
            <span
              className={`text-xs font-bold ${
                delivery.status === "failed" ? "text-status-err" : "text-status-ok"
              }`}
            >
              {delivery.status === "failed"
                ? `Envoi en échec (${delivery.error || "canal indisponible"}) — tu peux relancer.`
                : `Invitation ${delivery.status === "sent" ? "envoyée" : "déposée dans la boîte de capture"}.`}
            </span>
          ) : null}
        </div>
      </form>

      <div className="mt-5 flex flex-col divide-y divide-line border-t border-line">
        {(data.invitations || []).map((invitation) => (
          <div key={invitation.id} className="flex flex-wrap items-center gap-3 py-3">
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-bold text-ink">
                {invitation.full_name || invitation.email}
              </p>
              <p className="truncate text-xs text-muted">{invitation.email}</p>
            </div>
            <span className="rounded-full border border-line px-2.5 py-1 text-[11px] font-bold text-muted">
              {STATE_LABELS[invitation.state] || invitation.state}
            </span>
            {invitation.state === "pending" ? (
              <>
                <Button variant="ghost" onClick={() => act(invitation, "resend")} disabled={busy}>
                  Relancer
                </Button>
                <Button variant="quiet" onClick={() => act(invitation, "revoke")} disabled={busy}>
                  Révoquer
                </Button>
              </>
            ) : null}
          </div>
        ))}
        {!(data.invitations || []).length ? (
          <p className="py-3 text-xs text-muted">Aucune invitation en cours.</p>
        ) : null}
      </div>
    </section>
  );
}

function Journal({ events }) {
  if (!events || !events.length) return null;
  return (
    <section className={CARD}>
      <h2 className="text-sm font-extrabold text-ink">Journal des accès</h2>
      <div className="mt-3 flex flex-col divide-y divide-line">
        {events.map((event) => (
          <div key={event.id} className="flex flex-wrap items-center gap-2 py-2 text-xs">
            <span className="font-bold text-ink">{event.action}</span>
            <span className="text-muted">{event.actor_email || "—"}</span>
            <span className="ml-auto text-muted">
              {event.created_at ? new Date(event.created_at).toLocaleString("fr-FR") : ""}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}
