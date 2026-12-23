import { CopyPlusIcon, EllipsisIcon, PauseIcon, PlayIcon, RotateCwIcon, SquareIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useJobActions } from "@/features/jobs/use-job-actions";
import { plural } from "@/lib/format";
import { availableActions } from "@/lib/labels";
import { ACTIVE_JOB_STATUSES, type JobOut } from "@/lib/types";

/** Everything you can do to a job. `compact` puts it all in one menu, for table rows. */
export function JobControls({ job, compact }: { job: JobOut; compact?: boolean }) {
  const { act, rerun, remove } = useJobActions(job);
  const [asking, setAsking] = useState<"stop" | "delete" | null>(null);
  const available = availableActions(job);
  const active = ACTIVE_JOB_STATUSES.includes(job.status);
  const busy = act.isPending || rerun.isPending || remove.isPending;

  const pause = available.includes("pause");
  const resume = available.includes("resume");
  const stop = available.includes("stop");

  return (
    <>
      <div className="flex items-center gap-2">
        {!compact && pause ? (
          <Button variant="secondary" disabled={busy} onClick={() => act.mutate("pause")}>
            <PauseIcon /> Pause
          </Button>
        ) : null}
        {!compact && resume ? (
          <Button disabled={busy} onClick={() => act.mutate("resume")}>
            <PlayIcon /> Resume
          </Button>
        ) : null}
        {!compact && stop ? (
          <Button variant="outline" disabled={busy} onClick={() => setAsking("stop")}>
            <SquareIcon /> Stop
          </Button>
        ) : null}
        {!compact && !active ? (
          <Button variant="secondary" disabled={busy} onClick={() => rerun.mutate()}>
            <RotateCwIcon /> Run again
          </Button>
        ) : null}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size={compact ? "icon-xs" : "icon"} aria-label={`Actions for ${job.name}`}>
              <EllipsisIcon />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {compact && pause ? (
              <DropdownMenuItem onSelect={() => act.mutate("pause")}>
                <PauseIcon /> Pause
              </DropdownMenuItem>
            ) : null}
            {compact && resume ? (
              <DropdownMenuItem onSelect={() => act.mutate("resume")}>
                <PlayIcon /> Resume
              </DropdownMenuItem>
            ) : null}
            {compact && stop ? (
              <DropdownMenuItem onSelect={() => setAsking("stop")}>
                <SquareIcon /> Stop
              </DropdownMenuItem>
            ) : null}
            {compact || active ? (
              <DropdownMenuItem onSelect={() => rerun.mutate()}>
                <RotateCwIcon /> Run again
              </DropdownMenuItem>
            ) : null}
            <DropdownMenuItem asChild>
              <Link to={`/new?from=${job.id}`}>
                <CopyPlusIcon /> Edit as a new crawl
              </Link>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" disabled={active} onSelect={() => setAsking("delete")}>
              <Trash2Icon /> {active ? "Delete (stop it first)" : "Delete"}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      <AlertDialog open={asking !== null} onOpenChange={(open) => !open && setAsking(null)}>
        <AlertDialogContent>
          <AlertDialogTitle>{asking === "delete" ? `Delete ${job.name}?` : `Stop ${job.name}?`}</AlertDialogTitle>
          <AlertDialogDescription>
            {asking === "delete"
              ? `This removes the job with its ${plural(job.records_extracted, "record")}, pages, log and exports. It can't be undone.`
              : "Bots finish the page they are on and stop. What they have collected is kept, but the job can't be resumed. To take a break, pause it instead."}
          </AlertDialogDescription>
          <AlertDialogFooter>
            <AlertDialogCancel>{asking === "delete" ? "Keep it" : "Keep it running"}</AlertDialogCancel>
            <AlertDialogAction onClick={() => (asking === "delete" ? remove.mutate() : act.mutate("stop"))}>{asking === "delete" ? "Delete job" : "Stop job"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
