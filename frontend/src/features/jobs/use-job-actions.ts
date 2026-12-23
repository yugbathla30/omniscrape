import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { toast } from "sonner";
import { api, errorText } from "@/lib/api";
import { keys } from "@/lib/keys";
import type { ControlAction } from "@/lib/labels";
import { applyEvent } from "@/lib/live/patch";
import type { JobOut } from "@/lib/types";

const fail = (error: unknown) => void toast.error(errorText(error));

export function useJobActions(job: Pick<JobOut, "id" | "name">) {
  const client = useQueryClient();
  const navigate = useNavigate();

  const act = useMutation({
    mutationFn: (action: ControlAction) => api.jobs.act(job.id, action),
    onSuccess: (updated) => {
      for (const key of applyEvent(client, { type: "job.updated", job_id: updated.id, data: updated })) void client.invalidateQueries({ queryKey: key });
      void client.invalidateQueries({ queryKey: keys.jobBots(job.id) });
      void client.invalidateQueries({ queryKey: keys.botLists });
    },
    onError: fail,
  });

  const rerun = useMutation({
    mutationFn: () => api.jobs.rerun(job.id),
    onSuccess: (created) => {
      client.setQueryData(keys.job(created.id), created);
      void client.invalidateQueries({ queryKey: keys.jobLists });
      void client.invalidateQueries({ queryKey: keys.overview() });
      toast.success(`Started ${created.name}`);
      void navigate(`/jobs/${created.id}`);
    },
    onError: fail,
  });

  const remove = useMutation({
    mutationFn: () => api.jobs.remove(job.id),
    onSuccess: () => {
      toast.success(`Deleted ${job.name}`);
      if (window.location.pathname.startsWith(`/jobs/${job.id}`)) void navigate("/jobs");
      client.removeQueries({ queryKey: keys.job(job.id) });
      for (const key of [keys.jobLists, keys.botLists, keys.exportLists, keys.overview(), keys.projects]) void client.invalidateQueries({ queryKey: key });
    },
    onError: fail,
  });

  return { act, rerun, remove };
}
