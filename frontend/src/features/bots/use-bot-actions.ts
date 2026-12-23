import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, errorText } from "@/lib/api";
import type { ControlAction } from "@/lib/labels";
import { applyEvent } from "@/lib/live/patch";
import type { BotOut } from "@/lib/types";

function useApplyBot() {
  const client = useQueryClient();
  return (bot: BotOut) => {
    for (const key of applyEvent(client, { type: "bot.updated", job_id: bot.job_id, data: bot })) void client.invalidateQueries({ queryKey: key });
  };
}

export function useBotAction(bot: Pick<BotOut, "id">) {
  const applyBot = useApplyBot();
  return useMutation({
    mutationFn: (action: ControlAction) => api.bots.act(bot.id, action),
    onSuccess: applyBot,
    onError: (error) => toast.error(errorText(error)),
  });
}

export function useRenameBot(bot: Pick<BotOut, "id">) {
  const applyBot = useApplyBot();
  return useMutation({
    mutationFn: (name: string) => api.bots.rename(bot.id, name),
    onSuccess: applyBot,
    onError: (error) => toast.error(errorText(error)),
  });
}
