// Mirrors backend/omniscrape/{schemas,contracts,enums}.py. Keep the two in step.

export type UUID = string;
export type ISODate = string;

export const BOT_TYPES = ["discovery", "browser", "api", "document", "structured_data", "media", "validation"] as const;
export type BotType = (typeof BOT_TYPES)[number];

export const BOT_STATUSES = ["queued", "starting", "running", "idle", "paused", "stopping", "stopped", "completed", "failed"] as const;
export type BotStatus = (typeof BOT_STATUSES)[number];

export const JOB_STATUSES = ["queued", "preparing", "running", "paused", "stopping", "stopped", "completed", "failed"] as const;
export type JobStatus = (typeof JOB_STATUSES)[number];

export const ACTIVE_JOB_STATUSES: readonly JobStatus[] = ["queued", "preparing", "running", "paused", "stopping"];
export const FINAL_BOT_STATUSES: readonly BotStatus[] = ["stopped", "completed", "failed"];

export type DesiredState = "run" | "pause" | "stop";

export const TARGET_KINDS = ["page", "render", "api", "document", "structured", "media"] as const;
export type TargetKind = (typeof TARGET_KINDS)[number];
export const TARGET_STATUSES = ["pending", "leased", "done", "failed", "skipped", "blocked"] as const;
export type TargetStatus = (typeof TARGET_STATUSES)[number];

export const RECORD_STATUSES = ["valid", "invalid", "duplicate", "raw"] as const;
export type RecordStatus = (typeof RECORD_STATUSES)[number];

export const FIELD_TYPES = ["text", "number", "currency", "date", "url", "email", "phone", "boolean", "list", "image"] as const;
export type FieldType = (typeof FIELD_TYPES)[number];

export type RenderMode = "auto" | "always" | "never";

export const EXPORT_FORMATS = ["csv", "json", "jsonl", "xlsx", "sqlite", "postgres", "postgres_table"] as const;
export type ExportFormat = (typeof EXPORT_FORMATS)[number];

export const DATA_TYPES = ["custom", "articles", "tables", "structured", "comments", "media", "documents", "api"] as const;
export type DataType = (typeof DATA_TYPES)[number];

export interface Listing<T> {
  items: T[];
  total: number;
}

// ---- accounts

export interface UserOut {
  id: UUID;
  email: string;
  display_name: string;
  role: "admin" | "member";
  created_at: ISODate;
}

export interface AuthStatus {
  setup_required: boolean;
  registration_open: boolean;
  user: UserOut | null;
}

// ---- projects, schemas, credentials

export interface ProjectIn {
  name: string;
  description: string;
}

export interface ProjectOut extends ProjectIn {
  id: UUID;
  created_at: ISODate;
  updated_at: ISODate;
  job_count: number;
  record_count: number;
}

export interface FieldSpec {
  name: string;
  type: FieldType;
  description: string;
  required: boolean;
  identity: boolean;
  selector: string | null;
  attribute: string | null;
}

export interface SchemaSpec {
  entity: string;
  description: string;
  item_selector: string | null;
  fields: FieldSpec[];
}

export interface SchemaIn {
  name: string;
  description: string;
  definition: SchemaSpec;
}

export interface SchemaOut extends SchemaIn {
  id: UUID;
  created_at: ISODate;
  updated_at: ISODate;
}

export type CredentialScheme = "bearer" | "basic" | "header" | "query";

export interface CredentialIn {
  name: string;
  domain: string;
  scheme: CredentialScheme;
  header_name: string;
  secret: string;
  authorized: true;
}

export interface CredentialOut {
  id: UUID;
  name: string;
  domain: string;
  scheme: CredentialScheme;
  header_name: string;
  created_at: ISODate;
  last_used_at: ISODate | null;
}

// ---- jobs and bots

