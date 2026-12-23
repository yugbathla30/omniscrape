import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link, useSearchParams } from "react-router";
import { PageHeader } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { LogStream } from "@/features/logs/log-stream";
import { api } from "@/lib/api";
import { keys } from "@/lib/keys";
import { STATUS_LABELS } from "@/lib/labels";

export default function LogsPage() {
  const [params, setParams] = useSearchParams();
  const jobId = params.get("job");
  const jobQuery = { limit: 100 };
  const jobs = useQuery({ queryKey: keys.jobList(jobQuery), queryFn: ({ signal }) => api.jobs.list(jobQuery, signal) });
  const activeQuery = { active: true, limit: 200 };
  const everyBot = useQuery({ queryKey: keys.botList(activeQuery), queryFn: ({ signal }) => api.bots.list(activeQuery, signal), enabled: !jobId });
  const jobBots = useQuery({ queryKey: keys.jobBots(jobId ?? ""), queryFn: ({ signal }) => api.jobs.bots(jobId ?? "", signal), enabled: Boolean(jobId) });
  const names = useMemo(() => new Map((jobs.data?.items ?? []).map((job) => [job.id, job.name])), [jobs.data]);
  const bots = (jobId ? jobBots.data : everyBot.data?.items) ?? [];

  return (
    <div className="flex h-[calc(100dvh-10.5rem)] min-h-96 flex-col md:h-[calc(100dvh-4.5rem)]">
      <PageHeader title="Logs" note={jobId ? null : "Every running job, from the moment you opened this screen. Pick a job to read its full log."}>
        <Select value={jobId ?? "all"} onValueChange={(value) => setParams(value === "all" ? {} : { job: value }, { replace: true })}>
          <SelectTrigger className="w-64" aria-label="Job">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">Every job, live</SelectItem>
            {jobs.data?.items.map((job) => (
              <SelectItem key={job.id} value={job.id} hint={STATUS_LABELS[job.status].label}>
                {job.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {jobId ? (
          <Button asChild variant="outline">
            <Link to={`/jobs/${jobId}`}>Open the job</Link>
          </Button>
        ) : null}
      </PageHeader>
      <LogStream key={jobId ?? "all"} jobId={jobId} bots={bots} jobNames={jobId ? undefined : names} className="flex-1" />
    </div>
  );
}
