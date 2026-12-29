import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";

/**
 * Tests — cycle de vie des **copies locales de brouillons**.
 *
 * Une copie locale (non confirmée par le serveur, ou dont la sauvegarde a
 * échoué) ne doit **jamais** ouvrir de fenêtre de rédaction d'office : elle est
 * listée comme **récupérable** et n'est reprise que par une action explicite
 * « Reprendre », qui ouvre **une seule** fenêtre. On vérifie aussi le retrait
 * d'accès à la messagerie pendant une session **ouverte** : une boîte retirée
 * ferme ses fenêtres et purge ses copies ; la perte du droit de lire la
 * messagerie (`403`) relit le profil.
 *
 * On monte le vrai `MailProvider` sur un faux dépôt HTTP : les pages réelles
 * sont remplacées par une sonde qui expose le nombre de fenêtres ouvertes, les
 * copies récupérables et les commandes « Reprendre » / « Fermer ».
 */
const { apiState, auth } = vi.hoisted(() => ({
  apiState: { accounts: [], failWith: null, thread: null },
  auth: { user: { id: 3, org_id: 1, org_name: "Hôtel A" }, refreshUser: null },
}));

vi.mock("../lib/api.js", () => {
  class ApiError extends Error {
    constructor(status, detail) {
      super(detail || `Erreur ${status}`);
      this.name = "ApiError";
      this.status = status;
      this.detail = detail;
    }
  }
  const api = {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    put: vi.fn(),
    postForm: vi.fn(),
    uploadFile: vi.fn(),
    downloadBlob: vi.fn(),
  };
  return { api, ApiError, currentToken: () => "jeton", uploadFile: api.uploadFile, downloadBlob: api.downloadBlob };
});

vi.mock("../auth/AuthProvider.jsx", () => ({
  useAuth: () => ({ user: auth.user, refreshUser: auth.refreshUser }),
}));

import { api, ApiError } from "../lib/api.js";
import { MailProvider, useMail } from "./MailProvider.jsx";
import ComposeWindow from "./ComposeWindow.jsx";

/** Sonde : fenêtres ouvertes, copies récupérables et commandes associées. */
function Probe() {
  const {
    composes,
    accounts,
    resumableDrafts,
    resumeDraft,
    openCompose,
    closeCompose,
    saveCompose,
    sendCompose,
    updateCompose,
    openReply,
    openForward,
    openForwardAsAttachment,
    activeThread,
    activeMailboxId,
    error,
  } = useMail();
  const navigate = useNavigate();
  return (
    <div>
      <p data-testid="composes">{String(composes.length)}</p>
      <p data-testid="accounts">{String(accounts.length)}</p>
      <p data-testid="resumables">{String(resumableDrafts.length)}</p>
      <p data-testid="resumableIds">
        {resumableDrafts.map((entry) => `${entry.id}:${entry.draftId ?? ""}`).join(",")}
      </p>
      <p data-testid="mailboxIds">{composes.map((entry) => entry.mailboxId).join(",")}</p>
      <p data-testid="statuses">{composes.map((entry) => entry.status).join(",")}</p>
      <p data-testid="photoStatuses">
        {composes
          .map((entry) =>
            entry.signaturePhoto
              ? `${entry.signaturePhoto.status}:${entry.signaturePhoto.cid ?? ""}`
              : "-"
          )
          .join(",")}
      </p>
      <p data-testid="attachmentStatuses">
        {composes
          .flatMap((entry) => entry.attachments || [])
          .map((file) => `${file.name}:${file.status}`)
          .join("|")}
      </p>
      <p data-testid="attachments">
        {composes
          .flatMap((entry) => entry.attachments || [])
          .map(
            (file) =>
              `${file.name}:${file.type || ""}:${file.size ?? ""}:${
                file.blob_id ?? file.blobId ?? ""
              }`
          )
          .join("|")}
      </p>
      <p data-testid="activeMailbox">{String(activeMailboxId)}</p>
      <p data-testid="threadSubject">{activeThread?.subject || ""}</p>
      <p data-testid="error">{error}</p>
      <button type="button" onClick={() => openCompose()}>
        Nouveau
      </button>
      <button type="button" onClick={() => openReply()}>
        Répondre
      </button>
      <button type="button" onClick={() => openForward()}>
        Transférer
      </button>
      <button type="button" onClick={() => openForwardAsAttachment()}>
        Transférer en pièce jointe
      </button>
      <button type="button" onClick={() => navigate("/messagerie/1/inbox")}>
        Aller boîte 1
      </button>
      <button type="button" onClick={() => navigate("/messagerie/2/inbox")}>
        Aller boîte 2
      </button>
      {resumableDrafts.map((entry) => (
        <button
          key={entry.id}
          type="button"
          data-testid={`resume-${entry.id}`}
          onClick={() => resumeDraft(entry.id)}
        >
          {entry.subject}
        </button>
      ))}
      {composes.map((compose) => (
        <span key={compose.id} data-testid={compose.id} data-html={compose.htmlBody}>
          {compose.subject}
        </span>
      ))}
      {composes.map((compose) => (
        <button
          key={`close-${compose.id}`}
          type="button"
          data-testid={`close-${compose.id}`}
          onClick={() => closeCompose(compose.id)}
        >
          Fermer
        </button>
      ))}
      {composes.map((compose) => (
        <button
          key={`save-${compose.id}`}
          type="button"
          data-testid={`save-${compose.id}`}
          onClick={() => saveCompose(compose.id)}
        >
          Enregistrer
        </button>
      ))}
      {composes.map((compose) => (
        <button
          key={`verA-${compose.id}`}
          type="button"
          data-testid={`verA-${compose.id}`}
          onClick={() => updateCompose(compose.id, { htmlBody: "<p>Version A</p>" })}
        >
          Version A
        </button>
      ))}
      {composes.map((compose) => (
        <button
          key={`verB-${compose.id}`}
          type="button"
          data-testid={`verB-${compose.id}`}
          onClick={() => updateCompose(compose.id, { htmlBody: "<p>Version B</p>" })}
        >
          Version B
        </button>
      ))}
      {composes.map((compose) => (
        <button
          key={`send-${compose.id}`}
          type="button"
          data-testid={`send-${compose.id}`}
          onClick={() => sendCompose(compose.id)}
        >
          Envoyer
        </button>
      ))}
    </div>
  );
}

function mailTree(entry = "/messagerie/1/inbox") {
  return (
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route
          path="/messagerie/:mailboxId?/:folderId?"
          element={
            <MailProvider>
              <Probe />
            </MailProvider>
          }
        />
      </Routes>
    </MemoryRouter>
  );
}

function renderMail(entry = "/messagerie/1/inbox") {
  return render(mailTree(entry));
}

