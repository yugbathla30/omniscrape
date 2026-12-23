import { useQuery } from "@tanstack/react-query";
import { DownloadIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Band } from "@/components/band";
import { EmptyState, ErrorNote, ExtLink, LoadingRows, PageHeader } from "@/components/bits";
import { StatusLabel } from "@/components/status-label";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ExportDialog } from "@/features/exports/export-dialog";
import { ExportTable } from "@/features/exports/export-table";
import { addressParts } from "@/features/jobs/job-band";
import { JobControls } from "@/features/jobs/job-controls";
import { JobLive } from "@/features/jobs/job-live";
import { JobPages } from "@/features/jobs/job-pages";
import { JobQueue } from "@/features/jobs/job-queue";
import { JobSettings, JobSite } from "@/features/jobs/job-settings";
import { JobSites } from "@/features/jobs/job-sites";
import { OpenDataWay } from "@/features/sources/open-data-offer";
import { ResultsExplorer } from "@/features/records/results-explorer";
import { useNow } from "@/hooks/use-now";
import { api, ApiError } from "@/lib/api";
import { formatBytes, formatCompact, formatCount, formatDuration, plural, secondsBetween } from "@/lib/format";
import { keys } from "@/lib/keys";
import { shownStatus } from "@/lib/labels";
import { ACTIVE_JOB_STATUSES, type JobOut } from "@/lib/types";

const TABS = ["live", "sites", "results", "pages", "queue", "site", "exports", "settings"] as const;
type Tab = (typeof TABS)[number];

