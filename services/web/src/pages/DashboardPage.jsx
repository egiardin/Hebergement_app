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

// ---------------------------------------------------------------------------
// Série journalière (courbe de la carte Audience)
// ---------------------------------------------------------------------------
/**
 * Les deux séries tracées. Elles se distinguent par le **tracé** (plein vs
 * tireté) et le **marqueur** (vert vs foncé à liseré blanc), pas par la seule
 * couleur : la lecture tient sans percevoir les couleurs.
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

/**
 * Nom lisible d'un point, quelle que soit la granularité : la date du jour sur
 * les périodes complètes, l'heure sur la journée en cours (« en direct »).
 */
export function seriesPointName(point) {
  if (point.hour) return `Aujourd'hui à ${point.hour}`;
  return formatSeriesDayLong(point.day);
}

/** Libellé accessible d'un point : la valeur exacte, jamais la seule couleur. */
export function seriesPointLabel(point) {
  const name = seriesPointName(point);
  if (!point.covered) return `${name} : non couvert (mesure non démarrée)`;
  const visits = point.visits ?? 0;
  const actions = point.action_visits ?? 0;
  return `${name} : ${numberFmt.format(visits)} visite${visits > 1 ? "s" : ""}, ${numberFmt.format(
    actions
  )} avec action`;
}

/** Libellé court sous l'axe des abscisses : « JJ/MM » (jour) ou « HH:00 » (heure). */
function formatPointTick(point) {
  if (point.hour) return point.hour;
  return formatSeriesDay(point.day);
}

/**
 * Pas « rond » d'un axe en **nombres entiers** : on vise ~`target` graduations,
 * avec un pas toujours entier (1, 2, 5 × puissance de dix) pour que chaque
 * graduation soit un nombre de visites lisible, jamais une décimale.
 */
function niceStep(maxValue, target = 4) {
  const raw = Math.max(1, maxValue) / target;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const normalized = raw / magnitude; // entre 1 et 10
  const mult = normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 5 ? 5 : 10;
  return Math.max(1, Math.round(mult * magnitude));
}

/**
 * Graduations entières de l'axe vertical, **à partir de zéro**, jusqu'à couvrir
 * le maximum observé. `axisTicks(5) = [0, 2, 4, 6]`, `axisTicks(3) = [0, 1, 2, 3]`.
 */
