import { cache } from "react";
import { notFound } from "next/navigation";
import Link from "next/link";
import type { Metadata } from "next";
import { currentUser, supabaseServer } from "@/lib/supabase";
import { setHidden, setPublished } from "@/lib/actions";
import { pct, usd } from "@/lib/format";
import { A, L, N, O, S, type Obj } from "@/lib/safe";
import Tabs from "@/components/tabs";
import { Side, Stat } from "@/components/ui";
import { Catalysts, FactCheck, Legwork, Model, RedTeam, Scenarios, Sources, Thesis, Variant } from "./sections";

export const dynamic = "force-dynamic";

const getIdea = cache(async (id: string) => {
  const sb = await supabaseServer();
  const { data } = await sb.from("ideas").select("*").eq("id", id).maybeSingle();
  return data;
});

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const idea = await getIdea((await params).id);
  if (!idea) return { title: "Idea not found" };
  return { title: `${idea.ticker} ${idea.direction}`, description: S(idea.title).slice(0, 200) };
}

function Trail({ idea, extras, snaps }: { idea: Obj; extras: Obj; snaps: Obj[] }) {
  const stats = O(extras.stats), cost = O(extras.cost), kinds = Object.entries(O(stats.source_kinds));
  const gates = Object.entries(O(idea.gates)).map(([k, g]) => ({ k, ...O(g) }) as Obj);
  const notes = L(stats.note_titles).map(S).filter(Boolean);
  const spend = N(cost.usd);
  const tiles = [
    ["Sources read", N(stats.sources_read)], ["Sources cited", A(idea.sources).length || null],
    ["Research notes", N(stats.research_notes)], ["Gates passed", gates.length ? `${gates.filter((g) => g.pass).length}/${gates.length}` : null],
    ["Compute, API-equivalent", spend ? `$${spend.toFixed(0)}` : null],
  ].filter(([, v]) => v !== null);
  return (
    <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">{tiles.map(([k, v]) => <Stat key={String(k)} label={String(k)} value={String(v)} />)}</div>
      {notes.length > 0 && (
        <section className="panel p-5">
          <h2 className="h3">Research notes written along the way</h2>
          <div className="mt-3 flex flex-wrap gap-2">{notes.map((n) => <span key={n} className="chip">{n.replaceAll("_", " ")}</span>)}</div>
        </section>
      )}
      {kinds.length > 0 && (
        <section className="panel p-5">
          <h2 className="h3">Where the reading came from</h2>
          <div className="mt-3 flex flex-wrap gap-2">{kinds.sort((a, b) => Number(b[1]) - Number(a[1])).map(([k, n]) => <span key={k} className="chip">{k} · {S(n)}</span>)}</div>
        </section>
      )}
      {gates.length > 0 && (
        <section className="panel p-5">
          <h2 className="h3">Deterministic gates: code, not a model</h2>
          <ul className="mt-3 space-y-2 text-sm">{gates.map((g) => (
            <li key={S(g.k)} className="flex gap-3">
              <span className={g.pass ? "up" : "down"}>{g.pass ? "✓" : "✗"}</span>
              <div className="min-w-0"><div className="num text-[13px]">{S(g.k).replaceAll("_", " ")}</div><div className="break-words text-xs faint">{S(g.why)}</div></div>
            </li>
          ))}</ul>
        </section>
      )}
      <section className="panel p-5">
        <h2 className="h3">Outcome tracking</h2>
        {snaps.length ? (
          <div className="scroll-x"><table className="tbl num mt-2 text-xs">
            <thead><tr><th>Date</th><th className="r">Price</th><th className="r">Since pitch</th><th className="r">vs SPY</th><th>Nearest scenario</th></tr></thead>
            <tbody>{snaps.map((s, i) => (
              <tr key={i}><td>{S(s.at).slice(0, 10)}</td><td className="r">{usd(N(s.price))}</td>
                <td className={`r ${(N(s.return_since_pitch) ?? 0) >= 0 ? "up" : "down"}`}>{pct(N(s.return_since_pitch), 1)}</td>
                <td className="r">{pct(N(s.return_vs_spy), 1)}</td><td>{S(s.nearest_scenario)}</td></tr>
            ))}</tbody>
          </table></div>
        ) : <p className="mt-2 text-sm muted">Not repriced yet.</p>}
      </section>
    </>
  );
}

