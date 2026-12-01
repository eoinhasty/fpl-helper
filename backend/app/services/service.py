# service.py
from __future__ import annotations
import asyncio
import hashlib
import logging
from collections import defaultdict
from typing import Any, Dict, Optional, Tuple, List
import httpx
from fastapi import HTTPException
from datetime import datetime, timezone
from math import prod
from app.simple_cache import AsyncCache
from app.services.espn import EspnService
from app.services.live_points import points_breakdown, provisional_bonus
from app.services import mini_league
from app.services.gameweeks import (
    current_and_next_gw,
    finished_gw_count,
    season_label,
    season_status,
    upcoming_event,
)
from app.services.planner import MAX_PER_CLUB, free_hit_reverts_to
from app.services.prices import price_outlook
from app.services import track_record
from app.services.scoring import (
    gain_driver,
    fixture_goals,
    gw_projections,
    horizon_projections,
    position_ranks,
    projected_horizon,
    projected_points,
    score_factors,
    start_prob_from,
    transfer_ranks,
    xgi_signal,
)

logger = logging.getLogger("uvicorn.error")

FPL_BASE = "https://fantasy.premierleague.com/api"
# Published by .github/workflows/projections.yml after each finished GW
PROJECTIONS_URL = "https://github.com/eoinhasty/fpl-helper/releases/download/projections/projections.json"
# The same file as built before GW {gw}, kept per GW for the track record
PROJECTIONS_GW_URL = "https://github.com/eoinhasty/fpl-helper/releases/download/projections/projections-{season}-gw{gw}.json"

# ---- TTL policy  ----
TTL_BOOTSTRAP = 6 * 60 * 60  # 6h fresh
SWR_BOOTSTRAP = 12 * 60 * 60  # +12h stale
TTL_FIXTURES = 24 * 60 * 60  # 24h fresh
SWR_FIXTURES = 7 * 24 * 60 * 60  # +7d stale
TTL_PICKS = 60  # 60s fresh
SWR_PICKS = 5 * 60  # +5m
TTL_MYTEAM = 30  # 30s fresh
SWR_MYTEAM = 2 * 60  # +2m
TTL_ENTRY = 60 * 60  # 1h
SWR_ENTRY = 6 * 60 * 60  # +6h
TTL_ENTRY_HIST = 15 * 60  # 15m
SWR_ENTRY_HIST = 2 * 60 * 60  # +2h
TTL_NEXTMATCH = 5 * 60  # 5m fresh (fixtures change rarely but scorelines can)
SWR_NEXTMATCH = 30 * 60
TTL_NEWS = 30 * 60  # 30m fresh
SWR_NEWS = 6 * 60 * 60
TTL_STANDINGS = 60 * 60  # 1h fresh
SWR_STANDINGS = 6 * 60 * 60
TTL_FDR = 60 * 60  # 1h fresh
SWR_FDR = 24 * 60 * 60  # +24h stale
TTL_PLAYERS = 30 * 60  # 30m fresh
SWR_PLAYERS = 6 * 60 * 60  # +6h stale
# GWs of projections /api/players carries (projected_gws), for the planner
POOL_HORIZON = 5
TTL_PLAYER_SUMMARY = 60 * 60  # 1h fresh — its history gains a row per match
SWR_PLAYER_SUMMARY = 7 * 24 * 60 * 60  # +7d stale
TTL_PROJECTIONS = 60 * 60  # 1h fresh (republished at most once per GW)
SWR_PROJECTIONS = 12 * 60 * 60  # +12h stale
# Track record: a finished GW's scores only move until FPL marks its data
# checked (late bonus/corrections), then never
TTL_TRACK_UNCHECKED = 60 * 60  # 1h fresh
TTL_TRACK = 24 * 60 * 60  # 24h fresh once checked
SWR_TRACK = 7 * 24 * 60 * 60  # +7d stale
# Live mini-league: standings move only when FPL re-totals them; a rival's
# picks for a GW are fixed at its deadline (auto-subs land once it's over)
TTL_LEAGUE = 5 * 60  # 5m fresh
SWR_LEAGUE = 30 * 60  # +30m stale
TTL_LEAGUE_PICKS = 15 * 60  # 15m fresh
SWR_LEAGUE_PICKS = 2 * 60 * 60  # +2h stale
# The live table covers the first page of a league's standings: one picks
# fetch per entry, so a 10,000-entry league can't fan out into 10,000
LEAGUE_PAGE = 50
LEAGUE_PICKS_CONCURRENCY = 6

# One honest User-Agent for FPL, its auth server and football-data.org. The
# "Mozilla/5.0 (compatible; ...)" prefix is what the auth flow has always sent
# and is known to get through every login step. ESPN is the exception
# (_espn_ua in espn.py).
USER_AGENT = "Mozilla/5.0 (compatible; FPL-Helper/1.0)"


def _ua() -> Dict[str, str]:
    return {"User-Agent": USER_AGENT}


def _auth_headers_from(token: Optional[str]) -> Dict[str, str]:
    if not token:
        raise HTTPException(
            401, detail="Not authenticated. Please log in to view live data."
        )
    return {"X-Api-Authorization": token}


