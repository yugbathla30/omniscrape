import { CircleCheckIcon, CircleDashedIcon } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { ExtLink } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { credentialLink } from "@/features/sources/labels";
import { api } from "@/lib/api";
import type { JobForm } from "@/lib/job-form";
import { keys } from "@/lib/keys";
import type { SourceNeed, SourceOut } from "@/lib/types";

/** What a catalog source still needs from the person before the crawl can work, ticked off as they fill it in. */
export function SourceNotes({ source, needs, form }: { source: SourceOut; needs: SourceNeed[]; form: JobForm }) {
  const credentials = useQuery({ queryKey: keys.credentials, queryFn: ({ signal }) => api.credentials.list(signal), enabled: needs.some((need) => need.kind === "credential") });
  if (!needs.length && !source.note) return null;
  const chosen = credentials.data?.items.find((item) => item.id === form.credentialId);
  return (
    <div className="space-y-3 border-t border-edge/50 pt-4">
      {source.note ? <p className="max-w-[70ch] text-fg-2">{source.note}</p> : null}
      {needs.map((need) => {
        const done = need.kind === "identity" ? Boolean(form.identity.trim()) : chosen !== undefined;
        const Icon = done ? CircleCheckIcon : CircleDashedIcon;
        return (
          <div key={need.kind} className="flex items-start gap-2">
            <Icon className={done ? "mt-0.5 size-4.5 shrink-0 text-ok" : "mt-0.5 size-4.5 shrink-0 text-warn"} aria-label={done ? "Done" : "Still needed"} />
            <div className="space-y-1.5">
              <p>
                {need.text} {need.url ? <ExtLink url={need.url}>{need.kind === "identity" ? "Read the rule" : "Get a key"}</ExtLink> : null}
              </p>
              {need.kind === "identity" ? (
                done ? null : <p className="text-sm text-fg-2">Fill in “Who is asking” under Access below.</p>
              ) : done ? null : (
                <Button asChild variant="secondary" size="sm">
                  <Link to={credentialLink(source, need)}>Save your key</Link>
                </Button>
              )}
              {need.kind === "credential" && !done && credentials.data?.total ? <p className="text-sm text-fg-2">Already saved? Choose it under Access below.</p> : null}
            </div>
          </div>
        );
      })}
    </div>
  );
}
