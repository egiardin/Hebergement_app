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
import { parseRecipients } from "../lib/compose.js";
import { clearLocalDraft, listLocalDrafts, saveLocalDraft } from "../lib/drafts.js";

const MailContext = createContext(null);

const PAGE_SIZE = 30;
let composeSeed = 0;

/** Champs dont une modification marque la composition « à sauvegarder ». */
const CONTENT_FIELDS = new Set(["to", "cc", "bcc", "subject", "htmlBody", "attachments"]);

/** Message d'état « à reprendre » : une autre sauvegarde a remplacé ce brouillon. */
const CONFLICT_MESSAGE =
  "Ce brouillon a été modifié ailleurs — ta copie locale est conservée.";

/**
 * Commandes métier uniques de la sélection, du menu de ligne, du menu clavier et
 * du fil : toutes passent par `POST /mail/messages/actions`.
 */
export const ACTION_LABELS = {
  read: "marquer comme lu",
  unread: "marquer comme non lu",
  star: "ajouter une étoile",
  unstar: "retirer l’étoile",
  archive: "archiver",
  inbox: "remettre en réception",
  trash: "mettre à la corbeille",
  restore: "restaurer",
  spam: "marquer comme indésirable",
  unspam: "retirer des indésirables",
  delete: "supprimer définitivement",
  label: "appliquer un libellé",
  unlabel: "retirer le libellé",
};

/** Actions qui font sortir le message de sa vue courante (le fil ouvert se referme). */
const REMOVING_ACTIONS = new Set(["archive", "trash", "spam", "delete"]);

function emptyCompose(mailboxId) {
  composeSeed += 1;
  return {
    id: `compose-${composeSeed}`,
    mailboxId,
    mode: "new",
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
    textMode: false,
  };
}

/**
 * Bloc de signature de l'adresse d'expédition. Posé une seule fois, à l'ouverture
 * d'une composition : les éditions ultérieures du corps ne le dupliquent pas.
 */
function signatureBlock(account) {
  const html = (account?.signature_html || "").trim();
  return html ? `<p></p><div class="pw-signature">${html}</div>` : "";
}

/** Une composition a du contenu à sauvegarder si son corps, son objet ou ses
 * destinataires ne sont pas vides (ou qu'une pièce jointe est présente). */
