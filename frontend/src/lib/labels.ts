import { humanize } from "@/lib/format";
import type { BotOut, BotType, DataType, FieldType, FilterOp, JobOut, RecordStatus, RenderMode, SiteTrait, TargetKind, TargetStatus } from "@/lib/types";

export const BOT_LABELS: Record<BotType, string> = {
  discovery: "Discovery bot",
  browser: "Browser bot",
  api: "API bot",
  document: "Document bot",
  structured_data: "Structured data bot",
  media: "Media bot",
  validation: "Validation bot",
};

export const DATA_LABELS: Record<DataType, { label: string; hint: string }> = {
  custom: { label: "Your fields", hint: "Records shaped by the field list" },
  articles: { label: "Articles", hint: "News, blog posts, documentation" },
  tables: { label: "Tables", hint: "Rows of HTML tables" },
  structured: { label: "Structured data", hint: "JSON-LD, microdata, OpenGraph" },
  comments: { label: "Comments and reviews", hint: "Public discussion on the page" },
  media: { label: "Media details", hint: "Images, video, audio, captions" },
  documents: { label: "Documents", hint: "PDF, DOCX, XLSX, PPTX, CSV, text" },
  api: { label: "API responses", hint: "Public JSON, XML and feeds" },
};

export const TRAIT_LABELS: Record<SiteTrait, string> = {
  static_html: "Static HTML",
  javascript_heavy: "Relies on JavaScript",
  single_page_app: "Single-page app",
  structured_data: "Structured data",
  api_backed: "Public API",
  paginated: "Pagination",
  infinite_scroll: "Infinite scroll",
  documents: "Documents to download",
};

export const FIELD_TYPE_LABELS: Record<FieldType, string> = {
  text: "Text",
  number: "Number",
  currency: "Money",
  date: "Date",
  url: "Link",
  email: "Email",
  phone: "Phone",
  boolean: "Yes or no",
  list: "List",
  image: "Image link",
};

export const RENDER_LABELS: Record<RenderMode, string> = {
  auto: "When a page needs it",
  always: "For every page",
  never: "Never",
};

export const RECORD_STATUS_LABELS: Record<RecordStatus, string> = {
  valid: "Valid",
  invalid: "Invalid",
  duplicate: "Duplicate",
  raw: "Not checked yet",
};

export const TARGET_STATUS_LABELS: Record<TargetStatus, string> = {
  pending: "Waiting",
  leased: "In progress",
  done: "Done",
  failed: "Failed",
  skipped: "Skipped",
  blocked: "Access restricted",
};

export const TARGET_KIND_LABELS: Record<TargetKind, string> = {
  page: "Page",
  render: "Browser page",
  api: "API",
  document: "Document",
  structured: "Structured data",
  media: "Media",
};

export const FILTER_OP_LABELS: Record<FilterOp, string> = {
  contains: "contains",
  equals: "is",
  not_equals: "is not",
  gt: "is more than",
  lt: "is less than",
  empty: "is empty",
  not_empty: "has a value",
};

export const ERROR_LABELS: Record<string, string> = {
  timeout: "Timed out",
  connection: "Connection failed",
  dns: "Address not found",
  tls: "Certificate problem",
  rate_limited: "Too many requests",
  server_error: "Server error",
  not_found: "Page not found",
  client_error: "Request not accepted",
  refused: "Refused by the site",
  robots_disallowed: "Disallowed by robots.txt",
  ssrf_blocked: "Private address blocked",
  out_of_scope: "Outside the crawl's scope",
  auth_required: "Sign-in required",
  captcha: "Human check",
  paywall: "Paywall",
  too_large: "Too large",
  too_many_redirects: "Too many redirects",
  unsupported_content: "Unsupported content",
  needs_javascript: "Needs JavaScript",
  parse_error: "Could not be read",
  no_data: "No data found",
  llm_error: "Language model error",
  browser_error: "Browser error",
  internal: "Internal error",
};

const METHOD_LABELS: Record<string, string> = {
  api: "API",
  csv: "CSV",
  docx: "Word document",
  embedded_json: "Embedded JSON",
  feed: "Feed",
  html: "HTML",
  http: "Plain request",
  json: "JSON",
  json_ld: "JSON-LD",
  llm: "Language model",
  opengraph: "OpenGraph",
  open_graph: "OpenGraph",
  pdf: "PDF",
  pptx: "Slides",
  rdfa: "RDFa",
  xlsx: "Spreadsheet",
  xml: "XML",
};

/** How something was read or extracted. New methods read fine without an entry here. */
export function methodLabel(method: string): string {
  return METHOD_LABELS[method] ?? humanize(method);
}

export function errorLabel(errorClass: string): string {
  return ERROR_LABELS[errorClass] ?? errorClass.replace(/_/g, " ");
}

/** live: work in progress. ok: finished well. warn: needs a look. bad: failed. */
export type Tone = "live" | "ok" | "warn" | "bad" | "quiet" | "plain";

/** Statuses the server reports plus the short transitions between asking for a change and seeing it happen. */
export type ShownStatus =
  | "queued" | "preparing" | "starting" | "running" | "idle" | "paused" | "stopping" | "stopped" | "completed" | "failed" | "pausing" | "resuming";

export const STATUS_LABELS: Record<ShownStatus, { label: string; tone: Tone }> = {
  queued: { label: "Queued", tone: "quiet" },
  preparing: { label: "Preparing", tone: "live" },
  starting: { label: "Starting", tone: "live" },
  running: { label: "Running", tone: "live" },
  idle: { label: "Idle", tone: "quiet" },
  pausing: { label: "Pausing", tone: "warn" },
  paused: { label: "Paused", tone: "warn" },
  resuming: { label: "Resuming", tone: "live" },
  stopping: { label: "Stopping", tone: "plain" },
  stopped: { label: "Stopped", tone: "quiet" },
  completed: { label: "Completed", tone: "ok" },
  failed: { label: "Failed", tone: "bad" },
};

export function shownStatus(item: Pick<BotOut | JobOut, "status" | "desired_state">): ShownStatus {
  const { status, desired_state: wanted } = item;
  if (status === "stopped" || status === "completed" || status === "failed") return status;
  if (status === "stopping") return wanted === "pause" ? "pausing" : "stopping"; // winding down for either reason
  if (wanted === "stop") return "stopping";
  if (wanted === "pause" && status !== "paused") return "pausing";
  if (wanted === "run" && status === "paused") return "resuming";
  return status;
}

export type ControlAction = "pause" | "resume" | "stop";

/** Which of pause, resume and stop make sense right now. */
export function availableActions(item: Pick<BotOut | JobOut, "status" | "desired_state">): ControlAction[] {
  const shown = shownStatus(item);
  if (shown === "stopped" || shown === "completed" || shown === "failed" || shown === "stopping") return [];
  return shown === "paused" || shown === "pausing" ? ["resume", "stop"] : ["pause", "stop"];
}