export function axisTicks(maxValue) {
  const step = niceStep(maxValue);
  const top = Math.max(step, Math.ceil(Math.max(1, maxValue) / step) * step);
  const ticks = [];
  for (let value = 0; value <= top; value += step) ticks.push(value);
  return ticks;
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
 * Courbe de la carte Audience : deux séries (« Visites » et « Visites avec
 * action »), un point par jour (ou par heure en mode direct). L'axe vertical est
 * **gradué en nombres entiers depuis zéro**, avec une grille horizontale et
 * l'unité « Visites ». Les points **non couverts** (avant la première mesure)
 * restent vides et interrompent le tracé ; un point mesuré sans visite affiche 0.
 * Un survol, un clic, un toucher ou le focus clavier ouvre une **infobulle
 * unique** portant la date et les deux valeurs exactes.
 */
function SeriesChart({ series }) {
  const points = series?.points ?? [];
  const [active, setActive] = useState(null);
  // Sur mobile, après un toucher, Chromium **synthétise** une séquence souris
  // (mouseenter, mousedown, focus, mouseup, click, puis mouseleave). Sans
  // garde-fou, cette sortie de survol fermerait l'infobulle : la sélection
  // tactile serait perdue. On retient donc que la sélection vient d'un toucher.
  const touchSelected = useRef(false);
  // Appui en cours (souris, ou appui synthétisé après un toucher) : sert à
  // reconnaître le **focus** qui en découle, pour ne pas confondre le focus
  // donné par un toucher avec un focus clavier.
  const pressedByPointer = useRef(false);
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

  const hourly = points.some((point) => point.hour);
  const width = 480;
  const height = 180;
  const padLeft = 38;
  const padRight = 16;
  const padTop = 22;
  const padBottom = 26;
  const innerW = width - padLeft - padRight;
  const innerH = height - padTop - padBottom;

  const maxValue = Math.max(
    1,
    ...covered.flatMap((point) => [point.visits ?? 0, point.action_visits ?? 0])
  );
  const ticks = axisTicks(maxValue);
  const axisMax = ticks[ticks.length - 1];
  const stepX = points.length > 1 ? innerW / (points.length - 1) : 0;
  const xAt = (index) =>
    points.length > 1 ? padLeft + index * stepX : padLeft + innerW / 2;
  const yAt = (value) => padTop + innerH - (value / axisMax) * innerH;

  const runs = coveredRuns(points);
  const labelIndices = selectLabelIndices(points.length, hourly ? 6 : 8);
  const firstCovered = points.findIndex((point) => point.covered);
  const uncoveredEdge =
    firstCovered > 0 ? Math.max(0, xAt(firstCovered) - stepX / 2) : 0;
  const colWidth = points.length > 1 ? stepX : innerW;
  const activePoint = active != null ? points[active] : null;
  const activeX = active != null ? xAt(active) : 0;

  return (
    <figure className="mt-4 flex flex-col">
      <figcaption className="sr-only">
        {hourly
          ? "Courbe horaire des visites et des visites avec action pour la journée en cours. Les heures non couvertes sont détaillées dans la liste ci-dessous."
          : "Courbe journalière des visites et des visites avec action, un point par jour. Les jours non couverts sont détaillés dans la liste ci-dessous."}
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
        {firstCovered > 0 ? (
          <span className="inline-flex items-center gap-1.5">
            <span
              className="inline-block h-2.5 w-3 rounded-[2px] bg-cream ring-1 ring-line"
              aria-hidden="true"
            />
            Avant la mesure
          </span>
        ) : null}
      </div>

      <div className="relative mt-2">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="w-full"
          role="img"
          aria-label={
            hourly
              ? "Courbe horaire des visites et des visites avec action"
              : "Courbe journalière des visites et des visites avec action"
          }
        >
          {/* Zone « avant le début de la mesure » : aucun point n'y est tracé. */}
          {firstCovered > 0 ? (
            <rect
              x="0"
              y={padTop}
              width={uncoveredEdge}
              height={innerH}
              fill="#f6faf7"
            />
          ) : null}

          {/* Unité de l'axe vertical. */}
          <text x="0" y="12" fontSize="10" fontWeight="bold" fill="#656e65">
            Visites
          </text>

          {/* Grille horizontale + graduations entières, à partir de zéro. */}
          {ticks.map((tick) => (
            <g key={tick}>
              <line
                x1={padLeft}
                y1={yAt(tick)}
                x2={width - padRight}
                y2={yAt(tick)}
                stroke={tick === 0 ? "#dcdcd4" : "#eaeae5"}
                strokeWidth="1"
              />
              <text
                x={padLeft - 6}
                y={yAt(tick) + 3.5}
                textAnchor="end"
                fontSize="10"
                fill="#656e65"
              >
                {tick}
              </text>
            </g>
          ))}

          {firstCovered > 0 ? (
            <line
              x1={uncoveredEdge}
              y1={padTop}
              x2={uncoveredEdge}
              y2={padTop + innerH}
              stroke="#dcdcd4"
              strokeWidth="1"
              strokeDasharray="4 3"
            />
          ) : null}

          {/* Repère vertical du point survolé / sélectionné. */}
          {activePoint ? (
            <line
              x1={activeX}
              y1={padTop}
              x2={activeX}
              y2={padTop + innerH}
              stroke="#c9d3c6"
              strokeWidth="1"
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

          {/* Marqueurs : de **simples points** de rayon 3 pour les deux séries.
              « Visites » en vert, « Visites avec action » en foncé avec un fin
              liseré blanc : quand deux valeurs coïncident, le point foncé reste
              lisible par-dessus le vert sans décaler la valeur. */}
          {points.map((point, index) =>
            point.covered
              ? SERIES.map((item) => {
                  const value = point[item.key] ?? 0;
                  const isAction = item.key === "action_visits";
                  return (
                    <circle
                      key={`${item.key}-${index}`}
                      cx={xAt(index)}
                      cy={yAt(value)}
                      r={3}
                      fill={item.stroke}
                      stroke={isAction ? "#ffffff" : "none"}
                      strokeWidth={isAction ? 1.8 : undefined}
                    >
                      <title>
                        {`${seriesPointName(point)} — ${item.label} : ${numberFmt.format(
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
              key={index}
              x={xAt(index)}
              y={height - 6}
              textAnchor={
                index === 0 ? "start" : index === points.length - 1 ? "end" : "middle"
              }
              fontSize="11"
              fill="#656e65"
            >
              {formatPointTick(points[index])}
            </text>
          ))}
        </svg>

        {/* Zones interactives : survol, clic, toucher et focus clavier. Rendues
            en **boutons HTML** au-dessus du SVG (hors du `role="img"`) pour
            rester accessibles et atteignables au clavier. */}
        {points.map((point, index) => {
          const center = xAt(index);
          const left = Math.max(padLeft, center - colWidth / 2);
          const widthPct = (Math.min(innerW, colWidth || innerW) / width) * 100;
          return (
            <button
              type="button"
              key={`hit-${index}`}
              aria-label={seriesPointLabel(point)}
              className="absolute top-0 z-[1] cursor-pointer border-0 bg-transparent p-0"
              style={{ left: `${(left / width) * 100}%`, width: `${widthPct}%`, height: "100%" }}
              onMouseEnter={() => {
                // Un `mouseenter` synthétisé après un toucher ne doit ni rouvrir
                // ni déplacer la sélection tactile.
                if (!touchSelected.current) setActive(index);
              }}
              onMouseLeave={() => {
                // Sortie de survol synthétisée par Chromium après un toucher :
                // on l'ignore pour laisser l'infobulle tactile affichée.
                if (!touchSelected.current) setActive((cur) => (cur === index ? null : cur));
              }}
              onFocus={() => {
                // Chromium donne le focus au bouton lors d'un **toucher** (l'appui
                // synthétisé qui suit le toucher donne le focus) : ce focus ne
                // doit pas lever la garde tactile, sinon le `mouseleave` suivant
                // refermerait l'infobulle. Un focus **clavier** (Tab) n'est pas
                // précédé d'un appui : il reprend la main sur la sélection.
                if (!pressedByPointer.current) touchSelected.current = false;
                pressedByPointer.current = false;
                setActive(index);
              }}
              onBlur={() => setActive((cur) => (cur === index ? null : cur))}
              onClick={() => setActive(index)}
              onMouseDown={() => {
                pressedByPointer.current = true;
              }}
              onTouchStart={() => {
                touchSelected.current = true;
                setActive(index);
              }}
            />
          );
        })}

        {/* Infobulle unique : la date (ou l'heure) et **les deux** valeurs exactes. */}
        {activePoint ? (
          <div
            role="tooltip"
            className="pointer-events-none absolute z-10 -translate-x-1/2 rounded-lg border border-line bg-white px-2.5 py-1.5 text-[11px] shadow-card"
            style={{
              top: `${(padTop / height) * 100}%`,
              left: `${Math.min(86, Math.max(14, (activeX / width) * 100))}%`,
            }}
          >
            <p className="font-bold text-ink">{seriesPointName(activePoint)}</p>
            {activePoint.covered ? (
              <>
                <p className="text-muted">
                  Visites :{" "}
                  <span className="font-bold text-ink">
                    {numberFmt.format(activePoint.visits ?? 0)}
                  </span>
                </p>
                <p className="text-muted">
                  Visites avec action :{" "}
                  <span className="font-bold text-ink">
                    {numberFmt.format(activePoint.action_visits ?? 0)}
                  </span>
                </p>
              </>
            ) : (
              <p className="text-muted">Non mesuré (avant le début de la mesure)</p>
            )}
          </div>
        ) : null}

        {/* Identification de la zone non mesurée, dans le graphique. */}
        {firstCovered > 0 ? (
          <span
            className="pointer-events-none absolute left-0 -translate-y-1/2 truncate pr-1 text-[10px] font-bold text-muted"
            style={{
              top: `${((padTop + innerH / 2) / height) * 100}%`,
              maxWidth: `${(uncoveredEdge / width) * 100}%`,
            }}
            title="Avant le début de la mesure"
          >
            Avant le début de la mesure
          </span>
        ) : null}
      </div>

      {/* Valeur exacte de chaque point, sans dépendre de la couleur ni du survol. */}
      <ul className="sr-only">
        {points.map((point, index) => (
          <li key={index}>{seriesPointLabel(point)}</li>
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

      {/* Totaux de la période, regroupés **au-dessus** de la courbe (jamais
          répétés sous la courbe). */}
      {card.series?.totals ? (
        <p className="mt-3 text-[11px] font-bold text-muted">
          Totaux de la période : {numberFmt.format(card.series.totals.visits)} visites,{" "}
          {numberFmt.format(card.series.totals.action_visits)} avec action.
        </p>
      ) : null}

      {/* Courbe : deux séries, un point par jour (ou par heure en direct). Un
          échec de la série laisse les autres cartes indépendantes. */}
      <SeriesChart series={card.series} />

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

  // Échelle **commune** : chaque ligne est rapportée aux visites **mesurées** de
  // la période (0 à 100 %). Le total dédupliqué (`action_sessions`) n'est pas la
  // somme des lignes : une même visite peut cumuler plusieurs actions.
  const total = card.sessions ?? 0;

  return (
    <div className="flex flex-1 flex-col">
      <p className="text-3xl font-extrabold tracking-[-0.03em] text-ink">
        {numberFmt.format(card.action_sessions ?? 0)}
      </p>
      <p className="text-xs text-muted">
        visites avec action — {percent(card.share)} des visites
      </p>
      <p className="mt-1 text-[11px] text-muted">
        Échelle : 0 à 100 % des {numberFmt.format(total)} visites mesurées sur la
        période.
      </p>

      <ul className="mt-4 flex flex-col gap-3">
        {card.lines.map((line) => {
          const share = total ? line.sessions / total : 0;
          const label = `${line.label} · ${numberFmt.format(line.sessions)} sur ${numberFmt.format(
            total
          )} (${percent(share)})`;
          return (
            <li key={line.action} className="flex flex-col gap-1">
              <span className="text-sm font-bold text-ink">{label}</span>
              <Bar width={Math.max(line.sessions ? 3 : 0, Math.round(share * 100))} />
              {/* Libellé honnête : décrit *exactement* le signal observé. */}
              <p className="text-xs text-muted">{line.measure}</p>
            </li>
          );
        })}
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
        {channels.map((row) =>
          row.channel === "ai" ? (
            // Ligne IA : une visite issue d'une IA compte une fois, puis une fois
            // par type d'action (Réserver / Appeler), détail fourni par l'API.
            <li key={row.channel} className="flex flex-col gap-1">
              <div className="flex items-baseline justify-between gap-3">
                <span className="min-w-0 text-sm font-bold text-ink">
                  {numberFmt.format(row.sessions)}{" "}
                  {row.sessions === 1 ? "visite issue" : "visites issues"} d'une IA ·{" "}
                  {numberFmt.format(row.action_sessions)} avec action
                </span>
                <span className="flex-none text-xs font-normal text-muted">
                  {percent(row.share)}
                </span>
              </div>
              <Bar width={Math.max(3, barWidth(row.sessions, card.total_sessions))} />
              <span className="text-xs text-muted">
                Réserver {numberFmt.format(row.actions_by_type?.book ?? 0)} · Appeler{" "}
                {numberFmt.format(row.actions_by_type?.call ?? 0)}
              </span>
            </li>
          ) : (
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
          )
        )}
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
      {/* Échelle en **nombre de requêtes** (barres proportionnelles au service le
          plus demandé) ; nom, valeur exacte et catégorie fournis par l'API. */}
      <p className="mt-1 text-[11px] text-muted">
        Échelle : 0 à {numberFmt.format(maxRequests)} requêtes sur la période.
      </p>
      <ul className="mt-3 flex flex-col gap-3">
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

  // Mode « Aujourd'hui · en direct » : rafraîchit les compteurs et la courbe
  // toutes les 10 s **tant que l'onglet est visible**. Un rafraîchissement est
  // déclenché au retour de visibilité ; en arrière-plan, la page reste calme.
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
