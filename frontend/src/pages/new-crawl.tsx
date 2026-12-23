import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRightIcon, PlayIcon, ScanSearchIcon, XIcon } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { toast } from "sonner";
import { ErrorNote, Field, LoadingRows, PageHeader } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { BotIcon } from "@/features/bots/bot-icon";
import { FieldsEditor } from "@/features/crawl/fields-editor";
import { OpenDataOffer } from "@/features/sources/open-data-offer";
import { SourceNotes } from "@/features/sources/source-notes";
import { LoadSchema, SaveSchema } from "@/features/crawl/schema-picker";
import { PlanView, SiteProfileView } from "@/features/crawl/site-profile";
import { useNow } from "@/hooks/use-now";
import { useOpenData } from "@/hooks/use-open-data";
import { api } from "@/lib/api";
import { humanize, plural } from "@/lib/format";
import {
  applyPlan, buildJob, buildSchema, edit, emptyForm, emptySchema, errorSection, jobToForm, numberRules, presetToForm, schemaToForm, type FormErrors, type JobForm, type NumberField,
} from "@/lib/job-form";
import { keys } from "@/lib/keys";
import { withOpenData } from "@/lib/open-data";
import { DATA_LABELS, RENDER_LABELS } from "@/lib/labels";
import { savedIdentity, saveIdentity } from "@/lib/identity";
import { DATA_TYPES, type ExportFormat, type InspectOut, type RenderMode, type SourceNeed, type SourceOut } from "@/lib/types";
import { hostOf, parseUrls, shortUrl } from "@/lib/url";
import { cn } from "@/lib/utils";

type Section = "fields" | "bots" | "limits" | "access" | "output" | "job";

// Survives a detour to another screen, such as adding a credential. Gone after a start or a reload.
let draft: JobForm | null = null;

export default function NewCrawlPage() {
  const [params, setParams] = useSearchParams();
  const from = params.get("from");
  const schemaId = params.get("schema");
  const sourceId = params.get("source");
  const url = params.get("url");
  const source = useQuery({ queryKey: keys.job(from ?? ""), queryFn: ({ signal }) => api.jobs.get(from ?? "", signal), enabled: from !== null });
  const catalog = useQuery({ queryKey: keys.sources, queryFn: ({ signal }) => api.sources.list(signal), enabled: sourceId !== null });
  const schemas = useQuery({ queryKey: keys.schemas, queryFn: ({ signal }) => api.schemas.list(signal), enabled: schemaId !== null });

  if ((from && source.isPending) || (schemaId && schemas.isPending) || (sourceId && catalog.isPending)) return <LoadingRows />;
  if (from && source.isError) return <ErrorNote error={source.error} onRetry={() => void source.refetch()} />;

  const saved = schemas.data?.items.find((item) => item.id === schemaId);
  const known = catalog.data?.items.find((item) => item.id === sourceId);
  const preset = known?.presets.find((item) => item.id === params.get("preset"));
  if (known) {
    const initial = preset ? presetToForm(`${known.name}, ${preset.label.toLowerCase()}`, preset.config, savedIdentity()) : { ...emptyForm(), urls: known.homepage, identity: savedIdentity() };
    return <Workspace key={`${known.id}/${preset?.id ?? ""}`} initial={initial} basedOn={null} source={known} needs={preset?.needs ?? []} openSections={preset?.needs.length ? ["access"] : []} onReset={() => setParams({})} />;
  }
  const start = source.data ? jobToForm(source.data) : saved ? { ...(draft ?? emptyForm()), schema: schemaToForm(saved.definition), schemaId: saved.id } : url ? { ...emptyForm(), urls: url } : (draft ?? emptyForm());
  return <Workspace key={`${from ?? ""}/${schemaId ?? ""}/${url ?? ""}`} initial={start} basedOn={source.data?.name ?? null} openSections={saved ? ["fields"] : []} onReset={() => setParams({})} />;
}

interface WorkspaceProps {
  initial: JobForm;
  basedOn: string | null;
  source?: SourceOut;
  needs?: SourceNeed[];
  openSections: Section[];
  onReset: () => void;
}

