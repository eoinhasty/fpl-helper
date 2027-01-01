import * as React from "react";
import DataCard from "../ui/DataCard";
import { Skeleton } from "../ui/Skeleton";
import TransferSuggestionsCard from "./TransferSuggestionsCard";
import { Toggle } from "../ui/Toggle";
import { SelectMenu } from "../controls/SelectMenu";
import { useFetch } from "../../hooks/useFetch";
import { usePlanOptions } from "../../hooks/usePlanOptions";
import {
  DEFAULT_PLAN_OPTIONS,
  benchBoostGain,
  chipGain,
  planQuery,
  planWildcard,
  solvePlan,
  type ChipChoice,
  type Plan,
  type PlanChip,
  type PlanOptions,
  type PlanWeek,
  type TransferPlanResponse,
} from "../../lib/transferPlan";
import { fmtPrice } from "../../lib/format";
import { TONE_CLASS } from "../../lib/utils";
import PlayerOpen from "../squad/PlayerOpen";
import ConfidenceTag from "../ui/ConfidenceTag";

type Available = Extract<TransferPlanResponse, { available: true }>;

/** Fast devices solve within this and never see the suggestions step (this laptop: ~4 s from the plan response, 2026-11-02) */
const SLOW_SOLVE_MS = 6000;

// 44px touch target without changing the line height (as PlayerTable's "Clear filters")
// Per-move actions: quieter than LINK_BUTTON, since every row has them
const ROW_ACTION =
  "-my-3.5 py-3.5 text-muted-foreground cursor-pointer hover:text-primary-strong hover:underline rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

const LINK_BUTTON =
  "-my-3.5 py-3.5 text-primary-strong font-medium cursor-pointer hover:underline rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

const shirtUrl = (teamCode: number | null, position: number) =>
  teamCode == null
    ? null
    : `https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_${teamCode}${position === 1 ? "_1" : ""}-220.webp`;

function fmtBank(delta: number) {
  return delta === 0 ? "bank ±£0.0" : `bank ${delta > 0 ? "+" : "−"}£${Math.abs(delta / 10).toFixed(1)}`;
}

/** Adds a keep / don't-buy option from a move; null while re-planning */
type Constrain = { keep: (id: number) => void; exclude: (id: number) => void } | null;

function MoveRow({
  out,
  into,
  resp,
  gwIndex,
  freeHit,
  constrain,
}: {
  out: number;
  into: number;
  resp: Available;
  gwIndex: number;
  /** A Free Hit week's move, undone the next GW */
  freeHit: boolean;
  constrain: Constrain;
}) {
  const o = resp.players[out];
  const i = resp.players[into];
  // The planner buys for the rest of the horizon, not just this GW (a Free
  // Hit's buys last one GW)
  const until = freeHit ? gwIndex + 1 : resp.gws.length;
  const sum = (pts: number[]) => pts.slice(gwIndex, until).reduce((s, x) => s + x, 0);
  const gain = sum(i.pts) - sum(o.pts);
  const thisGwOnly = until === gwIndex + 1;
  const lastGw = resp.gws[until - 1];
  const price = (p: number) => (freeHit && resp.active_free_hit?.prices[p]) || resp.players[p].cost;
  const bank = price(out) - price(into);
  const shirt = shirtUrl(i.team_code, i.position);
  // Only the current squad can be kept (planner.build holds it from the first
  // GW), and a keep holds the squad, not a Free Hit's 15
  const canKeep = resp.squad.includes(out) && !freeHit;
  return (
    <li className="rounded-lg border border-border bg-card px-1 py-1">
      <PlayerOpen id={into} className="flex w-full items-center justify-between gap-2 rounded-md px-1 py-0.5">
        <div className="flex min-w-0 items-center gap-2">
          {shirt && <img src={shirt} alt="" className="h-6 w-6 shrink-0 object-contain" />}
          <div className="min-w-0">
            <div className="truncate text-sm font-medium text-foreground">{i.name}</div>
            <div
              className="truncate text-[11px] text-muted-foreground"
              title={`Sell ${o.name} (${fmtPrice(price(out))})`}
            >
              {i.team} · for {o.name}
            </div>
            {gain > 0 && (
              <div className={`text-[11px] ${TONE_CLASS.success.text}`}>
                +{gain.toFixed(1)} pts {thisGwOnly ? "this GW" : `by GW${lastGw}`}
                <ConfidenceTag gap={gain} gws={until - gwIndex} />
              </div>
            )}
          </div>
        </div>
        <div className="shrink-0 space-y-0.5 text-right text-xs text-muted-foreground">
          <div className="font-semibold text-foreground">{i.pts[gwIndex].toFixed(1)} pts</div>
          <div>{fmtPrice(price(into))}</div>
          <div className={bank > 0 ? TONE_CLASS.success.text : undefined}>{fmtBank(bank)}</div>
        </div>
      </PlayerOpen>
      {constrain && (
        <div className="mt-1 flex flex-wrap gap-x-4 px-1 text-[11px]">
          {canKeep && (
            <button type="button" onClick={() => constrain.keep(out)} className={ROW_ACTION}>
              Keep {o.name}
            </button>
          )}
          <button type="button" onClick={() => constrain.exclude(into)} className={ROW_ACTION}>
            Don't buy {i.name}
          </button>
        </div>
      )}
    </li>
  );
}

