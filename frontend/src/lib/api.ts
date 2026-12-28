import type {
  AuditOut, AuthStatus, BotOut, BotTypeInfo, CredentialIn, CredentialOut, ExportFormatInfo, ExportIn, ExportOut, FailureGroup, InspectIn,
  InspectOut, JobCreate, JobMetric, JobOut, Listing, LlmTest, LogOut, MetricOut, Overview, OverviewRange, PageOut, SiteOut, ProjectIn, ProjectOut,
  RecordDetail, RecordFacets, RecordPage, SchemaIn, SchemaOut, SiteProfile, SystemInfo, TargetOut, UserOut,
  SourceCheck, SourceList,
} from "@/lib/types";

export const API_BASE = "/api/v1";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

interface ValidationItem {
  loc?: (string | number)[];
  msg?: string;
}

const FIELD_NAMES: Record<string, string> = {
  start_urls: "Web addresses",
  max_depth: "Link depth",
  max_pages: "Page limit",
  allowed_domains: "Allowed domains",
  include_patterns: "Include patterns",
  exclude_patterns: "Exclude patterns",
  crawl_delay_seconds: "Delay between requests",
  max_concurrency: "Requests at once",
  page_timeout_seconds: "Page timeout",
  max_scrolls: "Scrolls per page",
  extraction_schema: "Fields",
  definition: "Fields",
};

/** Turns FastAPI's error bodies into one readable sentence. */
export function readDetail(body: unknown, status: number): string {
  const detail = body !== null && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : null;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    return (detail as ValidationItem[])
      .map((item) => {
        const path = (item.loc ?? []).filter((part): part is string => typeof part === "string" && !["body", "query", "path", "config"].includes(part));
        const last = path.at(-1);
        const name = last ? (FIELD_NAMES[last] ?? last.replace(/_/g, " ")) : "";
        const message = (item.msg ?? "Not valid").replace(/^Value error, /, "");
        return name ? `${name.charAt(0).toUpperCase()}${name.slice(1)}: ${message}` : message;
      })
      .join(". ");
  }
  if (status === 502 || status === 503 || status === 504) return "The server is not responding. Check that the API is running.";
  return `The server answered with status ${status}.`;
}

type Params = Record<string, string | number | boolean | null | undefined | readonly string[]>;

export function queryString(params: Params): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value == null || value === "") continue;
    if (Array.isArray(value)) for (const item of value as readonly string[]) search.append(key, item);
    else search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

let onUnauthorized: (() => void) | null = null;

/** Called when any request finds that the session has ended. */
export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}

/** Whole numbers too long for a browser, such as post IDs, stay the text they were sent as. Rounded, they would name another post. */
export function parseJson(text: string): unknown {
  if (!/\d{16}/.test(text)) return JSON.parse(text);
  const exact = (_key: string, value: unknown, context?: { source?: string }) =>
    Number.isInteger(value) && !Number.isSafeInteger(value) && /^-?\d+$/.test(context?.source ?? "") ? context?.source : value;
  return JSON.parse(text, exact);
}

interface RequestOptions {
  params?: Params;
  body?: unknown;
  signal?: AbortSignal;
}

