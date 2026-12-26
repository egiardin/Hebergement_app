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

// ---------------------------------------------------------------------------
// Cartes
// ---------------------------------------------------------------------------
function VisitsCard({ card, period, onRetry }) {
  if (card.status !== "ok") return <CardUnavailable onRetry={onRetry} />;
  if (period.coverage === "none") return <NotConnected />;
  if (!card.sessions) {
    return <EmptyMeasure message="Aucune visite mesurée sur cette période." />;
  }

  return (
    <div className="flex flex-1 flex-col">
      <p className="text-3xl font-extrabold tracking-[-0.03em] text-ink">
        {numberFmt.format(card.sessions)}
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
  if (!card.sessions) {
    return <EmptyMeasure message="Aucune visite mesurée sur cette période." />;
  }

  return (
    <div className="flex flex-1 flex-col">
      <p className="text-3xl font-extrabold tracking-[-0.03em] text-ink">
        {numberFmt.format(card.action_sessions)}
      </p>
      <p className="text-xs text-muted">
        visites avec action — {percent(card.share)} des visites
      </p>

      <ul className="mt-4">
        {card.lines.map((line) => (
          <li key={line.action} className="border-b border-line py-2 last:border-b-0">
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-sm font-bold text-ink">{line.label}</span>
              <span className="text-sm font-bold text-ink">
                {numberFmt.format(line.sessions)}
              </span>
            </div>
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

  return (
    <div className="flex flex-1 flex-col">
      <ul className="flex flex-col gap-2">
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
            <div className="flex items-center gap-2">
              <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-soft">
                <div
                  className="h-full rounded-full bg-forest"
                  style={{ width: `${Math.max(3, Math.round(row.share * 100))}%` }}
                />
              </div>
              <span className="flex-none text-xs text-muted">
                {numberFmt.format(row.action_sessions)} avec action
                {row.paid_sessions > 0 ? ` · dont ${numberFmt.format(row.paid_sessions)} payantes` : ""}
              </span>
            </div>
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

  return (
    <div className="flex flex-1 flex-col">
      <p className="pierre-eyebrow text-muted">Services observés</p>
      <ul className="mt-2">
        {card.services.map((service) => (
          <MiniRow
            key={service.name}
            label={service.name}
            value={numberFmt.format(service.requests)}
            hint={`req. · ${service.category_label}`}
          />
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
