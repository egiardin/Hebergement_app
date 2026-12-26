import { useRef, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";

import { useAuth } from "../auth/AuthProvider.jsx";
import ErrorBoundary from "../components/ErrorBoundary.jsx";
import Icon from "../components/Icon.jsx";
import Logo from "../components/Logo.jsx";
import Avatar from "../components/Avatar.jsx";
import { useFocusScope } from "../lib/focus.js";

/**
 * Habillage d'un module : libellé et icône pour une **clé** renvoyée par le
 * serveur (`user.modules[].key`). Le serveur décide de la **liste** ; l'interface
 * ne fait ici que l'habiller. Une clé inconnue (module non encore livré côté
 * front) est simplement ignorée : le menu n'est qu'une représentation des droits.
 */
const MODULE_META = {
  dashboard: { label: "Tableau de bord", Icon: Icon.Panel },
  messagerie: { label: "Messagerie", Icon: Icon.Inbox },
  hotel: { label: "Gérer mon hôtel", Icon: Icon.Settings },
};

/**
 * Destinations de premier niveau : dérivées des modules **autorisés par le
 * serveur** (`user.modules`). Tant que le profil n'est pas chargé (`modules`
 * nul), on retombe sur les deux briques historiques pour ne pas faire clignoter
 * le menu.
 */
const DEFAULT_DESTINATIONS = [
  { to: "/dashboard", label: "Tableau de bord", Icon: Icon.Panel },
  { to: "/messagerie", label: "Messagerie", Icon: Icon.Inbox },
];

export function destinationsFromModules(modules) {
  if (!Array.isArray(modules)) return DEFAULT_DESTINATIONS;
  return modules
    .filter((module) => MODULE_META[module.key])
    .map((module) => ({ to: module.path, ...MODULE_META[module.key] }));
}

function SidebarLink({ to, label, Icon: Component }) {
  return (
    <NavLink
      to={to}
      className={({ isActive }) =>
        `flex items-center gap-3 rounded-input px-3 py-2.5 text-sm font-bold transition ${
          isActive ? "bg-soft text-forest-dark" : "text-muted hover:bg-cream hover:text-ink"
        }`
      }
    >
      <Component />
      {label}
    </NavLink>
  );
}

/** Contenu partagé entre la colonne fixe (grand écran) et le tiroir (petit écran). */
function SidebarContent({ onNavigate }) {
  const { user, logout, isAdmin, modules } = useAuth();
  const navigate = useNavigate();
  const destinations = destinationsFromModules(modules);

  const onLogout = () => {
    logout();
    navigate("/connexion", { replace: true });
  };

  return (
    <>
      <div className="px-4 py-5">
        <Logo size={24} tagline={user?.org_name || "Workspace"} />
      </div>

      <nav className="flex flex-col gap-1 px-2" onClick={onNavigate}>
        {destinations.map((item) => (
          <SidebarLink key={item.to} {...item} />
        ))}
        {isAdmin ? (
          <>
            <div className="mt-2 px-3 py-2 text-[11px] font-bold uppercase tracking-[1.8px] text-muted">
              Administration
            </div>
            <SidebarLink to="/admin" label="Accès messagerie" Icon={Icon.User} />
          </>
        ) : null}
      </nav>

      <div className="mt-auto border-t border-line p-3">
        <div className="flex items-center gap-3">
          <Avatar person={{ name: user?.full_name, email: user?.email }} color="#252722" size="md" />
          <div className="min-w-0">
            <p className="truncate text-sm font-bold text-ink">{user?.full_name}</p>
            <p className="truncate text-xs text-muted">{user?.email}</p>
          </div>
        </div>
        <button
          type="button"
          onClick={onLogout}
          className="mt-3 w-full rounded-input px-3 py-2 text-left text-xs font-bold text-muted transition hover:bg-white hover:text-forest-dark"
        >
          Se déconnecter
        </button>
      </div>
    </>
  );
}

/**
 * Cadre applicatif : **première** barre latérale (sélecteur de brique), puis le
 * contenu de la brique active. La brique garde sa propre navigation : la
 * messagerie affiche la sienne en colonne voisine (voir `MailPage`).
 */
export default function AppShell() {
  const [navOpen, setNavOpen] = useState(false);
  const drawerRef = useRef(null);
  const location = useLocation();
  // Clé de **module** : premier segment de route (`/dashboard`, `/messagerie`,
  // `/admin`). La protection d'erreur se réarme au changement de module, mais
  // **pas** au sein d'un même module : les brouillons ouverts de la messagerie
  // survivent au changement de dossier (l'`Outlet` n'est plus remonté).
  const moduleKey = location.pathname.split("/")[1] || "";
  // Tiroir mobile : focus maintenu dedans, « Échap » referme, retour au déclencheur (T19).
  useFocusScope(navOpen, drawerRef, () => setNavOpen(false), { trap: true });

  return (
    <div className="flex h-full flex-col overflow-hidden bg-white lg:flex-row">
      <header className="flex items-center gap-3 border-b border-line px-4 py-3 lg:hidden">
        <button
          type="button"
          onClick={() => setNavOpen(true)}
          aria-label="Ouvrir le menu"
          className="flex h-9 w-9 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
        >
          <Icon.Menu size={20} />
        </button>
        <Logo size={22} tagline="Workspace" />
      </header>

      {navOpen ? (
        <div
          className="fixed inset-0 z-40 bg-ink/30 lg:hidden"
          onClick={() => setNavOpen(false)}
          aria-hidden="true"
        />
      ) : null}

      <aside
        ref={drawerRef}
        aria-label="Navigation du Workspace"
        className={`fixed inset-y-0 left-0 z-50 flex w-[208px] flex-none flex-col border-r border-line bg-cream transition-transform duration-200 lg:static lg:z-auto lg:translate-x-0 lg:transition-none ${
          navOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <SidebarContent onNavigate={() => setNavOpen(false)} />
      </aside>

      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* Chaque **module** est protégé pour son propre rendu : une panne de la
            messagerie n'affecte pas le dashboard, et la barre latérale (au-dessus
            de cette zone) reste toujours accessible. La clé ne change qu'au
            changement de module : à l'intérieur d'un module (changement de
            dossier), l'`Outlet` est préservé et l'état local survit. */}
        <ErrorBoundary key={moduleKey}>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
  );
}