/**
 * Sonde de **rédaction** : monte le vrai `ComposeWindow` pour exercer la
 * synchronisation du corps au démontage (changement de boîte **immédiat**) et
 * l'affichage des pièces jointes (récupération d'un `.eml`, échec, nouvelle
 * tentative). Les fenêtres d'une boîte non active sont rangées hors de vue,
 * comme dans `ComposeDock`.
 */
function ComposeHarness() {
  const {
    composes,
    accounts,
    resumableDrafts,
    resumeDraft,
    activeMailboxId,
    activeThread,
    openCompose,
    openForwardAsAttachment,
    sendCompose,
  } = useMail();
  const navigate = useNavigate();
  const visible = composes.filter(
    (compose) =>
      activeMailboxId === "all" || Number(compose.mailboxId) === Number(activeMailboxId)
  );
  return (
    <div>
      <p data-testid="accounts">{String(accounts.length)}</p>
      <p data-testid="composes">{String(composes.length)}</p>
      <p data-testid="resumables">{String(resumableDrafts.length)}</p>
      <p data-testid="mailboxIds">{composes.map((entry) => entry.mailboxId).join(",")}</p>
      <p data-testid="activeMailbox">{String(activeMailboxId)}</p>
      <p data-testid="threadSubject">{activeThread?.subject || ""}</p>
      <p data-testid="bodies">{composes.map((entry) => entry.htmlBody || "").join("|")}</p>
      <p data-testid="statuses">{composes.map((entry) => entry.status).join(",")}</p>
      <p data-testid="photoStatuses">
        {composes
          .map((entry) =>
            entry.signaturePhoto
              ? `${entry.signaturePhoto.status}:${entry.signaturePhoto.cid ?? ""}`
              : "-"
          )
          .join(",")}
      </p>
      <p data-testid="attachmentStatuses">
        {composes
          .flatMap((entry) => entry.attachments || [])
          .map((file) => `${file.name}:${file.status}`)
          .join("|")}
      </p>
      <button type="button" onClick={() => openCompose()}>
        Nouveau
      </button>
      <button type="button" onClick={() => openForwardAsAttachment()}>
        Transférer en pièce jointe
      </button>
      <button type="button" onClick={() => navigate("/messagerie/1/inbox")}>
        Boite 1
      </button>
      <button type="button" onClick={() => navigate("/messagerie/2/inbox")}>
        Boite 2
      </button>
      {resumableDrafts.map((entry) => (
        <button
          key={`resume-${entry.id}`}
          type="button"
          data-testid={`resume-${entry.id}`}
          onClick={() => resumeDraft(entry.id)}
        >
          {entry.subject}
        </button>
      ))}
      {composes.map((compose) => (
        <button
          key={`send-${compose.id}`}
          type="button"
          data-testid={`send-${compose.id}`}
          onClick={() => sendCompose(compose.id)}
        >
          Envoi sonde
        </button>
      ))}
      {visible.map((compose) => (
        <ComposeWindow key={compose.id} compose={compose} />
      ))}
    </div>
  );
}

function composeHarnessTree(entry = "/messagerie/1/inbox") {
  return (
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route
          path="/messagerie/:mailboxId?/:folderId?"
          element={
            <MailProvider>
              <ComposeHarness />
            </MailProvider>
          }
        />
      </Routes>
    </MemoryRouter>
  );
}

/** Deux boîtes autorisées sur la même organisation. */
const TWO_BOXES = [
  { id: 1, address: "contact@hotel-a.localhost", is_default: true },
  { id: 2, address: "reservation@hotel-a.localhost" },
];

/** Fil minimal reçu du serveur, avec un message à qui répondre/transférer. */
function threadDetail(threadId = "t1", subject = "Réservation groupe", attachments = []) {
  return {
    thread_id: threadId,
    subject,
    messages: [
      {
        id: "m1",
        from: { name: "Marc", email: "marc@ex.fr" },
        to: [{ name: "Hôtel", email: "contact@hotel-a.localhost" }],
        cc: [],
        date: "2026-12-07T10:15:00Z",
        html_body: "<p>Bonjour</p>",
        text_body: "Bonjour",
        attachments,
      },
    ],
  };
}

const DRAFT_STORE_KEY = "pierre.workspace.drafts";

/** Construit une copie locale de brouillon, prête à être reprise. */
function draft(id, mailboxId, subject, htmlBody = "<p>coucou</p>") {
  return {
    id,
    mailboxId,
    mode: "new",
    to: "",
    subject,
    htmlBody,
    attachments: [],
    savedAt: Date.now(),
  };
}

/** Remplace le magasin de copies locales par les brouillons fournis (clé `3`). */
function seedDrafts(entries, owner = "3") {
  window.localStorage.setItem(
    DRAFT_STORE_KEY,
    JSON.stringify({ [owner]: Object.fromEntries(entries.map((entry) => [entry.id, entry])) })
  );
}

