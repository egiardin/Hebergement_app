import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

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

/**
 * Source de vérité du webmail : comptes, dossiers, conversations et fenêtres de
 * rédaction. Chaque appel réseau reste borné par `mailbox_id`, comme l'exige le contrat.
 */
export function MailProvider({ children }) {
  const [accounts, setAccounts] = useState([]);
  const [activeMailboxId, setActiveMailboxId] = useState(null);
  const [folders, setFolders] = useState([]);
  const [activeFolderId, setActiveFolderId] = useState(null);
  const [query, setQuery] = useState("");
  const [threads, setThreads] = useState({ total: 0, items: [] });
  const [page, setPage] = useState(1);
  const [loadingThreads, setLoadingThreads] = useState(false);
  const [activeThread, setActiveThread] = useState(null);
  const [loadingThread, setLoadingThread] = useState(false);
  const [error, setError] = useState("");
  const [composes, setComposes] = useState([]);
  const loadedRef = useRef(false);

  const loadAccounts = useCallback(async () => {
    const list = await api.get("/mail/accounts");
    setAccounts(list);
    return list;
  }, []);

  // Chargement initial : comptes puis boîte par défaut.
  useEffect(() => {
    if (loadedRef.current) return undefined;
    loadedRef.current = true;
    let active = true;
    (async () => {
      try {
        const list = await loadAccounts();
        if (!active || !list.length) return;
        const preferred = list.find((box) => box.is_default) || list[0];
        setActiveMailboxId(preferred.id);
      } catch (failure) {
        if (active) setError(failure?.detail || "Impossible de charger les comptes.");
      }
    })();
    return () => {
      active = false;
    };
  }, [loadAccounts]);

  // Dossiers de la portée courante.
  useEffect(() => {
    if (activeMailboxId === null) return undefined;
    let active = true;
    (async () => {
      try {
        const list = await api.get(`/mail/folders?mailbox_id=${activeMailboxId}`);
        if (!active) return;
        setFolders(list);
        setActiveFolderId((current) => {
          if (current && list.some((folder) => folder.id === current)) return current;
          const inbox = list.find((folder) => folder.role === "inbox");
          return inbox ? inbox.id : list[0]?.id ?? null;
        });
      } catch (failure) {
        if (active) setError(failure?.detail || "Impossible de charger les dossiers.");
      }
    })();
    return () => {
      active = false;
    };
  }, [activeMailboxId]);

  const loadThreads = useCallback(
    async (targetPage = 1) => {
      if (activeMailboxId === null || !activeFolderId) return;
      setLoadingThreads(true);
      setError("");
      try {
        const params = new URLSearchParams({
          mailbox_id: String(activeMailboxId),
          folder_id: activeFolderId,
          page: String(targetPage),
          limit: String(PAGE_SIZE),
        });
        if (query.trim()) params.set("q", query.trim());
        const result = await api.get(`/mail/threads?${params.toString()}`);
        setThreads(result);
        setPage(targetPage);
      } catch (failure) {
        setError(failure?.detail || "Impossible de charger les conversations.");
      } finally {
        setLoadingThreads(false);
      }
    },
    [activeMailboxId, activeFolderId, query]
  );

  useEffect(() => {
    loadThreads(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeMailboxId, activeFolderId, query]);

  const selectMailbox = useCallback((mailboxId) => {
    setActiveMailboxId(mailboxId);
    setActiveFolderId(null);
    setActiveThread(null);
    setQuery("");
  }, []);

  const selectFolder = useCallback((folderId) => {
    setActiveFolderId(folderId);
    setActiveThread(null);
  }, []);

  const openThread = useCallback(
    async (threadId) => {
      if (activeMailboxId === null) return;
      setLoadingThread(true);
      setError("");
      try {
        const detail = await api.get(
          `/mail/threads/${encodeURIComponent(threadId)}?mailbox_id=${activeMailboxId}`
        );
        setActiveThread(detail);
        // Lecture = marquer comme lu le premier message non lu du fil.
        const unread = detail.messages.find((message) => message.is_unread);
        if (unread) {
          await api
            .patch(`/mail/messages/${encodeURIComponent(unread.id)}`, {
              mailbox_id: activeMailboxId,
              is_unread: false,
            })
            .catch(() => {});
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
          loadThreads(page);
        }
      } catch (failure) {
        setError(failure?.detail || "Impossible d'ouvrir cette conversation.");
      } finally {
        setLoadingThread(false);
      }
    },
    [activeMailboxId, loadThreads, page]
  );

  const closeThread = useCallback(() => setActiveThread(null), []);

  /** Étoiler ou déplacer un message, puis rafraîchir la liste. */
  const patchMessage = useCallback(
    async (messageId, patch) => {
      if (activeMailboxId === null) return;
      await api.patch(`/mail/messages/${encodeURIComponent(messageId)}`, {
        mailbox_id: activeMailboxId,
        ...patch,
      });
      await loadThreads(page);
      if (activeThread) {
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
      }
    },
    [activeMailboxId, activeThread, loadThreads, page]
  );

  const openCompose = useCallback(
    (partial = {}) => {
      const mailboxId = partial.mailboxId ?? (activeMailboxId === "all" ? accounts[0]?.id : activeMailboxId);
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
        loadThreads(page);
        return true;
      } catch (failure) {
        updateCompose(id, {
          status: "error",
          error: failure?.detail || "L'envoi a échoué. Ton message est conservé.",
        });
        return false;
      }
    },
    [composes, closeCompose, loadThreads, page, updateCompose]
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
              ? {
                  ...item,
                  attachments: [...item.attachments, result],
                }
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
      loadThreads,
      openThread,
      closeThread,
      patchMessage,
      openCompose,
      updateCompose,
      closeCompose,
      saveCompose,
      sendCompose,
      uploadAttachment,
      refresh: () => loadThreads(page),
    }),
    [
      accounts,
      activeMailboxId,
      activeMailbox,
      folders,
      activeFolderId,
      query,
      threads,
      page,
      loadingThreads,
      activeThread,
      loadingThread,
      error,
      composes,
      selectMailbox,
      selectFolder,
      loadThreads,
      openThread,
      closeThread,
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
