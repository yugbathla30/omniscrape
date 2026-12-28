import type {
  BotType, DataType, ExportFormat, ExtractionPlan, FieldSpec, FieldType, JobConfig, JobCreate, JobOut, RenderMode, SchemaSpec, SystemInfo,
} from "@/lib/types";
import { jobName } from "@/lib/format";
import { parseUrls } from "@/lib/url";

/** One row of the field editor. Text inputs hold "" where the API wants null. */
export interface FieldRow {
  key: string; // stable while the row is edited and moved
  name: string;
  type: FieldType;
  description: string;
  required: boolean;
  identity: boolean;
  selector: string;
  attribute: string;
}

export interface SchemaForm {
  entity: string;
  description: string;
  itemSelector: string;
  fields: FieldRow[];
}

export interface JobForm {
  urls: string;
  instruction: string;
  name: string;
  projectId: string;
  priority: number;
  schema: SchemaForm;
  schemaId: string | null;
  botTypes: BotType[]; // empty: chosen automatically
  dataTypes: DataType[]; // empty: chosen automatically
  maxDepth: string;
  maxPages: string;
  delay: string;
  concurrency: string;
  timeout: string;
  maxScrolls: string;
  domains: string;
  include: string;
  exclude: string;
  render: RenderMode;
  followLinks: boolean;
  useSitemap: boolean;
  incremental: boolean;
  probeMedia: boolean;
  credentialId: string;
  identity: string;
  outputFormat: ExportFormat;
  exportOnFinish: boolean;
  chosen: NamedSetting[];
}

/** Settings that a sentence can name too. They are sent only when somebody chose them here, so that the sentence counts otherwise. */
export type NamedSetting = "maxPages" | "maxDepth" | "outputFormat" | "exportOnFinish";
const NAMED: readonly NamedSetting[] = ["maxPages", "maxDepth", "outputFormat", "exportOnFinish"];

export type FormErrors = Partial<Record<string, string>>;

let counter = 0;
const nextKey = () => `f${(counter += 1)}`;

export function newField(spec: Partial<FieldSpec> = {}): FieldRow {
  return {
    key: nextKey(),
    name: spec.name ?? "",
    type: spec.type ?? "text",
    description: spec.description ?? "",
    required: spec.required ?? false,
    identity: spec.identity ?? false,
    selector: spec.selector ?? "",
    attribute: spec.attribute ?? "",
  };
}

export const emptySchema = (): SchemaForm => ({ entity: "", description: "", itemSelector: "", fields: [] });

export function schemaToForm(spec: SchemaSpec | null | undefined): SchemaForm {
  if (!spec) return emptySchema();
  return { entity: spec.entity, description: spec.description, itemSelector: spec.item_selector ?? "", fields: spec.fields.map((field) => newField(field)) };
}

export function emptyForm(): JobForm {
  return {
    urls: "",
    instruction: "",
    name: "",
    projectId: "",
    priority: 5,
    schema: emptySchema(),
    schemaId: null,
    botTypes: [],
    dataTypes: [],
    maxDepth: "3",
    maxPages: "100",
    delay: "0.5",
    concurrency: "4",
    timeout: "30",
    maxScrolls: "10",
    domains: "",
    include: "",
    exclude: "",
    render: "auto",
    followLinks: true,
    useSitemap: true,
    incremental: false,
    probeMedia: false,
    credentialId: "",
    identity: "",
    outputFormat: "json",
    exportOnFinish: false,
    chosen: [],
  };
}

/** A change made by hand. It remembers which of the named settings are the person's own choice. */
export function edit(form: JobForm, patch: Partial<JobForm>): JobForm {
  const now = NAMED.filter((name) => name in patch);
  return { ...form, ...patch, chosen: now.length ? [...new Set([...form.chosen, ...now])] : form.chosen };
}

