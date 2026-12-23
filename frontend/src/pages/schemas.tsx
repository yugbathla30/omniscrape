import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PencilIcon, PlayIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { EmptyState, ErrorNote, Field, LoadingRows, PageHeader } from "@/components/bits";
import { Confirm } from "@/components/confirm";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { FieldsEditor } from "@/features/crawl/fields-editor";
import { api, errorText } from "@/lib/api";
import { formatDateTime, humanize, plural } from "@/lib/format";
import { buildSchema, newField, schemaToForm, type FormErrors, type SchemaForm } from "@/lib/job-form";
import { keys } from "@/lib/keys";
import type { SchemaIn, SchemaOut } from "@/lib/types";

export default function SchemasPage() {
  const client = useQueryClient();
  const schemas = useQuery({ queryKey: keys.schemas, queryFn: ({ signal }) => api.schemas.list(signal) });
  const [editing, setEditing] = useState<SchemaOut | "new" | null>(null);
  const remove = useMutation({
    mutationFn: api.schemas.remove,
    onSuccess: () => {
      toast.success("Schema deleted");
      void client.invalidateQueries({ queryKey: keys.schemas });
    },
    onError: (error) => toast.error(errorText(error)),
  });
  const create = (
    <Button onClick={() => setEditing("new")}>
      <PlusIcon /> New schema
    </Button>
  );

  return (
    <>
      <PageHeader title="Schemas" note="A schema is a saved list of fields. Load it into any crawl to get records of the same shape every time.">
        {schemas.data?.total ? create : null}
      </PageHeader>
      {schemas.isPending ? (
        <LoadingRows />
      ) : schemas.isError ? (
        <ErrorNote error={schemas.error} onRetry={() => void schemas.refetch()} />
      ) : schemas.data.items.length ? (
        <ul className="divide-y divide-line border-y border-line">
          {schemas.data.items.map((schema) => (
            <li key={schema.id} className="flex flex-wrap items-start justify-between gap-x-8 gap-y-3 py-4">
              <div className="min-w-0 flex-1 basis-80 space-y-1.5">
                <h2 className="text-lg break-words">{schema.name}</h2>
                {schema.description ? <p className="max-w-[75ch] break-words text-fg-2">{schema.description}</p> : null}
                <p className="text-sm text-fg-2">
                  {humanize(schema.definition.entity)} with {plural(schema.definition.fields.length, "field")}, changed {formatDateTime(schema.updated_at)}
                </p>
                <ul className="flex flex-wrap gap-1.5">
                  {schema.definition.fields.map((field) => (
                    <li key={field.name} className="rounded-sm bg-panel px-2 py-0.5 text-sm">
                      {humanize(field.name)}
                    </li>
                  ))}
                </ul>
              </div>
              <div className="flex items-center gap-2">
                <Button asChild variant="secondary" size="sm">
                  <Link to={`/new?schema=${schema.id}`}>
                    <PlayIcon /> Use in a crawl
                  </Link>
                </Button>
                <Button variant="outline" size="sm" onClick={() => setEditing(schema)}>
                  <PencilIcon /> Edit
                </Button>
                <Confirm
                  title={`Delete ${schema.name}?`}
                  action="Delete schema"
                  onConfirm={() => remove.mutate(schema.id)}
                  trigger={
                    <Button variant="ghost" size="icon-sm" aria-label={`Delete ${schema.name}`}>
                      <Trash2Icon />
                    </Button>
                  }
                >
                  Jobs that used it keep their own copy of the fields.
                </Confirm>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title="No schemas yet" action={create}>
          Make one here, or save the fields of a crawl you are setting up.
        </EmptyState>
      )}
      <Dialog open={editing !== null} onOpenChange={(open) => !open && setEditing(null)}>
        <DialogContent className="max-w-3xl">{editing ? <SchemaEditor schema={editing === "new" ? null : editing} onDone={() => setEditing(null)} /> : null}</DialogContent>
      </Dialog>
    </>
  );
}

function SchemaEditor({ schema, onDone }: { schema: SchemaOut | null; onDone: () => void }) {
  const client = useQueryClient();
  const [name, setName] = useState(schema?.name ?? "");
  const [description, setDescription] = useState(schema?.description ?? "");
  const [form, setForm] = useState<SchemaForm>(() => (schema ? schemaToForm(schema.definition) : { ...schemaToForm(null), fields: [newField()] }));
  const [errors, setErrors] = useState<FormErrors>({});
  const save = useMutation({
    mutationFn: (body: SchemaIn) => (schema ? api.schemas.update(schema.id, body) : api.schemas.create(body)),
    onSuccess: (saved) => {
      void client.invalidateQueries({ queryKey: keys.schemas });
      toast.success(`Saved ${saved.name}`);
      onDone();
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const { spec, errors: found } = buildSchema(form);
    if (!name.trim()) found.name = "Give the schema a name";
    if (!spec) found.fields = "Add at least one field";
    setErrors(found);
    if (spec && !Object.keys(found).length) save.mutate({ name: name.trim(), description: description.trim(), definition: spec });
  };

  return (
    <form onSubmit={submit} className="flex min-h-0 flex-col" noValidate>
      <DialogHeader>
        <DialogTitle>{schema ? `Edit ${schema.name}` : "New schema"}</DialogTitle>
        <DialogDescription>{schema ? "Changes apply to crawls you start from now on." : "Name the fields you want from each record."}</DialogDescription>
      </DialogHeader>
      <DialogBody>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field id="schema-title" label="Schema name" error={errors.name}>
            <Input id="schema-title" autoFocus={!schema} value={name} maxLength={120} aria-invalid={errors.name ? true : undefined} onChange={(event) => setName(event.target.value)} />
          </Field>
          <Field id="schema-description" label="Notes (optional)">
            <Input id="schema-description" value={description} maxLength={2000} onChange={(event) => setDescription(event.target.value)} />
          </Field>
        </div>
        <FieldsEditor value={form} onChange={setForm} errors={errors} />
        {save.isError ? <ErrorNote error={save.error} /> : null}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {schema ? "Save changes" : "Save schema"}
        </Button>
      </DialogFooter>
    </form>
  );
}
