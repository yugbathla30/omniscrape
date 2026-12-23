import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { EmptyState, ErrorNote, LoadingRows, Pager, SectionTitle } from "@/components/bits";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useDebounced } from "@/hooks/use-debounced";
import { api } from "@/lib/api";
import { formatDateTime, formatValue, humanize } from "@/lib/format";
import { keys } from "@/lib/keys";
import { useUser } from "@/lib/session";
import { cn } from "@/lib/utils";

const LIMIT = 50;

export function AuditSettings() {
  const user = useUser();
  const [action, setAction] = useState("");
  const settled = useDebounced(action.trim());
  const [position, setPosition] = useState({ of: "", offset: 0 });
  const offset = position.of === settled ? position.offset : 0;
  const query = { action: settled, limit: LIMIT, offset };
  const logs = useQuery({ queryKey: keys.audit(query), queryFn: ({ signal }) => api.system.audit(query, signal), placeholderData: keepPreviousData });
  return (
    <section>
      <SectionTitle>Audit log</SectionTitle>
      <p className="max-w-[70ch] pb-3 text-fg-2">{user?.role === "admin" ? "Who did what on this server, newest first." : "What you did on this server, newest first."}</p>
      <Input type="search" className="mb-3 max-w-xs" value={action} onChange={(event) => setAction(event.target.value)} placeholder="Action, such as job.create" aria-label="Filter by action" />
      {logs.isPending ? (
        <LoadingRows />
      ) : logs.isError ? (
        <ErrorNote error={logs.error} onRetry={() => void logs.refetch()} />
      ) : logs.data.items.length ? (
        <div className={cn(logs.isPlaceholderData && "opacity-60")}>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>When</TableHead>
                <TableHead>Action</TableHead>
                <TableHead>On</TableHead>
                <TableHead>Details</TableHead>
                <TableHead>Who</TableHead>
                <TableHead>From</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {logs.data.items.map((item) => (
                <TableRow key={item.id}>
                  <TableCell className="whitespace-nowrap">{formatDateTime(item.created_at)}</TableCell>
                  <TableCell className="whitespace-nowrap">{item.action}</TableCell>
                  <TableCell className="whitespace-nowrap" title={item.entity_id}>
                    {humanize(item.entity_type)} <span className="text-fg-2">{item.entity_id.slice(0, 8)}</span>
                  </TableCell>
                  <TableCell className="max-w-md text-sm break-words text-fg-2">
                    {Object.entries(item.detail ?? {})
                      .map(([key, value]) => `${humanize(key)}: ${formatValue(value)}`)
                      .join(", ") || "–"}
                  </TableCell>
                  <TableCell className="whitespace-nowrap">{item.user_id === null ? "System" : item.user_id === user?.id ? "You" : item.user_id.slice(0, 8)}</TableCell>
                  <TableCell className="whitespace-nowrap">{item.ip_address ?? "–"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <Pager total={logs.data.total} limit={LIMIT} offset={offset} onChange={(next) => setPosition({ of: settled, offset: next })} noun="entries" />
        </div>
      ) : (
        <EmptyState title={settled ? "No entries for this action" : "Nothing recorded yet"} className="py-4" />
      )}
    </section>
  );
}
