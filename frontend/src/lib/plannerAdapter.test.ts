import { describe, expect, it } from "vitest";
import { poolPlayerToPlayer, poolToSquadPlayers } from "./plannerAdapter";
import type { Player, PoolPlayer, PoolPosition } from "./types";
import { poolPlayer } from "../test/players";

/** Pool players by position, ids from 1, cheaper down each line. */
function draft(counts: Partial<Record<PoolPosition, number>>): PoolPlayer[] {
  let id = 0;
  return (["GK", "DEF", "MID", "FWD"] as const).flatMap((pos) =>
    Array.from({ length: counts[pos] ?? 0 }, (_, k) => poolPlayer(++id, pos, { now_cost: 100 - k })),
  );
}

/** "GK-DEF-MID-FWD" counts of the given slots. */
function shape(players: Player[]): string {
  return [1, 2, 3, 4].map((t) => players.filter((p) => p.position === t).length).join("-");
}

const xi = (players: Player[]) => players.filter((p) => (p.slot ?? 0) <= 11);
const bench = (players: Player[]) => players.filter((p) => (p.slot ?? 0) > 11);

describe("poolToSquadPlayers", () => {
  it("starts a full 2/5/5/3 squad 4-4-2 with one keeper in goal", () => {
    const players = poolToSquadPlayers(draft({ GK: 2, DEF: 5, MID: 5, FWD: 3 }));
    expect(players.map((p) => p.slot)).toEqual(Array.from({ length: 15 }, (_, i) => i + 1));
    expect(shape(xi(players))).toBe("1-4-4-2");
    expect(shape(bench(players))).toBe("1-1-1-1");
    expect(xi(players).every((p) => p.multiplier === 1)).toBe(true);
    expect(bench(players).every((p) => p.multiplier === 0)).toBe(true);
  });

  it("starts the dearest of each line", () => {
    const players = poolToSquadPlayers(draft({ GK: 2, DEF: 5, MID: 5, FWD: 3 }));
    // Each line's last-drafted (cheapest) player is the one benched
    expect(bench(players).map((p) => p.element)).toEqual([2, 7, 12, 15]);
    expect(players[0].element).toBe(1);
  });

  it("fills a short line's slots from the others, within the caps", () => {
    // Two defenders: the spare two outfield slots go to FWD, then MID
    const players = poolToSquadPlayers(draft({ GK: 1, DEF: 2, MID: 5, FWD: 3 }));
    expect(shape(xi(players))).toBe("1-2-5-3");
    expect(bench(players)).toEqual([]);
  });

  it("never starts more than the legal maximum of a line", () => {
    const players = poolToSquadPlayers(draft({ DEF: 8 }));
    expect(shape(xi(players))).toBe("0-5-0-0");
    expect(bench(players).map((p) => p.slot)).toEqual([12, 13, 14]);
  });

  it("returns nothing for an empty draft", () => {
    expect(poolToSquadPlayers([])).toEqual([]);
  });
});

describe("poolPlayerToPlayer", () => {
  const fixtures = [
    { opp: "ARS", home: true, difficulty: 3 as const, event: 11 },
    { opp: "CHE", home: false, difficulty: 4 as const, event: 12 },
    { opp: "LIV", home: true, difficulty: 5 as const, event: 12 },
  ];
  const p = poolPlayer(7, "MID", { fixtures });

  it("keeps one GW's fixtures, the first one's without a GW", () => {
    const first = poolPlayerToPlayer(p, 1);
    expect(first.fixtures?.map((f) => f.opp)).toEqual(["ARS"]);
    expect(first.has_dgw).toBe(false);
    const dgw = poolPlayerToPlayer(p, 1, 12);
    expect(dgw.fixtures?.map((f) => f.opp)).toEqual(["CHE", "LIV"]);
    expect(dgw.fixture?.opp).toBe("CHE");
    expect(dgw.has_dgw).toBe(true);
  });

  it("maps the position and hides the start chance", () => {
    const pl = poolPlayerToPlayer(p, 13);
    expect(pl.position).toBe(3);
    expect(pl.start_probability).toBe(0);
    expect(pl.multiplier).toBe(0);
    expect(poolPlayerToPlayer(poolPlayer(8, "FWD"), 1).fixture).toBeNull();
  });
});
