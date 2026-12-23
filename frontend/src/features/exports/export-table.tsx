import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleAlertIcon, CircleCheckIcon, ClockIcon, DownloadIcon, LoaderIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { ErrorNote, LoadingRows, Pager } from "@/components/bits";
import { Confirm } from "@/components/confirm";
import { Status } from "@/components/status-label";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, errorText } from "@/lib/api";
import { formatBytes, formatCount, formatDateTime } from "@/lib/format";
import { keys } from "@/lib/keys";
import type { ExportOut, ExportStatus } from "@/lib/types";

const STATUS = {
  queued: { icon: ClockIcon, tone: "quiet", label: "Queued" },
  running: { icon: LoaderIcon, tone: "plain", label: "Writing" },
  completed: { icon: CircleCheckIcon, tone: "ok", label: "Ready" },
  failed: { icon: CircleAlertIcon, tone: "bad", label: "Failed" },
} as const satisfies Record<ExportStatus, unknown>;

const LIMIT = 50;

export function ExportTable({ jobId, empty }: { jobId?: string; empty: React.ReactNode }) {
  const client = useQueryClient();
  const [offset, setOffset] = useState(0);
  const query = { job_id: jobId, limit: LIMIT, offset };
  const list = useQuery({
    queryKey: keys.exportList(query),
    queryFn: ({ signal }) => api.exports.list(query, signal),
    placeholderData: (old) => old,
    refetchInterval: ({ state }) => (state.data?.items.some((item) => item.status === "queued" || item.status === "running") ? 4000 : false),
  });
  const formats = useQuery({ queryKey: keys.exportFormats, queryFn: ({ signal }) => api.exports.formats(signal), staleTime: Infinity });
  const remove = useMutation({
    mutationFn: api.exports.remove,
    onSuccess: () => {
      toast.success("Export deleted");
      void client.invalidateQueries({ queryKey: keys.exportLists });
    },
    onError: (error) => toast.error(errorText(error)),
  });

  if (list.isPending) return <LoadingRows />;
  if (list.isError) return <ErrorNote error={list.error} onRetry={() => void list.refetch()} />;
  if (!list.data.total) return empty;
  const label = (item: ExportOut) => formats.data?.find((format) => format.format === item.format)?.label ?? item.format.toUpperCase();

  return (
    <>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Status</TableHead>
            {jobId ? null : <TableHead>Job</TableHead>}
            <TableHead>Format</TableHead>
            <TableHead className="text-right">Records</TableHead>
            <TableHead className="text-right">Size</TableHead>
            <TableHead>Created</TableHead>
            <TableHead>
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {list.data.items.map((item) => (
            <TableRow key={item.id}>
              <TableCell>
                <Status {...STATUS[item.status]} />
                {item.error ? <p className="max-w-md pt-0.5 text-sm break-words whitespace-normal text-fg-2">{item.error}</p> : null}
              </TableCell>
              {jobId ? null : (
                <TableCell className="max-w-64">
                  <Link to={`/jobs/${item.job_id}/exports`} className="block truncate link">
                    {item.job_name ?? "Open job"}
                  </Link>
                </TableCell>
              )}
              <TableCell className="whitespace-nowrap">{label(item)}</TableCell>
              <TableCell className="text-right">{item.status === "completed" ? formatCount(item.record_count) : "–"}</TableCell>
              <TableCell className="text-right whitespace-nowrap">{formatBytes(item.file_size)}</TableCell>
              <TableCell className="whitespace-nowrap">{formatDateTime(item.created_at)}</TableCell>
              <TableCell className="text-right whitespace-nowrap">
                <span className="inline-flex items-center gap-1">
                  {item.status === "completed" && item.format !== "postgres_table" ? (
                    <Button asChild variant="secondary" size="xs">
                      <a href={api.exports.downloadUrl(item.id)} download title={item.file_name ?? undefined}>
                        <DownloadIcon className="size-3.5!" /> Download
                      </a>
                    </Button>
                  ) : item.status === "completed" ? (
                    <span className="pr-2 text-fg-2">In the table {item.file_name}</span>
                  ) : null}
                  <Confirm
                    title="Delete this export?"
                    action="Delete export"
                    onConfirm={() => remove.mutate(item.id)}
                    trigger={
                      <Button variant="ghost" size="icon-xs" aria-label={`Delete the ${label(item)} export`}>
                        <Trash2Icon className="size-3.5" />
                      </Button>
                    }
                  >
                    The file is removed from the server. The records stay, so you can export them again.
                  </Confirm>
                </span>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <Pager total={list.data.total} limit={LIMIT} offset={offset} onChange={setOffset} noun="exports" />
    </>
  );
}
