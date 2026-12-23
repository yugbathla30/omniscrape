import { PauseIcon, PlayIcon, SquareIcon } from "lucide-react";
import { Confirm } from "@/components/confirm";
import { Button } from "@/components/ui/button";
import { useBotAction } from "@/features/bots/use-bot-actions";
import { availableActions } from "@/lib/labels";
import type { BotOut } from "@/lib/types";

export function BotControls({ bot }: { bot: BotOut }) {
  const action = useBotAction(bot);
  const available = availableActions(bot);
  if (!available.length) return null;
  return (
    <div className="flex gap-2">
      {available.includes("pause") ? (
        <Button variant="secondary" size="sm" disabled={action.isPending} onClick={() => action.mutate("pause")}>
          <PauseIcon /> Pause<span className="sr-only"> {bot.name}</span>
        </Button>
      ) : null}
      {available.includes("resume") ? (
        <Button variant="secondary" size="sm" disabled={action.isPending} onClick={() => action.mutate("resume")}>
          <PlayIcon /> Resume<span className="sr-only"> {bot.name}</span>
        </Button>
      ) : null}
      <Confirm
        title={`Stop ${bot.name}?`}
        action="Stop bot"
        onConfirm={() => action.mutate("stop")}
        trigger={
          <Button variant="ghost" size="sm" disabled={action.isPending}>
            <SquareIcon /> Stop<span className="sr-only"> {bot.name}</span>
          </Button>
        }
      >
        A stopped bot can't be started again. Work it has already saved is kept, and the other bots carry on.
      </Confirm>
    </div>
  );
}