/** Bank after each planned GW's moves. Costs are selling prices for the
 * current squad and buying prices otherwise, as the solver's budget sees them
 * (a player bought and sold within the plan is assumed to hold his price).
 * A Free Hit's bank lasts its week: the squad and bank return after it. An
 * active one's starts from its own bank and prices. */
function runningBank(weeks: PlanWeek[], resp: Available): number[] {
  let bank = resp.bank;
  return weeks.map((w) => {
    const active = w.chip === "freehit" ? resp.active_free_hit : null;
    const cost = (ps: number[]) => ps.reduce((s, p) => s + (active?.prices[p] ?? resp.players[p].cost), 0);
    const after = (active?.bank ?? bank) + cost(w.out) - cost(w.into);
    if (w.chip !== "freehit") bank = after;
    return after;
  });
}

function WeekBlock({
  week,
  g,
  resp,
  bank,
  constrain,
}: {
  week: PlanWeek;
  g: number;
  resp: Available;
  bank: number;
  constrain: Constrain;
}) {
  const wildcard = week.gw === planWildcard(resp);
  const chip = week.chip ? CHIP_LABEL[week.chip] : null;
  const captain = resp.players[week.captain];
  const freeHit = week.chip === "freehit";
  const activeFreeHit = freeHit && resp.active_free_hit != null;
  const nextGw = resp.gws[g + 1];
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <div className="text-xs tracking-wide text-muted-foreground uppercase">
          GW{week.gw}
          {g === 0 && " · this week"}
          {wildcard && " · wildcard"}
          {chip && <span className="font-semibold text-primary-strong"> · {chip}</span>}
        </div>
        <div className="text-xs text-muted-foreground">
          {week.hits > 0 && <span className={TONE_CLASS.destructive.text}>−{week.hits * resp.hit_cost} hit · </span>}
          {week.into.length > 0 && <>bank {fmtPrice(bank)} · </>}
          <span className="font-semibold text-foreground">{week.points.toFixed(1)} pts</span>
        </div>
      </div>
      {activeFreeHit && week.into.length > 0 && (
        <div className="mb-1 text-[11px] text-muted-foreground">
          Changes you could still make to your Free Hit squad:
        </div>
      )}
      {week.into.length > 0 ? (
        <ul className="space-y-1.5">
          {week.into.map((p, k) => (
            <MoveRow
              key={p}
              out={week.out[k]}
              into={p}
              resp={resp}
              gwIndex={g}
              freeHit={freeHit}
              constrain={constrain}
            />
          ))}
        </ul>
      ) : (
        <div className="text-sm text-muted-foreground">
          {activeFreeHit
            ? "Free Hit played — no moves left to make"
            : freeHit
              ? "No changes — your squad as it is"
              : "No transfer — roll it over"}
        </div>
      )}
      <div className="mt-1 text-[11px] text-muted-foreground">
        Captain{" "}
        <PlayerOpen id={week.captain} inline>
          {captain.name}
        </PlayerOpen>
        {week.chip === "3xc" && " ×3"}
        {week.chip === "bboost" && " · all 15 score"}
        {week.chip && (
          <span className={TONE_CLASS.success.text}>
            {" "}
            · +{chipGain(week, g, resp).toFixed(1)} pts from the {chip}
          </span>
        )}
      </div>
      {freeHit && (
        <div className="text-[11px] text-muted-foreground">
          {nextGw
            ? `Your squad returns for GW${nextGw}, with free transfers as before.`
            : "Your squad returns the GW after."}
        </div>
      )}
    </div>
  );
}

const CHIP_LABEL: Record<PlanChip, string> = { bboost: "bench boost", "3xc": "triple captain", freehit: "free hit" };

