import { ListFilterIcon, XIcon } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { needsValue } from "@/lib/filters";
import { FILTER_OP_LABELS } from "@/lib/labels";
import { FILTER_OPS, type ColumnInfo, type FieldFilter, type FilterOp } from "@/lib/types";

interface Props {
  columns: ColumnInfo[];
  filters: FieldFilter[];
  onChange: (filters: FieldFilter[]) => void;
  /** Field picked from a column header. Opens the form with it. */
  picked: string | null;
  onPick: (field: string | null) => void;
}

export function AddFilter({ columns, filters, onChange, picked, onPick }: Props) {
  return (
    <Popover open={picked !== null} onOpenChange={(open) => onPick(open ? (columns[0]?.key ?? "") : null)}>
      <PopoverTrigger asChild>
        <Button variant="outline" disabled={!columns.length || filters.length >= 20}>
          <ListFilterIcon /> Filter
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-80">
        {picked !== null ? (
          <FilterForm
            key={picked}
            columns={columns}
            initialField={picked}
            onAdd={(filter) => {
              onChange([...filters, filter]);
              onPick(null);
            }}
          />
        ) : null}
      </PopoverContent>
    </Popover>
  );
}

function FilterForm({ columns, initialField, onAdd }: { columns: ColumnInfo[]; initialField: string; onAdd: (filter: FieldFilter) => void }) {
  const [field, setField] = useState(initialField);
  const type = columns.find((column) => column.key === field)?.type;
  const [op, setOp] = useState<FilterOp>(type === "number" ? "gt" : "contains");
  const [value, setValue] = useState("");
  return (
    <form
      className="space-y-2.5"
      onSubmit={(event) => {
        event.preventDefault();
        event.stopPropagation();
        if (!needsValue(op) || value.trim()) onAdd({ field, op, value: needsValue(op) ? value.trim() : "" });
      }}
    >
      <Select value={field} onValueChange={setField}>
        <SelectTrigger aria-label="Field">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {columns.map((column) => (
            <SelectItem key={column.key} value={column.key}>
              {column.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Select value={op} onValueChange={(next) => setOp(next as FilterOp)}>
        <SelectTrigger aria-label="Condition">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {FILTER_OPS.map((item) => (
            <SelectItem key={item} value={item}>
              {FILTER_OP_LABELS[item]}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {needsValue(op) ? <Input autoFocus value={value} maxLength={500} placeholder={type === "date" ? "2026-12-31" : "Value"} aria-label="Value" onChange={(event) => setValue(event.target.value)} /> : null}
      <Button type="submit" size="sm" disabled={needsValue(op) && !value.trim()}>
        Add filter
      </Button>
    </form>
  );
}

export function FilterChips({ columns, filters, onChange }: Pick<Props, "columns" | "filters" | "onChange">) {
  if (!filters.length) return null;
  return (
    <ul className="flex flex-wrap gap-2" aria-label="Active filters">
      {filters.map((filter, index) => (
        <li key={`${filter.field}-${filter.op}-${filter.value}-${index}`} className="inline-flex items-center gap-1 rounded-sm bg-lift py-0.5 pr-0.5 pl-2 text-sm">
          <span className="max-w-72 truncate">
            {columns.find((column) => column.key === filter.field)?.label ?? filter.field} <span className="text-fg-2">{FILTER_OP_LABELS[filter.op]}</span> {filter.value}
          </span>
          <Button variant="ghost" size="icon-xs" className="size-6" aria-label={`Remove the filter on ${filter.field}`} onClick={() => onChange(filters.filter((_, other) => other !== index))}>
            <XIcon className="size-3.5" />
          </Button>
        </li>
      ))}
    </ul>
  );
}
