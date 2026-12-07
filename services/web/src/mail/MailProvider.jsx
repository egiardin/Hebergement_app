import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api } from "../lib/api.js";

const MailContext = createContext(null);

const PAGE_SIZE = 30;
let composeSeed = 0;

function emptyCompose(mailboxId) {
  composeSeed += 1;
  return {
    id: `compose-${composeSeed}`,
    mailboxId,
    to: "",
    cc: "",
    bcc: "",
    showCc: false,
    subject: "",
    htmlBody: "",
    inReplyTo: null,
    draftId: null,
    attachments: [],
    status: "idle",
    error: "",
    minimized: false,
    maximized: false,
  };
}

/** Décode un paramètre d'URL sans jamais lever d'exception. */
function decodeParam(value) {
  if (!value) return null;
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/** « all » ou un identifiant numérique ; tout le reste est invalide. */
function mailboxFromParam(value) {
  if (!value) return null;
  if (value === "all") return "all";
  return /^[1-9][0-9]*$/.test(value) ? Number(value) : null;
}

/**
 * Source de vérité du webmail. La navigation (compte, dossier, conversation,
 * recherche, page) vit dans l'URL : le bouton retour, les liens profonds et le
 * rechargement fonctionnent, tandis que les données restent chargées ici.
 */
export function MailProvider({ children }) {
  const navigate = useNavigate();
  const location = useLocation();
  const params = useParams();
  const [searchParams] = useSearchParams();

  const [accounts, setAccounts] = useState([]);
  const [folders, setFolders] = useState([]);
  const [threads, setThreads] = useState({ total: 0, items: [] });
  const [loadingThreads, setLoadingThreads] = useState(false);
  const [activeThread, setActiveThread] = useState(null);
  const [loadingThread, setLoadingThread] = useState(false);
  const [error, setError] = useState("");
  const [composes, setComposes] = useState([]);
  const [reloadToken, setReloadToken] = useState(0);
  const accountsRequested = useRef(false);

  // --- Navigation dérivée de l'URL -----------------------------------------
  const mailboxParam = params.mailboxId || null;
  const activeMailboxId = mailboxFromParam(mailboxParam);
  const activeFolderId = decodeParam(params.folderId);
  const query = searchParams.get("q") || "";
  const threadParam = searchParams.get("thread") || null;
  const page = Math.max(1, Number(searchParams.get("page")) || 1);

  const mailboxSegment = activeMailboxId === "all" ? "all" : String(activeMailboxId);

  /** Réécrit les paramètres de recherche en conservant le chemin courant. */
  const updateSearch = useCallback(
    (patch, options = {}) => {
      const next = new URLSearchParams(location.search);
      Object.entries(patch).forEach(([key, value]) => {
        if (value === null || value === undefined || value === "") next.delete(key);
        else next.set(key, String(value));
      });
      const search = next.toString();
      navigate(
        { pathname: location.pathname, search: search ? `?${search}` : "" },
        options
      );
    },
    [location.pathname, location.search, navigate]
  );

  // --- Chargement initial des comptes --------------------------------------
  useEffect(() => {
    if (accountsRequested.current) return undefined;
    accountsRequested.current = true;
    let active = true;
    (async () => {
      try {
        const list = await api.get("/mail/accounts");
        if (active) setAccounts(list);
      } catch (failure) {
        if (active) setError(failure?.detail || "Impossible de charger les comptes.");
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  // Sans boîte dans l'URL : on bascule sur la boîte par défaut.
  useEffect(() => {
    if (mailboxParam || !accounts.length) return;
    const preferred = accounts.find((box) => box.is_default) || accounts[0];
    navigate(`/messagerie/${preferred.id}`, { replace: true });
  }, [accounts, mailboxParam, navigate]);

  // Dossiers de la boîte sélectionnée.
  useEffect(() => {
    if (activeMailboxId === null) {
      setFolders([]);
      return undefined;
    }
    let active = true;
    setFolders([]);
    (async () => {
      try {
        const list = await api.get(`/mail/folders?mailbox_id=${activeMailboxId}`);
        if (active) setFolders(list);
      } catch (failure) {
        if (active) setError(failure?.detail || "Impossible de charger les dossiers.");
      }
    })();
    return () => {
      active = false;
    };
  }, [activeMailboxId]);

  // Sans dossier dans l'URL : on ouvre la boîte de réception (ou le premier dossier).
  useEffect(() => {
    if (activeMailboxId === null || activeFolderId || !folders.length) return;
    const inbox = folders.find((folder) => folder.role === "inbox") || folders[0];
    if (!inbox) return;
    navigate(`/messagerie/${mailboxSegment}/${encodeURIComponent(inbox.id)}`, {
      replace: true,
    });
  }, [activeMailboxId, activeFolderId, folders, mailboxSegment, navigate]);

  // Conversations de la portée courante.
  useEffect(() => {
    if (activeMailboxId === null || !activeFolderId) return undefined;
    let active = true;
    (async () => {
      setLoadingThreads(true);
      setError("");
      try {
        const search = new URLSearchParams({
          mailbox_id: String(activeMailboxId),
          folder_id: activeFolderId,
          page: String(page),
          limit: String(PAGE_SIZE),
        });
        if (query.trim()) search.set("q", query.trim());
        const result = await api.get(`/mail/threads?${search.toString()}`);
        if (active) setThreads(result);
      } catch (failure) {
        if (active) setError(failure?.detail || "Impossible de charger les conversations.");
      } finally {
        if (active) setLoadingThreads(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [activeMailboxId, activeFolderId, query, page, reloadToken]);

  // Conversation ouverte : détail, puis marquage lu du premier message non lu.
  useEffect(() => {
    if (!threadParam || activeMailboxId === null) {
      setActiveThread(null);
      return undefined;
    }
    let active = true;
    (async () => {
      setLoadingThread(true);
      setError("");
      try {
        const detail = await api.get(
          `/mail/threads/${encodeURIComponent(threadParam)}?mailbox_id=${activeMailboxId}`
        );
        if (!active) return;
        setActiveThread(detail);
        const unread = detail.messages.find((message) => message.is_unread);
        if (unread) {
          await api
            .patch(`/mail/messages/${encodeURIComponent(unread.id)}`, {
              mailbox_id: activeMailboxId,
              is_unread: false,
            })
            .catch(() => {});
          if (!active) return;
          setActiveThread((current) =>
            current && current.thread_id === detail.thread_id
              ? {
                  ...current,
                  messages: current.messages.map((message) =>
                    message.id === unread.id ? { ...message, is_unread: false } : message
                  ),
                }
              : current
          );
          setReloadToken((token) => token + 1);
        }
      } catch (failure) {
        if (active) setError(failure?.detail || "Impossible d'ouvrir cette conversation.");
      } finally {
        if (active) setLoadingThread(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [threadParam, activeMailboxId]);

  // --- Actions de navigation -----------------------------------------------
  const selectMailbox = useCallback(
    (mailboxId) => {
      const target = mailboxId === "all" ? "all" : String(mailboxId);
      navigate(`/messagerie/${target}`);
    },
    [navigate]
  );

  const selectFolder = useCallback(
    (folderId) => {
      if (activeMailboxId === null) return;
      navigate(`/messagerie/${mailboxSegment}/${encodeURIComponent(folderId)}`);
    },
    [activeMailboxId, mailboxSegment, navigate]
  );

  const openThread = useCallback(
    (threadId) => {
      updateSearch({ thread: threadId, page: null });
    },
    [updateSearch]
  );

  const closeThread = useCallback(() => {
    updateSearch({ thread: null });
  }, [updateSearch]);

  const setQuery = useCallback(
    (value) => {
      updateSearch({ q: value.trim() ? value : null, page: null }, { replace: true });
    },
    [updateSearch]
  );

  const goToPage = useCallback(
    (targetPage) => {
      updateSearch({ page: targetPage <= 1 ? null : targetPage });
    },
    [updateSearch]
  );

  const refresh = useCallback(() => setReloadToken((token) => token + 1), []);

  const patchMessage = useCallback(
    async (messageId, patch) => {
      if (activeMailboxId === null) return;
      await api.patch(`/mail/messages/${encodeURIComponent(messageId)}`, {
        mailbox_id: activeMailboxId,
        ...patch,
      });
      setReloadToken((token) => token + 1);
      setActiveThread((current) =>
        current
          ? {
              ...current,
              messages: current.messages.map((message) =>
                message.id === messageId ? { ...message, ...patch } : message
              ),
            }
          : current
      );
    },
    [activeMailboxId]
  );

  const openCompose = useCallback(
    (partial = {}) => {
      const mailboxId =
        partial.mailboxId ?? (activeMailboxId === "all" ? accounts[0]?.id : activeMailboxId);
      const compose = { ...emptyCompose(mailboxId), ...partial };
      setComposes((current) => [...current, compose]);
      return compose.id;
    },
    [accounts, activeMailboxId]
  );

  const updateCompose = useCallback((id, patch) => {
    setComposes((current) =>
      current.map((compose) => (compose.id === id ? { ...compose, ...patch } : compose))
    );
  }, []);

  const closeCompose = useCallback((id) => {
    setComposes((current) => current.filter((compose) => compose.id !== id));
  }, []);

  const composePayload = (compose) => ({
    mailbox_id: compose.mailboxId,
    to: compose.to.split(/[,;]/).map((value) => value.trim()).filter(Boolean),
    cc: compose.cc.split(/[,;]/).map((value) => value.trim()).filter(Boolean),
    bcc: compose.bcc.split(/[,;]/).map((value) => value.trim()).filter(Boolean),
    subject: compose.subject,
    html_body: compose.htmlBody,
    in_reply_to: compose.inReplyTo,
    draft_id: compose.draftId,
    attachment_ids: compose.attachments.map((item) => item.blobId),
  });

  /** Enregistre le brouillon (autosauvegarde et avant envoi). */
  const saveCompose = useCallback(
    async (id) => {
      const compose = composes.find((item) => item.id === id);
      if (!compose) return null;
      updateCompose(id, { status: "saving", error: "" });
      try {
        const result = await api.post("/mail/drafts", composePayload(compose));
        updateCompose(id, { status: "idle", draftId: result.draft_id });
        return result.draft_id;
      } catch (failure) {
        updateCompose(id, {
          status: "error",
          error: failure?.detail || "Le brouillon n'a pas pu être enregistré.",
        });
        return null;
      }
    },
    [composes, updateCompose]
  );

  /** Envoie puis ferme la fenêtre ; en cas d'échec, le travail reste visible. */
  const sendCompose = useCallback(
    async (id) => {
      const compose = composes.find((item) => item.id === id);
      if (!compose) return false;
      updateCompose(id, { status: "sending", error: "" });
      try {
        await api.post("/mail/send", composePayload(compose));
        closeCompose(id);
        setReloadToken((token) => token + 1);
        return true;
      } catch (failure) {
        updateCompose(id, {
          status: "error",
          error: failure?.detail || "L'envoi a échoué. Ton message est conservé.",
        });
        return false;
      }
    },
    [composes, closeCompose, updateCompose]
  );

  const uploadAttachment = useCallback(
    async (id, file) => {
      const compose = composes.find((item) => item.id === id);
      if (!compose) return;
      const form = new FormData();
      form.append("file", file);
      form.append("mailbox_id", String(compose.mailboxId));
      try {
        const result = await api.postForm("/mail/attachments", form);
        setComposes((current) =>
          current.map((item) =>
            item.id === id
              ? { ...item, attachments: [...item.attachments, result] }
              : item
          )
        );
      } catch (failure) {
        updateCompose(id, {
          error: failure?.detail || "Le fichier n'a pas pu être joint.",
        });
      }
    },
    [composes, updateCompose]
  );

  const activeMailbox = useMemo(
    () => (activeMailboxId === "all" ? null : accounts.find((box) => box.id === activeMailboxId)),
    [accounts, activeMailboxId]
  );

  const value = useMemo(
    () => ({
      accounts,
      activeMailboxId,
      activeMailbox,
      folders,
      activeFolderId,
      query,
      setQuery,
      threads,
      page,
      loadingThreads,
      activeThread,
      loadingThread,
      error,
      setError,
      composes,
      selectMailbox,
      selectFolder,
      openThread,
      closeThread,
      goToPage,
      refresh,
      patchMessage,
      openCompose,
      updateCompose,
      closeCompose,
      saveCompose,
      sendCompose,
      uploadAttachment,
    }),
    [
      accounts,
      activeMailboxId,
      activeMailbox,
      folders,
      activeFolderId,
      query,
      setQuery,
      threads,
      page,
      loadingThreads,
      activeThread,
      loadingThread,
      error,
      composes,
      selectMailbox,
      selectFolder,
      openThread,
      closeThread,
      goToPage,
      refresh,
      patchMessage,
      openCompose,
      updateCompose,
      closeCompose,
      saveCompose,
      sendCompose,
      uploadAttachment,
    ]
  );

  return <MailContext.Provider value={value}>{children}</MailContext.Provider>;
}

export function useMail() {
  const context = useContext(MailContext);
  if (!context) throw new Error("useMail doit être utilisé dans MailProvider");
  return context;
}
