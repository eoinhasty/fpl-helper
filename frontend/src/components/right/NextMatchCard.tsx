// right/NextMatchCard.tsx

import * as React from "react";
import DataCard from "../ui/DataCard";
import { useFetch } from "../../hooks/useFetch";
import type { Player } from "../../lib/types";

type Fx = {
  home: string;
  away: string;
  home_badge: string | null;
  away_badge: string | null;
  home_difficulty: number | null;
  away_difficulty: number | null;
  kickoff: string | null;
  home_score: number | null;
  away_score: number | null;
  started: boolean;
  finished: boolean;
};
type Payload = { gw: number; fixtures: Fx[] };

/** Rows shown before "Show all" — about one evening's worth */
const COLLAPSED_ROWS = 4;

function dayLabel(kickoff: string | null): string {
  if (!kickoff) return "Date TBC";
  return new Date(kickoff).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

function timeLabel(kickoff: string | null): string {
  if (!kickoff) return "TBC";
  return new Date(kickoff).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

/** Kickoff time before a match, score (with FT/Live under it) once it's started */
function Middle({ f }: { f: Fx }) {
  if (!f.started || f.home_score == null || f.away_score == null) {
    return <span className="text-center text-xs text-muted-foreground tabular-nums">{timeLabel(f.kickoff)}</span>;
  }
  return (
    <span className="flex flex-col items-center leading-tight">
      <span className="font-semibold text-foreground tabular-nums">
        {f.home_score}–{f.away_score}
      </span>
      <span
        className={`text-[10px] font-medium tracking-wide uppercase ${f.finished ? "text-muted-foreground" : "text-success"}`}
      >
        {f.finished ? "FT" : "Live"}
      </span>
    </span>
  );
}

function Team({ name, badge, side }: { name: string; badge: string | null; side: "home" | "away" }) {
  const img = badge && <img src={badge} alt="" className="h-5 w-5 shrink-0 object-contain" loading="lazy" />;
  return (
    <span
      className={`flex min-w-0 items-center gap-1.5 font-medium text-foreground ${side === "home" ? "justify-end" : ""}`}
    >
      {side === "away" && img}
      <span className="truncate">{name}</span>
      {side === "home" && img}
    </span>
  );
}

function Row({ f, mine }: { f: Fx; mine: string[] }) {
  return (
    <li
      className={`grid grid-cols-[1fr_3.5rem_1fr_1.25rem] items-center gap-1 rounded-md px-1.5 py-1.5 ${
        mine.length ? "bg-primary/8" : ""
      }`}
    >
      <Team name={f.home} badge={f.home_badge} side="home" />
      <Middle f={f} />
      <Team name={f.away} badge={f.away_badge} side="away" />
      {mine.length > 0 ? (
        <span
          className="grid h-5 w-5 place-content-center rounded-full bg-primary text-[11px] font-semibold text-primary-foreground"
          title={`Your players: ${mine.join(", ")}`}
        >
          {mine.length}
          <span className="sr-only"> of your players: {mine.join(", ")}</span>
        </span>
      ) : (
        <span />
      )}
    </li>
  );
}

/**
 * The fixtures of the GW the dashboard is showing (`gw`) — results for a past
 * GW, live scores for one in progress, kickoffs for the next. Without a `gw`
 * (no squad loaded) it shows the upcoming GW.
 */
export default function NextMatchCard({
  players,
  gw,
  live,
}: {
  players?: Player[] | null;
  gw?: number;
  /** The GW is past its deadline and unfinished — poll for scores */
  live?: boolean;
}) {
  const { data, loading, error } = useFetch<Payload>(gw ? `/api/pl/next-match?gw=${gw}` : "/api/pl/next-match", {
    refreshMs: live ? 60_000 : undefined,
  });
  const [open, setOpen] = React.useState(false);

  const byTeam = React.useMemo(() => {
    const m = new Map<string, string[]>();
    for (const p of players ?? []) m.set(p.team, [...(m.get(p.team) ?? []), p.name]);
    return m;
  }, [players]);
  const mineFor = (f: Fx) => [...(byTeam.get(f.home) ?? []), ...(byTeam.get(f.away) ?? [])];

  const fixtures = data?.fixtures ?? [];
  const collapsible = fixtures.length > COLLAPSED_ROWS + 1;
  const shown = collapsible && !open ? fixtures.slice(0, COLLAPSED_ROWS) : fixtures;

  // Group consecutive fixtures (already kickoff-sorted) under a day heading
  const days: { label: string; rows: Fx[] }[] = [];
  for (const f of shown) {
    const label = dayLabel(f.kickoff);
    if (days.at(-1)?.label === label) days.at(-1)!.rows.push(f);
    else days.push({ label, rows: [f] });
  }
  const anyMine = fixtures.some((f) => mineFor(f).length > 0);

  return (
    <DataCard
      title={
        !data
          ? "Fixtures"
          : fixtures.length && fixtures.every((f) => f.finished)
            ? `GW${data.gw} results`
            : `GW${data.gw} fixtures`
      }
      loading={loading}
      error={error}
      empty={!fixtures.length}
      emptyMessage="No fixtures scheduled yet."
      right={
        anyMine && (
          <span className="flex items-center gap-1 text-xs text-muted-foreground">
            <span className="h-2 w-2 rounded-full bg-primary" aria-hidden="true" />
            your players
          </span>
        )
      }
    >
      <div id="gw-fixtures-list" className="mt-1 space-y-2">
        {days.map((d) => (
          <section key={d.label}>
            <h3 className="mb-0.5 px-1.5 text-xs font-medium tracking-wide text-muted-foreground uppercase">
              {d.label}
            </h3>
            <ul className="space-y-0.5 text-sm">
              {d.rows.map((f) => (
                <Row key={`${f.home}-${f.away}`} f={f} mine={mineFor(f)} />
              ))}
            </ul>
          </section>
        ))}
      </div>

      {collapsible && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          aria-controls="gw-fixtures-list"
          className="mt-2 min-h-11 w-full cursor-pointer rounded-md text-sm font-medium text-primary-strong hover:bg-muted/60 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {open ? "Show fewer" : `Show all ${fixtures.length} fixtures`}
        </button>
      )}
    </DataCard>
  );
}
