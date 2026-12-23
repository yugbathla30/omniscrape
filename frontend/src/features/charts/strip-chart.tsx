import { TableIcon } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatCompact, formatCount } from "@/lib/format";
import { cn } from "@/lib/utils";

export interface Strip<Row> {
  key: keyof Row & string;
  label: string;
  color: string; // a CSS variable
  format?: (value: number) => string;
  /** Shown next to the name, for a figure that sums the strip up. */
  total?: ReactNode;
}

interface Props<Row> {
  rows: Row[];
  strips: Strip<Row>[];
  xKey: keyof Row & string;
  formatX: (value: string) => string;
  formatXLong?: (value: string) => string;
  kind?: "bar" | "line";
  height?: number;
  title: ReactNode;
  aside?: ReactNode;
  className?: string;
}

/**
 * Measures with different scales, one strip each over a shared time axis, like a chart recorder.
 * Pointing at one strip marks the same moment on all of them and lists every value.
 */
export function StripChart<Row extends object>({ rows, strips, xKey, formatX, formatXLong = formatX, kind = "bar", height = 76, title, aside, className }: Props<Row>) {
  const syncId = useId();
  const [asTable, setAsTable] = useState(false);
  const [active, setActive] = useState<string | null>(null);
  const Chart = kind === "bar" ? BarChart : LineChart;

  return (
    <section className={className}>
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 pb-1">
        <h2 className="text-xl">{title}</h2>
        <div className="flex items-center gap-3 text-sm text-fg-2">
          {aside}
          <Button variant="ghost" size="xs" aria-pressed={asTable} onClick={() => setAsTable((on) => !on)}>
            <TableIcon className="size-3.5!" /> {asTable ? "Show as chart" : "Show as table"}
          </Button>
        </div>
      </div>
      {asTable ? (
        <Table containerClassName="max-h-80 overflow-y-auto">
          <TableHeader className="sticky top-0 bg-ground">
            <TableRow>
              <TableHead>Time</TableHead>
              {strips.map((strip) => (
                <TableHead key={strip.key} className="text-right">
                  {strip.label}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.toReversed().map((row) => (
              <TableRow key={String(row[xKey])}>
                <TableCell>{formatXLong(String(row[xKey]))}</TableCell>
                {strips.map((strip) => (
                  <TableCell key={strip.key} className="text-right">
                    {(strip.format ?? formatCount)(Number(row[strip.key]))}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : (
        <div className="space-y-1">
          {strips.map((strip, index) => {
            const last = index === strips.length - 1;
            return (
              <div key={strip.key} onPointerEnter={() => setActive(strip.key)} onPointerLeave={() => setActive(null)} onFocus={() => setActive(strip.key)} onBlur={() => setActive(null)}>
                <p className="flex items-baseline gap-2 text-sm">
                  <i className="size-3 self-center rounded-[3px]" style={{ background: strip.color }} aria-hidden />
                  <span>{strip.label}</span>
                  {strip.total ? <span className="text-fg-2">{strip.total}</span> : null}
                </p>
                <div style={{ height: height + (last ? 22 : 0) }} className="[&_.recharts-surface]:outline-offset-0">
                  <ResponsiveContainer width="100%" height="100%">
                    <Chart data={rows as object[]} syncId={syncId} margin={{ top: 6, right: 0, bottom: 0, left: 0 }} barCategoryGap={1}>
                      <CartesianGrid vertical={false} stroke="var(--line)" />
                      <XAxis
                        dataKey={xKey as string}
                        hide={!last}
                        height={22}
                        tickFormatter={formatX}
                        tick={{ fill: "var(--fg-2)", fontSize: 13 }}
                        tickLine={false}
                        axisLine={{ stroke: "var(--edge)" }}
                        minTickGap={40}
                      />
                      <YAxis
                        width={44}
                        tickCount={3}
                        allowDecimals={false}
                        tickFormatter={formatCompact}
                        tick={{ fill: "var(--fg-2)", fontSize: 13 }}
                        tickLine={false}
                        axisLine={false}
                      />
                      <Tooltip
                        isAnimationActive={false}
                        cursor={kind === "bar" ? { fill: "var(--lift)" } : { stroke: "var(--edge)", strokeWidth: 1 }}
                        allowEscapeViewBox={{ x: false, y: true }}
                        wrapperStyle={{ zIndex: 20 }}
                        content={({ active: shown, payload }) => {
                          const row = payload?.[0]?.payload as Row | undefined;
                          if (!shown || active !== strip.key || !row) return null;
                          return (
                            <div className="rounded-lg border border-edge/60 bg-popover px-3 py-2 text-sm shadow-lg shadow-black/30">
                              <p className="pb-1 text-fg-2">{formatXLong(String(row[xKey]))}</p>
                              {strips.map((item) => (
                                <p key={item.key} className="flex items-center gap-2 tabular-nums">
                                  <i className="h-0.5 w-3" style={{ background: item.color }} aria-hidden />
                                  <strong className="font-semibold">{(item.format ?? formatCount)(Number(row[item.key]))}</strong>
                                  <span className="text-fg-2">{item.label.toLowerCase()}</span>
                                </p>
                              ))}
                            </div>
                          );
                        }}
                      />
                      {kind === "bar" ? (
                        <Bar dataKey={strip.key as string} fill={strip.color} maxBarSize={24} radius={[2, 2, 0, 0]} isAnimationActive={false} />
                      ) : (
                        <Line dataKey={strip.key as string} stroke={strip.color} strokeWidth={2} dot={false} activeDot={{ r: 4, stroke: "var(--ground)", strokeWidth: 2 }} isAnimationActive={false} type="linear" />
                      )}
                    </Chart>
                  </ResponsiveContainer>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

/** Ranked amounts, one hue. The name and the number do the reading, the bar does the comparing. */
export function RankedBars({ items, color = "var(--records)", className }: { items: { label: string; value: number; detail?: ReactNode }[]; color?: string; className?: string }) {
  const most = Math.max(1, ...items.map((item) => item.value));
  return (
    <ul className={cn("space-y-2.5", className)}>
      {items.map((item) => (
        <li key={item.label} className="space-y-1">
          <div className="flex items-baseline justify-between gap-3">
            <span className="min-w-0 truncate" title={item.label}>
              {item.label}
            </span>
            <span className="dense font-medium">{formatCount(item.value)}</span>
          </div>
          <div className="h-2.5" aria-hidden>
            <div className="h-full min-w-1 rounded-r-[4px]" style={{ width: `${(item.value / most) * 100}%`, background: color }} />
          </div>
          {item.detail ? <p className="text-sm text-fg-2">{item.detail}</p> : null}
        </li>
      ))}
    </ul>
  );
}
