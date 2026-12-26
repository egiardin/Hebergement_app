import { useCallback, useEffect, useRef, useState } from "react";

import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import ShortcutsHelp from "../components/ShortcutsHelp.jsx";
import { useFocusScope } from "../lib/focus.js";
import { fullDate, pluralize } from "../lib/format.js";
import { isTypingTarget, modalOpen, moveThreadFocus } from "../lib/shortcuts.js";
import { ACTION_LABELS, MailProvider, useMail } from "../mail/MailProvider.jsx";
import AccountSwitcher from "../mail/AccountSwitcher.jsx";
import FolderList from "../mail/FolderList.jsx";
import ScheduledList from "../mail/ScheduledList.jsx";
import ThreadList from "../mail/ThreadList.jsx";
import ThreadReader from "../mail/ThreadReader.jsx";
import ComposeWindow from "../mail/ComposeWindow.jsx";
import RulesDialog from "../mail/RulesDialog.jsx";

function ComposeDock() {
  const { composes, activeMailboxId } = useMail();
  // Dans une boîte donnée, seules les rédactions de **cette** boîte sont visibles :
  // celle d'une autre boîte est rangée hors de vue et retrouvée en y revenant.
  // La vue agrégée « Toutes les boîtes » les montre toutes.
  const visible = composes.filter(
    (compose) =>
      activeMailboxId === "all" || Number(compose.mailboxId) === Number(activeMailboxId)
  );
  if (!visible.length) return null;
  return (
    <div className="pointer-events-none fixed bottom-0 right-0 z-40 flex items-end gap-3 sm:right-5">
      {visible.map((compose) => (
        <ComposeWindow key={compose.id} compose={compose} />
      ))}
    </div>
  );
}

/**
 * Copies locales **récupérables** du dossier Brouillons : elles n'ouvrent jamais
 * de fenêtre d'office. Une action explicite « Reprendre » ouvre **une seule**
 * fenêtre ; un second clic retrouve la fenêtre déjà ouverte (le brouillon reste
 * listé tant qu'il n'est pas envoyé).
 */
