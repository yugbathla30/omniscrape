import { describe, expect, it } from "vitest";
import { applyPlan, buildJob, edit, emptyForm, errorSection, jobToForm, newField, presetToForm, toFieldName } from "@/lib/job-form";
import type { JobOut } from "@/lib/types";

const form = (patch = {}) => ({ ...emptyForm(), urls: "example.com/jobs", ...patch });

describe("buildJob", () => {
  it("turns the simplest form into a request", () => {
    const { payload, errors } = buildJob(form({ instruction: " Find jobs " }));
    expect(errors).toEqual({});
    expect(payload).toMatchObject({ instruction: "Find jobs", name: expect.stringMatching(/^example\.com, \S+ \S+ \d\d:\d\d$/), project_id: null, config: { start_urls: ["https://example.com/jobs"], bot_types: [], extraction_schema: null, credential_id: null, identity: "" } });
  });

  it.each([
    [{ urls: "" }, "urls", "start"],
    [{ urls: "javascript:alert(1)" }, "urls", "start"],
    [{ maxPages: "0" }, "maxPages", "limits"],
    [{ maxDepth: "1.5" }, "maxDepth", "limits"],
    [{ delay: "soon" }, "delay", "limits"],
    [{ identity: "Acme" }, "identity", "access"],
  ])("refuses %o", (patch, field, section) => {
    const { payload, errors } = buildJob(form(patch));
    expect(payload).toBeNull();
    expect(errors[field]).toBeTruthy();
    expect(errorSection(errors)).toBe(section);
  });

  it("keeps the server's limits", () => {
    const limits = { max_pages_per_job: 50, max_depth: 2, min_crawl_delay_seconds: 1, max_domain_concurrency: 2 };
    const { errors } = buildJob(form(), limits);
    expect(Object.keys(errors).sort()).toEqual(["concurrency", "delay", "maxDepth", "maxPages"]);
  });

  it("cleans field names and refuses repeated ones", () => {
    expect(toFieldName("  Job Title! ")).toBe("job_title");
    const twice = form({ schema: { entity: "Job Opening", description: "", itemSelector: "", fields: [newField({ name: "Job title" }), newField({ name: "job_title" })] } });
    expect(errorSection(buildJob(twice).errors)).toBe("fields");
  });
});

describe("filling the form", () => {
  it("round-trips the settings of a job", () => {
    const { payload } = buildJob(form({ include: "*/jobs/*\n", incremental: true, identity: "Acme data@acme.com", schema: { entity: "job", description: "", itemSelector: "li", fields: [newField({ name: "title", required: true })] } }));
    const again = buildJob(jobToForm({ ...payload!, project_id: "p" } as unknown as JobOut)).payload!;
    expect(again.config).toEqual(payload!.config);
  });

  it("applies a catalog preset over the defaults", () => {
    const { payload } = buildJob(presetToForm("SEC", { start_urls: ["https://www.sec.gov/files/company_tickers.json"], bot_types: ["api", "validation"], max_depth: 0, max_pages: 20 }, "Acme data@acme.com"));
    expect(payload).toMatchObject({ name: "SEC", config: { max_depth: 0, max_pages: 20, bot_types: ["api", "validation"], identity: "Acme data@acme.com", page_timeout_seconds: 30 } });
  });

  it("copies a plan without losing the person's own settings", () => {
    const next = applyPlan(form({ maxPages: "7" }), { summary: "", planner: "rules", extraction_schema: { entity: "job", description: "", item_selector: null, fields: [{ name: "title", type: "text", description: "", required: true, identity: true, selector: null, attribute: null }] }, bot_types: ["discovery"], data_types: ["custom"], url_hints: [], steps: [], warnings: [] });
    expect(next).toMatchObject({ maxPages: "7", botTypes: ["discovery"] });
    expect(next.schema.fields.map((field) => field.name)).toEqual(["title"]);
  });
});

describe("settings named in the sentence", () => {
  const sentence = "Get job titles. Crawl up to 500 pages and export as CSV.";

  it("stay out of the request until somebody chooses them", () => {
    const written = edit(emptyForm(), { urls: "example.com", instruction: sentence });
    const { payload } = buildJob(written);
    expect(payload?.config).not.toHaveProperty("max_pages");
    expect(payload?.config).not.toHaveProperty("output_format");
    const limited = buildJob(edit(written, { maxPages: "20" })).payload;
    expect(limited?.config.max_pages).toBe(20);
    expect(limited?.config).not.toHaveProperty("max_depth");
  });

  it("are always sent when there is no sentence", () => {
    expect(buildJob(edit(emptyForm(), { urls: "example.com" })).payload?.config).toMatchObject({ max_pages: 100, max_depth: 3, output_format: "json", export_on_finish: false });
  });

  it("come into the form with the plan, but never replace a choice", () => {
    const plan = { summary: "", planner: "rules", extraction_schema: null, bot_types: [], data_types: [], url_hints: [], max_pages: 500, max_depth: null, output_format: "csv" as const, steps: [], warnings: [] };
    expect(applyPlan(edit(emptyForm(), { instruction: sentence }), plan)).toMatchObject({ maxPages: "500", outputFormat: "csv", exportOnFinish: true });
    expect(applyPlan(edit(emptyForm(), { maxPages: "20" }), plan).maxPages).toBe("20");
  });
});
