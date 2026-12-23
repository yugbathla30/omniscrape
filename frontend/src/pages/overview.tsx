import { useQuery } from "@tanstack/react-query";
import { PlusIcon } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Band } from "@/components/band";
import { ErrorNote, LoadingRows, PageHeader, SectionTitle } from "@/components/bits";
import { StatusLabel } from "@/components/status-label";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ActivityTape, TapeKey } from "@/features/bots/activity-tape";
import { BotIcon } from "@/features/bots/bot-icon";
import { BotSheet } from "@/features/bots/bot-sheet";
import { RankedBars, StripChart } from "@/features/charts/strip-chart";
import { JobTable } from "@/features/jobs/job-table";
import { WorkerTable } from "@/features/settings/worker-table";
import { api } from "@/lib/api";
import { formatCount, formatDecimal, formatPercent, humanize, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { errorLabel, shownStatus } from "@/lib/labels";
import type { BotOut, Overview, OverviewRange } from "@/lib/types";
import { cn } from "@/lib/utils";

const RANGES: { value: OverviewRange; label: string; words: string }[] = [
  { value: "24h", label: "24 hours", words: "in the last 24 hours" },
  { value: "7d", label: "7 days", words: "in the last 7 days" },
  { value: "30d", label: "30 days", words: "in the last 30 days" },
];
const ROWS = 8;

export default function OverviewPage() {
  const [params, setParams] = useSearchParams();
  const range = RANGES.find((item) => item.value === params.get("range")) ?? (RANGES[0] as (typeof RANGES)[number]);
  const overview = useQuery({
    queryKey: keys.overview(range.value),
    queryFn: ({ signal }) => api.overview(range.value, signal),
    placeholderData: (old) => old,
    refetchInterval: ({ state }) => (state.data?.totals.active_jobs ? 5000 : 30_000),
  });
  const botQuery = { active: true, limit: 50 };
  const bots = useQuery({ queryKey: keys.botList(botQuery), queryFn: ({ signal }) => api.bots.list(botQuery, signal), refetchInterval: 30_000 });

  const data = overview.data;
  return (
    <>
      <PageHeader title="Overview" heading={data ? headline(data) : undefined} note={data ? <Now data={data} /> : null} />
      {overview.isPending ? (
        <LoadingRows rows={8} />
      ) : !data ? (
        <ErrorNote error={overview.error} onRetry={() => void overview.refetch()} />
      ) : !data.recent_jobs.length ? (
        <FirstCrawl />
      ) : (
        <div className="space-y-12">
          <section aria-label="Figures" className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-xl">{range.words.replace(/^in the l/, "L")}</h2>
              <ToggleGroup
                type="single"
                value={range.value}
                onValueChange={(value) => value && setParams(value === "24h" ? {} : { range: value }, { replace: true })}
                aria-label="Time range"
              >
                {RANGES.map((item) => (
                  <ToggleGroupItem key={item.value} value={item.value}>
                    {item.label}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </div>
            {overview.isError ? <ErrorNote error={overview.error} onRetry={() => void overview.refetch()} /> : null}
            <Figures data={data} className={cn("transition-opacity", overview.isPlaceholderData && "opacity-60")} />
          </section>

          <Crew bots={bots.data?.items ?? []} total={bots.data?.total ?? 0} />

          <section>
            <SectionTitle
              aside={
                <Link to="/jobs" className="link">
                  All jobs
                </Link>
              }
            >
              Recent jobs
            </SectionTitle>
            <JobTable jobs={data.recent_jobs} />
          </section>

          <History data={data} words={range.words} />

          <div className="grid gap-x-12 gap-y-10 lg:grid-cols-2">
            <RecordTypes data={data} words={range.words} />
            <Failures data={data} words={range.words} />
          </div>

          <section>
            <SectionTitle>Workers</SectionTitle>
            <WorkerTable workers={data.workers} />
          </section>
        </div>
      )}
    </>
  );
}

function headline(data: Overview): string {
  if (!data.recent_jobs.length) return "Nothing collected yet";
  const { active_bots: bots, active_jobs: jobs } = data.totals;
  return jobs ? `${plural(bots, "bot")} at work on ${plural(jobs, "job")}` : "Nothing is running";
}

function Now({ data }: { data: Overview }) {
  const { active_jobs: jobs, queue_length: queue } = data.totals;
  const parts = [
    jobs && queue ? `${plural(queue, "address", "addresses")} waiting.` : null,
    data.workers.some((worker) => worker.healthy) ? null : "No worker is online, so jobs wait until one starts.",
    data.recent_jobs.length ? null : "Give a web address and say what you want from it, or start from a source that is meant for programs.",
  ].filter(Boolean);
  return parts.length ? <p className="text-lg">{parts.join(" ")}</p> : null;
}

const STARTERS = [
  { to: "/new?source=nasdaq&preset=listed", field: "bg-steel", title: "Every share on Nasdaq", text: "The exchange's own list of symbols and names" },
  { to: "/new?source=coingecko&preset=top", field: "bg-sand", title: "The 1,000 largest coins", text: "Price, market value and volume from CoinGecko" },
  { to: "/new?source=federal-reserve&preset=press", field: "bg-salmon", title: "Federal Reserve news", text: "Press releases, including rate decisions" },
];

/** Before the first crawl: write your own, or take one that works without any setup. */
function FirstCrawl() {
  return (
    <div className="grid gap-px overflow-hidden rounded-lg lg:grid-cols-[1.6fr_repeat(3,1fr)]">
      <Link to="/new" className="group flex min-h-44 flex-col justify-between gap-8 bg-wheat p-5 field-ink transition-colors duration-150 hover:bg-wheat-lift focus-visible:-outline-offset-4 lg:min-h-72 lg:p-6">
        <PlusIcon className="size-7" aria-hidden />
        <span className="space-y-1.5">
          <span className="block font-display text-2xl font-semibold tracking-tight">Write your own request</span>
          <span className="block">An address and one sentence are enough</span>
        </span>
      </Link>
      {STARTERS.map((item) => (
        <Link key={item.to} to={item.to} className={cn("flex min-h-28 flex-col justify-end gap-1.5 p-5 field-ink transition-[filter] duration-150 hover:brightness-108 focus-visible:-outline-offset-4 lg:min-h-72 lg:p-6", item.field)}>
          <span className="block font-display text-xl font-semibold tracking-tight">{item.title}</span>
          <span className="block text-sm">{item.text}</span>
        </Link>
      ))}
    </div>
  );
}

/** The whole crew at a glance: one tape a line. */
function Crew({ bots, total }: { bots: BotOut[]; total: number }) {
  const [opened, setOpened] = useState<BotOut | null>(null);
  if (!bots.length) return null;
  return (
    <section>
      <SectionTitle
        aside={
          <Link to="/bots" className="link">
            {total > ROWS ? `All ${formatCount(total)} bots` : "Open the bot monitor"}
          </Link>
        }
      >
        Working now
      </SectionTitle>
      <TapeKey className="pb-2" />
      <ul className="divide-y divide-line border-y border-line">
        {bots.slice(0, ROWS).map((bot) => (
          <li key={bot.id} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1.5 py-2 md:grid-cols-[minmax(0,17rem)_minmax(0,1fr)_7rem]">
            <button type="button" className="flex min-w-0 items-center gap-2 text-left underline-offset-3 hover:underline" onClick={() => setOpened(bot)}>
              <BotIcon type={bot.bot_type} className="size-4 shrink-0 text-fg-2" />
              <span className="min-w-0 truncate">
                <span className="font-medium">{bot.name}</span> <span className="text-sm text-fg-2">{bot.assigned_domain}</span>
              </span>
            </button>
            <ActivityTape bot={bot} size="row" className="col-span-2 row-start-2 md:col-span-1 md:row-start-auto" />
            <StatusLabel status={shownStatus(bot)} className="justify-self-end text-sm md:justify-self-start" />
          </li>
        ))}
      </ul>
      <BotSheet bot={opened} onClose={() => setOpened(null)} />
    </section>
  );
}

const CLOSED = new Set(["captcha", "refused", "auth_required", "paywall", "robots_disallowed"]);

function Figures({ data, className }: { data: Overview; className?: string }) {
  const { totals } = data;
  const closed = data.failures_by_class.filter((item) => CLOSED.has(item.error_class)).reduce((sum, item) => sum + item.count, 0);
  return (
    <Band
      label="Totals"
      className={className}
      parts={[
        { key: "records", tone: "records", value: totals.records_extracted, label: "Records", detail: `from ${plural(totals.jobs, "job")}`, to: "/results" },
        { key: "pages", tone: "pages", value: totals.pages_crawled, label: "Pages read", detail: totals.pages_per_minute ? `${formatDecimal(totals.pages_per_minute)} a minute per bot` : undefined },
        { key: "waiting", tone: "waiting", value: totals.queue_length, label: "Waiting", detail: "addresses in the queue now" },
        { key: "closed", tone: "attention", value: closed, label: "Closed to bots", detail: "Bot check, refusal, sign-in or paywall" },
        { key: "failed", tone: "failed", value: totals.failed_requests - closed, label: "Failed", detail: totals.success_rate === null ? undefined : `${formatPercent(totals.success_rate, 1)} of requests worked` },
      ]}
    />
  );
}

const hour = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const day = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
const weekday = new Intl.DateTimeFormat(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit", month: "short", day: "numeric" });

function History({ data, words }: { data: Overview; words: string }) {
  const sum = (key: "pages" | "records" | "failures") => formatCount(data.activity.reduce((total, bucket) => total + bucket[key], 0));
  return (
    <StripChart
      title="Activity"
      aside={<span>{data.range === "24h" ? "Per hour" : data.range === "7d" ? "Per 6 hours" : "Per day"}</span>}
      rows={data.activity}
      xKey="bucket"
      formatX={(value) => (data.range === "24h" ? hour : day).format(new Date(value))}
      formatXLong={(value) => (data.range === "30d" ? day : weekday).format(new Date(value))}
      strips={[
        { key: "pages", label: "Pages", color: "var(--pages)", total: `${sum("pages")} ${words}` },
        { key: "records", label: "Records", color: "var(--records)", total: `${sum("records")} ${words}` },
        { key: "failures", label: "Failures", color: "var(--failures)", total: `${sum("failures")} ${words}` },
      ]}
    />
  );
}

function RecordTypes({ data, words }: { data: Overview; words: string }) {
  const types = [...data.records_by_type].sort((a, b) => b.count - a.count);
  const shown = types.slice(0, 8);
  const rest = types.slice(8).reduce((total, item) => total + item.count, 0);
  return (
    <section>
      <SectionTitle>Records by type</SectionTitle>
      {types.length ? (
        <RankedBars items={[...shown.map((item) => ({ label: humanize(item.record_type), value: item.count })), ...(rest ? [{ label: `${types.length - 8} other types`, value: rest }] : [])]} />
      ) : (
        <p className="text-fg-2">No records {words}.</p>
      )}
    </section>
  );
}

function Failures({ data, words }: { data: Overview; words: string }) {
  return (
    <section>
      <SectionTitle>What went wrong</SectionTitle>
      {data.failures_by_class.length ? (
        <ul className="divide-y divide-line">
          {data.failures_by_class.map((item) => (
            <li key={item.error_class} className="grid grid-cols-[1fr_auto] gap-x-4 py-2 first:pt-0">
              <span className="font-medium">{errorLabel(item.error_class)}</span>
              <span className="dense font-medium">{formatCount(item.count)}</span>
              <span className="col-span-2 text-sm text-fg-2">{item.suggestion}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-fg-2">No failures {words}.</p>
      )}
    </section>
  );
}
