import { useQuery } from "@tanstack/react-query";
import { PlusIcon } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { EmptyState, ErrorNote, LoadingRows, PageHeader } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ResultsExplorer } from "@/features/records/results-explorer";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { keys } from "@/lib/keys";

/** The results table for any job. Opens on the latest job that found something. */
export default function ResultsPage() {
  const [params, setParams] = useSearchParams();
  const query = { limit: 100 };
  const jobs = useQuery({ queryKey: keys.jobList(query), queryFn: ({ signal }) => api.jobs.list(query, signal) });
  const chosen = params.get("job") ?? jobs.data?.items.find((job) => job.records_extracted > 0)?.id ?? "";
  const job = useQuery({ queryKey: keys.job(chosen), queryFn: ({ signal }) => api.jobs.get(chosen, signal), enabled: chosen !== "" });

  return (
    <>
      <PageHeader title="Results">
        {jobs.data?.items.length ? (
          <Select value={chosen} onValueChange={(id) => setParams({ job: id })}>
            <SelectTrigger className="w-72" aria-label="Job">
              <SelectValue placeholder="Choose a job" />
            </SelectTrigger>
            <SelectContent>
              {jobs.data.items.map((item) => (
                <SelectItem key={item.id} value={item.id} hint={plural(item.records_extracted, "record")}>
                  {item.name}
                </SelectItem>
              ))}
              {job.data && !jobs.data.items.some((item) => item.id === chosen) ? <SelectItem value={chosen}>{job.data.name}</SelectItem> : null}
            </SelectContent>
          </Select>
        ) : null}
        {chosen ? (
          <Button asChild variant="outline">
            <Link to={`/jobs/${chosen}`}>Open the job</Link>
          </Button>
        ) : null}
      </PageHeader>
      {jobs.isPending ? (
        <LoadingRows rows={8} />
      ) : jobs.isError ? (
        <ErrorNote error={jobs.error} onRetry={() => void jobs.refetch()} />
      ) : !chosen ? (
        <EmptyState
          title="No results yet"
          action={
            <Button asChild>
              <Link to="/new">
                <PlusIcon /> New crawl
              </Link>
            </Button>
          }
        >
          Records from your crawls appear here to search, filter, check and export.
        </EmptyState>
      ) : job.isPending ? (
        <LoadingRows rows={8} />
      ) : job.isError ? (
        <ErrorNote error={job.error} onRetry={() => void job.refetch()} />
      ) : (
        <ResultsExplorer key={chosen} job={job.data} />
      )}
    </>
  );
}
