import type { JobMetric, MetricOut } from "@/lib/types";

export interface MetricStep {
  at: string;
  pages: number; // a minute
  records: number; // a minute
  errors: number; // since the previous sample
  memory: number;
  cpu: number;
}

type Sample = Pick<MetricOut & JobMetric, "sampled_at" | "pages" | "records" | "errors" | "memory_mb" | "cpu_percent">;

/** Samples hold running totals. A chart wants the pace between them. */
export function samplesToSteps(samples: readonly Sample[]): MetricStep[] {
  const steps: MetricStep[] = [];
  for (let index = 1; index < samples.length; index += 1) {
    const before = samples[index - 1] as Sample;
    const after = samples[index] as Sample;
    const minutes = (Date.parse(after.sampled_at) - Date.parse(before.sampled_at)) / 60_000;
    if (!(minutes > 0)) continue;
    const pace = (from: number, to: number) => Math.round((Math.max(0, to - from) / minutes) * 10) / 10;
    steps.push({
      at: after.sampled_at,
      pages: pace(before.pages, after.pages),
      records: pace(before.records, after.records),
      errors: Math.max(0, after.errors - before.errors),
      memory: after.memory_mb,
      cpu: after.cpu_percent,
    });
  }
  return steps;
}
