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

import { api, currentToken, uploadFile } from "../lib/api.js";
import { fetchMessageSource } from "../lib/attachments.js";
import {
  parseRecipients,
  quoteForward,
  quoteReply,
  replyRecipients,
  replySubject,
} from "../lib/compose.js";
import {
  clearLocalDraft,
  listLocalDrafts,
  markLocalDraftConfirmed,
  purgeLocalDrafts,
  saveLocalDraft,
} from "../lib/drafts.js";
import {
  cacheStats,
  cacheThread,
  cacheThreadsList,
  clearQueued,
  countQueued,
  enqueueAction,
  getCachedThread,
  getCachedThreadsList,
  listQueued,
  purgeUser,
  setSession,
} from "../lib/offline.js";
import { loadPrefs, savePrefs } from "../lib/prefs.js";
import { sanitizeHtml } from "../lib/sanitize.js";
import { loadSyncStates, saveSyncStates } from "../lib/sync.js";
import { loadTemplates, saveTemplates } from "../lib/templates.js";
import { useAuth } from "../auth/AuthProvider.jsx";

const MailContext = createContext(null);

const PAGE_SIZE = 30;
let composeSeed = 0;
let attachmentSeed = 0;

/** Champs dont une modification marque la composition « à sauvegarder ». */
const CONTENT_FIELDS = new Set(["to", "cc", "bcc", "subject", "htmlBody", "attachments"]);

/**
 * Clé d'idempotence d'envoi, propre à une intention. Le serveur en dérive un
 * `Message-ID` déterministe : une même clé rejouée ne produit qu'une remise.
 */
function newClientKey() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `send-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/** Message d'état « à reprendre » : une autre sauvegarde a remplacé ce brouillon. */
const CONFLICT_MESSAGE =
  "Ce brouillon a été modifié ailleurs — ta copie locale est conservée.";

/** Message d'état **incertain** : l'envoi a peut-être abouti (réponse perdue). */
const UNCERTAIN_MESSAGE =
  "L’envoi n’a pas pu être confirmé : il a peut-être été accepté. " +
  "Vérifie les messages envoyés avant de réessayer.";

/** Message d'état : la photo de signature **préparée** a expiré côté serveur. */
const EXPIRED_PHOTO_MESSAGE =
  "La photo de signature préparée a expiré. Réessaie de la préparer, ou envoie sans photo.";

/**
 * Un refus **certain** (422) signalant qu'une pièce référencée a expiré : le
 * blob temporaire déposé lors de la préparation de la photo a été purgé entre la
 * reprise du brouillon et l'envoi. La référence `cid`/`blob_id` n'est donc plus
 * valable — inutile de la renvoyer telle quelle.
 */
function isExpiredReference(failure) {
  return Number(failure?.status) === 422 && /expir/i.test(String(failure?.detail || ""));
}

/**
 * Une panne **réseau** (ou un serveur momentanément indisponible) justifie de
 * mettre l'action en attente ; un refus métier (4xx) est définitif et ne doit
 * jamais être rejoué. `fetch` rejette sans `status` quand le réseau est coupé.
 */
function isOfflineFailure(failure) {
  const status = failure?.status;
  return typeof status !== "number" || status === 0 || status >= 500;
}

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
  snooze: "mettre en attente",
  unsnooze: "réactiver",
  mute: "ignorer",
  unmute: "ne plus ignorer",
  important: "marquer comme important",
  unimportant: "ne plus marquer comme important",
};

/** Actions qui font sortir le message de sa vue courante (le fil ouvert se referme). */
const REMOVING_ACTIONS = new Set(["archive", "trash", "spam", "delete", "snooze", "mute"]);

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
    // Clé d'idempotence **stable par intention d'envoi** : elle identifie cet
    // envoi côté serveur et empêche une seconde remise en cas de rejeu.
    clientKey: newClientKey(),
    // Envoi retenu côté serveur (T14) : délai d'annulation en secondes (5 par
    // défaut) ou date programmée (`sendAt`, ISO avec fuseau). Exclusifs.
    undoDelay: 5,
    sendAt: null,
    attachments: [],
    status: "idle",
    error: "",
    minimized: false,
    maximized: false,
    textMode: false,
    // Photo de signature (organisation interne) : état **transitoire** de la
    // préparation du `cid:` durable. Nul pour une boîte sans photo.
    signaturePhoto: null,
  };
}

/**
 * Bloc de signature de l'adresse d'expédition. Posé une seule fois, à l'ouverture
 * d'une composition : les éditions ultérieures du corps ne le dupliquent pas.
 *
 * La signature provient du profil (donc de la base) : elle est **assainie**
 * avant insertion. Un HTML piégé enregistré dans le profil s'exécuterait sinon
 * dans l'éditeur ; les images distantes qu'elle contiendrait restent bloquées
 * par défaut.
 *
 * Photo de signature (organisation interne) : quand la boîte porte une photo,
 * le bloc l'affiche **à gauche**, le texte **à droite**, dans une mise en page
 * par tableau (lisible partout, y compris chez le destinataire). L'aperçu ci-
 * dessous est l'**aperçu local du navigateur** (URL de prévisualisation) ; à
 * l'envoi, `composePayload` remplace ce `src` par la référence `cid:` durable.
 */
export function signaturePhotoPreviewUrl(mailboxId) {
  return `/api/mail/accounts/${mailboxId}/signature-photo`;
}

/**
 * Chemin **relatif** de la photo, pour les appels `api.*` (`request`,
 * `uploadFile`, `downloadBlob`) qui préfixent eux-mêmes `/api`. Le passer par
 * `signaturePhotoPreviewUrl` produirait un double préfixe `/api/api/…` et un
 * 404 côté serveur.
 */
export function signaturePhotoPath(mailboxId) {
  return `/mail/accounts/${mailboxId}/signature-photo`;
}

function signatureBlock(account) {
  const html = sanitizeHtml((account?.signature_html || "").trim()).trim();
  const photo = account?.signature_photo;
  const withPhoto = Boolean(photo?.eligible && photo.file_id);
  if (!withPhoto) return html ? `<p></p><div class="pw-signature">${html}</div>` : "";
  const url = photo.preview_url || signaturePhotoPreviewUrl(account.id);
  return (
    `<p></p><div class="pw-signature"><table role="presentation" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse"><tbody><tr>` +
    `<td style="vertical-align:top;padding-right:12px">` +
    `<img data-signature-photo="1" src="${url}" alt="Photo de signature" width="48" height="48" style="display:block;border-radius:6px">` +
    `</td><td style="vertical-align:top">${html}</td>` +
    `</tr></tbody></table></div>`
  );
}

/**
 * Réglage photo initial d'une composition : présent seulement pour une boîte
 * **éligible** portant une référence Drive. L'aperçu local n'est pas posé ici :
 * la fenêtre de rédaction le charge par la **session** (`api.downloadBlob`), un
 * `src` nu vers l'API déclenchant un GET sans `Authorization` (401). La
 * préparation serveur (`cid:` durable) suit, **une seule fois** par rédaction.
 */
function initialSignaturePhoto(account) {
  const photo = account?.signature_photo;
  if (!photo?.eligible || !photo.file_id) return null;
  return {
    status: "preparing",
    cid: null,
    blob_id: null,
    name: "",
    size: 0,
    type: "",
    error: "",
  };
}

/**
 * Référence photo **réutilisable** d'une copie locale : un `cid`/`blob_id` déjà
 * préparés restent valides d'une session à l'autre (le blob Stalwart survit au
 * rechargement). Une reprise les réemploie au lieu de redéposer la photo.
 */
function reusableSignaturePhoto(stored) {
  if (!stored || stored.status !== "ready" || !stored.blob_id || !stored.cid) return null;
  return {
    status: "ready",
    cid: stored.cid,
    blob_id: stored.blob_id,
    name: stored.name || "",
    size: stored.size || 0,
    type: stored.type || "",
    error: "",
  };
}

/**
 * Réécrit le `src` de la photo de signature dans un corps HTML, sans toucher au
 * reste. `src` fourni ⇒ référence `cid:` durable (envoi) ; `null` ⇒ l'image est
 * retirée (le texte de signature et le reste du message sont préservés).
 */
function mapSignaturePhoto(html, src) {
  if (!html || !html.includes("data-signature-photo")) return html;
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll("img[data-signature-photo]").forEach((image) => {
    if (src) image.setAttribute("src", src);
    else image.remove();
  });
  return doc.body.innerHTML;
}

/**
 * Normalise une pièce jointe : clé stable côté application et état d'envoi.
 *
 * Une pièce reprise (transfert, copie locale) est déjà déposée : `status` vaut
 * `done`. Une pièce en cours de dépôt porte sa progression et son échec.
 */
