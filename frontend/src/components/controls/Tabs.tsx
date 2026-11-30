import * as React from "react";

export type TabOption<T extends string> = { label: string; value: T };

/**
 * Underlined section tabs — for switching what a panel shows. Deliberately
 * unlike <Segmented> (filled pill), which switches a mode or setting: the
 * dashboard has both (Squad/Live in the header, this in the right panel)
 * and two identical pill controls read as one confusing system.
 *
 * ARIA tabs pattern; `children` is the selected tab's panel.
 */
export function Tabs<T extends string>({
  value,
  onChange,
  options,
  ariaLabel,
  idBase,
  panelClassName,
  children,
}: {
  value: T;
  onChange: (v: T) => void;
  options: TabOption<T>[];
  ariaLabel: string;
  idBase: string;
  panelClassName?: string;
  children: React.ReactNode;
}) {
  const refs = React.useRef<(HTMLButtonElement | null)[]>([]);
  const idx = Math.max(
    0,
    options.findIndex((o) => o.value === value),
  );

  const onKeyDown = (e: React.KeyboardEvent) => {
    const n = options.length;
    const j =
      e.key === "ArrowRight"
        ? (idx + 1) % n
        : e.key === "ArrowLeft"
          ? (idx - 1 + n) % n
          : e.key === "Home"
            ? 0
            : e.key === "End"
              ? n - 1
              : null;
    if (j === null) return;
    e.preventDefault();
    onChange(options[j].value);
    refs.current[j]?.focus();
  };

  return (
    <>
      <div role="tablist" aria-label={ariaLabel} className="flex border-b border-border" onKeyDown={onKeyDown}>
        {options.map((opt, i) => {
          const active = opt.value === value;
          return (
            <button
              key={opt.value}
              ref={(el) => {
                refs.current[i] = el;
              }}
              type="button"
              role="tab"
              id={`${idBase}-tab-${opt.value}`}
              aria-selected={active}
              aria-controls={active ? `${idBase}-panel-${opt.value}` : undefined}
              tabIndex={active ? 0 : -1}
              onClick={() => onChange(opt.value)}
              className={[
                "-mb-px min-h-11 flex-1 cursor-pointer border-b-2 px-3 text-sm transition",
                "rounded-t-md focus:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
                active
                  ? "border-primary font-semibold text-primary-strong"
                  : "border-transparent text-muted-foreground hover:border-border hover:text-foreground",
              ].join(" ")}
            >
              {opt.label}
            </button>
          );
        })}
      </div>
      <div
        role="tabpanel"
        id={`${idBase}-panel-${value}`}
        aria-labelledby={`${idBase}-tab-${value}`}
        className={panelClassName}
      >
        {children}
      </div>
    </>
  );
}

export default Tabs;