/** `localStorage` en mémoire : jsdom ne l'expose pas dans cet environnement. */
function fakeStorage() {
  const store = new Map();
  return {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(String(key), String(value)),
    removeItem: (key) => store.delete(key),
    clear: () => store.clear(),
  };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", fakeStorage());
  apiState.accounts = [{ id: 1, address: "contact@hotel-a.localhost", is_default: true }];
  apiState.failWith = null;
  apiState.thread = null;
  auth.user = { id: 3, org_id: 1, org_name: "Hôtel A" };
  auth.refreshUser = vi.fn(() => Promise.resolve(auth.user));

  api.get.mockImplementation((path) => {
    if (path === "/mail/accounts") {
      if (apiState.failWith) return Promise.reject(new ApiError(apiState.failWith, "refus"));
      return Promise.resolve(apiState.accounts);
    }
    if (path.startsWith("/mail/folders")) return Promise.resolve([]);
    if (path.startsWith("/mail/threads/")) return Promise.resolve(apiState.thread);
    if (path.startsWith("/mail/threads")) return Promise.resolve({ total: 0, items: [] });
    if (path.startsWith("/mail/scheduled")) return Promise.resolve({ items: [] });
    return Promise.resolve(null);
  });
  api.post.mockResolvedValue({ states: {}, changed: {} });
  api.patch.mockResolvedValue({});
  api.put.mockResolvedValue({});
  api.delete.mockResolvedValue(null);
  api.postForm.mockResolvedValue({});
  api.uploadFile.mockResolvedValue({});
  api.downloadBlob.mockResolvedValue({});
  // Le flux SSE passe par `fetch` : on répond « ouvert mais vide » (aucun push).
  global.fetch = vi.fn(() => Promise.resolve({ ok: true, body: null }));

  // Une copie locale de brouillon, sur la boîte 1, prête à être reprise.
  seedDrafts([draft("compose-1", 1, "Brouillon en cours")]);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MailProvider — reprise des brouillons sur demande", () => {
  it("n'ouvre aucune fenêtre à l'entrée avec trois copies locales, puis « Reprendre » en ouvre une seule", async () => {
    seedDrafts([
      draft("compose-1", 1, "Brouillon 1"),
      draft("compose-2", 1, "Brouillon 2"),
      draft("compose-3", 1, "Brouillon 3"),
    ]);
    renderMail();

    // Le chargement des boîtes est terminé : aucune fenêtre ne s'est ouverte.
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("1"));
    expect(screen.getByTestId("composes").textContent).toBe("0");
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("3"));

    // « Reprendre » ouvre **une seule** fenêtre.
    fireEvent.click(screen.getByTestId("resume-compose-2"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(screen.getByTestId("compose-2").textContent).toBe("Brouillon 2");
    // La copie reste listée : l'action « Reprendre » demeure disponible.
    expect(screen.getByTestId("resumables").textContent).toBe("3");

    // Un second clic retrouve la fenêtre déjà ouverte : pas de doublon.
    fireEvent.click(screen.getByTestId("resume-compose-2"));
    expect(screen.getByTestId("composes").textContent).toBe("1");
  });

  it("fermer une fenêtre conserve le brouillon à reprendre, y compris après une nouvelle entrée", async () => {
    seedDrafts([
      draft("compose-1", 1, "Brouillon 1"),
      draft("compose-2", 1, "Brouillon 2"),
      draft("compose-3", 1, "Brouillon 3"),
    ]);
    const view = renderMail();

    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("3"));
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // Fermer : la composition disparaît, le brouillon reste « à reprendre ».
    fireEvent.click(screen.getByTestId("close-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("0"));
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("3"));

    // Nouvelle entrée dans Messagerie : toujours zéro fenêtre, trois copies.
    view.unmount();
    renderMail();
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("1"));
    expect(screen.getByTestId("composes").textContent).toBe("0");
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("3"));
  });

  it("conserve une copie dont la sauvegarde serveur a échoué", async () => {
    api.post.mockRejectedValue(new ApiError(500, "réseau indisponible"));
    renderMail();

    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // La fermeture déclenche une sauvegarde qui échoue : la copie locale survit.
    fireEvent.click(screen.getByTestId("close-compose-1"));
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));

    const store = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    expect(store["3"]["compose-1"]).toBeTruthy();
  });

  it("purge la copie d'une boîte retirée pendant la session", async () => {
    apiState.accounts = [
      { id: 1, address: "contact@hotel-a.localhost", is_default: true },
      { id: 2, address: "reservation@hotel-a.localhost" },
    ];
    seedDrafts([draft("compose-1", 1, "Brouillon boîte 1"), draft("compose-2", 2, "Brouillon boîte 2")]);
    renderMail();

    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("2"));

    // La boîte 2 est retirée : la synchronisation la relit (retour au premier plan).
    apiState.accounts = [{ id: 1, address: "contact@hotel-a.localhost", is_default: true }];
    fireEvent(window, new Event("focus"));

    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    const store = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    expect(store["3"]["compose-2"]).toBeUndefined();
    expect(store["3"]["compose-1"]).toBeTruthy();
  });

  it("ne reprend pas les copies d'un autre compte (poste partagé)", async () => {
    const view = renderMail();
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));

    // Un autre utilisateur se connecte : le fournisseur relit sous sa propre clé.
    auth.user = { id: 4, org_id: 1, org_name: "Hôtel A" };
    view.rerender(mailTree());

    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("0"));
    // La copie du premier compte n'est ni reprise ni purgée par le second.
    const store = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    expect(store["3"]["compose-1"]).toBeTruthy();
  });
});

describe("MailProvider — expéditeur fixé à la boîte de rédaction", () => {
  it("fixe mailboxId à la boîte active pour un nouveau message", async () => {
    apiState.accounts = TWO_BOXES;
    renderMail("/messagerie/2/inbox");
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("2"));

    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(screen.getByTestId("mailboxIds").textContent).toBe("2");
  });

  it("range la rédaction d'une autre boîte hors de vue sans perdre le texte", async () => {
    apiState.accounts = TWO_BOXES;
    renderMail("/messagerie/1/inbox");
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("2"));

    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("mailboxIds").textContent).toBe("1"));

    // Passage à l'autre boîte : la rédaction de la boîte 1 est conservée telle quelle.
    fireEvent.click(screen.getByText("Aller boîte 2"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("2"));
    expect(screen.getByTestId("composes").textContent).toBe("1");
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");

    // Retour dans la boîte 1 : la rédaction d'origine est toujours là.
    fireEvent.click(screen.getByText("Aller boîte 1"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("1"));
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");
  });

  it("invite à choisir une boîte au lieu de replier silencieusement sur accounts[0]", async () => {
    apiState.accounts = TWO_BOXES;
    renderMail("/messagerie/all/inbox");
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("2"));

    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() =>
      expect(screen.getByTestId("error").textContent).toMatch(/Choisis une boîte/)
    );
    expect(screen.getByTestId("composes").textContent).toBe("0");
  });

  it("rattache une réponse à la boîte du fil en mono-boîte", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("t1");
    renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    fireEvent.click(screen.getByText("Répondre"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(screen.getByTestId("mailboxIds").textContent).toBe("2");
  });

  it("ouvre la boîte propriétaire du fil pour répondre depuis la vue agrégée", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("1:t1");
    renderMail("/messagerie/all/inbox?thread=1:t1");
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    fireEvent.click(screen.getByText("Répondre"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");
  });

  it("rattache un transfert à la boîte du fil", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("t1");
    renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    fireEvent.click(screen.getByText("Transférer"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(screen.getByTestId("mailboxIds").textContent).toBe("2");
  });

  it("conserve le message quand le serveur refuse l'envoi (compte en lecture seule)", async () => {
    apiState.accounts = TWO_BOXES;
    renderMail("/messagerie/1/inbox");
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("2"));

    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // Le contrôle serveur de `mail.send` refuse : le message reste pour reprise.
    api.post.mockImplementation((path) => {
      if (path === "/mail/send") {
        return Promise.reject(new ApiError(403, "Ton accès ne couvre pas cette fonction."));
      }
      return Promise.resolve({ states: {}, changed: {} });
    });
    fireEvent.click(screen.getByTestId(/^send-/));
    await waitFor(() => expect(screen.getByTestId("statuses").textContent).toBe("error"));
    expect(screen.getByTestId("composes").textContent).toBe("1");
  });
});

