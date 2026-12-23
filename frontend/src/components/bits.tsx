import { CircleAlertIcon, ExternalLinkIcon, TriangleAlertIcon } from "lucide-react";
import { useEffect, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorText } from "@/lib/api";
import { formatCount, plural } from "@/lib/format";
import { safeHttpUrl, shortUrl } from "@/lib/url";
import { cn } from "@/lib/utils";

/** `heading` replaces the visible title when the page has something better to say than its own name. */
export function PageHeader({ title, heading, children, note }: { title: string; heading?: ReactNode; children?: ReactNode; note?: ReactNode }) {
  useEffect(() => {
    document.title = `${title} | Omniscrape`;
  }, [title]);
  return (
    <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4 pb-7">
      <div className="min-w-0 space-y-2">
        <h1 className="text-2xl break-words">{heading ?? title}</h1>
        {note ? <div className="max-w-[72ch] text-fg-2">{note}</div> : null}
      </div>
      {children ? <div className="flex flex-wrap items-center gap-2">{children}</div> : null}
    </header>
  );
}

export function SectionTitle({ children, aside, className }: { children: ReactNode; aside?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 pb-3", className)}>
      <h2 className="text-xl">{children}</h2>
      {aside ? <div className="text-sm text-fg-2">{aside}</div> : null}
    </div>
  );
}

export function EmptyState({ title, children, action, className }: { title: string; children?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("max-w-[60ch] space-y-1 py-8", className)}>
      <p className="font-display text-xl font-medium">{title}</p>
      {children ? <div className="text-fg-2">{children}</div> : null}
      {action ? <div className="flex flex-wrap gap-2 pt-3">{action}</div> : null}
    </div>
  );
}

export function ErrorNote({ error, onRetry, className }: { error: unknown; onRetry?: () => void; className?: string }) {
  return (
    <div role="alert" className={cn("flex flex-wrap items-start gap-x-3 gap-y-2 border-l-2 border-bad py-1 pl-3", className)}>
      <CircleAlertIcon className="mt-0.5 size-4 shrink-0 text-bad" aria-hidden />
      <p className="min-w-0 flex-1 break-words">{typeof error === "string" ? error : errorText(error)}</p>
      {onRetry ? (
        <Button variant="outline" size="xs" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  );
}

export function WarningNote({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn("flex items-start gap-2.5 border-l-2 border-warn py-1 pl-3", className)}>
      <TriangleAlertIcon className="mt-0.5 size-4 shrink-0 text-warn" aria-label="Warning" />
      <div className="min-w-0 flex-1 break-words">{children}</div>
    </div>
  );
}

export function LoadingRows({ rows = 5, className }: { rows?: number; className?: string }) {
  return (
    <div className={cn("space-y-3 py-3", className)} role="status" aria-label="Loading">
      {Array.from({ length: rows }, (_, index) => (
        <Skeleton key={index} className="h-5" style={{ width: `${92 - ((index * 13) % 40)}%` }} />
      ))}
    </div>
  );
}

/** Links only plain http(s) addresses. Anything else, such as `javascript:`, stays text. */
export function ExtLink({ url, children, className, full }: { url: string; children?: ReactNode; className?: string; full?: boolean }) {
  const href = safeHttpUrl(url);
  const text = children ?? (full ? url : shortUrl(url));
  if (!href) return <span className={cn("break-all", className)}>{children ?? url}</span>;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={cn("link break-all", className)} title={url}>
      {text}
      <ExternalLinkIcon className="ml-1 inline size-3 align-baseline opacity-70" aria-label="(opens in a new tab)" />
    </a>
  );
}

/** "addresses" -> "address", "entries" -> "entry", "jobs" -> "job" */
const one = (noun: string) => (noun.endsWith("ies") ? `${noun.slice(0, -3)}y` : noun.endsWith("sses") ? noun.slice(0, -2) : noun.slice(0, -1));

export function Pager({ total, limit, offset, onChange, noun = "rows" }: { total: number; limit: number; offset: number; onChange: (offset: number) => void; noun?: string }) {
  if (total <= limit && offset === 0) return total ? <p className="py-3 text-sm text-fg-2">{plural(total, one(noun), noun)}</p> : null;
  const last = Math.min(offset + limit, total);
  return (
    <nav className="flex flex-wrap items-center justify-between gap-3 py-3" aria-label="Pages">
      <p className="text-sm text-fg-2 tabular-nums">
        {formatCount(Math.min(offset + 1, total))} to {formatCount(last)} of {formatCount(total)} {noun}
      </p>
      <div className="flex gap-2">
        <Button variant="outline" size="sm" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>
          Previous
        </Button>
        <Button variant="outline" size="sm" disabled={last >= total} onClick={() => onChange(offset + limit)}>
          Next
        </Button>
      </div>
    </nav>
  );
}

/** Label, control, then the hint or the problem. */
export function Field({ id, label, hint, error, children, className }: { id: string; label: ReactNode; hint?: ReactNode; error?: string | null; children: ReactNode; className?: string }) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      {children}
      {error ? (
        <p id={`${id}-note`} className="flex items-start gap-1.5 text-sm text-bad">
          <CircleAlertIcon className="mt-0.5 size-3.5 shrink-0" aria-hidden />
          {error}
        </p>
      ) : hint ? (
        <p id={`${id}-note`} className="text-sm text-fg-2">
          {hint}
        </p>
      ) : null}
    </div>
  );
}
