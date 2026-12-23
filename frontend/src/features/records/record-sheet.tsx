import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeftIcon, ChevronRightIcon, CircleAlertIcon, Trash2Icon } from "lucide-react";
import { toast } from "sonner";
import { ErrorNote, ExtLink, LoadingRows } from "@/components/bits";
import { Confirm } from "@/components/confirm";
import { RecordStatusLabel } from "@/components/status-label";
import { Button } from "@/components/ui/button";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { FullValue } from "@/features/records/cell-value";
import { api, errorText } from "@/lib/api";
import { formatBytes, formatDateTime, formatPercent, formatValue, humanize, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { methodLabel } from "@/lib/labels";
import type { RecordDetail, RecordOut } from "@/lib/types";

interface Props {
  recordId: string | null;
  siblings: readonly RecordOut[]; // the rows on screen, for stepping through
  botNames: ReadonlyMap<string, string>;
  onOpen: (id: string | null) => void;
}

export function RecordSheet({ recordId, siblings, botNames, onOpen }: Props) {
  return (
    <Sheet open={recordId !== null} onOpenChange={(open) => !open && onOpen(null)}>
      <SheetContent className="sm:max-w-2xl">{recordId ? <Record recordId={recordId} siblings={siblings} botNames={botNames} onOpen={onOpen} /> : null}</SheetContent>
    </Sheet>
  );
}

/** Something to call the record by: its first short text value. */
function titleOf(record: RecordOut): string {
  for (const key of ["title", "name", "headline"]) {
    const value = record.data[key];
    if (typeof value === "string" && value.trim()) return value.trim().slice(0, 140);
  }
  const first = Object.values(record.data).find((value) => typeof value === "string" && value.trim() && !/^https?:/.test(value));
  return typeof first === "string" ? first.trim().slice(0, 140) : humanize(record.record_type);
}

function Record({ recordId, siblings, botNames, onOpen }: Props & { recordId: string }) {
  const client = useQueryClient();
  const query = useQuery({ queryKey: keys.record(recordId), queryFn: ({ signal }) => api.records.get(recordId, signal) });
  const remove = useMutation({
    mutationFn: () => api.records.remove(recordId),
    onSuccess: () => {
      toast.success("Record deleted");
      onOpen(null);
      const jobId = query.data?.job_id;
      if (jobId) for (const key of [keys.records(jobId), keys.facets(jobId), keys.job(jobId)]) void client.invalidateQueries({ queryKey: key });
    },
    onError: (error) => toast.error(errorText(error)),
  });
  const index = siblings.findIndex((item) => item.id === recordId);
  const previous = index > 0 ? siblings[index - 1] : undefined;
  const next = index >= 0 ? siblings[index + 1] : undefined;
  const record = query.data;

  return (
    <>
      <SheetHeader>
        <SheetTitle>{record ? titleOf(record) : "Record"}</SheetTitle>
        <SheetDescription>{record ? `${humanize(record.record_type)}, found ${formatDateTime(record.created_at)}` : "Loading"}</SheetDescription>
      </SheetHeader>
      <SheetBody>
        {query.isPending ? <LoadingRows rows={8} /> : null}
        {query.isError ? <ErrorNote error={query.error} onRetry={() => void query.refetch()} /> : null}
        {record ? <Contents record={record} botNames={botNames} onOpen={onOpen} /> : null}
      </SheetBody>
      <SheetFooter className="justify-between">
        <span className="flex gap-2">
          <Button variant="secondary" size="sm" disabled={!previous} onClick={() => previous && onOpen(previous.id)}>
            <ChevronLeftIcon /> Previous
          </Button>
          <Button variant="secondary" size="sm" disabled={!next} onClick={() => next && onOpen(next.id)}>
            Next <ChevronRightIcon />
          </Button>
        </span>
        <Confirm
          title="Delete this record?"
          action="Delete record"
          onConfirm={() => remove.mutate()}
          trigger={
            <Button variant="ghost" size="sm" disabled={!record || remove.isPending}>
              <Trash2Icon /> Delete
            </Button>
          }
        >
          It is removed from the results and from later exports. It can&apos;t be undone.
        </Confirm>
      </SheetFooter>
    </>
  );
}

function Contents({ record, botNames, onOpen }: { record: RecordDetail; botNames: Props["botNames"]; onOpen: Props["onOpen"] }) {
  const raw = record.raw_data ?? {};
  const names = [...new Set([...Object.keys(record.data), ...Object.keys(raw)])];
  const byField = new Map<string, string[]>();
  const general: string[] = [];
  for (const issue of record.issues) {
    const text = issue.message ?? issue.code ?? "Problem";
    if (issue.field && names.includes(issue.field)) byField.set(issue.field, [...(byField.get(issue.field) ?? []), text]);
    else general.push(issue.field ? `${humanize(issue.field)}: ${text}` : text);
  }

  return (
    <>
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5">
        <RecordStatusLabel status={record.status} />
        <span className="text-fg-2">{formatPercent(record.confidence)} confidence</span>
        <span className="text-fg-2">found with {methodLabel(record.method)}</span>
        {record.duplicate_of ? (
          <button type="button" className="link" onClick={() => onOpen(record.duplicate_of)}>
            Open the record it repeats
          </button>
        ) : null}
      </div>
      {general.length ? (
        <ul className="space-y-1">
          {general.map((text) => (
            <li key={text}>
              <Issue text={text} />
            </li>
          ))}
        </ul>
      ) : null}

      <dl className="divide-y divide-line border-y border-line">
        {names.map((name) => {
          const value = record.data[name];
          const found = raw[name];
          const changed = record.raw_data !== null && name in raw && formatValue(found) !== formatValue(value);
          return (
            <div key={name} className="grid gap-x-4 gap-y-0.5 py-2.5 sm:grid-cols-[10rem_1fr]">
              <dt className="text-fg-2">{humanize(name)}</dt>
              <dd className="min-w-0 space-y-1">
                <div>
                  <FullValue value={value} />
                </div>
                {changed ? (
                  <div className="text-sm text-fg-2">
                    <span>On the page: </span>
                    {found !== null && typeof found === "object" ? <FullValue value={found} /> : <span className="break-words whitespace-pre-wrap text-fg">{formatValue(found) || "empty"}</span>}
                  </div>
                ) : null}
                {byField.get(name)?.map((text) => (
                  <Issue key={text} text={text} />
                ))}
              </dd>
            </div>
          );
        })}
      </dl>

      <section>
        <h3 className="pb-1.5">Where it came from</h3>
        <dl className="grid gap-x-4 gap-y-1.5 sm:grid-cols-[10rem_1fr]">
          <Row label="Address">
            <ExtLink url={record.source_url} full />
          </Row>
          {record.bot_id ? <Row label="Bot">{botNames.get(record.bot_id) ?? "A bot of this job"}</Row> : null}
          {record.page ? (
            <>
              <Row label="Page title">{record.page.title || "None"}</Row>
              {record.page.description ? <Row label="Description">{record.page.description}</Row> : null}
              {record.page.canonical_url ? (
                <Row label="Canonical address">
                  <ExtLink url={record.page.canonical_url} full />
                </Row>
              ) : null}
              <Row label="Response">
                {record.page.status_code ?? "–"}, {record.page.content_type || "unknown type"}, {formatBytes(record.page.content_length)} in {record.page.elapsed_ms} ms
              </Row>
              <Row label="Fetched">
                {formatDateTime(record.page.fetched_at)}, {plural(record.page.depth, "link")} from the start
              </Row>
            </>
          ) : null}
          <Row label="Record ID">
            <span className="dense break-all">{record.id}</span>
          </Row>
        </dl>
      </section>

      {record.duplicates.length ? (
        <section>
          <h3 className="pb-1.5">Also found as</h3>
          <ul className="divide-y divide-line border-y border-line">
            {record.duplicates.map((item) => (
              <li key={item.id} className="flex items-baseline justify-between gap-4 py-2">
                <button type="button" className="min-w-0 truncate text-left link" onClick={() => onOpen(item.id)}>
                  {titleOf(item)}
                </button>
                <span className="shrink-0 truncate text-sm text-fg-2">found with {methodLabel(item.method)}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-fg-2">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}

function Issue({ text }: { text: string }) {
  return (
    <p className="flex items-start gap-1.5 text-sm">
      <CircleAlertIcon className="mt-0.5 size-3.5 shrink-0 text-bad" aria-label="Problem" />
      <span className="min-w-0 break-words">{text}</span>
    </p>
  );
}
