import { Navigate, Route, Routes, useLocation } from "react-router-dom";

import { useAuth } from "./auth/AuthProvider.jsx";
import AppShell from "./shell/AppShell.jsx";
import LoginPage from "./pages/LoginPage.jsx";
import InvitationPage from "./pages/InvitationPage.jsx";
import DashboardPage from "./pages/DashboardPage.jsx";
import MailPage from "./pages/MailPage.jsx";
import AdminPage from "./pages/AdminPage.jsx";
import HotelPage from "./pages/HotelPage.jsx";

function Splash() {
  return (
    <div className="flex h-full items-center justify-center text-muted">Chargement…</div>
  );
}

/** Garde de route : redirige vers la connexion si aucun utilisateur, en
 * mémorisant la destination **interne** demandée pour y revenir après connexion. */
function RequireAuth({ children }) {
  const { user, ready } = useAuth();
  const location = useLocation();
  if (!ready) return <Splash />;
  if (!user) {
    return (
      <Navigate
        to="/connexion"
        replace
        state={{ from: `${location.pathname}${location.search}` }}
      />
    );
  }
  return children;
}

/**
 * Garde de **module** : une URL ouverte directement est soumise aux mêmes droits
 * que le menu. Un module non autorisé renvoie vers la première page autorisée
 * (ou l'écran « aucun module »).
 */
function RequireModule({ moduleKey, children }) {
  const { user, ready, modules, landing } = useAuth();
  if (!ready) return <Splash />;
  if (!user) return null;
  if (Array.isArray(modules) && modules.some((module) => module.key === moduleKey)) {
    return children;
  }
  if (landing) return <Navigate to={landing} replace />;
  // Aucun module autorisé : on affiche l'écran dédié plutôt que de boucler.
  return <NoModules />;
}

/** Écran d'arrivée : première page autorisée, sinon message explicite. */
function Landing() {
  const { landing } = useAuth();
  if (landing) return <Navigate to={landing} replace />;
  return <NoModules />;
}

/** Aucun module disponible : écran clair, plutôt qu'une page vide ou une boucle. */
function NoModules() {
  const { user } = useAuth();
  return (
    <div className="flex h-full items-center justify-center bg-cream px-4">
      <div className="max-w-[440px] rounded-card border border-line bg-white p-8 text-center shadow-card">
        <h1 className="text-lg font-extrabold tracking-[-0.03em] text-ink">
          Aucun module disponible
        </h1>
        <p className="mt-2 text-sm text-muted">
          Ton compte {user?.email ? <strong className="text-ink">{user.email}</strong> : null} n'a
          encore accès à aucune brique. Demande à l'administrateur de ton hôtel de t'attribuer des
          droits.
        </p>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/connexion" element={<LoginPage />} />
      {/* Lien d'invitation : route **publique**, le jeton fait office de preuve. */}
      <Route path="/invitation/:token" element={<InvitationPage />} />
      <Route
        path="/"
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route index element={<Landing />} />
        {/* Brique Dashboard : route de premier niveau, sœur de la messagerie.
            Elle vit sa propre vie (aucune dépendance à MailProvider). */}
        <Route
          path="dashboard"
          element={
            <RequireModule moduleKey="dashboard">
              <DashboardPage />
            </RequireModule>
          }
        />
        {/* Une seule route à segments optionnels : MailProvider reste monté,
            donc les brouillons survivent aux changements d'URL. */}
        <Route
          path="messagerie/:mailboxId?/:folderId?"
          element={
            <RequireModule moduleKey="messagerie">
              <MailPage />
            </RequireModule>
          }
        />
        {/* « Gérer mon hôtel » : réservé à l'admin d'hôtel (ou assistance). */}
        <Route
          path="mon-hotel"
          element={
            <RequireModule moduleKey="hotel">
              <HotelPage />
            </RequireModule>
          }
        />
        <Route path="admin" element={<AdminPage />} />
        <Route path="*" element={<Landing />} />
      </Route>
    </Routes>
  );
}