describe("MailProvider — retrait d'accès pendant une session ouverte", () => {
  it("ferme la fenêtre de rédaction et purge le brouillon quand la boîte est retirée", async () => {
    renderMail();

    // Au chargement, la copie locale est **listée**, aucune fenêtre ouverte.
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    expect(screen.getByTestId("composes").textContent).toBe("0");

    // On la reprend : une fenêtre est ouverte.
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // La boîte est retirée pendant la session : la synchronisation la relit.
    apiState.accounts = [];
    fireEvent(window, new Event("focus"));

    // La fenêtre liée à la boîte retirée se ferme, sa copie est purgée.
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("0"));
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("0"));
    const store = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    expect(store["3"] ?? {}).toEqual({});
  });

  it("relit les droits quand l'onglet Messagerie entier est retiré (403)", async () => {
    renderMail();
    // La boîte est chargée (le brouillon listé prouve la fin du chargement) :
    // le démarrage, lui, n'a pas relu les droits.
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    expect(auth.refreshUser).not.toHaveBeenCalled();

    // L'accès à la messagerie est retiré : la relecture des boîtes répond 403.
    apiState.failWith = 403;
    fireEvent(window, new Event("focus"));

    // Les droits sont relus pour que les gardes de route redirigent vers un
    // onglet encore autorisé.
    await waitFor(() => expect(auth.refreshUser).toHaveBeenCalled());
  });
});

describe("MailProvider — assainissement des insertions dans l'éditeur", () => {
  it("assainit un brouillon local ancien repris au chargement", async () => {
    seedDrafts([
      draft(
        "compose-9",
        1,
        "Ancien brouillon",
        '<p>texte</p><img src="https://pistage.test/p.gif">' +
          "<script>window.__xss=1</script>"
      ),
    ]);
    renderMail();

    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("resume-compose-9"));

    const node = await screen.findByTestId("compose-9");
    const html = node.getAttribute("data-html") || "";
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toContain("__xss");
    // Image distante bloquée : pas de fuite de lecture depuis un vieux brouillon.
    expect(html).not.toContain("pistage.test");
    expect(html).toContain("texte");
  });

  it("assainit la signature avant de l'insérer dans une composition", async () => {
    apiState.accounts = [
      {
        id: 1,
        address: "contact@hotel-a.localhost",
        is_default: true,
        signature_html:
          '<img src="https://pistage.test/s.gif">' +
          "<script>window.__xss=1</script>" +
          "<strong>Pierre</strong>",
      },
    ];

    renderMail();
    // Le brouillon listé prouve la fin du chargement des boîtes.
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));

    fireEvent.click(screen.getByText("Nouveau"));

    // La composition ouverte en dernier porte la signature de la boîte.
    const nodes = screen.getAllByTestId(/^compose-/);
    const html = nodes[nodes.length - 1].getAttribute("data-html") || "";
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toContain("__xss");
    expect(html).not.toContain("pistage.test");
    expect(html).toContain("<strong>Pierre</strong>");
  });
});

