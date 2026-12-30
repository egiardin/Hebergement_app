import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider.jsx";
import Button from "../components/Button.jsx";
import Icon from "../components/Icon.jsx";
import { api } from "../lib/api.js";
import { CARD_CATALOG } from "../lib/dashboardCards.js";

/** Périodes proposées. « 7 j » (sept derniers jours complets) est le défaut. */
const PERIODS = [
  { key: "7d", label: "7 j", title: "7 derniers jours" },
  { key: "1m", label: "1 mois", title: "1 mois glissant" },
  { key: "3m", label: "3 mois", title: "3 mois glissants" },
  { key: "today", label: "Aujourd'hui · en direct", title: "Aujourd'hui · en direct" },
];
const DEFAULT_PERIOD = "7d";
// Cadence de rafraîchissement du mode direct, onglet visible uniquement.
const LIVE_INTERVAL_MS = 10000;

const numberFmt = new Intl.NumberFormat("fr-FR");

function formatDay(iso, tz) {
  if (!iso) return "";
  try {
    return new Intl.DateTimeFormat("fr-FR", {
      day: "2-digit",
      month: "long",
      year: "numeric",
      timeZone: tz || undefined,
    }).format(new Date(iso));
  } catch (error) {
    return iso;
  }
}

function formatStamp(iso, tz) {
  if (!iso) return "";
  try {
    return new Intl.DateTimeFormat("fr-FR", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      timeZone: tz || undefined,
    }).format(new Date(iso));
  } catch (error) {
    return iso;
  }
}

/**
 * Libellé du jour calendaire **précédent** `iso`, calculé dans `tz`.
 * On retranche un jour **calendaire** — et non 24 h — car une journée ne fait
 * pas toujours 24 h : au changement d'heure, soustraire 86 400 000 ms décale
 * l'affichage d'un jour (ex. Europe/Paris au passage à l'heure d'été).
 */
export function previousDayLabel(iso, tz) {
  if (!iso) return "";
  const base = new Date(iso);
  if (Number.isNaN(base.getTime())) return "";
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      timeZone: tz || undefined,
    }).formatToParts(base);
    const at = (type) => Number(parts.find((part) => part.type === type)?.value);
    // Date « civile » ramenée à un instant UTC : l'arithmétique en UTC ignore
    // les changements d'heure, seul le décalage calendaire nous intéresse.
    const civil = new Date(Date.UTC(at("year"), at("month") - 1, at("day")));
    civil.setUTCDate(civil.getUTCDate() - 1);
    return new Intl.DateTimeFormat("fr-FR", {
      day: "2-digit",
      month: "long",
      year: "numeric",
      timeZone: "UTC",
    }).format(civil);
  } catch (error) {
    return formatDay(iso, tz);
  }
}

function percent(share) {
  return `${Math.round((share || 0) * 100)} %`;
}

/**
 * Libellés lisibles des actions suivies, indexés par leur **identifiant stable**
 * (`call`, `book`, `form`) : ils décrivent exactement le signal observé. Un
 * identifiant inconnu retombe sur le libellé fourni par l'API.
 */
const ACTION_LABELS = {
  book: "Clic vers la réservation",
  call: "Clic sur le numéro",
  form: "Formulaire envoyé",
};

/**
 * Libellé d'une page : « / » est la **page d'accueil**, sinon le dernier segment
 * du chemin, lisible (tirets et soulignés remplacés par des espaces).
 */
function pageLabel(path) {
  if (!path || path === "/") return "Page d'accueil";
  const segment = path.split("/").filter(Boolean).at(-1) || path;
  let label = segment;
  try {
    label = decodeURIComponent(segment);
  } catch {
    // Un chemin contenant un échappement invalide reste affichable tel quel.
  }
  label = label.replace(/[-_]+/g, " ").trim();
  return label ? label[0].toLocaleUpperCase("fr-FR") + label.slice(1) : path;
}

// ---------------------------------------------------------------------------
// Primitives de présentation
// ---------------------------------------------------------------------------
function CardShell({ title, children }) {
  return (
    <section className="flex flex-col rounded-card border border-line bg-white p-5 shadow-card">
      <h2 className="text-sm font-extrabold tracking-[-0.02em] text-ink">{title}</h2>
      <div className="mt-4 flex flex-1 flex-col">{children}</div>
    </section>
  );
}

