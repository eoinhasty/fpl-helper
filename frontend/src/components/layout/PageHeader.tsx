import * as React from "react";

/**
 * Title band for every route except the dashboard — the same full-width,
 * bordered strip as the dashboard's status bar, so moving between pages
 * keeps one structure: TopNav, then a band with what this page is on the
 * left and its controls on the right.
 */
export default function PageHeader({
  title,
  description,
  above,
  below,
  actions,
  maxWidthPx = 1400,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  /** Small line above the title, e.g. a back link */
  above?: React.ReactNode;
  /** Status line under the title */
  below?: React.ReactNode;
  /** Page-level controls, right-aligned on lg+ and wrapped under the title below it */
  actions?: React.ReactNode;
  maxWidthPx?: number;
}) {
  return (
    <div className="border-b border-border bg-background/80">
      <div
        className="mx-auto flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:gap-6"
        style={{ maxWidth: maxWidthPx }}
      >
        <div className="min-w-0">
          {above}
          <h1 className="text-lg leading-tight font-semibold text-foreground">{title}</h1>
          {description && <p className="mt-1 max-w-3xl text-sm text-muted-foreground">{description}</p>}
          {below}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
    </div>
  );
}
