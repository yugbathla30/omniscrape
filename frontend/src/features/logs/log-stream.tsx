import { ArrowDownIcon, BugIcon, ChevronRightIcon, CircleAlertIcon, PauseIcon, SearchIcon, TriangleAlertIcon } from "lucide-react";
import { memo, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ErrorNote, LoadingRows } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useLogStream } from "@/features/logs/use-log-stream";
import { useDebounced } from "@/hooks/use-debounced";
import { formatClock, formatCount, formatDateTime, plural } from "@/lib/format";
import type { LogFilter } from "@/lib/logs";
import type { BotOut, LogOut } from "@/lib/types";
import { cn } from "@/lib/utils";

const LEVELS = [
  { value: "info", label: "Info" },
  { value: "warning", label: "Warnings" },
  { value: "error", label: "Errors" },
  { value: "debug", label: "Debug" },
] as const;

function LevelMark({ level }: { level: string }) {
  if (level === "error" || level === "critical") return <CircleAlertIcon className="mt-0.5 size-3.5 shrink-0 text-bad" aria-label="Error" />;
  if (level === "warning") return <TriangleAlertIcon className="mt-0.5 size-3.5 shrink-0 text-warn" aria-label="Warning" />;
  if (level === "debug") return <BugIcon className="mt-0.5 size-3.5 shrink-0 text-fg-3" aria-label="Debug" />;
  return <span className="size-3.5 shrink-0" />;
}