export default async function IdeaPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const idea = await getIdea(id);
  if (!idea) notFound();
  const sb = await supabaseServer();
  const user = await currentUser();
  const mine = user?.id === idea.user_id;
  const owner = Boolean(user?.profile.is_owner);
  const { data: snapRows } = await sb.from("price_snapshots").select("at, price, return_since_pitch, return_vs_spy, nearest_scenario")
    .eq("idea_id", id).order("at", { ascending: false }).limit(30);
  // Newest first; one row per day.
  const snaps = A(snapRows).filter((s, i, all) => all.findIndex((x) => S(x.at).slice(0, 10) === S(s.at).slice(0, 10)) === i);
  const pitch = O(idea.pitch), extras = O(idea.extras), r = O(idea.returns), sources = A(idea.sources);
  const price = N(idea.price) ?? 0;
  const note = S(extras.archive_note);
  const since = N(snaps[0]?.return_since_pitch);

  const tabs = [
    { id: "thesis", label: "Thesis", content: <Thesis pitch={pitch} memo={S(idea.memo_md)} /> },
    { id: "variant", label: "Vs consensus", content: <Variant pitch={pitch} /> },
    { id: "scenarios", label: "Scenarios", content: <Scenarios pitch={pitch} scenarios={O(idea.scenarios)} price={price} direction={idea.direction} /> },
    { id: "model", label: "Model", content: <Model csv={S(idea.model_csv)} pitch={pitch} /> },
    { id: "catalysts", label: "Catalysts", content: <Catalysts pitch={pitch} catalysts={idea.catalysts} /> },
    { id: "red-team", label: "Red team", content: <RedTeam summary={O(idea.red_team)} attack={O(extras.attack)} pitch={pitch} /> },
    { id: "fact-check", label: "Fact-check", content: <FactCheck verify={O(idea.verify)} claims={A(extras.fact_check)} pitch={pitch} sources={sources} /> },
    { id: "sources", label: "Sources", content: <Sources sources={sources} /> },
    { id: "legwork", label: "Legwork", content: <Legwork pitch={pitch} legwork={S(idea.legwork_md)} /> },
    { id: "trail", label: "Research trail", content: <Trail idea={idea} extras={extras} snaps={snaps} /> },
  ];

  return (
    <div className="page space-y-6">
      <Link href="/ideas" className="text-sm faint">← all pitches</Link>
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="num text-2xl font-bold">{idea.ticker}</span>
          <Side direction={idea.direction} />
          {N(idea.horizon_months) !== null && <span className="chip">{idea.horizon_months} months</span>}
          {idea.collection && <span className="chip">{idea.collection === "showcase" ? "Showcase" : "Community · not reviewed"}</span>}
          {!idea.published && <span className="chip chip-warn">private</span>}
          {idea.hidden_by_owner && <span className="chip chip-warn">hidden by the site owner</span>}
          <span className="ml-auto flex gap-2">
            {mine && (
              <form action={setPublished.bind(null, id, !idea.published)}>
                <button className={`btn btn-sm ${idea.published ? "" : "btn-primary"}`}>{idea.published ? "Unpublish" : "Publish"}</button>
              </form>
            )}
            {owner && (
              <form action={setHidden.bind(null, id, !idea.hidden_by_owner)}>
                <button className="btn btn-sm">{idea.hidden_by_owner ? "Unhide" : "Hide from site"}</button>
              </form>
            )}
          </span>
        </div>
        <h1 className="max-w-4xl text-[clamp(21px,2.6vw,30px)] font-semibold leading-snug tracking-tight">{idea.title}</h1>
        {S(idea.thesis) && <p className="max-w-4xl muted">{idea.thesis}</p>}
        <p className="text-xs faint">{idea.company} · priced at {usd(price)} on {idea.as_of} · AI-generated, not investment advice</p>
      </div>

      {note && <div className="panel sans p-4 text-sm" style={{ borderColor: "color-mix(in srgb, var(--warn) 45%, transparent)" }}><span className="warn font-semibold">Read this first. </span><span className="muted">{note}</span></div>}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Target price" value={usd(N(idea.target_price))} sub={`base case ${pct(N(r.base_return))}`} />
        <Stat label="Probability-weighted, net of carry" value={pct(N(r.pw_net), 1)} sub={`gross ${pct(N(r.pw_gross), 1)} · carry ${pct(N(r.carry), 1)}`} />
        <Stat label="Reward / risk" value={N(r.reward_risk)?.toFixed(2) ?? "–"} sub={N(r.downside) !== null ? `adverse case ${pct(-(N(r.downside) as number))}` : undefined} />
        <Stat label="Since pitch" value={pct(since, 1)} tone={since === null ? undefined : since >= 0 ? "up" : "down"}
          sub={snaps[0] ? `as of ${S(snaps[0].at).slice(0, 10)} · vs SPY ${pct(N(snaps[0].return_vs_spy), 1)}` : "not repriced yet"} />
      </div>

      <Tabs tabs={tabs} />

      {mine && !note && <p className="text-xs faint"><Link href={`/runs/${idea.run_id}`}>Open the run that produced this idea</Link></p>}
    </div>
  );
}