/** Settings of an existing job, ready to edit and start as a new one. */
export function jobToForm(job: Pick<JobOut, "instruction" | "priority" | "project_id" | "config">): JobForm {
  const { config } = job;
  return {
    urls: config.start_urls.join("\n"),
    instruction: job.instruction,
    name: "",
    projectId: job.project_id,
    priority: job.priority,
    schema: schemaToForm(config.extraction_schema),
    schemaId: null,
    botTypes: config.bot_types,
    dataTypes: config.data_types,
    maxDepth: String(config.max_depth),
    maxPages: String(config.max_pages),
    delay: String(config.crawl_delay_seconds),
    concurrency: String(config.max_concurrency),
    timeout: String(config.page_timeout_seconds),
    maxScrolls: String(config.max_scrolls),
    domains: config.allowed_domains.join("\n"),
    include: config.include_patterns.join("\n"),
    exclude: config.exclude_patterns.join("\n"),
    render: config.render,
    followLinks: config.follow_links,
    useSitemap: config.use_sitemap,
    incremental: config.incremental,
    probeMedia: config.probe_media,
    credentialId: config.credential_id ?? "",
    identity: config.identity ?? "",
    outputFormat: config.output_format,
    exportOnFinish: config.export_on_finish,
    chosen: [...NAMED],
  };
}

/** A catalog preset as a form. Presets name only what differs from the defaults. */
export function presetToForm(name: string, config: Partial<JobConfig>, identity: string): JobForm {
  const form = emptyForm();
  return {
    ...form,
    name,
    urls: (config.start_urls ?? []).join("\n"),
    botTypes: config.bot_types ?? form.botTypes,
    dataTypes: config.data_types ?? form.dataTypes,
    maxDepth: String(config.max_depth ?? form.maxDepth),
    maxPages: String(config.max_pages ?? form.maxPages),
    delay: String(config.crawl_delay_seconds ?? form.delay),
    concurrency: String(config.max_concurrency ?? form.concurrency),
    render: config.render ?? form.render,
    followLinks: config.follow_links ?? form.followLinks,
    useSitemap: config.use_sitemap ?? form.useSitemap,
    identity,
    chosen: [...(config.max_pages === undefined ? [] : ["maxPages" as const]), ...(config.max_depth === undefined ? [] : ["maxDepth" as const])],
  };
}

/** Copies what the planner proposed into the form, for the person to change. */
export function applyPlan(form: JobForm, plan: ExtractionPlan): JobForm {
  const named: Partial<JobForm> = {
    ...(plan.max_pages && !form.chosen.includes("maxPages") ? { maxPages: String(plan.max_pages) } : {}),
    ...(plan.max_depth != null && !form.chosen.includes("maxDepth") ? { maxDepth: String(plan.max_depth) } : {}),
    ...(plan.output_format && !form.chosen.includes("outputFormat") ? { outputFormat: plan.output_format, exportOnFinish: true } : {}),
  };
  return edit(form, {
    schema: plan.extraction_schema ? schemaToForm(plan.extraction_schema) : form.schema,
    schemaId: plan.extraction_schema ? null : form.schemaId,
    botTypes: plan.bot_types,
    dataTypes: plan.data_types,
    ...named,
  });
}