function hasContent(compose) {
  return Boolean(
    (compose.htmlBody || "").trim() ||
      (compose.subject || "").trim() ||
      (compose.to || "").trim() ||
      (compose.attachments || []).length
  );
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
  // Source de vérité synchrone des compositions (l'état React peut retarder
  // d'un rendu) et suivi, par composition, des enregistrements en vol.
  const composesRef = useRef([]);
  const saveTrackers = useRef(new Map());
  const [reloadToken, setReloadToken] = useState(0);
  const [selection, setSelection] = useState([]);
  const [undo, setUndo] = useState(null);
  const [report, setReport] = useState(null);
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

  // Libellé supprimé alors qu'il était ouvert : retour à la Réception.
  useEffect(() => {
    if (activeMailboxId === null || !activeFolderId || !folders.length) return;
    if (folders.some((folder) => folder.id === activeFolderId)) return;
    const inbox = folders.find((folder) => folder.role === "inbox") || folders[0];
    if (inbox) {
      navigate(`/messagerie/${mailboxSegment}/${encodeURIComponent(inbox.id)}`, {
        replace: true,
      });
    }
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

  // La sélection appartient à la portée affichée : changer de dossier, de
  // recherche ou de page la vide, pour ne jamais agir sur des lignes invisibles.
  useEffect(() => {
    setSelection([]);
  }, [activeMailboxId, activeFolderId, query, page]);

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

  // --- Libellés -------------------------------------------------------------

  /**
   * Un libellé est une boîte sans rôle standard : il arrive donc déjà dans
   * `folders` (avec `parent_id` et `color`). La section « Libellés » et l'étiquetage
   * partagent ainsi une seule source de vérité, sans requête supplémentaire.
   */
  const labels = useMemo(() => folders.filter((folder) => folder.role === "custom"), [folders]);

  /** Recharge les dossiers puis les conversations après une mutation de libellé. */
  const reloadFolders = useCallback(async () => {
    if (activeMailboxId === null) return;
    try {
      const list = await api.get(`/mail/folders?mailbox_id=${activeMailboxId}`);
      setFolders(list);
    } catch (failure) {
      setError(failure?.detail || "Impossible de charger les dossiers.");
    }
  }, [activeMailboxId]);

  // Créer, renommer, imbriquer et supprimer un libellé n'ont de sens que sur une
  // adresse précise : en vue unifiée, l'édition est désactivée côté interface.
  const labelBase = activeMailboxId === "all" ? null : activeMailboxId;

  const createLabel = useCallback(
    async (name, parentId = null) => {
      if (labelBase === null) return null;
      setError("");
      try {
        const created = await api.post(`/mail/labels?mailbox_id=${labelBase}`, {
          name,
          parent_id: parentId,
        });
        await reloadFolders();
        return created;
      } catch (failure) {
        setError(failure?.detail || "Le libellé n’a pas pu être créé.");
        return null;
      }
    },
    [labelBase, reloadFolders]
  );

  const renameLabel = useCallback(
    async (labelId, name) => {
      if (labelBase === null) return false;
      setError("");
      try {
        await api.patch(`/mail/labels/${encodeURIComponent(labelId)}?mailbox_id=${labelBase}`, {
          name,
        });
        await reloadFolders();
        return true;
      } catch (failure) {
        setError(failure?.detail || "Le libellé n’a pas pu être renommé.");
        return false;
      }
    },
    [labelBase, reloadFolders]
  );

  const moveLabel = useCallback(
    async (labelId, parentId) => {
      if (labelBase === null) return false;
      setError("");
      try {
        await api.patch(`/mail/labels/${encodeURIComponent(labelId)}?mailbox_id=${labelBase}`, {
          move: true,
          parent_id: parentId,
        });
        await reloadFolders();
        return true;
      } catch (failure) {
        setError(failure?.detail || "Le libellé n’a pas pu être déplacé.");
        return false;
      }
    },
    [labelBase, reloadFolders]
  );

  const deleteLabel = useCallback(
    async (labelId) => {
      if (labelBase === null) return null;
      setError("");
      try {
        const result = await api.delete(
          `/mail/labels/${encodeURIComponent(labelId)}?mailbox_id=${labelBase}`
        );
        await reloadFolders();
        setReloadToken((token) => token + 1);
        return result;
      } catch (failure) {
        setError(failure?.detail || "Le libellé n’a pas pu être supprimé.");
        return null;
      }
    },
    [labelBase, reloadFolders]
  );

  // --- Sélection et actions de masse ---------------------------------------

  /** Boîte propriétaire d'une conversation (préfixe `mailbox_id:` en vue unifiée). */
  const mailboxTarget = useCallback(
    (threadId) => {
      if (activeMailboxId !== "all") return activeMailboxId;
      const owner = Number((threadId || "").split(":")[0]);
      return Number.isFinite(owner) && owner > 0 ? owner : accounts[0]?.id ?? null;
    },
    [accounts, activeMailboxId]
  );

  const toggleSelected = useCallback((threadId) => {
    setSelection((current) =>
      current.includes(threadId)
        ? current.filter((value) => value !== threadId)
        : [...current, threadId]
    );
  }, []);

  const setSelectionTo = useCallback((ids) => setSelection([...ids]), []);
  const clearSelection = useCallback(() => setSelection([]), []);
  const dismissReport = useCallback(() => setReport(null), []);

  /**
   * Applique une commande métier. `threads` cible des conversations explicites
   * (sélection, ligne, fil) ; `scope` étend l'action à *tous les résultats* de la
   * recherche courante, périmètre que le serveur fige au moment de l'appel.
   */
  const runAction = useCallback(
    async (action, { scope = false, threads = null, labelId = null } = {}) => {
      if (activeMailboxId === null) return null;
      const targets = threads ?? selection;
      const body = { action };
      if (labelId) body.label_id = labelId;
      if (scope) {
        body.mailbox_id = activeMailboxId === "all" ? "all" : activeMailboxId;
        body.scope = { folder_id: activeFolderId, q: query };
      } else {
        body.threads = targets
          .map((threadId) => ({ mailbox_id: mailboxTarget(threadId), thread_id: threadId }))
          .filter((target) => target.mailbox_id !== null);
      }
      setError("");
      try {
        const result = await api.post("/mail/messages/actions", body);
        const states = result.undo || [];
        setUndo(states.length ? { action: result.action, states } : null);
        setReport({ action: result.action, results: result.results || [] });
        setSelection([]);
        if (!scope && REMOVING_ACTIONS.has(action)) {
          setThreads((current) => ({
            ...current,
            total: Math.max(0, current.total - targets.length),
            items: current.items.filter((item) => !targets.includes(item.thread_id)),
          }));
        }
        if (
          REMOVING_ACTIONS.has(action) &&
          activeThread &&
          targets.includes(activeThread.thread_id)
        ) {
          setActiveThread(null);
          updateSearch({ thread: null });
        }
        setReloadToken((token) => token + 1);
        return result;
      } catch (failure) {
        setError(failure?.detail || "L’action n’a pas pu être appliquée.");
        return null;
      }
    },
    [activeMailboxId, activeFolderId, query, selection, mailboxTarget, activeThread, updateSearch]
  );

  /** Rétablit l'état antérieur des messages touchés par la dernière action. */
  const undoLastAction = useCallback(async () => {
    if (!undo) return;
    setError("");
    try {
      const result = await api.post("/mail/messages/actions", {
        action: "undo",
        states: undo.states,
      });
      setReport({ action: "undo", results: result.results || [] });
      setUndo(null);
      setReloadToken((token) => token + 1);
    } catch (failure) {
      setError(failure?.detail || "L’annulation n’a pas pu être appliquée.");
    }
  }, [undo]);

  /** Remplace la liste des compositions en gardant la référence synchrone à jour. */
  const replaceComposes = useCallback((next) => {
    composesRef.current = next;
    setComposes(next);
  }, []);

  const openCompose = useCallback(
    (partial = {}) => {
      const mailboxId =
        partial.mailboxId ?? (activeMailboxId === "all" ? accounts[0]?.id : activeMailboxId);
      const account = accounts.find((box) => box.id === mailboxId);
      const compose = {
        ...emptyCompose(mailboxId),
        ...partial,
        htmlBody: `${partial.htmlBody || ""}${signatureBlock(account)}`,
      };
      replaceComposes([...composesRef.current, compose]);
      return compose.id;
    },
    [accounts, activeMailboxId, replaceComposes]
  );

  const updateCompose = useCallback(
    (id, patch) => {
      replaceComposes(
        composesRef.current.map((compose) => {
          if (compose.id !== id) return compose;
          const next = { ...compose, ...patch };
          // Une édition de contenu après une confirmation repasse « à
          // sauvegarder » : l'indicateur « Enregistré » ne doit pas mentir.
          if (
            compose.status === "saved" &&
            Object.keys(patch).some((key) => CONTENT_FIELDS.has(key))
          ) {
            next.status = "idle";
          }
          return next;
        })
      );
    },
    [replaceComposes]
  );

  const removeCompose = useCallback(
    (id) => {
      saveTrackers.current.delete(id);
      replaceComposes(composesRef.current.filter((compose) => compose.id !== id));
    },
    [replaceComposes]
  );

  const composePayload = (compose) => ({
    mailbox_id: compose.mailboxId,
    to: parseRecipients(compose.to),
    cc: parseRecipients(compose.cc),
    bcc: parseRecipients(compose.bcc),
    subject: compose.subject,
    html_body: compose.htmlBody,
    in_reply_to: compose.inReplyTo,
    draft_id: compose.draftId,
    // Les pièces jointes téléversées portent `blob_id` ; celles reprises d'un
    // transfert portent `blobId` : les deux références sont acceptées par l'API.
    attachment_ids: compose.attachments.map((item) => item.blobId ?? item.blob_id),
  });

  /**
   * Enregistre le brouillon. Les enregistrements d'une même composition sont
   * **sérialisés** : une édition survenue pendant une requête en vol déclenche
   * un second enregistrement à la fin du premier, jamais une requête doublée.
   * Chaque requête porte un **jeton d'ordre** : une réponse tardive est ignorée
   * au lieu d'écraser un état plus récent (réponses réseau dans le désordre).
   */
  const saveCompose = useCallback(
    async (id) => {
      let tracker = saveTrackers.current.get(id);
      if (!tracker) {
        tracker = { inflight: null, pending: false, token: 0 };
        saveTrackers.current.set(id, tracker);
      }
      if (tracker.inflight) {
        tracker.pending = true;
        return tracker.inflight;
      }

      const run = async () => {
        const compose = composesRef.current.find((item) => item.id === id);
        if (!compose || !hasContent(compose)) return null;
        // Copie locale récupérable écrite *avant* tout aller-retour : le texte
        // survit à un échec réseau, à une réponse devancée ou à une fermeture.
        saveLocalDraft(compose);
        tracker.pending = false;
        const token = (tracker.token += 1);
        updateCompose(id, { status: "saving", error: "" });
        try {
          const result = await api.post("/mail/drafts", composePayload(compose));
          if (tracker.token !== token) return result.draft_id; // réponse dépassée
          updateCompose(id, { draftId: result.draft_id });
          if (!composesRef.current.some((item) => item.id === id)) return result.draft_id;
          if (tracker.pending) return run(); // édition pendant l'enregistrement
          updateCompose(id, { status: "saved" });
          return result.draft_id;
        } catch (failure) {
          if (tracker.token !== token) return null;
          // Un 409 signale qu'une autre sauvegarde a remplacé ce brouillon :
          // la copie locale est conservée et reste « à reprendre ».
          const conflict = failure?.status === 409;
          updateCompose(id, {
            status: conflict ? "conflict" : "error",
            error: conflict
              ? CONFLICT_MESSAGE
              : failure?.detail || "Le brouillon n'a pas pu être enregistré.",
          });
          return null;
        }
      };

      tracker.inflight = run().finally(() => {
        tracker.inflight = null;
      });
      return tracker.inflight;
    },
    [updateCompose]
  );

  /** Ferme la fenêtre après une tentative immédiate d'enregistrement. */
  const closeCompose = useCallback(
    (id) => {
      saveCompose(id);
      removeCompose(id);
    },
    [saveCompose, removeCompose]
  );

  /**
   * Envoie puis ferme. Si un enregistrement est en vol, on l'attend d'abord pour
   * envoyer avec le `draftId` confirmé : le brouillon intermédiaire est bien
   * remplacé, et une réponse tardive ne peut plus le faire réapparaître.
   */
  const sendCompose = useCallback(
    async (id) => {
      const tracker = saveTrackers.current.get(id);
      if (tracker?.inflight) {
        try {
          await tracker.inflight;
        } catch {
          /* un échec de sauvegarde ne bloque pas l'envoi */
        }
      }
      const compose = composesRef.current.find((item) => item.id === id);
      if (!compose) return false;
      updateCompose(id, { status: "sending", error: "" });
      try {
        await api.post("/mail/send", composePayload(compose));
        // Envoi réussi : la copie locale n'a plus rien à reprendre.
        clearLocalDraft(id);
        removeCompose(id);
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
    [updateCompose, removeCompose]
  );

  const uploadAttachment = useCallback(
    async (id, file) => {
      const compose = composesRef.current.find((item) => item.id === id);
      if (!compose) return;
      const form = new FormData();
      form.append("file", file);
      form.append("mailbox_id", String(compose.mailboxId));
      try {
        const result = await api.postForm("/mail/attachments", form);
        replaceComposes(
          composesRef.current.map((item) =>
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
    [replaceComposes, updateCompose]
  );

  // Reprise au chargement : les copies locales encore valides réapparaissent,
  // avec leur identifiant d'application stable, pour repartir de la dernière
  // version écrite — confirmée par le serveur ou non.
  const resumeRequested = useRef(false);
  useEffect(() => {
    if (resumeRequested.current) return;
    resumeRequested.current = true;
    const known = new Set(composesRef.current.map((item) => item.id));
    const restored = listLocalDrafts()
      .filter((entry) => !known.has(entry.id) && hasContent(entry))
      .map((entry) => {
        const match = /^compose-(\d+)$/.exec(entry.id);
        if (match) composeSeed = Math.max(composeSeed, Number(match[1]));
        return {
          id: entry.id,
          mailboxId: entry.mailboxId,
          mode: entry.mode || "new",
          to: entry.to || "",
          cc: entry.cc || "",
          bcc: entry.bcc || "",
          showCc: Boolean(entry.showCc),
          subject: entry.subject || "",
          htmlBody: entry.htmlBody || "",
          inReplyTo: entry.inReplyTo ?? null,
          draftId: entry.draftId ?? null,
          attachments: entry.attachments || [],
          status: "idle",
          error: "",
          minimized: false,
          maximized: false,
          textMode: Boolean(entry.textMode),
        };
      });
    if (restored.length) replaceComposes([...composesRef.current, ...restored]);
  }, [replaceComposes]);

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
      labels,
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
      selection,
      undo,
      report,
      selectMailbox,
      selectFolder,
      openThread,
      closeThread,
      goToPage,
      refresh,
      patchMessage,
      createLabel,
      renameLabel,
      moveLabel,
      deleteLabel,
      toggleSelected,
      setSelectionTo,
      clearSelection,
      runAction,
      undoLastAction,
      dismissReport,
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
      labels,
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
      selection,
      undo,
      report,
      selectMailbox,
      selectFolder,
      openThread,
      closeThread,
      goToPage,
      refresh,
      patchMessage,
      createLabel,
      renameLabel,
      moveLabel,
      deleteLabel,
      toggleSelected,
      setSelectionTo,
      clearSelection,
      runAction,
      undoLastAction,
      dismissReport,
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
