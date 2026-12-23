import { useQuery } from "@tanstack/react-query";
import { BanIcon, CircleAlertIcon, CircleCheckIcon, CircleDashedIcon, ClockIcon } from "lucide-react";
import { Link } from "react-router";
import { ErrorNote, ExtLink, LoadingRows } from "@/components/bits";
import { Status } from "@/components/status-label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useOpenData } from "@/hooks/use-open-data";
import { api } from "@/lib/api";
import { formatCount, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { ACTIVE_JOB_STATUSES, type JobOut, type SiteOut } from "@/lib/types";

/** What came of a site. Data first: a site that gave records went well, even if some of its pages were closed. */
function outcome(site: SiteOut, active: boolean) {
  if (site.records) return { icon: CircleCheckIcon, tone: "ok", label: "Has data" } as const;
  if (active && site.waiting) return { icon: ClockIcon, tone: "plain", label: "Waiting" } as const;
  if (site.error_class === "robots_disallowed") return { icon: BanIcon, tone: "warn", label: "Not allowed" } as const;
  if (site.closed) return { icon: BanIcon, tone: "warn", label: "Closed to bots" } as const;
  if (site.failed) return { icon: CircleAlertIcon, tone: "bad", label: "Failed" } as const;
  return { icon: CircleDashedIcon, tone: "quiet", label: site.read ? "Nothing found" : "Not read" } as const;
}

export function JobSites({ job }: { job: JobOut }) {
  const active = ACTIVE_JOB_STATUSES.includes(job.status);
  const sites = useQuery({ queryKey: keys.jobPart(job.id, "sites", active), queryFn: ({ signal }) => api.jobs.sites(job.id, signal), refetchInterval: active ? 5000 : false });
  const openData = useOpenData(job.config.start_urls);
  if (sites.isPending) return <LoadingRows rows={8} />;
  if (sites.isError) return <ErrorNote error={sites.error} onRetry={() => void sites.refetch()} />;
  const rows = sites.data.map((site) => ({ ...site, result: outcome(site, active), offer: openData.find((item) => item.url === site.url) }));
  const good = rows.filter((row) => row.records).length;
  return (
    <div className="space-y-3">
      <p>
        {good} of {plural(rows.length, "site")} gave data.
      </p>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Site</TableHead>
            <TableHead>Result</TableHead>
            <TableHead className="text-right">Records</TableHead>
            <TableHead className="text-right">Pages read</TableHead>
            <TableHead className="text-right">Closed or failed</TableHead>
            <TableHead>Why</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.domain}>
              <TableCell className="min-w-44">
                <span className="block font-medium">{row.domain}</span>
                <span className="block max-w-72 truncate text-sm">
                  <ExtLink url={row.url} className="break-normal" />
                </span>
              </TableCell>
              <TableCell>
                <Status {...row.result} />
              </TableCell>
              <TableCell className="text-right">{formatCount(row.records)}</TableCell>
              <TableCell className="text-right">{formatCount(row.read)}</TableCell>
              <TableCell className="text-right">{formatCount(row.closed + row.failed)}</TableCell>
              <TableCell className="min-w-56">
                {row.records ? null : <span className="block">{row.error}</span>}
                {!row.records && row.offer ? (
                  <Link to={`/new?source=${row.offer.source.id}&preset=${row.offer.preset.id}`} className="link">
                    Use its data feed instead
                  </Link>
                ) : null}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