function asAttachment(item) {
  return {
    key: item.key || `att-${(attachmentSeed += 1)}`,
    name: item.name || "pièce jointe",
    size: item.size || 0,
    type: item.type || "",
    status: item.status || "done",
    progress: item.progress ?? 1,
    error: "",
    blob_id: item.blob_id,
    blobId: item.blobId,
    cid: item.cid || null,
    inline: Boolean(item.inline),
    // Pièce « message d'origine » (`.eml`) : la référence du message à récupérer
    // est conservée le temps du dépôt (état `preparing`), puis devient un
    // fichier ordinaire. Les pièces ordinaires n'ont pas de `source`.
    source: item.source || null,
  };
}

/** Une pièce jointe est utilisable si elle est déposée (`done`) ou reprise. */
function attachmentReady(item) {
  return !item.status || item.status === "done";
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

/**
 * Reconstruit une composition à partir d'une **copie locale** (brouillon non
 * confirmé par le serveur, ou dont la sauvegarde a échoué). L'identifiant
 * d'application, le `draftId` et la `clientKey` sont **réutilisés** : reprendre
 * une copie poursuit la même intention, sans créer de doublon côté serveur. Le
 * corps est assaini (une copie peut dater d'une version antérieure au filtre).
 */
function composeFromLocal(entry) {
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
    htmlBody: sanitizeHtml(entry.htmlBody || ""),
    inReplyTo: entry.inReplyTo ?? null,
    draftId: entry.draftId ?? null,
    clientKey: entry.clientKey || newClientKey(),
    undoDelay: entry.undoDelay ?? 5,
    sendAt: entry.sendAt ?? null,
    attachments: (entry.attachments || []).map(asAttachment),
    status: "idle",
    error: "",
    minimized: false,
    maximized: false,
    textMode: Boolean(entry.textMode),
    // Référence photo **déjà préparée**, conservée avec la copie : la reprise
    // réemploie le `cid`/`blob_id` valides au lieu de redéposer inutilement.
    signaturePhoto: entry.signaturePhoto || null,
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

  // Préférences personnelles (T16) : stockage local **par utilisateur** — deux
  // membres d'une même organisation sur ce poste gardent des réglages distincts.
  const { user, refreshUser } = useAuth();
  const userId = user?.id ?? null;
  const [prefs, setPrefs] = useState(() => loadPrefs(userId));
  // Modèles de réponse personnels (T17) : stockage local **par utilisateur**,
  // comme les préférences — deux membres d'un même poste gardent des modèles
  // distincts.
  const [templates, setTemplates] = useState(() => loadTemplates(userId));
  // Mode hors connexion (T18) : préférences personnelles, par utilisateur.
  const offlineEnabled = Boolean(prefs.offline);
  const sharedDevice = Boolean(prefs.sharedDevice);

  const [accounts, setAccounts] = useState([]);
  const [folders, setFolders] = useState([]);
  const [threads, setThreads] = useState({ total: 0, items: [] });
  const [loadingThreads, setLoadingThreads] = useState(false);
  const [activeThread, setActiveThread] = useState(null);
  const [loadingThread, setLoadingThread] = useState(false);
  const [error, setError] = useState("");
  const [composes, setComposes] = useState([]);
  // Copies locales **récupérables** : brouillons valides d'une boîte autorisée
  // qui ne sont **pas** ouverts. Jamais de fenêtre ouverte d'office — l'accès
  // se fait depuis Brouillons par une action explicite « Reprendre ».
  const [resumableDrafts, setResumableDrafts] = useState([]);
  // Source de vérité synchrone des compositions (l'état React peut retarder
  // d'un rendu) et suivi, par composition, des enregistrements en vol.
  const composesRef = useRef([]);
  const saveTrackers = useRef(new Map());
  // Envoi en vol par composition : un second clic (ou un double onglet) réutilise
  // la même intention au lieu de lancer une seconde requête.
  const sendTrackers = useRef(new Map());
  // Dépôts de pièces jointes en vol, par clé de pièce jointe : permet
  // l'annulation (AbortController) et l'attente avant envoi.
  const uploadsRef = useRef(new Map());
  // Récupérations d'un `.eml` en vol, par composition+clé de pièce : garantit
  // qu'une pièce « en préparation » n'est récupérée **qu'une fois**, que la
  // relance vienne de l'ouverture, d'une reprise ou d'une nouvelle tentative.
  const recoveriesRef = useRef(new Map());
  // Préparations de photo de signature en vol, par composition : garantit un
  // **seul** dépôt Stalwart par rédaction (montage de la fenêtre et « Réessayer »).
  // Chaque entrée porte un **jeton** et la **boîte** visée : une réponse tardive
  // d'une rédaction ou d'une boîte qui n'est plus la sienne est ignorée.
  const photoPrepRef = useRef(new Map());
  const [reloadToken, setReloadToken] = useState(0);
  const [selection, setSelection] = useState([]);
  const [undo, setUndo] = useState(null);
  const [report, setReport] = useState(null);
  // Envois **retenus** de la boîte (vue « Programmés », T14) et confirmation
  // transitoire d'un envoi différé (annulation au clavier pendant le délai).
  const [scheduled, setScheduled] = useState({ items: [] });
  const [loadingScheduled, setLoadingScheduled] = useState(false);
  const [undoToast, setUndoToast] = useState(null);
  const accountsRequested = useRef(false);
  // Vrai une fois la liste des boîtes accessibles **reçue** : la reprise des
  // brouillons attend ce signal pour ne restaurer que les boîtes autorisées.
  const [accountsLoaded, setAccountsLoaded] = useState(false);
  // Synchronisation (T18) : états JMAP connus par adresse, et verrou pour ne pas
  // empiler deux rattrapages concurrents (sondage + push + réveil).
  const syncStatesRef = useRef(loadSyncStates(userId));
  const syncBusyRef = useRef(false);
  // Mode hors connexion (T18) : état réseau, occupation du cache, file d'attente.
  const [offline, setOffline] = useState(() => ({
    online: typeof navigator === "undefined" ? true : navigator.onLine,
    pending: 0,
    local: false,
    count: 0,
    bytes: 0,
  }));
  const replayBusyRef = useRef(false);
  const prevOfflineRef = useRef({ enabled: false, shared: false });

  // --- Navigation dérivée de l'URL -----------------------------------------
  const mailboxParam = params.mailboxId || null;
  const activeMailboxId = mailboxFromParam(mailboxParam);
  const activeFolderId = decodeParam(params.folderId);
  const query = searchParams.get("q") || "";
  const threadParam = searchParams.get("thread") || null;
  const page = Math.max(1, Number(searchParams.get("page")) || 1);
  // Vue virtuelle « Programmés » (T14) : elle n'a pas de listing de conversations
  // (les envois retenus viennent de `/mail/scheduled`), seulement en mono-boîte.
  const scheduledView = activeFolderId === "scheduled";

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
  /**
   * Relit les **boîtes accessibles** (droits relus côté serveur).
   *
   * Appelée par la synchronisation (réveil réseau, retour au premier plan,
   * sondage), cette relecture fait vivre les droits côté client : une **boîte
   * retirée** disparaît de la liste (ce qui ferme ses fenêtres de rédaction et
   * purge ses brouillons locaux), et la **perte du droit de lire la messagerie**
   * (`403`) relit le profil pour que les gardes de route redirigent vers un
   * onglet encore autorisé. On ne remplace l'état que si la liste a changé.
   */
  const refreshAccounts = useCallback(async () => {
    try {
      const list = await api.get("/mail/accounts");
      setAccounts((current) =>
        JSON.stringify(current) === JSON.stringify(list) ? current : list
      );
      setAccountsLoaded(true);
      return list;
    } catch (failure) {
      // 403 : l'onglet Messagerie entier a été retiré de la session ouverte.
      if (failure?.status === 403) await refreshUser().catch(() => {});
      return null;
    }
  }, [refreshUser]);

  useEffect(() => {
    if (accountsRequested.current) return undefined;
    accountsRequested.current = true;
    let active = true;
    (async () => {
      try {
        const list = await api.get("/mail/accounts");
        if (active) {
          setAccounts(list);
          setAccountsLoaded(true);
        }
      } catch (failure) {
        if (active) setError(failure?.detail || "Impossible de charger les comptes.");
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  // Préférences (T16) : rechargées quand l'utilisateur change, enregistrées à
  // chaque modification — toujours sous la clé de l'utilisateur courant.
  useEffect(() => {
    setPrefs(loadPrefs(userId));
  }, [userId]);

  useEffect(() => {
    savePrefs(userId, prefs);
  }, [userId, prefs]);

  // Modèles de réponse (T17) : même cycle que les préférences — rechargés au
  // changement d'utilisateur, enregistrés à chaque modification.
  useEffect(() => {
    setTemplates(loadTemplates(userId));
  }, [userId]);

  useEffect(() => {
    saveTemplates(userId, templates);
  }, [userId, templates]);

  // Synchronisation (T18) : états JMAP propres à l'utilisateur, rechargés au
  // changement de compte — jamais d'état hérité d'une session précédente.
  useEffect(() => {
    syncStatesRef.current = loadSyncStates(userId);
  }, [userId]);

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
    if (activeMailboxId === null || !activeFolderId || scheduledView) return undefined;
    let active = true;
    // Annulation (T21) : une nouvelle portée rend la requête en vol obsolète ;
    // on l'interrompt au lieu de laisser sa réponse écraser la vue courante.
    const controller = new AbortController();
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
        const result = await api.get(`/mail/threads?${search.toString()}`, {
          signal: controller.signal,
        });
        if (active) setThreads(result);
        // Copie locale (T18) : la liste reste consultable hors connexion.
        void cacheThreadsList(
          activeMailboxId,
          { folderId: activeFolderId, page, query },
          result
        );
        if (active) setOffline((current) => ({ ...current, local: false }));
      } catch (failure) {
        if (!active) return;
        const cached = await getCachedThreadsList(activeMailboxId, {
          folderId: activeFolderId,
          page,
          query,
        });
        if (cached && cached.items) {
          setThreads(cached);
          setOffline((current) => ({ ...current, local: true }));
        } else {
          setError(failure?.detail || "Impossible de charger les conversations.");
        }
      } finally {
        if (active) setLoadingThreads(false);
      }
    })();
    return () => {
      active = false;
      controller.abort();
    };
  }, [activeMailboxId, activeFolderId, scheduledView, query, page, reloadToken]);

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
    // Annulation (T21) : ouvrir un autre fil interrompt la requête précédente.
    const controller = new AbortController();
    (async () => {
      setLoadingThread(true);
      setError("");
      try {
        const detail = await api.get(
          `/mail/threads/${encodeURIComponent(threadParam)}?mailbox_id=${activeMailboxId}`,
          { signal: controller.signal }
        );
        if (!active) return;
        setActiveThread(detail);
        // Copie locale (T18) : le fil ouvert reste lisible hors connexion.
        void cacheThread(activeMailboxId, threadParam, detail);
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
        if (!active) return;
        // Copie locale (T18) : le fil déjà ouvert reste lisible hors connexion.
        const cached = await getCachedThread(activeMailboxId, threadParam);
        if (cached) {
          setActiveThread(cached);
          setOffline((current) => ({ ...current, local: true }));
        } else {
          setError(failure?.detail || "Impossible d'ouvrir cette conversation.");
        }
      } finally {
        if (active) setLoadingThread(false);
      }
    })();
    return () => {
      active = false;
      controller.abort();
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

  // --- Notifications bureau (T20) ------------------------------------------
  // Opt-in et honnêtes : on ne signale que les fils **non lus réellement
  // nouveaux** pour la portée affichée. La comparaison se fait à la fin d'un
  // chargement (transition `loadingThreads` vrai → faux) : la première liste
  // d'une portée sert de référence, sans alerte — ni au tout premier affichage,
  // ni au changement de dossier, de page ou de recherche. L'alerte s'appuie sur
  // la synchronisation déjà en place (SSE + sondage) : l'onglet reste requis.
  const notificationsEnabled = Boolean(prefs.notifications);
  const notifRef = useRef({ loading: false, scope: null, ids: new Set() });

  useEffect(() => {
    const wasLoading = notifRef.current.loading;
    notifRef.current.loading = loadingThreads;
    if (!wasLoading || loadingThreads) return;
    if (
      !notificationsEnabled ||
      typeof Notification === "undefined" ||
      Notification.permission !== "granted"
    ) {
      return;
    }
    const scope = `${activeMailboxId}:${activeFolderId}:${query}:${page}`;
    const items = threads.items || [];
    if (notifRef.current.scope !== scope) {
      notifRef.current.scope = scope;
      notifRef.current.ids = new Set(items.map((item) => item.thread_id));
      return;
    }
    const fresh = items.filter((item) => item.is_unread && !notifRef.current.ids.has(item.thread_id));
    notifRef.current.ids = new Set(items.map((item) => item.thread_id));
    for (const item of fresh.slice(0, 3)) {
      try {
        const alert = new Notification(item.subject || "Nouveau message", {
          body: item.from?.name || item.from?.email || "Nouveau message",
          tag: item.thread_id,
        });
        alert.onclick = () => {
          window.focus();
          openThread(item.thread_id);
        };
      } catch {
        /* notification refusée par le navigateur : on continue sans */
      }
    }
  }, [
    loadingThreads,
    threads,
    notificationsEnabled,
    activeMailboxId,
    activeFolderId,
    query,
    page,
    openThread,
  ]);

  // --- Envois programmés / différés (T14) ----------------------------------
  // Une remise est propre à une adresse : la vue n'existe qu'en mono-boîte.
  const loadScheduled = useCallback(async () => {
    if (activeMailboxId === null || activeMailboxId === "all") {
      setScheduled({ items: [] });
      return;
    }
    setLoadingScheduled(true);
    setError("");
    try {
      const result = await api.get(`/mail/scheduled?mailbox_id=${activeMailboxId}`);
      setScheduled(result);
    } catch (failure) {
      setError(failure?.detail || "Impossible de charger les envois programmés.");
    } finally {
      setLoadingScheduled(false);
    }
  }, [activeMailboxId]);

  /** Annule une remise retenue : le message **revient dans Brouillons**. */
  const cancelScheduledSend = useCallback(async (mailboxId, submissionId) => {
    setError("");
    try {
      await api.post(`/mail/scheduled/${encodeURIComponent(submissionId)}`, {
        mailbox_id: mailboxId,
        action: "cancel",
      });
      setUndoToast(null);
      setReloadToken((token) => token + 1);
      return true;
    } catch (failure) {
      setError(failure?.detail || "Cet envoi n’a pas pu être annulé.");
      setUndoToast(null);
      return false;
    }
  }, []);

  /** Replanifie un envoi retenu à une nouvelle date (fuseau explicite côté API). */
  const rescheduleScheduled = useCallback(
    async (mailboxId, submissionId, sendAt) => {
      setError("");
      try {
        await api.post(`/mail/scheduled/${encodeURIComponent(submissionId)}`, {
          mailbox_id: mailboxId,
          action: "reschedule",
          send_at: sendAt,
        });
        await loadScheduled();
        return true;
      } catch (failure) {
        setError(failure?.detail || "Cet envoi n’a pas pu être replanifié.");
        return false;
      }
    },
    [loadScheduled]
  );

  const dismissUndoToast = useCallback(() => setUndoToast(null), []);

  // Chargement des envois retenus dès que la vue « Programmés » est ouverte.
  useEffect(() => {
    if (!scheduledView) return undefined;
    loadScheduled();
    return undefined;
  }, [scheduledView, loadScheduled, reloadToken]);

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

  // --- Mode hors connexion (T18 — tranche B) --------------------------------
  // Le cache local n'existe que si l'utilisateur l'a activé : on déclare la
  // session (utilisateur, organisation, réglages) à chaque changement. Désactiver
  // le mode — ou basculer sur un appareil partagé — efface ce qui est conservé.
  const refreshOfflineMeta = useCallback(async () => {
    if (!offlineEnabled) {
      setOffline((current) => ({ ...current, pending: 0, count: 0, bytes: 0 }));
      return;
    }
    const pending = await countQueued();
    const info = await cacheStats();
    setOffline((current) => ({ ...current, pending, count: info.count, bytes: info.bytes }));
  }, [offlineEnabled]);

  useEffect(() => {
    setSession({ user, enabled: offlineEnabled, shared: sharedDevice });
    const previous = prevOfflineRef.current;
    if ((previous.enabled && !offlineEnabled) || (!previous.shared && sharedDevice)) {
      void purgeUser(userId).then(refreshOfflineMeta);
    }
    prevOfflineRef.current = { enabled: offlineEnabled, shared: sharedDevice };
    void refreshOfflineMeta();
  }, [user, userId, offlineEnabled, sharedDevice, refreshOfflineMeta]);

  // Rejeu de la file d'attente : les actions de classement et les brouillons
  // partent dès que le réseau revient, dans l'ordre. Un refus définitif (4xx) est
  // abandonné ; une panne réseau laisse l'action en file pour un nouvel essai.
  const replayQueue = useCallback(async () => {
    if (!offlineEnabled || replayBusyRef.current) return;
    if (typeof navigator !== "undefined" && !navigator.onLine) return;
    replayBusyRef.current = true;
    try {
      const queued = await listQueued();
      if (!queued.length) return;
      const settled = [];
      let applied = false;
      for (const entry of queued) {
        try {
          if (entry.kind === "action") await api.post("/mail/messages/actions", entry.body);
          else if (entry.kind === "patch") {
            await api.patch(
              `/mail/messages/${encodeURIComponent(entry.body.messageId)}`,
              entry.body.patch
            );
          } else if (entry.kind === "draft") await api.post("/mail/drafts", entry.body);
          settled.push(entry.key);
          applied = true;
        } catch (failure) {
          const status = failure?.status;
          if (typeof status === "number" && status >= 400 && status < 500) settled.push(entry.key);
        }
      }
      if (settled.length) await clearQueued(settled);
      await refreshOfflineMeta();
      if (applied) setReloadToken((token) => token + 1);
    } finally {
      replayBusyRef.current = false;
    }
  }, [offlineEnabled, refreshOfflineMeta]);

  // Retour du réseau : on rejoue la file sans attendre le prochain réveil.
  useEffect(() => {
    const onOnline = () => {
      setOffline((current) => ({ ...current, online: true }));
      replayQueue();
    };
    const onOffline = () => setOffline((current) => ({ ...current, online: false }));
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [replayQueue]);

  /** Vide le cache et la file de l'utilisateur courant (bouton des Réglages). */
  const purgeOffline = useCallback(async () => {
    await purgeUser(userId);
    setOffline((current) => ({ ...current, local: false }));
    await refreshOfflineMeta();
  }, [userId, refreshOfflineMeta]);

  /**
   * Met une action de classement (ou une sauvegarde de brouillon) en attente :
   * elle sera rejouée à la reconnexion. Renvoie `false` si le mode est inactif.
   */
  const queueOfflineAction = useCallback(
    async (mailboxId, entry) => {
      if (!offlineEnabled) return false;
      await enqueueAction(mailboxId, entry);
      await refreshOfflineMeta();
      return true;
    },
    [offlineEnabled, refreshOfflineMeta]
  );

  const patchMessage = useCallback(
    async (messageId, patch) => {
      if (activeMailboxId === null) return;
      try {
        await api.patch(`/mail/messages/${encodeURIComponent(messageId)}`, {
          mailbox_id: activeMailboxId,
          ...patch,
        });
      } catch (failure) {
        // Classement hors connexion (T18) : un raté réseau met la modification
        // en file ; un refus métier remonte tel quel.
        const queued =
          isOfflineFailure(failure) && activeMailboxId !== "all"
            ? await queueOfflineAction(activeMailboxId, {
                kind: "patch",
                body: { messageId, patch: { mailbox_id: activeMailboxId, ...patch } },
              })
            : false;
        if (!queued) throw failure;
      }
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
    [activeMailboxId, queueOfflineAction]
  );

  // --- Synchronisation (T18) : fraîcheur des vues ---------------------------
  // On suit les états JMAP de la portée affichée. Un événement de push, un retour
  // au premier plan, une reconnexion réseau ou le sondage de secours déclenche le
  // même **rattrapage** : on demande au serveur ce qui a bougé depuis nos états
  // connus et on ne recharge la vue que si un type suivi a effectivement changé.
  // Un état trop ancien (`resync`) est traité comme un changement. La
  // synchronisation est mono-boîte ; la vue unifiée interroge chaque adresse.
  const reconcileScope = useCallback(async () => {
    if (activeMailboxId === null || !activeFolderId) return undefined;
    if (syncBusyRef.current) return undefined;
    syncBusyRef.current = true;
    try {
      const targets =
        activeMailboxId === "all" ? accounts.map((box) => box.id) : [activeMailboxId];
      let changed = false;
      for (const mailboxId of targets) {
        const known = syncStatesRef.current[mailboxId];
        try {
          const result = await api.post(
            `/mail/sync/changes?mailbox_id=${mailboxId}`,
            { states: known || {} }
          );
          syncStatesRef.current = {
            ...syncStatesRef.current,
            [mailboxId]: result?.states || {},
          };
          if (Object.values(result?.changed || {}).some(Boolean)) changed = true;
        } catch {
          /* réseau indisponible : on retentera au prochain réveil */
        }
      }
      saveSyncStates(userId, syncStatesRef.current);
      if (changed) {
        await reloadFolders();
        setReloadToken((token) => token + 1);
      }
    } finally {
      syncBusyRef.current = false;
    }
    return undefined;
  }, [activeMailboxId, activeFolderId, accounts, userId, reloadFolders]);

  // Push natif : abonnement au flux SSE de la boîte en cours. On lit le flux en
  // `fetch` (le jeton voyage dans l'en-tête `Authorization`) ; toute coupure est
  // silencieuse, le sondage ci-dessous prend alors le relais.
  useEffect(() => {
    if (activeMailboxId === null || activeMailboxId === "all" || !activeFolderId) {
      return undefined;
    }
    const controller = new AbortController();
    let stopped = false;
    (async () => {
      try {
        // Jeton de la **session de l'onglet** : si elle a été remplacée, on
        // n'ouvre pas le flux sous une autre identité (les requêtes restent liées
        // à la session qui les a déclenchées).
        const token = currentToken();
        if (!token) return;
        const response = await fetch(
          `/api/mail/sync/events?mailbox_id=${activeMailboxId}`,
          {
            headers: { Authorization: `Bearer ${token}` },
            signal: controller.signal,
          }
        );
        if (!response.ok || !response.body) return;
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (!stopped) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let boundary = buffer.indexOf("\n\n");
          while (boundary !== -1) {
            const frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            if (/^data:/m.test(frame)) reconcileScope();
            boundary = buffer.indexOf("\n\n");
          }
        }
      } catch {
        /* flux coupé : on retombe sur le sondage */
      }
    })();
    return () => {
      stopped = true;
      controller.abort();
    };
  }, [activeMailboxId, activeFolderId, reconcileScope]);

  // Réveils : retour au premier plan, reconnexion réseau, sondage de secours.
  // Le sondage couvre les push indisponibles (proxy, serveur sans `eventSourceUrl`)
  // et rattrape les événements manqués pendant une coupure.
  useEffect(() => {
    if (activeMailboxId === null || !activeFolderId) return undefined;
    const wake = () => {
      if (document.visibilityState === "hidden") return;
      reconcileScope();
      // Relecture des droits branchée sur la synchronisation : une boîte — ou
      // l'onglet Messagerie entier — retiré pendant la session est détecté au
      // prochain réveil, sans recharger la page.
      refreshAccounts();
      replayQueue();
    };
    window.addEventListener("focus", wake);
    window.addEventListener("online", wake);
    document.addEventListener("visibilitychange", wake);
    const timer = window.setInterval(wake, 30000);
    wake();
    return () => {
      window.removeEventListener("focus", wake);
      window.removeEventListener("online", wake);
      document.removeEventListener("visibilitychange", wake);
      window.clearInterval(timer);
    };
  }, [activeMailboxId, activeFolderId, reconcileScope, replayQueue, refreshAccounts]);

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
   * `until` porte l'échéance de la mise en attente (`snooze`, instant à fuseau).
   */
  const runAction = useCallback(
    async (action, { scope = false, threads = null, labelId = null, until = null } = {}) => {
      if (activeMailboxId === null) return null;
      const targets = threads ?? selection;
      const body = { action };
      if (labelId) body.label_id = labelId;
      if (until) body.until = until;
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
        // Hors connexion (T18) : une commande de classement est mise en file et
        // rejouée à la reconnexion. En vue unifiée la cible n'est pas unique :
        // on ne devine pas les boîtes, l'échec remonte tel quel.
        if (isOfflineFailure(failure) && activeMailboxId !== "all") {
          const queued = await queueOfflineAction(activeMailboxId, {
            kind: "action",
            body,
            label: ACTION_LABELS[action] || action,
          });
          if (queued) {
            setSelection([]);
            setReport({ action, queued: true, results: [] });
            return null;
          }
        }
        setError(failure?.detail || "L’action n’a pas pu être appliquée.");
        return null;
      }
    },
    [
      activeMailboxId,
      activeFolderId,
      query,
      selection,
      mailboxTarget,
      activeThread,
      updateSearch,
      queueOfflineAction,
    ]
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
      // Boîte de rédaction **figée à la création** : une réponse ou un transfert
      // impose la boîte du fil ; un nouveau message prend la boîte active. Dans
      // « Toutes les boîtes », aucun repli silencieux : on invite à en choisir une
      // dans le sélecteur du haut (la rédaction n'est rattachée à aucune adresse).
      const mailboxId =
        partial.mailboxId ?? (activeMailboxId === "all" ? null : activeMailboxId);
      if (mailboxId === null || mailboxId === undefined) {
        setError("Choisis une boîte dans le sélecteur du haut pour rédiger un message.");
        return null;
      }
      const account = accounts.find((box) => box.id === mailboxId);
      const compose = {
        ...emptyCompose(mailboxId),
        ...partial,
        attachments: (partial.attachments || []).map(asAttachment),
        htmlBody: `${partial.htmlBody || ""}${signatureBlock(account)}`,
        // Photo de signature : l'aperçu local est posé avec le bloc ; la
        // préparation serveur démarre au montage de la fenêtre (une seule fois).
        signaturePhoto: initialSignaturePhoto(account),
      };
      replaceComposes([...composesRef.current, compose]);
      return compose.id;
    },
    [accounts, activeMailboxId, replaceComposes]
  );

  /**
   * Boîte d'un fil affiché : déduite de l'identifiant en vue unifiée (`boîte:msg`).
   * Nulle si le fil n'expose pas de boîte propriétaire exploitable.
   */
  const threadMailboxId =
    activeMailboxId === "all"
      ? mailboxFromParam(String((activeThread?.thread_id || "").split(":")[0]))
      : activeMailboxId;

  /**
   * Ouvre une réponse (ou une réponse à tous) sur la conversation affichée (T19).
   * Exposée dans le fournisseur — et non dans le volet de lecture — pour que les
   * raccourcis clavier globaux (« r », « a ») partagent exactement la même
   * commande que les boutons.
   */
  const openReply = useCallback(
    (message = null, all = false) => {
      const messages = activeThread?.messages || [];
      const target = message || messages[messages.length - 1];
      if (!target) return null;
      // Vue agrégée : on ouvre la boîte propriétaire du fil avant d'afficher la
      // rédaction, pour qu'elle y soit rattachée et visible.
      if (activeMailboxId === "all" && threadMailboxId) {
        navigate(`/messagerie/${threadMailboxId}`);
      }
      const own = accounts.map((box) => box.address);
      const { to, cc } = replyRecipients(target, { all, own });
      return openCompose({
        mailboxId: threadMailboxId,
        mode: all ? "replyAll" : "reply",
        to: to.join(", "),
        cc: cc.join(", "),
        showCc: cc.length > 0,
        subject: replySubject(activeThread?.subject, "Re"),
        inReplyTo: target.id || null,
        htmlBody: quoteReply(target),
      });
    },
    [activeThread, accounts, threadMailboxId, openCompose, activeMailboxId, navigate]
  );

  /** Prépare un transfert : objet, citation et pièces jointes d'origine repris (T19). */
  const openForward = useCallback(
    (message = null) => {
      const messages = activeThread?.messages || [];
      const target = message || messages[messages.length - 1];
      if (!target) return null;
      // Vue agrégée : on ouvre la boîte propriétaire du fil avant la rédaction.
      if (activeMailboxId === "all" && threadMailboxId) {
        navigate(`/messagerie/${threadMailboxId}`);
      }
      return openCompose({
        mailboxId: threadMailboxId,
        mode: "forward",
        subject: replySubject(activeThread?.subject, "Fwd"),
        htmlBody: quoteForward(target, activeThread?.subject),
        // Les fichiers d'origine sont repris tels quels : référence autorisée
        // (`blob_id`), nom, taille et type MIME conservés — le PDF transféré
        // reste ainsi prévisualisable et retirable sous le corps.
        attachments: (target.attachments || []).map((file) => ({
          blob_id: file.blob_id,
          name: file.name,
          size: file.size,
          type: file.type,
        })),
      });
    },
    [activeThread, threadMailboxId, openCompose, activeMailboxId, navigate]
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
      // Le **suivi de sauvegarde** est conservé : une sauvegarde peut être encore
      // en vol quand la fenêtre se ferme. Le garder vivant **sérialise** une
      // fermeture suivie d'une reprise rapide — la seconde sauvegarde attend la
      // confirmation du `draft_id` de la première au lieu de créer un doublon.
      sendTrackers.current.delete(id);
      replaceComposes(composesRef.current.filter((compose) => compose.id !== id));
    },
    [replaceComposes]
  );

  /**
   * Prépare la photo de signature d'une composition **une seule fois par
   * rédaction et par boîte** : le serveur lit le fichier Drive avec l'identité
   * autorisée, le dépose chez Stalwart et renvoie `{ blob_id, cid }`. Un garde
   * par composition absorbe les appels concurrents (montage de la fenêtre
   * **et** « Réessayer »). Une réponse **tardive** n'est appliquée que si la
   * rédaction existe encore, vise la **même boîte** et n'a pas été devancée par
   * une préparation plus récente : elle ne peut donc pas se perdre sur une autre
   * rédaction ni une autre boîte.
   */
  const prepareSignaturePhoto = useCallback(
    async (id) => {
      const compose = composesRef.current.find((item) => item.id === id);
      const photo = compose?.signaturePhoto;
      if (!compose || !photo) return;
      const mailboxId = compose.mailboxId;
      const inFlight = photoPrepRef.current.get(id);
      if (inFlight && Number(inFlight.mailboxId) === Number(mailboxId)) return;
      const token = (inFlight?.token || 0) + 1;
      photoPrepRef.current.set(id, { token, mailboxId });

      /** Applique une réponse **encore pertinente** pour cette rédaction. */
      const apply = (patch) => {
        const guard = photoPrepRef.current.get(id);
        const current = composesRef.current.find((item) => item.id === id);
        if (!guard || guard.token !== token) return; // devancée
        if (!current || Number(current.mailboxId) !== Number(mailboxId)) return; // autre boîte
        updateCompose(id, {
          signaturePhoto: { ...(current.signaturePhoto || {}), ...patch },
        });
      };

      updateCompose(id, { signaturePhoto: { ...photo, status: "preparing", error: "" } });
      try {
        const result = await api.post(`/mail/accounts/${mailboxId}/signature-photo/prepare`);
        apply({
          status: "ready",
          cid: result?.cid || null,
          blob_id: result?.blob_id || null,
          name: result?.name || "",
          size: result?.size || 0,
          type: result?.type || "",
          error: "",
        });
      } catch (failure) {
        apply({
          status: "error",
          error: failure?.detail || "La photo de signature n’a pas pu être préparée.",
        });
      } finally {
        const guard = photoPrepRef.current.get(id);
        if (guard?.token === token) photoPrepRef.current.delete(id);
      }
    },
    [updateCompose]
  );

  /**
   * Charge utile d'enregistrement/envoi. Seules les pièces jointes **déposées**
   * sont envoyées ; `inline_ids` reprend les références des images incorporées
   * (`cid`) pour que le serveur les rattache au corps (`disposition: inline`).
   *
   * Photo de signature : à l'**envoi** seulement (`forSend`), le `src` d'aperçu
   * local du corps est remplacé par la référence `cid:` durable et la photo est
   * ajoutée aux `attachment_ids`/`inline_ids` — le destinataire la voit donc
   * **sans accès au dossier Drive**. Les brouillons gardent l'aperçu local.
   */
  const composePayload = (compose, { forSend = false } = {}) => {
    const ready = (compose.attachments || []).filter(attachmentReady);
    const photo = compose.signaturePhoto;
    const inlinePhoto = forSend && photo?.status === "ready" && photo.blob_id;
    const payload = {
      mailbox_id: compose.mailboxId,
      to: parseRecipients(compose.to),
      cc: parseRecipients(compose.cc),
      bcc: parseRecipients(compose.bcc),
      subject: compose.subject,
      html_body: compose.htmlBody,
      in_reply_to: compose.inReplyTo,
      draft_id: compose.draftId,
      // Clé stable par intention : le serveur garantit une seule remise par clé.
      client_key: compose.clientKey,
      // Les pièces jointes téléversées portent `blob_id` ; les fichiers repris
      // d'un transfert conservent la même référence (`blob_id`) : une seule
      // forme d'identifiant, le repli `blobId` reste toléré.
      attachment_ids: ready.map((item) => item.blob_id ?? item.blobId),
      inline_ids: ready.filter((item) => item.cid && item.blob_id).map((item) => item.blob_id),
    };
    if (forSend) {
      if (inlinePhoto) {
        payload.html_body = mapSignaturePhoto(compose.htmlBody, `cid:${photo.cid}`);
        payload.attachment_ids = [...payload.attachment_ids, photo.blob_id];
        payload.inline_ids = [...payload.inline_ids, photo.blob_id];
      } else {
        // « Envoyer sans photo », photo indisponible, ou simple marqueur sans
        // état (boîte devenue non éligible) : on retire uniquement l'image ; le
        // texte de signature et le reste du message sont préservés, et aucune
        // URL d'aperçu locale ne part vers le destinataire.
        payload.html_body = mapSignaturePhoto(compose.htmlBody, null);
      }
    }
    // Envoi retenu (T14) : date programmée **ou** délai d'annulation, jamais les
    // deux (le serveur le refuserait). Absents ⇒ envoi immédiat (T13).
    if (compose.sendAt) payload.send_at = compose.sendAt;
    else payload.undo_delay = compose.undoDelay ?? 5;
    return payload;
  };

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
        saveLocalDraft(userId, compose);
        tracker.pending = false;
        const token = (tracker.token += 1);
        updateCompose(id, { status: "saving", error: "" });
        try {
          const result = await api.post("/mail/drafts", composePayload(compose));
          if (tracker.token !== token) return result.draft_id; // réponse dépassée
          updateCompose(id, { draftId: result.draft_id });
          const open = composesRef.current.find((item) => item.id === id);
          // La fenêtre a pu être fermée pendant la requête. Si elle est encore
          // ouverte, la copie récupérable reprend son contenu courant ; sinon on
          // n'applique **que** le `draft_id` confirmé à la copie locale la plus
          // récente — la fermeture a pu y écrire un texte postérieur à celui
          // capturé au lancement, qu'il ne faut pas remplacer.
          if (open) saveLocalDraft(userId, { ...open, draftId: result.draft_id });
          else markLocalDraftConfirmed(userId, id, result.draft_id);
          setResumableDrafts((current) =>
            current.map((entry) =>
              entry.id === id ? { ...entry, draftId: result.draft_id } : entry
            )
          );
          if (!open) return result.draft_id;
          if (tracker.pending) return run(); // édition pendant l'enregistrement
          updateCompose(id, { status: "saved" });
          return result.draft_id;
        } catch (failure) {
          if (tracker.token !== token) return null;
          // Un 409 signale qu'une autre sauvegarde a remplacé ce brouillon :
          // la copie locale est conservée et reste « à reprendre ».
          const conflict = failure?.status === 409;
          // Hors connexion (T18) : la sauvegarde du brouillon est mise en file
          // et rejouée à la reconnexion. L'envoi, lui, reste bloqué.
          if (!conflict && isOfflineFailure(failure)) {
            const queued = await queueOfflineAction(compose.mailboxId, {
              kind: "draft",
              body: composePayload(compose),
              label: "brouillon",
            });
            if (queued) {
              updateCompose(id, { status: "pending", error: "" });
              return null;
            }
          }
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
    [userId, updateCompose, queueOfflineAction]
  );

  /**
   * Ferme la fenêtre après une tentative immédiate d'enregistrement. La copie
   * locale reste **récupérable** : fermer n'abandonne pas le brouillon, il reste
   * listé dans Brouillons et reprenable par « Reprendre », même si la sauvegarde
   * serveur a échoué (`saveLocalDraft` est écrit avant tout aller-retour).
   */
  const closeCompose = useCallback(
    (id) => {
      const compose = composesRef.current.find((item) => item.id === id);
      // La dernière version du texte est **toujours** écrite en local, même si une
      // sauvegarde serveur est déjà en vol : la frappe la plus récente ne doit
      // jamais dépendre de la réponse en cours pour survivre à l'actualisation.
      if (compose && hasContent(compose)) saveLocalDraft(userId, compose);
      saveCompose(id);
      removeCompose(id);
      if (compose && hasContent(compose)) {
        setResumableDrafts((current) =>
          current.some((entry) => entry.id === id)
            ? current.map((entry) => (entry.id === id ? compose : entry))
            : [...current, compose]
        );
      }
    },
    [saveCompose, removeCompose, userId]
  );

  /**
   * Reprend une copie locale : ouvre **une seule** fenêtre de rédaction, en
   * réutilisant l'identifiant d'application, le `draftId` et la `clientKey` de
   * la copie (aucun doublon côté serveur). Un second appel — double clic —
   * retrouve la fenêtre déjà ouverte au lieu d'en créer une seconde.
   */
  const resumeDraft = useCallback(
    (id) => {
      const existing = composesRef.current.find((compose) => compose.id === id);
      if (existing) return existing.id;
      const entry = resumableDrafts.find((compose) => compose.id === id);
      if (!entry) return null;
      // Photo de signature : le corps repris porte encore son marqueur. On
      // **réutilise la référence déjà préparée** (`cid`/`blob_id` valides) quand
      // la copie en porte une ; sinon on reconstitue l'état de préparation pour
      // **redéposer une seule fois**, sans doubler la signature.
      const account = accounts.find((box) => box.id === entry.mailboxId);
      const hasPhotoMarker = /data-signature-photo/.test(entry.htmlBody || "");
      const compose = {
        ...entry,
        attachments: (entry.attachments || []).map((item) => ({ ...item })),
        signaturePhoto: hasPhotoMarker
          ? reusableSignaturePhoto(entry.signaturePhoto) || initialSignaturePhoto(account)
          : null,
        status: "idle",
        error: "",
        minimized: false,
        maximized: false,
      };
      replaceComposes([...composesRef.current, compose]);
      return compose.id;
    },
    [accounts, resumableDrafts, replaceComposes]
  );

  /**
   * Envoie puis ferme. Si un enregistrement est en vol, on l'attend d'abord pour
   * envoyer avec le `draftId` confirmé : le brouillon intermédiaire est bien
   * remplacé, et une réponse tardive ne peut plus le faire réapparaître.
   *
   * Si un dépôt de pièce jointe est encore en cours, on l'**attend** aussi avant
   * d'envoyer (comportement explicite : « envoyer pendant un upload ») ; une
   * pièce jointe en échec ou annulée bloque l'envoi plutôt que d'être omise.
   */
  const sendCompose = useCallback(
    async (id) => {
      // Un envoi déjà en vol pour cette composition n'est jamais relancé : un clic
      // suivant (double clic, double onglet) attend le même résultat.
      const inflight = sendTrackers.current.get(id);
      if (inflight) return inflight;

      const run = async () => {
        const tracker = saveTrackers.current.get(id);
        if (tracker?.inflight) {
          try {
            await tracker.inflight;
          } catch {
            /* un échec de sauvegarde ne bloque pas l'envoi */
          }
        }
        const pending = [...uploadsRef.current.values()]
          .filter((entry) => entry.composeId === id)
          .map((entry) => entry.promise);
        if (pending.length) {
          updateCompose(id, { status: "sending", error: "" });
          await Promise.allSettled(pending);
        }
        const compose = composesRef.current.find((item) => item.id === id);
        if (!compose) return false;
        // La photo de signature se prépare encore : on n'envoie pas un message
        // dont la photo serait absente sans que l'utilisateur l'ait décidé.
        if (compose.signaturePhoto?.status === "preparing") {
          updateCompose(id, {
            status: "error",
            error: "La photo de signature se prépare encore : patiente un instant, ou envoie sans photo.",
          });
          return false;
        }
        const blocked = (compose.attachments || []).find((item) => !attachmentReady(item));
        if (blocked) {
          updateCompose(id, {
            status: "error",
            error: "Une pièce jointe est en cours, en échec ou annulée : relance-la, annule-la ou retire-la.",
          });
          return false;
        }
        updateCompose(id, { status: "sending", error: "" });
        try {
          const result = await api.post("/mail/send", composePayload(compose, { forSend: true }));
          // Issue incertaine (202) : le message a peut-être été accepté. On garde
          // la composition et sa copie locale pour réconcilier — jamais un rejeu.
          if (result && result.status === "uncertain") {
            updateCompose(id, {
              status: "uncertain",
              error: result.detail || UNCERTAIN_MESSAGE,
            });
            return false;
          }
          // Envoi accepté : la copie locale n'a plus rien à reprendre.
          clearLocalDraft(userId, id);
          setResumableDrafts((current) => current.filter((entry) => entry.id !== id));
          removeCompose(id);
          setReloadToken((token) => token + 1);
          // Envoi **retenu** (T14) : la remise est différée côté serveur ; on
          // propose l'annonce au clavier (annulation) sans mentir sur l'état.
          if (result && result.status === "scheduled") {
            setUndoToast({
              submissionId: result.submission_id,
              mailboxId: compose.mailboxId,
              subject: compose.subject,
              sendAt: result.send_at,
              delaySeconds: result.delay_seconds ?? null,
              canCancel: result.can_cancel !== false,
            });
          }
          return true;
        } catch (failure) {
          // La photo **préparée** d'un brouillon repris peut avoir **expiré**
          // côté serveur (blob temporaire purgé) : le refus (422) est certain.
          // On ramène la photo à son état d'échec pour proposer « Réessayer »
          // (nouveau dépôt, **même** clé d'idempotence) ou « Envoyer sans
          // photo » (texte, signature écrite et autres pièces conservés) — sans
          // jamais rejouer l'envoi automatiquement.
          if (compose.signaturePhoto?.status === "ready" && isExpiredReference(failure)) {
            updateCompose(id, {
              signaturePhoto: {
                ...compose.signaturePhoto,
                status: "error",
                error: EXPIRED_PHOTO_MESSAGE,
              },
              status: "error",
              error: EXPIRED_PHOTO_MESSAGE,
            });
            return false;
          }
          updateCompose(id, {
            status: "error",
            error: failure?.detail || "L'envoi a échoué. Ton message est conservé.",
          });
          return false;
        }
      };

      const promise = run().finally(() => sendTrackers.current.delete(id));
      sendTrackers.current.set(id, promise);
      return promise;
    },
    [userId, updateCompose, removeCompose]
  );

  /**
   * Envoie malgré une photo indisponible : l'image est retirée à l'envoi, le
   * texte de signature et le reste du message sont **préservés**.
   */
  const sendWithoutSignaturePhoto = useCallback(
    (id) => {
      const compose = composesRef.current.find((item) => item.id === id);
      if (!compose) return false;
      updateCompose(id, {
        signaturePhoto: { ...(compose.signaturePhoto || {}), status: "skipped" },
      });
      return sendCompose(id);
    },
    [sendCompose, updateCompose]
  );

  /** Remplace l'état d'une pièce jointe identifiée par sa clé. */
  const patchAttachment = useCallback(
    (id, key, values) => {
      replaceComposes(
        composesRef.current.map((compose) =>
          compose.id === id
            ? {
                ...compose,
                attachments: (compose.attachments || []).map((item) =>
                  item.key === key ? { ...item, ...values } : item
                ),
              }
            : compose
        )
      );
    },
    [replaceComposes]
  );

  /**
   * Dépose une pièce jointe : progression, annulation et nouvelle tentative.
   * Renvoie la promesse du dépôt (résolue en `null` en cas d'échec/annulation),
   * ce qui permet à la fenêtre d'insérer une image incorporée dès qu'elle est prête.
   */
  const startUpload = useCallback(
    (id, item) => {
      const compose = composesRef.current.find((entry) => entry.id === id);
      if (!compose || !item?.file) return Promise.resolve(null);
      const form = new FormData();
      form.append("file", item.file, item.name);
      form.append("mailbox_id", String(compose.mailboxId));
      if (item.inline) form.append("inline", "true");
      const controller = new AbortController();
      const promise = uploadFile("/mail/attachments", form, {
        signal: controller.signal,
        onProgress: (ratio) => patchAttachment(id, item.key, { progress: ratio }),
      })
        .then((result) => {
          const done = {
            blob_id: result.blob_id,
            name: result.name || item.name,
            size: result.size ?? item.size,
            type: result.type || item.type,
            cid: result.cid || null,
            inline: Boolean(item.inline),
            status: "done",
            progress: 1,
            error: "",
            // Dépôt **confirmé** : la référence du message d'origine a rempli son
            // rôle (elle n'est plus utile pour relancer une récupération).
            source: null,
          };
          patchAttachment(id, item.key, done);
          return done;
        })
        .catch((failure) => {
          if (failure?.name === "AbortError") {
            patchAttachment(id, item.key, { status: "canceled", error: "Dépôt annulé." });
            return null;
          }
          patchAttachment(id, item.key, {
            status: "error",
            error: failure?.detail || "Le fichier n’a pas pu être joint.",
          });
          return null;
        })
        .finally(() => {
          uploadsRef.current.delete(item.key);
        });
      uploadsRef.current.set(item.key, { composeId: id, controller, promise });
      return promise;
    },
    [patchAttachment]
  );

  /** Ajoute un ou plusieurs fichiers à une composition et lance leur dépôt. */
  const addAttachments = useCallback(
    (id, files, { inline = false } = {}) => {
      const compose = composesRef.current.find((item) => item.id === id);
      const list = Array.from(files || []);
      if (!compose || !list.length) return [];
      const items = list.map((file) =>
        asAttachment({
          name: file.name,
          size: file.size,
          type: file.type || "application/octet-stream",
          status: "uploading",
          progress: 0,
          inline,
        })
      );
      items.forEach((item, index) => {
        item.file = list[index];
      });
      updateCompose(id, {
        attachments: [...(compose.attachments || []), ...items],
        error: "",
      });
      return items.map((item) => startUpload(id, item));
    },
    [startUpload, updateCompose]
  );

  /**
   * Ajoute une pièce « message d'origine » **en attente de récupération** :
   * elle porte sa référence (`source`) et n'est **pas** prête, ce qui **bloque
   * l'envoi** dès le premier instant et jusqu'à la fin du dépôt du `.eml`.
   * Renvoie la clé de la pièce (pour la convertir ensuite en fichier réel).
   */
  const prepareForwardSource = useCallback(
    (id, { name, source }) => {
      const compose = composesRef.current.find((item) => item.id === id);
      if (!compose) return null;
      const item = asAttachment({
        name: name || "message.eml",
        size: 0,
        type: "message/rfc822",
        status: "preparing",
        source,
      });
      updateCompose(id, { attachments: [...(compose.attachments || []), item], error: "" });
      return item.key;
    },
    [updateCompose]
  );

  /**
   * Récupère l'octet-source d'un message puis le dépose comme pièce jointe
   * ordinaire (`blob_id`). Tant que la promesse n'est pas résolue, la pièce
   * reste en attente et bloque l'envoi ; en cas d'échec elle passe en `error`
   * avec un message clair, ce qui laisse « Réessayer » (relance via `source`)
   * ou « Retirer » à la fenêtre de rédaction.
   */
  const resolveForwardSource = useCallback(
    (id, key, source, name) => {
      // Une même pièce n'est jamais récupérée deux fois en parallèle : la relance
      // (ouverture, reprise, « Réessayer ») réutilise la récupération en vol.
      const recoveryKey = `${id}:${key}`;
      const existing = recoveriesRef.current.get(recoveryKey);
      if (existing) return existing;
      const promise = (async () => {
        try {
          const { blob, filename } = await fetchMessageSource(source.messageId, source.mailboxId);
          const compose = composesRef.current.find((item) => item.id === id);
          const item = (compose?.attachments || []).find((entry) => entry.key === key);
          // La pièce a pu être retirée pendant la récupération : on abandonne.
          if (!item) return null;
          const fileName = filename || name || "message.eml";
          const file = new File([blob], fileName, { type: "message/rfc822" });
          patchAttachment(id, key, {
            file,
            name: fileName,
            size: file.size,
            type: file.type,
            // La référence est **conservée pendant le dépôt** : tant que la pièce
            // n'est pas confirmée (`done`), une actualisation doit pouvoir relancer
            // sa récupération. Elle n'est effacée qu'au dépôt réussi.
            source,
            status: "uploading",
            progress: 0,
            error: "",
          });
          return startUpload(id, { ...item, file, name: fileName });
        } catch (failure) {
          patchAttachment(id, key, {
            status: "error",
            error: failure?.detail || "Le message d’origine n’a pas pu être joint.",
          });
          return null;
        }
      })().finally(() => {
        recoveriesRef.current.delete(recoveryKey);
      });
      recoveriesRef.current.set(recoveryKey, promise);
      return promise;
    },
    [patchAttachment, startUpload]
  );

  /**
   * Transfert **en pièce jointe** (T20) : le message d'origine (`message/rfc822`)
   * est joint tel quel à une nouvelle composition, sans citation inline. Une
   * pièce en attente est posée **dès l'ouverture** : elle porte la référence du
   * message à récupérer et **bloque l'envoi** tant que le `.eml` n'est pas
   * récupéré puis déposé. On récupère ensuite l'octet-source par le flux
   * authentifié et on le dépose comme une pièce jointe ordinaire.
   */
  const openForwardAsAttachment = useCallback(
    async (message = null) => {
      const messages = activeThread?.messages || [];
      const target = message || messages[messages.length - 1];
      if (!target) return null;
      // Vue agrégée : on ouvre la boîte propriétaire du fil avant la rédaction.
      if (activeMailboxId === "all" && threadMailboxId) {
        navigate(`/messagerie/${threadMailboxId}`);
      }
      const id = openCompose({
        mailboxId: threadMailboxId,
        mode: "forward",
        subject: replySubject(activeThread?.subject, "Fwd"),
        htmlBody: "",
      });
      const source = { messageId: target.id, mailboxId: threadMailboxId };
      const key = prepareForwardSource(id, { name: "message.eml", source });
      if (key) resolveForwardSource(id, key, source, "message.eml");
      return id;
    },
    [
      activeThread,
      threadMailboxId,
      openCompose,
      activeMailboxId,
      navigate,
      prepareForwardSource,
      resolveForwardSource,
    ]
  );

  /** Interrompt un dépôt en cours ; la pièce reste en place, annulée. */
  const cancelAttachment = useCallback(
    (id, key) => {
      const entry = uploadsRef.current.get(key);
      if (!entry) {
        patchAttachment(id, key, { status: "canceled", error: "Dépôt annulé." });
        return;
      }
      entry.controller.abort();
    },
    [patchAttachment]
  );

  /** Relance le dépôt d'une pièce jointe en échec ou annulée. */
  const retryAttachment = useCallback(
    (id, key) => {
      const compose = composesRef.current.find((item) => item.id === id);
      const item = (compose?.attachments || []).find((entry) => entry.key === key);
      if (!item) return Promise.resolve(null);
      // Pièce « message d'origine » en échec : on relance la **récupération** du
      // `.eml` (elle n'a pas encore de `File`), puis son dépôt.
      if (item.source) {
        patchAttachment(id, key, { status: "preparing", progress: 0, error: "" });
        return resolveForwardSource(id, key, item.source, item.name);
      }
      if (!item.file) return Promise.resolve(null);
      patchAttachment(id, key, { status: "uploading", progress: 0, error: "" });
      return startUpload(id, item);
    },
    [patchAttachment, startUpload, resolveForwardSource]
  );

  /** Retire une pièce jointe (interrompt le dépôt s'il est encore en cours). */
  const removeAttachment = useCallback(
    (id, key) => {
      uploadsRef.current.get(key)?.controller.abort();
      uploadsRef.current.delete(key);
      replaceComposes(
        composesRef.current.map((compose) =>
          compose.id === id
            ? {
                ...compose,
                attachments: (compose.attachments || []).filter((item) => item.key !== key),
              }
            : compose
        )
      );
    },
    [replaceComposes]
  );

  // Récupération d'un `.eml` **relancée** pour toute composition exposée portant
  // une pièce non prête encore porteuse de sa `source` : `preparing`
  // (récupération) comme `uploading` (dépôt) sont des états **interrompus** par
  // une actualisation — on relance sa récupération, qui redépose ensuite. Couvre
  // l'ouverture, la reprise après fermeture **ou** actualisation, et une éventuelle
  // réponse perdue. Un **échec** (`error`) n'est pas relancé d'office — la fenêtre
  // propose « Réessayer ». La garde `recoveriesRef` empêche un double lancement ;
  // l'envoi reste bloqué (`attachmentReady`) jusqu'au dépôt **confirmé** ou au
  // retrait explicite.
  useEffect(() => {
    for (const compose of composes) {
      for (const item of compose.attachments || []) {
        if (item.source && (item.status === "preparing" || item.status === "uploading")) {
          resolveForwardSource(compose.id, item.key, item.source, item.name);
        }
      }
    }
  }, [composes, resolveForwardSource]);

  // Brouillons **récupérables** : au chargement — et à chaque changement de
  // compte — les copies locales encore valides sont **listées**, jamais ouvertes
  // d'office. Une copie reprise reste listée : re-cliquer « Reprendre » retrouve
  // la fenêtre déjà ouverte au lieu d'en créer une seconde. Les copies rattachées
  // à une boîte **inaccessible** (compte ou boîte retirés) sont purgées : le texte
  // d'une boîte à laquelle on n'a plus droit ne doit jamais réapparaître. Le
  // filtrage repart de zéro à chaque changement de compte (poste partagé), sans
  // hériter des copies d'un autre utilisateur.
  useEffect(() => {
    if (!accountsLoaded) return; // on attend la liste des boîtes accessibles
    purgeLocalDrafts(userId, accounts.map((box) => box.id));
    const allowed = new Set(accounts.map((box) => Number(box.id)));
    setResumableDrafts(
      listLocalDrafts(userId)
        .filter((entry) => allowed.has(Number(entry.mailboxId)))
        .filter((entry) => hasContent(entry))
        .map(composeFromLocal)
    );
  }, [accountsLoaded, accounts, userId]);

  // Retrait de boîte pendant une session : toute fenêtre de composition liée à
  // une boîte devenue inaccessible est fermée (la liste des brouillons
  // récupérables est refaite par l'effet ci-dessus, qui purge ces copies). Si la
  // boîte affichée a disparu, on bascule sur une boîte encore autorisée (ou sur
  // l'accueil messagerie s'il n'en reste aucune).
  useEffect(() => {
    if (!accountsLoaded) return;
    const allowed = new Set(accounts.map((box) => Number(box.id)));
    const kept = composesRef.current.filter((compose) =>
      allowed.has(Number(compose.mailboxId))
    );
    if (kept.length !== composesRef.current.length) replaceComposes(kept);
    if (
      activeMailboxId !== null &&
      activeMailboxId !== "all" &&
      !allowed.has(Number(activeMailboxId))
    ) {
      const preferred = accounts.find((box) => box.is_default) || accounts[0];
      navigate(preferred ? `/messagerie/${preferred.id}` : "/messagerie", { replace: true });
    }
  }, [accountsLoaded, accounts, activeMailboxId, navigate, replaceComposes]);

  /** Change une préférence personnelle (persistée localement, par utilisateur). */
  const setPref = useCallback((key, value) => {
    setPrefs((current) => ({ ...current, [key]: value }));
  }, []);

  /**
   * Enregistre les réglages d'une **adresse** (nom affiché, couleur, signature),
   * indépendants d'une adresse à l'autre : `PATCH /mail/accounts/{id}/settings`.
   */
  const updateAccount = useCallback(async (mailboxId, values) => {
    await api.patch(`/mail/accounts/${mailboxId}/settings`, values);
    setAccounts((current) =>
      current.map((box) => (box.id === mailboxId ? { ...box, ...values } : box))
    );
  }, []);

  /** Range la photo d'une boîte dans l'état des adresses (nouvelle référence). */
  const setSignaturePhotoAccount = useCallback((mailboxId, photo) => {
    setAccounts((current) =>
      current.map((box) =>
        box.id === mailboxId ? { ...box, signature_photo: photo } : box
      )
    );
  }, []);

  /**
   * Ajoute ou **remplace** la photo de signature d'une boîte depuis l'ordinateur.
   * Le navigateur n'envoie que le fichier : l'API choisit le dossier Drive de
   * l'organisation à partir de la session et de la boîte autorisée, vérifie le
   * format réel et la taille, et conserve l'ancienne photo si l'opération échoue.
   */
  const uploadSignaturePhoto = useCallback(
    async (mailboxId, file) => {
      const form = new FormData();
      form.append("file", file, file.name || "signature.png");
      const result = await uploadFile(signaturePhotoPath(mailboxId), form);
      setSignaturePhotoAccount(mailboxId, {
        eligible: true,
        file_id: result?.file_id || null,
        preview_url: result?.preview_url || null,
      });
      return result;
    },
    [setSignaturePhotoAccount]
  );

  /** Retire la photo active d'une boîte (l'original part à la corbeille Drive). */
  const removeSignaturePhoto = useCallback(
    async (mailboxId) => {
      await api.delete(signaturePhotoPath(mailboxId));
      setSignaturePhotoAccount(mailboxId, { eligible: true, file_id: null });
    },
    [setSignaturePhotoAccount]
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
      resumableDrafts,
      selection,
      undo,
      report,
      scheduled,
      loadingScheduled,
      scheduledView,
      undoToast,
      prefs,
      templates,
      offline,
      purgeOffline,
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
      openReply,
      openForward,
      openForwardAsAttachment,
      updateCompose,
      closeCompose,
      resumeDraft,
      saveCompose,
      sendCompose,
      prepareSignaturePhoto,
      sendWithoutSignaturePhoto,
      addAttachments,
      cancelAttachment,
      retryAttachment,
      removeAttachment,
      loadScheduled,
      cancelScheduledSend,
      rescheduleScheduled,
      dismissUndoToast,
      setPref,
      setTemplates,
      updateAccount,
      uploadSignaturePhoto,
      removeSignaturePhoto,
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
      resumableDrafts,
      selection,
      undo,
      report,
      scheduled,
      loadingScheduled,
      scheduledView,
      undoToast,
      prefs,
      templates,
      offline,
      purgeOffline,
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
      openReply,
      openForward,
      openForwardAsAttachment,
      updateCompose,
      closeCompose,
      resumeDraft,
      saveCompose,
      sendCompose,
      prepareSignaturePhoto,
      sendWithoutSignaturePhoto,
      addAttachments,
      cancelAttachment,
      retryAttachment,
      removeAttachment,
      loadScheduled,
      cancelScheduledSend,
      rescheduleScheduled,
      dismissUndoToast,
      setPref,
      updateAccount,
      uploadSignaturePhoto,
      removeSignaturePhoto,
    ]
  );

  return <MailContext.Provider value={value}>{children}</MailContext.Provider>;
}

export function useMail() {
  const context = useContext(MailContext);
  if (!context) throw new Error("useMail doit être utilisé dans MailProvider");
  return context;
}