type WeekOption = "wildcard" | "free_hit" | "bench_boost" | "triple_captain";

/** Sets one chip's week, clearing any other chip fixed to it: FPL allows one
 * chip a GW (the backend would drop all but one) */
function withChipWeek(options: PlanOptions, key: WeekOption, value: ChipChoice): PlanOptions {
  const next = { ...options, [key]: value };
  if (typeof value === "number") {
    for (const k of ["wildcard", "free_hit", "bench_boost", "triple_captain"] as const) {
      if (k !== key && next[k] === value) next[k] = null;
    }
  }
  return next;
}

/** One option row: a label and a select at the right */
function OptionSelect<T>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { label: string; value: T }[];
  onChange: (v: T) => void;
}) {
  return (
    <div className="flex items-center justify-between gap-3 pb-2">
      <span className="text-sm font-medium text-foreground">{label}</span>
      <SelectMenu<T>
        ariaLabel={`Plan a ${label.toLowerCase()}`}
        value={value}
        options={options}
        onChange={onChange}
        anchor="bottom end"
        className="w-36"
      />
    </div>
  );
}

/** Not planned / the solver's pick / a fixed week, for Bench Boost and Triple Captain */
function chipChoices(gws: number[], best = "Best week"): { label: string; value: ChipChoice }[] {
  return [
    { label: "Not planned", value: null },
    { label: best, value: "best" },
    ...gws.map((gw) => ({ label: `GW${gw}`, value: gw })),
  ];
}

function Chip({ label, onRemove }: { label: string; onRemove: () => void }) {
  return (
    <span className="inline-flex items-center rounded-full border border-border bg-muted/60 pl-2.5 text-xs text-foreground">
      {label}
      <button
        type="button"
        onClick={onRemove}
        aria-label={`Remove: ${label}`}
        className="-my-2 h-11 w-8 cursor-pointer rounded-full text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      >
        ×
      </button>
    </span>
  );
}

function PlanControls({
  options,
  setOptions,
  resp,
  plan,
}: {
  options: PlanOptions;
  setOptions: (o: PlanOptions) => void;
  resp: Available;
  plan: Plan;
}) {
  // The backend only lets "best" play a Triple Captain in a double GW (or a
  // window's last GW), so with none in sight the plan holds it
  const tcHeld = options.triple_captain === "best" && !plan.weeks.some((w) => w.chip === "3xc");
  // ...and a Bench Boost only this GW, once the current bench projects no
  // more in any later week in sight; held, it names the week that does
  const bbPeak =
    options.bench_boost === "best" && !plan.weeks.some((w) => w.chip === "bboost")
      ? resp.bench_boost_gws
          .map((gw) => ({ gw, gain: benchBoostGain(resp.squad, resp.gws.indexOf(gw), resp) }))
          .reduce<{ gw: number; gain: number } | null>((a, b) => (a && a.gain >= b.gain ? a : b), null)
      : null;
  const wildcardGws = resp.wildcard_gws;
  return (
    <div className="border-y border-border">
      <Toggle
        label="Avoid hits"
        checked={options.no_hits}
        onChange={(no_hits) => setOptions({ ...options, no_hits })}
      />
      {wildcardGws.length > 0 && (
        <OptionSelect<number | null>
          label="Wildcard"
          value={options.wildcard}
          options={[
            { label: "Not planned", value: null },
            ...wildcardGws.map((gw) => ({ label: `GW${gw}`, value: gw })),
          ]}
          onChange={(wildcard) => setOptions(withChipWeek(options, "wildcard", wildcard))}
        />
      )}
      {resp.free_hit_gws.length > 0 && (
        <OptionSelect<number | null>
          label="Free Hit"
          value={options.free_hit}
          options={[
            { label: "Not planned", value: null },
            ...resp.free_hit_gws.map((gw) => ({ label: `GW${gw}`, value: gw })),
          ]}
          onChange={(free_hit) => setOptions(withChipWeek(options, "free_hit", free_hit))}
        />
      )}
      {resp.bench_boost_gws.length > 0 && (
        <OptionSelect<ChipChoice>
          label="Bench Boost"
          value={options.bench_boost}
          options={chipChoices(resp.bench_boost_gws)}
          onChange={(bench_boost) => setOptions(withChipWeek(options, "bench_boost", bench_boost))}
        />
      )}
      {resp.bench_boost_gws.length > 0 && bbPeak && (
        <div className="-mt-1 pb-2 text-[11px] text-muted-foreground">
          Held for now — your bench projects most in GW{bbPeak.gw} (+{bbPeak.gain.toFixed(1)} pts).
        </div>
      )}
      {resp.triple_captain_gws.length > 0 && (
        <OptionSelect<ChipChoice>
          label="Triple Captain"
          value={options.triple_captain}
          options={chipChoices(resp.triple_captain_gws, "Best double GW")}
          onChange={(triple_captain) => setOptions(withChipWeek(options, "triple_captain", triple_captain))}
        />
      )}
      {resp.triple_captain_gws.length > 0 && tcHeld && (
        <div className="-mt-1 pb-2 text-[11px] text-muted-foreground">
          No double gameweek in the next {resp.gws.length} — Triple Captain is held for one.
        </div>
      )}
      {(options.keep.length > 0 || options.exclude.length > 0) && (
        <div className="flex flex-wrap gap-1.5 pb-2">
          {options.keep.map((id) => (
            <Chip
              key={`k${id}`}
              label={`Keep ${resp.players[id]?.name ?? "player"}`}
              onRemove={() => setOptions({ ...options, keep: options.keep.filter((k) => k !== id) })}
            />
          ))}
          {options.exclude.map((p) => (
            <Chip
              key={`x${p.id}`}
              label={`Don't buy ${p.name}`}
              onRemove={() => setOptions({ ...options, exclude: options.exclude.filter((x) => x.id !== p.id) })}
            />
          ))}
          <button
            type="button"
            onClick={() => setOptions({ ...options, keep: [], exclude: [] })}
            className={`${LINK_BUTTON} ml-1 text-xs`}
          >
            Clear
          </button>
        </div>
      )}
    </div>
  );
}

