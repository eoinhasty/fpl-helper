import * as React from "react";
import { Tabs } from "../controls/Tabs";
import CaptaincyCard from "./CaptaincyCard";
import FootballFixturesCard from "./FootballFixturesCard";
import HealthCard from "./HealthCard";
import HotNewsCard from "./HotNewsCard";
import InternationalDutyCard from "./InternationalDutyCard";
import NextMatchCard from "./NextMatchCard";
import StandingsCard from "./StandingsCard";
import type { Player } from "../../lib/types";

type Tab = "squad" | "football";

export default function RightPanel({
  entry,
  players,
  loading,
  error,
  isHistorical,
  lockedGw,
  gw,
}: {
  entry?: number | "";
  players?: Player[] | null;
  loading?: boolean;
  error?: string | null;
  isHistorical?: boolean;
  /** Set while the shown GW is past its deadline but unfinished */
  lockedGw?: number;
  /** The GW the dashboard is showing; the fixtures card follows it */
  gw?: number;
}) {
  const [tab, setTab] = React.useState<Tab>("squad");

  return (
    <div className="space-y-4">
      <Tabs<Tab>
        value={tab}
        onChange={setTab}
        idBase="right-panel"
        ariaLabel="Right panel sections"
        panelClassName="space-y-4"
        options={[
          { label: "My team", value: "squad" },
          { label: "Football", value: "football" },
        ]}
      >
        {tab === "squad" ? (
          <>
            <CaptaincyCard
              entry={entry}
              players={players}
              loading={loading}
              error={error}
              isHistorical={isHistorical}
              lockedGw={lockedGw}
            />
            <HealthCard entry={entry} players={players} loading={loading} error={error} isHistorical={isHistorical} />
            <InternationalDutyCard players={players} squadLoading={loading} />
            <HotNewsCard />
          </>
        ) : (
          <>
            <NextMatchCard players={players} gw={gw} live={gw != null && gw === lockedGw} />
            <StandingsCard />
            <FootballFixturesCard />
          </>
        )}
      </Tabs>
    </div>
  );
}
