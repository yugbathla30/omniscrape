import type { ColumnInfo } from "@/lib/types";

/** What the person switched on or off, per job. Everything else follows the default. */
export type ColumnChoices = Record<string, boolean>;

const DEFAULT_DATA_COLUMNS = 7;

/** Data columns that show until someone chooses: the first seven that at least a twentieth of the records fill in. */
export function defaultColumns(columns: readonly ColumnInfo[]): Set<string> {
  const filled = columns.filter((column) => column.coverage >= 0.05);
  return new Set((filled.length ? filled : columns).slice(0, DEFAULT_DATA_COLUMNS).map((column) => column.key));
}

const storageKey = (jobId: string) => `omniscrape.columns.${jobId}`;

export function loadChoices(jobId: string, storage: Pick<Storage, "getItem"> = localStorage): ColumnChoices {
  try {
    const parsed: unknown = JSON.parse(storage.getItem(storageKey(jobId)) ?? "{}");
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    return Object.fromEntries(Object.entries(parsed).filter((entry): entry is [string, boolean] => typeof entry[1] === "boolean"));
  } catch {
    return {};
  }
}

export function saveChoices(jobId: string, choices: ColumnChoices, storage: Pick<Storage, "setItem" | "removeItem"> = localStorage) {
  try {
    if (Object.keys(choices).length) storage.setItem(storageKey(jobId), JSON.stringify(choices));
    else storage.removeItem(storageKey(jobId));
  } catch {
    // storage is full or switched off: the choice lasts until the page closes
  }
}
