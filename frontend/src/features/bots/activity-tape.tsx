import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type PointerEvent } from "react";
import { useNow } from "@/hooks/use-now";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { barLength, summarize, tapes, TAPE_SECONDS, type TapeColumn } from "@/lib/live/tape";
import type { BotOut } from "@/lib/types";
import { FINAL_BOT_STATUSES } from "@/lib/types";
import { cn } from "@/lib/utils";

const STEP = 4; // one second, in viewBox units
const BAR = 3;
const PAGES_FULL = 8; // pages in one second that fill the upper lane
const RECORDS_FULL = 80;

interface Geometry {
  height: number;
  middle: number;
  up: number;
  down: number;
}

const SIZES: Record<"card" | "row", Geometry> = {
  card: { height: 44, middle: 23, up: 16, down: 18 },
  row: { height: 34, middle: 17, up: 12, down: 14 },
};

const box = (x: number, y: number, width: number, height: number) => `M${x} ${y}h${width}v${height}h${-width}z`;

function draw(columns: readonly TapeColumn[], { height, middle, up, down }: Geometry) {
  const paths = { pages: "", records: "", errors: "", working: "", resting: "", paused: "", blank: "" };
  columns.forEach((column, index) => {
    const x = index * STEP;
    switch (column.status) {
      case null:
        paths.blank += box(x, middle, STEP, 1);
        break;
      case "running":
      case "starting":
      case "stopping":
        paths.working += box(x, middle, STEP, 1);
        break;
      case "paused":
        paths.paused += box(x, middle - 1, BAR, 3);
        break;
      case "queued":
      case "idle":
        if (index % 2 === 0) paths.resting += box(x, middle, BAR, 1);
        break;
    }
    const pages = barLength(column.pages, PAGES_FULL) * up;
    const records = barLength(column.records, RECORDS_FULL) * down;
    if (pages) paths.pages += box(x, middle - pages, BAR, pages);
    if (records) paths.records += box(x, middle + 1, BAR, records);
    if (column.errors) paths.errors += box(x - 0.5, 0, BAR + 1, 4) + box(x + 1, 4, 1, height - 4);
  });
  return paths;
}

function describe(columns: readonly TapeColumn[]): string {
  const total = summarize(columns);
  if (total.recorded === 0) return "Waiting for the first update";
  const span = total.recorded >= TAPE_SECONDS - 1 ? "Last minute" : `Last ${total.recorded} s`;
  if (!total.pages && !total.records && !total.errors) return `${span}: no activity`;
  const parts = [plural(total.pages, "page"), plural(total.records, "record")];
  if (total.errors) parts.push(plural(total.errors, "error"));
  return `${span}: ${parts.join(", ")}`;
}

const amount = (value: number) => (Number.isInteger(value) ? String(value) : value < 10 ? value.toFixed(1) : String(Math.round(value)));

function describeSecond(column: TapeColumn, ago: number): string {
  const when = ago === 0 ? "Now" : `${ago} s ago`;
  if (column.status === null) return `${when}: not recorded`;
  if (!column.pages && !column.records && !column.errors) return `${when}: ${column.status === "running" ? "working, nothing finished" : column.status}`;
  const parts = [`${amount(column.pages)} pages`, `${amount(column.records)} records`];
  if (column.errors) parts.push(`${amount(column.errors)} errors`);
  return `${when}: ${parts.join(", ")}`;
}

/**
 * The last 60 seconds of one bot, a column per second, newest on the right.
 * Pages rise from the centre line, records hang below it, and an error cuts through both with a flag on top.
 * The line itself is the bot's state: solid while it works, dotted while it waits, thick sand blocks while paused, and absent once it has ended.
 */
export function ActivityTape({ bot, size = "card", className }: { bot: BotOut; size?: "card" | "row"; className?: string }) {
  const now = useNow();
  const [hovered, setHovered] = useState<number | null>(null);
  const live = !FINAL_BOT_STATUSES.includes(bot.status);
  const { data: samples } = useQuery({
    queryKey: keys.botMetrics(bot.id),
    queryFn: ({ signal }) => api.bots.metrics(bot.id, signal),
    enabled: live && bot.started_at !== null,
    staleTime: Infinity,
    gcTime: 60_000,
  });

  useEffect(() => {
    if (samples) tapes.seed(bot, samples);
    else tapes.observe(bot);
  }, [samples, bot]);

  const columns = tapes.read(bot.id, now);
  const geometry = SIZES[size];
  const paths = draw(columns, geometry);
  const width = TAPE_SECONDS * STEP;

  const pointed = hovered === null ? undefined : columns[hovered];
  const caption = pointed ? describeSecond(pointed, TAPE_SECONDS - 1 - (hovered ?? 0)) : describe(columns);

  const point = (event: PointerEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    setHovered(Math.min(TAPE_SECONDS - 1, Math.max(0, Math.floor(((event.clientX - rect.left) / rect.width) * TAPE_SECONDS))));
  };

  return (
    <figure className={cn("min-w-0", className)}>
      <svg
        viewBox={`0 0 ${width} ${geometry.height}`}
        preserveAspectRatio="none"
        className={cn("block w-full bg-well", size === "card" ? "h-11" : "h-8.5")}
        shapeRendering="crispEdges"
        role="img"
        aria-label={`Activity of ${bot.name}. ${describe(columns)}`}
        onPointerMove={point}
        onPointerLeave={() => setHovered(null)}
      >
        <path d={paths.blank} className="fill-line" />
        <path d={paths.working} className="fill-fg-2" />
        <path d={paths.resting} className="fill-edge" />
        <path d={paths.paused} className="fill-warn" />
        <path d={paths.pages} className="fill-pages" />
        <path d={paths.records} className="fill-records" />
        <path d={paths.errors} className="fill-failures" />
        {hovered !== null ? <rect x={hovered * STEP - 0.5} y={0} width={STEP} height={geometry.height} className="fill-fg/20" /> : null}
      </svg>
      {size === "card" ? <figcaption className="pt-1 dense truncate text-xs text-fg-2">{caption}</figcaption> : null}
    </figure>
  );
}

/** How to read a tape. Shown once per screen, above the bots. */
export function TapeKey({ className }: { className?: string }) {
  return (
    <p className={cn("flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-fg-2", className)}>
      <span>Each strip is a bot's last minute.</span>
      <span className="inline-flex items-center gap-1.5">
        <i className="size-2.5 bg-pages" aria-hidden />
        Pages, above the line
      </span>
      <span className="inline-flex items-center gap-1.5">
        <i className="size-2.5 bg-records" aria-hidden />
        Records, below
      </span>
      <span className="inline-flex items-center gap-1.5">
        <i className="relative h-3 w-2.5 bg-[linear-gradient(var(--failures)_30%,transparent_30%)] before:absolute before:inset-y-0 before:left-1 before:w-0.5 before:bg-failures" aria-hidden />
        Error
      </span>
    </p>
  );
}
