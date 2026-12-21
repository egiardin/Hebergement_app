import { useCallback, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { useAuth } from "../auth/AuthProvider.jsx";
import Button from "../components/Button.jsx";
import Logo from "../components/Logo.jsx";
import { api } from "../lib/api.js";

/**
 * Ouverture d'un lien d'invitation (route **publique**) : le jeton est validé,
 * puis le destinataire choisit son mot de passe. L'activation consomme le jeton
 * et crée le compte dans une seule transaction côté serveur ; le lien est à usage
 * unique, expirant, et révocable.
 */
export default function InvitationPage() {
  const { token } = useParams();
  const navigate = useNavigate();
  const { login } = useAuth();

  const [invitation, setInvitation] = useState(null);
  const [state, setState] = useState("loading"); // loading | ready | invalid | done
  const [message, setMessage] = useState("");
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const found = await api.get(`/invitations/${token}`);
      setInvitation(found);
      setFullName(found.full_name || "");
      setState("ready");
    } catch (failure) {
      setMessage(failure?.detail || "Cette invitation n'est pas valable.");
      setState("invalid");
    }
  }, [token]);

  useEffect(() => {
    load();
  }, [load]);

  const submit = async (event) => {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      await api.post(`/invitations/${token}/accept`, {
        password,
        full_name: fullName.trim(),
      });
      // Le mot de passe vient d'être choisi : on ouvre la session tout de suite.
      const user = await login(invitation.email, password);
      navigate(user?.landing || "/", { replace: true });
    } catch (failure) {
      setError(failure?.detail || "Activation impossible. Réessaie.");
      // Jeton consommé / expiré / révoqué entre-temps : on rafraîchit l'état.
      if ([403, 409, 410].includes(failure?.status)) load();
    } finally {
      setBusy(false);
    }
  };

  if (state === "loading") {
    return <Centered>Chargement de ton invitation…</Centered>;
  }

  if (state === "invalid") {
    return (
      <Centered>
        <div className="w-full max-w-[420px] rounded-card border border-line bg-white p-8 shadow-card">
          <Logo size={30} tagline="Invitation" />
          <h1 className="mt-6 text-xl font-extrabold tracking-[-0.03em] text-ink">
            Lien non valable
          </h1>
          <p className="mt-2 text-sm text-muted">{message}</p>
          <Button variant="ghost" className="mt-6 w-full" onClick={() => navigate("/connexion")}>
            Aller à la connexion
          </Button>
        </div>
      </Centered>
    );
  }

  return (
    <Centered>
      <div className="w-full max-w-[420px] rounded-card border border-line bg-white p-8 shadow-card">
        <Logo size={30} tagline="Invitation" />
        <h1 className="mt-6 text-2xl font-extrabold tracking-[-0.045em] text-ink">
          Rejoins {invitation.organization?.name || "ton hôtel"}
          <span className="text-forest">.</span>
        </h1>
        <p className="mt-1 text-sm text-muted">
          Choisis ton mot de passe pour activer ton compte Pierre. Ton adresse reste{" "}
          <strong className="text-ink">{invitation.email}</strong>.
        </p>

        <form className="mt-6 flex flex-col gap-4" onSubmit={submit}>
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-bold text-ink">Nom complet</span>
            <input
              value={fullName}
              onChange={(event) => setFullName(event.target.value)}
              className="rounded-input border border-border-input bg-surface-warm px-3 py-2.5 text-sm outline-none transition focus:border-forest focus:ring-2 focus:ring-soft"
              placeholder="Ton nom"
            />
          </label>

          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-bold text-ink">Mot de passe (8 caractères min.)</span>
            <input
              required
              type="password"
              minLength={8}
              autoComplete="new-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              className="rounded-input border border-border-input bg-surface-warm px-3 py-2.5 text-sm outline-none transition focus:border-forest focus:ring-2 focus:ring-soft"
              placeholder="••••••••"
            />
          </label>

          {error ? (
            <p className="rounded-input border border-status-err-bg bg-status-err-bg px-3 py-2 text-xs font-bold text-status-err">
              {error}
            </p>
          ) : null}

          <Button type="submit" disabled={busy} className="mt-1 w-full">
            {busy ? "Activation…" : "Activer mon compte"}
          </Button>
        </form>
      </div>
    </Centered>
  );
}

function Centered({ children }) {
  return (
    <div className="flex min-h-full items-center justify-center bg-cream px-4 py-10 text-sm text-muted">
      {children}
    </div>
  );
}
