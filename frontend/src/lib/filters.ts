import { FILTER_OPS, type FieldFilter, type FilterOp } from "@/lib/types";

export const needsValue = (op: FilterOp) => op !== "empty" && op !== "not_empty";

/** Reads filters back from the address bar, where anyone can type anything. */
export function readFilters(text: string | null): FieldFilter[] {
  if (!text) return [];
  try {
    const parsed: unknown = JSON.parse(text);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((item): item is FieldFilter => item !== null && typeof item === "object" && typeof item.field === "string" && FILTER_OPS.includes(item.op))
      .map(({ field, op, value }) => ({ field, op, value: typeof value === "string" ? value : "" }))
      .slice(0, 20);
  } catch {
    return [];
  }
}