describe("MailProvider — pièces jointes d'un transfert sous le corps", () => {
  it("reprend les fichiers d'origine : référence, nom, taille et type MIME conservés", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("t1", "Réservation groupe", [
      { blob_id: "b-devis", name: "devis.pdf", type: "application/pdf", size: 45120 },
    ]);
    renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    fireEvent.click(screen.getByText("Transférer"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // Le PDF transféré garde sa référence autorisée, son nom, sa taille et son
    // type MIME : il reste donc prévisualisable et retirable sous le corps.
    expect(screen.getByTestId("attachments").textContent).toBe(
      "devis.pdf:application/pdf:45120:b-devis"
    );
    // Le transfert reste rattaché à la boîte du fil.
    expect(screen.getByTestId("mailboxIds").textContent).toBe("2");
  });

  it("place le message d'origine .eml dans le même bloc que les pièces transférées", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("t1");
    // Le contenu d'origine est servi par le flux authentifié puis déposé tel quel.
    api.downloadBlob.mockResolvedValue({
      blob: new Blob(["From: marc@ex.fr\r\nSubject: Réservation groupe\r\n"], {
        type: "message/rfc822",
      }),
      filename: "message.eml",
    });
    api.uploadFile.mockResolvedValue({
      blob_id: "b-eml",
      name: "message.eml",
      size: 2048,
      type: "message/rfc822",
    });

    renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    fireEvent.click(screen.getByText("Transférer en pièce jointe"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    await waitFor(() =>
      expect(screen.getByTestId("attachments").textContent).toBe(
        "message.eml:message/rfc822:2048:b-eml"
      )
    );

    // Le fichier déposé conserve son nom et son type d'origine (`.eml`).
    const form = api.uploadFile.mock.calls.at(-1)?.[1];
    const sent = form?.get?.("file");
    expect(sent?.name).toBe("message.eml");
    expect(sent?.type).toBe("message/rfc822");
  });
});

describe("MailProvider — correctifs de parcours messagerie Pierre", () => {
  it("conserve le texte saisi (riche et texte simple) lors d'un changement immédiat de boîte", async () => {
    apiState.accounts = TWO_BOXES;
    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("2"));

    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");

    // Mode **riche** : saisie dans l'éditeur, puis changement de boîte **immédiat**,
    // sans attendre — la fenêtre est rangée hors de vue (démontée).
    const editor = screen.getByRole("textbox", { name: "Corps du message" });
    editor.innerHTML = "<p>Bonjour riche boîte 1</p>";
    fireEvent.input(editor);

    fireEvent.click(screen.getByText("Boite 2"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("2"));
    // Le corps a été synchronisé **avant le démontage** : rien n'est perdu.
    await waitFor(() =>
      expect(screen.getByTestId("bodies").textContent).toContain("Bonjour riche boîte 1")
    );
    // L'expéditeur d'origine (boîte 1) est conservé.
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");

    // Retour dans la boîte 1 : le texte est retrouvé.
    fireEvent.click(screen.getByText("Boite 1"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("1"));
    const restored = await screen.findByRole("textbox", { name: "Corps du message" });
    expect(restored.innerHTML).toContain("Bonjour riche boîte 1");

    // Mode **texte simple** : même parcours sur le `<textarea>`.
    fireEvent.click(screen.getByRole("button", { name: "Texte simple" }));
    const area = await screen.findByRole("textbox", {
      name: "Corps du message en texte simple",
    });
    expect(area.value).toContain("Bonjour riche boîte 1");
    area.value = "Bonjour texte simple boîte 1";
    fireEvent.input(area);

    fireEvent.click(screen.getByText("Boite 2"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("2"));
    await waitFor(() =>
      expect(screen.getByTestId("bodies").textContent).toContain("Bonjour texte simple boîte 1")
    );
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");

    fireEvent.click(screen.getByText("Boite 1"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("1"));
    const areaBack = await screen.findByRole("textbox", {
      name: "Corps du message en texte simple",
    });
    expect(areaBack.value).toBe("Bonjour texte simple boîte 1");
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");
  });

  it("met à jour la copie récupérable avec le draft_id confirmé et sérialise fermeture/reprise", async () => {
    seedDrafts([draft("compose-1", 1, "Brouillon 1"), draft("compose-2", 1, "Brouillon 2")]);
    // Faux serveur de brouillons : chaque sauvegarde sans `draft_id` crée un
    // brouillon ; avec `draft_id`, elle **remplace** le brouillon confirmé.
    const server = { drafts: [], posts: [] };
    const releases = [];
    api.post.mockImplementation((path, body) => {
      if (path !== "/mail/drafts") return Promise.resolve({ states: {}, changed: {} });
      const id = body.draft_id || `srv-${server.drafts.length + 1}`;
      if (!body.draft_id) server.drafts.push({ clientKey: body.client_key, id });
      server.posts.push(body);
      return new Promise((resolve) => releases.push(() => resolve({ draft_id: id })));
    });

    renderMail();
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("2"));

    // Fenêtre **fermée pendant la sauvegarde** : la confirmation met quand même à
    // jour la copie récupérable, sans laisser un brouillon orphelin.
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("close-compose-1"));
    await waitFor(() => expect(server.posts.length).toBe(1));
    expect(screen.getByTestId("composes").textContent).toBe("0");
    releases.shift()();
    await waitFor(() =>
      expect(screen.getByTestId("resumableIds").textContent).toContain("compose-1:srv-1")
    );

    // Fermeture puis **reprise rapide** : la seconde sauvegarde est **sérialisée**.
    fireEvent.click(screen.getByTestId("resume-compose-2"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("close-compose-2"));
    await waitFor(() => expect(server.posts.length).toBe(2));
    fireEvent.click(screen.getByTestId("resume-compose-2"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // Seconde sauvegarde pendant que la première est en vol : aucun POST doublé.
    fireEvent.click(screen.getByTestId("save-compose-2"));
    expect(server.posts.length).toBe(2);

    // La confirmation libère la seconde, qui transmet l'identifiant confirmé et la
    // **même** `clientKey` — un seul brouillon reste côté serveur.
    releases.shift()();
    await waitFor(() => expect(server.posts.length).toBe(3));
    expect(server.posts[2].draft_id).toBe("srv-2");
    expect(server.posts[2].client_key).toBe(server.posts[1].client_key);
    expect(
      server.drafts.filter((entry) => entry.clientKey === server.posts[1].client_key)
    ).toHaveLength(1);
    releases.shift()();
  });

  it("bloque l'envoi pendant la récupération du .eml, puis l'envoie avec sa référence", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("t1");
    // La réponse source est **volontairement retardée** : on la libère à la main.
    let releaseSource;
    api.downloadBlob.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseSource = () =>
            resolve({
              blob: new Blob(["From: marc@ex.fr\r\n"], { type: "message/rfc822" }),
              filename: "message.eml",
            });
        })
    );
    api.uploadFile.mockResolvedValue({
      blob_id: "b-eml",
      name: "message.eml",
      size: 2048,
      type: "message/rfc822",
    });

    render(composeHarnessTree("/messagerie/2/inbox?thread=t1"));
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    fireEvent.click(screen.getByText("Transférer en pièce jointe"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    // Le `.eml` est en cours de récupération : état clair et envoi bloqué.
    await waitFor(() =>
      expect(screen.getByTestId("attachmentStatuses").textContent).toBe("message.eml:preparing")
    );
    expect(screen.getByText("Récupération…")).toBeTruthy();

    // Tenter d'envoyer pendant l'attente : **aucun** /mail/send.
    fireEvent.click(screen.getByTestId(/^send-/));
    await waitFor(() => expect(screen.getByTestId("statuses").textContent).toBe("error"));
    expect(api.post).not.toHaveBeenCalledWith("/mail/send", expect.anything());

    // La réponse source arrive : le `.eml` est déposé et devient prêt.
    releaseSource();
    await waitFor(() =>
      expect(screen.getByTestId("attachmentStatuses").textContent).toBe("message.eml:done")
    );

    // L'envoi reprend et contient la référence du `.eml`.
    fireEvent.click(screen.getByTestId(/^send-/));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        "/mail/send",
        expect.objectContaining({ attachment_ids: ["b-eml"] })
      )
    );
  });

  it("conserve la dernière version locale à la fermeture et n'applique que le draft_id confirmé", async () => {
    seedDrafts([draft("compose-1", 1, "Brouillon 1", "<p>Version A</p>")]);
    // Faux serveur de brouillons : la réponse est **retardée** et libérée à la main.
    const server = { posts: [], releases: [] };
    api.post.mockImplementation((path, body) => {
      if (path !== "/mail/drafts") return Promise.resolve({ states: {}, changed: {} });
      server.posts.push(body);
      const id = body.draft_id || "srv-1";
      return new Promise((resolve) => server.releases.push(() => resolve({ draft_id: id })));
    });

    const view = renderMail();
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));

    // Version A : reprise, saisie, puis fermeture **pendant** une sauvegarde en vol.
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("verA-compose-1"));
    fireEvent.click(screen.getByTestId("close-compose-1"));
    await waitFor(() => expect(server.posts.length).toBe(1));
    expect(screen.getByTestId("composes").textContent).toBe("0");

    // Version B : reprise puis fermeture, la sauvegarde précédente est toujours en vol.
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("verB-compose-1"));
    fireEvent.click(screen.getByTestId("close-compose-1"));
    // Sauvegarde **sérialisée** : aucun second POST tant que le premier est en vol.
    expect(server.posts.length).toBe(1);

    // La réponse tardive arrive : le `draft_id` confirmé est appliqué à la copie
    // la plus récente (Version B) sans remplacer son contenu.
    server.releases.shift()();
    await waitFor(() =>
      expect(screen.getByTestId("resumableIds").textContent).toContain("compose-1:srv-1")
    );

    // Actualisation : le stockage local porte Version B, le `draft_id` et la `clientKey`.
    view.unmount();
    renderMail();
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    expect(screen.getByTestId("resumableIds").textContent).toContain("compose-1:srv-1");

    const store = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    const saved = store["3"]["compose-1"];
    expect(saved.htmlBody).toContain("Version B");
    expect(saved.draftId).toBe("srv-1");
    // Même intention d'envoi : la `clientKey` persistée est celle transmise au serveur.
    expect(saved.clientKey).toBe(server.posts[0].client_key);

    // Reprise : la fenêtre retrouve Version B, avec le bon `draft_id`.
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(screen.getByTestId("compose-1").getAttribute("data-html")).toContain("Version B");
  });

  it("conserve la source du .eml en préparation, relance sa récupération à la reprise et bloque l'envoi", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("t1");
    // Récupérations **retardées** : chaque appel garde son propre libérateur.
    const sourceReleases = [];
    api.downloadBlob.mockImplementation(
      () =>
        new Promise((resolve) => {
          sourceReleases.push(() =>
            resolve({
              blob: new Blob(["From: marc@ex.fr\r\n"], { type: "message/rfc822" }),
              filename: "message.eml",
            })
          );
        })
    );
    api.uploadFile.mockResolvedValue({
      blob_id: "b-eml",
      name: "message.eml",
      size: 2048,
      type: "message/rfc822",
    });
    api.post.mockImplementation((path) => {
      if (path === "/mail/drafts") return Promise.resolve({ draft_id: "srv-eml" });
      if (path === "/mail/send") return Promise.resolve({ status: "sent" });
      return Promise.resolve({ states: {}, changed: {} });
    });

    const view = renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    // Transfert en pièce jointe : le `.eml` est en préparation (référence posée).
    fireEvent.click(screen.getByText("Transférer en pièce jointe"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    await waitFor(() => expect(sourceReleases.length).toBe(1));

    // `composeSeed` est global au fichier : on lit l'identifiant réel.
    const closeButton = screen.getByTestId(/^close-compose-/);
    const composeId = closeButton.getAttribute("data-testid").replace("close-", "");

    // Fermeture : la pièce en préparation **et sa source** sont conservées en local.
    fireEvent.click(closeButton);
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("0"));
    const stored = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    const kept = stored["3"][composeId].attachments[0];
    expect(kept.status).toBe("preparing");
    expect(kept.source).toEqual({ messageId: "m1", mailboxId: 2 });

    // Actualisation : la copie reste récupérable, aucune récupération relancée d'office.
    view.unmount();
    renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("2"));
    expect(sourceReleases.length).toBe(1);

    // Reprise : la récupération du `.eml` est **relancée** automatiquement.
    fireEvent.click(screen.getByTestId(`resume-${composeId}`));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    await waitFor(() => expect(sourceReleases.length).toBe(2));

    // Envoi tenté pendant la récupération : bloqué, **aucun** /mail/send.
    fireEvent.click(screen.getByTestId(`send-${composeId}`));
    await waitFor(() => expect(screen.getByTestId("statuses").textContent).toBe("error"));
    expect(api.post).not.toHaveBeenCalledWith("/mail/send", expect.anything());

    // La réponse source arrive : le `.eml` est déposé et devient prêt.
    sourceReleases.at(-1)();
    await waitFor(() =>
      expect(screen.getByTestId("attachments").textContent).toContain(
        "message.eml:message/rfc822:2048:b-eml"
      )
    );

    // L'envoi reprend et contient la référence du `.eml`.
    fireEvent.click(screen.getByTestId(`send-${composeId}`));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        "/mail/send",
        expect.objectContaining({ attachment_ids: ["b-eml"] })
      )
    );
  });

  it("conserve la source du .eml pendant le dépôt et reprend le dépôt après actualisation", async () => {
    apiState.accounts = TWO_BOXES;
    apiState.thread = threadDetail("t1");
    // Récupération **immédiate**, **dépôt retardé** : la pièce reste `uploading`.
    api.downloadBlob.mockResolvedValue({
      blob: new Blob(["From: marc@ex.fr\r\n"], { type: "message/rfc822" }),
      filename: "message.eml",
    });
    const uploadReleases = [];
    api.uploadFile.mockImplementation(
      () =>
        new Promise((resolve) => {
          uploadReleases.push(() =>
            resolve({
              blob_id: "b-eml-2",
              name: "message.eml",
              size: 2048,
              type: "message/rfc822",
            })
          );
        })
    );
    api.post.mockImplementation((path) => {
      if (path === "/mail/drafts") return Promise.resolve({ draft_id: "srv-eml" });
      if (path === "/mail/send") return Promise.resolve({ status: "sent" });
      return Promise.resolve({ states: {}, changed: {} });
    });

    const view = renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() =>
      expect(screen.getByTestId("threadSubject").textContent).toBe("Réservation groupe")
    );

    // Transfert : la récupération aboutit, le **dépôt** reste en vol (`uploading`).
    fireEvent.click(screen.getByText("Transférer en pièce jointe"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    await waitFor(() => expect(uploadReleases.length).toBe(1));
    await waitFor(() =>
      expect(screen.getByTestId("attachmentStatuses").textContent).toBe("message.eml:uploading")
    );

    const composeId = screen
      .getByTestId(/^close-compose-/)
      .getAttribute("data-testid")
      .replace("close-", "");

    // Fermeture **pendant le dépôt** : la source est persistée (pièce non prête).
    fireEvent.click(screen.getByTestId(`close-${composeId}`));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("0"));
    const stored = JSON.parse(window.localStorage.getItem(DRAFT_STORE_KEY) || "{}");
    const kept = stored["3"][composeId].attachments[0];
    expect(kept.status).toBe("uploading");
    expect(kept.source).toEqual({ messageId: "m1", mailboxId: 2 });

    // Actualisation, puis reprise : la récupération **et** le dépôt sont relancés.
    view.unmount();
    renderMail("/messagerie/2/inbox?thread=t1");
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("2"));
    fireEvent.click(screen.getByTestId(`resume-${composeId}`));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    await waitFor(() => expect(uploadReleases.length).toBe(2));

    // Pendant cette reprise, l'envoi reste **bloqué** : il attend le dépôt en vol,
    // aucun `/mail/send` ne part sans le `.eml`.
    fireEvent.click(screen.getByTestId(`send-${composeId}`));
    await waitFor(() => expect(screen.getByTestId("statuses").textContent).toBe("sending"));
    expect(api.post).not.toHaveBeenCalledWith("/mail/send", expect.anything());

    // Le dépôt se confirme : l'envoi retenu part et transmet la référence du `.eml`.
    uploadReleases.at(-1)();
    await waitFor(() =>
      expect(screen.getByTestId("attachments").textContent).toContain(
        "message.eml:message/rfc822:2048:b-eml-2"
      )
    );
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        "/mail/send",
        expect.objectContaining({ attachment_ids: ["b-eml-2"] })
      )
    );
  });
});