export interface JobConfig {
  start_urls: string[];
  max_depth: number;
  max_pages: number;
  allowed_domains: string[];
  include_patterns: string[];
  exclude_patterns: string[];
  crawl_delay_seconds: number;
  max_concurrency: number;
  page_timeout_seconds: number;
  render: RenderMode;
  follow_links: boolean;
  use_sitemap: boolean;
  incremental: boolean;
  probe_media: boolean;
  max_scrolls: number;
  bot_types: BotType[];
  data_types: DataType[];
  extraction_schema: SchemaSpec | null;
  credential_id: string | null;
  output_format: ExportFormat;
  export_on_finish: boolean;
  identity: string;
}

export interface ExtractionPlan {
  summary: string;
  planner: string;
  extraction_schema: SchemaSpec | null;
  bot_types: BotType[];
  data_types: DataType[];
  url_hints: string[];
  max_pages?: number | null; // these three only when the instruction names them
  max_depth?: number | null;
  output_format?: ExportFormat | null;
  steps: string[];
  warnings: string[];
}

export interface Signal {
  detected: boolean;
  confidence: number;
  evidence: string[];
}

export const SITE_TRAITS = [
  "static_html",
  "javascript_heavy",
  "single_page_app",
  "structured_data",
  "api_backed",
  "paginated",
  "infinite_scroll",
  "documents",
] as const;
export type SiteTrait = (typeof SITE_TRAITS)[number];

export interface SiteProfile {
  url: string;
  final_url: string;
  domain: string;
  status_code: number | null;
  title: string | null;
  description: string | null;
  traits: Partial<Record<SiteTrait, Signal>>;
  technologies: string[];
  strategy: string[];
  recommended_bots: BotType[];
  render_required: boolean;
  api_endpoints: string[];
  document_links: string[];
  sitemap_urls: string[];
  robots: { found?: boolean; crawl_delay?: number | null; start_url_allowed?: boolean; sitemaps?: string[] };
  warnings: string[];
  failure: { error_class: string; reason: string; suggestion: string } | null;
}

export const SOURCE_ACCESS = ["open", "api_key", "feed", "pages", "licensed", "account"] as const;
export type SourceAccess = (typeof SOURCE_ACCESS)[number];

export type Verdict = "open" | "needs_browser" | "robots" | "bot_check" | "sign_in" | "paywall" | "refused" | "rate_limited" | "not_found" | "unreachable" | "failed";

export interface SourceNeed {
  kind: "identity" | "credential";
  text: string;
  url: string | null;
  domain: string | null;
  scheme: CredentialScheme | null;
  name: string | null;
}

export interface SourcePreset {
  id: string;
  label: string;
  description: string;
  config: Partial<JobConfig>;
  needs: SourceNeed[];
}

export interface SourceCheck {
  url: string;
  source_id: string | null;
  verdict: Verdict;
  reason: string;
  suggestion: string;
  status_code: number | null;
  title: string | null;
  traits: string[];
  crawl_delay: number | null;
  records?: number | null; // on the first page, for the start address of a preset
  more?: boolean;
  sample?: Record<string, string | number | boolean | null>;
  checked_at: string;
}

export interface SourceOut {
  id: string;
  name: string;
  region: string;
  category: string;
  access: SourceAccess;
  homepage: string;
  domains: string[];
  summary: string;
  note: string;
  presets: SourcePreset[];
  links: { label: string; url: string }[];
  last_check: SourceCheck | null;
}

export interface SourceList {
  reviewed: string;
  items: SourceOut[];
}

export interface InspectIn {
  identity?: string;
  url: string;
  instruction: string;
  render: RenderMode;
}

export interface InspectOut {
  profile: SiteProfile;
  plan: ExtractionPlan;
}

export interface JobCreate {
  name: string | null;
  project_id: UUID | null;
  schema_id: UUID | null;
  instruction: string;
  priority: number;
  // Left out: what the instruction says, or else the server's default.
  config: Omit<JobConfig, "max_pages" | "max_depth" | "output_format" | "export_on_finish"> & Partial<JobConfig>;
}