/** Panne isolée d'une source : les autres cartes restent lisibles. */
function CardUnavailable({ onRetry }) {
  return (
    <div className="flex flex-1 flex-col items-start gap-3">
      <p className="flex items-center gap-2 text-sm font-bold text-status-warn">
        <Icon.Alert size={16} />
        Indisponible
      </p>
      <p className="text-xs text-muted">
        Cette source n'a pas répondu. Les autres cartes restent à jour.
      </p>
      <Button variant="quiet" onClick={onRetry} className="mt-auto">
        <Icon.Refresh size={15} />
        Réessayer
      </Button>
    </div>
  );
}

/** Source jamais alimentée : l'hôtel n'a pas encore installé la mesure. */
function NotConnected() {
  return (
    <div className="flex flex-1 flex-col items-start gap-2">
      <p className="text-sm font-bold text-status-warn">Source à connecter</p>
      <p className="text-xs text-muted">
        Aucune mesure n'a encore été reçue pour cet hôtel. Installe le module de
        mesure sur le site pour alimenter cette carte.
      </p>
    </div>
  );
}

function EmptyMeasure({ message }) {
  return (
    <div className="flex flex-1 flex-col items-start gap-2">
      <p className="text-sm font-bold text-ink">0</p>
      <p className="text-xs text-muted">{message}</p>
    </div>
  );
}

/**
 * Barre horizontale d'un graphique. **Décorative** (`aria-hidden`) : la valeur
 * chiffrée est toujours rendue en texte à côté, jamais portée par la couleur ni
 * par la longueur seule. `width` est un pourcentage déjà borné ; le vert
 * principal (#58894B) est la teinte par défaut.
 */
function Bar({ width, tone = "bg-[#58894B]" }) {
  return (
    <div className="h-2.5 w-full overflow-hidden rounded-full bg-soft" aria-hidden="true">
      <div className={`h-full rounded-full ${tone}`} style={{ width: `${width}%` }} />
    </div>
  );
}

/** Pourcentage d'une barre : jamais 0 visible quand la valeur est non nulle. */
function barWidth(value, max) {
  if (!value || !max) return 0;
  return Math.max(3, Math.round((value / max) * 100));
}

// ---------------------------------------------------------------------------
// Cartes
// ---------------------------------------------------------------------------
/**
 * Carte 1 — visites mesurées et part des visites avec action, en **anneau**.
 * Le vert principal (#58894B) marque les visites avec action, le vert clair
 * (#A8C1A4) le reste ; le pourcentage exact est au centre et les deux volumes
 * sont affichés à côté, avec les mêmes teintes dans la légende.
 */
