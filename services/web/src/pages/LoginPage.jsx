import { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";

import { useAuth } from "../auth/AuthProvider.jsx";
import Button from "../components/Button.jsx";
import Logo from "../components/Logo.jsx";

/** Destination **interne** sûre : un chemin du site (commence par « / » sans être
 * protocol-relative « // »). Toute autre valeur est ignorée (repli messagerie). */
export function safeInternalPath(value) {
  if (typeof value !== "string") return null;
  if (!value.startsWith("/") || value.startsWith("//")) return null;
  return value;
}

export default function LoginPage() {
  const { user, ready, login, landing } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  // Après connexion : la destination **interne** demandée prime, sinon la
  // première page autorisée renvoyée par le serveur (`landing`), sinon la messagerie.
  const requested = safeInternalPath(location.state?.from);
  const destination = requested || landing || "/messagerie";
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  if (ready && user) return <Navigate to={destination} replace />;

  const onSubmit = async (event) => {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const signedIn = await login(email.trim(), password);
      navigate(requested || signedIn?.landing || "/messagerie", { replace: true });
    } catch (failure) {
      setError(failure?.detail || "Connexion impossible. Réessaie.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-full items-center justify-center bg-cream px-4 py-10">
      <div className="w-full max-w-[420px]">
        <div className="rounded-card border border-line bg-white p-8 shadow-card">
          <Logo size={30} tagline="Messagerie" />

          <h1 className="mt-6 text-2xl font-extrabold tracking-[-0.045em] text-ink">
            Bon retour<span className="text-forest">.</span>
          </h1>
          <p className="mt-1 text-sm text-muted">
            Connecte-toi à ton espace pour retrouver ta messagerie.
          </p>

          <form className="mt-6 flex flex-col gap-4" onSubmit={onSubmit}>
            <label className="flex flex-col gap-1.5">
              <span className="text-xs font-bold text-ink">Adresse e-mail</span>
              <input
                type="email"
                required
                autoComplete="username"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                className="rounded-input border border-border-input bg-surface-warm px-3 py-2.5 text-sm outline-none transition focus:border-forest focus:ring-2 focus:ring-soft"
                placeholder="direction@hotel-a.localhost"
              />
            </label>

            <label className="flex flex-col gap-1.5">
              <span className="text-xs font-bold text-ink">Mot de passe</span>
              <input
                type="password"
                required
                autoComplete="current-password"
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
              {busy ? "Connexion…" : "Se connecter"}
            </Button>
          </form>
        </div>
      </div>
    </div>
  );
}
