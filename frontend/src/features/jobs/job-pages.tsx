import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { SearchIcon } from "lucide-react";
import { useState } from "react";
import { EmptyState, ErrorNote, ExtLink, LoadingRows, Pager } from "@/components/bits";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { FullValue } from "@/features/records/cell-value";
import { useDebounced } from "@/hooks/use-debounced";
import { api } from "@/lib/api";
import { formatBytes, formatCount, formatDateTime, formatDayTime, humanize } from "@/lib/format";
import { keys } from "@/lib/keys";
import { methodLabel } from "@/lib/labels";
import { ACTIVE_JOB_STATUSES, type JobOut, type PageOut } from "@/lib/types";
import { shortUrl } from "@/lib/url";
import { cn } from "@/lib/utils";

const LIMIT = 50;
const CHANGES = ["new", "changed", "unchanged"];

export function JobPages({ job }: { job: JobOut }) {
  const [search, setSearch] = useState("");
  const settled = useDebounced(search.trim());
  const [change, setChange] = useState("");
  const [position, setPosition] = useState({ of: "", offset: 0 });
  const [opened, setOpened] = useState<PageOut | null>(null);
  const filterId = `${settled}/${change}`;
  const offset = position.of === filterId ? position.offset : 0; // a new filter starts at the first page
  const query = { search: settled, change_status: change, limit: LIMIT, offset };
  const active = ACTIVE_JOB_STATUSES.includes(job.status);
  const pages = useQuery({ queryKey: keys.jobPart(job.id, "pages", query), queryFn: ({ signal }) => api.jobs.pages(job.id, query, signal), placeholderData: keepPreviousData, refetchInterval: active ? 5000 : false });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <div className="relative min-w-48 flex-1 sm:max-w-sm">
          <SearchIcon className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-fg-3" aria-hidden />
          <Input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search addresses and titles" aria-label="Search addresses and titles" className="pl-8" />
        </div>
        {job.config.incremental || change ? (
          <Select value={change || "all"} onValueChange={(value) => setChange(value === "all" ? "" : value)}>
            <SelectTrigger className="w-44" aria-label="Changed since the last crawl">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Every page</SelectItem>
              {CHANGES.map((item) => (
                <SelectItem key={item} value={item}>
                  {humanize(item)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : null}
      </div>
      {pages.isPending ? (
        <LoadingRows rows={8} />
      ) : pages.isError ? (
        <ErrorNote error={pages.error} onRetry={() => void pages.refetch()} />
      ) : !pages.data.items.length ? (
        <EmptyState title={settled || change ? "No pages match" : active ? "No pages yet" : "No pages were stored"}>
          {settled || change ? "Try a shorter search or another filter." : active ? "Each page appears here once a bot has read it." : "Queue and failures lists the addresses that were tried and what happened."}
        </EmptyState>
      ) : (
        <div className={cn(pages.isPlaceholderData && "opacity-60")}>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Page</TableHead>
                <TableHead>Response</TableHead>
                <TableHead>Read by</TableHead>
                <TableHead className="text-right">Size</TableHead>
                <TableHead className="text-right">Time</TableHead>
                <TableHead className="text-right">Depth</TableHead>
                <TableHead className="text-right">Links in</TableHead>
                <TableHead className="text-right">Links out</TableHead>
                <TableHead>Fetched</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {pages.data.items.map((page) => (
                <TableRow key={page.id}>
                  <TableCell className="max-w-96 min-w-60">
                    <button type="button" className="block max-w-full truncate text-left font-medium pointer-coarse:min-h-9 underline-offset-3 hover:underline" onClick={() => setOpened(page)}>
                      {page.title || shortUrl(page.url)}
                    </button>
                    <span className="block truncate text-sm">
                      <ExtLink url={page.final_url || page.url} className="break-normal" />
                    </span>
                    {page.duplicate_of ? <span className="text-sm text-fg-2">Same content as another page</span> : null}
                  </TableCell>
                  <TableCell className="whitespace-nowrap">
                    <span className={cn((page.status_code ?? 0) >= 400 && "text-bad")}>{page.status_code ?? "–"}</span> <span className="text-fg-2">{page.content_type}</span>
                  </TableCell>
                  <TableCell className="whitespace-nowrap">{methodLabel(page.method)}</TableCell>
                  <TableCell className="text-right whitespace-nowrap">{formatBytes(page.content_length)}</TableCell>
                  <TableCell className="text-right whitespace-nowrap">{formatCount(page.elapsed_ms)} ms</TableCell>
                  <TableCell className="text-right">{page.depth}</TableCell>
                  <TableCell className="text-right">{formatCount(page.internal_links)}</TableCell>
                  <TableCell className="text-right">{formatCount(page.external_links)}</TableCell>
                  <TableCell className="whitespace-nowrap">{formatDayTime(page.fetched_at)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <Pager total={pages.data.total} limit={LIMIT} offset={offset} onChange={(next) => setPosition({ of: filterId, offset: next })} noun="pages" />
        </div>
      )}
      <Sheet open={opened !== null} onOpenChange={(open) => !open && setOpened(null)}>
        <SheetContent className="sm:max-w-2xl">{opened ? <PageDetails page={opened} /> : null}</SheetContent>
      </Sheet>
    </div>
  );
}

function PageDetails({ page }: { page: PageOut }) {
  const facts: [string, React.ReactNode][] = [
    ["Address", <ExtLink key="url" url={page.url} full />],
    ...(page.final_url && page.final_url !== page.url ? [["Ended up at", <ExtLink key="final" url={page.final_url} full />] as [string, React.ReactNode]] : []),
    ...(page.canonical_url ? [["Canonical address", <ExtLink key="canonical" url={page.canonical_url} full />] as [string, React.ReactNode]] : []),
    ["Description", page.description || "None"],
    ["Response", `${page.status_code ?? "–"}, ${page.content_type || "unknown type"}, ${formatBytes(page.content_length)} in ${formatCount(page.elapsed_ms)} ms`],
    ["Read by", methodLabel(page.method)],
    ["Compared with last time", humanize(page.change_status)],
    ["Depth", String(page.depth)],
    ["Links", `${formatCount(page.internal_links)} within the site, ${formatCount(page.external_links)} to others`],
    ["Fetched", formatDateTime(page.fetched_at)],
  ];
  const metadata = Object.entries(page.page_metadata ?? {});
  return (
    <>
      <SheetHeader>
        <SheetTitle>{page.title || shortUrl(page.url)}</SheetTitle>
        <SheetDescription>What was read from this page, apart from its records.</SheetDescription>
      </SheetHeader>
      <SheetBody>
        <dl className="grid gap-x-4 gap-y-2 sm:grid-cols-[11rem_1fr]">
          {facts.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-fg-2">{label}</dt>
              <dd className="min-w-0 break-words">{value}</dd>
            </div>
          ))}
        </dl>
        {metadata.length ? (
          <section>
            <h3 className="pb-1.5">Metadata</h3>
            <dl className="divide-y divide-line border-y border-line">
              {metadata.map(([key, value]) => (
                <div key={key} className="grid gap-x-4 py-2 sm:grid-cols-[11rem_1fr]">
                  <dt className="break-words text-fg-2">{humanize(key)}</dt>
                  <dd className="min-w-0">
                    <FullValue value={value} />
                  </dd>
                </div>
              ))}
            </dl>
          </section>
        ) : null}
      </SheetBody>
    </>
  );
}
