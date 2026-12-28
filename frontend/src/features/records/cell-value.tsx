import { ExtLink } from "@/components/bits";
import { formatNumber, formatValue } from "@/lib/format";
import { safeHttpUrl } from "@/lib/url";

/** One scraped value on one line. Always text, or a link to a plain http(s) address. */
export function CellValue({ value }: { value: unknown }) {
  const text = formatValue(value);
  if (!text) return <span className="text-fg-3">–</span>;
  if (typeof value === "string" && safeHttpUrl(value)) return <ExtLink url={value} className="break-normal" />;
  return <>{text.length > 300 ? `${text.slice(0, 300)}…` : text}</>;
}

/** The same value with room to breathe, for the record drawer. */
export function FullValue({ value }: { value: unknown }) {
  if (value == null || value === "") return <span className="text-fg-3">Empty</span>;
  if (typeof value === "string") return safeHttpUrl(value) ? <ExtLink url={value} full /> : <span className="break-words whitespace-pre-wrap">{value}</span>;
  if (Array.isArray(value) && value.every((item) => item === null || typeof item !== "object")) {
    if (!value.length) return <span className="text-fg-3">Empty list</span>;
    return (
      <ul className="space-y-0.5">
        {value.map((item, index) => (
          <li key={index} className="break-words">
            <FullValue value={item} />
          </li>
        ))}
      </ul>
    );
  }
  if (typeof value === "object") return <pre className="max-h-64 thin-scroll overflow-auto rounded-sm bg-well p-2 font-mono text-xs whitespace-pre-wrap break-all">{JSON.stringify(value, null, 2)}</pre>;
  return <>{typeof value === "number" ? formatNumber(value) : formatValue(value)}</>;
}