function ActivityCard({ card, period, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (period.coverage === "none") return <NotConnected />;

  const total = card.sessions ?? 0;
  const withAction = card.action_sessions ?? 0;
  const withoutAction = Math.max(0, total - withAction);
  // Anneau : deux segments nets, lisibles sur la carte blanche.
  const stop = `${(card.share ?? 0) * 100}%`;
  const ring = total
    ? `conic-gradient(#58894B 0 ${stop}, #A8C1A4 ${stop} 100%)`
    : undefined;

  return (
    <div className="flex flex-1 flex-col">
      <p className="text-3xl font-extrabold tracking-[-0.03em] text-ink">
        {numberFmt.format(total)}
      </p>
      <p className="text-xs text-muted">visites mesurées</p>

      <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-4">
        <div
          className="grid h-28 w-28 flex-none place-items-center rounded-full bg-soft"
          style={{ background: ring }}
        >
          <div className="grid h-[5.25rem] w-[5.25rem] place-items-center rounded-full bg-white">
            <p className="text-xl font-extrabold tabular-nums text-ink">
              {percent(card.share)}
              <span className="sr-only"> de visites avec action</span>
            </p>
          </div>
        </div>
        <dl className="grid min-w-32 flex-1 grid-cols-[auto_1fr] items-center gap-x-3 gap-y-2 text-sm sm:flex-none">
          <dt className="flex items-center gap-2 text-muted">
            <span className="h-2.5 w-2.5 rounded-full bg-[#58894B]" aria-hidden="true" />
            Avec action
          </dt>
          <dd className="text-right font-bold tabular-nums text-ink">
            {numberFmt.format(withAction)}
          </dd>
          <dt className="flex items-center gap-2 text-muted">
            <span className="h-2.5 w-2.5 rounded-full bg-[#A8C1A4]" aria-hidden="true" />
            Sans action
          </dt>
          <dd className="text-right font-bold tabular-nums text-ink">
            {numberFmt.format(withoutAction)}
          </dd>
        </dl>
      </div>
    </div>
  );
}

/**
 * Carte 2 — les actions sur le site, une barre par action, classées par volume
 * décroissant. Le **zéro** reste affiché ; une même visite peut cumuler
 * plusieurs actions (la somme des lignes dépasse le total des visites).
 */
function ActionsCard({ card, period, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (period.coverage === "none") return <NotConnected />;

  // Classement par volume décroissant ; à volume égal, l'ordre de l'API est
  // conservé (tri stable). L'échelle commune est le total des visites mesurées.
  const lines = [...card.lines].sort((a, b) => b.sessions - a.sessions);

  return (
    <div className="flex flex-1 flex-col">
      <ul className="flex flex-col gap-3">
        {lines.map((line) => (
          <li key={line.action} className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 text-sm font-bold text-ink">
                {ACTION_LABELS[line.action] ?? line.label}
              </span>
              <span className="flex-none text-sm font-bold tabular-nums text-ink">
                {numberFmt.format(line.sessions)}{" "}
                <span className="ml-1 text-xs font-normal text-muted">
                  {line.sessions > 1 ? "visites" : "visite"}
                </span>
              </span>
            </div>
            <Bar width={barWidth(line.sessions, card.sessions)} />
          </li>
        ))}
      </ul>
      <p className="mt-3 text-[11px] leading-relaxed text-muted">{card.overlap_note}</p>
    </div>
  );
}

/** Carte 3 — les services IA observés (volume de requêtes par service). */
function AiServicesCard({ card, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (!card.services.length) {
    return <EmptyMeasure message="Aucun service IA observé sur cette période." />;
  }

  const maxRequests = Math.max(1, ...card.services.map((service) => service.requests));

  return (
    <ul className="flex flex-1 flex-col gap-3">
      {card.services.map((service) => (
        <li key={service.name} className="flex flex-col gap-1">
          <div className="flex items-baseline justify-between gap-3">
            <span className="min-w-0 truncate text-sm font-bold text-ink" title={service.name}>
              {service.name}
            </span>
            <span className="flex-none text-sm font-bold text-ink">
              {numberFmt.format(service.requests)}{" "}
              <span className="ml-1 text-xs font-normal text-muted">requêtes</span>
            </span>
          </div>
          <Bar width={barWidth(service.requests, maxRequests)} />
          <span className="text-xs text-muted">{service.category_label}</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Carte 4 — les contenus consultés par les IA (pages servies avec succès).
 * Jusqu'à **quatre** pages, classées par requêtes réussies décroissantes ; le
 * libellé lisible, le chemin et le nombre de requêtes réussies sont affichés
 * pour chacune. « / » est présenté comme « Page d'accueil ».
 */
function AiContentCard({ card, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;

  const pages = [...(card.top_content || [])]
    .filter((page) => page.ok > 0)
    .sort((a, b) => b.ok - a.ok)
    .slice(0, 4);
  if (!pages.length) {
    return <EmptyMeasure message="Aucun contenu servi avec succès sur cette période." />;
  }

  return (
    <ul className="flex flex-1 flex-col divide-y divide-line">
      {pages.map((page) => (
        <li
          key={page.path}
          className="flex items-start justify-between gap-3 py-2 first:pt-0 last:pb-0"
        >
          <div className="min-w-0">
            <p className="break-words text-sm font-bold text-ink">{pageLabel(page.path)}</p>
            <p className="break-all text-xs text-muted">{page.path}</p>
          </div>
          <p className="flex-none text-right text-sm font-bold tabular-nums text-ink">
            {numberFmt.format(page.ok)}
            <span className="block text-xs font-normal text-muted">
              {page.ok === 1 ? "requête réussie" : "requêtes réussies"}
            </span>
          </p>
        </li>
      ))}
    </ul>
  );
}

/**
 * Vues des cartes, indexées par l'**identifiant stable** du catalogue : chaque
 * entrée porte la **source** de données serveur qui l'alimente et son composant.
 * Deux cartes de présentation peuvent partager la même source (les visites avec
 * action et le détail des actions viennent tous deux de `actions` ; les services
 * et les contenus IA de `ai`).
 */
const CARD_VIEWS = {
  activity: { source: "actions", Card: ActivityCard },
  actions: { source: "actions", Card: ActionsCard },
  "ai-services": { source: "ai", Card: AiServicesCard },
  "ai-content": { source: "ai", Card: AiContentCard },
};

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------
export default function DashboardPage() {
  const { user, isAdmin } = useAuth();
  const impersonating = Boolean(user?.impersonating);
  // Un admin hors impersonation choisit l'hôtel (comme dans l'administration) ;
  // un client, ou un admin en impersonation, est borné côté serveur.
  const needsHotelPicker = isAdmin && !impersonating;

  const [period, setPeriod] = useState(DEFAULT_PERIOD);
  const [orgs, setOrgs] = useState(null);
  const [domain, setDomain] = useState(needsHotelPicker ? "" : null);
  const [state, setState] = useState({ status: "loading" });

  // Identifiant de sélection : incrémenté **à chaque nouvelle sélection**
  // (hôtel ou période). Seule la dernière sélection peut écrire l'état ; une
  // réponse plus ancienne est toujours écartée.
  const requestId = useRef(0);
  // Requête en vol : `{ key, controller }`. Deux requêtes ne peuvent pas viser la
  // **même** sélection en même temps, et une requête lente n'est jamais invalidée
  // par le simple passage du temps.
  const inFlight = useRef(null);

  // Liste des hôtels (admin uniquement) — même source que l'administration.
  useEffect(() => {
    if (!needsHotelPicker) return;
    let active = true;
    api
      .get("/admin/organizations")
      .then((list) => {
        if (!active) return;
        setOrgs(list);
        setDomain(list.length ? list[0].domain : "");
      })
      .catch(() => {
        if (active) setOrgs([]);
      });
    return () => {
      active = false;
    };
  }, [needsHotelPicker]);

  // `silent` : rafraîchissement en direct — on garde les données affichées
  // (aucun état « chargement »), donc **aucun clignotement** de la page ; seule
  // la dernière réponse fait foi.
  const load = useCallback((options = {}) => {
    const silent = Boolean(options.silent);
    if (needsHotelPicker && !domain) return undefined;
    const key = `${period}|${domain ?? ""}`;

    // Même sélection déjà en vol : on n'empile **pas** de requête simultanée. La
    // requête en cours fera foi, même si elle dépasse l'intervalle de
    // rafraîchissement : sa réponse n'est donc jamais invalidée par le tic suivant.
    if (inFlight.current && inFlight.current.key === key) return undefined;

    // Changement de sélection (hôtel ou période) : la requête précédente devient
    // caduque, et sa réponse tardive sera écartée.
    if (inFlight.current) inFlight.current.controller.abort();
    const controller = new AbortController();
    const id = (requestId.current += 1);
    inFlight.current = { key, controller };

    const settle = () => {
      if (inFlight.current?.controller === controller) inFlight.current = null;
    };
    if (!silent) setState({ status: "loading" });

    const query = new URLSearchParams({ period });
    if (domain) query.set("domain", domain);

    api
      .get(`/dashboard/summary?${query.toString()}`, { signal: controller.signal })
      .then((data) => {
        if (id !== requestId.current) return; // une sélection plus récente a primé
        setState({ status: "ready", data });
      })
      .catch((error) => {
        if (error?.name === "AbortError") return;
        if (id !== requestId.current) return;
        // Un rafraîchissement silencieux en échec ne remplace pas l'affichage :
        // on conserve la dernière donnée valide plutôt que d'effacer la page.
        if (silent) return;
        setState({ status: "error", error });
      })
      .finally(settle);

    return () => {
      controller.abort();
      // Nettoyage d'effet (StrictMode : montage → démontage → remontage) : on
      // libère **immédiatement** la requête annulée pour que le remontage puisse
      // en lancer une nouvelle. La protection contre les réponses tardives reste
      // assurée par `requestId` (l'ancienne réponse est ignorée).
      if (inFlight.current?.controller === controller) inFlight.current = null;
    };
  }, [period, domain, needsHotelPicker]);

  useEffect(() => load(), [load]);

  // Mode « Aujourd'hui · en direct » : rafraîchit les compteurs toutes les 10 s
  // **tant que l'onglet est visible**. Un rafraîchissement est déclenché au
  // retour de visibilité ; en arrière-plan, la page reste calme.
  useEffect(() => {
    if (period !== "today") return undefined;
    const refresh = () => {
      if (document.visibilityState === "visible") load({ silent: true });
    };
    const timer = window.setInterval(refresh, LIVE_INTERVAL_MS);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [period, load]);

  const data = state.status === "ready" ? state.data : null;
  const summary = data
    ? {
        scope: data.scope,
        period: data.period,
        cards: data.cards,
      }
    : null;

  const range = useMemo(() => {
    if (!summary) return "";
    const { start, end, timezone, live } = summary.period;
    // Mode direct : la journée en cours n'a pas de borne de fin complète.
    if (live) return "depuis minuit, mise à jour en continu";
    // La borne de fin est **exclusive** (aujourd'hui à minuit) : on affiche le
    // dernier jour complet (la veille), en retranchant un **jour calendaire**
    // dans le fuseau de la période — jamais 24 h, faux au changement d'heure.
    return `du ${formatDay(start, timezone)} au ${previousDayLabel(end, timezone)}`;
  }, [summary]);

  return (
    <div className="flex h-full flex-col overflow-hidden bg-cream">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-3 border-b border-line bg-white px-4 py-4 sm:px-6">
        <div className="min-w-0">
          <h1 className="truncate text-lg font-extrabold tracking-[-0.03em] text-ink">
            {summary?.scope.hotel || user?.org_name || "Tableau de bord"}
          </h1>
          <p className="text-xs text-muted">Activité du site et services IA.</p>
        </div>

        <div className="ml-auto flex max-w-full flex-wrap items-center gap-3">
          {needsHotelPicker ? (
            <label className="flex items-center gap-2 text-xs font-bold text-muted">
              Hôtel
              <select
                value={domain || ""}
                onChange={(event) => setDomain(event.target.value)}
                className="rounded-input border border-border-input bg-surface-warm px-2 py-1.5 text-xs font-bold text-ink outline-none transition focus:border-forest focus:ring-2 focus:ring-soft"
              >
                {(orgs || []).map((org) => (
                  <option key={org.id} value={org.domain}>
                    {org.name}
                  </option>
                ))}
              </select>
            </label>
          ) : null}

          <PeriodSelector value={period} onChange={setPeriod} />
        </div>
      </header>

      <div className="scroll-thin flex-1 overflow-y-auto p-4 sm:p-6">
        <div className="mx-auto flex max-w-6xl flex-col gap-4">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
            <span className="font-bold text-ink">{summary?.period.label || ""}</span>
            {range ? <span>{range}</span> : null}
            {summary?.period.live ? (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-soft px-2 py-0.5 font-bold text-forest-dark">
                <span
                  className="h-1.5 w-1.5 animate-pulse rounded-full bg-forest"
                  aria-hidden="true"
                />
                En direct · actualisation 10 s
              </span>
            ) : null}
            {summary?.period.coverage === "partial" ? (
              <span className="rounded-full bg-status-warn-bg px-2 py-0.5 font-bold text-status-warn">
                Couverture partielle — mesure démarrée après le début de la période
              </span>
            ) : null}
            {summary ? (
              <span className="ml-auto">
                Mis à jour le {formatStamp(data.generated_at, summary.period.timezone)}
              </span>
            ) : null}
          </div>

          {state.status === "error" ? (
            <GlobalError error={state.error} onRetry={load} />
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              {CARD_CATALOG.map(({ id, title }) => {
                const { source, Card } = CARD_VIEWS[id];
                return (
                  <CardShell key={id} title={title}>
                    {state.status === "loading" ? (
                      <CardSkeleton />
                    ) : (
                      <Card card={data.cards[source]} period={data.period} onRetry={load} />
                    )}
                  </CardShell>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function PeriodSelector({ value, onChange }) {
  return (
    <div
      role="group"
      aria-label="Période du Tableau de bord"
      className="flex max-w-full flex-wrap items-center gap-1 rounded-2xl border border-line bg-cream p-1 sm:rounded-full"
    >
      {PERIODS.map((item) => {
        const active = item.key === value;
        return (
          <button
            key={item.key}
            type="button"
            aria-pressed={active}
            title={item.title}
            onClick={() => onChange(item.key)}
            className={`rounded-full px-3 py-1.5 text-xs font-bold transition ${
              active ? "bg-forest text-white" : "text-muted hover:bg-soft hover:text-forest-dark"
            }`}
          >
            {item.label}
          </button>
        );
      })}
    </div>
  );
}

function CardSkeleton() {
  return (
    <div className="flex flex-1 animate-pulse flex-col gap-3" aria-hidden="true">
      <div className="h-7 w-24 rounded bg-soft" />
      <div className="h-3 w-40 rounded bg-soft" />
      <div className="mt-2 h-3 w-full rounded bg-soft" />
      <div className="h-3 w-5/6 rounded bg-soft" />
    </div>
  );
}

function GlobalError({ error, onRetry }) {
  const message =
    error?.status === 400
      ? "Choisis un hôtel pour afficher son activité."
      : error?.detail || "Le résumé du Tableau de bord n'a pas pu être chargé.";
  return (
    <div
      role="alert"
      className="flex flex-col items-center gap-3 rounded-card border border-status-err-bg bg-white p-8 text-center shadow-card"
    >
      <span className="flex h-11 w-11 items-center justify-center rounded-full bg-status-err-bg text-status-err">
        <Icon.Alert size={22} />
      </span>
      <p className="text-sm font-bold text-ink">{message}</p>
      <Button variant="ghost" onClick={onRetry}>
        <Icon.Refresh size={16} />
        Réessayer
      </Button>
    </div>
  );
}