function Workspace({ initial, basedOn, source, needs = [], openSections, onReset }: WorkspaceProps) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const [form, setForm] = useState(initial);
  const [errors, setErrors] = useState<FormErrors>({});
  const [open, setOpen] = useState<ReadonlySet<Section>>(new Set(openSections));
  const [planUsed, setPlanUsed] = useState(false);
  const [feeds, setFeeds] = useState(true); // read what a site hands out to programs, where it does
  const [left, setLeft] = useState(false); // the addresses moved away from the source that the form was opened for
  const urlsRef = useRef<HTMLTextAreaElement>(null);

  const system = useQuery({ queryKey: keys.system, queryFn: ({ signal }) => api.system.info(signal), staleTime: 30_000 });
  const limits = system.data?.limits;

  useEffect(() => {
    draft = form;
  }, [form]);

  const set = (patch: Partial<JobForm>) => {
    setForm((old) => edit(old, patch));
    if (Object.keys(errors).length) setErrors({});
  };
  /** The settings of a catalog source fit that source only. For another site they would be wrong, and so would its name. */
  const setUrls = (urls: string) => {
    const typed = parseUrls(urls).urls;
    const away = source !== undefined && !left && typed.length > 0 && !typed.some((url) => source.domains.some((domain) => `.${new URL(url).hostname}`.endsWith(`.${domain}`)));
    if (!away) return set({ urls });
    setLeft(true);
    setErrors({});
    setForm((old) => ({ ...emptyForm(), urls, instruction: old.instruction, identity: old.identity }));
  };
  const toggle = (section: Section, on: boolean) =>
    setOpen((old) => {
      const next = new Set(old);
      if (on) next.add(section);
      else next.delete(section);
      return next;
    });

  const showErrors = (found: FormErrors) => {
    setErrors(found);
    const where = errorSection(found);
    if (where === "start") urlsRef.current?.focus();
    else if (where) toggle(where, true);
  };

  const start = useMutation({
    mutationFn: api.jobs.create,
    onSuccess: (job) => {
      draft = null;
      if (job.config.identity) saveIdentity(job.config.identity);
      client.setQueryData(keys.job(job.id), job);
      void client.invalidateQueries({ queryKey: keys.jobLists });
      void client.invalidateQueries({ queryKey: keys.overview() });
      void navigate(`/jobs/${job.id}`);
    },
  });

  const abort = useRef<AbortController | null>(null);
  const inspect = useMutation({
    mutationFn: (url: string) => {
      abort.current?.abort();
      abort.current = new AbortController();
      setPlanUsed(false);
      return api.inspect({ url, instruction: form.instruction.trim(), render: form.render, identity: form.identity.trim() }, abort.current.signal);
    },
  });
  useEffect(() => () => abort.current?.abort(), []);

  const addresses = parseUrls(form.urls).urls;
  const openData = useOpenData(addresses, source === undefined || left);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const { payload, errors: found } = buildJob(feeds ? withOpenData(form, openData) : form, limits);
    if (payload) start.mutate(payload);
    else showErrors(found);
  };
  const runInspect = () => {
    const { urls, invalid } = parseUrls(form.urls);
    const [first] = urls;
    if (!first || invalid.length) return showErrors(buildJob(form, limits).errors);
    inspect.mutate(first);
  };
  const copyPlan = (result: InspectOut) => {
    setForm((old) => applyPlan(old, result.plan));
    setPlanUsed(true);
    setOpen(new Set(result.plan.extraction_schema ? ["fields"] : ["bots"]));
  };

  const startButton = (
    <Button type="submit" size="lg" disabled={start.isPending}>
      <PlayIcon /> {start.isPending ? "Starting crawl" : "Start crawl"}
    </Button>
  );
  const sites = new Set(addresses.map((url) => new URL(url).hostname.replace(/^www\./, ""))).size;
  const each = Math.floor(Number(form.maxPages) / sites);
  const section = (name: Section) => ({ open: open.has(name), onOpenChange: (on: boolean) => toggle(name, on) });
  const hasInspection = inspect.isPending || inspect.isError || inspect.data;

  return (
    <>
      <PageHeader title="New crawl" note={basedOn ? `Starts from the settings of ${basedOn}.` : source && !left ? `${source.name}. ${source.summary}` : null}>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => {
            abort.current?.abort();
            inspect.reset();
            start.reset();
            setForm(emptyForm());
            setErrors({});
            setOpen(new Set());
            onReset();
          }}
        >
          Clear everything
        </Button>
      </PageHeader>
      <div className={cn("grid items-start gap-x-12 gap-y-8", hasInspection && "xl:grid-cols-[minmax(0,1fr)_minmax(0,30rem)]")}>
        <form onSubmit={submit} className="min-w-0 space-y-6" noValidate>
          <div className="space-y-5 rounded-lg p-5 slip sm:p-7">
          <Field id="urls" label="Web addresses" hint={sites > 1 && each > 0 ? `${plural(sites, "site")} share ${plural(Number(form.maxPages), "page")}, about ${each} each. Raise that under Limits and scope.` : "One per line. The crawl stays on these sites."} error={errors.urls}>
            <Textarea
              ref={urlsRef}
              id="urls"
              autoFocus
              rows={1}
              spellCheck={false}
              value={form.urls}
              placeholder="example.com/careers"
              className="min-h-12 py-3 text-lg"
              aria-invalid={errors.urls ? true : undefined}
              aria-describedby="urls-note"
              onChange={(event) => setUrls(event.target.value)}
            />
          </Field>
          <Field id="instruction" label="What do you want from them?" hint="Say it as you would to a colleague. Leave it empty to collect whatever the site has.">
            <Textarea
              id="instruction"
              rows={3}
              maxLength={4000}
              value={form.instruction}
              placeholder="Find all open software engineering jobs. Get the title, company, location, salary if there is one, and the application link."
              className="min-h-32 font-display text-xl leading-snug"
              aria-describedby="instruction-note"
              onChange={(event) => set({ instruction: event.target.value })}
            />
          </Field>
          <OpenDataOffer found={openData} total={addresses.length} on={feeds} onChange={setFeeds} />
          {source && !left ? <SourceNotes source={source} needs={needs} form={form} /> : null}
          {start.isError ? <ErrorNote error={start.error} /> : null}
          <div className="flex flex-wrap items-center gap-3 pt-1">
            {startButton}
            <Button variant="outline" size="lg" onClick={runInspect} disabled={inspect.isPending}>
              <ScanSearchIcon /> {inspect.isPending ? "Inspecting site" : "Inspect site first"}
            </Button>
          </div>
          </div>

          <div className="divide-y divide-line border-y border-line">
            <Fold title="Fields" summary={form.schema.fields.length ? `${plural(form.schema.fields.length, "field")}: ${form.schema.fields.map((field) => field.name || "unnamed").join(", ")}` : "Worked out from your sentence"} {...section("fields")}>
              <div className="flex flex-wrap items-center gap-2">
                <LoadSchema
                  onLoad={(schema) => {
                    set({ schema: schemaToForm(schema.definition), schemaId: schema.id });
                    toast.success(`Loaded ${schema.name}`);
                  }}
                />
                {form.schema.fields.length ? (
                  <>
                    <SaveSchema
                      build={() => {
                        const { spec, errors: found } = buildSchema(form.schema);
                        if (!Object.keys(found).length) return spec;
                        setErrors(found);
                        return null;
                      }}
                      onSaved={(schema) => set({ schemaId: schema.id })}
                    />
                    <Button variant="ghost" size="sm" onClick={() => set({ schema: emptySchema(), schemaId: null })}>
                      Remove all fields
                    </Button>
                  </>
                ) : null}
              </div>
              <FieldsEditor value={form.schema} errors={errors} onChange={(schema) => set({ schema, schemaId: null })} />
            </Fold>

            <BotsFold form={form} set={set} fold={section("bots")} />
            <LimitsFold form={form} set={set} errors={errors} fold={section("limits")} limits={limits} />
            <AccessFold form={form} set={set} errors={errors} fold={section("access")} />
            <OutputFold form={form} set={set} fold={section("output")} />
            <JobFold form={form} set={set} fold={section("job")} />
          </div>
          {open.size ? startButton : null}
        </form>

        {hasInspection ? (
          <aside aria-label="Inspection" className="min-w-0 rounded-lg bg-panel p-5 xl:sticky xl:top-6 xl:max-h-[calc(100dvh-3rem)] xl:overflow-y-auto">
            {inspect.isPending ? (
              <Inspecting
                url={inspect.variables}
                onCancel={() => {
                  abort.current?.abort();
                  inspect.reset();
                }}
              />
            ) : inspect.isError ? (
              <ErrorNote error={inspect.error} onRetry={runInspect} />
            ) : inspect.data ? (
              <div className="space-y-6">
                <div className="flex items-start justify-between gap-3">
                  <h2 className="text-xl">What the site looks like</h2>
                  <Button variant="ghost" size="icon-xs" aria-label="Close the inspection" onClick={() => inspect.reset()}>
                    <XIcon />
                  </Button>
                </div>
                <SiteProfileView profile={inspect.data.profile} />
                {inspect.data.profile.failure ? null : (
                  <div className="space-y-3 border-t border-line pt-5">
                    <h2 className="text-xl">Proposed plan</h2>
                    <PlanView plan={inspect.data.plan} />
                    <Button variant={planUsed ? "outline" : "default"} onClick={() => copyPlan(inspect.data)}>
                      {planUsed ? "Copy the plan again" : "Copy the plan into the form"}
                    </Button>
                    <p className="text-sm text-fg-2">{planUsed ? "The fields and bots are in the form now. Change anything, then start." : "Starting without it is fine: the same planning happens when the crawl begins."}</p>
                  </div>
                )}
              </div>
            ) : null}
          </aside>
        ) : null}
      </div>
    </>
  );
}