class FPLService:
    def __init__(self) -> None:
        self.public = httpx.AsyncClient(base_url=FPL_BASE, headers=_ua(), timeout=20.0)
        self.cache = AsyncCache()
        # position_ranks/transfer_ranks are pure functions of `boot`, which only
        # changes when the bootstrap cache actually refetches — cache by object
        # identity so repeated squad/live requests within the same 6h window don't
        # redo the same sort on every load.
        self._rank_cache_boot_id: Optional[int] = None
        self._rank_cache: Optional[Tuple[dict, dict]] = None
        self.espn = EspnService(self.public, self.cache)

    async def _get_json_auth(
        self, path: str, token: Optional[str], params: Optional[dict] = None
    ) -> Any:
        r = await self.public.get(
            path, params=params, headers=_auth_headers_from(token)
        )
        # FPL answers a bad or expired token with 401, and a valid one asking
        # for another manager's team with 403 (see token_rejection)
        if r.status_code == 401:
            raise HTTPException(
                401, detail="Your FPL session has expired. Please log in again."
            )
        if r.status_code == 403:
            raise HTTPException(
                403, detail="This FPL account doesn't manage that team."
            )
        r.raise_for_status()
        return r.json()

    async def close(self):
        await self.cache.close()
        await self.public.aclose()

    # ----------- low-level GET with polite backoff -----------
    async def _get_json(self, path: str, params: Optional[dict] = None) -> Any:
        attempt = 0
        while True:
            r = await self.public.get(path, params=params)
            if r.status_code == 429 or 500 <= r.status_code < 600:
                attempt += 1
                if attempt > 4:
                    r.raise_for_status()
                ra = r.headers.get("Retry-After")
                try:
                    delay = min(float(ra), 60) if ra else (0.6 * (2 ** (attempt - 1)))
                except ValueError:
                    delay = 0.6 * (2 ** (attempt - 1))
                await asyncio.sleep(delay)
                continue
            r.raise_for_status()
            return r.json()

    # ------------- cached helpers -------------
    async def bootstrap(self) -> Tuple[dict, str, float]:
        key = "bootstrap"
        return await self.cache.get_or_set(
            key,
            lambda: self._get_json("/bootstrap-static/"),
            TTL_BOOTSTRAP,
            SWR_BOOTSTRAP,
        )

    async def fixtures(self, gw: Optional[int]) -> Tuple[list, str, float]:
        key = f"fixtures:{gw or 'all'}"
        return await self.cache.get_or_set(
            key,
            lambda: self._get_json("/fixtures/", params={"event": gw} if gw else None),
            TTL_FIXTURES,
            SWR_FIXTURES,
        )

    async def event_fixtures(
        self, gw: int, ttl: float = TTL_PICKS, stale_ttl: float = SWR_PICKS
    ) -> Tuple[list, str, float]:
        # Same data as fixtures(gw), but on live_event's cadence: its BPS and
        # started/finished flags are what the points breakdown reads, and
        # fixtures(gw)'s day-long TTL would freeze them mid-matchday.
        key = f"fixtures-live:{gw}"
        return await self.cache.get_or_set(
            key,
            lambda: self._get_json("/fixtures/", params={"event": gw}),
            ttl,
            stale_ttl,
        )

    async def player_gw_points(
        self, boot: dict, player: dict, gw: int
    ) -> Tuple[dict, List[Tuple[str, float]]]:
        """One player's points breakdown for any GW, from the same live data
        the squad views use — so a past GW reads exactly as it did live."""
        try:
            live, live_status, live_age = await self.live_event(gw)
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:  # GW not started yet
                raise
            live, live_status, live_age = {"elements": []}, "miss", 0.0
        fixtures, fx_status, fx_age = await self.event_fixtures(gw)
        el = next((e for e in live["elements"] if e["id"] == player["id"]), None)
        short_names = {t["id"]: t.get("short_name") for t in boot["teams"]}
        body = {
            "gw": gw,
            "points": (el.get("stats") or {}).get("total_points") if el else None,
            "breakdown": points_breakdown(
                player["id"],
                (el or {}).get("explain") or [],
                player.get("team"),
                {fx["id"]: fx for fx in fixtures},
                short_names,
            ),
        }
        return body, [(live_status, live_age), (fx_status, fx_age)]

    async def fdr_grid(self, horizon: int) -> Tuple[dict, str, float]:
        key = f"fdr:{horizon}"

        async def _fetch():
            boot, _, _ = await self.bootstrap()
            events = boot["events"]
            teams = boot["teams"]
            team_names = {t["id"]: t for t in teams}

            base_event = upcoming_event(events)
            base_gw = base_event["id"] if base_event else 1
            gw_ids = list(range(base_gw, min(base_gw + horizon, 39)))

            fixtures, _, _ = await self.fixtures(None)
            # Team ratings published with the projections (team_model.py):
            # expected goals for each side, for the ticker's Attack/Defence views
            goals = fixture_goals(await self.projections_file(), events, base_gw)
            xg, league_xg = goals if goals else ({}, None)

            def model(fx: dict, home: bool) -> dict:
                pair = xg.get(fx["id"])
                if not pair:
                    return {}
                return {
                    "xg_for": pair[0 if home else 1],
                    "xg_against": pair[1 if home else 0],
                }

            grid: Dict[int, Dict[int, list]] = {
                t["id"]: {g: [] for g in gw_ids} for t in teams
            }
            for fx in fixtures:
                ev = fx.get("event")
                if ev not in gw_ids:
                    continue
                h, a = fx["team_h"], fx["team_a"]
                if h in grid:
                    grid[h][ev].append(
                        {
                            "opp": team_names.get(a, {}).get("short_name", "UNK"),
                            "home": True,
                            "difficulty": fx["team_h_difficulty"],
                            "kickoff": fx.get("kickoff_time"),
                            **model(fx, True),
                        }
                    )
                if a in grid:
                    grid[a][ev].append(
                        {
                            "opp": team_names.get(h, {}).get("short_name", "UNK"),
                            "home": False,
                            "difficulty": fx["team_a_difficulty"],
                            "kickoff": fx.get("kickoff_time"),
                            **model(fx, False),
                        }
                    )

            gw_meta = [
                {
                    "id": g,
                    "name": next(
                        (e["name"] for e in events if e["id"] == g), f"Gameweek {g}"
                    ),
                    "deadline": next(
                        (e["deadline_time"] for e in events if e["id"] == g), None
                    ),
                }
                for g in gw_ids
            ]

            team_rows = []
            for t in teams:
                tid = t["id"]
                gws = [grid[tid][g] for g in gw_ids]
                diffs = [f["difficulty"] for gw_fixtures in gws for f in gw_fixtures]
                fixture_count = len(diffs)
                avg_difficulty = (
                    round(sum(diffs) / fixture_count, 2) if fixture_count else None
                )
                team_rows.append(
                    {
                        "id": tid,
                        "name": t["name"],
                        "short_name": t["short_name"],
                        "code": t["code"],
                        "badge_url": f"https://resources.premierleague.com/premierleague/badges/50/t{t['code']}.png",
                        "gws": gws,
                        "avg_difficulty": avg_difficulty,
                        "fixture_count": fixture_count,
                    }
                )

            return {
                "base_gw": base_gw,
                "gws": gw_meta,
                "teams": team_rows,
                "league_xg": league_xg,
            }

        return await self.cache.get_or_set(key, _fetch, TTL_FDR, SWR_FDR)

    @staticmethod
    def _upcoming_by_team(
        boot: dict, fixtures: list, n_fixtures: int = 3
    ) -> Dict[int, List[dict]]:
        """Next n_fixtures per team (FixtureLite shape), from the current/next GW onward."""
        events = boot["events"]
        teams = {t["id"]: t for t in boot["teams"]}
        base_event = upcoming_event(events)
        base_gw = base_event["id"] if base_event else 1

        by_team: Dict[int, List[dict]] = defaultdict(list)
        for fx in fixtures:
            ev = fx.get("event")
            # finished: after GW38 there's no next GW, so the base is the
            # played-out last one, whose games aren't "upcoming"
            if ev is None or ev < base_gw or fx.get("finished"):
                continue
            h, a = fx["team_h"], fx["team_a"]
            if h in teams:
                by_team[h].append(
                    {
                        "event": ev,
                        "opp": teams.get(a, {}).get("short_name", "UNK"),
                        "home": True,
                        "difficulty": fx["team_h_difficulty"],
                        "kickoff": fx.get("kickoff_time"),
                    }
                )
            if a in teams:
                by_team[a].append(
                    {
                        "event": ev,
                        "opp": teams.get(h, {}).get("short_name", "UNK"),
                        "home": False,
                        "difficulty": fx["team_a_difficulty"],
                        "kickoff": fx.get("kickoff_time"),
                    }
                )

        for tid in by_team:
            by_team[tid].sort(key=lambda f: f.get("kickoff") or "")
            by_team[tid] = by_team[tid][:n_fixtures]

        return by_team

    async def player_pool(self) -> Tuple[dict, str, float]:
        key = "playerpool"

        async def _fetch():
            boot, _, _ = await self.bootstrap()
            fixtures_data, _, _ = await self.fixtures(None)
            teams = {t["id"]: t for t in boot["teams"]}
            upcoming = self._upcoming_by_team(boot, fixtures_data, 3)
            base_event = upcoming_event(boot["events"])
            gw = base_event["id"] if base_event else None
            horizon = (
                horizon_projections(
                    await self.projections_file(), boot["events"], gw, POOL_HORIZON
                )
                if gw
                else None
            )
            projections = (
                None if horizon is None else {el: p[0] for el, p in horizon.items()}
            )
            positions = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
            pos_ranks, transfer_ranks = self._cached_ranks(boot)
            now = datetime.now(timezone.utc)

            players = []
            for p in boot["elements"]:
                # status "u" = unavailable for the club they're listed under —
                # permanently transferred out, out on loan elsewhere, or a departed
                # free agent. FPL keeps them in bootstrap-static regardless, but
                # they can't meaningfully be drafted.
                if p.get("status") == "u":
                    continue
                t = teams.get(p.get("team", 0), {})
                team_code = t.get("code")
                is_gk = p.get("element_type") == 1
                suffix = "_1" if is_gk else ""
                shirt_url = (
                    f"https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_{team_code}{suffix}-220.webp"
                    if team_code
                    else None
                )
                full_name = (
                    f"{p.get('first_name', '')} {p.get('second_name', '')}".strip()
                )
                raw = {
                    "id": p["id"],
                    "code": p.get("code"),
                    "web_name": p.get("web_name"),
                    "full_name": full_name or None,
                    "team": p.get("team"),
                    "team_short": t.get("short_name"),
                    "position": positions.get(p.get("element_type")),
                    "now_cost": p.get("now_cost"),
                    "selected_by_percent": p.get("selected_by_percent"),
                    "status": p.get("status"),
                    "news": p.get("news") or None,
                    "ep_next": p.get("ep_next"),
                    "projected_pts": projected_points(p, projections),
                    # from `gw` on, for the planner's multi-GW sorts
                    "projected_gws": projected_horizon(p, horizon),
                    "total_points": p.get("total_points"),
                    "form": p.get("form"),
                    "penalties_order": p.get("penalties_order"),
                    "corners_order": p.get("corners_and_indirect_freekicks_order"),
                    "freekicks_order": p.get("direct_freekicks_order"),
                    "shirt_url": shirt_url,
                    "fixtures": upcoming.get(p.get("team"), []),
                    "ict_index": p.get("ict_index"),
                    "minutes": p.get("minutes"),
                    "points_per_game": p.get("points_per_game"),
                    "goals_scored": p.get("goals_scored"),
                    "assists": p.get("assists"),
                    "clean_sheets": p.get("clean_sheets"),
                    "saves": p.get("saves"),
                    "bonus": p.get("bonus"),
                    "expected_goals": p.get("expected_goals"),
                    "expected_assists": p.get("expected_assists"),
                    "expected_goal_involvements": p.get("expected_goal_involvements"),
                    "xgi_signal": xgi_signal(p),
                    "ranks": pos_ranks.get(p["id"]),
                    "transfer_rank": transfer_ranks.get(p["id"]),
                    # PlayerDetailModal's Market section (transfers + price)
                    "transfers_in_event": p.get("transfers_in_event"),
                    "transfers_out_event": p.get("transfers_out_event"),
                    "cost_change_start": p.get("cost_change_start"),
                    "cost_change_event": p.get("cost_change_event"),
                    "price_outlook": price_outlook(p, now),
                }
                players.append(
                    {
                        k: v
                        for k, v in raw.items()
                        if v is not None and v != "" and (v != [] or k == "fixtures")
                    }
                )

            team_rows = [
                {"id": t["id"], "name": t["name"], "short_name": t["short_name"]}
                for t in boot["teams"]
            ]

            return {
                "count": len(players),
                "teams": team_rows,
                "players": players,
                # the GW `fixtures` starts from and `projected_pts` is for
                "gw": gw,
                "season": season_label(boot.get("events", [])),
            }

        return await self.cache.get_or_set(key, _fetch, TTL_PLAYERS, SWR_PLAYERS)

    async def projections(self, events: list, gw: int) -> Optional[Dict[int, float]]:
        """The points model's projections for `gw` (gw_projections), or None
        when none usable are published — callers fall back to ep_next."""
        return gw_projections(await self.projections_file(), events, gw)

    async def projections_file(self) -> dict:
        """The published projections file as-is ({} when unavailable); read it
        through gw_projections/horizon_projections, which check it's usable."""

        async def _fetch():
            r = await self.public.get(PROJECTIONS_URL, follow_redirects=True)
            if r.status_code == 404:
                return {}  # nothing published yet; cached like any result
            r.raise_for_status()
            return r.json()

        try:
            proj, _, _ = await self.cache.get_or_set(
                "projections", _fetch, TTL_PROJECTIONS, SWR_PROJECTIONS
            )
        except (httpx.HTTPError, ValueError):
            # Optional data: never fail a squad request over it
            logger.warning("projections fetch failed", exc_info=True)
            return {}
        return proj

    async def track_record(self, entry_id: Optional[int]) -> Tuple[dict, str, float]:
        """The points model's record over this season's finished GWs (see
        track_record.py), plus — with an entry — the captain it would have
        picked from that entry's XI each GW against the entry's own."""
        boot, status, age = await self.bootstrap()
        events = boot.get("events") or []
        if not events:
            return {"season": None, "gws": []}, status, age
        season = int(events[0]["deadline_time"][:4])
        players = {p["id"]: p for p in boot["elements"]}
        positions = {el: p["element_type"] for el, p in players.items()}
        finished = [e for e in events if e.get("finished")]
        limit = asyncio.Semaphore(4)

        def named(row: Optional[dict]) -> Optional[dict]:
            if row:
                row["name"] = players.get(row["element"], {}).get("web_name", "Unknown")
            return row

        async def one(event: dict) -> Optional[dict]:
            gw = event["id"]
            async with limit:
                kept = await self.track_record_gw(
                    season, gw, bool(event.get("data_checked"))
                )
            if kept is None:
                return None
            rows = kept["rows"]
            summary = track_record.gw_summary(rows)
            if summary is None:
                return None
            out = {"gw": gw, "backfilled": kept["backfilled"], **summary}
            out["best_captain"] = named(track_record.best_captain(rows))
            if entry_id is not None:
                async with limit:
                    picks = await self.finished_picks(entry_id, gw)
                pick = track_record.captain_pick(rows, picks, positions)
                for row in (pick or {}).values():
                    named(row)
                out["captain"] = pick
            return out

        gws = [g for g in await asyncio.gather(*map(one, finished)) if g]
        return (
            {
                "season": season_label(events),
                "gws": gws,
            },
            status,
            age,
        )

    async def track_record_gw(
        self, season: int, gw: int, checked: bool
    ) -> Optional[dict]:
        """{"backfilled", "rows": {element: (projected, actual pts, minutes)}}
        for a finished GW, from the projections file built before it and its
        live data; None when no file was kept for that GW (GW1, or before
        files were kept). Cached as these rows only — the live file behind
        them is ~480 KB."""

        async def _fetch():
            r = await self.public.get(
                PROJECTIONS_GW_URL.format(season=season, gw=gw),
                follow_redirects=True,
            )
            if r.status_code == 404:
                return None
            r.raise_for_status()
            proj = r.json()
            live = await self._get_json(f"/event/{gw}/live/")
            rows = track_record.gw_rows(proj, live, gw)
            if rows is None:
                return None
            return {"backfilled": bool(proj.get("backfilled")), "rows": rows}

        key = f"trackgw:{season}:{gw}"
        ttl = TTL_TRACK if checked else TTL_TRACK_UNCHECKED
        kept, status, _ = await self.cache.get_or_set(key, _fetch, ttl, SWR_TRACK)
        if kept is None and status == "miss":
            # A missing file may just be late (or backfilled later): don't
            # keep "no file" for a day plus a week of stale-serving
            self.cache.set(key, None, TTL_TRACK_UNCHECKED, TTL_TRACK_UNCHECKED * 2)
        return kept

    async def finished_picks(self, entry_id: int, gw: int) -> List[dict]:
        """An entry's picks for a finished GW, trimmed to what the track
        record reads; [] when the entry has none (it joined later). Unlike
        picks() these never change, so they're kept as long as the GW rows."""

        async def _fetch():
            try:
                data = await self._get_json(f"/entry/{entry_id}/event/{gw}/picks/")
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    return []
                raise
            return [
                {
                    "element": p["element"],
                    "position": p["position"],
                    "is_captain": p.get("is_captain", False),
                }
                for p in data.get("picks") or []
            ]

        picks, _, _ = await self.cache.get_or_set(
            f"trackpicks:{entry_id}:{gw}", _fetch, TTL_TRACK, SWR_TRACK
        )
        return picks

    async def player_summary(self, player_id: int) -> Tuple[dict, str, float]:
        key = f"elsum:{player_id}"
        fetch = lambda: self._get_json(f"/element-summary/{player_id}/")
        return await self.cache.get_or_set(
            key, fetch, TTL_PLAYER_SUMMARY, SWR_PLAYER_SUMMARY
        )

    async def picks(
        self, entry_id: int, gw: int, *, no_cache: bool = False
    ) -> Tuple[dict, str, float]:
        key = f"picks:{entry_id}:{gw}"
        fetch = lambda: self._get_json(f"/entry/{entry_id}/event/{gw}/picks/")
        if no_cache:
            return await self.cache.refresh(key, fetch, TTL_PICKS, SWR_PICKS)
        return await self.cache.get_or_set(key, fetch, TTL_PICKS, SWR_PICKS)

    async def my_team(
        self, entry_id: int, *, token: Optional[str] = None, no_cache: bool = False
    ) -> Tuple[dict, str, float]:
        token_hash = hashlib.sha256((token or "").encode()).hexdigest()[:16]
        key = f"myteam:{entry_id}:{token_hash}"
        fetch = lambda: self._get_json_auth(f"/my-team/{entry_id}/", token)
        if no_cache:
            return await self.cache.refresh(key, fetch, TTL_MYTEAM, SWR_MYTEAM)
        return await self.cache.get_or_set(key, fetch, TTL_MYTEAM, SWR_MYTEAM)

    async def token_rejection(self, entry_id: int, token: str) -> Optional[str]:
        """Why FPL rejects this token for this entry's my_team, or None if it
        doesn't: "expired" (401) or "not_owner" (403 — a valid login viewing
        someone else's team). Cached like my_team itself, so the caller's own
        my_team read right after is free."""
        try:
            await self.my_team(entry_id, token=token)
        except HTTPException as e:
            if e.status_code == 401:
                return "expired"
            if e.status_code == 403:
                return "not_owner"
            raise
        return None

    async def entry(self, entry_id: int) -> Tuple[dict, str, float]:
        key = f"entry:{entry_id}"
        fetch = lambda: self._get_json(f"/entry/{entry_id}/")
        return await self.cache.get_or_set(key, fetch, TTL_ENTRY, SWR_ENTRY)

    async def entry_history(self, entry_id: int) -> Tuple[dict, str, float]:
        key = f"entryhist:{entry_id}"
        fetch = lambda: self._get_json(f"/entry/{entry_id}/history/")
        return await self.cache.get_or_set(key, fetch, TTL_ENTRY_HIST, SWR_ENTRY_HIST)

    async def entry_transfers(self, entry_id: int) -> Tuple[list, str, float]:
        key = f"entrytransfers:{entry_id}"
        fetch = lambda: self._get_json(f"/entry/{entry_id}/transfers/")
        return await self.cache.get_or_set(key, fetch, TTL_ENTRY_HIST, SWR_ENTRY_HIST)

    async def gw_fixtures(
        self, gw: Optional[int] = None
    ) -> tuple[dict, list[dict], int, bool]:
        """A GW's fixtures by kickoff (the upcoming GW when `gw` is None), its
        first fixture, and whether it's in progress (scores still moving)."""
        boot, _, _ = await self.bootstrap()
        events = boot["events"]
        if gw is None:
            ev = upcoming_event(events)
        else:
            ev = next((e for e in events if e["id"] == gw), None)
        if ev is None:
            raise HTTPException(status_code=404, detail="No such gameweek.")
        gw = ev["id"]
        in_progress = bool(ev.get("is_current")) and not ev.get("finished")
        if in_progress:
            # event_fixtures is on the live cadence; fixtures() caches for a day
            fixtures, _, _ = await self.event_fixtures(gw)
        else:
            fixtures, _, _ = await self.fixtures(gw)
        fixtures = [f for f in fixtures if f.get("kickoff_time")]
        fixtures.sort(key=lambda f: f["kickoff_time"])
        first = fixtures[0] if fixtures else {}
        return first, fixtures, gw, in_progress

    async def hot_news(self, days: int, limit: int) -> list[dict]:
        boot, _, _ = await self.bootstrap()
        teams = {t["id"]: t for t in boot["teams"]}
        played_gws = finished_gw_count(boot)
        out = []
        now = datetime.now(timezone.utc)
        for p in boot["elements"]:
            news = (p.get("news") or "").strip()
            if not news:
                continue
            added = p.get("news_added")
            # No timestamp (or an unparseable one) means we can't verify
            # this is actually recent — fail closed (hide) rather than open
            # (show), so months-old news can't pass itself off as current.
            recent = False
            if added:
                try:
                    dt = datetime.fromisoformat(added.replace("Z", "+00:00"))
                    recent = (now - dt).days <= days
                except Exception:
                    pass
            if not recent:
                continue
            t = teams.get(p["team"])
            team_code = t.get("code") if t else None
            out.append(
                {
                    "id": p["id"],
                    "name": p["web_name"],
                    "team": t["short_name"] if t else None,
                    "badge_url": f"https://resources.premierleague.com/premierleague/badges/50/t{team_code}.png"
                    if team_code
                    else None,
                    "position": p["element_type"],
                    "news": news,
                    "news_added": added,
                    "status": p["status"],
                    "start_probability": start_prob_from(p, played_gws),
                }
            )
        # simple relevance: injury/transfer news first, newest first within each
        pri = lambda n: (
            ("injury" in n["news"].lower()) or ("transfer" in n["news"].lower())
        )
        out.sort(key=lambda x: (pri(x), x["news_added"] or ""), reverse=True)
        return out[: max(1, limit)]

    async def standings_pl(self, token: str | None) -> dict:
        """
        Option A: real Premier League table via football-data.org (needs API key).
        Option B: stub data if no key (so the card still renders).
        """
        if token:
            r = await self.public.get(
                "https://api.football-data.org/v4/competitions/PL/standings",
                headers={"X-Auth-Token": token, **_ua()},
            )
            r.raise_for_status()
            logger.info("Fetched real PL standings from football-data.org")
            js = r.json()
            # shape to a compact table
            standing = next((s for s in js["standings"] if s["type"] == "TOTAL"), None)
            if not standing:
                raise HTTPException(
                    status_code=502,
                    detail="Unexpected standings shape from football-data.org",
                )
            table = standing["table"]

            # football-data.org rolls its "current season" pointer over to the
            # new season months before a ball is kicked, but the standings
            # table itself keeps showing the just-finished season's final
            # table (full playedGames counts) until matchday 1 is played. Flag
            # that case so the UI can label it instead of presenting a stale
            # table as if it were live.
            season_start = js.get("season", {}).get("startDate")
            is_previous_season_table = False
            if season_start:
                start_date = datetime.fromisoformat(season_start).replace(
                    tzinfo=timezone.utc
                )
                is_previous_season_table = datetime.now(timezone.utc) < start_date

            return {
                "source": "football-data.org",
                "season_start_date": season_start,
                "is_previous_season_table": is_previous_season_table,
                "rows": [
                    {
                        "pos": row["position"],
                        "team": row["team"]["shortName"] or row["team"]["name"],
                        "crest": row["team"].get("crest"),
                        "played": row["playedGames"],
                        "w": row["won"],
                        "d": row["draw"],
                        "l": row["lost"],
                        "gf": row["goalsFor"],
                        "ga": row["goalsAgainst"],
                        "pts": row["points"],
                    }
                    for row in table
                ],
            }
        # Fallback stub
        return {
            "source": "stub",
            "rows": [
                {
                    "pos": 1,
                    "team": "Man City",
                    "played": 18,
                    "w": 14,
                    "d": 2,
                    "l": 2,
                    "gf": 43,
                    "ga": 15,
                    "pts": 44,
                },
                {
                    "pos": 2,
                    "team": "Arsenal",
                    "played": 18,
                    "w": 13,
                    "d": 4,
                    "l": 1,
                    "gf": 38,
                    "ga": 12,
                    "pts": 43,
                },
                {
                    "pos": 3,
                    "team": "Liverpool",
                    "played": 18,
                    "w": 12,
                    "d": 5,
                    "l": 1,
                    "gf": 41,
                    "ga": 17,
                    "pts": 41,
                },
            ],
        }

    async def live_event(
        self, gw: int, ttl: float = TTL_PICKS, stale_ttl: float = SWR_PICKS
    ) -> Tuple[dict, str, float]:
        # ttl/stale_ttl are overridable so Live mode (genuinely time-sensitive
        # scoring) can poll tighter than a historical squad view of a finished
        # GW, which never needs to re-check this often.
        key = f"live:{gw}"
        return await self.cache.get_or_set(
            key,
            lambda: self._get_json(f"/event/{gw}/live/"),
            ttl,
            stale_ttl,
        )

    async def league_standings(self, league_id: int) -> Tuple[dict, str, float]:
        key = f"league:{league_id}"
        fetch = lambda: self._get_json(f"/leagues-classic/{league_id}/standings/")
        return await self.cache.get_or_set(key, fetch, TTL_LEAGUE, SWR_LEAGUE)

    async def league_picks(self, entry_id: int, gw: int) -> Optional[dict]:
        """A league rival's picks for a GW whose deadline has passed, or None
        if FPL has none (an entry created after the deadline)."""
        key = f"lpicks:{entry_id}:{gw}"
        fetch = lambda: self._get_json(f"/entry/{entry_id}/event/{gw}/picks/")
        try:
            data, _, _ = await self.cache.get_or_set(
                key, fetch, TTL_LEAGUE_PICKS, SWR_LEAGUE_PICKS
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise
        return data

    async def league_live(self, league_id: int) -> Tuple[dict, List[Tuple[str, float]]]:
        """A classic league's table with the current GW scored live (see
        mini_league.py), plus the (status, age) cache readings behind it for
        combine_cache — the standings and scoring data, not the rivals' picks,
        which don't change mid-GW."""
        boot, _, _ = await self.bootstrap()
        events = boot["events"]
        current = next((e for e in events if e.get("is_current")), None)
        standings, st_status, st_age = await self.league_standings(league_id)
        league = standings.get("league") or {}
        page = standings.get("standings") or {}
        rows = (page.get("results") or [])[:LEAGUE_PAGE]
        base = {
            "league": {
                "id": league.get("id", league_id),
                "name": league.get("name"),
                "start_event": league.get("start_event"),
                "truncated": bool(page.get("has_next")),
            },
        }
        if current is None:
            return (
                {**base, "available": False, "reason": "pre_season"},
                [(st_status, st_age)],
            )
        gw = current["id"]
        start_event = league.get("start_event")
        if start_event and start_event > gw:
            return (
                {**base, "available": False, "reason": "not_started"},
                [(st_status, st_age)],
            )

        live, lv_status, lv_age = await self.live_event(
            gw, ttl=TTL_MYTEAM, stale_ttl=SWR_MYTEAM
        )
        fixtures, fx_status, fx_age = await self.event_fixtures(
            gw, ttl=TTL_MYTEAM, stale_ttl=SWR_MYTEAM
        )
        sem = asyncio.Semaphore(LEAGUE_PICKS_CONCURRENCY)

        async def picks_for(entry_id: int) -> Optional[dict]:
            async with sem:
                try:
                    return await self.league_picks(entry_id, gw)
                except httpx.HTTPError:
                    # One rival FPL won't serve shouldn't sink the table
                    logger.warning("league picks failed for entry %s", entry_id)
                    return None

        all_picks = await asyncio.gather(*(picks_for(r["entry"]) for r in rows))

        live_points = {
            e["id"]: (e.get("stats") or {}).get("total_points", 0)
            for e in live.get("elements") or []
        }
        minutes = {
            e["id"]: (e.get("stats") or {}).get("minutes", 0)
            for e in live.get("elements") or []
        }
        bonus = provisional_bonus(fixtures)
        elements = boot["elements"]
        teams = {p["id"]: p["team"] for p in elements}
        positions = {p["id"]: p["element_type"] for p in elements}
        names = {p["id"]: p["web_name"] for p in elements}
        states = mini_league.fixture_states(fixtures)
        table = [
            mini_league.live_entry(
                row,
                picks,
                gw=gw,
                start_event=start_event,
                live_points=live_points,
                bonus=bonus,
                minutes=minutes,
                teams=teams,
                positions=positions,
                names=names,
                states=states,
            )
            if picks
            else mini_league.unscored_entry(row)
            for row, picks in zip(rows, all_picks)
        ]
        picked = {p["element"] for pk in all_picks if pk for p in pk.get("picks") or []}
        players = mini_league.player_summaries(
            picked,
            players={p["id"]: p for p in elements},
            live_points=live_points,
            bonus=bonus,
            short_names={t["id"]: t["short_name"] for t in boot["teams"]},
            team_codes={t["id"]: t["code"] for t in boot["teams"]},
            fixtures=fixtures,
        )
        return (
            {
                **base,
                "available": True,
                "gw": gw,
                "finished": bool(current.get("finished")),
                "bonus_provisional": bool(bonus),
                "matches": mini_league.match_progress(fixtures),
                "entries": mini_league.rank_table(table),
                "players": players,
            },
            [(st_status, st_age), (lv_status, lv_age), (fx_status, fx_age)],
        )

    def _cached_ranks(self, boot: dict) -> Tuple[dict, dict]:
        boot_id = id(boot)
        if self._rank_cache_boot_id != boot_id:
            self._rank_cache = (
                position_ranks(boot),
                transfer_ranks(boot),
            )
            self._rank_cache_boot_id = boot_id
        return self._rank_cache

    def enrich_picks(
        self,
        picks: dict,
        boot: dict,
        fixtures: list,
        live: dict,
        projections: Optional[Dict[int, float]] = None,
        live_fixtures: Optional[list] = None,
    ) -> Tuple[List[dict], Optional[int], Optional[int]]:
        # live_fixtures: the fixtures of the GW `live` belongs to, which can
        # differ from `fixtures` (the GW ahead, between gameweeks). Without
        # them there's no points breakdown.
        live_elements = {e["id"]: e for e in (live.get("elements") or [])}
        live_points = {
            el: (e.get("stats") or {}).get("total_points", 0)
            for el, e in live_elements.items()
        }

        played_gws = finished_gw_count(boot)

        players = {p["id"]: p for p in boot["elements"]}
        teams = {t["id"]: t for t in boot["teams"]}
        pos_ranks, transfer_ranks = self._cached_ranks(boot)
        now = datetime.now(timezone.utc)

        fdr_by_team: Dict[int, list] = {}
        for fx in fixtures:
            h, a = fx["team_h"], fx["team_a"]
            fdr_by_team.setdefault(h, []).append(
                {
                    "opp": teams.get(a, {}).get("short_name", "UNK"),
                    "home": True,
                    "difficulty": fx["team_h_difficulty"],
                    "kickoff": fx["kickoff_time"],
                }
            )
            fdr_by_team.setdefault(a, []).append(
                {
                    "opp": teams.get(h, {}).get("short_name", "UNK"),
                    "home": False,
                    "difficulty": fx["team_a_difficulty"],
                    "kickoff": fx["kickoff_time"],
                }
            )

        live_fixtures_by_id = {fx["id"]: fx for fx in live_fixtures or []}
        short_names = {tid: t.get("short_name") for tid, t in teams.items()}

        enriched = []
        for pick in picks.get("picks", []):
            el = pick["element"]
            p = players.get(el, {})
            live_el = live_elements.get(el)
            t = teams.get(p.get("team", 0), {})
            team_fixtures = fdr_by_team.get(p.get("team", 0), [])
            fdr = team_fixtures[0] if team_fixtures else None
            team_code = t.get("code")
            is_gk = p.get("element_type") == 1
            suffix = "_1" if is_gk else ""
            shirt_url = (
                f"https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_{team_code}{suffix}-220.webp"
                if team_code
                else None
            )
            enriched.append(
                {
                    "element": el,
                    "name": p.get("web_name"),
                    "team": t.get("short_name"),
                    "team_id": p.get("team"),
                    "position": p.get("element_type"),  # 1=GK, 2=DEF, 3=MID, 4=FWD
                    "price": p.get("now_cost"),  # 0.1m units (125 = £12.5m)
                    "status": p.get("status"),  # "a", "d", "i", "s", "n"
                    "news": p.get("news"),
                    "total_points": p.get("total_points"),
                    "gw_points": live_points.get(el),
                    "gw_breakdown": (
                        points_breakdown(
                            el,
                            live_el.get("explain") or [],
                            p.get("team"),
                            live_fixtures_by_id,
                            short_names,
                        )
                        if live_el is not None and live_fixtures is not None
                        else None
                    ),
                    "selected_by_percent": p.get("selected_by_percent"),
                    "start_probability": start_prob_from(p, played_gws),
                    "form": p.get("form"),
                    "ict_index": p.get("ict_index"),
                    "minutes": p.get("minutes"),
                    "ep_next": p.get("ep_next"),
                    "projected_pts": projected_points(p, projections),
                    "points_per_game": p.get("points_per_game"),
                    "goals_scored": p.get("goals_scored"),
                    "assists": p.get("assists"),
                    "clean_sheets": p.get("clean_sheets"),
                    "saves": p.get("saves"),
                    "bonus": p.get("bonus"),
                    "expected_goals": p.get("expected_goals"),
                    "expected_assists": p.get("expected_assists"),
                    "expected_goal_involvements": p.get("expected_goal_involvements"),
                    "xgi_signal": xgi_signal(p),
                    "transfers_in_event": p.get("transfers_in_event"),
                    "transfers_out_event": p.get("transfers_out_event"),
                    "cost_change_start": p.get("cost_change_start"),  # 0.1m units
                    "is_captain": pick.get("is_captain"),
                    "is_vice_captain": pick.get("is_vice_captain"),
                    "fixture": fdr,
                    "has_dgw": len(team_fixtures) > 1,
                    "fixtures": team_fixtures,
                    "slot": pick.get(
                        "position"
                    ),  # squad slot 1-15 (starting 1-11, bench 12-15)
                    "multiplier": pick.get("multiplier"),  # 2 if captain, 1 otherwise
                    "shirt_url": shirt_url,
                    "cost_change_event": p.get("cost_change_event"),
                    "price_outlook": price_outlook(p, now),
                    "transfer_rank": transfer_ranks.get(el),
                    "ranks": pos_ranks.get(el),
                }
            )

        eh = picks.get("entry_history") or {}
        return enriched, eh.get("value"), eh.get("bank")

    async def transfer_suggestions(
        self, entry_id: int, top_n: int = 3, *, token: Optional[str] = None
    ) -> Tuple[dict, List[Tuple[str, float]], int]:
        boot, boot_status, boot_age = await self.bootstrap()
        played_gws = finished_gw_count(boot)
        events = boot["events"]
        current_gw, next_gw = current_and_next_gw(events)

        # Prefer my_team when a token is available — it's auth-gated but (1)
        # already reflects the drafted GW1 squad before picks exist for
        # anyone (unlocks suggestions pre-season, matching how Live mode
        # already sources from my_team) and (2) reflects transfers made
        # since the last picks snapshot, so suggestions don't go stale right
        # after a Live-mode transfer. Falls back to picks (no auth required)
        # if there's no token, or the token is rejected.
        picks_list: List[dict] = []
        bank = 0
        reading_status: Optional[str] = None
        reading_age: Optional[float] = None

        if token:
            try:
                my_team_data, mt_status, mt_age = await self.my_team(
                    entry_id, token=token
                )
                picks_list = my_team_data.get("picks", [])
                bank = (my_team_data.get("transfers") or {}).get("bank", 0)
                reading_status, reading_age = mt_status, mt_age
            except HTTPException as e:
                # _get_json_auth turns FPL's 401/403 into an HTTPException
                if e.status_code not in (401, 403):
                    raise
                token = None  # rejected token — fall through to picks below

        if reading_status is None:
            picks_result = await self.picks_with_fallback(entry_id, next_gw, current_gw)
            if picks_result is None:
                status = season_status(events)
                if status != "pre_season":
                    raise HTTPException(404, detail="No picks found for this entry.")
                # Pre-season, no token: no picks exist for anyone yet —
                # nothing to base suggestions on, so return an empty (not
                # error) response. No short-lived fetch happened (picks
                # 404s for everyone pre-season) — bootstrap is the only
                # signal available, even though it's normally excluded as
                # long-lived.
                return (
                    {
                        "entry_id": entry_id,
                        "bank": 0,
                        "suggestions": [],
                        "season_status": status,
                    },
                    [(boot_status, boot_age)],
                    TTL_PICKS,
                )
            picks_data, used_gw, _, reading_status, reading_age = picks_result
            picks_data = await self.reverted_picks(entry_id, picks_data, used_gw)
            picks_list = picks_data.get("picks", [])
            bank = (picks_data.get("entry_history") or {}).get("bank", 0)

        ttl_used = TTL_MYTEAM if token else TTL_PICKS

        players_dict = {p["id"]: p for p in boot["elements"]}
        owned_ids: set = {p["element"] for p in picks_list}
        # Each owned player with what selling them actually returns: FPL keeps
        # half of any price rise, so my_team's selling_price can be below
        # now_cost. Public picks don't carry it, so that path falls back to
        # now_cost (can overstate the budget for risen players).
        owned_by_pos: Dict[int, List[Tuple[dict, int]]] = {}
        club_counts: Dict[int, int] = defaultdict(int)
        for pick in picks_list:
            pl = players_dict.get(pick["element"])
            if not pl:
                continue
            sell = pick.get("selling_price") or pl.get("now_cost", 0)
            owned_by_pos.setdefault(pl.get("element_type", 4), []).append((pl, sell))
            club_counts[pl.get("team", 0)] += 1

        # Suggestions are for the next transfer, so score against the upcoming
        # GW's fixtures even when the squad itself came from current-GW picks.
        fixtures_data, _, _ = await self.fixtures(next_gw)
        teams = {t["id"]: t for t in boot["teams"]}
        fdr_by_team: Dict[int, list] = {}
        for fx in fixtures_data:
            h, a = fx["team_h"], fx["team_a"]
            fdr_by_team.setdefault(h, []).append(
                {
                    "opp": teams.get(a, {}).get("short_name", "UNK"),
                    "home": True,
                    "difficulty": fx["team_h_difficulty"],
                    "kickoff": fx.get("kickoff_time"),
                }
            )
            fdr_by_team.setdefault(a, []).append(
                {
                    "opp": teams.get(h, {}).get("short_name", "UNK"),
                    "home": False,
                    "difficulty": fx["team_a_difficulty"],
                    "kickoff": fx.get("kickoff_time"),
                }
            )

        suggestions = []
        for pos in [1, 2, 3, 4]:
            owned_here = owned_by_pos.get(pos, [])
            if not owned_here:
                continue

            buyable = [
                p
                for p in boot["elements"]
                if p["id"] not in owned_ids
                and p.get("element_type") == pos
                and (p.get("minutes") or 0) > 0
                # "u" = left the club; can't be bought (player_pool drops them too)
                and p.get("status") != "u"
                and fdr_by_team.get(p.get("team", 0))
            ]
            if not buyable:
                continue

            # A suggestion is a sell->buy pair: it has to beat the specific
            # owned player it replaces, be affordable from *that* player's
            # sale, and keep the squad within 3 per club. Score owned and
            # buyable players against one shared pool — score_player
            # normalises within the pool it's given, so separate pools would
            # put the two sides on different scales. Same rules as the
            # season simulation in backend/scripts/backtest_transfers.py.
            pool = [pl for pl, _ in owned_here] + buyable
            factors = {
                p["id"]: score_factors(p, fdr_by_team, pool, played_gws) for p in pool
            }
            score = {pid: prod(f.values()) if f else 0.0 for pid, f in factors.items()}
            best: Dict[int, Tuple[float, dict, dict, int]] = {}
            for owned, sell in owned_here:
                for c in buyable:
                    if c.get("now_cost", 0) > bank + sell:
                        continue
                    if (
                        c.get("team") != owned.get("team")
                        and club_counts[c.get("team", 0)] >= MAX_PER_CLUB
                    ):
                        continue
                    gain = score[c["id"]] - score[owned["id"]]
                    if gain <= 0:
                        continue
                    # Keep each buy once, paired with the sale it improves most
                    if c["id"] not in best or gain > best[c["id"]][0]:
                        best[c["id"]] = (gain, c, owned, sell)
            if not best:
                continue
            ranked = sorted(best.values(), key=lambda x: x[0], reverse=True)

            shaped = []
            for gain, p, owned, sell in ranked[:top_n]:
                t = teams.get(p.get("team", 0), {})
                team_code = t.get("code")
                suffix = "_1" if pos == 1 else ""
                shirt_url = (
                    f"https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_{team_code}{suffix}-220.webp"
                    if team_code
                    else None
                )
                team_fixtures = fdr_by_team.get(p.get("team", 0), [])
                driver = gain_driver(factors[p["id"]], factors[owned["id"]])
                # ep_next already covers both DGW fixtures, so there the
                # double gameweek surfaces as a form (base) gap, not a dgw term
                owned_fixtures = fdr_by_team.get(owned.get("team", 0), [])
                if driver == "form" and len(team_fixtures) > len(owned_fixtures) > 0:
                    driver = "dgw"
                shaped.append(
                    {
                        "element": p["id"],
                        "name": p.get("web_name"),
                        "team": t.get("short_name"),
                        "price": p.get("now_cost"),
                        "ep_next": p.get("ep_next"),
                        "form": p.get("form"),
                        "score": round(score[p["id"]], 4),
                        "gain": round(gain, 4),
                        "driver": driver,
                        "start_probability": start_prob_from(p, played_gws),
                        "selected_by_percent": p.get("selected_by_percent"),
                        "fixture": team_fixtures[0] if team_fixtures else None,
                        "has_dgw": len(team_fixtures) > 1,
                        "shirt_url": shirt_url,
                        "replaces": {
                            "element": owned["id"],
                            "name": owned.get("web_name"),
                            "sell_price": sell,
                            "ep_next": owned.get("ep_next"),
                            "start_probability": start_prob_from(owned, played_gws),
                        },
                    }
                )

            suggestions.append(
                {
                    "position": pos,
                    "budget": bank + max(sell for _, sell in owned_here),
                    "players": shaped,
                }
            )

        # Bootstrap (6h/12h TTL) is excluded from the reading set — it's
        # long-lived like /squad and /live exclude fixtures/entry, and
        # including it would make the badge pessimistic without being useful.
        return (
            {"entry_id": entry_id, "bank": bank, "suggestions": suggestions},
            [(reading_status, reading_age)],
            ttl_used,
        )

    async def reverted_picks(self, entry_id: int, picks_data: dict, gw: int) -> dict:
        """The picks to plan transfers from (planner.free_hit_reverts_to):
        unchanged, or the earlier GW's when a Free Hit reverts, unless they
        can't be had."""
        revert_gw = free_hit_reverts_to(picks_data, gw)
        if revert_gw is None:
            return picks_data
        try:
            prev, _, _ = await self.picks(entry_id, revert_gw)
        except httpx.HTTPStatusError:
            return picks_data
        return prev

    async def picks_with_fallback(
        self, entry_id: int, next_gw: int, current_gw: int
    ) -> Optional[Tuple[dict, int, str, str, float]]:
        """Try next GW; if 404, fall back to current GW. Return (picks, used_gw, label, cache_status, age).

        Returns None when both GWs 404 — the caller decides whether that means
        pre-season (no picks exist yet) or a genuine error.
        """
        for gw, label in ((next_gw, "next"), (current_gw, "current")):
            try:
                data, status, age = await self.picks(entry_id, gw)
                return data, gw, label, status, age
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    continue
                if e.response.status_code == 403:
                    raise HTTPException(
                        403,
                        detail="Team is private; make it public or log in with cookies.",
                    )
                raise
        return None
