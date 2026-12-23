import { useQuery } from "@tanstack/react-query";
import { PlusIcon, SearchIcon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { EmptyState, ErrorNote, LoadingRows, PageHeader, Pager } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { JobTable } from "@/features/jobs/job-table";
import { useDebounced } from "@/hooks/use-debounced";
import { api } from "@/lib/api";
import { keys } from "@/lib/keys";
import { ACTIVE_JOB_STATUSES, type JobStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

const GROUPS: { value: string; label: string; statuses: readonly JobStatus[] }[] = [
  { value: "all", label: "All", statuses: [] },
  { value: "active", label: "Active", statuses: ACTIVE_JOB_STATUSES },
  { value: "completed", label: "Completed", statuses: ["completed"] },
  { value: "failed", label: "Failed", statuses: ["failed"] },
  { value: "stopped", label: "Stopped", statuses: ["stopped"] },
];
const LIMIT = 25;

export default function JobsPage() {
  const [params, setParams] = useSearchParams();
  const group = GROUPS.find((item) => item.value === params.get("status")) ?? (GROUPS[0] as (typeof GROUPS)[number]);
  const projectId = params.get("project") ?? "";
  const offset = Number(params.get("offset")) || 0;
  const [search, setSearch] = useState(params.get("q") ?? "");
  const settled = useDebounced(search.trim());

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
  useEffect(() => {
    if (settled !== (params.get("q") ?? "")) change({ q: settled });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only a settled search changes the address
  }, [settled]);

  const query = { status: group.statuses, project_id: projectId, search: settled, limit: LIMIT, offset };
  const jobs = useQuery({ queryKey: keys.jobList(query), queryFn: ({ signal }) => api.jobs.list(query, signal), placeholderData: (old) => old });
  const projects = useQuery({ queryKey: keys.projects, queryFn: ({ signal }) => api.projects.list(signal) });
  const names = useMemo(() => new Map((projects.data?.items ?? []).map((item) => [item.id, item.name])), [projects.data]);
  const narrowed = Boolean(settled || projectId || group.statuses.length);

  return (
    <>
      <PageHeader title="Jobs" />
      <div className="flex flex-wrap items-center gap-2 pb-4">
        <ToggleGroup type="single" value={group.value} onValueChange={(value) => value && change({ status: value === "all" ? "" : value })} aria-label="Status" className="max-w-full overflow-x-auto">
          {GROUPS.map((item) => (
            <ToggleGroupItem key={item.value} value={item.value}>
              {item.label}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
        {(projects.data?.total ?? 0) > 1 ? (
          <Select value={projectId || "all"} onValueChange={(value) => change({ project: value === "all" ? "" : value })}>
            <SelectTrigger className="min-w-36 flex-1 sm:w-44 sm:flex-none" aria-label="Project">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Every project</SelectItem>
              {projects.data?.items.map((item) => (
                <SelectItem key={item.id} value={item.id}>
                  {item.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : null}
        <div className="relative min-w-48 flex-1 sm:max-w-xs">
          <SearchIcon className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-fg-3" aria-hidden />
          <Input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search jobs" aria-label="Search jobs" className="pl-8" />
        </div>
      </div>
      {jobs.isPending ? (
        <LoadingRows rows={8} />
      ) : jobs.isError ? (
        <ErrorNote error={jobs.error} onRetry={() => void jobs.refetch()} />
      ) : jobs.data.items.length ? (
        <div className={cn(jobs.isPlaceholderData && "opacity-60")}>
          <JobTable jobs={jobs.data.items} projects={(projects.data?.total ?? 0) > 1 ? names : undefined} />
          <Pager total={jobs.data.total} limit={LIMIT} offset={offset} onChange={(next) => change({ offset: next ? String(next) : "" })} noun="jobs" />
        </div>
      ) : narrowed ? (
        <EmptyState
          title="No jobs match"
          action={
            <Button
              variant="outline"
              onClick={() => {
                setSearch("");
                setParams({}, { replace: true });
              }}
            >
              Clear filters
            </Button>
          }
        />
      ) : (
        <EmptyState
          title="No jobs yet"
          action={
            <Button asChild>
              <Link to="/new">
                <PlusIcon /> New crawl
              </Link>
            </Button>
          }
        >
          A job is one crawl: where it starts, what it collects, and the bots that do the work.
        </EmptyState>
      )}
    </>
  );
}
