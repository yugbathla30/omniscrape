import { CheckIcon, PencilIcon, XIcon } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tooltip } from "@/components/ui/tooltip";
import { useRenameBot } from "@/features/bots/use-bot-actions";
import type { BotOut } from "@/lib/types";

/** The bot's name. The name opens its details, the pencil renames it in place. */
export function BotName({ bot, onOpen }: { bot: BotOut; onOpen?: () => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  const rename = useRenameBot(bot);

  if (draft !== null) {
    const name = draft.trim();
    return (
      <form
        className="flex w-full items-center gap-1"
        onSubmit={(event) => {
          event.preventDefault();
          if (!name || name === bot.name) return setDraft(null);
          rename.mutate(name, { onSuccess: () => setDraft(null) });
        }}
      >
        <Input
          autoFocus
          value={draft}
          maxLength={120}
          aria-label="Bot name"
          className="h-7 text-base"
          onChange={(event) => setDraft(event.target.value)}
          onFocus={(event) => event.target.select()}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.stopPropagation();
              setDraft(null);
            }
          }}
        />
        <Button type="submit" variant="ghost" size="icon-xs" disabled={!name || rename.isPending} aria-label="Save name">
          <CheckIcon />
        </Button>
        <Button variant="ghost" size="icon-xs" onClick={() => setDraft(null)} aria-label="Cancel renaming">
          <XIcon />
        </Button>
      </form>
    );
  }

  return (
    <div className="flex min-w-0 items-center gap-1">
      {onOpen ? (
        <button type="button" onClick={onOpen} className="min-w-0 truncate text-left text-lg leading-tight font-semibold underline-offset-3 hover:underline pointer-coarse:min-h-11" title={bot.name}>
          {bot.name}
        </button>
      ) : (
        <span className="min-w-0 text-lg leading-tight font-semibold break-words">{bot.name}</span>
      )}
      <Tooltip label="Rename">
        <Button variant="ghost" size="icon-xs" className="text-fg-3" onClick={() => setDraft(bot.name)} aria-label={`Rename ${bot.name}`}>
          <PencilIcon className="size-3.5" />
        </Button>
      </Tooltip>
    </div>
  );
}
