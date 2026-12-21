import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/**
 * Régression n°3 : l'**opposition à la mesure** doit arrêter **immédiatement**
 * les envois — y compris un envoi déjà programmé et les signaux suivants.
 *
 * Le module de mesure est un script autonome (IIFE) servi avec le site de
 * l'hôtel : on l'exécute ici dans un DOM jsdom pour rejouer ce scénario.
 */
const SOURCE = readFileSync(
  // Vitest s'exécute depuis `services/web`.
  resolve(process.cwd(), "../../caddy/sites/hotel-a/pierre-measure.js"),
  "utf8"
);

let fetchMock;

/** `localStorage` en mémoire : jsdom ne l'expose pas dans cet environnement de test. */
function fakeStorage() {
  const store = new Map();
  return {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(String(key), String(value)),
    removeItem: (key) => store.delete(key),
    clear: () => store.clear(),
  };
}

function boot() {
  document.body.innerHTML = "";
  const script = document.createElement("script");
  script.setAttribute("data-site-key", "site-1");
  script.setAttribute("data-endpoint", "/api/dashboard/collect");
  document.body.appendChild(script);
  // Hors analyse du parser, `document.currentScript` est nul : le module retombe
  // sur le dernier <script> du document, celui que l'on vient d'ajouter.
  new Function(SOURCE)();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("localStorage", fakeStorage());
  delete window.pierreMeasureOptOut;
  fetchMock = vi.fn(() => Promise.resolve({ ok: true }));
  vi.stubGlobal("fetch", fetchMock);
  boot();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("pierre-measure — opposition immédiate", () => {
  it("sans opposition, l'envoi programmé part (témoin du montage)", () => {
    vi.advanceTimersByTime(2000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/dashboard/collect");
    // CORS ouvert côté serveur : l'envoi doit partir **sans identifiant**.
    expect(options.credentials).toBe("omit");
    // L'envoi doit survivre à la navigation.
    expect(options.keepalive).toBe(true);
  });

  it("annule un envoi déjà programmé dès l'opposition", () => {
    window.pierreMeasure.trackPageview(); // un envoi est programmé
    window.pierreMeasure.optOut();
    vi.advanceTimersByTime(5000);

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("ignore les signaux émis après l'opposition", () => {
    window.pierreMeasure.optOut();
    window.pierreMeasure.trackPageview();
    window.pierreMeasure.formConfirmed();
    vi.advanceTimersByTime(5000);

    expect(fetchMock).not.toHaveBeenCalled();
  });
});
