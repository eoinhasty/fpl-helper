// pages/SquadDashboard.tsx
import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode, KeyboardEvent } from "react";
import DashboardLayout from "../components/layout/DashboardLayout";
import LeaguesCard from "../components/left/LeaguesCard";
import TransferPlanCard from "../components/left/TransferPlanCard";
import XIList from "../components/squad/XIList";
import PitchView from "../components/pitch/PitchView";
import SquadStatusBar from "../components/squad/SquadStatusBar";
import RightPanel from "../components/right/RightPanel";
import { useEntryId } from "../hooks/useEntryID";
import { useSquad } from "../hooks/useSquad";
import { usePreferences } from "../hooks/usePreferences";
import { Segmented } from "../components/controls/Segmented";
import { GwSelect } from "../components/controls/GwSelect";
import { money } from "../lib/format";
import { CHIP_NAMES } from "../lib/utils";

import type { Player } from "../lib/types";
import { previewLineup, suggestLineup } from "../lib/lineup";
import BestXiBanner from "../components/squad/BestXiBanner";
import { PlayerDetailContext, usePlayerDetailHost } from "../hooks/usePlayerDetail";
import LiveAuthGate from "../components/squad/LiveAuthGate";
import PreSeasonNotice from "../components/squad/PreSeasonNotice";
import LiveNotOwnerNotice from "../components/squad/LiveNotOwnerNotice";
import { clearAuth } from "../lib/api";

type Mode = "live" | "squad";

/** Plain label/value pair — no border, no card background. Used in the
 * mobile stats/controls row, which is deliberately borderless (see
 * SquadStatusBar/GwSelect's "plain" treatment below) rather than reusing
 * LeaguesCard's boxed Tile idiom. */
function StatText({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div>
      <div className="text-[10px] tracking-wide text-muted-foreground uppercase">{label}</div>
      <div className="text-sm font-semibold text-foreground">{value}</div>
    </div>
  );
}

