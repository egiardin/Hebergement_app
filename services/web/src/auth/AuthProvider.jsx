import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import {
  ApiError,
  api,
  currentToken,
  readToken,
  setSessionToken,
  setUnauthorizedHandler,
  writeToken,
} from "../lib/api.js";
import { forgetLocalDrafts } from "../lib/drafts.js";
import { purgeUser } from "../lib/offline.js";
import { forgetSyncStates } from "../lib/sync.js";

const AuthContext = createContext(null);

/** Délai maximal d'un `setTimeout` (borne 32 bits) : au-delà, on réarme. */
const MAX_TIMER_MS = 2 ** 31 - 1;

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
  // Jeton de la session **affichée dans cet onglet**. Le jeton partagé du poste
  // (`localStorage`) peut avoir été remplacé par une **autre** session : un autre
  // onglet du même profil, un autre compte, ou une reconnexion avec un nouveau
  // jeton. Le minuteur d'échéance et le gestionnaire de 401 ne doivent alors
  // fermer que **cette** session, sans effacer le jeton ni les données locales de
  // l'autre — sinon l'onglet A, en expirant, éteindrait l'onglet B.
  const sessionTokenRef = useRef(null);

  const dropSession = useCallback(() => {
    const mine = sessionTokenRef.current;
    // Une autre session a pris la relève : le jeton partagé ne nous appartient
    // plus. On ferme l'onglet (la conversation à l'écran disparaît) **sans**
    // écraser le jeton de l'autre session ni purger les données qu'elle utilise.
    // On garde aussi le jeton de session lié côté transport : les requêtes de cet
    // onglet restent **bloquées** au lieu de partir sous l'identité de l'autre.
    if (mine && readToken() !== mine) {
      setUser(null);
      return;
    }
    // Rien ne doit survivre à une session révoquée : cache hors connexion et
    // états de synchronisation de la personne sont effacés du poste.
    setUser((current) => {
      void purgeUser(current?.id ?? null);
      forgetSyncStates(current?.id ?? null);
      forgetLocalDrafts(current?.id ?? null);
      return null;
    });
    writeToken(null);
    sessionTokenRef.current = null;
    setSessionToken(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(dropSession);
    return () => setUnauthorizedHandler(null);
  }, [dropSession]);

  // Détection **immédiate** du remplacement de la session du poste, **avant** toute
  // échéance : un autre onglet (ou une reconnexion avec un nouveau jeton) écrit dans
  // `localStorage`. L'événement `storage` n'est reçu que par les **autres** onglets,
  // ce qui verrouille l'onglet affiché (conversations masquées, retour à la
  // connexion) dès le remplacement, sans requête ni 401 ; le jeton et les données
  // de l'autre session sont préservés. La reprise d'un onglet en arrière-plan (dont
  // les minuteries sont ralenties) revérifie la session avant la moindre requête.
  useEffect(() => {
    const checkReplaced = () => {
      const mine = sessionTokenRef.current;
      if (mine && readToken() !== mine) dropSession();
    };
    const onStorage = () => checkReplaced();
    const onResume = () => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      checkReplaced();
    };
    window.addEventListener("storage", onStorage);
    document.addEventListener("visibilitychange", onResume);
    window.addEventListener("focus", onResume);
    return () => {
      window.removeEventListener("storage", onStorage);
      document.removeEventListener("visibilitychange", onResume);
      window.removeEventListener("focus", onResume);
    };
  }, [dropSession]);

  // Échéance d'accès **locale** : un collaborateur externe est déconnecté à sa
  // date de fin, **même hors connexion et sans réponse 401** — la session ouverte
  // est purgée (jeton + cache local) et la conversation à l'écran disparaît
  // (garde de route → connexion). Au **retour de l'onglet** (minuteurs ralentis en
  // arrière-plan), l'échéance est réévaluée immédiatement. Les comptes **sans
  // échéance** (`access_expires_at` nul) ne sont jamais concernés.
  const expiresAt = user?.access_expires_at ? Date.parse(user.access_expires_at) : null;
  useEffect(() => {
    if (expiresAt === null || Number.isNaN(expiresAt)) return undefined;
    let timer = null;
    const tick = () => {
      const remaining = expiresAt - Date.now();
      if (remaining <= 0) {
        dropSession();
        return;
      }
      timer = window.setTimeout(tick, Math.min(remaining, MAX_TIMER_MS));
    };
    tick();
    // Reprise d'un onglet laissé en arrière-plan : on recalcule sans attendre.
    const onResume = () => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      window.clearTimeout(timer);
      tick();
    };
    document.addEventListener("visibilitychange", onResume);
    window.addEventListener("focus", onResume);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onResume);
      window.removeEventListener("focus", onResume);
    };
  }, [expiresAt, dropSession]);

  useEffect(() => {
    let active = true;
    const token = readToken();
    if (!token) {
      setReady(true);
      return () => {
        active = false;
      };
    }
    // La session de cet onglet est celle du jeton lu au démarrage : on la lie au
    // transport pour que les requêtes ne partent jamais sous une autre identité.
    sessionTokenRef.current = token;
    setSessionToken(token);
    api
      .get("/auth/me")
      .then((profile) => {
        // La réponse n'est appliquée que si la session qui a lancé l'appel est
        // **toujours active**. Si l'onglet a été verrouillé (session remplacée) ou
        // qu'une nouvelle session a démarré pendant l'appel, la réponse tardive est
        // ignorée : l'ancien profil ne réapparaît pas par-dessus l'écran de connexion.
        if (active && currentToken() === token) setUser(profile);
      })
      .catch(() => {
        // Échec tardif ignoré lui aussi : seule la session qui a lancé l'appel peut
        // être fermée par son propre échec (une session remplacée ou nouvelle n'est
        // pas déconnectée par l'échec de l'ancienne).
        if (active && currentToken() === token) dropSession();
      })
      .finally(() => {
        if (active) setReady(true);
      });
    return () => {
      active = false;
    };
  }, [dropSession]);

  const login = useCallback(async (email, password) => {
    // Connexion **anonyme** : ne joint ni le jeton de l'ancienne session (remplacée)
    // ni celui d'une autre session, et n'est **jamais** bloquée par le remplacement
    // (sinon un onglet verrouillé ne pourrait plus se reconnecter). Tant qu'elle
    // n'a pas réussi, les requêtes protégées de cet onglet restent bloquées ; un
    // échec laisse la session d'un autre onglet intacte (aucun 401 signalé).
    const result = await api.post("/auth/login", { email, password }, { anonymous: true });
    writeToken(result.access_token);
    // La session affichée dans cet onglet est désormais portée par ce jeton : les
    // autres onglets dont la session vient d'être remplacée se verrouillent.
    sessionTokenRef.current = result.access_token;
    setSessionToken(result.access_token);
    setUser(result.user);
    return result.user;
  }, []);

  const logout = useCallback(() => dropSession(), [dropSession]);

  /**
   * Relit le profil `/auth/me` : les droits (modules, arrivée, permissions)
   * peuvent changer **en cours de session** (un onglet retiré, un rattachement
   * ajouté). On n'écrase jamais une session déjà fermée (déconnexion
   * concurrente) et on conserve l'objet courant si le profil est identique, pour
   * ne pas relancer les rendus inutilement lors des relectures périodiques.
   */
  const refreshUser = useCallback(async () => {
    // Jeton **au départ** de la lecture : si une autre personne se connecte (ou
    // si la session est fermée) pendant l'appel, le jeton actif change et la
    // réponse tardive ne doit pas écraser le profil de la session en cours.
    const token = readToken();
    const profile = await api.get("/auth/me");
    if (readToken() !== token) return profile;
    setUser((current) => {
      if (!current) return current;
      return JSON.stringify(current) === JSON.stringify(profile) ? current : profile;
    });
    return profile;
  }, []);

  const value = useMemo(
    () => ({
      user,
      ready,
      login,
      logout,
      refreshUser,
      // Le menu et les gardes de route lisent ces droits **renvoyés par le serveur**.
      modules: user?.modules ?? null,
      landing: user?.landing ?? null,
      permissions: user?.permissions ?? [],
      isAdmin: Boolean(user?.platform_admin ?? user?.role === "admin"),
      hotelAdmin: Boolean(user?.hotel_admin),
    }),
    [user, ready, login, logout, refreshUser]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth doit être utilisé dans AuthProvider");
  return context;
}

export { ApiError };
