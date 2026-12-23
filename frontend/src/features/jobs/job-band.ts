import type { BandPart } from "@/components/band";
import type { JobOut } from "@/lib/types";

/** Where the addresses of a job stand. Together they are everything the job knows about. */
export function addressParts(job: JobOut, link?: boolean): BandPart[] {
  const { queue } = job;
  const queueTab = link ? `/jobs/${job.id}/queue` : undefined;
  const parts: BandPart[] = [
    { key: "done", tone: "pages", value: queue.done ?? 0, label: "Read", to: link ? `/jobs/${job.id}/pages` : undefined },
    { key: "waiting", tone: "waiting", value: (queue.pending ?? 0) + (queue.leased ?? 0), label: "Waiting", to: queueTab },
    { key: "blocked", tone: "attention", value: queue.blocked ?? 0, label: "Closed to bots", to: queueTab },
    { key: "failed", tone: "failed", value: queue.failed ?? 0, label: "Failed", to: queueTab },
    { key: "skipped", tone: "neutral", value: queue.skipped ?? 0, label: "Skipped", to: queueTab },
  ];
  return parts.filter((part) => part.value > 0 || part.key === "done");
}
