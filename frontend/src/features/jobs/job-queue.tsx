import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { EmptyState, ErrorNote, ExtLink, LoadingRows, Pager, SectionTitle } from "@/components/bits";
import { TargetStatusLabel } from "@/components/status-label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useNow } from "@/hooks/use-now";
import { api } from "@/lib/api";
import { formatAgo, formatCount, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { errorLabel, TARGET_KIND_LABELS, TARGET_STATUS_LABELS } from "@/lib/labels";
import { ACTIVE_JOB_STATUSES, TARGET_KINDS, TARGET_STATUSES, type JobOut } from "@/lib/types";
import { cn } from "@/lib/utils";

const LIMIT = 50;

export function JobQueue({ job }: { job: JobOut }) {
  const now = useNow();
  const active = ACTIVE_JOB_STATUSES.includes(job.status);
  const [status, setStatus] = useState("");
  const [kind, setKind] = useState("");
  const [offset, setOffset] = useState(0);
  const failures = useQuery({ queryKey: keys.jobPart(job.id, "failures"), queryFn: ({ signal }) => api.jobs.failures(job.id, signal), refetchInterval: active ? 8000 : false });
  const query = { status, kind, limit: LIMIT, offset };
  const targets = useQuery({ queryKey: keys.jobPart(job.id, "targets", query), queryFn: ({ signal }) => api.jobs.targets(job.id, query, signal), placeholderData: keepPreviousData, refetchInterval: active ? 5000 : false });
  const total = Object.values(job.queue).reduce((sum, count) => sum + (count ?? 0), 0);

  return (
    <div className="space-y-9">
      <section>
        <SectionTitle>What went wrong, and what to try</SectionTitle>
        {failures.isPending ? (
          <LoadingRows rows={3} />
        ) : failures.isError ? (
          <ErrorNote error={failures.error} onRetry={() => void failures.refetch()} />
        ) : failures.data.length ? (
          <ul className="divide-y divide-line border-y border-line">
            {failures.data.map((group) => (
              <li key={group.error_class} className="grid gap-x-8 gap-y-1 py-3 lg:grid-cols-[14rem_minmax(0,1fr)_minmax(0,1fr)]">
                <p>
                  <span className="font-semibold">{errorLabel(group.error_class)}</span>
                  <span className="block text-fg-2">{plural(group.count, "address", "addresses")}</span>
                </p>
                <div className="space-y-1">
                  <p>{group.reason}</p>
                  <p className="text-fg-2">{group.suggestion}</p>
                </div>
                {group.sample_urls.length ? (
                  <ul className="min-w-0 space-y-0.5 text-sm" aria-label="Examples">
                    {group.sample_urls.slice(0, 5).map((url) => (
                      <li key={url} className="truncate">
                        <ExtLink url={url} />
                      </li>
                    ))}
                  </ul>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-fg-2">Nothing has failed.</p>
        )}
      </section>

      <section>
        <SectionTitle aside={total ? `${plural(total, "address", "addresses")} found so far` : null}>Queue</SectionTitle>
        <div className="flex flex-wrap items-center gap-2 pb-2">
          <ToggleGroup
            type="single"
            value={status || "all"}
            className="max-w-full thin-scroll overflow-x-auto"
            aria-label="Status"
            onValueChange={(value) => {
              if (!value) return;
              setStatus(value === "all" ? "" : value);
              setOffset(0);
            }}
          >
            <ToggleGroupItem value="all">All</ToggleGroupItem>
            {TARGET_STATUSES.filter((item) => job.queue[item] || item === status).map((item) => (
              <ToggleGroupItem key={item} value={item}>
                {TARGET_STATUS_LABELS[item]} <span className="tabular-nums">{formatCount(job.queue[item] ?? 0)}</span>
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
          <Select
            value={kind || "all"}
            onValueChange={(value) => {
              setKind(value === "all" ? "" : value);
              setOffset(0);
            }}
          >
            <SelectTrigger className="w-44" aria-label="Kind">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Every kind</SelectItem>
              {TARGET_KINDS.map((item) => (
                <SelectItem key={item} value={item}>
                  {TARGET_KIND_LABELS[item]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {targets.isPending ? (
          <LoadingRows rows={8} />
        ) : targets.isError ? (
          <ErrorNote error={targets.error} onRetry={() => void targets.refetch()} />
        ) : targets.data.items.length ? (
          <div className={cn(targets.isPlaceholderData && "opacity-60")}>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Address</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Kind</TableHead>
                  <TableHead className="text-right">Depth</TableHead>
                  <TableHead className="text-right">Tries</TableHead>
                  <TableHead>Updated</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {targets.data.items.map((target) => (
                  <TableRow key={target.id}>
                    <TableCell className="max-w-xl min-w-64">
                      <span className="block truncate">
                        <ExtLink url={target.url} className="break-normal" />
                      </span>
                      {target.error || target.suggestion ? (
                        <span className="block text-sm break-words text-fg-2">
                          {target.error} {target.suggestion}
                        </span>
                      ) : null}
                    </TableCell>
                    <TableCell>
                      <TargetStatusLabel status={target.status} />
                      {target.error_class ? <span className="block text-sm text-fg-2">{errorLabel(target.error_class)}</span> : null}
                    </TableCell>
                    <TableCell className="whitespace-nowrap">{TARGET_KIND_LABELS[target.kind] ?? target.kind}</TableCell>
                    <TableCell className="text-right">{target.depth}</TableCell>
                    <TableCell className="text-right">{target.attempts}</TableCell>
                    <TableCell className="whitespace-nowrap">{formatAgo(target.updated_at, now)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <Pager total={targets.data.total} limit={LIMIT} offset={offset} onChange={setOffset} noun="addresses" />
          </div>
        ) : (
          <EmptyState title={status || kind ? "Nothing with this status and kind" : "The queue is empty"} className="py-4">
            {status || kind ? "Choose another filter." : active ? "Addresses appear here as soon as the site has been inspected." : "The job ended before any address was queued."}
          </EmptyState>
        )}
      </section>
    </div>
  );
}
