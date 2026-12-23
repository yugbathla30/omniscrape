import type { BotOut, BotStatus, MetricOut } from "@/lib/types";

/** The tape remembers this many seconds, one column each. */
export const TAPE_SECONDS = 60;

export interface TapeColumn {
  pages: number;
  records: number;
  errors: number;
  /** null before the first update: nothing was recorded, which is not the same as nothing happening. */
  status: BotStatus | null;
}

export interface TapeSummary {
  pages: number;
  records: number;
  errors: number;
  recorded: number; // seconds with a known status
}

type Counts = Pick<TapeColumn, "pages" | "records" | "errors">;

interface Tape {
  last: Counts;
  first: number; // second of the first observation
  seeded: boolean;
  counts: Map<number, Counts>;
  changes: { at: number; status: BotStatus }[]; // oldest first
}

const second = (ms: number) => Math.floor(ms / 1000);

/** Turns the running totals in `bot.updated` events into activity per second. */
export class TapeStore {
  private readonly tapes = new Map<string, Tape>();

  observe(bot: BotOut, now = Date.now()) {
    const at = second(now);
    const totals: Counts = { pages: bot.pages_processed, records: bot.records_extracted, errors: bot.errors_count };
    const tape = this.tapes.get(bot.id);
    if (!tape) {
      this.tapes.set(bot.id, { last: totals, first: at, seeded: false, counts: new Map(), changes: [{ at, status: bot.status }] });
      return;
    }
    const delta: Counts = {
      pages: Math.max(0, totals.pages - tape.last.pages),
      records: Math.max(0, totals.records - tape.last.records),
      errors: Math.max(0, totals.errors - tape.last.errors),
    };
    tape.last = totals;
    if (delta.pages || delta.records || delta.errors) this.add(tape, at, delta);
    if (tape.changes.at(-1)?.status !== bot.status) tape.changes.push({ at, status: bot.status });
    this.trim(tape, at);
  }

  /**
   * Fills the time before the first live update from stored samples (running totals about every 5 s).
   * Pages and records between two samples are spread evenly over the seconds in between. Works once per bot.
   */
  seed(bot: BotOut, samples: readonly MetricOut[], now = Date.now()) {
    this.observe(bot, now);
    const tape = this.tapes.get(bot.id);
    if (!tape || tape.seeded) return;
    tape.seeded = true;
    const oldest = second(now) - TAPE_SECONDS;
    const stretches: { from: number; to: number }[] = [];
    for (let index = 1; index < samples.length; index += 1) {
      const before = samples[index - 1] as MetricOut;
      const after = samples[index] as MetricOut;
      const from = second(Date.parse(before.sampled_at));
      const to = second(Date.parse(after.sampled_at));
      const span = to - from;
      if (to <= oldest || from >= tape.first || span < 1 || span > 12) continue; // a longer gap means the bot was not running
      stretches.push({ from, to: Math.min(to, tape.first) });
      for (let at = from + 1; at <= to && at < tape.first; at += 1) {
        this.add(tape, at, {
          pages: Math.max(0, after.pages - before.pages) / span,
          records: Math.max(0, after.records - before.records) / span,
          errors: at === to ? Math.max(0, after.errors - before.errors) : 0, // an error is an event, not a rate
        });
      }
    }
    const [start] = stretches;
    if (start) {
      const changes: Tape["changes"] = [];
      for (const { from, to } of stretches) {
        if (changes.at(-1)?.at === from) changes.pop(); // continues the previous stretch
        else changes.push({ at: from, status: "running" });
        changes.push({ at: to, status: "idle" });
      }
      if ((changes.at(-1)?.at ?? 0) >= tape.first - 6) changes.pop(); // the last sample leads up to the live part
      tape.changes = [...changes, ...tape.changes];
      tape.first = start.from;
    }
  }

  read(botId: string, now = Date.now()): TapeColumn[] {
    const end = second(now);
    const tape = this.tapes.get(botId);
    const columns: TapeColumn[] = [];
    let index = -1;
    for (let at = end - TAPE_SECONDS + 1; at <= end; at += 1) {
      while (tape && index + 1 < tape.changes.length && (tape.changes[index + 1]?.at ?? Infinity) <= at) index += 1;
      const counts = tape?.counts.get(at);
      columns.push({
        pages: counts?.pages ?? 0,
        records: counts?.records ?? 0,
        errors: counts?.errors ?? 0,
        status: tape?.changes[index]?.status ?? null,
      });
    }
    return columns;
  }

  forget(botId: string) {
    this.tapes.delete(botId);
  }

  clear() {
    this.tapes.clear();
  }

  private add(tape: Tape, at: number, delta: Counts) {
    const old = tape.counts.get(at);
    tape.counts.set(at, old ? { pages: old.pages + delta.pages, records: old.records + delta.records, errors: old.errors + delta.errors } : delta);
  }

  private trim(tape: Tape, at: number) {
    const oldest = at - TAPE_SECONDS;
    for (const key of tape.counts.keys()) if (key < oldest) tape.counts.delete(key);
    while (tape.changes.length > 1 && (tape.changes[1]?.at ?? Infinity) < oldest) tape.changes.shift();
  }
}

export const tapes = new TapeStore();

export function summarize(columns: readonly TapeColumn[]): TapeSummary {
  const total: TapeSummary = { pages: 0, records: 0, errors: 0, recorded: 0 };
  for (const column of columns) {
    total.pages += column.pages;
    total.records += column.records;
    total.errors += column.errors;
    if (column.status !== null) total.recorded += 1;
  }
  total.pages = Math.round(total.pages);
  total.records = Math.round(total.records);
  total.errors = Math.round(total.errors);
  return total;
}

/** Bar length from 0 to 1. Logarithmic and shared by every tape, so one page still shows next to a burst of 200 records and bots compare. */
export function barLength(value: number, ceiling: number): number {
  if (value <= 0) return 0;
  return Math.min(1, Math.max(0.16, Math.log1p(value) / Math.log1p(ceiling)));
}
