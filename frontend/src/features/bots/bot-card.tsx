import type { ReactNode } from "react";
import { Link } from "react-router";
import { StatusOnField } from "@/components/status-label";
import { ActivityTape } from "@/features/bots/activity-tape";
import { BotControls } from "@/features/bots/bot-controls";
import { BotIcon } from "@/features/bots/bot-icon";
import { BotName } from "@/features/bots/bot-name";
import { formatCount, formatDuration, formatPercent } from "@/lib/format";
import { BOT_LABELS, shownStatus, type ShownStatus } from "@/lib/labels";
import type { BotOut } from "@/lib/types";
import { FINAL_BOT_STATUSES } from "@/lib/types";
import { cn } from "@/lib/utils";

/** The head of a card carries the colour of what is going on, so a wall of bots can be read from across the room. Bots that wait or are done stay dark. */
const HEADS: Record<ShownStatus, string> = {
  preparing: "bg-cerulean field-ink",
  starting: "bg-cerulean field-ink",
  running: "bg-cerulean field-ink",
  resuming: "bg-cerulean field-ink",
  queued: "bg-lift",
  idle: "bg-lift",
  pausing: "bg-sand field-ink",
  paused: "bg-sand field-ink",
  failed: "bg-salmon field-ink",
  stopping: "bg-lift",
  stopped: "bg-lift",
  completed: "bg-lift",
};

function Reading({ label, value, alert }: { label: string; value: string; alert?: boolean }) {
  return (
    <div className="flex min-w-0 flex-col-reverse justify-end">
      <dt className="text-xs text-fg-2">{label}</dt>
      <dd className={cn("figure truncate text-lg leading-tight", alert && "text-bad")}>{value}</dd>
    </div>
  );
}

export function BotCard({ bot, showJob, onOpen }: { bot: BotOut; showJob?: boolean; onOpen: () => void }) {
  const status = shownStatus(bot);
  const ended = FINAL_BOT_STATUSES.includes(bot.status);
  const failed = bot.status === "failed";
  const task = bot.error && (failed || !bot.current_task) ? bot.error : bot.current_task;

  return (
    <article aria-label={bot.name} className="flex min-w-0 flex-col overflow-hidden rounded-lg bg-panel">
      <header className={cn("px-4 pt-2.5 pb-3", HEADS[status])}>
        <div className="flex items-start justify-between gap-3">
          <BotName bot={bot} onOpen={onOpen} />
          <div className="shrink-0 pt-1">
            <StatusOnField status={status} />
          </div>
        </div>
        <p className="flex min-w-0 items-center gap-1.5 text-sm">
          <BotIcon type={bot.bot_type} className="size-4 shrink-0" />
          <span className="min-w-0 truncate" title={bot.assigned_domain}>
            {BOT_LABELS[bot.bot_type] ?? bot.bot_type} on {bot.assigned_domain}
          </span>
        </p>
      </header>

      <div className="px-4 pt-3">
        {showJob ? (
          <p className="truncate pb-1 text-sm">
            <Link to={`/jobs/${bot.job_id}`} className="link">
              {bot.job_name ?? "Open job"}
            </Link>
          </p>
        ) : null}
        <p className={cn("line-clamp-2 text-sm break-words", !ended && "min-h-[3em]", failed ? "text-bad" : "text-fg")} title={task}>
          {task || <span className="text-fg-2">{ended ? "Finished" : bot.status === "idle" ? "No work right now. Starts again when some turns up." : "Waiting to start"}</span>}
        </p>
      </div>

      {ended ? null : <ActivityTape bot={bot} className="px-4 pt-2" />}

      <dl className={cn("mt-auto grid gap-x-3 gap-y-2.5 px-4 pt-3 pb-4", ended ? "grid-cols-4" : "grid-cols-3")}>
        <Reading label="Pages" value={formatCount(bot.pages_processed)} />
        <Reading label="Records" value={formatCount(bot.records_extracted)} />
        <Reading label="Errors" value={formatCount(bot.errors_count)} alert={bot.errors_count > 0} />
        <Reading label="Run time" value={formatDuration(bot.active_seconds)} />
        {ended ? null : (
          <>
            <Reading label="Memory" value={bot.memory_mb ? `${formatCount(bot.memory_mb)} MB` : "–"} />
            <Reading label={bot.progress === null ? "CPU" : "Progress"} value={bot.status === "idle" ? "–" : bot.progress === null ? `${Math.round(bot.cpu_percent)}%` : formatPercent(bot.progress)} />
          </>
        )}
      </dl>

      {ended ? null : (
        <footer className="border-t border-line px-4 py-3">
          <BotControls bot={bot} />
        </footer>
      )}
    </article>
  );
}

export function BotGrid({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("grid grid-cols-[repeat(auto-fill,minmax(min(100%,19rem),1fr))] gap-4", className)}>{children}</div>;
}
