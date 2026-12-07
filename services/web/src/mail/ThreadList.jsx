import Icon from "../components/Icon.jsx";
import Avatar from "../components/Avatar.jsx";
import { displayName, listDate, pluralize } from "../lib/format.js";
import { useMail } from "./MailProvider.jsx";

function StarMark({ starred }) {
  return (
    <span
      className="mt-0.5 flex h-7 w-7 flex-none items-center justify-center"
      title={starred ? "Marqué d’une étoile" : ""}
    >
      <Icon.Star size={16} filled={starred} className={starred ? "" : "text-line"} />
    </span>
  );
}

function ThreadRow({ item, active, onOpen }) {
  return (
    <li>
      <div
        role="button"
        tabIndex={0}
        onClick={() => onOpen(item.thread_id)}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onOpen(item.thread_id);
          }
        }}
        className={`flex cursor-pointer items-start gap-3 border-b border-line px-4 py-3 transition ${
          active ? "bg-soft" : "bg-white hover:bg-cream"
        }`}
      >
        <Avatar person={item.from} color="#568b47" size="md" className="mt-0.5" />

        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-2">
            <span
              className={`truncate text-sm ${
                item.is_unread ? "font-extrabold text-ink" : "font-bold text-ink"
              }`}
            >
              {displayName(item.from)}
            </span>
            {item.message_count > 1 ? (
              <span className="flex-none rounded-full bg-soft px-2 py-0.5 text-[10px] font-bold text-forest-dark">
                {item.message_count}
              </span>
            ) : null}
            <span className="ml-auto flex-none text-[11px] text-muted">{listDate(item.date)}</span>
          </div>

          <div className="mt-0.5 flex items-center gap-2">
            {item.is_unread ? (
              <span className="h-2 w-2 flex-none rounded-full bg-forest" aria-label="Non lu" />
            ) : null}
            <span
              className={`truncate text-[13px] ${
                item.is_unread ? "font-bold text-ink" : "text-ink"
              }`}
            >
              {item.subject || "(sans objet)"}
            </span>
            {item.has_attachments ? <Icon.Attach size={14} className="flex-none text-muted" /> : null}
          </div>

          <p className="mt-0.5 truncate text-xs text-muted">{item.snippet}</p>

          {item.labels?.length ? (
            <div className="mt-1.5 flex flex-wrap gap-1">
              {item.labels.map((label) => (
                <span
                  key={label}
                  className="rounded-full border border-line bg-cream px-2 py-0.5 text-[10px] font-bold text-muted"
                >
                  {label}
                </span>
              ))}
            </div>
          ) : null}
        </div>

        <StarMark starred={item.is_starred} />
      </div>
    </li>
  );
}

/** Liste des conversations de la portée courante + pagination et recherche. */
export default function ThreadList() {
  const {
    threads,
    loadingThreads,
    page,
    query,
    setQuery,
    loadThreads,
    activeThread,
    openThread,
    refresh,
  } = useMail();

  const totalPages = Math.max(1, Math.ceil(threads.total / 30));

  return (
    <section className="flex min-w-0 flex-1 flex-col border-r border-line bg-white">
      <header className="flex items-center gap-3 border-b border-border-nav px-4 py-3">
        <div className="flex min-w-0 flex-1 items-center gap-2 rounded-full border border-border-nav bg-surface-warm px-3 py-2">
          <Icon.Search size={17} className="flex-none text-muted" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Rechercher dans les messages"
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted"
          />
          {query ? (
            <button
              type="button"
              aria-label="Effacer la recherche"
              onClick={() => setQuery("")}
              className="flex-none text-muted hover:text-ink"
            >
              <Icon.Close size={16} />
            </button>
          ) : null}
        </div>
        <button
          type="button"
          onClick={() => refresh()}
          aria-label="Rafraîchir"
          className="flex h-9 w-9 flex-none items-center justify-center rounded-full border border-border-nav text-muted transition hover:border-forest hover:text-forest"
        >
          <Icon.Refresh size={17} />
        </button>
      </header>

      <div className="flex items-center justify-between border-b border-line px-4 py-2">
        <span className="text-xs text-muted">
          {loadingThreads
            ? "Chargement…"
            : `${pluralize(threads.total, "conversation")}`}
        </span>
        <div className="flex items-center gap-1 text-xs">
          <button
            type="button"
            disabled={page <= 1}
            onClick={() => loadThreads(page - 1)}
            className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-cream disabled:opacity-40"
            aria-label="Page précédente"
          >
            <Icon.Back size={15} />
          </button>
          <span className="text-muted">
            {page} / {totalPages}
          </span>
          <button
            type="button"
            disabled={page >= totalPages}
            onClick={() => loadThreads(page + 1)}
            className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-cream disabled:opacity-40"
            aria-label="Page suivante"
          >
            <Icon.Back size={15} className="rotate-180" />
          </button>
        </div>
      </div>

      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {threads.items.length ? (
          <ul>
            {threads.items.map((item) => (
              <ThreadRow
                key={item.thread_id}
                item={item}
                active={activeThread?.thread_id === item.thread_id}
                onOpen={openThread}
              />
            ))}
          </ul>
        ) : (
          <p className="px-5 py-10 text-center text-sm text-muted">
            {loadingThreads ? "Chargement…" : "Aucune conversation ici."}
          </p>
        )}
      </div>
    </section>
  );
}
