import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { ErrorNote, Field } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api";
import { exportOptions, type ExportScope, type ResultsView } from "@/lib/export-options";
import { formatCount, humanize, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { RECORD_STATUS_LABELS } from "@/lib/labels";
import { RECORD_STATUSES, type ExportFormat, type RecordStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

interface Props {
  jobId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  defaultFormat?: ExportFormat;
  selection?: readonly string[];
  /** What the results table shows, when it is narrowed down. */
  view?: ResultsView & { total: number; narrowed: boolean };
}

export function ExportDialog({ open, onOpenChange, ...props }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>{open ? <ExportForm {...props} onDone={() => onOpenChange(false)} /> : null}</DialogContent>
    </Dialog>
  );
}

function ExportForm({ jobId, defaultFormat = "csv", selection = [], view, onDone }: Omit<Props, "open" | "onOpenChange"> & { onDone: () => void }) {
  const client = useQueryClient();
  const formats = useQuery({ queryKey: keys.exportFormats, queryFn: ({ signal }) => api.exports.formats(signal), staleTime: Infinity });
  const facets = useQuery({ queryKey: keys.facets(jobId), queryFn: ({ signal }) => api.records.facets(jobId, signal) });
  const everything = useQuery({ queryKey: keys.records(jobId, "columns"), queryFn: ({ signal }) => api.records.list({ job_id: jobId, limit: 1 }, signal) });

  const [scope, setScope] = useState<ExportScope>(selection.length ? "selection" : view?.narrowed ? "view" : "all");
  const [format, setFormat] = useState<ExportFormat>(defaultFormat);
  const [statuses, setStatuses] = useState<RecordStatus[]>(["valid"]);
  const [recordType, setRecordType] = useState("");
  const [botId, setBotId] = useState("");
  const [fields, setFields] = useState<string[] | null>(null); // null: every field
  const [metadata, setMetadata] = useState(true);

  const columns = everything.data?.columns ?? [];
  const chosen = formats.data?.find((item) => item.format === format);
  const inScope = useMemo(() => {
    if (scope === "selection") return selection.length;
    if (scope === "view") return view?.total ?? 0;
    if (recordType || botId) return null; // the counts are per facet, not per combination
    return statuses.reduce((sum, status) => sum + (facets.data?.statuses[status] ?? 0), 0);
  }, [scope, selection, view, recordType, botId, statuses, facets.data]);

  const create = useMutation({
    mutationFn: () => api.exports.create({ job_id: jobId, format, options: exportOptions({ scope, selection, view, statuses, recordType, botId, fields, metadata }) }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.exportLists });
      toast("Export started", { description: "You'll see a notice here when it is ready. It is also listed under Exports." });
      onDone();
    },
  });

  const scopes: { value: ExportScope; label: string; count: number }[] = [
    ...(selection.length ? [{ value: "selection" as const, label: "Selected records", count: selection.length }] : []),
    ...(view?.narrowed ? [{ value: "view" as const, label: "What the table shows now", count: view.total }] : []),
    { value: "all", label: "The whole job", count: Object.values(facets.data?.statuses ?? {}).reduce((sum, count) => sum + (count ?? 0), 0) },
  ];
  const nothing = inScope === 0 || (fields !== null && fields.length === 0) || (scope === "all" && !statuses.length);

  return (
    <form
      className="flex min-h-0 flex-col"
      onSubmit={(event) => {
        event.preventDefault();
        create.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Export records</DialogTitle>
        <DialogDescription>Choose what goes in the file.</DialogDescription>
      </DialogHeader>
      <DialogBody>
        <fieldset className="space-y-2">
          <legend className="pb-1 text-sm font-medium">Records</legend>
          {scopes.map((item) => (
            <label key={item.value} className={cn("flex items-center gap-2.5 rounded-md border px-3 py-2", scope === item.value ? "border-wheat bg-lift/60" : "border-line")}>
              <input type="radio" name="scope" className="accent-wheat" checked={scope === item.value} onChange={() => setScope(item.value)} />
              <span className="flex-1">{item.label}</span>
              <span className="text-fg-2 tabular-nums">{formatCount(item.count)}</span>
            </label>
          ))}
          {scope === "view" && view?.method ? <p className="text-sm text-fg-2">Exports can't filter by extraction method yet, so this file includes every method.</p> : null}
        </fieldset>

        {scope === "all" ? (
          <>
            <fieldset>
              <legend className="pb-1.5 text-sm font-medium">With status</legend>
              <div className="flex flex-wrap gap-x-5 gap-y-2">
                {RECORD_STATUSES.map((status) => (
                  <div key={status} className="flex items-center gap-2">
                    <Checkbox id={`status-${status}`} checked={statuses.includes(status)} onCheckedChange={(on) => setStatuses((old) => (on ? [...old, status] : old.filter((item) => item !== status)))} />
                    <Label htmlFor={`status-${status}`} className="font-normal">
                      {RECORD_STATUS_LABELS[status]} <span className="text-fg-2">{formatCount(facets.data?.statuses[status] ?? 0)}</span>
                    </Label>
                  </div>
                ))}
              </div>
            </fieldset>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field id="export-type" label="Record type">
                <Select value={recordType || "all"} onValueChange={(value) => setRecordType(value === "all" ? "" : value)}>
                  <SelectTrigger id="export-type">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">Every type</SelectItem>
                    {Object.entries(facets.data?.record_types ?? {}).map(([type, count]) => (
                      <SelectItem key={type} value={type}>
                        {humanize(type)} ({formatCount(count)})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field id="export-bot" label="Found by">
                <Select value={botId || "all"} onValueChange={(value) => setBotId(value === "all" ? "" : value)}>
                  <SelectTrigger id="export-bot">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">Every bot</SelectItem>
                    {(facets.data?.bots ?? []).map((bot) => (
                      <SelectItem key={bot.id} value={bot.id}>
                        {bot.name} ({formatCount(bot.count)})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            </div>
          </>
        ) : null}

        <Field id="export-format" label="Format" hint={chosen?.note || undefined}>
          <Select value={format} onValueChange={(value) => setFormat(value as ExportFormat)}>
            <SelectTrigger id="export-format">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(formats.data ?? []).map((item) => (
                <SelectItem key={item.format} value={item.format} disabled={!item.available} hint={item.available ? null : item.note}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        {formats.isError ? <ErrorNote error={formats.error} onRetry={() => void formats.refetch()} /> : null}

        <fieldset className="space-y-2">
          <div className="flex items-center justify-between gap-3">
            <Label htmlFor="export-every-field">Every field</Label>
            <Switch id="export-every-field" checked={fields === null} onCheckedChange={(on) => setFields(on ? null : columns.map((column) => column.key))} />
          </div>
          {fields !== null ? (
            <div className="space-y-2 rounded-md border border-line p-3">
              <div className="grid max-h-44 thin-scroll gap-x-4 gap-y-2 overflow-y-auto sm:grid-cols-2">
                {columns.map((column) => (
                  <div key={column.key} className="flex min-w-0 items-center gap-2">
                    <Checkbox id={`field-${column.key}`} checked={fields.includes(column.key)} onCheckedChange={(on) => setFields((old) => (on ? [...(old ?? []), column.key] : (old ?? []).filter((key) => key !== column.key)))} />
                    <Label htmlFor={`field-${column.key}`} className="truncate font-normal" title={column.label}>
                      {column.label}
                    </Label>
                  </div>
                ))}
              </div>
              <div className="flex gap-3 text-sm">
                <button type="button" className="link" onClick={() => setFields(columns.map((column) => column.key))}>
                  Tick all
                </button>
                <button type="button" className="link" onClick={() => setFields([])}>
                  Untick all
                </button>
              </div>
            </div>
          ) : null}
        </fieldset>

        <div className="flex items-start justify-between gap-3">
          <div>
            <Label htmlFor="export-metadata">Where each record came from</Label>
            <p className="text-sm text-fg-2">Adds the source URL, crawl time, bot, method, confidence and IDs.</p>
          </div>
          <Switch id="export-metadata" checked={metadata} onCheckedChange={setMetadata} />
        </div>
        {create.isError ? <ErrorNote error={create.error} /> : null}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={nothing || create.isPending || !chosen?.available}>
          {create.isPending ? "Starting export" : inScope ? `Export ${plural(inScope, "record")}` : "Export"}
        </Button>
      </DialogFooter>
    </form>
  );
}