/** Chemin de préparation d'une photo de signature (fin d'URL stable). */
const PREPARE_PHOTO = /\/signature-photo\/prepare$/;

/** Trois boîtes internes distinctes, chacune avec sa signature et sa photo Drive. */
const PHOTO_BOXES = [
  {
    id: 1,
    address: "dany@hotel-a.localhost",
    is_default: true,
    signature_html: "<strong>Dany</strong>",
    signature_photo: { eligible: true, file_id: "drive-dany" },
  },
  {
    id: 2,
    address: "ilyas@hotel-a.localhost",
    signature_html: "<strong>Ilyas</strong>",
    signature_photo: { eligible: true, file_id: "drive-ilyas" },
  },
  {
    id: 3,
    address: "enzo@hotel-a.localhost",
    signature_html: "<strong>Enzo</strong>",
    signature_photo: { eligible: true, file_id: "drive-enzo" },
  },
];

/** Dernier corps HTML posé par la sonde `Probe` (marqueur photo compris). */
function lastProbeHtml() {
  const nodes = screen.getAllByTestId(/^compose-/);
  return nodes[nodes.length - 1].getAttribute("data-html") || "";
}

describe("MailProvider — photo de signature par boîte", () => {
  it("pose la signature et l'aperçu photo de la boîte éligible, jamais ceux d'une autre boîte", async () => {
    apiState.accounts = PHOTO_BOXES;
    const view = renderMail("/messagerie/1/inbox");
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("3"));

    // Boîte de Dany : son texte et son aperçu photo, préparé en attente.
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(lastProbeHtml()).toContain("data-signature-photo");
    expect(lastProbeHtml()).toContain("/api/mail/accounts/1/signature-photo");
    expect(lastProbeHtml()).toContain("Dany");
    expect(screen.getByTestId("photoStatuses").textContent).toBe("preparing:");

    // Boîte d'Enzo : sa propre signature et son propre aperçu, sans trace de Dany.
    view.unmount();
    renderMail("/messagerie/3/inbox");
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("3"));
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    expect(lastProbeHtml()).toContain("/api/mail/accounts/3/signature-photo");
    expect(lastProbeHtml()).toContain("Enzo");
    expect(lastProbeHtml()).not.toContain("/api/mail/accounts/1/signature-photo");
  });

  it("n'ajoute ni aperçu ni état photo pour une boîte non éligible (hôtel client)", async () => {
    apiState.accounts = [
      {
        id: 1,
        address: "contact@client.localhost",
        is_default: true,
        signature_html: "<strong>Réception</strong>",
        // Organisation cliente : la photo de signature n'est pas ouverte.
        signature_photo: { eligible: false },
      },
    ];
    const prepares = [];
    api.post.mockImplementation((path) => {
      if (PREPARE_PHOTO.test(path)) {
        prepares.push(path);
        return Promise.resolve({});
      }
      return Promise.resolve({ states: {}, changed: {} });
    });

    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("1"));
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // Le texte de signature reste, mais aucune image n'est injectée…
    expect(screen.getByTestId("bodies").textContent).toContain("Réception");
    expect(screen.getByTestId("bodies").textContent).not.toContain("data-signature-photo");
    expect(screen.getByTestId("photoStatuses").textContent).toBe("-");
    // …et aucune préparation n'est déclenchée côté serveur.
    expect(prepares).toHaveLength(0);
  });

  it("prépare la photo une seule fois par rédaction et l'envoie inline sous sa référence cid:", async () => {
    apiState.accounts = PHOTO_BOXES;
    let prepares = 0;
    api.post.mockImplementation((path) => {
      if (PREPARE_PHOTO.test(path)) {
        prepares += 1;
        return Promise.resolve({
          cid: "cid-1",
          blob_id: "b-photo",
          name: "signature.png",
          size: 1024,
          type: "image/png",
        });
      }
      if (path === "/mail/send") return Promise.resolve({ status: "sent" });
      return Promise.resolve({ states: {}, changed: {} });
    });

    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("3"));
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // La préparation aboutit : l'attente disparaît, un seul appel au serveur.
    await waitFor(() => expect(prepares).toBe(1));
    await waitFor(() =>
      expect(screen.queryByText(/Préparation de la photo de signature/)).toBeNull()
    );
    expect(prepares).toBe(1);

    // Envoi : le corps porte la référence `cid:` durable ; la photo voyage inline.
    fireEvent.click(screen.getByTestId(/^send-/));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        "/mail/send",
        expect.objectContaining({
          attachment_ids: ["b-photo"],
          inline_ids: ["b-photo"],
        })
      )
    );
    const payload = api.post.mock.calls.find(([path]) => path === "/mail/send")[1];
    expect(payload.html_body).toContain("cid:cid-1");
    expect(payload.html_body).toContain("Dany");
    // L'URL d'aperçu locale n'est jamais transmise au destinataire.
    expect(payload.html_body).not.toContain("/api/mail/accounts/1/signature-photo");
  });

  it("reprend un brouillon photo sans doubler la signature ni le dépôt", async () => {
    apiState.accounts = [PHOTO_BOXES[0]];
    seedDrafts([
      draft(
        "compose-1",
        1,
        "Brouillon photo",
        '<p>Bonjour</p><div class="pw-signature"><img data-signature-photo="1"' +
          ' src="/api/mail/accounts/1/signature-photo" alt="Photo de signature">' +
          "<strong>Dany</strong></div>"
      ),
    ]);
    let prepares = 0;
    api.post.mockImplementation((path) => {
      if (PREPARE_PHOTO.test(path)) {
        prepares += 1;
        return Promise.resolve({
          cid: "cid-1",
          blob_id: "b-photo",
          name: "signature.png",
          size: 1024,
          type: "image/png",
        });
      }
      return Promise.resolve({ states: {}, changed: {} });
    });

    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // Le corps repris garde **une seule** image de signature : pas de doublon.
    const body = screen.getByTestId("bodies").textContent;
    expect(body.match(/data-signature-photo/g) || []).toHaveLength(1);
    expect(body).toContain("Dany");
    expect(body).toContain("Bonjour");
    // Le dépôt est relancé une seule fois pour cette reprise.
    await waitFor(() => expect(prepares).toBe(1));
  });

  it("reprend un brouillon dont la photo préparée a expiré : Réessayer ou Envoyer sans photo", async () => {
    apiState.accounts = [PHOTO_BOXES[0]];
    // Copie locale portant déjà une référence préparée (`cid`/`blob_id`).
    seedDrafts([
      {
        ...draft(
          "compose-1",
          1,
          "Brouillon photo expirée",
          '<p>Bonjour</p><div class="pw-signature"><img data-signature-photo="1"' +
            ' src="/api/mail/accounts/1/signature-photo" alt="Photo de signature">' +
            "<strong>Dany</strong></div>"
        ),
        clientKey: "cle-expiree",
        signaturePhoto: {
          status: "ready",
          cid: "cid-vieux",
          blob_id: "b-vieux",
          name: "signature.png",
          size: 1024,
          type: "image/png",
        },
      },
    ]);
    const sent = [];
    api.post.mockImplementation((path, body) => {
      if (path === "/mail/send") {
        sent.push(body);
        // Le blob préparé a été purgé : Stalwart refuse (422 « expiré »).
        return Promise.reject(
          new ApiError(422, "Une pièce jointe a expiré ou est introuvable.")
        );
      }
      return Promise.resolve({ states: {}, changed: {} });
    });

    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("resumables").textContent).toBe("1"));
    fireEvent.click(screen.getByTestId("resume-compose-1"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // La référence préparée est **réutilisée** : aucune nouvelle préparation.
    expect(screen.getByTestId("photoStatuses").textContent).toBe("ready:cid-vieux");

    // Envoi : le refus certain (422 « expiré ») propose les deux issues.
    fireEvent.click(screen.getByTestId(/^send-/));
    await screen.findByText("Réessayer");
    expect(screen.getByText("Envoyer sans photo")).toBeTruthy();
    // Aucun renvoi automatique : un seul appel d'envoi.
    expect(sent).toHaveLength(1);
    // Le texte, la signature écrite et la rédaction elle-même sont conservés.
    const body = screen.getByTestId("bodies").textContent;
    expect(body).toContain("Bonjour");
    expect(body).toContain("Dany");
    expect(screen.getByTestId("composes").textContent).toBe("1");

    // « Envoyer sans photo » repart avec la **même** clé d'idempotence ; l'image
    // est retirée mais le texte de signature reste.
    fireEvent.click(screen.getByText("Envoyer sans photo"));
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1].client_key).toBe(sent[0].client_key);
    expect(sent[1].html_body).not.toContain("data-signature-photo");
    expect(sent[1].html_body).toContain("Dany");
    expect(sent[1].attachment_ids).toEqual([]);
    expect(sent[1].inline_ids).toEqual([]);
  });

  it("conserve la photo préparée lors d'un changement rapide de boîte", async () => {
    apiState.accounts = [PHOTO_BOXES[0], PHOTO_BOXES[1]];
    const prepareCalls = [];
    api.post.mockImplementation((path) => {
      const match = /\/mail\/accounts\/(\d+)\/signature-photo\/prepare$/.exec(path);
      if (match) {
        prepareCalls.push(match[1]);
        return Promise.resolve({
          cid: `cid-${match[1]}`,
          blob_id: `b-${match[1]}`,
          name: "signature.png",
          size: 1024,
          type: "image/png",
        });
      }
      if (path === "/mail/send") return Promise.resolve({ status: "sent" });
      return Promise.resolve({ states: {}, changed: {} });
    });

    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("2"));
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    await waitFor(() => expect(prepareCalls).toEqual(["1"]));

    // Changement immédiat : la rédaction de la boîte 1 est rangée hors de vue.
    fireEvent.click(screen.getByText("Boite 2"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("2"));
    expect(screen.getByTestId("composes").textContent).toBe("1");
    expect(screen.getByTestId("mailboxIds").textContent).toBe("1");

    // Nouvelle rédaction dans la boîte 2 : sa **propre** photo est préparée.
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("2"));
    await waitFor(() => expect(prepareCalls).toEqual(["1", "2"]));

    // Retour boîte 1 : la composition d'origine et sa photo sont intactes,
    // sans nouvelle préparation (le résultat est conservé en mémoire).
    fireEvent.click(screen.getByText("Boite 1"));
    await waitFor(() => expect(screen.getByTestId("activeMailbox").textContent).toBe("1"));
    expect(screen.getByTestId("bodies").textContent).toContain(
      "/api/mail/accounts/1/signature-photo"
    );
    expect(prepareCalls.filter((id) => id === "1")).toHaveLength(1);
  });
});

