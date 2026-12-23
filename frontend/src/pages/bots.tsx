import { useQuery } from "@tanstack/react-query";
import { PlusIcon } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { EmptyState, ErrorNote, LoadingRows, PageHeader, Pager } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { TapeKey } from "@/features/bots/activity-tape";
import { BotCard, BotGrid } from "@/features/bots/bot-card";
import { BotSheet } from "@/features/bots/bot-sheet";
import { api } from "@/lib/api";
import { keys } from "@/lib/keys";
import { BOT_LABELS, STATUS_LABELS } from "@/lib/labels";
import { BOT_STATUSES, BOT_TYPES, type BotOut } from "@/lib/types";
import { cn } from "@/lib/utils";

const LIMIT = 48;

export default function BotsPage() {
  const [params, setParams] = useSearchParams();
  const everyone = params.get("show") === "all";
  const status = params.get("status") ?? "";
  const botType = params.get("type") ?? "";
  const jobId = params.get("job") ?? "";
  const offset = Number(params.get("offset")) || 0;
  const [opened, setOpened] = useState<BotOut | null>(null);

  const change = (patch: Record<string, string>) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        next.delete("offset");
        for (const [key, value] of Object.entries(patch)) {
          if (value) next.set(key, value);
          else next.delete(key);
        }
        return next;
      },
      { replace: true },
    );

  const query = { active: everyone || status ? undefined : true, status, bot_type: botType, job_id: jobId, limit: LIMIT, offset };
  const bots = useQuery({ queryKey: keys.botList(query), queryFn: ({ signal }) => api.bots.list(query, signal), placeholderData: (old) => old, refetchInterval: 20_000 });
  const jobQuery = { limit: 100 };
  const jobs = useQuery({ queryKey: keys.jobList(jobQuery), queryFn: ({ signal }) => api.jobs.list(jobQuery, signal) });
  const narrowed = Boolean(status || botType || jobId || everyone);

  return (
    <>
      <PageHeader title="Bots" note={<TapeKey />} />
      <div className="flex flex-wrap items-center gap-2 pb-4">
        <ToggleGroup type="single" value={everyone ? "all" : "active"} onValueChange={(value) => value && change({ show: value === "all" ? "all" : "", status: "" })} aria-label="Which bots">
          <ToggleGroupItem value="active">On a job now</ToggleGroupItem>
          <ToggleGroupItem value="all">All bots</ToggleGroupItem>
        </ToggleGroup>
        <Choice label="Status" value={status} onChange={(value) => change({ status: value })} every="Any status" options={BOT_STATUSES.map((item) => ({ value: item, label: STATUS_LABELS[item].label }))} />
        <Choice label="Type" value={botType} onChange={(value) => change({ type: value })} every="Any type" options={BOT_TYPES.map((item) => ({ value: item, label: BOT_LABELS[item] }))} />
        <Choice label="Job" value={jobId} onChange={(value) => change({ job: value })} every="Any job" options={(jobs.data?.items ?? []).map((job) => ({ value: job.id, label: job.name }))} wide />
      </div>
      {bots.isPending ? (
        <LoadingRows rows={8} />
      ) : bots.isError ? (
        <ErrorNote error={bots.error} onRetry={() => void bots.refetch()} />
      ) : bots.data.items.length ? (
        <>
          <BotGrid className={cn(bots.isPlaceholderData && "opacity-60")}>
            {bots.data.items.map((bot) => (
              <BotCard key={bot.id} bot={bot} showJob onOpen={() => setOpened(bot)} />
            ))}
          </BotGrid>
          <Pager total={bots.data.total} limit={LIMIT} offset={offset} onChange={(next) => change({ offset: next ? String(next) : "" })} noun="bots" />
        </>
      ) : narrowed ? (
        <EmptyState
          title="No bots match"
          action={
            <Button variant="outline" onClick={() => setParams({}, { replace: true })}>
              Clear filters
            </Button>
          }
        />
      ) : (
        <EmptyState
          title="No bots at work"
          action={
            <>
              <Button asChild>
                <Link to="/new">
                  <PlusIcon /> New crawl
                </Link>
              </Button>
              <Button variant="outline" onClick={() => change({ show: "all" })}>
                Show earlier bots
              </Button>
            </>
          }
        >
          Each crawl sends its own bots. They appear here while their job is active.
        </EmptyState>
      )}
      <BotSheet bot={opened} onClose={() => setOpened(null)} />
    </>
  );
}

function Choice({ label, value, onChange, every, options, wide }: { label: string; value: string; onChange: (value: string) => void; every: string; options: { value: string; label: string }[]; wide?: boolean }) {
  return (
    <Select value={value || "any"} onValueChange={(next) => onChange(next === "any" ? "" : next)}>
      <SelectTrigger aria-label={label} className={cn("min-w-36 flex-1 sm:flex-none", wide ? "sm:w-56" : "sm:w-44")}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="any">{every}</SelectItem>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
