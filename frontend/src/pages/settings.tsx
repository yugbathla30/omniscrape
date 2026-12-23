import { useMutation, useQuery } from "@tanstack/react-query";
import { CircleAlertIcon, CircleCheckIcon, CircleDashedIcon } from "lucide-react";
import type { ReactNode } from "react";
import { NavLink, useParams } from "react-router";
import { ErrorNote, LoadingRows, PageHeader, SectionTitle } from "@/components/bits";
import { Status } from "@/components/status-label";
import { Button } from "@/components/ui/button";
import { AuditSettings } from "@/features/settings/audit";
import { CredentialSettings } from "@/features/settings/credentials";
import { ProjectSettings } from "@/features/settings/projects";
import { WorkerTable } from "@/features/settings/worker-table";
import { api } from "@/lib/api";
import { formatCount, humanize } from "@/lib/format";
import { keys } from "@/lib/keys";
import { useUser } from "@/lib/session";
import type { SystemInfo } from "@/lib/types";
import { cn } from "@/lib/utils";

const SECTIONS = [
  { id: "projects", label: "Projects" },
  { id: "credentials", label: "Credentials" },
  { id: "model", label: "Language model" },
  { id: "workers", label: "Workers and queues" },
  { id: "limits", label: "Limits" },
  { id: "audit", label: "Audit log" },
] as const;

export default function SettingsPage() {
  const { section } = useParams();
  const current = SECTIONS.find((item) => item.id === section)?.id ?? "projects";
  return (
    <>
      <PageHeader title="Settings" />
      <div className="grid items-start gap-x-12 gap-y-6 lg:grid-cols-[11rem_minmax(0,1fr)]">
        <nav aria-label="Settings" className="flex thin-scroll gap-1 overflow-x-auto border-b border-line pb-2 lg:sticky lg:top-6 lg:flex-col lg:border-b-0 lg:pb-0">
          {SECTIONS.map((item) => (
            <NavLink key={item.id} to={`/settings/${item.id}`} replace aria-current={current === item.id ? "page" : undefined} className={cn("rounded-md px-2.5 py-1.5 whitespace-nowrap", current === item.id ? "bg-lift font-semibold" : "text-fg-2 hover:bg-panel hover:text-fg")}>
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="min-w-0">
          {current === "projects" ? <ProjectSettings /> : null}
          {current === "credentials" ? <CredentialSettings /> : null}
          {current === "audit" ? <AuditSettings /> : null}
          {current === "model" || current === "workers" || current === "limits" ? <System section={current} /> : null}
        </div>
      </div>
    </>
  );
}

function System({ section }: { section: "model" | "workers" | "limits" }) {
  const system = useQuery({ queryKey: keys.system, queryFn: ({ signal }) => api.system.info(signal), refetchInterval: section === "workers" ? 5000 : false });
  if (system.isPending) return <LoadingRows />;
  if (system.isError) return <ErrorNote error={system.error} onRetry={() => void system.refetch()} />;
  if (section === "model") return <Model llm={system.data.llm} />;
  if (section === "workers") return <Workers system={system.data} />;
  return <Limits system={system.data} />;
}

function Pairs({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="max-w-2xl divide-y divide-line border-y border-line">
      {rows.map(([label, value]) => (
        <div key={label} className="grid gap-x-6 py-2 sm:grid-cols-[16rem_1fr]">
          <dt className="text-fg-2">{label}</dt>
          <dd className="min-w-0 break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Model({ llm }: { llm: SystemInfo["llm"] }) {
  const user = useUser();
  const test = useMutation({ mutationFn: api.system.testModel });
  return (
    <section className="space-y-4">
      <SectionTitle className="pb-0">Language model</SectionTitle>
      <p className="max-w-[70ch] text-fg-2">
        {llm.enabled
          ? "Turns your sentence into a plan, and reads pages the built-in rules can't. It is set on the server, so a change needs a restart."
          : "None is set up. Built-in rules plan every crawl and extract the records. To add a model, set OMNI_LLM_PROVIDER and OMNI_LLM_MODEL on the server and restart it."}
      </p>
      <Pairs
        rows={[
          ["Status", llm.enabled ? <Status key="on" icon={CircleCheckIcon} tone="ok" label="Set up" /> : <Status key="off" icon={CircleDashedIcon} tone="quiet" label="Off" />],
          ...(llm.enabled
            ? ([
                ["Provider", llm.provider ?? "–"],
                ["Model", llm.model ?? "–"],
                ["Server", llm.base_url_host ?? "The provider's own"],
              ] as [string, ReactNode][])
            : []),
        ]}
      />
      {llm.enabled ? (
        user?.role === "admin" ? (
          <div className="flex flex-wrap items-center gap-4">
            <Button variant="secondary" disabled={test.isPending} onClick={() => test.mutate()}>
              {test.isPending ? "Testing" : "Test the model"}
            </Button>
            <div role="status">
              {test.data?.ok ? <Status icon={CircleCheckIcon} tone="ok" label={`Answered in ${formatCount(test.data.latency_ms)} ms`} /> : null}
              {test.data && !test.data.ok ? <Status icon={CircleAlertIcon} tone="bad" label={test.data.error ?? "No usable answer"} className="whitespace-normal" /> : null}
              {test.isError ? <ErrorNote error={test.error} /> : null}
            </div>
          </div>
        ) : (
          <p className="text-fg-2">An administrator can test it here.</p>
        )
      ) : null}
    </section>
  );
}

const QUEUE_NAMES: Record<string, string> = {
  prepare: "Jobs to prepare",
  bots_high: "Bots, before other jobs",
  bots_normal: "Bots, normal",
  bots_low: "Bots, after other jobs",
  exports: "Exports",
};

function Workers({ system }: { system: SystemInfo }) {
  return (
    <div className="space-y-8">
      <section>
        <SectionTitle>Workers</SectionTitle>
        <WorkerTable workers={system.workers} />
      </section>
      <section>
        <SectionTitle>Queues</SectionTitle>
        <p className="max-w-[70ch] pb-3 text-fg-2">Work waiting for a free slot. Numbers that keep growing mean more workers would help.</p>
        <Pairs rows={Object.entries(system.queues).map(([name, length]) => [QUEUE_NAMES[name] ?? humanize(name), <span key={name} className="tabular-nums">{formatCount(length)}</span>])} />
      </section>
    </div>
  );
}

function Limits({ system }: { system: SystemInfo }) {
  const { limits } = system;
  return (
    <section>
      <SectionTitle>Limits</SectionTitle>
      <p className="max-w-[70ch] pb-3 text-fg-2">Ceilings set on the server. A crawl can be gentler than these, never harsher.</p>
      <Pairs
        rows={[
          ["Pages in one job", formatCount(limits.max_pages_per_job)],
          ["Link depth", formatCount(limits.max_depth)],
          ["Seconds between requests, at least", String(limits.min_crawl_delay_seconds)],
          ["Requests at once to one site", formatCount(limits.max_domain_concurrency)],
          ["How bots introduce themselves", system.user_agent],
          ["URL processing", system.native_core ? "Rust module loaded" : "Python only, slower on large crawls"],
          ["Version", `${system.version}, ${system.environment}`],
        ]}
      />
    </section>
  );
}
