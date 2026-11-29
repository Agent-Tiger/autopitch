import Link from "next/link";
import type { Metadata } from "next";
import { listIdeas } from "@/lib/ideas";
import { IdeaCard, PageHead } from "@/components/ui";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Ideas" };

type Params = { side?: string; from?: string };

function Filter({ params, field, value, label }: { params: Params; field: keyof Params; value?: string; label: string }) {
  const next = new URLSearchParams();
  const merged: Params = { ...params, [field]: value };
  for (const [k, v] of Object.entries(merged)) if (v) next.set(k, v);
  const on = (params[field] || undefined) === value;
  return <Link href={`/ideas${next.size ? `?${next}` : ""}`} className={`btn btn-sm ${on ? "btn-primary" : ""}`} aria-current={on ? "true" : undefined}>{label}</Link>;
}

export default async function Ideas({ searchParams }: { searchParams: Promise<Params> }) {
  const params = await searchParams;
  const ideas = await listIdeas({ side: params.side, collection: params.from });
  return (
    <div className="page space-y-7">
      <PageHead eyebrow="~/pitches" title="published pitches">
        Each card opens the full trail: thesis, consensus bridge, scenarios, model, red team, claim-by-claim fact-check
        and sources. <b>Showcase</b> pitches were chosen by the author. <b>Community</b> pitches were published by visitors
        from their own runs and are not reviewed.
      </PageHead>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <div className="flex gap-2">
          <Filter params={params} field="side" label="All sides" />
          <Filter params={params} field="side" value="long" label="Long" />
          <Filter params={params} field="side" value="short" label="Short" />
        </div>
        <div className="flex gap-2">
          <Filter params={params} field="from" label="Everyone" />
          <Filter params={params} field="from" value="showcase" label="Showcase" />
          <Filter params={params} field="from" value="community" label="Community" />
        </div>
      </div>
      {ideas.length ? (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {ideas.map((i, n) => <IdeaCard key={i.id} idea={i} index={n} />)}
        </div>
      ) : (
        <div className="panel p-8 text-center muted">
          Nothing here yet. <Link className="link" href="/try">Run your own</Link>, or <Link className="link" href="/ideas">clear the filters</Link>.
        </div>
      )}
      <p className="text-xs faint">
        The percentage on a card is the direction-adjusted price move since the pitch date, as of the last repricing.
        A few weeks of price movement says very little about whether a 12-month thesis is right.
      </p>
    </div>
  );
}