function Inspecting({ url, onCancel }: { url: string | undefined; onCancel: () => void }) {
  const now = useNow();
  const [began] = useState(() => Date.now());
  const seconds = Math.max(0, Math.round((now - began) / 1000));
  return (
    <div className="space-y-3" role="status">
      <p className="text-lg font-medium break-words">Reading {url ? shortUrl(url) : "the site"}</p>
      <p className="text-fg-2">Opening the page, robots.txt and sitemaps. This can take up to 30 seconds. {seconds} s so far.</p>
      <Button variant="outline" size="sm" onClick={onCancel}>
        Cancel
      </Button>
    </div>
  );
}

interface FoldState {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/** A closed fold still says what is set inside, so nothing important hides. */
function Fold({ title, summary, children, open, onOpenChange }: { title: string; summary: string; children: ReactNode } & FoldState) {
  return (
    <Collapsible open={open} onOpenChange={onOpenChange}>
      <CollapsibleTrigger className="group grid w-full grid-cols-[1.25rem_1fr] items-baseline gap-x-1 py-3.5 text-left sm:grid-cols-[1.25rem_11rem_1fr]">
        <ChevronRightIcon className="size-4 self-center text-fg-3 transition-transform group-data-[state=open]:rotate-90" aria-hidden />
        <span className="font-display text-lg font-medium group-hover:underline group-hover:underline-offset-3">{title}</span>
        <span className="col-start-2 min-w-0 truncate text-fg-2 sm:col-start-3">{summary}</span>
      </CollapsibleTrigger>
      <CollapsibleContent className="space-y-5 pt-1 pb-6 sm:pl-6">{children}</CollapsibleContent>
    </Collapsible>
  );
}

interface FoldProps {
  form: JobForm;
  set: (patch: Partial<JobForm>) => void;
  fold: FoldState;
}

function toggled<T>(list: readonly T[], item: T, on: boolean): T[] {
  return on ? [...list, item] : list.filter((other) => other !== item);
}

function BotsFold({ form, set, fold }: FoldProps) {
  const types = useQuery({ queryKey: keys.botTypes, queryFn: ({ signal }) => api.bots.types(signal), staleTime: Infinity });
  const names = form.botTypes.map((type) => types.data?.find((item) => item.type === type)?.label ?? humanize(type));
  const summary = [names.length ? names.join(", ") : "Bots chosen automatically", form.dataTypes.length ? DATA_TYPES.filter((type) => form.dataTypes.includes(type)).map((type) => DATA_LABELS[type].label.toLowerCase()).join(", ") : null];
  return (
    <Fold title="Bots and data" summary={summary.filter(Boolean).join(" for ")} {...fold}>
      <fieldset>
        <legend className="pb-2">
          <span className="font-medium">Which bots work on it</span>
          <span className="block text-sm text-fg-2">Tick none and the site decides: only the bots it needs are sent.</span>
        </legend>
        {types.isError ? <ErrorNote error={types.error} onRetry={() => void types.refetch()} /> : null}
        <div className="grid gap-x-8 gap-y-3 md:grid-cols-2">
          {(types.data ?? []).map((bot) => (
            <div key={bot.type} className="flex items-start gap-2.5">
              <Checkbox id={`bot-${bot.type}`} className="mt-0.5" checked={form.botTypes.includes(bot.type)} onCheckedChange={(on) => set({ botTypes: toggled(form.botTypes, bot.type, on === true) })} />
              <Label htmlFor={`bot-${bot.type}`} className="font-normal">
                <span className="flex items-center gap-1.5 text-base font-medium">
                  <BotIcon type={bot.type} className="size-4 text-fg-2" /> {bot.label}
                </span>
                <span className="text-fg-2">{bot.description}</span>
              </Label>
            </div>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend className="pb-2">
          <span className="font-medium">What they collect</span>
          <span className="block text-sm text-fg-2">Tick none to let your sentence and fields decide.</span>
        </legend>
        <div className="grid gap-x-8 gap-y-2.5 sm:grid-cols-2">
          {DATA_TYPES.map((type) => (
            <div key={type} className="flex items-start gap-2.5">
              <Checkbox id={`data-${type}`} className="mt-0.5" checked={form.dataTypes.includes(type)} onCheckedChange={(on) => set({ dataTypes: toggled(form.dataTypes, type, on === true) })} />
              <Label htmlFor={`data-${type}`} className="font-normal">
                <span className="text-base">{DATA_LABELS[type].label}</span> <span className="block text-fg-2">{DATA_LABELS[type].hint}</span>
              </Label>
            </div>
          ))}
        </div>
      </fieldset>
    </Fold>
  );
}

function NumberInput({ field, label, hint, form, set, errors, rules }: { field: NumberField; label: string; hint: string; form: JobForm; set: FoldProps["set"]; errors: FormErrors; rules: ReturnType<typeof numberRules> }) {
  const rule = rules[field];
  return (
    <Field id={field} label={label} hint={`${hint}. ${rule.min} to ${rule.max.toLocaleString()}`} error={errors[field]}>
      <Input
        id={field}
        inputMode={rule.whole ? "numeric" : "decimal"}
        value={form[field]}
        aria-invalid={errors[field] ? true : undefined}
        aria-describedby={`${field}-note`}
        className="tabular-nums"
        onChange={(event) => set({ [field]: event.target.value })}
      />
    </Field>
  );
}

function Toggle({ label, hint, checked, onChange }: { label: string; hint: string; checked: boolean; onChange: (on: boolean) => void }) {
  const id = useId();
  return (
    <div className="flex items-start gap-3">
      <Switch id={id} checked={checked} onCheckedChange={onChange} aria-describedby={`${id}-hint`} />
      <div>
        <Label htmlFor={id} className="text-base">
          {label}
        </Label>
        <p id={`${id}-hint`} className="text-sm text-fg-2">
          {hint}
        </p>
      </div>
    </div>
  );
}

function LimitsFold({ form, set, errors, fold, limits }: FoldProps & { errors: FormErrors; limits: Parameters<typeof numberRules>[0] }) {
  const rules = numberRules(limits);
  const props = { form, set, errors, rules };
  const extras = [form.domains.trim() && "chosen domains", (form.include.trim() || form.exclude.trim()) && "URL patterns", form.incremental && "changed pages only"].filter(Boolean);
  const pages = !form.chosen.includes("maxPages") && /\d\s*k?\s+pages?\b/i.test(form.instruction) ? "As many pages as your sentence says" : `Up to ${form.maxPages || "?"} pages`;
  const summary = `${pages}, ${form.maxDepth || "?"} links deep, ${form.delay || "?"} s apart${extras.length ? `, ${extras.join(", ")}` : ""}`;
  return (
    <Fold title="Limits and scope" summary={summary} {...fold}>
      <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2 lg:grid-cols-3">
        <NumberInput field="maxPages" label="Pages at most" hint="Stops after this many" {...props} />
        <NumberInput field="maxDepth" label="Link depth" hint="Clicks away from the start" {...props} />
        <NumberInput field="delay" label="Seconds between requests" hint="Per site" {...props} />
        <NumberInput field="concurrency" label="Requests at once" hint="Per site" {...props} />
        <NumberInput field="timeout" label="Page timeout, seconds" hint="Then it is retried" {...props} />
        <NumberInput field="maxScrolls" label="Scrolls per page" hint="For endless lists" {...props} />
      </div>
      <Field id="render" label="Open pages in a browser" hint="Slower, but runs the page's JavaScript." className="max-w-sm">
        <Select value={form.render} onValueChange={(render) => set({ render: render as RenderMode })}>
          <SelectTrigger id="render">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(Object.keys(RENDER_LABELS) as RenderMode[]).map((mode) => (
              <SelectItem key={mode} value={mode}>
                {RENDER_LABELS[mode]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </Field>
      <div className="grid gap-x-8 gap-y-4 md:grid-cols-2">
        <Toggle label="Follow links" hint="Off: only the addresses above, plus sitemaps if they are on" checked={form.followLinks} onChange={(followLinks) => set({ followLinks })} />
        <Toggle label="Read sitemaps" hint="Finds pages that links don't reach" checked={form.useSitemap} onChange={(useSitemap) => set({ useSitemap })} />
        <Toggle label="Only pages that changed" hint="Skips what this project's last crawl already saw" checked={form.incremental} onChange={(incremental) => set({ incremental })} />
        <Toggle label="Look inside media files" hint="Reads the first bytes for size, dimensions and tags" checked={form.probeMedia} onChange={(probeMedia) => set({ probeMedia })} />
      </div>
      <div className="grid gap-x-6 gap-y-4 md:grid-cols-3">
        <Field id="domains" label="Allowed domains" hint="One per line. Empty: the sites you entered">
          <Textarea id="domains" value={form.domains} spellCheck={false} placeholder={hostOf(parseUrls(form.urls).urls[0] ?? "example.com")} onChange={(event) => set({ domains: event.target.value })} />
        </Field>
        <Field id="include" label="Only addresses like" hint="One per line. * matches anything, re: starts a regular expression" error={errors.include}>
          <Textarea id="include" value={form.include} spellCheck={false} placeholder="*/jobs/*" onChange={(event) => set({ include: event.target.value })} />
        </Field>
        <Field id="exclude" label="Never addresses like" hint="One per line, same patterns" error={errors.exclude}>
          <Textarea id="exclude" value={form.exclude} spellCheck={false} placeholder="*/login*" onChange={(event) => set({ exclude: event.target.value })} />
        </Field>
      </div>
    </Fold>
  );
}

function AccessFold({ form, set, errors, fold }: FoldProps & { errors: FormErrors }) {
  const credentials = useQuery({ queryKey: keys.credentials, queryFn: ({ signal }) => api.credentials.list(signal) });
  const chosen = credentials.data?.items.find((item) => item.id === form.credentialId);
  return (
    <Fold title="Access" summary={[chosen ? `${chosen.name}, sent to ${chosen.domain} only` : form.credentialId ? "Saved credential" : "Public pages, no credential", form.identity.trim() && `as ${form.identity.trim()}`].filter(Boolean).join(", ")} {...fold}>
      <Field id="identity" label="Who is asking" hint="Your name or company with an email address. Sent with every request as the User-Agent. SEC EDGAR requires it, and other sites like to know. Empty: this server's own bot name." error={errors.identity} className="max-w-xl">
        <Input id="identity" value={form.identity} maxLength={200} spellCheck={false} placeholder="Acme Research data@acme.com" aria-invalid={errors.identity ? true : undefined} aria-describedby="identity-note" onChange={(event) => set({ identity: event.target.value })} />
      </Field>
      {credentials.isError ? <ErrorNote error={credentials.error} onRetry={() => void credentials.refetch()} /> : null}
      {credentials.data?.total ? (
        <Field id="credential" label="Credential" hint="Only ever sent to its own domain." className="max-w-sm">
          <Select value={form.credentialId || "none"} onValueChange={(id) => set({ credentialId: id === "none" ? "" : id })}>
            <SelectTrigger id="credential">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">None</SelectItem>
              {credentials.data.items.map((item) => (
                <SelectItem key={item.id} value={item.id} hint={item.domain}>
                  {item.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
      ) : (
        <p className="max-w-[65ch] text-fg-2">For an API or site you are authorized to use, save its token or password first. Pages behind a CAPTCHA, login or paywall are never forced open.</p>
      )}
      <Button asChild variant="secondary" size="sm">
        <Link to="/settings/credentials">{credentials.data?.total ? "Manage credentials" : "Add a credential"}</Link>
      </Button>
    </Fold>
  );
}

function OutputFold({ form, set, fold }: FoldProps) {
  const formats = useQuery({ queryKey: keys.exportFormats, queryFn: ({ signal }) => api.exports.formats(signal), staleTime: Infinity });
  const chosen = formats.data?.find((item) => item.format === form.outputFormat);
  const label = chosen?.label ?? form.outputFormat.toUpperCase();
  const said = !form.chosen.includes("outputFormat") && !form.chosen.includes("exportOnFinish") && /\b(csv|jsonl?|excel|xlsx|sqlite|postgres\w*)\b/i.test(form.instruction);
  return (
    <Fold title="Output" summary={said ? "Exported the way your sentence says" : form.exportOnFinish ? `${label} file when it finishes` : "Browse here, export when you like"} {...fold}>
      <Toggle label="Export when it finishes" hint="Valid records, every field, with where each came from" checked={form.exportOnFinish} onChange={(exportOnFinish) => set({ exportOnFinish })} />
      <Field id="format" label="Format" hint={chosen?.note || "Also the default when you export by hand."} className="max-w-sm">
        <Select value={form.outputFormat} onValueChange={(format) => set({ outputFormat: format as ExportFormat })}>
          <SelectTrigger id="format">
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
    </Fold>
  );
}

// The server sorts jobs into three bands: 0 to 3 first, 4 to 6 normal, 7 to 9 last.
const PRIORITIES = [
  { value: 2, label: "Before other jobs" },
  { value: 5, label: "Normal" },
  { value: 8, label: "After other jobs" },
];

function JobFold({ form, set, fold }: FoldProps) {
  const projects = useQuery({ queryKey: keys.projects, queryFn: ({ signal }) => api.projects.list(signal) });
  const project = projects.data?.items.find((item) => item.id === form.projectId);
  const priority = PRIORITIES[form.priority <= 3 ? 0 : form.priority <= 6 ? 1 : 2] ?? { value: 5, label: "Normal" };
  return (
    <Fold title="Name and priority" summary={[form.name.trim() || "Named after the site", project ? `in ${project.name}` : "in the default project", priority.value === 5 ? "normal priority" : priority.label.toLowerCase()].join(", ")} {...fold}>
      <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2 lg:grid-cols-3">
        <Field id="job-name" label="Name">
          <Input id="job-name" value={form.name} maxLength={200} placeholder="Named after the site" onChange={(event) => set({ name: event.target.value })} />
        </Field>
        <Field id="project" label="Project">
          <Select value={form.projectId || "default"} onValueChange={(id) => set({ projectId: id === "default" ? "" : id })}>
            <SelectTrigger id="project">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="default">Default project</SelectItem>
              {(projects.data?.items ?? []).map((item) => (
                <SelectItem key={item.id} value={item.id}>
                  {item.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field id="priority" label="Priority">
          <Select value={String(priority.value)} onValueChange={(value) => set({ priority: Number(value) })}>
            <SelectTrigger id="priority">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PRIORITIES.map((item) => (
                <SelectItem key={item.value} value={String(item.value)}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
      </div>
    </Fold>
  );
}
