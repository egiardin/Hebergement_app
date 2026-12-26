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
];
const DEFAULT_PERIOD = "7d";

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

// ---------------------------------------------------------------------------
// Série journalière (courbe de la carte Audience)
// ---------------------------------------------------------------------------
/**
 * Les deux séries tracées. Elles se distinguent par le **tracé** (plein vs
 * tireté) et le **marqueur** (disque vs anneau), pas par la seule couleur : la
 * lecture tient sans percevoir les couleurs.
 */
const SERIES = [
  { key: "visits", label: "Visites", stroke: "#568B47", dash: undefined },
  { key: "action_visits", label: "Visites avec action", stroke: "#103d2c", dash: "5 4" },
];

/**
 * Indices des jours qui reçoivent un libellé de date. Une période **courte**
 * (7 j) affiche tous ses jours ; une période **longue** (1 mois, 3 mois) n'en
 * affiche qu'une poignée, régulièrement espacés, en gardant **toujours** le
 * premier et le dernier — jamais deux libellés sur le même jour.
 */
export function selectLabelIndices(total, max = 8) {
  if (total <= 0) return [];
  if (total <= max) return Array.from({ length: total }, (_, i) => i);
  const step = (total - 1) / (max - 1);
  const chosen = new Set();
  for (let i = 0; i < max; i += 1) chosen.add(Math.round(i * step));
  return [...chosen].sort((a, b) => a - b);
}

