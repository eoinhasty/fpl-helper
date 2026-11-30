// components/ui/DataCard.tsx
import { Skeleton } from "./Skeleton";

export default function DataCard({
  title,
  loading,
  error,
  empty,
  emptyMessage,
  children,
  right,
  notice,
  loadingContent,
  tone,
}: {
  title: string;
  loading?: boolean;
  error?: string | null;
  empty?: boolean;
  emptyMessage?: React.ReactNode;
  right?: React.ReactNode;
  /** Shown under the title in every state, unlike children */
  notice?: React.ReactNode;
  /** Replaces the generic skeleton, for cards whose content has a distinct shape */
  loadingContent?: React.ReactNode;
  /**
   * Visual weight, so a stack of cards shows which one needs looking at:
   * "attention" for something the manager should act on, "quiet" for a card
   * with nothing to show. Defaults to quiet while `empty`, else normal.
   */
  tone?: "default" | "attention" | "quiet";
  children?: React.ReactNode;
}) {
  const t = tone ?? (empty && !loading && !error ? "quiet" : "default");
  // Not <Card>: its bg/shadow would fight these overrides in the cascade
  const chrome = {
    default: "border-border bg-card p-4 shadow-card",
    attention: "border-warning/60 bg-card p-4 shadow-card ring-1 ring-warning/25",
    quiet: "border-border bg-card/40 px-4 py-3",
  }[t];
  return (
    <div className={`rounded-2xl border ${chrome}`} data-tone={t}>
      <div className={`${t === "quiet" ? "mb-1" : "mb-2"} flex items-center justify-between gap-2`}>
        <div className={`text-sm font-semibold ${t === "quiet" ? "text-muted-foreground" : "text-foreground"}`}>
          {title}
        </div>
        {right}
      </div>
      {notice}
      {error && <div className="text-sm text-destructive">{error}</div>}
      {loading &&
        !error &&
        (loadingContent ?? (
          <div className="mt-1 space-y-2">
            <Skeleton className="h-3 w-3/4" />
            <Skeleton className="h-3 w-full" />
            <Skeleton className="h-3 w-5/6" />
            <Skeleton className="h-3 w-2/3" />
          </div>
        ))}
      {!loading && !error && empty && <div className="text-sm text-muted-foreground">{emptyMessage ?? "No data."}</div>}
      {!loading && !error && !empty && children}
    </div>
  );
}
