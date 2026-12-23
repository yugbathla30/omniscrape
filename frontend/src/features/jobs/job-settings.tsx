import { useQuery } from "@tanstack/react-query";
import { CopyPlusIcon } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { EmptyState, ErrorNote, ExtLink, LoadingRows, SectionTitle } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { SaveSchema } from "@/features/crawl/schema-picker";
import { PlanView, SiteProfileView } from "@/features/crawl/site-profile";
import { api } from "@/lib/api";
import { formatDateTime, humanize, plural } from "@/lib/format";
import { keys } from "@/lib/keys";
import { BOT_LABELS, DATA_LABELS, errorLabel, FIELD_TYPE_LABELS, RENDER_LABELS } from "@/lib/labels";
import { ACTIVE_JOB_STATUSES, type JobOut, type SchemaSpec } from "@/lib/types";

export function JobSite({ job }: { job: JobOut }) {
  const active = ACTIVE_JOB_STATUSES.includes(job.status);
  const [picked, setPicked] = useState<string>();
  const profiles = useQuery({ queryKey: keys.jobPart(job.id, "profile"), queryFn: ({ signal }) => api.jobs.profiles(job.id, signal), refetchInterval: ({ state }) => (active && !state.data?.length ? 3000 : false) });
  const all = profiles.data ?? [];
  // A site that answered says more about the job than one that didn't.
  const shown = all.find((profile) => profile.domain === picked) ?? all.find((profile) => !profile.failure) ?? all[0];
  const refused = all.filter((profile) => profile.failure).length;
  return (
    <div className="grid items-start gap-x-14 gap-y-8 lg:grid-cols-2">
      <section>
        <SectionTitle>What {all.length > 1 ? "each site" : "the site"} looks like</SectionTitle>
        {profiles.isPending ? (
          <LoadingRows />
        ) : profiles.isError ? (
          <ErrorNote error={profiles.error} onRetry={() => void profiles.refetch()} />
        ) : shown ? (
          <>
            {all.length > 1 ? (
              <div className="mb-5 space-y-2">
                <Select value={shown.domain} onValueChange={setPicked}>
                  <SelectTrigger className="w-full max-w-md" aria-label="Site">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {all.map((profile) => (
                      <SelectItem key={profile.domain} value={profile.domain} hint={profile.failure ? errorLabel(profile.failure.error_class) : "Answered"}>
                        {profile.domain}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-fg-2">
                  {all.length - refused} of {plural(all.length, "site")} answered.{" "}
                  <Link to={`/jobs/${job.id}/sites`} className="link">
                    See what each one gave
                  </Link>
                </p>
              </div>
            ) : null}
            <SiteProfileView profile={shown} />
          </>
        ) : (
          <EmptyState title={active ? "The site is being inspected" : "The site was never inspected"} className="py-2">
            {active ? "Its profile appears here in a moment." : "The job ended before that step. The log says why."}
          </EmptyState>
        )}
      </section>
      <section>
        <SectionTitle>The plan</SectionTitle>
        {job.plan ? <PlanView plan={job.plan} /> : <p className="text-fg-2">{active ? "Planning starts once the site has been inspected." : "No plan was made."}</p>}
      </section>
    </div>
  );
}

export function JobSettings({ job }: { job: JobOut }) {
  const { config } = job;
  const credentials = useQuery({ queryKey: keys.credentials, queryFn: ({ signal }) => api.credentials.list(signal), enabled: config.credential_id !== null });
  const schema = config.extraction_schema;
  const list = (items: string[], none: string) => (items.length ? <span className="break-all">{items.join(", ")}</span> : none);
  const yes = (on: boolean) => (on ? "Yes" : "No");
  const rows: [string, ReactNode][] = [
    [
      "Web addresses",
      <ul key="urls">
        {config.start_urls.map((url) => (
          <li key={url}>
            <ExtLink url={url} full />
          </li>
        ))}
      </ul>,
    ],
    ["Request", job.instruction || "None, so whatever the site has"],
    ["Sent as", config.identity || "The server's own bot name"],
    ["Bots", list(config.bot_types.map((type) => BOT_LABELS[type]), "Chosen automatically")],
    ["Data", list(config.data_types.map((type) => DATA_LABELS[type].label), "Chosen automatically")],
    ["Pages at most", config.max_pages.toLocaleString()],
    ["Link depth", config.max_depth],
    ["Allowed domains", list(config.allowed_domains, "The start addresses' own")],
    ["Only addresses like", list(config.include_patterns, "Any")],
    ["Never addresses like", list(config.exclude_patterns, "None")],
    ["Seconds between requests", config.crawl_delay_seconds],
    ["Requests at once", config.max_concurrency],
    ["Page timeout", `${config.page_timeout_seconds} s`],
    ["Open pages in a browser", RENDER_LABELS[config.render]],
    ["Follow links", yes(config.follow_links)],
    ["Read sitemaps", yes(config.use_sitemap)],
    ["Only pages that changed", yes(config.incremental)],
    ["Look inside media files", yes(config.probe_media)],
    ["Scrolls per page", config.max_scrolls],
    ["Credential", config.credential_id ? (credentials.data?.items.find((item) => item.id === config.credential_id)?.name ?? "One that has since been deleted") : "None"],
    ["Export when finished", config.export_on_finish ? `Yes, as ${config.output_format.toUpperCase()}` : "No"],
    ["Priority", job.priority <= 3 ? "Before other jobs" : job.priority <= 6 ? "Normal" : "After other jobs"],
    ["Created", formatDateTime(job.created_at)],
    ["Job ID", <span key="id" className="dense break-all">{job.id}</span>],
  ];
  return (
    <div className="space-y-8">
      <Button asChild variant="secondary">
        <Link to={`/new?from=${job.id}`}>
          <CopyPlusIcon /> Edit as a new crawl
        </Link>
      </Button>
      <dl className="max-w-4xl divide-y divide-line border-y border-line">
        {rows.map(([label, value]) => (
          <div key={label} className="grid gap-x-6 py-2 sm:grid-cols-[14rem_1fr]">
            <dt className="text-fg-2">{label}</dt>
            <dd className="min-w-0 break-words">{value}</dd>
          </div>
        ))}
      </dl>
      {schema ? (
        <section className="max-w-4xl">
          <SectionTitle aside={<SaveSchema build={() => schema} />}>Fields of each {humanize(schema.entity).toLowerCase()}</SectionTitle>
          <SchemaFields schema={schema} />
        </section>
      ) : null}
    </div>
  );
}

export function SchemaFields({ schema }: { schema: SchemaSpec }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Field</TableHead>
          <TableHead>Type</TableHead>
          <TableHead>Rules</TableHead>
          <TableHead>Found with</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {schema.fields.map((field) => (
          <TableRow key={field.name}>
            <TableCell>
              {humanize(field.name)}
              {field.description ? <span className="block text-sm text-fg-2">{field.description}</span> : null}
            </TableCell>
            <TableCell>{FIELD_TYPE_LABELS[field.type]}</TableCell>
            <TableCell>{[field.required && "Required", field.identity && "Identity"].filter(Boolean).join(", ") || "–"}</TableCell>
            <TableCell className="break-all">
              {field.selector ? (
                <code className="font-mono text-xs">
                  {field.selector}
                  {field.attribute ? ` [${field.attribute}]` : ""}
                </code>
              ) : (
                "Automatic"
              )}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