describe("MailProvider — photo de signature indisponible (Drive en panne)", () => {
  /** Préparation pilotable : `driveDown` fait échouer le prochain appel. */
  function driveThatFailsOnce() {
    const state = { down: true, prepares: 0 };
    api.post.mockImplementation((path) => {
      if (PREPARE_PHOTO.test(path)) {
        state.prepares += 1;
        if (state.down) return Promise.reject(new ApiError(502, "Drive indisponible"));
        return Promise.resolve({
          cid: "cid-1",
          blob_id: "b-photo",
          name: "signature.png",
          size: 1024,
          type: "image/png",
        });
      }
      if (path === "/mail/send") return Promise.resolve({ status: "sent" });
      return Promise.resolve({ states: {}, changed: {} });
    });
    return state;
  }

  it("signale l'échec, relance sur « Réessayer » et envoie alors avec la photo", async () => {
    apiState.accounts = [PHOTO_BOXES[0]];
    const drive = driveThatFailsOnce();

    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("1"));
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));

    // Échec clair : message + deux issues proposées.
    await screen.findByText("Drive indisponible");
    expect(screen.getByText("Réessayer")).toBeTruthy();
    expect(screen.getByText("Envoyer sans photo")).toBeTruthy();

    // Drive revient : « Réessayer » relance une préparation et aboutit.
    drive.down = false;
    fireEvent.click(screen.getByText("Réessayer"));
    await waitFor(() =>
      expect(screen.queryByText(/Préparation de la photo de signature/)).toBeNull()
    );
    expect(screen.queryByText("Réessayer")).toBeNull();

    fireEvent.click(screen.getByTestId(/^send-/));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        "/mail/send",
        expect.objectContaining({ attachment_ids: ["b-photo"], inline_ids: ["b-photo"] })
      )
    );
    const payload = api.post.mock.calls.find(([path]) => path === "/mail/send")[1];
    expect(payload.html_body).toContain("cid:cid-1");
  });

  it("« Envoyer sans photo » retire l'image et conserve le texte de signature", async () => {
    apiState.accounts = [PHOTO_BOXES[0]];
    driveThatFailsOnce();

    render(composeHarnessTree("/messagerie/1/inbox"));
    await waitFor(() => expect(screen.getByTestId("accounts").textContent).toBe("1"));
    fireEvent.click(screen.getByText("Nouveau"));
    await waitFor(() => expect(screen.getByTestId("composes").textContent).toBe("1"));
    await screen.findByText("Drive indisponible");

    fireEvent.click(screen.getByText("Envoyer sans photo"));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/mail/send", expect.anything()));
    const payload = api.post.mock.calls.find(([path]) => path === "/mail/send")[1];
    // L'image part sans photo, mais le texte de signature est préservé.
    expect(payload.html_body).not.toContain("data-signature-photo");
    expect(payload.html_body).toContain("Dany");
    expect(payload.attachment_ids).toEqual([]);
    expect(payload.inline_ids).toEqual([]);
  });
});