export interface BotOut {
  id: UUID;
  job_id: UUID;
  bot_type: BotType;
  name: string;
  assigned_domain: string;
  status: BotStatus;
  desired_state: DesiredState;
  current_task: string;
  pages_processed: number;
  records_extracted: number;
  errors_count: number;
  bytes_downloaded: number;
  active_seconds: number;
  cpu_percent: number;
  memory_mb: number;
  worker_id: string | null;
  heartbeat_at: ISODate | null;
  restarts: number;
  error: string | null;
  started_at: ISODate | null;
  finished_at: ISODate | null;
  created_at: ISODate;
  job_name: string | null;
  progress: number | null;
}

export interface JobOut {
  id: UUID;
  project_id: UUID;
  schema_id: UUID | null;
  name: string;
  instruction: string;
  status: JobStatus;
  desired_state: DesiredState;
  priority: number;
  config: JobConfig;
  plan: ExtractionPlan | null;
  pages_crawled: number;
  records_extracted: number;
  failed_requests: number;
  bytes_downloaded: number;
  error_class: string | null;
  error: string | null;
  suggestion: string | null;
  started_at: ISODate | null;
  finished_at: ISODate | null;
  created_at: ISODate;
  updated_at: ISODate;
  queue: Partial<Record<TargetStatus, number>>;
  record_counts: Partial<Record<RecordStatus, number>>;
}

export type LogLevel = "debug" | "info" | "warning" | "error";
export const LOG_LEVELS: readonly LogLevel[] = ["debug", "info", "warning", "error"];

export interface LogOut {
  id: UUID;
  seq: number;
  job_id: UUID;
  bot_id: UUID | null;
  level: string;
  event: string;
  message: string;
  context: Record<string, unknown>;
  created_at: ISODate;
}

export interface MetricOut {
  bot_id: UUID;
  pages: number;
  records: number;
  errors: number;
  bytes_downloaded: number;
  cpu_percent: number;
  memory_mb: number;
  sampled_at: ISODate;
}

export interface JobMetric {
  sampled_at: ISODate;
  pages: number;
  records: number;
  errors: number;
  memory_mb: number;
  cpu_percent: number;
}

export interface SiteOut {
  domain: string;
  url: string;
  read: number;
  records: number;
  waiting: number;
  closed: number;
  failed: number;
  skipped: number;
  error_class: string | null;
  error: string | null;
}

export interface PageOut {
  id: UUID;
  bot_id: UUID | null;
  url: string;
  final_url: string;
  canonical_url: string | null;
  depth: number;
  status_code: number | null;
  content_type: string;
  content_length: number;
  change_status: string;
  method: string;
  title: string | null;
  description: string | null;
  internal_links: number;
  external_links: number;
  page_metadata: Record<string, unknown>;
  elapsed_ms: number;
  duplicate_of: UUID | null;
  fetched_at: ISODate;
}

export interface TargetOut {
  id: UUID;
  kind: TargetKind;
  url: string;
  depth: number;
  priority: number;
  status: TargetStatus;
  attempts: number;
  error_class: string | null;
  error: string | null;
  suggestion: string | null;
  updated_at: ISODate;
}

export interface FailureGroup {
  error_class: string;
  count: number;
  reason: string;
  suggestion: string;
  sample_urls: string[];
}

export interface BotTypeInfo {
  type: BotType;
  label: string;
  description: string;
  consumes: string[];
  uses_network: boolean;
}

// ---- records and exports

export interface RecordIssue {
  field?: string;
  code?: string;
  message?: string;
}

export interface RecordOut {
  id: UUID;
  job_id: UUID;
  bot_id: UUID | null;
  page_id: UUID | null;
  record_type: string;
  source_url: string;
  data: Record<string, unknown>;
  method: string;
  confidence: number;
  status: RecordStatus;
  duplicate_of: UUID | null;
  issues: RecordIssue[];
  created_at: ISODate;
}

export interface RecordDetail extends RecordOut {
  raw_data: Record<string, unknown> | null;
  page: PageOut | null;
  duplicates: RecordOut[];
}

