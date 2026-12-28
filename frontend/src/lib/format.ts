const LOCALE = undefined; // the browser's own

const whole = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
const oneDecimal = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 1 });
const compact = new Intl.NumberFormat(LOCALE, { notation: "compact", maximumFractionDigits: 1 });

export function formatCount(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "–" : whole.format(value);
}

/** In full below 10,000, then 12.9K. For figures, not for table cells. */
export function formatCompact(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "–";
  return Math.abs(value) < 10_000 ? whole.format(value) : compact.format(value);
}

export function formatDecimal(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "–" : oneDecimal.format(value);
}

export function formatPercent(share: number | null | undefined, digits = 0): string {
  if (share == null || !Number.isFinite(share)) return "–";
  // 99.96% must not round up to a perfect score, nor 0.04% down to nothing.
  const clamped = share > 0 && share < 1 ? Math.min(Math.max(share, 0.001), 0.999) : share;
  const shown = digits === 0 && share !== clamped ? 1 : digits;
  return `${(clamped * 100).toFixed(shown)}%`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${unit === 0 || value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return "–";
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86_400);
  const hours = Math.floor((total % 86_400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${minutes}m`;
  if (minutes) return `${minutes}m ${rest}s`;
  return `${rest}s`;
}

export function secondsBetween(start: string | null | undefined, end: string | null | undefined, now = Date.now()): number | null {
  if (!start) return null;
  const from = Date.parse(start);
  const to = end ? Date.parse(end) : now;
  return Number.isFinite(from) && Number.isFinite(to) ? Math.max(0, (to - from) / 1000) : null;
}

const dateTime = new Intl.DateTimeFormat(LOCALE, { dateStyle: "medium", timeStyle: "short" });
const shortDay = new Intl.DateTimeFormat(LOCALE, { month: "short", day: "numeric" });
const dayTime = new Intl.DateTimeFormat(LOCALE, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const clock = new Intl.DateTimeFormat(LOCALE, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

function parse(value: string | null | undefined): Date | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** A day without a time, from "2026-12-23". */
export function formatDate(value: string): string {
  const [year, month, day] = value.split("-").map(Number);
  return new Date(year ?? 0, (month ?? 1) - 1, day ?? 1).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export function formatDateTime(value: string | null | undefined): string {
  const date = parse(value);
  return date ? dateTime.format(date) : "–";
}

export function formatDayTime(value: string | null | undefined): string {
  const date = parse(value);
  return date ? dayTime.format(date) : "–";
}

/** What a crawl is called when nobody named it: the site, and the time on this person's clock. */
export function jobName(url: string, now = new Date()): string {
  return `${new URL(url).hostname.replace(/^www\./, "")}, ${shortDay.format(now)} ${now.toTimeString().slice(0, 5)}`;
}

export function formatClock(value: string | null | undefined): string {
  const date = parse(value);
  return date ? clock.format(date) : "–";
}

/** "3 min ago" for the last day, the date after that. */
export function formatAgo(value: string | null | undefined, now = Date.now()): string {
  const date = parse(value);
  if (!date) return "–";
  const seconds = Math.round((now - date.getTime()) / 1000);
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)} h ago`;
  return dayTime.format(date);
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${formatCount(count)} ${count === 1 ? one : many}`;
}

/** "job_opening" -> "Job opening" */
export function humanize(value: string): string {
  const text = value.replace(/[_-]+/g, " ").trim().replace(/\b(url|id|sku|isbn|cik|cusip|isin|etf|api|gdp|ipo|usd|eur|inr)\b/gi, (word) => word.toUpperCase());
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : text;
}

/** One line of text for any scraped value. */
const plain = new Intl.NumberFormat("en", { useGrouping: false, maximumFractionDigits: 20 });

/** All digits of a number, never as 1e-7. */
export function formatNumber(value: number): string {
  return plain.format(value);
}

/** A collected value for a table cell. Decimals are cut after six places, below 1 after six digits: 0.00000842 is a price too. */
export function formatValue(value: unknown): string {
  if (value == null) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number") return formatNumber(Number.isInteger(value) ? value : +(Math.abs(value) < 1 ? value.toPrecision(6) : value.toFixed(6)));
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map((item) => (item !== null && typeof item === "object" ? JSON.stringify(item) : formatValue(item))).join(", ");
  return JSON.stringify(value);
}
