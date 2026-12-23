import { useRef } from "react";
import { toast } from "sonner";
import { startDownload } from "@/lib/download";
import { plural } from "@/lib/format";
import { useLiveEvents } from "@/lib/live/LiveProvider";

/** Says when an export is ready, on whichever screen you are. */
export function ExportNotices() {
  const told = useRef(new Set<string>());
  useLiveEvents((event) => {
    if (event.type !== "export.updated" || told.current.has(event.data.id)) return;
    const { id, status, format, record_count: count, file_name: file, error } = event.data;
    if (status === "completed") {
      told.current.add(id);
      if (format === "postgres_table") toast.success("Export ready", { description: `${plural(count, "record")} in the table ${file ?? ""} of the export database`, duration: 12_000 });
      else toast.success("Export ready", { description: `${file ?? "The file"}, ${plural(count, "record")}`, duration: 12_000, action: { label: "Download", onClick: () => startDownload(id) } });
    } else if (status === "failed") {
      told.current.add(id);
      toast.error("Export failed", { description: error ?? undefined, duration: 12_000 });
    }
  });
  return null;
}
