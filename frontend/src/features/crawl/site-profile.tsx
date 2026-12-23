import { CheckIcon } from "lucide-react";
import type { ReactNode } from "react";
import { ErrorNote, ExtLink, WarningNote } from "@/components/bits";
import { BotIcon } from "@/features/bots/bot-icon";
import { formatPercent, humanize, plural } from "@/lib/format";
import { BOT_LABELS, DATA_LABELS, errorLabel, FIELD_TYPE_LABELS, methodLabel, TRAIT_LABELS } from "@/lib/labels";
import { SITE_TRAITS, type ExtractionPlan, type SiteProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

/** What the compatibility engine found, with its evidence. */
export function SiteProfileView({ profile }: { profile: SiteProfile }) {
  const found = SITE_TRAITS.filter((trait) => profile.traits[trait]?.detected).sort((a, b) => (profile.traits[b]?.confidence ?? 0) - (profile.traits[a]?.confidence ?? 0));
  const absent = SITE_TRAITS.filter((trait) => profile.traits[trait] && !profile.traits[trait]?.detected);
  const { robots } = profile;

  return (
    <div className="space-y-5">
      <div>
        <p className="text-lg font-semibold break-words">{profile.title ?? profile.domain}</p>
        <p className="text-sm text-fg-2">
          <ExtLink url={profile.final_url || profile.url} />
          {profile.status_code ? `, answered with ${profile.status_code}` : null}
        </p>
        {profile.description ? <p className="max-w-[70ch] pt-1 text-sm break-words text-fg-2">{profile.description}</p> : null}
      </div>

      {profile.failure ? (
        <div className="space-y-1.5">
          <ErrorNote error={`${errorLabel(profile.failure.error_class)}. ${profile.failure.reason}`} />
          <p className="pl-3.5">{profile.failure.suggestion}</p>
        </div>
      ) : null}
      {profile.warnings.map((warning) => (
        <WarningNote key={warning}>{warning}</WarningNote>
      ))}

      {found.length ? (
        <Part title="What kind of site it is">
          <ul className="space-y-2.5">
            {found.map((trait) => {
              const signal = profile.traits[trait];
              return (
                <li key={trait} className="flex gap-2.5">
                  <CheckIcon className="mt-0.5 size-4 shrink-0 text-fg-2" aria-hidden />
                  <div className="min-w-0">
                    <p>
                      <span className="font-medium">{TRAIT_LABELS[trait]}</span> <span className="text-sm text-fg-2">{formatPercent(signal?.confidence)} sure</span>
                    </p>
                    {signal?.evidence.length ? <p className="text-sm break-words text-fg-2">{signal.evidence.join(". ")}</p> : null}
                  </div>
                </li>
              );
            })}
          </ul>
          {absent.length ? <p className="pt-2 text-sm text-fg-2">Not found: {absent.map((trait) => TRAIT_LABELS[trait]).join(", ")}</p> : null}
        </Part>
      ) : null}

      {profile.strategy.length ? (
        <Part title="How it will be read, in this order">
          <ol className="list-decimal space-y-1 pl-5 marker:text-fg-3">
            {profile.strategy.map((step) => (
              <li key={step} className="pl-1">
                {methodLabel(step)}
              </li>
            ))}
          </ol>
        </Part>
      ) : null}

      <Part title="Ground rules and signposts">
        <ul className="space-y-1">
          <li>
            {robots.found
              ? `robots.txt ${robots.start_url_allowed === false ? "does not allow this address" : "allows this address"}${robots.crawl_delay ? ` and asks for ${robots.crawl_delay} s between requests` : ""}`
              : "No robots.txt found"}
          </li>
          <li>{profile.sitemap_urls.length ? plural(profile.sitemap_urls.length, "sitemap") : "No sitemap found"}</li>
          {profile.technologies.length ? <li className="break-words">Built with {profile.technologies.join(", ")}</li> : null}
        </ul>
        <LinkList title={plural(profile.api_endpoints.length, "public endpoint")} urls={profile.api_endpoints} />
        <LinkList title={plural(profile.document_links.length, "document")} urls={profile.document_links} />
        <LinkList title={`${plural(profile.sitemap_urls.length, "sitemap")}, listed`} urls={profile.sitemap_urls} />
      </Part>
    </div>
  );
}

function LinkList({ title, urls }: { title: string; urls: string[] }) {
  if (!urls.length) return null;
  return (
    <details className="pt-1.5">
      <summary className="w-fit text-fg-2 hover:text-fg">{title}</summary>
      <ul className="space-y-0.5 pt-1 pl-4 text-sm">
        {urls.slice(0, 50).map((url) => (
          <li key={url}>
            <ExtLink url={url} />
          </li>
        ))}
        {urls.length > 50 ? <li className="text-fg-2">and {urls.length - 50} more</li> : null}
      </ul>
    </details>
  );
}

export function Part({ title, children, className }: { title: string; children: ReactNode; className?: string }) {
  return (
    <section className={className}>
      <h3 className="pb-1.5 text-base">{title}</h3>
      {children}
    </section>
  );
}

/** What the planner decided, for people to check. */
export function PlanView({ plan, className }: { plan: ExtractionPlan; className?: string }) {
  const schema = plan.extraction_schema;
  return (
    <div className={cn("space-y-5", className)}>
      {plan.summary ? <p className="max-w-[70ch] break-words">{plan.summary}</p> : null}
      {plan.warnings.map((warning) => (
        <WarningNote key={warning}>{warning}</WarningNote>
      ))}
      {plan.steps.length ? (
        <ol className="list-decimal space-y-1 pl-5 marker:text-fg-3">
          {plan.steps.map((step) => (
            <li key={step} className="pl-1 break-words">
              {step}
            </li>
          ))}
        </ol>
      ) : null}
      {schema ? (
        <Part title={`Fields of each ${humanize(schema.entity).toLowerCase()}`}>
          <ul className="flex flex-wrap gap-1.5">
            {schema.fields.map((field) => (
              <li key={field.name} className="rounded-sm bg-lift px-2 py-0.5 text-sm" title={field.description || undefined}>
                {humanize(field.name)} <span className="text-fg-2">{FIELD_TYPE_LABELS[field.type].toLowerCase()}{field.required ? ", required" : ""}</span>
              </li>
            ))}
          </ul>
        </Part>
      ) : null}
      {plan.bot_types.length ? (
        <Part title="Bots">
          <ul className="flex flex-wrap gap-x-4 gap-y-1.5">
            {plan.bot_types.map((type) => (
              <li key={type} className="inline-flex items-center gap-1.5">
                <BotIcon type={type} className="size-4 text-fg-2" />
                {BOT_LABELS[type]}
              </li>
            ))}
          </ul>
        </Part>
      ) : null}
      {plan.data_types.length ? (
        <Part title="Collects">
          <p>{plan.data_types.map((type) => DATA_LABELS[type]?.label ?? humanize(type)).join(", ")}</p>
        </Part>
      ) : null}
      {plan.url_hints.length ? (
        <Part title="Looks first at links that mention">
          <p className="break-words">{plan.url_hints.join(", ")}</p>
        </Part>
      ) : null}
      <p className="text-sm text-fg-2">{plan.planner === "rules" ? "Planned with the built-in rules." : `Planned by ${plan.planner}.`}</p>
    </div>
  );
}
