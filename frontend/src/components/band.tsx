import type { ReactNode } from "react";
import { Link } from "react-router";
import { formatCompact, formatCount } from "@/lib/format";
import { cn } from "@/lib/utils";

export type BandTone = "pages" | "records" | "waiting" | "attention" | "failed" | "neutral";

const FIELDS: Record<BandTone, string> = {
  pages: "bg-cerulean field-ink",
  records: "bg-wheat field-ink",
  waiting: "bg-steel field-ink",
  attention: "bg-sand field-ink",
  failed: "bg-salmon field-ink",
  neutral: "bg-lift text-fg",
};

export interface BandPart {
  key: string;
  tone: BandTone;
  value: number;
  label: string;
  detail?: ReactNode;
  to?: string;
}

/**
 * Amounts side by side in one unbroken band, a flat field each. With `share`, a field is as wide as its part of the whole, but never too
 * narrow for its words. Without it, all are alike.
 */
export function Band({ parts, share, className, label }: { parts: BandPart[]; share?: boolean; className?: string; label: string }) {
  const empty = parts.every((part) => part.value === 0);
  return (
    <dl aria-label={label} className={cn("overflow-hidden rounded-lg", share ? "flex flex-wrap" : "grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5", className)}>
      {parts.map((part, index) => {
        const content = (
          <>
            <dt className="text-sm font-medium">{part.label}</dt>
            <dd className="figure text-2xl leading-none" title={formatCount(part.value)}>
              {formatCompact(part.value)}
            </dd>
            {part.detail ? <dd className="pt-1 text-sm leading-snug">{part.detail}</dd> : null}
          </>
        );
        const look = cn("relative flex min-w-0 flex-col gap-1.5 px-4 py-3.5 lg:px-5 lg:py-4", FIELDS[part.tone], !share && index === parts.length - 1 && parts.length % 2 === 1 && "max-sm:col-span-2");
        const size = share ? { flexGrow: empty ? 1 : Math.max(part.value, 0.001), flexBasis: "8.5rem" } : undefined;
        return part.to ? (
          <div key={part.key} className={look} style={size}>
            {content}
            <Link to={part.to} className="absolute inset-0 transition-colors duration-150 hover:bg-ink/8 focus-visible:-outline-offset-4" aria-label={`${formatCount(part.value)} ${part.label.toLowerCase()}`} />
          </div>
        ) : (
          <div key={part.key} className={look} style={size}>
            {content}
          </div>
        );
      })}
    </dl>
  );
}

/** The same band without words, for a table row that already lists the numbers. */
export function ThinBand({ parts, className }: { parts: Pick<BandPart, "key" | "tone" | "value">[]; className?: string }) {
  const filled = parts.filter((part) => part.value > 0);
  return (
    <div aria-hidden className={cn("flex h-1.5 overflow-hidden rounded-full bg-lift", className)}>
      {filled.map((part) => (
        <span key={part.key} className={cn("min-w-1", FIELDS[part.tone])} style={{ flexGrow: part.value, flexBasis: 0 }} />
      ))}
    </div>
  );
}
