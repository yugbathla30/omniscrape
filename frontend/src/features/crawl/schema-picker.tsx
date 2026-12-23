import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { SaveIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ErrorNote, Field } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import type { SchemaOut, SchemaSpec } from "@/lib/types";

export function LoadSchema({ onLoad }: { onLoad: (schema: SchemaOut) => void }) {
  const schemas = useQuery({ queryKey: keys.schemas, queryFn: ({ signal }) => api.schemas.list(signal) });
  if (!schemas.data?.total) return null;
  return (
    <Select
      value=""
      onValueChange={(id) => {
        const schema = schemas.data.items.find((item) => item.id === id);
        if (schema) onLoad(schema);
      }}
    >
      <SelectTrigger size="sm" className="w-44" aria-label="Load a saved schema">
        <SelectValue placeholder="Load a saved schema" />
      </SelectTrigger>
      <SelectContent>
        {schemas.data.items.map((schema) => (
          <SelectItem key={schema.id} value={schema.id} hint={plural(schema.definition.fields.length, "field")}>
            {schema.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** `build` checks the fields first and returns null when something is wrong. */
export function SaveSchema({ build, onSaved, disabled }: { build: () => SchemaSpec | null; onSaved?: (schema: SchemaOut) => void; disabled?: boolean }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const save = useMutation({
    mutationFn: (definition: SchemaSpec) => api.schemas.create({ name: name.trim(), description: "", definition }),
    onSuccess: (schema) => {
      void client.invalidateQueries({ queryKey: keys.schemas });
      toast.success(`Saved ${schema.name}`);
      setOpen(false);
      setName("");
      onSaved?.(schema);
    },
  });
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="sm" disabled={disabled}>
          <SaveIcon /> Save as a schema
        </Button>
      </PopoverTrigger>
      <PopoverContent>
        <div className="space-y-3">
          <Field id="schema-name" label="Schema name">
            <Input
              id="schema-name"
              value={name}
              maxLength={120}
              onChange={(event) => setName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key !== "Enter") return;
                event.preventDefault();
                const definition = build();
                if (definition && name.trim()) save.mutate(definition);
              }}
            />
          </Field>
          {save.isError ? <ErrorNote error={save.error} /> : null}
          <Button
            size="sm"
            disabled={!name.trim() || save.isPending}
            onClick={() => {
              const definition = build();
              if (definition) save.mutate(definition);
              else setOpen(false);
            }}
          >
            Save schema
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