export interface ColumnInfo {
  key: string;
  label: string;
  type: "text" | "number" | "date" | "url" | "boolean" | "list" | "object";
  coverage: number;
}

export interface RecordPage extends Listing<RecordOut> {
  columns: ColumnInfo[];
}

export interface RecordFacets {
  record_types: Record<string, number>;
  statuses: Partial<Record<RecordStatus, number>>;
  methods: Record<string, number>;
  bots: { id: UUID; name: string; bot_type: BotType; count: number }[];
}

export const FILTER_OPS = ["contains", "equals", "not_equals", "gt", "lt", "empty", "not_empty"] as const;
export type FilterOp = (typeof FILTER_OPS)[number];

export interface FieldFilter {
  field: string;
  op: FilterOp;
  value: string;
}

export interface ExportOptions {
  record_ids: UUID[];
  record_types: string[];
  bot_ids: UUID[];
  statuses: RecordStatus[];
  fields: string[];
  search: string;
  filters: FieldFilter[];
  include_metadata: boolean;
}

export interface ExportIn {
  job_id: UUID;
  format: ExportFormat;
  options: ExportOptions;
}

export type ExportStatus = "queued" | "running" | "completed" | "failed";

export interface ExportOut {
  id: UUID;
  job_id: UUID;
  format: ExportFormat;
  options: Partial<ExportOptions>;
  status: ExportStatus;
  record_count: number;
  file_name: string | null;
  file_size: number | null;
  error: string | null;
  created_at: ISODate;
  finished_at: ISODate | null;
  job_name: string | null;
}

export interface ExportFormatInfo {
  format: ExportFormat;
  label: string;
  extension: string;
  available: boolean;
  note: string | null;
}

// ---- system

export interface WorkerOut {
  id: string;
  hostname: string;
  pid: number;
  slots: number;
  busy: number;
  cpu_percent: number;
  memory_percent: number;
  started_at: ISODate;
  heartbeat_at: ISODate;
  healthy: boolean;
}

export interface SystemInfo {
  version: string;
  environment: string;
  native_core: boolean;
  workers: WorkerOut[];
  queues: Record<string, number>;
  llm: { enabled: boolean; provider: string | null; model: string | null; base_url_host: string | null };
  limits: {
    max_pages_per_job: number;
    max_depth: number;
    min_crawl_delay_seconds: number;
    max_domain_concurrency: number;
  };
  user_agent: string;
}

export interface LlmTest {
  ok: boolean;
  latency_ms: number | null;
  error: string | null;
}

export interface AuditOut {
  id: UUID;
  user_id: UUID | null;
  action: string;
  entity_type: string;
  entity_id: string;
  detail: Record<string, unknown>;
  ip_address: string | null;
  created_at: ISODate;
}

export type OverviewRange = "24h" | "7d" | "30d";

export interface ActivityBucket {
  bucket: ISODate;
  pages: number;
  records: number;
  failures: number;
}

export interface Overview {
  range: OverviewRange;
  totals: {
    jobs: number;
    active_jobs: number;
    active_bots: number;
    pages_crawled: number;
    records_extracted: number;
    failed_requests: number;
    queue_length: number;
    pages_per_minute: number;
    success_rate: number | null; // null when nothing was fetched
  };
  activity: ActivityBucket[];
  records_by_type: { record_type: string; count: number }[];
  failures_by_class: { error_class: string; count: number; suggestion: string }[];
  recent_jobs: JobOut[];
  workers: WorkerOut[];
}

// ---- live events

export type LiveEvent =
  | { type: "job.updated"; job_id: UUID; data: JobOut }
  | { type: "bot.updated"; job_id: UUID; data: BotOut }
  | { type: "log"; job_id: UUID; data: LogOut }
  | { type: "record.created"; job_id: UUID; data: RecordOut }
  | { type: "export.updated"; job_id: UUID; data: ExportOut };

export type ServerMessage = LiveEvent | { type: "ready" | "ping" | "subscribed" | "error" };
