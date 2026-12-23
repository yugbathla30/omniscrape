import { FileDownIcon, FileTextIcon, ListChecksIcon, SearchIcon, TableIcon, type LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";

const STAGES: { name: string; text: string; icon: LucideIcon; field: string; height: string }[] = [
  { name: "Find", text: "Links, sitemaps and feeds lead to the pages worth reading.", icon: SearchIcon, field: "bg-steel", height: "lg:h-[52%]" },
  { name: "Read", text: "One bot per kind of page, at a pace the site can take.", icon: FileTextIcon, field: "bg-cerulean", height: "lg:h-[64%]" },
  { name: "Pick out", text: "Tables, listings and documents become rows with typed fields.", icon: TableIcon, field: "bg-sand", height: "lg:h-[76%]" },
  { name: "Check", text: "Gaps are marked and repeats are merged.", icon: ListChecksIcon, field: "bg-salmon", height: "lg:h-[88%]" },
  { name: "Hand over", text: "CSV, Excel, JSON or your own database.", icon: FileDownIcon, field: "bg-wheat", height: "lg:h-full" },
];

/** What happens to a website here, in order: five fields, each a step taller than the last. */
export function Stages({ className }: { className?: string }) {
  return (
    <ol className={cn("flex flex-col lg:flex-row lg:items-end", className)} aria-label="How a crawl works">
      {STAGES.map(({ name, text, icon: Icon, field, height }) => (
        <li key={name} className={cn("flex min-w-0 flex-1 items-center gap-3 px-5 py-3 text-ink lg:flex-col lg:items-start lg:justify-between lg:gap-6 lg:px-4 lg:py-5 xl:px-5", field, height)}>
          <Icon className="size-5 shrink-0 lg:size-6" aria-hidden />
          <div className="min-w-0">
            <h2 className="text-lg lg:text-xl">{name}</h2>
            <p className="hidden text-sm leading-snug text-balance lg:block lg:pt-1.5">{text}</p>
          </div>
        </li>
      ))}
    </ol>
  );
}
