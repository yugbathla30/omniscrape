import { useQuery } from "@tanstack/react-query";
import { ChevronDownIcon, CircleCheckIcon, LoaderIcon, PlayIcon, RadarIcon } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { ErrorNote, ExtLink, Field, LoadingRows, PageHeader, SectionTitle } from "@/components/bits";
import { Status } from "@/components/status-label";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { GROUPS, routeOf, VERDICTS } from "@/features/sources/labels";
import { useChecks, type CheckState } from "@/features/sources/use-checks";
import { api } from "@/lib/api";
import { formatCount, formatDate, formatDateTime, humanize, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import type { SourceCheck, SourceOut } from "@/lib/types";
import { parseUrls, shortUrl } from "@/lib/url";

export default function SourcesPage() {
  const catalog = useQuery({ queryKey: keys.sources, queryFn: ({ signal }) => api.sources.list(signal), staleTime: 60_000 });
  const { checks, running, run, stop } = useChecks();
  const [search, setSearch] = useState("");
  const [region, setRegion] = useState("all");
  const [own, setOwn] = useState("");
  const [ownUrls, setOwnUrls] = useState<string[]>([]);
  const [problem, setProblem] = useState<string | null>(null);

  const items = useMemo(() => catalog.data?.items ?? [], [catalog.data]);
  const regions = useMemo(() => [...new Set(items.map((item) => item.region))].sort(), [items]);
  const shown = useMemo(() => {
    const words = search.trim().toLowerCase();
    return items.filter((item) => (region === "all" || item.region === region) && (!words || `${item.name} ${item.domains.join(" ")} ${item.summary}`.toLowerCase().includes(words)));
  }, [items, region, search]);

  const checkOwn = () => {
    const { urls, invalid } = parseUrls(own);
    if (invalid.length) return setProblem(`Not a web address: ${invalid[0]}`);
    if (!urls.length) return setProblem("Enter at least one web address");
    if (urls.length > 100) return setProblem("Check at most 100 addresses at a time");
    setProblem(null);
    setOwnUrls(urls);
    void run(urls);
  };
  const left = [...checks.values()].filter((item) => item.state === "waiting" || item.state === "checking").length;

  return (
    <>
      <PageHeader title="Sources" note="Finance sites and the permitted way into each. A check reads the source for real and shows what came back.">
        {running ? (
          <Button variant="outline" onClick={stop}>
            Stop checking, {left} left
          </Button>
        ) : (
          <Button variant="outline" disabled={!shown.length} onClick={() => void run(shown.map(routeOf))}>
            <RadarIcon /> Check {shown.length === items.length ? "all" : "these"} {shown.length || ""}
          </Button>
        )}
      </PageHeader>

      <section className="rounded-lg bg-panel p-5 sm:p-6">
        <div className="grid items-start gap-x-6 gap-y-3 lg:grid-cols-[minmax(0,1fr)_auto]">
          <Field id="own" label="Check your own list" hint="One address per line, up to 100" error={problem}>
            <Textarea id="own" rows={2} spellCheck={false} value={own} placeholder={"example.com/prices\nexample.org/data"} aria-describedby="own-note" onChange={(event) => setOwn(event.target.value)} />
          </Field>
          <Button variant="secondary" className="lg:mt-7" onClick={checkOwn} disabled={running}>
            Check addresses
          </Button>
        </div>
        {ownUrls.length ? (
          <ul className="mt-4 divide-y divide-line border-t border-line">
            {ownUrls.map((url) => (
              <li key={url} className="grid gap-x-6 gap-y-1 py-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_auto]">
                <ExtLink url={url}>{shortUrl(url)}</ExtLink>
                <CheckResult item={checks.get(url)} last={null} />
                <Button asChild variant="ghost" size="sm">
                  <Link to={`/new?url=${encodeURIComponent(url)}`}>Use in a crawl</Link>
                </Button>
              </li>
            ))}
          </ul>
        ) : null}
      </section>

      <div className="flex flex-wrap items-center gap-3 pt-8">
        <Input aria-label="Search sources" placeholder="Search by name or domain" value={search} onChange={(event) => setSearch(event.target.value)} className="w-full sm:w-72" />
        <Select value={region} onValueChange={setRegion}>
          <SelectTrigger aria-label="Region" className="w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All regions</SelectItem>
            {regions.map((item) => (
              <SelectItem key={item} value={item}>
                {item}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {catalog.data ? <p className="text-sm text-fg-2">Catalog reviewed {formatDate(catalog.data.reviewed)}. Terms and addresses change, so read a site&apos;s terms yourself.</p> : null}
      </div>

      {catalog.isPending ? (
        <LoadingRows />
      ) : catalog.isError ? (
        <ErrorNote error={catalog.error} onRetry={() => void catalog.refetch()} />
      ) : shown.length ? (
        GROUPS.map((group) => {
          const members = shown.filter((item) => group.access.includes(item.access));
          if (!members.length) return null;
          return (
            <section key={group.id} className="pt-10">
              <SectionTitle aside={plural(members.length, "source")}>{group.title}</SectionTitle>
              <p className="max-w-[80ch] pb-3 text-fg-2">{group.note}</p>
              <ul className="divide-y divide-line border-y border-line">
                {members.map((source) => (
                  <SourceRow key={source.id} source={source} item={checks.get(routeOf(source))} busy={running} onCheck={() => void run([routeOf(source)])} />
                ))}
              </ul>
            </section>
          );
        })
      ) : (
        <p className="py-8 text-fg-2">No source matches. Clear the search, or check the address in your own list above.</p>
      )}
    </>
  );
}

/** Said once above the group instead of on every row. */
const COMMON = "Read the site's terms before you crawl its pages. Many market data sites rule out automated collection.";

function SourceRow({ source, item, busy, onCheck }: { source: SourceOut; item: CheckState | undefined; busy: boolean; onCheck: () => void }) {
  const closed = source.access === "licensed" || source.access === "account";
  const note = source.note.replace(COMMON, "").trim();
  return (
    <li className="grid gap-x-8 gap-y-3 py-4 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)_12rem]">
      <div className="min-w-0 space-y-1">
        <h3 className="flex flex-wrap items-baseline gap-x-3 text-lg">
          {source.name}
          <span className="font-sans text-sm font-normal tracking-normal text-fg-3">{source.region}</span>
        </h3>
        <p className="max-w-[64ch]">
          {source.summary} {note ? <span className="text-fg-2">{note}</span> : null}
        </p>
        <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
          <ExtLink url={source.homepage}>Website</ExtLink>
          {source.links.map((link) => (
            <ExtLink key={link.url} url={link.url}>
              {link.label}
            </ExtLink>
          ))}
        </p>
      </div>
      <CheckResult item={item} last={source.last_check} />
      <div className="flex flex-wrap items-start gap-2 lg:justify-end">
        <Button variant="ghost" size="sm" disabled={busy} onClick={onCheck} aria-label={`Check ${source.name}`}>
          Check
        </Button>
        {source.presets.length === 1 && source.presets[0] ? (
          <Button asChild variant="secondary" size="sm">
            <Link to={`/new?source=${source.id}&preset=${source.presets[0].id}`}>
              <PlayIcon /> Use
            </Link>
          </Button>
        ) : source.presets.length ? (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="secondary" size="sm" aria-label={`Use ${source.name}`}>
                Use <ChevronDownIcon />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-80">
              {source.presets.map((preset) => (
                <DropdownMenuItem key={preset.id} asChild>
                  <Link to={`/new?source=${source.id}&preset=${preset.id}`} className="flex-col items-start gap-0.5">
                    <span className="font-medium">{preset.label}</span>
                    <span className="text-sm text-fg-2">{preset.description}</span>
                  </Link>
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        ) : closed ? null : (
          <Button asChild variant="outline" size="sm">
            <Link to={`/new?source=${source.id}`}>Set up a crawl</Link>
          </Button>
        )}
      </div>
    </li>
  );
}

function CheckResult({ item, last }: { item: CheckState | undefined; last: SourceCheck | null }) {
  if (item?.state === "waiting") return <p className="text-fg-3">Waiting</p>;
  if (item?.state === "checking")
    return (
      <p className="flex items-center gap-2 text-fg-2" role="status">
        <LoaderIcon className="size-4 animate-spin motion-reduce:animate-none" aria-hidden /> Checking
      </p>
    );
  if (item?.state === "error") return <p className="text-bad">{item.message}</p>;
  const check = item?.state === "done" ? item.check : last;
  if (!check) return <p className="text-sm text-fg-3">Not checked yet</p>;
  const verdict = VERDICTS[check.verdict];
  if (check.records) return <Sample check={check} records={check.records} />;
  return (
    <div className="min-w-0 space-y-1.5 text-sm">
      <Status icon={verdict.icon} tone={verdict.tone} label={verdict.label} />
      {check.verdict === "open" ? null : <p className="break-words text-fg-2">{check.reason}</p>}
      {check.suggestion ? <p className="break-words text-fg-2">{check.suggestion}</p> : null}
      <p className="text-fg-3">{formatDateTime(check.checked_at)}</p>
    </div>
  );
}

/** The first record as it came back, so that "works" can be seen and not only read. */
function Sample({ check, records }: { check: SourceCheck; records: number }) {
  const fields = Object.entries(check.sample ?? {}).filter(([name]) => !/^(guid|id|feed_title|.*url)$/i.test(name)).slice(0, 4);
  return (
    <div className="min-w-0 space-y-2 text-sm">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="inline-flex h-6.5 items-center gap-1.5 rounded-sm bg-wheat px-2 font-medium text-ink">
          <CircleCheckIcon className="size-3.5" aria-hidden strokeWidth={2.5} />
          {`${formatCount(records)}${check.more ? " and more" : ""} ${records === 1 ? "record" : "records"}`}
        </span>
        <span className="text-fg-3">{formatDateTime(check.checked_at)}</span>
      </p>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5">
        {fields.map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="text-fg-3">{humanize(name)}</dt>
            <dd className="truncate" title={String(value)}>
              {String(value)}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
