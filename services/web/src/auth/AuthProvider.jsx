import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { ApiError, api, readToken, setUnauthorizedHandler, writeToken } from "../lib/api.js";
import { forgetLocalDrafts } from "../lib/drafts.js";
import { purgeUser } from "../lib/offline.js";
import { forgetSyncStates } from "../lib/sync.js";

const AuthContext = createContext(null);

/**
 * Session utilisateur : jeton JWT + profil `/api/auth/me`.
 *
 * Le profil porte le **contexte** décidé par le serveur : rôle d'hôtel,
 * permissions, modules autorisés et page d'arrivée. Le menu n'en est qu'une
 * représentation. Une révocation (401, compte désactivé, session périmée) purge
 * le jeton et les données locales devenues inaccessibles.
 */
export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [ready, setReady] = useState(false);

  const dropSession = useCallback(() => {
    // Rien ne doit survivre à une session révoquée : cache hors connexion et
    // états de synchronisation de la personne sont effacés du poste.
    setUser((current) => {
      void purgeUser(current?.id ?? null);
      forgetSyncStates(current?.id ?? null);
      forgetLocalDrafts(current?.id ?? null);
      return null;
    });
    writeToken(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(dropSession);
    return () => setUnauthorizedHandler(null);
  }, [dropSession]);

  useEffect(() => {
    let active = true;
    const token = readToken();
    if (!token) {
      setReady(true);
      return () => {
        active = false;
      };
    }
    api
      .get("/auth/me")
      .then((profile) => {
        if (active) setUser(profile);
      })
      .catch(() => {
        if (active) dropSession();
      })
      .finally(() => {
        if (active) setReady(true);
      });
    return () => {
      active = false;
    };
  }, [dropSession]);

  const login = useCallback(async (email, password) => {
    const result = await api.post("/auth/login", { email, password });
    writeToken(result.access_token);
    setUser(result.user);
    return result.user;
  }, []);

  const logout = useCallback(() => dropSession(), [dropSession]);

  const value = useMemo(
    () => ({
      user,
      ready,
      login,
      logout,
      // Le menu et les gardes de route lisent ces droits **renvoyés par le serveur**.
      modules: user?.modules ?? null,
      landing: user?.landing ?? null,
      permissions: user?.permissions ?? [],
      isAdmin: Boolean(user?.platform_admin ?? user?.role === "admin"),
      hotelAdmin: Boolean(user?.hotel_admin),
    }),
    [user, ready, login, logout]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth doit être utilisé dans AuthProvider");
  return context;
}

export { ApiError };
