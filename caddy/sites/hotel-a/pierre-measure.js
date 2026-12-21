/*
 * Module de mesure Pierre — réutilisable d'un hôtel à l'autre.
 *
 * Rôle
 * ----
 * Compter, côté **site public** de l'hôtel, les **visites humaines** (sessions)
 * et les **actions suivies** (formulaire de contact, clic « Appeler », clic
 * « Réserver »), puis transmettre ces signaux à l'API Pierre
 * (`POST /api/dashboard/collect`). Le collecteur GEO existant, lui, ne voit que
 * les robots : ce module ajoute la mesure des visiteurs humains.
 *
 * Mise en service (brancher un nouvel hôtel)
 * -------------------------------------------
 * 1. Copier ce fichier dans la racine du site de l'hôtel (à côté d'`index.html`).
 * 2. Ajouter une seule balise, **en fin de `body`**, avec la clé de collecte du
 *    site (rattachement site → hôtel fait **côté serveur**, jamais ici) :
 *
 *      <script src="/pierre-measure.js"
 *              data-site-key="site-<domaine-en-slug>"
 *              data-endpoint="http://app.localhost/api/dashboard/collect"
 *              defer></script>
 *
 * 3. Marquer les actions sur les éléments concernés (identifiants stables) :
 *      - Appeler : tout lien `<a href="tel:…">` est détecté automatiquement ;
 *      - Réserver : `<a data-pierre-action="book" href="…">` (ou, à défaut,
 *        un lien vers le moteur de réservation) ;
 *      - Formulaire de contact : appeler `window.pierreMeasure.formConfirmed()`
 *        **après la confirmation du serveur du formulaire** (voir plus bas).
 *
 * Garanties
 * ---------
 * - **Respect du choix du visiteur** : si « Do Not Track » est actif ou si le
 *   visiteur s'est opposé (`localStorage "pierre.measure.optout" = "1"` ou
 *   `window.pierreMeasureOptOut = true`), le module ne collecte **rien**.
 * - **Aucun contenu de formulaire** : seuls la nature de l'action, le chemin et
 *   le référent de campagne sont transmis — jamais les valeurs saisies.
 * - **En arrière-plan** : l'envoi est différé et non bloquant (`fetch` +
 *   `keepalive`), la navigation n'est jamais ralentie ni bloquée.
 * - **Aucun identifiant joint** : l'envoi part sans cookie (`credentials:
 *   "omit"`). La collecte est anonyme et le serveur répond en CORS ouvert
 *   (`Access-Control-Allow-Origin: *`), que le navigateur refuse dès que des
 *   identifiants accompagnent la requête — `sendBeacon`, qui force « include »,
 *   se ferait donc bloquer au contrôle préalable CORS.
 * - **Réémissions ignorées** : chaque signal porte une clé d'idempotence
 *   stable ; une réémission ne recompte pas (déduplication côté serveur).
 */
