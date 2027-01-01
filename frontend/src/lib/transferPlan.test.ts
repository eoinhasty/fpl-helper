import { describe, expect, it } from "vitest";
import { chipGain, decodePlan, squadBefore, type PlanPlayer, type TransferPlanResponse } from "./transferPlan";

type Available = Extract<TransferPlanResponse, { available: true }>;

// 1-2 GK, 3-7 DEF, 8-12 MID, 13-15 FWD; 101 a midfielder who hauls in GW11
const SQUAD = Array.from({ length: 15 }, (_, k) => k + 1);
const position = (p: number) => (p <= 2 ? 1 : p <= 7 ? 2 : p <= 12 ? 3 : p <= 15 ? 4 : 3) as PlanPlayer["position"];
const GWS = [10, 11, 12];

function response(over: Partial<Available> = {}): Available {
  const players: Record<string, PlanPlayer> = {};
  for (const p of [...SQUAD, 101]) {
    players[p] = {
      name: `P${p}`,
      team: null,
      team_code: null,
      position: position(p),
      cost: 50,
      pts: p === 101 ? [0, 20, 0] : [2, 2, 2],
    };
  }
  return {
    entry_id: 1,
    available: true,
    gws: GWS,
    deadline: null,
    source: "picks",
    bank: 0,
    free_transfers: 1,
    unlimited_transfers: false,
    wildcard_gws: [],
    bench_boost_gws: [],
    triple_captain_gws: [],
    free_hit_gws: GWS,
    active_chip: null,
    free_hit_gw: null,
    options: {
      no_hits: false,
      wildcard: null,
      bench_boost: null,
      triple_captain: null,
      free_hit: null,
      keep: [],
      exclude: [],
    },
    squad: SQUAD,
    players,
    hit_cost: 4,
    mip_rel_gap: 0,
    model: "",
    ...over,
  };
}

/** Solver values for these squads per GW: 2, 13, 14 and 15 benched (an XI of
 * 11 is all decodePlan checks), 101 captained when in, else 8 */
function values(squads: number[][], hits: number[] = []): Record<string, number> {
  const v: Record<string, number> = {};
  squads.forEach((squad, g) => {
    const bench = new Set([2, 13, 14, 15]);
    const xi = squad.filter((p) => !bench.has(p));
    for (const p of squad) v[`x_${p}_${g}`] = 1;
    for (const p of xi) v[`y_${p}_${g}`] = 1;
    v[`c_${squad.includes(101) ? 101 : 8}_${g}`] = 1;
    v[`h_${g}`] = hits[g] ?? 0;
  });
  return v;
}

const FH_SQUAD = [...SQUAD.filter((p) => p !== 8), 101];

describe("decodePlan with a Free Hit", () => {
  it("marks the week, charges no hits and measures the next week from the squad before it", () => {
    const resp = response({ free_hit_gw: 11 });
    // The h_ variable is ignored in the Free Hit week
    const plan = decodePlan(values([SQUAD, FH_SQUAD, SQUAD], [0, 3, 0]), resp, "Optimal");
    const [before, fh, after] = plan.weeks;
    expect(before.chip).toBeNull();
    expect(fh).toMatchObject({ chip: "freehit", hits: 0, into: [101], out: [8] });
    // The squad comes back without a transfer
    expect(after).toMatchObject({ chip: null, into: [], out: [] });
    expect(squadBefore(fh).sort((a, b) => a - b)).toEqual(SQUAD);
  });

  it("without one, the same squads are a transfer each way", () => {
    const plan = decodePlan(values([SQUAD, FH_SQUAD, SQUAD]), response(), "Optimal");
    expect(plan.weeks[1]).toMatchObject({ chip: null, into: [101], out: [8] });
    expect(plan.weeks[2]).toMatchObject({ into: [8], out: [101] });
  });

  it("measures an active Free Hit's moves from the 15 already picked", () => {
    const active = { squad: FH_SQUAD, prices: {}, bank: 0 };
    const resp = response({ free_hit_gw: 10, active_chip: "freehit", active_free_hit: active });
    const done = decodePlan(values([FH_SQUAD, SQUAD, SQUAD]), resp, "Optimal");
    // 101 is already in, and the old squad still comes back without a transfer
    expect(done.weeks.map((w) => [w.into, w.out])).toEqual([
      [[], []],
      [[], []],
      [[], []],
    ]);
    const left = decodePlan(values([SQUAD, SQUAD, SQUAD]), resp, "Optimal");
    expect(left.weeks[0]).toMatchObject({ into: [8], out: [101] });
    // The chip is still credited over the squad it replaced, here the same one
    expect(chipGain(left.weeks[0], 0, resp)).toBe(0);
  });

  it("credits the Free Hit with the week's points over the squad it replaced", () => {
    const resp = response({ free_hit_gw: 11 });
    const fh = decodePlan(values([SQUAD, FH_SQUAD, SQUAD]), resp, "Optimal").weeks[1];
    // 101 captained: 10 others × 2 + 20 × 2 = 60, vs the old XI's 11 × 2 + a
    // 2-pt captain = 24
    expect(fh.points).toBe(60);
    expect(chipGain(fh, 1, resp)).toBe(36);
  });
});
