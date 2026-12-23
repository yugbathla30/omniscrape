import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link } from "react-router";
import { ErrorNote, LoadingRows } from "@/components/bits";
import { StatusLabel } from "@/components/status-label";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { ActivityTape } from "@/features/bots/activity-tape";
import { BotControls } from "@/features/bots/bot-controls";
import { StripChart } from "@/features/charts/strip-chart";
import { LogStream } from "@/features/logs/log-stream";
import { useNow } from "@/hooks/use-now";
import { api } from "@/lib/api";
import { formatAgo, formatBytes, formatClock, formatCount, formatDateTime, formatDuration, formatPercent, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { availableActions, BOT_LABELS, shownStatus } from "@/lib/labels";
import { samplesToSteps } from "@/lib/metrics";
import { FINAL_BOT_STATUSES, type BotOut } from "@/lib/types";

/** `bot` is the row that was clicked. The sheet then follows the bot by id, so it stays open when the bot leaves a filtered list. */
export function BotSheet({ bot, onClose }: { bot: BotOut | null; onClose: () => void }) {
  return (
    <Sheet open={bot !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="sm:max-w-2xl">{bot ? <FollowedBot key={bot.id} initial={bot} /> : null}</SheetContent>
    </Sheet>
  );
}

function FollowedBot({ initial }: { initial: BotOut }) {
  const { data } = useQuery({ queryKey: keys.bot(initial.id), queryFn: ({ signal }) => api.bots.get(initial.id, signal), placeholderData: initial, staleTime: 10_000 });
  return <BotDetails bot={{ ...(data ?? initial), job_name: data?.job_name ?? initial.job_name }} />;
}

function BotDetails({ bot }: { bot: BotOut }) {
  const live = !FINAL_BOT_STATUSES.includes(bot.status);
  const metrics = useQuery({
    queryKey: [...keys.botMetrics(bot.id), "chart"],
    queryFn: ({ signal }) => api.bots.metrics(bot.id, signal),
    refetchInterval: live ? 5000 : false,
  });
  const steps = useMemo(() => samplesToSteps(metrics.data ?? []), [metrics.data]);

  return (
    <>
      <SheetHeader>
        <SheetTitle>{bot.name}</SheetTitle>
        <SheetDescription>
          {BOT_LABELS[bot.bot_type]} on {bot.assigned_domain}, for{" "}
          <Link to={`/jobs/${bot.job_id}`} className="link">
            {bot.job_name ?? "its job"}
          </Link>
        </SheetDescription>
        <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
          <StatusLabel status={shownStatus(bot)} />
        </div>
      </SheetHeader>
      <SheetBody>
        {bot.error ? <ErrorNote error={bot.error} /> : null}
        {bot.current_task ? <p className="break-words">{bot.current_task}</p> : null}
        {live ? <ActivityTape bot={bot} /> : null}
        <Facts bot={bot} />
        {metrics.isPending ? (
          <LoadingRows rows={4} />
        ) : metrics.isError ? (
          <ErrorNote error={metrics.error} onRetry={() => void metrics.refetch()} />
        ) : steps.length > 1 ? (
          <StripChart
            title="Over time"
            rows={steps}
            xKey="at"
            formatX={formatClock}
            formatXLong={formatDateTime}
            kind="line"
            height={64}
            strips={[
              { key: "pages", label: "Pages a minute", color: "var(--pages)" },
              { key: "records", label: "Records a minute", color: "var(--records)" },
              { key: "memory", label: "Memory", color: "var(--fg-2)", format: (value) => `${formatCount(value)} MB` },
              { key: "cpu", label: "CPU", color: "var(--fg-2)", format: (value) => `${Math.round(value)}%` },
            ]}
          />
        ) : (
          <p className="text-fg-2">The chart appears once this bot has run for about ten seconds.</p>
        )}
        <div>
          <h2 className="pb-2 text-lg">Log</h2>
          <LogStream jobId={bot.job_id} initialBotId={bot.id} className="h-96" />
        </div>
      </SheetBody>
      {availableActions(bot).length ? (
        <SheetFooter>
          <BotControls bot={bot} />
        </SheetFooter>
      ) : null}
    </>
  );
}

function Facts({ bot }: { bot: BotOut }) {
  const now = useNow();
  const facts: [string, string][] = [
    ["Pages", formatCount(bot.pages_processed)],
    ["Records", formatCount(bot.records_extracted)],
    ["Errors", formatCount(bot.errors_count)],
    ["Progress", bot.progress === null ? "Not known yet" : formatPercent(bot.progress)],
    ["Run time", formatDuration(bot.active_seconds)],
    ["Downloaded", formatBytes(bot.bytes_downloaded)],
    ["Memory", bot.memory_mb ? `${formatCount(bot.memory_mb)} MB` : "–"],
    ["CPU", `${Math.round(bot.cpu_percent)}%`],
    ["Started", formatDateTime(bot.started_at)],
    ["Finished", formatDateTime(bot.finished_at)],
    ["Last sign of life", formatAgo(bot.heartbeat_at, now)],
    ["Restarts", plural(bot.restarts, "restart")],
    ["Worker", bot.worker_id ?? "None right now"],
    ["Bot ID", bot.id],
  ];
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-2.5 sm:grid-cols-3">
      {facts.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-sm text-fg-2">{label}</dt>
          <dd className="dense break-all">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