(function () {
  "use strict";

  var script =
    document.currentScript ||
    (function () {
      var all = document.getElementsByTagName("script");
      return all[all.length - 1];
    })();

  var SITE_KEY = script.getAttribute("data-site-key") || "";
  var ENDPOINT =
    script.getAttribute("data-endpoint") || "/api/dashboard/collect";
  var SESSION_STORAGE_KEY = "pierre.measure.session";
  var OPTOUT_KEY = "pierre.measure.optout";
  var FLUSH_DELAY_MS = 1500;

  if (!SITE_KEY) return; // sans clé, le site n'est pas rattaché : on ne collecte pas.

  // --- Respect du choix du visiteur ---------------------------------------
  function visitorOptedOut() {
    if (typeof window.pierreMeasureOptOut === "boolean") return window.pierreMeasureOptOut;
    var dnt =
      navigator.doNotTrack || window.doNotTrack || navigator.msDoNotTrack;
    if (dnt === "1" || dnt === "yes") return true;
    try {
      return window.localStorage.getItem(OPTOUT_KEY) === "1";
    } catch (error) {
      return false;
    }
  }

  if (visitorOptedOut()) {
    // On expose une API inerte : le site peut appeler formConfirmed() sans risque.
    window.pierreMeasure = { formConfirmed: function () {}, optOut: function () {} };
    return;
  }

  // --- Identifiant de session (par onglet, non persistant) -----------------
  function sessionId() {
    try {
      var existing = window.sessionStorage.getItem(SESSION_STORAGE_KEY);
      if (existing) return existing;
      var fresh = randomId();
      window.sessionStorage.setItem(SESSION_STORAGE_KEY, fresh);
      return fresh;
    } catch (error) {
      // Stockage indisponible : session purement en mémoire.
      if (!sessionId._memory) sessionId._memory = randomId();
      return sessionId._memory;
    }
  }

  function randomId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "s-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
  }

  // --- File d'attente et envoi en arrière-plan -----------------------------
  var queue = [];
  var timer = null;

  function utmFromQuery() {
    var params = new URLSearchParams(window.location.search);
    return {
      utm_source: params.get("utm_source") || "",
      utm_medium: params.get("utm_medium") || "",
      utm_campaign: params.get("utm_campaign") || "",
    };
  }

  function push(event) {
    // L'opposition peut survenir **après** le chargement (bouton de refus) : on
    // revérifie la décision à chaque signal, sans attendre un rechargement.
    if (visitorOptedOut()) {
      queue = [];
      return;
    }
    var utm = utmFromQuery();
    queue.push({
      site_key: SITE_KEY,
      session_id: sessionId(),
      event_type: event.event_type,
      action: event.action || null,
      path: event.path || window.location.pathname || "/",
      referer: event.referer != null ? event.referer : document.referrer || "",
      utm_source: utm.utm_source,
      utm_medium: utm.utm_medium,
      utm_campaign: utm.utm_campaign,
      // Clé d'idempotence **stable** : une même action réémise ne recompte pas.
      event_key: event.event_key,
      occurred_at: new Date().toISOString(),
    });
    scheduleFlush();
  }

  function scheduleFlush() {
    if (timer) return;
    timer = window.setTimeout(flush, FLUSH_DELAY_MS);
  }

  function flush() {
    timer = null;
    // Un envoi déjà programmé ne doit pas partir après un refus du visiteur.
    if (visitorOptedOut()) {
      queue = [];
      return;
    }
    if (!queue.length) return;
    var payload = JSON.stringify({ events: queue.splice(0, queue.length) });
    // Envoi en arrière-plan qui **survit à la navigation** (`keepalive`).
    // On n'attache **aucun** identifiant (`credentials: "omit"`) : la collecte
    // est anonyme et le serveur répond en CORS ouvert (`*`), que le navigateur
    // refuse dès que des identifiants sont joints. `sendBeacon` force « include »
    // et se ferait donc bloquer au contrôle préalable CORS : on ne l'utilise pas.
    try {
      fetch(ENDPOINT, {
        method: "POST",
        credentials: "omit",
        keepalive: true,
        headers: { "Content-Type": "application/json" },
        body: payload,
      }).catch(function () {
        /* mesure best-effort : une panne réseau ne doit jamais gêner le visiteur */
      });
    } catch (error) {
      /* ignore */
    }
  }

  // La file part aussi avant de quitter la page.
  window.addEventListener("pagehide", flush, { once: false });

  // --- Vues de page --------------------------------------------------------
  var pageviewCount = 0;

  function trackPageview() {
    pageviewCount += 1;
    // Clé stable : même chemin, même session, même rang de vue ⇒ même clé.
    push({
      event_type: "pageview",
      event_key: [sessionId(), "pv", window.location.pathname, pageviewCount].join("|"),
    });
  }

  // Navigation SPA (pushState/replaceState) + boutons précédent/suivant.
  function wrapHistory(method) {
    var original = window.history[method];
    if (typeof original !== "function") return;
    window.history[method] = function () {
      var result = original.apply(this, arguments);
      trackPageview();
      return result;
    };
  }
  wrapHistory("pushState");
  wrapHistory("replaceState");
  window.addEventListener("popstate", trackPageview);

  // --- Actions suivies -----------------------------------------------------
  function trackAction(kind, key) {
    push({
      event_type: "action",
      action: kind,
      event_key: [sessionId(), "act", kind, key].join("|"),
    });
    flush(); // un clic peut mener à une navigation immédiate : on envoie tout de suite.
  }

  function onClick(event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") return;
    var marked = target.closest("[data-pierre-action]");
    var link = target.closest("a[href]");

    if (marked) {
      var kind = marked.getAttribute("data-pierre-action");
      if (kind === "book" || kind === "call" || kind === "form") {
        trackAction(kind, marked.getAttribute("href") || "/");
        return;
      }
    }
    if (link) {
      var href = link.getAttribute("href") || "";
      if (href.toLowerCase().indexOf("tel:") === 0) {
        // « Appeler » : signal observé au **clic** sur le lien téléphonique.
        trackAction("call", href);
      } else if (/reserv|booking|resa/i.test(href)) {
        // « Réserver » : signal observé au **clic** vers le moteur de réservation.
        trackAction("book", href);
      }
    }
  }

  document.addEventListener("click", onClick, true);

  // --- Formulaire de contact ----------------------------------------------
  // On ne transmet **jamais** le contenu du formulaire : le site appelle
  // `formConfirmed()` une fois la demande acceptée par le serveur du formulaire.
  var formCount = 0;
  function formConfirmed() {
    formCount += 1;
    trackAction("form", "contact-" + formCount);
  }

  // --- API publique --------------------------------------------------------
  window.pierreMeasure = {
    formConfirmed: formConfirmed,
    trackPageview: trackPageview,
    flush: flush,
    optOut: function () {
      try {
        window.localStorage.setItem(OPTOUT_KEY, "1");
      } catch (error) {
        /* ignore */
      }
      // Arrêt **immédiat** : file vidée et envoi différé annulé. Les signaux
      // suivants sont bloqués par la revérification dans `push()`/`flush()`.
      queue = [];
      if (timer) {
        window.clearTimeout(timer);
        timer = null;
      }
    },
  };

  // Vue initiale.
  trackPageview();
})();