export default function TransferPlanCard({ entry }: { entry: number | "" }) {
  const [options, setOptions] = usePlanOptions(entry);
  const url = entry ? `/api/transfer-plan/${entry}${planQuery(options)}` : null;
  // Token when present: exact selling prices and free transfers from my_team
  const { data, loading, error } = useFetch<TransferPlanResponse>(url, { auth: true });
  const resp = data?.available ? data : null;

  // Options that no longer apply (a kept player sold, a wildcard week
  // passed) are dropped by the backend; forget them here too
  React.useEffect(() => {
    if (resp && planQuery(resp.options) !== planQuery(options)) setOptions(resp.options);
  }, [resp, options, setOptions]);

  // The last plan shown: after an option change it stays on screen, dimmed,
  // until the new one is solved, instead of dropping back to a skeleton
  const [shown, setShown] = React.useState<{ entry: number; resp: Available; plan: Plan } | null>(null);
  const previous = shown?.entry === entry ? shown : null;

  const [view, setView] = React.useState<{ model: string; mode: "plan" | "suggestions" } | null>(null);
  const [solved, setSolved] = React.useState<{ model: string; plan: Plan | null } | null>(null);
  React.useEffect(() => {
    if (!resp) return;
    let live = true;
    solvePlan(resp).then(
      (plan) => {
        if (!live) return;
        setSolved({ model: resp.model, plan });
        setShown({ entry: resp.entry_id, resp, plan });
        // Solved before SLOW_SOLVE_MS (or from storage): claim the view so the timer doesn't switch to suggestions
        setView((v) => (v?.model === resp.model ? v : { model: resp.model, mode: "plan" }));
      },
      (e: unknown) => {
        console.warn("Transfer plan solve failed; showing suggestions instead", e);
        if (live) setSolved({ model: resp.model, plan: null });
      },
    );
    return () => {
      live = false;
    };
  }, [resp]);
  const plan = resp && solved?.model === resp.model ? solved.plan : undefined;

  // A mid-range phone takes ~20 s to solve. Past SLOW_SOLVE_MS, show this
  // GW's suggestions instead of a skeleton; once the plan is ready the user
  // opens it themselves rather than having the card swap under them. Not
  // after an option change, where the user is already working with a plan.
  const hasShown = previous !== null;
  React.useEffect(() => {
    if (!resp || hasShown) return;
    const t = setTimeout(
      () => setView((v) => (v?.model === resp.model ? v : { model: resp.model, mode: "suggestions" })),
      SLOW_SOLVE_MS,
    );
    return () => clearTimeout(t);
  }, [resp, hasShown]);
  const mode = resp && view?.model === resp.model ? view.mode : null;
  const showMode = (m: "plan" | "suggestions") => resp && setView({ model: resp.model, mode: m });

  const custom = planQuery(options) !== "";
  const failed = Boolean(error) || plan === null;
  // No plan to show (no projections, no squad, or the solve failed): the
  // one-GW suggestions still work from FPL's own data. With options set, the
  // card stays and offers a reset instead.
  if (!entry || (data && !resp) || (failed && !custom)) return <TransferSuggestionsCard entry={entry} />;

  if (mode === "suggestions") {
    const gws = resp?.gws.length;
    return (
      <TransferSuggestionsCard
        entry={entry}
        notice={
          <div className="mb-2 text-xs text-muted-foreground">
            {plan ? (
              <>
                Your {gws}-GW plan is ready ·{" "}
                <button type="button" onClick={() => showMode("plan")} className={LINK_BUTTON}>
                  View
                </button>
              </>
            ) : (
              `Planning your next ${gws} GWs…`
            )}
          </div>
        }
      />
    );
  }

  const solving = !loading && plan === undefined;
  const current = resp && plan ? { resp, plan } : null;
  const replanning = !current && !failed && previous !== null;
  const display = current ?? previous;
  const spanResp = display?.resp ?? resp;
  const span = spanResp ? `GW${spanResp.gws[0]}–${spanResp.gws[spanResp.gws.length - 1]}` : null;
  const constrain: Constrain =
    replanning || failed || !display
      ? null
      : {
          keep: (id) => setOptions({ ...options, keep: [...options.keep, id] }),
          exclude: (id) =>
            setOptions({ ...options, exclude: [...options.exclude, { id, name: display.resp.players[id].name }] }),
        };
  return (
    <DataCard
      title="Transfer Plan"
      loading={loading && !display}
      right={span && <span className="text-xs text-muted-foreground">{span}</span>}
    >
      {failed && (
        <div className="mb-2 text-xs text-muted-foreground" role="status">
          Couldn't plan with these options ·{" "}
          <button type="button" onClick={() => setOptions(DEFAULT_PLAN_OPTIONS)} className={LINK_BUTTON}>
            Reset
          </button>
        </div>
      )}
      {solving && !display && (
        // ~3 s on a desktop, longer on a phone — say what's happening
        <div className="mt-1 space-y-2">
          <div className="text-xs text-muted-foreground">Planning transfers for the next {resp?.gws.length} GWs…</div>
          <Skeleton className="h-3 w-3/4" />
          <Skeleton className="h-3 w-full" />
          <Skeleton className="h-3 w-5/6" />
        </div>
      )}
      {display && (
        <PlanBody
          resp={display.resp}
          plan={display.plan}
          options={options}
          setOptions={setOptions}
          replanning={replanning}
          constrain={constrain}
          onSuggestions={() => showMode("suggestions")}
        />
      )}
    </DataCard>
  );
}