async function request<T>(method: string, path: string, { params = {}, body, signal }: RequestOptions = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}${queryString(params)}`, {
      method,
      credentials: "same-origin",
      headers: body === undefined ? { Accept: "application/json" } : { Accept: "application/json", "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "The server can't be reached. Check your connection and that the API is running.");
  }
  if (response.status === 401 && !path.startsWith("/auth/")) onUnauthorized?.();
  if (!response.ok) {
    const problem: unknown = await response.json().catch(() => null);
    throw new ApiError(response.status, readDetail(problem, response.status));
  }
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  return (text ? parseJson(text) : undefined) as T;
}

const get = <T>(path: string, params?: Params, signal?: AbortSignal) => request<T>("GET", path, { params, signal });
const post = <T>(path: string, body?: unknown) => request<T>("POST", path, { body });

export interface JobsQuery extends Params {
  status?: readonly string[];
  project_id?: string;
  search?: string;
  limit?: number;
  offset?: number;
}

export interface BotsQuery extends Params {
  active?: boolean;
  status?: string;
  bot_type?: string;
  job_id?: string;
  limit?: number;
  offset?: number;
}

export interface LogsQuery extends Params {
  after_seq?: number;
  before_seq?: number;
  level?: readonly string[];
  bot_id?: string;
  search?: string;
  limit?: number;
}

export interface RecordsQuery extends Params {
  job_id?: string;
  record_type?: string;
  status?: readonly string[];
  bot_id?: string;
  method?: string;
  search?: string;
  filters?: string;
  sort?: string;
  order?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

type Action = "pause" | "resume" | "stop";

export const api = {
  auth: {
    status: (signal?: AbortSignal) => get<AuthStatus>("/auth/status", undefined, signal),
    register: (body: { email: string; password: string; display_name: string }) => post<UserOut>("/auth/register", body),
    login: (body: { email: string; password: string }) => post<UserOut>("/auth/login", body),
    logout: () => post<void>("/auth/logout"),
  },
  overview: (range: OverviewRange, signal?: AbortSignal) => get<Overview>("/overview", { range }, signal),
  projects: {
    list: (signal?: AbortSignal) => get<Listing<ProjectOut>>("/projects", { limit: 200 }, signal),
    create: (body: ProjectIn) => post<ProjectOut>("/projects", body),
    update: (id: string, body: ProjectIn) => request<ProjectOut>("PATCH", `/projects/${id}`, { body }),
    remove: (id: string) => request<void>("DELETE", `/projects/${id}`),
  },
  schemas: {
    list: (signal?: AbortSignal) => get<Listing<SchemaOut>>("/schemas", { limit: 200 }, signal),
    create: (body: SchemaIn) => post<SchemaOut>("/schemas", body),
    update: (id: string, body: SchemaIn) => request<SchemaOut>("PUT", `/schemas/${id}`, { body }),
    remove: (id: string) => request<void>("DELETE", `/schemas/${id}`),
  },
  credentials: {
    list: (signal?: AbortSignal) => get<Listing<CredentialOut>>("/credentials", { limit: 200 }, signal),
    create: (body: CredentialIn) => post<CredentialOut>("/credentials", body),
    remove: (id: string) => request<void>("DELETE", `/credentials/${id}`),
  },
  sources: {
    list: (signal?: AbortSignal) => get<SourceList>("/sources", undefined, signal),
    check: (body: { url: string; identity?: string }, signal?: AbortSignal) => request<SourceCheck>("POST", "/sources/check", { body, signal }),
  },
  inspect: (body: InspectIn, signal?: AbortSignal) => request<InspectOut>("POST", "/inspect", { body, signal }),
  jobs: {
    list: (query: JobsQuery, signal?: AbortSignal) => get<Listing<JobOut>>("/jobs", query, signal),
    get: (id: string, signal?: AbortSignal) => get<JobOut>(`/jobs/${id}`, undefined, signal),
    create: (body: JobCreate) => post<JobOut>("/jobs", body),
    act: (id: string, action: Action) => post<JobOut>(`/jobs/${id}/${action}`),
    rerun: (id: string) => post<JobOut>(`/jobs/${id}/rerun`),
    remove: (id: string) => request<void>("DELETE", `/jobs/${id}`),
    bots: (id: string, signal?: AbortSignal) => get<BotOut[]>(`/jobs/${id}/bots`, undefined, signal),
    logs: (id: string, query: LogsQuery, signal?: AbortSignal) => get<LogOut[]>(`/jobs/${id}/logs`, query, signal),
    sites: (id: string, signal?: AbortSignal) => get<SiteOut[]>(`/jobs/${id}/sites`, undefined, signal),
    pages: (id: string, query: Params, signal?: AbortSignal) => get<Listing<PageOut>>(`/jobs/${id}/pages`, query, signal),
    targets: (id: string, query: Params, signal?: AbortSignal) => get<Listing<TargetOut>>(`/jobs/${id}/targets`, query, signal),
    failures: (id: string, signal?: AbortSignal) => get<FailureGroup[]>(`/jobs/${id}/failures`, undefined, signal),
    profiles: (id: string, signal?: AbortSignal) => get<SiteProfile[]>(`/jobs/${id}/profiles`, undefined, signal),
    metrics: (id: string, signal?: AbortSignal) => get<JobMetric[]>(`/jobs/${id}/metrics`, undefined, signal),
  },
  bots: {
    list: (query: BotsQuery, signal?: AbortSignal) => get<Listing<BotOut>>("/bots", query, signal),
    get: (id: string, signal?: AbortSignal) => get<BotOut>(`/bots/${id}`, undefined, signal),
    rename: (id: string, name: string) => request<BotOut>("PATCH", `/bots/${id}`, { body: { name } }),
    act: (id: string, action: Action) => post<BotOut>(`/bots/${id}/${action}`),
    metrics: (id: string, signal?: AbortSignal) => get<MetricOut[]>(`/bots/${id}/metrics`, undefined, signal),
    types: (signal?: AbortSignal) => get<BotTypeInfo[]>("/bot-types", undefined, signal),
  },
  records: {
    list: (query: RecordsQuery, signal?: AbortSignal) => get<RecordPage>("/records", query, signal),
    facets: (jobId: string, signal?: AbortSignal) => get<RecordFacets>("/records/facets", { job_id: jobId }, signal),
    get: (id: string, signal?: AbortSignal) => get<RecordDetail>(`/records/${id}`, undefined, signal),
    remove: (id: string) => request<void>("DELETE", `/records/${id}`),
  },
  exports: {
    formats: (signal?: AbortSignal) => get<ExportFormatInfo[]>("/export-formats", undefined, signal),
    list: (query: Params, signal?: AbortSignal) => get<Listing<ExportOut>>("/exports", query, signal),
    create: (body: ExportIn) => post<ExportOut>("/exports", body),
    remove: (id: string) => request<void>("DELETE", `/exports/${id}`),
    downloadUrl: (id: string) => `${API_BASE}/exports/${encodeURIComponent(id)}/download`,
  },
  system: {
    info: (signal?: AbortSignal) => get<SystemInfo>("/system", undefined, signal),
    testModel: () => post<LlmTest>("/system/llm-test"),
    audit: (query: Params, signal?: AbortSignal) => get<Listing<AuditOut>>("/audit-logs", query, signal),
  },
};

export function errorText(error: unknown): string {
  return error instanceof Error && error.message ? error.message : "Something went wrong. Try again.";
}