/** The same clean-up the server does: lower case, underscores, no edges. */
export function toFieldName(value: string): string {
  return value.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

export function buildSchema(form: SchemaForm): { spec: SchemaSpec | null; errors: FormErrors } {
  const errors: FormErrors = {};
  if (!form.fields.length) return { spec: null, errors };
  const seen = new Set<string>();
  const fields = form.fields.map((row): FieldSpec => {
    const name = toFieldName(row.name);
    if (!name) errors[`field.${row.key}`] = "Name this field or remove it";
    else if (!/^[a-z][a-z0-9_]{0,62}$/.test(name)) errors[`field.${row.key}`] = "Start with a letter and keep it under 63 characters";
    else if (seen.has(name)) errors[`field.${row.key}`] = `There is already a field called ${name}`;
    seen.add(name);
    return {
      name,
      type: row.type,
      description: row.description.trim(),
      required: row.required,
      identity: row.identity,
      selector: row.selector.trim() || null,
      attribute: row.attribute.trim() || null,
    };
  });
  if (fields.length > 60) errors.fields = "A record can have at most 60 fields";
  return {
    spec: { entity: toFieldName(form.entity) || "item", description: form.description.trim(), item_selector: form.itemSelector.trim() || null, fields },
    errors,
  };
}

const lines = (text: string) => [...new Set(text.split(/\n/).map((line) => line.trim()).filter(Boolean))];

// Regular expressions are Python's, so the server checks their syntax.
const tooLong = (patterns: readonly string[]) => (patterns.some((pattern) => pattern.length > 300) ? "A pattern can have at most 300 characters" : null);

export interface NumberRule {
  min: number;
  max: number;
  whole?: boolean;
}

export type NumberField = "maxDepth" | "maxPages" | "delay" | "concurrency" | "timeout" | "maxScrolls";

export function numberRules(limits?: SystemInfo["limits"]): Record<NumberField, NumberRule> {
  return {
    maxDepth: { min: 0, max: limits?.max_depth ?? 50, whole: true },
    maxPages: { min: 1, max: limits?.max_pages_per_job ?? 1_000_000, whole: true },
    delay: { min: limits?.min_crawl_delay_seconds ?? 0, max: 120 },
    concurrency: { min: 1, max: Math.min(32, limits?.max_domain_concurrency ?? 32), whole: true },
    timeout: { min: 1, max: 300 },
    maxScrolls: { min: 0, max: 200, whole: true },
  };
}

function readNumber(text: string, rule: NumberRule): number | string {
  const value = Number(text.trim());
  if (!text.trim() || !Number.isFinite(value)) return "Enter a number";
  if (rule.whole && !Number.isInteger(value)) return "Enter a whole number";
  if (value < rule.min || value > rule.max) return `Between ${rule.min} and ${rule.max}`;
  return value;
}

/** Checks the form and turns it into the request body. `payload` is null while there are errors. */
export function buildJob(form: JobForm, limits?: SystemInfo["limits"]): { payload: JobCreate | null; errors: FormErrors } {
  const errors: FormErrors = {};
  const { urls, invalid } = parseUrls(form.urls);
  if (invalid.length) errors.urls = `Not a web address: ${invalid[0]}`;
  else if (!urls.length) errors.urls = "Enter at least one web address";
  else if (urls.length > 50) errors.urls = "A crawl can start from at most 50 addresses";

  const rules = numberRules(limits);
  const numbers = {} as Record<NumberField, number>;
  for (const field of Object.keys(rules) as NumberField[]) {
    const result = readNumber(form[field], rules[field]);
    if (typeof result === "string") errors[field] = result;
    else numbers[field] = result;
  }

  const include = lines(form.include);
  const exclude = lines(form.exclude);
  const includeProblem = tooLong(include);
  const excludeProblem = tooLong(exclude);
  if (includeProblem) errors.include = includeProblem;
  if (excludeProblem) errors.exclude = excludeProblem;

  const identity = form.identity.trim().replace(/\s+/g, " ");
  if (identity && !/[^\s@]+@[^\s@]+\.[a-z]{2,}|https?:\/\/\S+\.\S+/i.test(identity)) errors.identity = "Add an email address or web page, for example: Acme Research data@acme.com";

  const { spec, errors: schemaErrors } = buildSchema(form.schema);
  Object.assign(errors, schemaErrors);
  if (Object.keys(errors).length) return { payload: null, errors };

  const own = (name: NamedSetting) => !form.instruction.trim() || form.chosen.includes(name);
  const config: JobCreate["config"] = {
    start_urls: urls,
    ...(own("maxDepth") ? { max_depth: numbers.maxDepth } : {}),
    ...(own("maxPages") ? { max_pages: numbers.maxPages } : {}),
    allowed_domains: lines(form.domains.replace(/,/g, "\n")).map((domain) => domain.replace(/^https?:\/\//i, "").replace(/\/.*$/, "").toLowerCase()),
    include_patterns: include,
    exclude_patterns: exclude,
    crawl_delay_seconds: numbers.delay,
    max_concurrency: numbers.concurrency,
    page_timeout_seconds: numbers.timeout,
    render: form.render,
    follow_links: form.followLinks,
    use_sitemap: form.useSitemap,
    incremental: form.incremental,
    probe_media: form.probeMedia,
    max_scrolls: numbers.maxScrolls,
    bot_types: form.botTypes,
    data_types: form.dataTypes,
    extraction_schema: spec,
    credential_id: form.credentialId || null,
    identity,
    ...(own("outputFormat") ? { output_format: form.outputFormat } : {}),
    ...(own("exportOnFinish") ? { export_on_finish: form.exportOnFinish } : {}),
  };
  return {
    payload: {
      name: form.name.trim() || jobName(urls[0]!),
      project_id: form.projectId || null,
      schema_id: form.schemaId,
      instruction: form.instruction.trim(),
      priority: form.priority,
      config,
    },
    errors,
  };
}

/** Where an error sits, so the screen can open the right section. */
export function errorSection(errors: FormErrors): "start" | "fields" | "access" | "limits" | null {
  const names = Object.keys(errors);
  if (!names.length) return null;
  if (names.includes("urls")) return "start";
  if (names.includes("identity")) return "access";
  return names.some((name) => name.startsWith("field")) ? "fields" : "limits";
}
