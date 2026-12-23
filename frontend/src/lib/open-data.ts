import type { JobForm } from "@/lib/job-form";
import type { SourceOut, SourcePreset } from "@/lib/types";
import { parseUrls } from "@/lib/url";

/** An address whose site also publishes its data for programs, as a feed, a file or an API. */
export interface OpenData {
  url: string;
  source: SourceOut;
  preset: SourcePreset;
}

const bare = (host: string) => host.toLowerCase().replace(/^www\./, "");
const trim = (path: string) => path.replace(/\/+$/, "");

/**
 * Finds the front pages among the addresses. Somebody who names a site as a whole wants what it has, and the feed or API gives that
 * better than its pages. A page further inside was chosen for a reason, so nothing is offered there.
 */
export function openDataFor(urls: string[], sources: SourceOut[]): OpenData[] {
  return urls.flatMap((address) => {
    const url = new URL(address);
    const source = sources.find((item) => {
      const home = new URL(item.homepage);
      return bare(home.host) === bare(url.host) && !url.search && [trim(home.pathname), ""].includes(trim(url.pathname));
    });
    const [preset] = source?.presets ?? [];
    return source && preset ? [{ url: address, source, preset }] : [];
  });
}

/** Puts the data addresses in place of the pages. When nothing but data is left, the settings follow what the sources ask for. */
export function withOpenData(form: JobForm, found: OpenData[]): JobForm {
  const usable = found.filter((item) => !item.preset.needs.length);
  const { urls } = parseUrls(form.urls);
  const swapped = urls.flatMap((url) => usable.find((item) => item.url === url)?.preset.config.start_urls ?? [url]);
  const next = { ...form, urls: [...new Set(swapped)].join("\n") };
  if (usable.length < urls.length) return next;
  const configs = usable.map((item) => item.preset.config);
  return {
    ...next,
    botTypes: [...new Set(configs.flatMap((config) => config.bot_types ?? []))],
    dataTypes: [...new Set(configs.flatMap((config) => config.data_types ?? []))],
    // Every site gets an equal part of the pages, so the one that needs most decides.
    maxPages: form.chosen.includes("maxPages") ? form.maxPages : String(Math.max(...configs.map((config) => config.max_pages ?? 20)) * usable.length),
    maxDepth: "0",
    delay: String(Math.max(...configs.map((config) => config.crawl_delay_seconds ?? 1))),
    concurrency: String(Math.min(...configs.map((config) => config.max_concurrency ?? 4))),
    render: "never",
    useSitemap: false,
    chosen: [...new Set([...form.chosen, "maxPages" as const, "maxDepth" as const])],
  };
}
