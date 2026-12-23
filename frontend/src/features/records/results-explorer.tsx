import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { flexRender, getCoreRowModel, useReactTable, type ColumnDef, type RowSelectionState } from "@tanstack/react-table";
import { ArrowDownIcon, ArrowUpIcon, ChevronDownIcon, Columns3Icon, DownloadIcon, EyeOffIcon, ListFilterIcon, PanelRightOpenIcon, RefreshCwIcon, SearchIcon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { EmptyState, ErrorNote, ExtLink, LoadingRows, Pager } from "@/components/bits";
import { RecordStatusLabel } from "@/components/status-label";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ExportDialog } from "@/features/exports/export-dialog";
import { CellValue } from "@/features/records/cell-value";
import { AddFilter, FilterChips } from "@/features/records/filter-bar";
import { RecordSheet } from "@/features/records/record-sheet";
import { PAGE_SIZES, useResultsView } from "@/features/records/use-results-view";
import { useDebounced } from "@/hooks/use-debounced";
import { api } from "@/lib/api";
import { defaultColumns, loadChoices, saveChoices, type ColumnChoices } from "@/lib/columns";
import { formatCount, formatDayTime, formatPercent, humanize, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { methodLabel } from "@/lib/labels";
import { ACTIVE_JOB_STATUSES, type ColumnInfo, type JobOut, type RecordOut, type RecordStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

const META = [
  { id: "_status", label: "Status", sort: null },
  { id: "_type", label: "Record type", sort: null },
  { id: "_confidence", label: "Confidence", sort: "confidence" },
  { id: "_method", label: "Method", sort: null },
  { id: "_source", label: "Source", sort: "source_url" },
  { id: "_found", label: "Found", sort: "created_at" },
] as const;

const STATUSES: { value: RecordStatus | ""; label: string }[] = [
  { value: "", label: "All" },
  { value: "valid", label: "Valid" },
  { value: "invalid", label: "Invalid" },
  { value: "duplicate", label: "Duplicates" },
  { value: "raw", label: "Not checked yet" },
];

export function ResultsExplorer({ job }: { job: JobOut }) {
  const jobId = job.id;
  const client = useQueryClient();
  const usual: RecordStatus | "" = job.record_counts.valid ? "valid" : "";
  const [view, change] = useResultsView(usual);
  const [search, setSearch] = useState(view.search);
  const settled = useDebounced(search.trim(), 350);
  useEffect(() => {
    if (settled !== view.search) change({ search: settled });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only a settled search changes the address
  }, [settled]);

  const active = ACTIVE_JOB_STATUSES.includes(job.status);
  const query = {
    job_id: jobId,
    record_type: view.recordType,
    status: view.status ? [view.status] : [],
    bot_id: view.botId,
    method: view.method,
    search: view.search,
    filters: view.filters.length ? JSON.stringify(view.filters) : "",
    sort: view.sort,
    order: view.sort ? view.order : undefined,
    limit: view.limit,
    offset: view.offset,
  };
  const records = useQuery({
    queryKey: keys.records(jobId, query),
    queryFn: async ({ signal }) => {
      const before = client.getQueryData<JobOut>(keys.job(jobId))?.records_extracted ?? 0;
      return { page: await api.records.list(query, signal), extracted: before };
    },
    placeholderData: keepPreviousData,
    refetchInterval: ({ state }) => (active && !state.data?.page.total ? 3000 : false),
  });
  const facets = useQuery({ queryKey: keys.facets(jobId), queryFn: ({ signal }) => api.records.facets(jobId, signal), refetchInterval: active ? 5000 : false });
  const page = records.data?.page;
  const rows = useMemo(() => page?.items ?? [], [page]);
  const dataColumns = useMemo(() => page?.columns ?? [], [page]);
  const fresh = records.data ? Math.max(0, job.records_extracted - records.data.extracted) : 0;

  const [choices, setChoices] = useState<ColumnChoices>(() => loadChoices(jobId));
  const [selection, setSelection] = useState<RowSelectionState>({});
  const [filterField, setFilterField] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const selected = Object.keys(selection);

  const types = Object.entries(facets.data?.record_types ?? {});
  const methods = Object.entries(facets.data?.methods ?? {});
  const bots = facets.data?.bots ?? [];
  const botNames = useMemo(() => new Map((facets.data?.bots ?? []).map((bot) => [bot.id, bot.name])), [facets.data]);

  const visible = useMemo(() => {
    const shown = defaultColumns(dataColumns);
    const base: Record<string, boolean> = Object.fromEntries(dataColumns.map((column) => [`d.${column.key}`, shown.has(column.key)]));
    base._status = view.status === "";
    base._type = types.length > 1 && !view.recordType;
    base._confidence = false;
    base._method = false;
    base._source = true;
    base._found = false;
    return { ...base, ...choices };
  }, [dataColumns, choices, view.status, view.recordType, types.length]);
  const show = (id: string, on: boolean) => {
    const next = { ...choices, [id]: on };
    setChoices(next);
    saveChoices(jobId, next);
  };

  const definitions = useMemo<ColumnDef<RecordOut>[]>(
    () => [
      { id: "_status", header: "Status", cell: ({ row }) => <RecordStatusLabel status={row.original.status} /> },
      { id: "_type", header: "Record type", cell: ({ row }) => humanize(row.original.record_type) },
      ...dataColumns.map((column): ColumnDef<RecordOut> => ({ id: `d.${column.key}`, header: column.label, cell: ({ row }) => <CellValue value={row.original.data[column.key]} /> })),
      { id: "_confidence", header: "Confidence", cell: ({ row }) => formatPercent(row.original.confidence) },
      { id: "_method", header: "Method", cell: ({ row }) => methodLabel(row.original.method) },
      { id: "_source", header: "Source", cell: ({ row }) => <ExtLink url={row.original.source_url} className="break-normal" /> },
      { id: "_found", header: "Found", cell: ({ row }) => formatDayTime(row.original.created_at) },
    ],
    [dataColumns],
  );
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Table manages its own memoization
  const table = useReactTable({
    data: rows,
    columns: definitions,
    state: { columnVisibility: visible, rowSelection: selection },
    onRowSelectionChange: setSelection,
    getRowId: (row) => row.id,
    getCoreRowModel: getCoreRowModel(),
    manualPagination: true,
    manualSorting: true,
    manualFiltering: true,
  });

  const narrowed = Boolean(view.search || view.filters.length || view.status !== usual || view.recordType || view.botId || view.method);
  const clear = () => {
    setSearch("");
    change({ search: "", filters: [], status: usual, recordType: "", botId: "", method: "" });
  };
  const refresh = () => {
    void records.refetch();
    void facets.refetch();
  };
  const everything = Object.values(facets.data?.statuses ?? {}).reduce((sum, count) => sum + (count ?? 0), 0);

  return (
    <div className="space-y-3">
      <ToggleGroup
        type="single"
        value={view.status || "all"}
        onValueChange={(value) => value && change({ status: value === "all" ? "" : (value as RecordStatus) })}
        aria-label="Record status"
        className="max-w-full thin-scroll overflow-x-auto"
      >
        {STATUSES.map((item) => {
          const count = item.value ? (facets.data?.statuses[item.value] ?? 0) : everything;
          if (item.value === "raw" && !count && view.status !== "raw") return null;
          return (
            <ToggleGroupItem key={item.value} value={item.value || "all"}>
              {item.label} <span className="font-normal tabular-nums">{formatCount(count)}</span>
            </ToggleGroupItem>
          );
        })}
      </ToggleGroup>

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-48 flex-1 sm:max-w-sm">
          <SearchIcon className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-fg-3" aria-hidden />
          <Input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search every field" aria-label="Search every field" className="pl-8" />
        </div>
        {types.length > 1 || view.recordType ? (
          <Facet label="Record type" every="Every type" value={view.recordType} onChange={(recordType) => change({ recordType })} options={types.map(([type, count]) => ({ value: type, label: `${humanize(type)} (${formatCount(count)})` }))} />
        ) : null}
        {bots.length > 1 || view.botId ? (
          <Facet label="Bot" every="Every bot" value={view.botId} onChange={(botId) => change({ botId })} options={bots.map((bot) => ({ value: bot.id, label: `${bot.name} (${formatCount(bot.count)})` }))} />
        ) : null}
        {methods.length > 1 || view.method ? (
          <Facet label="Extraction method" every="Every method" value={view.method} onChange={(method) => change({ method })} options={methods.map(([method, count]) => ({ value: method, label: `${methodLabel(method)} (${formatCount(count)})` }))} />
        ) : null}
        <AddFilter columns={dataColumns} filters={view.filters} picked={filterField} onPick={setFilterField} onChange={(filters) => change({ filters })} />
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline">
              <Columns3Icon /> Columns
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="max-w-72">
            <DropdownMenuLabel>Fields</DropdownMenuLabel>
            {dataColumns.map((column) => (
              <DropdownMenuCheckboxItem key={column.key} checked={visible[`d.${column.key}`]} onSelect={(event) => event.preventDefault()} onCheckedChange={(on) => show(`d.${column.key}`, on)}>
                <span className="min-w-0 flex-1 truncate">{column.label}</span>
                <span className="text-sm text-fg-2">{formatPercent(column.coverage)} filled</span>
              </DropdownMenuCheckboxItem>
            ))}
            <DropdownMenuSeparator />
            <DropdownMenuLabel>About the record</DropdownMenuLabel>
            {META.map((column) => (
              <DropdownMenuCheckboxItem key={column.id} checked={visible[column.id]} onSelect={(event) => event.preventDefault()} onCheckedChange={(on) => show(column.id, on)}>
                {column.label}
              </DropdownMenuCheckboxItem>
            ))}
            {Object.keys(choices).length ? (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem
                  onSelect={() => {
                    setChoices({});
                    saveChoices(jobId, {});
                  }}
                >
                  Back to the default columns
                </DropdownMenuItem>
              </>
            ) : null}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button onClick={() => setExporting(true)} disabled={!everything} className="sm:ml-auto">
          <DownloadIcon /> {selected.length ? `Export ${formatCount(selected.length)} selected` : "Export"}
        </Button>
      </div>
      <FilterChips columns={dataColumns} filters={view.filters} onChange={(filters) => change({ filters })} />

      {selected.length ? (
        <p className="flex flex-wrap items-center gap-3 text-sm" role="status">
          {plural(selected.length, "record")} selected
          <button type="button" className="link" onClick={() => setSelection({})}>
            Clear selection
          </button>
        </p>
      ) : null}
      {fresh > 0 && (page?.total ?? 0) > 0 ? (
        <Button variant="secondary" size="sm" onClick={refresh}>
          <RefreshCwIcon /> Show {plural(fresh, "new record")}
        </Button>
      ) : null}

      {records.isPending ? (
        <LoadingRows rows={10} />
      ) : records.isError ? (
        <ErrorNote error={records.error} onRetry={() => void records.refetch()} />
      ) : !rows.length ? (
        narrowed ? (
          <EmptyState
            title="No records match"
            action={
              <Button variant="outline" onClick={clear}>
                Clear search and filters
              </Button>
            }
          >
            {plural(everything, "record")} in this job.
          </EmptyState>
        ) : (
          <EmptyState title={active ? "No records yet" : "This job found no records"}>
            {active ? "They appear here as the bots save them." : "Queue and failures says why. Inspecting the site again and adjusting the fields usually helps."}
          </EmptyState>
        )
      ) : (
        <div className={cn("transition-opacity", records.isPlaceholderData && "opacity-60")}>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-8">
                  <Checkbox
                    aria-label="Select every record on this page"
                    checked={table.getIsAllRowsSelected() ? true : table.getIsSomeRowsSelected() ? "indeterminate" : false}
                    onCheckedChange={(on) => table.toggleAllRowsSelected(on === true)}
                  />
                </TableHead>
                <TableHead className="w-8 px-0">
                  <span className="sr-only">Open</span>
                </TableHead>
                {table.getFlatHeaders().map((header) => (
                  <ColumnHead
                    key={header.id}
                    label={String(header.column.columnDef.header)}
                    sortKey={header.id.startsWith("d.") ? header.id.slice(2) : (META.find((item) => item.id === header.id)?.sort ?? null)}
                    numeric={isNumeric(header.id, dataColumns)}
                    sort={view.sort}
                    order={view.order}
                    onSort={(sort, order) => change({ sort, order })}
                    onFilter={header.id.startsWith("d.") ? () => setFilterField(header.id.slice(2)) : null}
                    onHide={() => show(header.id, false)}
                  />
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {table.getRowModel().rows.map((row) => (
                <TableRow
                  key={row.id}
                  data-state={row.getIsSelected() || view.recordId === row.id ? "selected" : undefined}
                  className="cursor-pointer"
                  onClick={(event) => {
                    if ((event.target as HTMLElement).closest("a,button") || window.getSelection()?.toString()) return;
                    change({ recordId: row.id });
                  }}
                >
                  <TableCell>
                    <Checkbox className="mt-0.5" aria-label="Select this record" checked={row.getIsSelected()} onCheckedChange={(on) => row.toggleSelected(on === true)} />
                  </TableCell>
                  <TableCell className="px-0">
                    <Button variant="ghost" size="icon-xs" className="-my-1" aria-label="Open this record" onClick={() => change({ recordId: row.id })}>
                      <PanelRightOpenIcon className="size-4" />
                    </Button>
                  </TableCell>
                  {row.getVisibleCells().map((cell) => (
                    <TableCell key={cell.id} className={cn("max-w-72 truncate", isNumeric(cell.column.id, dataColumns) && "text-right")}>
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <div className="flex flex-wrap items-center justify-between gap-x-6">
            <div className="min-w-0 flex-1">
              <Pager total={page?.total ?? 0} limit={view.limit} offset={view.offset} onChange={(offset) => change({ offset })} noun="records" />
            </div>
            <Select value={String(view.limit)} onValueChange={(value) => change({ limit: Number(value) })}>
              <SelectTrigger size="sm" className="w-32" aria-label="Rows per page">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PAGE_SIZES.map((size) => (
                  <SelectItem key={size} value={String(size)}>
                    {size} a page
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      )}

      <RecordSheet recordId={view.recordId} siblings={rows} botNames={botNames} onOpen={(recordId) => change({ recordId })} />
      <ExportDialog jobId={jobId} open={exporting} onOpenChange={setExporting} defaultFormat={job.config.output_format} selection={selected} view={{ ...view, total: page?.total ?? 0, narrowed }} />
    </div>
  );
}

function isNumeric(id: string, columns: readonly ColumnInfo[]): boolean {
  return id === "_confidence" || (id.startsWith("d.") && columns.find((column) => column.key === id.slice(2))?.type === "number");
}

function Facet({ label, every, value, onChange, options }: { label: string; every: string; value: string; onChange: (value: string) => void; options: { value: string; label: string }[] }) {
  return (
    <Select value={value || "all"} onValueChange={(next) => onChange(next === "all" ? "" : next)}>
      <SelectTrigger className="min-w-36 flex-1 sm:w-44 sm:flex-none" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">{every}</SelectItem>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

interface HeadProps {
  label: string;
  sortKey: string | null;
  numeric: boolean;
  sort: string;
  order: "asc" | "desc";
  onSort: (sort: string, order: "asc" | "desc") => void;
  onFilter: (() => void) | null;
  onHide: () => void;
}

function ColumnHead({ label, sortKey, numeric, sort, order, onSort, onFilter, onHide }: HeadProps) {
  const sorted = sortKey !== null && sort === sortKey;
  const Arrow = order === "desc" ? ArrowDownIcon : ArrowUpIcon;
  return (
    <TableHead aria-sort={sorted ? (order === "desc" ? "descending" : "ascending") : undefined} className={numeric ? "text-right" : undefined}>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button type="button" className={cn("-mx-1 inline-flex items-center gap-1 rounded-sm px-1 py-0.5 pointer-coarse:min-h-11 hover:bg-lift hover:text-fg", sorted && "font-semibold text-fg")}>
            <span className="max-w-60 truncate">{label}</span>
            {sorted ? <Arrow className="size-3.5 shrink-0 text-wheat" aria-hidden /> : <ChevronDownIcon className="size-3.5 shrink-0 text-fg-3" aria-hidden />}
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align={numeric ? "end" : "start"}>
          {sortKey !== null ? (
            <>
              <DropdownMenuItem onSelect={() => onSort(sortKey, "asc")}>
                <ArrowUpIcon /> Sort lowest first
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => onSort(sortKey, "desc")}>
                <ArrowDownIcon /> Sort highest first
              </DropdownMenuItem>
              {sorted ? <DropdownMenuItem onSelect={() => onSort("", "asc")}>Stop sorting</DropdownMenuItem> : null}
            </>
          ) : null}
          {onFilter ? (
            <DropdownMenuItem onSelect={() => setTimeout(onFilter)}>
              <ListFilterIcon /> Filter by this field
            </DropdownMenuItem>
          ) : null}
          <DropdownMenuItem onSelect={onHide}>
            <EyeOffIcon /> Hide this column
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </TableHead>
  );
}
