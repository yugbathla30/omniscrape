/** Scraped data can hold any string, including `javascript:` URLs. Only plain http(s) addresses may become links. */
export function safeHttpUrl(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const text = value.trim();
  if (!/^https?:\/\//i.test(text)) return null;
  try {
    const url = new URL(text);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

/** Host and path without the scheme, for places where the full address is noise. */
export function shortUrl(value: string): string {
  return value.replace(/^https?:\/\/(www\.)?/i, "").replace(/\/$/, "");
}

export function hostOf(value: string): string {
  try {
    return new URL(value.includes("://") ? value : `https://${value}`).host;
  } catch {
    return value;
  }
}

/**
 * Splits pasted text into addresses, completes the scheme and drops repeats. A name without a dot is a machine on the local
 * network, such as printer:9000. It counts only with a scheme or a port, because "careers" alone is just a word.
 */
export function parseUrls(text: string): { urls: string[]; invalid: string[] } {
  const urls: string[] = [];
  const invalid: string[] = [];
  for (const raw of text.split(/[\s,]+/)) {
    if (!raw) continue;
    const local = /^(?:[\w-]+|\[[\da-f:]+\]|127(?:\.\d+){3})(?::\d+)?(?:\/|$)/i.test(raw);
    const candidate = raw.includes("://") ? raw : `${local ? "http" : "https"}://${raw}`;
    const safe = safeHttpUrl(candidate);
    const host = safe ? new URL(safe).hostname : "";
    const named = host.includes(".") || host === "localhost" || host.startsWith("[") || raw.includes("://") || /^[\w-]+:\d+/.test(raw);
    if (!safe || !named) invalid.push(raw);
    else if (!urls.includes(candidate)) urls.push(candidate);
  }
  return { urls, invalid };
}