export default function SquadDashboard() {
  const { entry } = useEntryId();
  const { prefs } = usePreferences();
  const {
    data,
    cache,
    seasonStatus,
    isSwitching,
    squadLoading,
    squadError,
    liveLoading,
    liveError,
    loadSquad,
    loadLive,
    clearData,
  } = useSquad(entry);

  const [mode, setMode] = useState<Mode>(prefs.defaultView);
  const [gw, setGw] = useState<number | undefined>(undefined); // undefined => server fallback
  const prevMode = useRef(mode);
  // A past GW picked for one entry shouldn't carry over to the next: reset
  // during render (not in an effect) so the new entry loads once, unpinned
  const [gwEntry, setGwEntry] = useState(entry);
  if (gwEntry !== entry) {
    setGwEntry(entry);
    setGw(undefined);
  }

  const loading = mode === "live" ? liveLoading : squadLoading;
  const error = mode === "live" ? liveError : squadError;
  // Live can't load for this login (none or expired, or another manager's):
  // the gate or the not-owner notice says so, and `data` is the public squad
  // (useSquad's fallback), so the error never shows as a raw string
  const liveBlocked = mode === "live" && (error === "AUTH_EXPIRED" || error === "NOT_OWNER");
  const shownError = liveBlocked ? null : error;

  const playerDetail = usePlayerDetailHost({
    squad: data?.players,
    squadGws: data ? { points: data.used_gw, fixtures: data.fixture_gw ?? data.used_gw } : undefined,
    season: data?.season,
  });
  const openPlayer = (p: Player) => playerDetail.open(p.element);

  // The sidebars stick just below the sticky content header, so their offset
  // is that header's measured height — it changes with wrapping, the chip
  // badge and the mobile/desktop layouts, so a hardcoded number drifts.
  const headerRef = useRef<HTMLDivElement>(null);
  const [headerH, setHeaderH] = useState(52);
  useEffect(() => {
    if (!headerRef.current) return;
    const ro = new ResizeObserver((es) => {
      const h = es[0]?.borderBoxSize?.[0]?.blockSize;
      if (h) setHeaderH(Math.round(h));
    });
    ro.observe(headerRef.current);
    return () => ro.disconnect();
  }, []);

  // Keep Segmented in sync if Default View is changed in Settings.
  // mode is intentionally excluded — including it would reset the toggle on every click.
  useEffect(() => {
    setMode(prefs.defaultView as Mode);
  }, [prefs.defaultView]);

  // Discard the other mode's data on an actual mode switch — otherwise a
  // stale squad-mode snapshot (e.g. pre-season, empty players) can linger
  // and get misread as this mode's state (masking LiveAuthGate, etc.). Kept
  // as its own effect (rather than folded into the load effects below) so
  // that setGw(undefined) doesn't sit in the live-load effect's dependency
  // list — it would otherwise re-trigger that effect and double-fetch.
  useEffect(() => {
    if (prevMode.current === mode) return;
    prevMode.current = mode;
    clearData();
    if (mode === "live") setGw(undefined); // lock gw for live
  }, [mode, clearData]);

  useEffect(() => {
    if (!entry || mode !== "live") return;
    loadLive();
  }, [entry, mode, loadLive]);

  useEffect(() => {
    if (!entry || mode !== "squad") return;
    loadSquad({ gw });
  }, [entry, mode, gw, loadSquad]);

  // create GW options up to whichever GW we’ve seen
  const cap = data?.current_gw ?? 1;
  const gwOptions = useMemo(() => Array.from({ length: cap }, (_, i) => i + 1), [cap]);

  const isHistorical = data?.used_label === "explicit" && (data?.used_gw ?? 0) < (data?.current_gw ?? 0);
  const isPreSeason = data?.season_status === "pre_season" && (data?.players?.length ?? 0) === 0;

  // The shown GW's deadline has passed but it hasn't finished (once it has,
  // fixture_gw moves on to the next GW and its deadline is ahead again): the
  // lineup and captain are locked, so advice on them can't be acted on.
  const deadlinePassed = useMemo(
    () => !!data?.deadline && new Date(data.deadline).getTime() <= Date.now(),
    [data?.deadline],
  );
  const lockedGw = !isHistorical && deadlinePassed ? (data?.fixture_gw ?? data?.used_gw) : undefined;

  // Best XI: previewing is tied to the players it was asked for, so a refetch,
  // GW change or mode switch drops back to the real lineup on its own.
  const lineup = useMemo(
    () => (data?.players && !isHistorical && lockedGw == null ? suggestLineup(data.players) : null),
    [data?.players, isHistorical, lockedGw],
  );
  const [previewFor, setPreviewFor] = useState<Player[] | null>(null);
  const previewing = !!lineup && !!data?.players && previewFor === data.players;
  const shownPlayers = useMemo(
    () => (previewing && data?.players && lineup ? previewLineup(data.players, lineup) : data?.players),
    [previewing, data?.players, lineup],
  );
  const squadView = (viewError: string | null) => (
    <>
      <BestXiBanner
        suggestion={lineup}
        previewing={previewing}
        onTogglePreview={() => setPreviewFor(previewing ? null : (data?.players ?? null))}
      />
      {prefs.squadLayout === "pitch" ? (
        <PitchView
          players={shownPlayers}
          brand="FPL Helper"
          onPlayerClick={openPlayer}
          loading={loading}
          error={viewError}
        />
      ) : (
        <XIList
          players={shownPlayers}
          loading={loading}
          error={viewError}
          entryMissing={entry === ""}
          onPlayerClick={openPlayer}
        />
      )}
    </>
  );

  const left = (
    <>
      <LeaguesCard entry={entry} preSeason={seasonStatus === "pre_season"} />
      <TransferPlanCard entry={entry} />
    </>
  );

  const right = (
    <RightPanel
      entry={entry}
      players={data?.players}
      loading={loading}
      error={shownError}
      isHistorical={isHistorical}
      lockedGw={lockedGw}
      gw={data?.fixture_gw ?? data?.used_gw}
    />
  );

  // Squad/Live + GW picker + refresh — rendered twice (inline in the sticky
  // header on lg+, and again — as a plain/borderless variant — in the same
  // sticky header on mobile, see contentHeader below) rather than made
  // responsive in place, since the two contexts need very different
  // layouts and visual treatments around it. Same controlled state either
  // way; two mounted-but-hidden copies (one via `hidden lg:flex`, one via
  // `lg:hidden`) is a deliberate, accepted tradeoff over a JS media-query
  // hook — harmless here since neither copy fetches anything on its own.
  const modeControls = (
    <div className="flex items-center gap-2">
      <Segmented<Mode>
        value={mode}
        onChange={setMode}
        ariaLabel="View"
        options={[
          { label: "Squad", value: "squad" },
          { label: "Live", value: "live" },
        ]}
      />
      <GwSelect value={gw ?? data?.used_gw} options={gwOptions} onChange={setGw} disabled={mode === "live"} />
      <button
        className="btn"
        onClick={() => (mode === "live" ? loadLive(true) : loadSquad({ gw, forceRefresh: true }))}
        title="Force fresh fetch"
        aria-label="Refresh"
      >
        ↻
      </button>
    </div>
  );

  // Plain/borderless equivalent of modeControls for the mobile sticky
  // header — hand-rolled rather than reusing <Segmented> (which is always
  // bordered) since this row is a deliberate, scoped exception to the
  // app's normal control styling. Kept keyboard-operable and at the same
  // 44px touch-target floor as everywhere else in the app despite having
  // no visible border to hint at that hit area.
  function onModeToggleKeyDown(e: KeyboardEvent) {
    if (["ArrowRight", "ArrowLeft", "Home", "End"].includes(e.key)) {
      e.preventDefault();
      setMode((m) => (m === "squad" ? "live" : "squad"));
    }
  }
  const plainModeToggleClass = (active: boolean) =>
    [
      "min-h-11 min-w-11 px-2 flex items-center justify-center rounded-md text-sm transition",
      "focus:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
      active ? "font-semibold text-primary-strong" : "text-muted-foreground",
    ].join(" ");
  const mobileModeControls = (
    <div className="flex shrink-0 items-center gap-3">
      <div role="radiogroup" aria-label="View" className="flex items-center" onKeyDown={onModeToggleKeyDown}>
        <button
          type="button"
          role="radio"
          aria-checked={mode === "squad"}
          onClick={() => setMode("squad")}
          className={plainModeToggleClass(mode === "squad")}
        >
          Squad
        </button>
        <button
          type="button"
          role="radio"
          aria-checked={mode === "live"}
          onClick={() => setMode("live")}
          className={plainModeToggleClass(mode === "live")}
        >
          Live
        </button>
      </div>
      <GwSelect
        value={gw ?? data?.used_gw}
        options={gwOptions}
        onChange={setGw}
        disabled={mode === "live"}
        variant="plain"
        className="w-auto"
      />
      <button
        type="button"
        onClick={() => (mode === "live" ? loadLive(true) : loadSquad({ gw, forceRefresh: true }))}
        className="flex min-h-11 min-w-11 items-center justify-center rounded-md text-muted-foreground transition hover:text-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        title="Force fresh fetch"
        aria-label="Refresh"
      >
        ↻
      </button>
    </div>
  );

  const mobileStats = (
    <div className="flex items-end gap-4">
      <StatText label="Value" value={money(data?.team_value)} />
      <StatText label="Bank" value={money(data?.team_bank)} />
      {data?.active_chip && <StatText label="Chip" value={CHIP_NAMES[data.active_chip]?.[0] ?? data.active_chip} />}
    </div>
  );

  const statusBarProps = {
    gw: data?.fixture_gw ?? data?.used_gw,
    deadlineISO: data?.deadline,
    teamValue: data?.team_value,
    teamBank: data?.team_bank,
    activeChip: data?.active_chip ?? null,
    // Blocked on Live, the header shows the public squad's GW, not LIVE
    cache: cache ?? { status: null, ageSeconds: null },
    isLive: mode === "live" && !liveBlocked,
    isSwitching,
  };

  const contentHeader = (
    <div
      ref={headerRef}
      className="sticky z-30 border-b border-border bg-background/80 backdrop-blur"
      style={{ top: 0 }}
    >
      <div className="mx-auto px-4 py-2.5" style={{ maxWidth: 1400 }}>
        {/* Desktop/tablet: everything in one row */}
        <div className="hidden flex-wrap items-center justify-between gap-x-4 gap-y-2 lg:flex">
          <SquadStatusBar {...statusBarProps} />
          <div className="shrink-0">{modeControls}</div>
        </div>

        {/* Mobile: two stacked rows, both sticky — badge/countdown/cache on
            top, then Value/Bank/chip + the mode controls below. Keeping the
            controls in the sticky header (not the scrolling content) means
            they stay reachable without scrolling back up, matching desktop;
            an earlier version moved them into scrolling content and lost
            that. Borderless/plain styling throughout is a deliberate,
            scoped exception to the app's normal bordered controls (see
            mobileModeControls above) — items-end so the two-line stat
            blocks and the single-line controls share a bottom edge instead
            of centering against each other. */}
        <div className="space-y-2 lg:hidden">
          <SquadStatusBar {...statusBarProps} compact />
          <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-2 text-sm">
            {mobileStats}
            {mobileModeControls}
          </div>
        </div>
      </div>
    </div>
  );

  return (
    <PlayerDetailContext.Provider value={playerDetail.open}>
      {contentHeader}
      <DashboardLayout left={left} right={right} stickyOffsetPx={headerH}>
        {mode === "live" ? (
          <LiveAuthGate key={error === "AUTH_EXPIRED" ? "expired" : "authed"} onAuthenticated={loadLive}>
            {error === "NOT_OWNER" ? (
              <LiveNotOwnerNotice
                entry={entry}
                onShowSquad={() => setMode("squad")}
                onSignOut={() => {
                  clearAuth();
                  loadLive(); // no token now, so this shows the sign-in form
                }}
              />
            ) : isPreSeason ? (
              <PreSeasonNotice deadlineISO={data?.deadline} />
            ) : (
              squadView(shownError)
            )}
          </LiveAuthGate>
        ) : isPreSeason ? (
          <PreSeasonNotice deadlineISO={data?.deadline} />
        ) : (
          squadView(error)
        )}
      </DashboardLayout>

      {playerDetail.modal}
    </PlayerDetailContext.Provider>
  );
}