function ResumableDraftsPanel() {
  const { resumableDrafts, resumeDraft, folders, activeFolderId, activeMailboxId } = useMail();
  const folder = folders.find((entry) => entry.id === activeFolderId);
  if (folder?.role !== "drafts") return null;
  const visible = resumableDrafts.filter((entry) =>
    activeMailboxId === "all" ? true : Number(entry.mailboxId) === Number(activeMailboxId)
  );
  if (!visible.length) return null;
  return (
    <div className="border-b border-line bg-soft px-4 py-3">
      <p className="pierre-eyebrow">Brouillons à reprendre</p>
      <ul className="mt-2 flex flex-col gap-1">
        {visible.map((entry) => (
          <li key={entry.id} className="flex items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-xs font-bold text-ink">
              {entry.subject || "Sans objet"}
            </span>
            <button
              type="button"
              onClick={() => resumeDraft(entry.id)}
              className="flex-none rounded-full border border-border-input px-3 py-1 text-xs font-bold text-forest transition hover:bg-white"
            >
              Reprendre
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * **Seconde** barre latérale, propre à la messagerie : rédaction, sélecteur de
 * boîte, règles de classement, dossiers et libellés. Elle est indépendante de la
 * barre de navigation du Workspace (première colonne) : une brique apporte ici
 * sa propre navigation sans que le cadre ait à la connaître.
 *
 * Colonne fixe sur grand écran, tiroir glissant sur petit écran (bouton dans le
 * bandeau mobile de `MailWorkspace`).
 */
function MailRail({ drawerOpen, onClose }) {
  const { openCompose, activeMailboxId } = useMail();
  const [rulesOpen, setRulesOpen] = useState(false);
  const drawerRef = useRef(null);
  // Tiroir mobile : le focus reste dedans, « Échap » le referme (T19).
  useFocusScope(drawerOpen, drawerRef, onClose, { trap: true, initial: "[data-drawer-close]" });
  // Une règle de classement est propre à une adresse : pas de vue unifiée.
  const canRules = Number.isInteger(activeMailboxId);
  return (
    <aside
      ref={drawerRef}
      aria-label="Navigation de la messagerie"
      className={`fixed inset-y-0 left-0 z-40 flex w-[262px] flex-none flex-col border-r border-line bg-cream transition-transform duration-200 lg:static lg:z-auto lg:translate-x-0 lg:transition-none ${
        drawerOpen ? "translate-x-0" : "-translate-x-full"
      }`}
    >
      <div className="flex items-center justify-between border-b border-line px-3 py-3 lg:hidden">
        <span className="pierre-eyebrow">Navigation</span>
        <button
          type="button"
          data-drawer-close
          onClick={onClose}
          aria-label="Fermer la navigation"
          className="flex h-8 w-8 items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-ink"
        >
          <Icon.Close size={16} />
        </button>
      </div>
      {/* Carré blanc du haut : adresse de la boîte dont on lit les messages, avec
          bascule vers une autre adresse consultable. Aligné sur la barre d'outils
          (recherche) de la liste. */}
      <div className="border-b border-line p-3">
        <AccountSwitcher />
      </div>
      {/* Rédaction — aligné sur la ligne « N conversation · Plus récent » de la liste. */}
      <div className="border-b border-line p-3">
        <Button
          className="w-full"
          onClick={() => {
            openCompose();
            onClose();
          }}
        >
          <Icon.Compose size={17} /> Nouveau message
        </Button>
      </div>
      <div className="p-3">
        <button
          type="button"
          onClick={() => {
            if (!canRules) return;
            setRulesOpen(true);
            onClose();
          }}
          disabled={!canRules}
          title={canRules ? undefined : "Sélectionne une adresse pour gérer ses règles"}
          className="flex w-full items-center gap-2.5 rounded-input px-3 py-2 text-left text-xs font-bold text-muted transition hover:bg-white hover:text-forest-dark disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-muted"
        >
          <Icon.Filter size={16} />
          Règles et filtres
        </button>
      </div>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-3 pb-4">
        <FolderList />
      </div>
      {rulesOpen && canRules ? (
        <RulesDialog mailboxId={activeMailboxId} onClose={() => setRulesOpen(false)} />
      ) : null}
    </aside>
  );
}

function ErrorBanner() {
  const { error } = useMail();
  if (!error) return null;
  return (
    <div className="flex items-center gap-2 border-b border-status-err-bg bg-status-err-bg px-4 py-2 text-xs font-bold text-status-err">
      <Icon.Alert size={15} />
      {error}
    </div>
  );
}

/**
 * Indicateur de fraîcheur (T18) : signale ce qui est lu depuis la copie locale et
 * ce qui attend le réseau. N'apparaît que lorsqu'il y a effectivement quelque
 * chose à dire (copie locale affichée, ou actions en file).
 */
function OfflineBanner() {
  const { offline } = useMail();
  if (!offline.local && !offline.pending) return null;
  const parts = [];
  if (offline.local) parts.push("Messages affichés depuis la copie locale");
  if (offline.pending) parts.push(`${pluralize(offline.pending, "action")} en attente réseau`);
  return (
    <div className="flex items-center gap-2 border-b border-line bg-soft px-4 py-2 text-xs font-bold text-muted">
      <Icon.CloudOff size={15} className="flex-none" />
      <span className="min-w-0 flex-1">{parts.join(" · ")}</span>
    </div>
  );
}

/**
 * Bilan de la dernière commande : nombre de messages traités, adresses en échec
 * et annulation disponible. Le bilan par adresse vient du serveur, qui traite
 * chaque boîte séparément.
 */
function ActionBanner() {
  const { report, undo, accounts, undoLastAction, dismissReport } = useMail();
  if (!report && !undo) return null;
  const address = (mailboxId) =>
    accounts.find((box) => box.id === mailboxId)?.address || `Boîte ${mailboxId}`;
  const results = report?.results || [];
  const done = results.reduce((sum, entry) => sum + (entry.count || 0), 0);
  const troubles = results.filter((entry) => entry.status !== "ok");
  const reason = troubles.find((entry) => entry.reason)?.reason || "";
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-line bg-soft px-4 py-2 text-xs text-ink"
    >
      {report?.queued ? (
        <span className="min-w-0 flex-1">
          Action «&nbsp;{ACTION_LABELS[report.action] || report.action}&nbsp;» mise en
          attente&nbsp;: elle partira au retour du réseau.
        </span>
      ) : report ? (
        <span className="min-w-0 flex-1">
          {report.action === "undo" ? (
            <>
              <span className="font-bold">{pluralize(done, "message")}</span> rétabli
              {done > 1 ? "s" : ""} dans l’état antérieur.
            </>
          ) : done > 0 ? (
            <>
              Action «&nbsp;{ACTION_LABELS[report.action] || report.action}&nbsp;» appliquée à{" "}
              <span className="font-bold">{pluralize(done, "message")}</span>.
            </>
          ) : (
            "Aucun message n’a été modifié."
          )}
          {troubles.length ? (
            <span className="text-status-err">
              {" "}
              Adresse{troubles.length > 1 ? "s" : ""} en échec :{" "}
              <span className="font-bold">
                {troubles.map((entry) => address(entry.mailbox_id)).join(", ")}
              </span>
              {reason ? ` — ${reason}` : ""}
            </span>
          ) : null}
        </span>
      ) : (
        <span className="min-w-0 flex-1 font-bold">Tu peux annuler la dernière action.</span>
      )}
      {undo ? (
        <button
          type="button"
          onClick={undoLastAction}
          className="flex-none rounded-full border border-border-input px-3 py-1 font-bold text-forest transition hover:bg-white"
        >
          Annuler
        </button>
      ) : null}
      {report ? (
        <button
          type="button"
          onClick={dismissReport}
          aria-label="Masquer le bilan"
          className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-muted transition hover:bg-white hover:text-ink"
        >
          <Icon.Close size={15} />
        </button>
      ) : null}
    </div>
  );
}

/**
 * Confirmation transitoire d'un envoi **retenu** (T14). Tant que la remise est
 * différée côté serveur, l'utilisateur peut l'annuler — bouton ou clavier
 * (« z », comme Ctrl+Z de Gmail). Le décompte suit le délai réel ; à zéro, la
 * remise part et l'annonce disparaît sans mentir sur l'état.
 */
function UndoSendToast() {
  const { undoToast, dismissUndoToast, cancelScheduledSend } = useMail();
  const [remaining, setRemaining] = useState(undoToast?.delaySeconds ?? 0);
  const canCancel = Boolean(undoToast?.canCancel);

  // Décompte aligné sur le délai ; une programmation (sans délai) s'efface seule.
  useEffect(() => {
    if (!undoToast) return undefined;
    if (undoToast.delaySeconds) {
      setRemaining(undoToast.delaySeconds);
      const timer = setInterval(() => {
        setRemaining((value) => {
          if (value <= 1) {
            clearInterval(timer);
            dismissUndoToast();
            return 0;
          }
          return value - 1;
        });
      }, 1000);
      return () => clearInterval(timer);
    }
    const timer = setTimeout(() => dismissUndoToast(), 8000);
    return () => clearTimeout(timer);
  }, [undoToast, dismissUndoToast]);

  const cancel = useCallback(() => {
    if (undoToast) cancelScheduledSend(undoToast.mailboxId, undoToast.submissionId);
  }, [undoToast, cancelScheduledSend]);

  // Annulation au clavier : « z » annule, « Échap » masque (jamais pendant la saisie).
  useEffect(() => {
    if (!undoToast) return undefined;
    const onKey = (event) => {
      const typing = /^(INPUT|TEXTAREA)$/.test(event.target?.tagName || "");
      if (event.key === "Escape") {
        dismissUndoToast();
      } else if (canCancel && !typing && (event.key === "z" || event.key === "Z")) {
        event.preventDefault();
        cancel();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [undoToast, canCancel, cancel, dismissUndoToast]);

  if (!undoToast) return null;

  return (
    <div
      role="status"
      className="pointer-events-auto fixed bottom-4 left-4 z-50 flex max-w-sm items-center gap-3 rounded-card border border-line bg-ink px-4 py-3 text-xs text-white shadow-chat"
    >
      <Icon.Clock size={16} className="flex-none" />
      <span className="min-w-0 flex-1">
        {undoToast.delaySeconds ? (
          <>
            Message envoyé{remaining > 0 ? ` dans ${remaining} s` : ""}.
          </>
        ) : (
          <>Envoi programmé {undoToast.sendAt ? fullDate(undoToast.sendAt) : ""}.</>
        )}
      </span>
      {canCancel ? (
        <button
          type="button"
          onClick={cancel}
          className="flex-none rounded-full border border-white/30 px-3 py-1 font-bold transition hover:bg-white/15"
        >
          Annuler
        </button>
      ) : null}
      <button
        type="button"
        onClick={dismissUndoToast}
        aria-label="Masquer"
        className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-white/70 transition hover:bg-white/15 hover:text-white"
      >
        <Icon.Close size={14} />
      </button>
    </div>
  );
}

function MailWorkspace() {
  const {
    activeMailboxId,
    activeFolderId,
    activeThread,
    scheduledView,
    prefs,
    openCompose,
    openReply,
    openForward,
    undo,
    undoToast,
    undoLastAction,
    closeThread,
    runAction,
  } = useMail();
  const [railOpen, setRailOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);

  // Commandes globales au clavier (T19) : mêmes gestes que Gmail, **désactivables**
  // dans les Réglages. Elles se taisent pendant une saisie dans un champ, quand un
  // dialogue modal est ouvert, et laissent à la ligne focalisée les lettres qui lui
  // appartiennent (« x », « e », « s », « u », « # »).
  useEffect(() => {
    if (prefs.shortcuts === false) return undefined;
    const ROW_KEYS = new Set(["x", "e", "s", "u", "#", "Delete", "Enter", " "]);
    const onKey = (event) => {
      if (event.defaultPrevented) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (isTypingTarget(event.target)) return;
      if (modalOpen()) return;
      const key = event.key;
      const inRow = Boolean(event.target?.closest?.("[data-thread-row]"));
      if (inRow && ROW_KEYS.has(key)) return;
      switch (key) {
        case "j":
          if (moveThreadFocus(1)) event.preventDefault();
          break;
        case "k":
          if (moveThreadFocus(-1)) event.preventDefault();
          break;
        case "c":
          event.preventDefault();
          openCompose();
          break;
        case "/":
          event.preventDefault();
          document.querySelector("[data-search-input]")?.focus();
          break;
        case "?":
          event.preventDefault();
          setHelpOpen(true);
          break;
        case "u":
          if (activeThread) {
            event.preventDefault();
            closeThread();
          }
          break;
        case "e":
          if (activeThread) {
            event.preventDefault();
            runAction("archive", { threads: [activeThread.thread_id] });
          }
          break;
        case "r":
          if (activeThread) {
            event.preventDefault();
            openReply(null, false);
          }
          break;
        case "a":
          if (activeThread) {
            event.preventDefault();
            openReply(null, true);
          }
          break;
        case "f":
          if (activeThread) {
            event.preventDefault();
            openForward(null);
          }
          break;
        case "z":
          if (!undoToast && undo) {
            event.preventDefault();
            undoLastAction();
          }
          break;
        case "Escape":
          if (activeThread && !undoToast) {
            event.preventDefault();
            closeThread();
          }
          break;
        default:
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    prefs.shortcuts,
    activeThread,
    undo,
    undoToast,
    undoLastAction,
    closeThread,
    runAction,
    openCompose,
    openReply,
    openForward,
  ]);

  // Toute navigation referme le tiroir mobile de la messagerie.
  useEffect(() => {
    setRailOpen(false);
  }, [activeMailboxId, activeFolderId, activeThread]);

  const density = prefs.density === "compact" ? "density-compact" : "";

  return (
    <div className={`flex min-h-0 flex-1 flex-col ${density}`}>
      {/* Bandeau mobile : ouvre la navigation de la messagerie. Sur grand écran
          la barre est une colonne fixe : aucun en-tête n'est nécessaire ici. */}
      <header className="flex items-center gap-3 border-b border-border-nav px-4 py-3 lg:hidden">
        <button
          type="button"
          onClick={() => setRailOpen(true)}
          aria-label="Ouvrir la navigation"
          className="flex h-9 w-9 items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
        >
          <Icon.Menu size={20} />
        </button>
      </header>
      <ErrorBanner />
      <OfflineBanner />
      <ActionBanner />
      <div className="relative flex min-h-0 flex-1">
        {railOpen ? (
          <div
            className="fixed inset-0 z-30 bg-ink/30 lg:hidden"
            onClick={() => setRailOpen(false)}
            aria-hidden="true"
          />
        ) : null}
        <MailRail drawerOpen={railOpen} onClose={() => setRailOpen(false)} />
        {/* Une seule zone de contenu : la liste, ou la conversation ouverte en
            pleine page (retour à la liste via la flèche du lecteur). */}
        {activeThread ? (
          <ThreadReader className="flex" />
        ) : scheduledView ? (
          <ScheduledList className="flex" />
        ) : (
          <div className="flex min-w-0 flex-1 flex-col">
            <ResumableDraftsPanel />
            <ThreadList className="flex" />
          </div>
        )}
      </div>
      <ComposeDock />
      <UndoSendToast />
      {helpOpen ? <ShortcutsHelp onClose={() => setHelpOpen(false)} /> : null}
    </div>
  );
}

/** Page Messagerie : fournit l'état du webmail puis compose la barre, la liste et le lecteur. */
export default function MailPage() {
  return (
    <MailProvider>
      <MailWorkspace />
    </MailProvider>
  );
}