/** « AAAA-MM-JJ » → « JJ/MM » (jour civil, sans glissement de fuseau). */
export function formatSeriesDay(day) {
  if (!day) return "";
  const date = new Date(`${day}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return day;
  return new Intl.DateTimeFormat("fr-FR", {
    day: "2-digit",
    month: "2-digit",
    timeZone: "UTC",
  }).format(date);
}

function formatSeriesDayLong(day) {
  if (!day) return "";
  const [year, month, dayOfMonth] = String(day).split("-").map(Number);
  if (!year || !month || !dayOfMonth) return day;
  return new Intl.DateTimeFormat("fr-FR", {
    day: "2-digit",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(year, month - 1, dayOfMonth)));
}

/** Libellé accessible d'un point : la valeur exacte, jamais la seule couleur. */
export function seriesPointLabel(point) {
  const day = formatSeriesDayLong(point.day);
  if (!point.covered) return `${day} : non couvert (mesure non démarrée)`;
  const visits = point.visits ?? 0;
  const actions = point.action_visits ?? 0;
  return `${day} : ${numberFmt.format(visits)} visite${visits > 1 ? "s" : ""}, ${numberFmt.format(
    actions
  )} avec action`;
}

/** Suites de jours couverts consécutifs : une ligne ne relie jamais un jour non couvert. */
function coveredRuns(points) {
  const runs = [];
  let run = [];
  points.forEach((point, index) => {
    if (point.covered) {
      run.push(index);
    } else if (run.length) {
      runs.push(run);
      run = [];
    }
  });
  if (run.length) runs.push(run);
  return runs;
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

function MiniRow({ label, value, hint }) {
  return (
    <li className="flex items-baseline justify-between gap-3 border-b border-line py-2 last:border-b-0">
      <span className="min-w-0 truncate text-sm text-ink" title={label}>
        {label}
      </span>
      <span className="flex-none text-right">
        <span className="text-sm font-bold text-ink">{value}</span>
        {hint ? <span className="ml-2 text-xs text-muted">{hint}</span> : null}
      </span>
    </li>
  );
}

/**
 * Barre horizontale d'un graphique. **Décorative** (`aria-hidden`) : la valeur
 * chiffrée est toujours rendue en texte à côté, jamais portée par la couleur ni
 * par la longueur seule. `width` est un pourcentage déjà borné.
 */
function Bar({ width, tone = "bg-forest" }) {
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

/**
 * Courbe journalière de la carte Audience : deux séries (« Visites » et
 * « Visites avec action »), un point par jour. Les jours **non couverts** (avant
 * la première mesure) interrompent le tracé — une ligne ne relie jamais un jour
 * mesuré à une zone non mesurée. La valeur exacte de chaque point reste lisible
 * au clavier et au lecteur d'écran via une liste équivalente `sr-only`.
 */
function SeriesChart({ series }) {
  const points = series?.points ?? [];
  if (!points.length) return null;

  const covered = points.filter((point) => point.covered);
  if (!covered.length) {
    return (
      <p className="mt-4 rounded-input border border-line bg-cream px-3 py-4 text-xs text-muted">
        Aucune journée couverte sur cette période : la mesure n'a pas encore
        démarré.
      </p>
    );
  }

  const width = 480;
  const height = 168;
  const padLeft = 26;
  const padRight = 16;
  const padTop = 14;
  const padBottom = 26;
  const innerW = width - padLeft - padRight;
  const innerH = height - padTop - padBottom;
  const maxValue = Math.max(
    1,
    ...covered.flatMap((point) => [point.visits ?? 0, point.action_visits ?? 0])
  );
  const stepX = points.length > 1 ? innerW / (points.length - 1) : 0;
  const xAt = (index) => padLeft + index * stepX;
  const yAt = (value) => padTop + innerH - (value / maxValue) * innerH;
  const runs = coveredRuns(points);
  const labelIndices = selectLabelIndices(points.length);
  const firstCovered = points.findIndex((point) => point.covered);
  // Bande des jours non couverts en tête de période (avant la première mesure).
  const uncoveredEdge = firstCovered > 0 ? xAt(firstCovered) - stepX / 2 : 0;

  return (
    <figure className="mt-4 flex flex-col">
      <figcaption className="sr-only">
        Courbe journalière des visites et des visites avec action, un point par
        jour. Les jours non couverts sont détaillés dans la liste ci-dessous.
      </figcaption>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] font-bold text-muted">
        {SERIES.map((item) => (
          <span key={item.key} className="inline-flex items-center gap-1.5">
            <svg width="20" height="8" aria-hidden="true">
              <line
                x1="0"
                y1="4"
                x2="20"
                y2="4"
                stroke={item.stroke}
                strokeWidth="2"
                strokeDasharray={item.dash}
                strokeLinecap="round"
              />
            </svg>
            {item.label}
          </span>
        ))}
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="mt-2 w-full"
        role="img"
        aria-label="Courbe journalière des visites et des visites avec action"
      >
        {firstCovered > 0 ? (
          <rect
            x="0"
            y={padTop}
            width={uncoveredEdge}
            height={innerH}
            fill="#f6faf7"
          />
        ) : null}
        <line
          x1={padLeft}
          y1={yAt(0)}
          x2={width - padRight}
          y2={yAt(0)}
          stroke="#eaeae5"
          strokeWidth="1"
        />
        {firstCovered > 0 ? (
          <line
            x1={uncoveredEdge}
            y1={padTop}
            x2={uncoveredEdge}
            y2={padTop + innerH}
            stroke="#eaeae5"
            strokeWidth="1"
            strokeDasharray="4 3"
          />
        ) : null}

        {SERIES.map((item) => (
          <g key={item.key}>
            {runs.map((run) => (
              <polyline
                key={`${item.key}-${run[0]}`}
                fill="none"
                stroke={item.stroke}
                strokeWidth="2"
                strokeDasharray={item.dash}
                strokeLinejoin="round"
                strokeLinecap="round"
                points={run
                  .map((index) => `${xAt(index)},${yAt(points[index][item.key] ?? 0)}`)
                  .join(" ")}
              />
            ))}
          </g>
        ))}

        {points.map((point, index) =>
          point.covered
            ? SERIES.map((item) => {
                const value = point[item.key] ?? 0;
                return (
                  <circle
                    key={`${item.key}-${point.day}`}
                    cx={xAt(index)}
                    cy={yAt(value)}
                    r="3.4"
                    fill={item.key === "action_visits" ? "#ffffff" : item.stroke}
                    stroke={item.stroke}
                    strokeWidth="2"
                  >
                    <title>
                      {`${formatSeriesDayLong(point.day)} — ${item.label} : ${numberFmt.format(
                        value
                      )}`}
                    </title>
                  </circle>
                );
              })
            : null
        )}

        {labelIndices.map((index) => (
          <text
            key={points[index].day}
            x={xAt(index)}
            y={height - 6}
            textAnchor={
              index === 0 ? "start" : index === points.length - 1 ? "end" : "middle"
            }
            fontSize="11"
            fill="#656e65"
          >
            {formatSeriesDay(points[index].day)}
          </text>
        ))}
      </svg>

      {/* Valeur exacte de chaque point, sans dépendre de la couleur ni du survol. */}
      <ul className="sr-only">
        {points.map((point) => (
          <li key={point.day}>{seriesPointLabel(point)}</li>
        ))}
      </ul>
    </figure>
  );
}

// ---------------------------------------------------------------------------
// Cartes
// ---------------------------------------------------------------------------
function VisitsCard({ card, period, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (period.coverage === "none") return <NotConnected />;

  return (
    <div className="flex flex-1 flex-col">
      <p className="text-3xl font-extrabold tracking-[-0.03em] text-ink">
        {numberFmt.format(card.sessions ?? 0)}
      </p>
      <p className="text-xs text-muted">visites mesurées</p>
      {typeof card.delta === "number" ? (
        <p className="mt-1 text-xs font-bold text-muted">
          {card.delta >= 0 ? "+" : ""}
          {numberFmt.format(card.delta)} vs période précédente (
          {numberFmt.format(card.previous_sessions)})
        </p>
      ) : (
        <p className="mt-1 text-xs text-muted">
          Comparaison indisponible : période précédente non couverte.
        </p>
      )}

      {/* Courbe journalière : deux séries, un point par jour. Un échec de la
          série laisse la carte IA indépendante (isolée côté serveur). */}
      <SeriesChart series={card.series} />
      {card.series?.totals ? (
        <p className="mt-2 text-[11px] text-muted">
          Totaux de la période : {numberFmt.format(card.series.totals.visits)} visites,{" "}
          {numberFmt.format(card.series.totals.action_visits)} avec action.
        </p>
      ) : null}

      <p className="pierre-eyebrow mt-4 text-muted">Pages après l'accueil</p>
      {card.top_pages.length ? (
        <ul className="mt-2">
          {card.top_pages.map((page) => (
            <MiniRow
              key={page.path}
              label={page.path}
              value={numberFmt.format(page.sessions)}
              hint="visites"
            />
          ))}
        </ul>
      ) : (
        <p className="mt-2 text-xs text-muted">Aucune page consultée après l'accueil.</p>
      )}
    </div>
  );
}

function ActionsCard({ card, period, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (period.coverage === "none") return <NotConnected />;

  const maxLine = Math.max(1, ...card.lines.map((line) => line.sessions));

  return (
    <div className="flex flex-1 flex-col">
      <p className="text-3xl font-extrabold tracking-[-0.03em] text-ink">
        {numberFmt.format(card.action_sessions ?? 0)}
      </p>
      <p className="text-xs text-muted">
        visites avec action — {percent(card.share)} des visites
      </p>

      <ul className="mt-4 flex flex-col gap-3">
        {card.lines.map((line) => (
          <li key={line.action} className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 truncate text-sm font-bold text-ink" title={line.label}>
                {line.label}
              </span>
              <span className="flex-none text-sm font-bold text-ink">
                {numberFmt.format(line.sessions)}
                <span className="ml-1 text-xs font-normal text-muted">
                  visite{line.sessions > 1 ? "s" : ""}
                </span>
              </span>
            </div>
            <Bar width={barWidth(line.sessions, maxLine)} />
            {/* Libellé honnête : décrit *exactement* le signal observé. */}
            <p className="text-xs text-muted">{line.measure}</p>
          </li>
        ))}
      </ul>

      <p className="mt-3 text-[11px] leading-relaxed text-muted">{card.overlap_note}</p>
    </div>
  );
}

function SourcesCard({ card, period, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (period.coverage === "none") return <NotConnected />;
  if (!card.total_sessions) {
    return <EmptyMeasure message="Aucune provenance mesurée sur cette période." />;
  }

  // Canaux non vides uniquement, déjà triés par volume côté serveur.
  const channels = card.channels.filter((row) => row.sessions > 0);
  const onlyDirect = channels.length === 1 && channels[0].channel === "direct";

  // Cas d'une provenance unique et indéterminée : une seule ligne lisible vaut
  // mieux qu'une barre à 100 % qui n'apprend rien.
  if (onlyDirect) {
    const row = channels[0];
    return (
      <div className="flex flex-1 flex-col">
        <p className="text-sm font-bold text-ink">
          {numberFmt.format(row.sessions)} visites · {percent(row.share)} —{" "}
          {row.label}
        </p>
        {row.action_sessions > 0 ? (
          <p className="mt-1 text-xs text-muted">
            {numberFmt.format(row.action_sessions)} avec action
            {row.paid_sessions > 0
              ? ` · dont ${numberFmt.format(row.paid_sessions)} payantes`
              : ""}
          </p>
        ) : null}
        <p className="mt-3 text-[11px] text-muted">
          Une seule source par visite. Total : {numberFmt.format(card.total_sessions)}{" "}
          visites.
        </p>
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col">
      <ul className="flex flex-col gap-3">
        {channels.map((row) => (
          <li key={row.channel} className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 truncate text-sm font-bold text-ink" title={row.label}>
                {row.label}
              </span>
              <span className="flex-none text-sm font-bold text-ink">
                {numberFmt.format(row.sessions)}
                <span className="ml-2 text-xs font-normal text-muted">
                  {percent(row.share)}
                </span>
              </span>
            </div>
            <Bar width={Math.max(3, barWidth(row.sessions, card.total_sessions))} />
            {row.action_sessions > 0 ? (
              <span className="text-xs text-muted">
                {numberFmt.format(row.action_sessions)} avec action
                {row.paid_sessions > 0
                  ? ` · dont ${numberFmt.format(row.paid_sessions)} payantes`
                  : ""}
              </span>
            ) : null}
          </li>
        ))}
      </ul>
      <p className="mt-3 text-[11px] text-muted">
        Une seule source par visite. Total : {numberFmt.format(card.total_sessions)} visites.
      </p>
    </div>
  );
}

function AiCard({ card, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (!card.services.length) {
    return <EmptyMeasure message="Aucun service IA observé sur cette période." />;
  }

  const maxRequests = Math.max(1, ...card.services.map((service) => service.requests));

  return (
    <div className="flex flex-1 flex-col">
      <p className="pierre-eyebrow text-muted">Services observés</p>
      {/* Barres triées par nombre de requêtes ; nom, valeur et catégorie de l'API. */}
      <ul className="mt-2 flex flex-col gap-3">
        {card.services.map((service) => (
          <li key={service.name} className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 truncate text-sm font-bold text-ink" title={service.name}>
                {service.name}
              </span>
              <span className="flex-none text-sm font-bold text-ink">
                {numberFmt.format(service.requests)}
                <span className="ml-1 text-xs font-normal text-muted">requêtes</span>
              </span>
            </div>
            <Bar width={barWidth(service.requests, maxRequests)} />
            <span className="text-xs text-muted">{service.category_label}</span>
          </li>
        ))}
      </ul>

      <p className="pierre-eyebrow mt-4 text-muted">Contenus demandés (réponse réussie)</p>
      {card.top_content.length ? (
        <ul className="mt-2">
          {card.top_content.map((item) => (
            <MiniRow
              key={item.path}
              label={item.path}
              value={numberFmt.format(item.ok)}
              hint={`/ ${numberFmt.format(item.requests)} req.`}
            />
          ))}
        </ul>
      ) : (
        <p className="mt-2 text-xs text-muted">Aucun contenu servi avec succès.</p>
      )}
    </div>
  );
}

const RENDERERS = {
  visits: VisitsCard,
  actions: ActionsCard,
  sources: SourcesCard,
  ai: AiCard,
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

  // Identifiant de requête : seule la **dernière** sélection peut écrire l'état.
  const requestId = useRef(0);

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

  const load = useCallback(() => {
    if (needsHotelPicker && !domain) return;
    const id = (requestId.current += 1);
    const controller = new AbortController();
    setState({ status: "loading" });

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
        setState({ status: "error", error });
      });

    return () => controller.abort();
  }, [period, domain, needsHotelPicker]);

  useEffect(() => load(), [load]);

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
    const { start, end, timezone } = summary.period;
    // La borne de fin est **exclusive** (aujourd'hui à minuit) : on affiche le
    // dernier jour complet (la veille), en retranchant un **jour calendaire**
    // dans le fuseau de la période — jamais 24 h, faux au changement d'heure.
    return `du ${formatDay(start, timezone)} au ${previousDayLabel(end, timezone)}`;
  }, [summary]);

  return (
    <div className="flex h-full flex-col overflow-hidden bg-cream">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-3 border-b border-line bg-white px-6 py-4">
        <div className="min-w-0">
          <h1 className="truncate text-lg font-extrabold tracking-[-0.03em] text-ink">
            {summary?.scope.hotel || user?.org_name || "Tableau de bord"}
          </h1>
          <p className="text-xs text-muted">Activité du site et services IA.</p>
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-3">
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

      <div className="scroll-thin flex-1 overflow-y-auto p-6">
        <div className="mx-auto flex max-w-6xl flex-col gap-4">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
            <span className="font-bold text-ink">{summary?.period.label || ""}</span>
            {range ? <span>{range}</span> : null}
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
                const Card = RENDERERS[id];
                return (
                  <CardShell key={id} title={title}>
                    {state.status === "loading" ? (
                      <CardSkeleton />
                    ) : (
                      <Card card={data.cards[id]} period={data.period} onRetry={load} />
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
      className="flex items-center gap-1 rounded-full border border-line bg-cream p-1"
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
