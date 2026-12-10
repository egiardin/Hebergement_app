import { Navigate, Route, Routes } from "react-router-dom";

import { useAuth } from "./auth/AuthProvider.jsx";
import AppShell from "./shell/AppShell.jsx";
import LoginPage from "./pages/LoginPage.jsx";
import DashboardPage from "./pages/DashboardPage.jsx";
import MailPage from "./pages/MailPage.jsx";
import AdminPage from "./pages/AdminPage.jsx";

function Splash() {
  return (
    <div className="flex h-full items-center justify-center text-muted">Chargement…</div>
  );
}

/** Garde de route : redirige vers la connexion si aucun utilisateur. */
function RequireAuth({ children }) {
  const { user, ready } = useAuth();
  if (!ready) return <Splash />;
  if (!user) return <Navigate to="/connexion" replace />;
  return children;
}

export default function App() {
  return (
    <Routes>
      <Route path="/connexion" element={<LoginPage />} />
      <Route
        path="/"
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route index element={<Navigate to="/messagerie" replace />} />
        {/* Brique Dashboard : route de premier niveau, sœur de la messagerie.
            Elle vit sa propre vie (aucune dépendance à MailProvider). */}
        <Route path="dashboard" element={<DashboardPage />} />
        {/* Une seule route à segments optionnels : MailProvider reste monté,
            donc les brouillons survivent aux changements d'URL. */}
        <Route path="messagerie/:mailboxId?/:folderId?" element={<MailPage />} />
        <Route path="admin" element={<AdminPage />} />
        <Route path="*" element={<Navigate to="/messagerie" replace />} />
      </Route>
    </Routes>
  );
}
