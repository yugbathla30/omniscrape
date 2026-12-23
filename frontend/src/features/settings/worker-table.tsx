import { CircleCheckIcon, UnplugIcon } from "lucide-react";
import { EmptyState } from "@/components/bits";
import { Status } from "@/components/status-label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useNow } from "@/hooks/use-now";
import { formatAgo, formatDuration, secondsBetween } from "@/lib/format";
import type { WorkerOut } from "@/lib/types";

export function WorkerTable({ workers }: { workers: WorkerOut[] }) {
  const now = useNow();
  if (!workers.length) {
    return (
      <EmptyState title="No worker is online" className="py-3">
        Jobs wait in the queue until a worker starts. Start one with the command in the README, and it appears here within seconds.
      </EmptyState>
    );
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Worker</TableHead>
          <TableHead>State</TableHead>
          <TableHead>Bots running</TableHead>
          <TableHead className="text-right">CPU</TableHead>
          <TableHead className="text-right">Memory</TableHead>
          <TableHead>Up for</TableHead>
          <TableHead>Last heard</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {workers.map((worker) => (
          <TableRow key={worker.id}>
            <TableCell className="max-w-56 truncate" title={worker.id}>
              {worker.hostname} <span className="text-fg-2">({worker.pid})</span>
            </TableCell>
            <TableCell>{worker.healthy ? <Status icon={CircleCheckIcon} tone="ok" label="Online" /> : <Status icon={UnplugIcon} tone="bad" label="Not responding" />}</TableCell>
            <TableCell>
              <span className="flex items-center gap-2">
                <span className="flex w-24 gap-px" aria-hidden>
                  {Array.from({ length: Math.min(worker.slots, 24) }, (_, slot) => (
                    <i key={slot} className={slot < worker.busy ? "h-2.5 flex-1 bg-fg-2" : "h-2.5 flex-1 bg-lift"} />
                  ))}
                </span>
                <span className="whitespace-nowrap">
                  {worker.busy} of {worker.slots}
                </span>
              </span>
            </TableCell>
            <TableCell className="text-right">{Math.round(worker.cpu_percent)}%</TableCell>
            <TableCell className="text-right">{Math.round(worker.memory_percent)}%</TableCell>
            <TableCell className="whitespace-nowrap">{formatDuration(secondsBetween(worker.started_at, null, now))}</TableCell>
            <TableCell className="whitespace-nowrap">{formatAgo(worker.heartbeat_at, now)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
