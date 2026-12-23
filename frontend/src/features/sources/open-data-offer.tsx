import { Link } from "react-router";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useOpenData } from "@/hooks/use-open-data";
import { plural } from "@/lib/format";
import type { OpenData } from "@/lib/open-data";

const names = (found: OpenData[]) => new Intl.ListFormat("en").format(found.slice(0, 6).map((item) => item.source.name)) + (found.length > 6 ? ` and ${found.length - 6} more` : "");

/** On the form: some of these sites hand out their data, which works better than reading their pages. On unless switched off. */
export function OpenDataOffer({ found, total, on, onChange }: { found: OpenData[]; total: number; on: boolean; onChange: (on: boolean) => void }) {
  if (!found.length) return null;
  const usable = found.filter((item) => !item.preset.needs.length);
  const own = found.filter((item) => item.preset.needs.length);
  return (
    <div className="space-y-3 border-t border-edge/50 pt-4">
      {usable.length ? (
        <div className="flex items-start gap-3">
          <Switch id="open-data" checked={on} onCheckedChange={onChange} aria-describedby="open-data-hint" />
          <div>
            <Label htmlFor="open-data" className="text-base">
              {total === 1 ? `Use the data that ${usable[0]?.source.name} hands out to programs` : `Use the data that ${plural(usable.length, "of these sites hands", "of these sites hand")} out to programs`}
            </Label>
            <p id="open-data-hint" className="max-w-[75ch]">
              {on ? `Reads the API, file or news feed of ${names(usable)} in place of the web pages, which often turn bots away.` : `Reads the web pages of ${names(usable)}. They often turn bots away.`}
            </p>
          </div>
        </div>
      ) : null}
      {own.map((item) => (
        <p key={item.source.id} className="max-w-[75ch]">
          {item.source.name} has such data too, but asks {item.preset.needs[0]?.kind === "identity" ? "who you are" : "for a free key"}.{" "}
          <Link to={`/new?source=${item.source.id}&preset=${item.preset.id}`} className="link">
            Set it up on its own
          </Link>
        </p>
      ))}
    </div>
  );
}

/** On a job that was turned away: the way in that the site itself offers. */
export function OpenDataWay({ urls }: { urls: string[] }) {
  const found = useOpenData(urls);
  if (!found.length) return null;
  return (
    <ul className="space-y-1 pl-3.5">
      {found.map((item) => (
        <li key={item.url}>
          {item.source.name} hands out its data for programs.{" "}
          <Link to={`/new?source=${item.source.id}&preset=${item.preset.id}`} className="link">
            Use it instead
          </Link>
        </li>
      ))}
    </ul>
  );
}
