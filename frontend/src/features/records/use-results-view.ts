import { useMemo } from "react";
import { useSearchParams } from "react-router";
import type { ResultsView } from "@/lib/export-options";
import { readFilters } from "@/lib/filters";
import { RECORD_STATUSES, type RecordStatus } from "@/lib/types";

export interface TableView extends ResultsView {
  sort: string;
  order: "asc" | "desc";
  offset: number;
  limit: number;
  recordId: string | null;
}

export const PAGE_SIZES = [25, 50, 100, 200];

/**
 * The whole state of the results table lives in the address, so it survives a reload and can be shared. `usual` is the status shown
 * until somebody picks another one.
 */
export function useResultsView(usual: RecordStatus | ""): [TableView, (patch: Partial<TableView>) => void] {
  const [params, setParams] = useSearchParams();
  const text = params.toString();

  const view = useMemo<TableView>(() => {
    const search = new URLSearchParams(text);
    const status = search.get("status");
    const limit = Number(search.get("limit"));
    return {
      search: search.get("q") ?? "",
      filters: readFilters(search.get("filters")),
      status: status === "all" ? "" : RECORD_STATUSES.includes(status as RecordStatus) ? (status as RecordStatus) : usual,
      recordType: search.get("type") ?? "",
      botId: search.get("bot") ?? "",
      method: search.get("method") ?? "",
      sort: search.get("sort") ?? "",
      order: search.get("order") === "desc" ? "desc" : "asc",
      offset: Math.max(0, Number(search.get("offset")) || 0),
      limit: PAGE_SIZES.includes(limit) ? limit : 50,
      recordId: search.get("record"),
    };
  }, [text, usual]);

  const change = (patch: Partial<TableView>) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        const put = (key: string, value: string | null | undefined) => (value ? next.set(key, value) : next.delete(key));
        // Anything that changes which rows match starts again at the first page.
        if (!("offset" in patch) && !("recordId" in patch && Object.keys(patch).length === 1)) next.delete("offset");
        if ("search" in patch) put("q", patch.search);
        if ("filters" in patch) put("filters", patch.filters?.length ? JSON.stringify(patch.filters) : null);
        if ("status" in patch) put("status", patch.status === usual ? null : patch.status || "all");
        if ("recordType" in patch) put("type", patch.recordType);
        if ("botId" in patch) put("bot", patch.botId);
        if ("method" in patch) put("method", patch.method);
        if ("sort" in patch) put("sort", patch.sort);
        if ("order" in patch) put("order", patch.order === "desc" ? "desc" : null);
        if ("offset" in patch) put("offset", patch.offset ? String(patch.offset) : null);
        if ("limit" in patch) put("limit", patch.limit === 50 ? null : String(patch.limit));
        if ("recordId" in patch) put("record", patch.recordId);
        return next;
      },
      { replace: true },
    );
  return [view, change];
}
