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
  return { api, ApiError, readToken: () => "jeton", uploadFile: api.uploadFile, downloadBlob: api.downloadBlob };
});

vi.mock("../auth/AuthProvider.jsx", () => ({
  useAuth: () => ({ user: auth.user, refreshUser: auth.refreshUser }),
}));

import { api, ApiError } from "../lib/api.js";
import { MailProvider, useMail } from "./MailProvider.jsx";

/** Sonde : fenêtres ouvertes, copies récupérables et commandes associées. */
function Probe() {
  const {
    composes,
    accounts,
    resumableDrafts,
    resumeDraft,
    openCompose,
    closeCompose,
    sendCompose,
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
      <p data-testid="mailboxIds">{composes.map((entry) => entry.mailboxId).join(",")}</p>
      <p data-testid="statuses">{composes.map((entry) => entry.status).join(",")}</p>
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
