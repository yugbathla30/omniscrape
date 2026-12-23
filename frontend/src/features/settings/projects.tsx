import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PencilIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { EmptyState, ErrorNote, Field, LoadingRows, SectionTitle } from "@/components/bits";
import { Confirm } from "@/components/confirm";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { api, errorText } from "@/lib/api";
import { formatCount, formatDateTime, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import type { ProjectOut } from "@/lib/types";

export function ProjectSettings() {
  const client = useQueryClient();
  const projects = useQuery({ queryKey: keys.projects, queryFn: ({ signal }) => api.projects.list(signal) });
  const [editing, setEditing] = useState<ProjectOut | "new" | null>(null);
  const remove = useMutation({
    mutationFn: api.projects.remove,
    onSuccess: () => {
      toast.success("Project deleted");
      for (const key of [keys.projects, keys.jobLists, keys.botLists, keys.exportLists, keys.overview()]) void client.invalidateQueries({ queryKey: key });
    },
    onError: (error) => toast.error(errorText(error)),
  });
  return (
    <section>
      <SectionTitle
        aside={
          <Button variant="secondary" size="sm" onClick={() => setEditing("new")}>
            <PlusIcon /> New project
          </Button>
        }
      >
        Projects
      </SectionTitle>
      <p className="max-w-[70ch] pb-3 text-fg-2">Projects group related jobs. A crawl of only the changed pages compares with the last crawl in the same project.</p>
      {projects.isPending ? (
        <LoadingRows rows={3} />
      ) : projects.isError ? (
        <ErrorNote error={projects.error} onRetry={() => void projects.refetch()} />
      ) : projects.data.items.length ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Project</TableHead>
              <TableHead className="text-right">Jobs</TableHead>
              <TableHead className="text-right">Records</TableHead>
              <TableHead>Created</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {projects.data.items.map((project) => (
              <TableRow key={project.id}>
                <TableCell className="min-w-48">
                  <Link to={`/jobs?project=${project.id}`} className="font-medium link">
                    {project.name}
                  </Link>
                  {project.description ? <span className="block max-w-prose text-sm break-words text-fg-2">{project.description}</span> : null}
                </TableCell>
                <TableCell className="text-right">{formatCount(project.job_count)}</TableCell>
                <TableCell className="text-right">{formatCount(project.record_count)}</TableCell>
                <TableCell className="whitespace-nowrap">{formatDateTime(project.created_at)}</TableCell>
                <TableCell className="text-right whitespace-nowrap">
                  <Button variant="ghost" size="icon-xs" aria-label={`Edit ${project.name}`} onClick={() => setEditing(project)}>
                    <PencilIcon className="size-3.5" />
                  </Button>
                  <Confirm
                    title={`Delete ${project.name}?`}
                    action="Delete project"
                    onConfirm={() => remove.mutate(project.id)}
                    trigger={
                      <Button variant="ghost" size="icon-xs" aria-label={`Delete ${project.name}`}>
                        <Trash2Icon className="size-3.5" />
                      </Button>
                    }
                  >
                    This also deletes its {plural(project.job_count, "job")} and {plural(project.record_count, "record")}. It can&apos;t be undone.
                  </Confirm>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : (
        <EmptyState title="No projects yet" className="py-4">
          Your first crawl makes a default one.
        </EmptyState>
      )}
      <Dialog open={editing !== null} onOpenChange={(open) => !open && setEditing(null)}>
        <DialogContent>{editing ? <ProjectForm project={editing === "new" ? null : editing} onDone={() => setEditing(null)} /> : null}</DialogContent>
      </Dialog>
    </section>
  );
}

function ProjectForm({ project, onDone }: { project: ProjectOut | null; onDone: () => void }) {
  const client = useQueryClient();
  const [name, setName] = useState(project?.name ?? "");
  const [description, setDescription] = useState(project?.description ?? "");
  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), description: description.trim() };
      return project ? api.projects.update(project.id, body) : api.projects.create(body);
    },
    onSuccess: (saved) => {
      void client.invalidateQueries({ queryKey: keys.projects });
      toast.success(`Saved ${saved.name}`);
      onDone();
    },
  });
  return (
    <form
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        if (name.trim()) save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>{project ? `Edit ${project.name}` : "New project"}</DialogTitle>
        <DialogDescription className="sr-only">Name and description of the project</DialogDescription>
      </DialogHeader>
      <DialogBody>
        <Field id="project-name" label="Name">
          <Input id="project-name" autoFocus value={name} maxLength={120} onChange={(event) => setName(event.target.value)} />
        </Field>
        <Field id="project-description" label="Description (optional)">
          <Textarea id="project-description" value={description} maxLength={2000} onChange={(event) => setDescription(event.target.value)} />
        </Field>
        {save.isError ? <ErrorNote error={save.error} /> : null}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={!name.trim() || save.isPending}>
          {project ? "Save changes" : "Create project"}
        </Button>
      </DialogFooter>
    </form>
  );
}
