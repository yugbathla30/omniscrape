import { ArrowDownIcon, ArrowUpIcon, ChevronRightIcon, CircleAlertIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Field } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { newField, toFieldName, type FieldRow, type FormErrors, type SchemaForm } from "@/lib/job-form";
import { FIELD_TYPE_LABELS } from "@/lib/labels";
import { FIELD_TYPES, type FieldType } from "@/lib/types";
import { cn } from "@/lib/utils";

interface Props {
  value: SchemaForm;
  onChange: (value: SchemaForm) => void;
  errors: FormErrors;
}

/** Describes one record: what it is called and which fields it has. Used for a crawl and for saved schemas. */
export function FieldsEditor({ value, onChange, errors }: Props) {
  const [focusKey, setFocusKey] = useState<string | null>(null);
  const setFields = (fields: FieldRow[]) => onChange({ ...value, fields });
  const add = () => {
    const field = newField();
    setFields([...value.fields, field]);
    setFocusKey(field.key);
  };
  const move = (index: number, by: -1 | 1) => {
    const fields = [...value.fields];
    const [row] = fields.splice(index, 1);
    if (row) fields.splice(index + by, 0, row);
    setFields(fields);
  };

  return (
    <div className="space-y-4">
      {value.fields.length ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="entity" label="One record is a" hint="For example job opening, product, article">
              <Input id="entity" value={value.entity} maxLength={63} placeholder="item" onChange={(event) => onChange({ ...value, entity: event.target.value })} />
            </Field>
            <Field id="item-selector" label="Selector for one record (optional)" hint="CSS, or XPath starting with /">
              <Input id="item-selector" value={value.itemSelector} maxLength={500} spellCheck={false} className="font-mono text-sm" onChange={(event) => onChange({ ...value, itemSelector: event.target.value })} />
            </Field>
          </div>
          <ol className="divide-y divide-line border-y border-line">
            {value.fields.map((field, index) => (
              <FieldLine
                key={field.key}
                field={field}
                error={errors[`field.${field.key}`]}
                autoFocus={focusKey === field.key}
                first={index === 0}
                last={index === value.fields.length - 1}
                onChange={(next) => setFields(value.fields.map((item) => (item.key === field.key ? next : item)))}
                onMove={(by) => move(index, by)}
                onRemove={() => setFields(value.fields.filter((item) => item.key !== field.key))}
              />
            ))}
          </ol>
          <p className="text-sm text-fg-2">A record without a required field is marked invalid. Records that agree on every identity field count as the same thing, and only one is kept as valid.</p>
        </>
      ) : null}
      {errors.fields ? <p className="text-sm text-bad">{errors.fields}</p> : null}
      <Button variant="secondary" size="sm" onClick={add} disabled={value.fields.length >= 60}>
        <PlusIcon /> Add a field
      </Button>
    </div>
  );
}

interface LineProps {
  field: FieldRow;
  error: string | undefined;
  autoFocus: boolean;
  first: boolean;
  last: boolean;
  onChange: (field: FieldRow) => void;
  onMove: (by: -1 | 1) => void;
  onRemove: () => void;
}

function FieldLine({ field, error, autoFocus, first, last, onChange, onMove, onRemove }: LineProps) {
  const [open, setOpen] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (autoFocus) input.current?.focus();
  }, [autoFocus]);
  const set = (patch: Partial<FieldRow>) => onChange({ ...field, ...patch });
  const id = `field-${field.key}`;
  const name = field.name || "this field";
  const custom = Boolean(field.description || field.selector || field.attribute);

  return (
    <li className="py-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <Input
          ref={input}
          value={field.name}
          placeholder="Field name"
          aria-label="Field name"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${id}-error` : undefined}
          className="h-8 min-w-36 flex-1"
          onChange={(event) => set({ name: event.target.value })}
          onBlur={() => field.name && set({ name: toFieldName(field.name) })}
        />
        <Select value={field.type} onValueChange={(type) => set({ type: type as FieldType })}>
          <SelectTrigger size="sm" className="w-30" aria-label={`Type of ${name}`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {FIELD_TYPES.map((type) => (
              <SelectItem key={type} value={type}>
                {FIELD_TYPE_LABELS[type]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <span className="flex items-center gap-1.5">
          <Checkbox id={`${id}-required`} checked={field.required} onCheckedChange={(on) => set({ required: on === true })} />
          <Label htmlFor={`${id}-required`} className="font-normal">
            Required
          </Label>
        </span>
        <span className="flex items-center gap-1.5">
          <Checkbox id={`${id}-identity`} checked={field.identity} onCheckedChange={(on) => set({ identity: on === true })} />
          <Label htmlFor={`${id}-identity`} className="font-normal">
            Identity
          </Label>
        </span>
        <span className="ml-auto flex items-center">
          <Button variant="ghost" size="xs" aria-expanded={open} onClick={() => setOpen((on) => !on)}>
            <ChevronRightIcon className={cn("size-3.5! transition-transform", open && "rotate-90")} /> {custom ? "Details set" : "Details"}
          </Button>
          <Button variant="ghost" size="icon-xs" disabled={first} onClick={() => onMove(-1)} aria-label={`Move ${name} up`}>
            <ArrowUpIcon className="size-3.5" />
          </Button>
          <Button variant="ghost" size="icon-xs" disabled={last} onClick={() => onMove(1)} aria-label={`Move ${name} down`}>
            <ArrowDownIcon className="size-3.5" />
          </Button>
          <Button variant="ghost" size="icon-xs" onClick={onRemove} aria-label={`Remove ${name}`}>
            <Trash2Icon className="size-3.5" />
          </Button>
        </span>
      </div>
      {error ? (
        <p id={`${id}-error`} className="flex items-center gap-1.5 pt-1 text-sm text-bad">
          <CircleAlertIcon className="size-3.5" aria-hidden /> {error}
        </p>
      ) : null}
      {open ? (
        <div className="grid gap-3 pt-3 pb-2 sm:grid-cols-2">
          <Field id={`${id}-description`} label="What it is" hint="Helps when a language model reads the page" className="sm:col-span-2">
            <Input id={`${id}-description`} value={field.description} maxLength={500} onChange={(event) => set({ description: event.target.value })} />
          </Field>
          <Field id={`${id}-selector`} label="Selector" hint="CSS, or XPath starting with /. Empty: found automatically">
            <Input id={`${id}-selector`} value={field.selector} maxLength={500} spellCheck={false} className="font-mono text-sm" onChange={(event) => set({ selector: event.target.value })} />
          </Field>
          <Field id={`${id}-attribute`} label="Attribute" hint="Such as href. Empty: the element's text">
            <Input id={`${id}-attribute`} value={field.attribute} maxLength={60} spellCheck={false} className="font-mono text-sm" onChange={(event) => set({ attribute: event.target.value })} />
          </Field>
        </div>
      ) : null}
    </li>
  );
}