const LogLine = memo(function LogLine({ line, who, open, onToggle }: { line: LogOut; who: string | null; open: boolean; onToggle: (id: string) => void }) {
  const hasContext = Object.keys(line.context ?? {}).length > 0;
  return (
    <li className="skip-offscreen px-3 py-0.5 hover:bg-panel">
      <div className="flex items-start gap-2">
        <time dateTime={line.created_at} title={formatDateTime(line.created_at)} className="shrink-0 text-fg-3 tabular-nums">
          {formatClock(line.created_at)}
        </time>
        <LevelMark level={line.level} />
        <p className={cn("min-w-0 flex-1 break-words", line.level === "error" ? "text-bad" : line.level === "debug" ? "text-fg-2" : "text-fg")}>
          {who ? <span className="text-fg-2">{who}: </span> : null}
          {line.message}
        </p>
        {hasContext ? (
          <button type="button" aria-expanded={open} aria-label={open ? "Hide details" : "Show details"} className="-my-0.5 shrink-0 rounded-sm p-1 pointer-coarse:p-3 pointer-coarse:-my-2.5 text-fg-3 hover:bg-lift hover:text-fg" onClick={() => onToggle(line.id)}>
            <ChevronRightIcon className={cn("size-3.5 transition-transform", open && "rotate-90")} />
          </button>
        ) : null}
      </div>
      {open ? (
        <dl className="my-1 ml-[4.6rem] grid grid-cols-[auto_1fr] gap-x-3 border-l border-line pl-3 text-fg-2">
          <dt>event</dt>
          <dd className="break-all text-fg">{line.event}</dd>
          {Object.entries(line.context).map(([key, value]) => (
            <div key={key} className="contents">
              <dt>{key}</dt>
              <dd className="break-all text-fg">{typeof value === "string" ? value : JSON.stringify(value)}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </li>
  );
});

interface Props {
  jobId: string | null; // null: every job, live only
  bots?: BotOut[];
  jobNames?: ReadonlyMap<string, string>;
  className?: string;
  initialBotId?: string;
}

export function LogStream({ jobId, bots = [], jobNames, className, initialBotId = "" }: Props) {
  const [levels, setLevels] = useState<string[]>(["info", "warning", "error"]);
  const [botId, setBotId] = useState(initialBotId);
  const [search, setSearch] = useState("");
  const settledSearch = useDebounced(search);
  const [following, setFollowing] = useState(true);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());

  const filter = useMemo<LogFilter>(() => ({ levels: levels.length === LEVELS.length ? [] : levels, botId, search: settledSearch }), [levels, botId, settledSearch]);
  const stream = useLogStream(jobId, filter, following);
  const { lines } = stream;

  const [toggle] = useState(() => (id: string) => {
    setOpen((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  });

  const names = useMemo(() => new Map(bots.map((bot) => [bot.id, bot.name])), [bots]);
  const scroller = useRef<HTMLDivElement>(null);
  const before = useRef<{ first: number | undefined; height: number; top: number }>({ first: undefined, height: 0, top: 0 });

  // Keep the newest line in view while following. When older lines arrive on top, keep the reader where they were.
  useLayoutEffect(() => {
    const box = scroller.current;
    if (!box) return;
    const first = lines[0]?.seq;
    if (following) box.scrollTop = box.scrollHeight;
    else if (first !== undefined && before.current.first !== undefined && first < before.current.first) box.scrollTop = before.current.top + (box.scrollHeight - before.current.height);
    before.current = { first, height: box.scrollHeight, top: box.scrollTop };
  }, [lines, following]);

  const [heldAt, setHeldAt] = useState(0); // newest line when the reader stopped following
  const unseen = following ? 0 : lines.filter((line) => line.seq > heldAt).length;
  const hold = () => {
    setHeldAt(lines.at(-1)?.seq ?? 0);
    setFollowing(false);
  };
  const follow = () => {
    stream.trim();
    setFollowing(true);
  };

  const onScroll = () => {
    const box = scroller.current;
    if (!box) return;
    const gap = box.scrollHeight - box.scrollTop - box.clientHeight;
    before.current = { ...before.current, height: box.scrollHeight, top: box.scrollTop };
    if (following && gap > 60) hold();
    else if (!following && gap < 4 && box.scrollTop > 0) follow();
  };

  const filtered = Boolean(settledSearch || botId || levels.length < 3);

  return (
    <section aria-label="Log" className={cn("flex min-h-0 flex-col rounded-lg border border-line bg-well", className)}>
      <div className="flex flex-wrap items-center gap-2 border-b border-line p-2">
        <ToggleGroup type="multiple" value={levels} onValueChange={(value) => value.length && setLevels(value)} aria-label="Levels to show">
          {LEVELS.map((level) => (
            <ToggleGroupItem key={level.value} value={level.value} className="h-6 px-2">
              {level.label}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
        {bots.length > 1 ? (
          <Select value={botId || "all"} onValueChange={(value) => setBotId(value === "all" ? "" : value)}>
            <SelectTrigger size="sm" className="w-40" aria-label="Bot">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All bots</SelectItem>
              {bots.map((bot) => (
                <SelectItem key={bot.id} value={bot.id}>
                  {bot.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : null}
        <div className="relative min-w-32 flex-1">
          <SearchIcon className="pointer-events-none absolute top-2 left-2 size-4 text-fg-3" aria-hidden />
          <Input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search the log" aria-label="Search the log" className="h-8 pl-7 text-sm" />
        </div>
      </div>

      <div className="relative min-h-0 flex-1">
        <div ref={scroller} onScroll={onScroll} tabIndex={0} role="log" aria-live="off" aria-label="Log lines" className="h-full thin-scroll overflow-y-auto py-1.5 dense text-sm focus-visible:-outline-offset-2">
          {stream.hasOlder ? (
            <div className="px-3 pb-2">
              <Button variant="outline" size="xs" disabled={stream.loadingOlder} onClick={() => { if (following) hold(); void stream.loadOlder(); }}>
                {stream.loadingOlder ? "Loading older lines" : "Load older lines"}
              </Button>
            </div>
          ) : null}
          {stream.error ? <ErrorNote error={stream.error} onRetry={() => void stream.reload()} className="mx-3 mb-2" /> : null}
          {stream.status === "loading" ? <LoadingRows className="px-3" rows={8} /> : null}
          {stream.status === "ready" && !lines.length ? (
            <p className="px-3 py-2 text-fg-2">
              {filtered ? "No lines match. Change the levels, bot or search." : jobId === null ? "Lines from every running job appear here as they happen. Pick a job to see what it logged earlier." : "Nothing logged yet."}
            </p>
          ) : null}
          <ol>
            {lines.map((line) => (
              <LogLine
                key={line.id}
                line={line}
                who={[jobNames?.get(line.job_id), line.bot_id ? names.get(line.bot_id) : null].filter(Boolean).join(", ") || null}
                open={open.has(line.id)}
                onToggle={toggle}
              />
            ))}
          </ol>
        </div>
      </div>

      <div className="flex min-h-10 items-center justify-between gap-3 border-t border-line px-3 py-1.5 text-sm text-fg-2">
        <span className="tabular-nums">{lines.length ? `${plural(lines.length, "line")} shown` : null}</span>
        {following ? (
          <Button variant="ghost" size="xs" onClick={hold}>
            <PauseIcon className="size-3.5!" /> Pause scrolling
          </Button>
        ) : (
          <Button variant="secondary" size="xs" onClick={follow}>
            <ArrowDownIcon className="size-3.5!" /> {unseen ? `Follow, ${formatCount(unseen)} new` : "Follow new lines"}
          </Button>
        )}
      </div>
    </section>
  );
}
