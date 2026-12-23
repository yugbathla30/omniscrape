import { RECORD_STATUSES, type ExportOptions, type FieldFilter, type RecordStatus } from "@/lib/types";

export type ExportScope = "selection" | "view" | "all";

/** What narrows the results table. */
export interface ResultsView {
  search: string;
  filters: FieldFilter[];
  status: RecordStatus | "";
  recordType: string;
  botId: string;
  method: string;
}

interface Choice {
  scope: ExportScope;
  selection: readonly string[];
  view?: ResultsView;
  statuses: readonly RecordStatus[];
  recordType: string;
  botId: string;
  fields: readonly string[] | null;
  metadata: boolean;
}

export function exportOptions(choice: Choice): ExportOptions {
  const base: ExportOptions = {
    record_ids: [],
    record_types: [],
    bot_ids: [],
    statuses: [...RECORD_STATUSES], // the server's default is valid records only, which would drop some of a selection
    fields: [...(choice.fields ?? [])],
    search: "",
    filters: [],
    include_metadata: choice.metadata,
  };
  if (choice.scope === "selection") return { ...base, record_ids: [...choice.selection] };
  if (choice.scope === "view" && choice.view) {
    const { search, filters, status, recordType, botId } = choice.view;
    return {
      ...base,
      search,
      filters,
      statuses: status ? [status] : base.statuses,
      record_types: recordType ? [recordType] : [],
      bot_ids: botId ? [botId] : [],
    };
  }
  return {
    ...base,
    statuses: [...choice.statuses],
    record_types: choice.recordType ? [choice.recordType] : [],
    bot_ids: choice.botId ? [choice.botId] : [],
  };
}
