import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { EmptyState, ErrorNote, LoadingRows } from "@/components/bits";
import { TapeKey } from "@/features/bots/activity-tape";
import { BotCard, BotGrid } from "@/features/bots/bot-card";
import { BotSheet } from "@/features/bots/bot-sheet";
import { StripChart } from "@/features/charts/strip-chart";
import { LogStream } from "@/features/logs/log-stream";
import { api } from "@/lib/api";
import { formatClock, formatCount, formatDateTime } from "@/lib/format";
import { keys } from "@/lib/keys";
import { samplesToSteps } from "@/lib/metrics";
import { ACTIVE_JOB_STATUSES, type BotOut, type JobOut } from "@/lib/types";

export function JobLive({ job }: { job: JobOut }) {
  const active = ACTIVE_JOB_STATUSES.includes(job.status);
  const [opened, setOpened] = useState<BotOut | null>(null);
  const bots = useQuery({ queryKey: keys.jobBots(job.id), queryFn: ({ signal }) => api.jobs.bots(job.id, signal), refetchInterval: active ? 15_000 : false });

  return (
    <div className="grid items-start gap-x-6 gap-y-5 lg:grid-cols-[minmax(0,1fr)_minmax(20rem,26rem)] 2xl:grid-cols-[minmax(0,1fr)_34rem]">
      <div className="min-w-0 space-y-6">
        {bots.isPending ? (
          <LoadingRows rows={6} />
        ) : bots.isError ? (
          <ErrorNote error={bots.error} onRetry={() => void bots.refetch()} />
        ) : bots.data.length ? (
          <div className="space-y-3">
            {active ? <TapeKey /> : null}
            <BotGrid>
              {bots.data.map((bot) => (
                <BotCard key={bot.id} bot={bot} onOpen={() => setOpened(bot)} />
              ))}
            </BotGrid>
          </div>
        ) : (
          <EmptyState title={active ? "Getting ready" : "No bots were sent"} className="py-2">
            {job.status === "queued"
              ? "The job is waiting for a worker. The bots appear here once the site has been inspected."
              : active
                ? "The site is being inspected and the work planned. The bots appear here in a moment."
                : "The job ended before any bot started. The log says why."}
          </EmptyState>
        )}
        <Pace job={job} active={active} />
      </div>
      <LogStream jobId={job.id} bots={bots.data} className="h-[32rem] lg:sticky lg:top-6 lg:h-[max(26rem,calc(100dvh-21rem))]" />
      <BotSheet bot={opened} onClose={() => setOpened(null)} />
    </div>
  );
}

function Pace({ job, active }: { job: JobOut; active: boolean }) {
  const metrics = useQuery({ queryKey: keys.jobPart(job.id, "metrics"), queryFn: ({ signal }) => api.jobs.metrics(job.id, signal), refetchInterval: active ? 10_000 : false });
  const steps = useMemo(() => samplesToSteps(metrics.data ?? []), [metrics.data]);
  if (metrics.isError) return <ErrorNote error={metrics.error} onRetry={() => void metrics.refetch()} />;
  if (steps.length < 2) return null;
  return (
    <StripChart
      title="Pace of the whole job"
      rows={steps}
      xKey="at"
      formatX={formatClock}
      formatXLong={formatDateTime}
      kind="line"
      height={60}
      strips={[
        { key: "pages", label: "Pages a minute", color: "var(--pages)" },
        { key: "records", label: "Records a minute", color: "var(--records)" },
        { key: "memory", label: "Memory of all bots, MB", color: "var(--fg-2)", format: (value) => `${formatCount(value)} MB` },
      ]}
    />
  );
}
