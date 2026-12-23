import { Link } from "react-router";
import { ThinBand } from "@/components/band";
import { StatusLabel } from "@/components/status-label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { addressParts } from "@/features/jobs/job-band";
import { JobControls } from "@/features/jobs/job-controls";
import { useNow } from "@/hooks/use-now";
import { formatAgo, formatCount, formatDuration, secondsBetween } from "@/lib/format";
import { errorLabel, shownStatus } from "@/lib/labels";
import type { JobOut } from "@/lib/types";
import { shortUrl } from "@/lib/url";

export function JobTable({ jobs, projects }: { jobs: JobOut[]; projects?: ReadonlyMap<string, string> }) {
  const now = useNow();
  return (
    <>
      <Table className="hidden md:table">
        <TableHeader>
          <TableRow>
            <TableHead>Job</TableHead>
            <TableHead>Status</TableHead>
            <TableHead className="w-44">Addresses</TableHead>
            <TableHead className="text-right">Pages</TableHead>
            <TableHead className="text-right">Records</TableHead>
            <TableHead className="text-right">Failed</TableHead>
            <TableHead>Took</TableHead>
            <TableHead>Created</TableHead>
            <TableHead>
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {jobs.map((job) => (
            <TableRow key={job.id}>
              <TableCell className="max-w-80 min-w-48">
                <Link to={`/jobs/${job.id}`} className="block truncate font-medium link" title={job.name}>
                  {job.name}
                </Link>
                <span className="block truncate text-sm text-fg-2" title={job.config.start_urls.join("\n")}>
                  {shortUrl(job.config.start_urls[0] ?? "")}
                  {job.config.start_urls.length > 1 ? ` and ${job.config.start_urls.length - 1} more` : ""}
                  {projects?.has(job.project_id) ? `, in ${projects.get(job.project_id)}` : ""}
                </span>
              </TableCell>
              <TableCell>
                <StatusLabel status={shownStatus(job)} />
                {job.error_class ? <span className="block text-sm text-fg-2">{errorLabel(job.error_class)}</span> : null}
              </TableCell>
              <TableCell className="pt-5">
                <ThinBand parts={addressParts(job)} />
              </TableCell>
              <TableCell className="text-right">{formatCount(job.pages_crawled)}</TableCell>
              <TableCell className="text-right">{formatCount(job.records_extracted)}</TableCell>
              <TableCell className="text-right">{formatCount(job.failed_requests)}</TableCell>
              <TableCell className="whitespace-nowrap">{formatDuration(secondsBetween(job.started_at, job.finished_at, now))}</TableCell>
              <TableCell className="whitespace-nowrap">{formatAgo(job.created_at, now)}</TableCell>
              <TableCell className="text-right">
                <JobControls job={job} compact />
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <ul className="divide-y divide-line border-y border-line md:hidden">
        {jobs.map((job) => (
          <li key={job.id} className="flex items-start gap-2 py-3">
            <div className="min-w-0 flex-1 space-y-0.5">
              <Link to={`/jobs/${job.id}`} className="block truncate font-medium link">
                {job.name}
              </Link>
              <p className="truncate text-sm text-fg-2">{shortUrl(job.config.start_urls[0] ?? "")}</p>
              <ThinBand parts={addressParts(job)} className="my-2" />
              <p className="dense text-sm">
                {formatCount(job.pages_crawled)} pages, {formatCount(job.records_extracted)} records, {formatCount(job.failed_requests)} failed
              </p>
              <div className="flex flex-wrap items-center gap-x-3 text-sm">
                <StatusLabel status={shownStatus(job)} />
                <span className="text-fg-2">{formatAgo(job.created_at, now)}</span>
              </div>
            </div>
            <JobControls job={job} compact />
          </li>
        ))}
      </ul>
    </>
  );
}