export default function JobPage() {
  const { jobId = "", tab } = useParams();
  const navigate = useNavigate();
  const job = useQuery({
    queryKey: keys.job(jobId),
    queryFn: ({ signal }) => api.jobs.get(jobId, signal),
    refetchInterval: ({ state }) => (state.data && ACTIVE_JOB_STATUSES.includes(state.data.status) ? 15_000 : false),
  });
  const current: Tab = TABS.includes(tab as Tab) ? (tab as Tab) : "live";

  // On a narrow screen the open tab can sit outside the scrolling tab row.
  const loaded = job.isSuccess;
  useEffect(() => {
    if (loaded) document.getElementById("job-tabs")?.querySelector("[data-state=active]")?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [loaded, current]);

  if (job.isPending) return <LoadingRows rows={8} />;
  if (job.isError) {
    if (job.error instanceof ApiError && job.error.status === 404) {
      return (
        <EmptyState
          title="This job does not exist"
          action={
            <Button asChild>
              <Link to="/jobs">All jobs</Link>
            </Button>
          }
        >
          It may have been deleted.
        </EmptyState>
      );
    }
    return <ErrorNote error={job.error} onRetry={() => void job.refetch()} />;
  }

  const data = job.data;
  const failures = (data.queue.failed ?? 0) + (data.queue.blocked ?? 0);
  const sites = new Set(data.config.start_urls.map((url) => new URL(url).hostname.replace(/^www\./, ""))).size;
  return (
    <>
      <PageHeader title={data.name} note={<Intro job={data} />}>
        <StatusLabel status={shownStatus(data)} className="mr-2" />
        <JobControls job={data} />
      </PageHeader>
      {data.error || data.suggestion ? (
        <div className="space-y-1 pb-5">
          {data.error ? <ErrorNote error={data.error} /> : null}
          {data.suggestion ? <p className="max-w-[75ch] pl-3.5">{data.suggestion}</p> : null}
          <OpenDataWay urls={data.config.start_urls} />
        </div>
      ) : null}
      <Counters job={data} />
      <Tabs value={current} onValueChange={(next) => void navigate(next === "live" ? `/jobs/${jobId}` : `/jobs/${jobId}/${next}`, { replace: true })} className="pt-6">
        <TabsList id="job-tabs">
          <TabsTrigger value="live">{ACTIVE_JOB_STATUSES.includes(data.status) ? "Live" : "Bots and log"}</TabsTrigger>
          {sites > 1 ? (
            <TabsTrigger value="sites">
              Sites <Count value={sites} />
            </TabsTrigger>
          ) : null}
          <TabsTrigger value="results">
            Results <Count value={data.records_extracted} />
          </TabsTrigger>
          <TabsTrigger value="pages">
            Pages <Count value={data.pages_crawled} />
          </TabsTrigger>
          <TabsTrigger value="queue">
            Queue and failures <Count value={failures} />
          </TabsTrigger>
          <TabsTrigger value="site">Site and plan</TabsTrigger>
          <TabsTrigger value="exports">Exports</TabsTrigger>
          <TabsTrigger value="settings">Settings used</TabsTrigger>
        </TabsList>
        <TabsContent value="live" className="pt-5">
          <JobLive key={jobId} job={data} />
        </TabsContent>
        <TabsContent value="sites" className="pt-5">
          <JobSites job={data} />
        </TabsContent>
        <TabsContent value="results" className="pt-5">
          <ResultsExplorer key={jobId} job={data} />
        </TabsContent>
        <TabsContent value="pages" className="pt-5">
          <JobPages job={data} />
        </TabsContent>
        <TabsContent value="queue" className="pt-5">
          <JobQueue job={data} />
        </TabsContent>
        <TabsContent value="site" className="pt-5">
          <JobSite job={data} />
        </TabsContent>
        <TabsContent value="exports" className="pt-5">
          <JobExports job={data} />
        </TabsContent>
        <TabsContent value="settings" className="pt-5">
          <JobSettings job={data} />
        </TabsContent>
      </Tabs>
    </>
  );
}

const Count = ({ value }: { value: number }) => (value ? <span className="font-normal text-fg-2 tabular-nums">{formatCompact(value)}</span> : null);

function Intro({ job }: { job: JobOut }) {
  const [first, ...others] = job.config.start_urls;
  return (
    <>
      <p>
        {first ? <ExtLink url={first} /> : null}
        {others.length ? ` and ${others.length} more` : null}
      </p>
      {job.instruction ? <p className="line-clamp-3 break-words text-fg">{job.instruction}</p> : null}
    </>
  );
}

function Counters({ job }: { job: JobOut }) {
  const now = useNow();
  const { record_counts: counts } = job;
  const waiting = counts.raw ?? 0;
  const checked = [
    waiting ? `${formatCount(waiting)} still to be checked` : null,
    counts.duplicate ? `${plural(counts.duplicate, "repeat")} merged` : null,
    counts.invalid ? `${formatCount(counts.invalid)} incomplete` : null,
  ].filter(Boolean);
  const facts = [
    `${job.finished_at ? "Took" : "Running for"} ${formatDuration(secondsBetween(job.started_at, job.finished_at, now))}`,
    `${formatBytes(job.bytes_downloaded)} downloaded`,
    `Stops at ${formatCount(job.config.max_pages)} pages`,
  ];
  return (
    <section aria-label="Progress" className="space-y-2.5">
      <div className="grid gap-2 lg:grid-cols-[minmax(13rem,1fr)_minmax(0,4fr)]">
        <Band label="Records" share parts={[{ key: "records", tone: "records", value: job.records_extracted, label: job.records_extracted === 1 ? "Record" : "Records", detail: checked.join(", ") || (job.records_extracted ? "All passed the checks" : job.finished_at ? "None found" : "None yet"), to: `/jobs/${job.id}/results` }]} />
        <Band label="Addresses" share parts={addressParts(job, true)} className="content-stretch" />
      </div>
      <ul className="flex flex-wrap gap-x-6 gap-y-1 text-sm text-fg-2">
        {facts.map((fact) => (
          <li key={fact}>{fact}</li>
        ))}
      </ul>
    </section>
  );
}

function JobExports({ job }: { job: JobOut }) {
  const [open, setOpen] = useState(false);
  const button = (
    <Button onClick={() => setOpen(true)} disabled={!job.records_extracted}>
      <DownloadIcon /> Export records
    </Button>
  );
  return (
    <div className="space-y-4">
      {button}
      <ExportTable
        jobId={job.id}
        empty={
          <EmptyState title="No exports of this job yet" className="py-2">
            {job.records_extracted ? "Choose the records, fields and format. The file is kept here for downloading again." : "There is nothing to export until the bots find some records."}
          </EmptyState>
        }
      />
      <ExportDialog jobId={job.id} open={open} onOpenChange={setOpen} defaultFormat={job.config.output_format} />
    </div>
  );
}