function PlanBody({
  resp,
  plan,
  options,
  setOptions,
  replanning,
  constrain,
  onSuggestions,
}: {
  resp: Available;
  plan: Plan;
  options: PlanOptions;
  setOptions: (o: PlanOptions) => void;
  replanning: boolean;
  constrain: Constrain;
  onSuggestions: () => void;
}) {
  const banks = runningBank(plan.weeks, resp);
  return (
    <div className="space-y-3">
      <div className="text-xs text-muted-foreground">
        <span className="font-semibold text-foreground">{plan.total.toFixed(1)} pts</span> projected over{" "}
        {resp.gws.length} GWs, after hits ·{" "}
        {resp.unlimited_transfers
          ? "unlimited transfers"
          : `${resp.free_transfers} free transfer${resp.free_transfers === 1 ? "" : "s"}`}{" "}
        · bank {fmtPrice(resp.bank)}
      </div>
      <PlanControls options={options} setOptions={setOptions} resp={resp} plan={plan} />
      {replanning && (
        <div className="text-xs text-muted-foreground" role="status">
          Re-planning with your changes…
        </div>
      )}
      <div className={`space-y-3 transition-opacity ${replanning ? "opacity-50" : ""}`} aria-busy={replanning}>
        {plan.weeks.map((w, g) => (
          <WeekBlock key={w.gw} week={w} g={g} resp={resp} bank={banks[g]} constrain={constrain} />
        ))}
      </div>
      <div className="text-[11px] text-muted-foreground">
        Plans every week on the points model's projections; later weeks are re-planned as projections update.
        {resp.source === "picks" && " Log in on the Live tab for exact selling prices and free transfers."}
      </div>
      <div className="text-xs">
        <button type="button" onClick={onSuggestions} className={LINK_BUTTON}>
          Other options this week
        </button>
      </div>
    </div>
  );
}
