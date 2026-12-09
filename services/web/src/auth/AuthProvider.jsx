import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { ApiError, api, readToken, writeToken } from "../lib/api.js";
import { purgeUser } from "../lib/offline.js";
import { forgetSyncStates } from "../lib/sync.js";

const AuthContext = createContext(null);

/**
 * Session utilisateur : jeton JWT + profil `/api/auth/me`.
 * Le jeton est conservé dans le stockage local ; au montage, on revalide le profil.
 */
export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [ready, setReady] = useState(false);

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
        if (active) writeToken(null);
      })
      .finally(() => {
        if (active) setReady(true);
      });
    return () => {
      active = false;
    };
  }, []);

  const login = useCallback(async (email, password) => {
    const result = await api.post("/auth/login", { email, password });
    writeToken(result.access_token);
    setUser(result.user);
    return result.user;
  }, []);

  const logout = useCallback(() => {
    // Rien ne doit survivre à la session : le cache hors connexion (T18) et les
    // états de synchronisation de l'utilisateur sont effacés du poste.
    void purgeUser(user?.id ?? null);
    forgetSyncStates(user?.id ?? null);
    writeToken(null);
    setUser(null);
  }, [user]);

  const value = useMemo(
    () => ({ user, ready, login, logout, isAdmin: user?.role === "admin" }),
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
