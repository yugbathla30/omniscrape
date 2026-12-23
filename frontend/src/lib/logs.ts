import type { LogOut } from "@/lib/types";

export interface LogFilter {
  levels: readonly string[]; // empty: every level
  botId: string;
  search: string;
}

/** The server filters history. Live lines pass through the same test here. */
export function matchesLog(line: LogOut, filter: LogFilter): boolean {
  if (filter.levels.length && !filter.levels.includes(line.level)) return false;
  if (filter.botId && line.bot_id !== filter.botId) return false;
  const needle = filter.search.trim().toLowerCase();
  return !needle || line.message.toLowerCase().includes(needle) || line.event.toLowerCase().includes(needle);
}

/** Joins two runs of lines in order, once each. Keeps the newest `cap` lines unless told to keep the oldest. */
export function mergeLogs(current: readonly LogOut[], incoming: readonly LogOut[], cap: number, keep: "newest" | "oldest" = "newest"): LogOut[] {
  if (!incoming.length) return current as LogOut[];
  const last = current.at(-1);
  const first = incoming[0];
  let merged: LogOut[];
  if (last && first && first.seq > last.seq) {
    merged = [...current, ...incoming];
  } else {
    const bySeq = new Map<number, LogOut>();
    for (const line of current) bySeq.set(line.seq, line);
    for (const line of incoming) bySeq.set(line.seq, line);
    merged = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
  }
  if (merged.length <= cap) return merged;
  return keep === "newest" ? merged.slice(-cap) : merged.slice(0, cap);
}
