import { notFound } from "next/navigation";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { currentUser, supabaseServer } from "@/lib/supabase";
import { setPublished } from "@/lib/actions";
import { parseCsv, pct, usd } from "@/lib/format";

export const dynamic = "force-dynamic";

type Scen = { price: number; probability: number };

function ScenarioBar({ price, scenarios, direction }: { price: number; scenarios: Record<string, Scen>; direction: string }) {
  const keys = ["bear", "base", "bull"].filter((k) => scenarios?.[k]);
  const prices = keys.map((k) => scenarios[k].price).concat(price);
  const lo = Math.min(...prices) * 0.97, hi = Math.max(...prices) * 1.03;
  const x = (p: number) => `${((p - lo) / (hi - lo)) * 100}%`;
  const ret = (p: number) => (direction === "long" ? p / price - 1 : 1 - p / price);
  return (
    <div className="relative mt-6 h-16" aria-label="Scenario prices">
      <div className="absolute left-0 right-0 top-6 h-px" style={{ background: "var(--line)" }} />
      <div className="absolute top-2 h-9 w-0.5" style={{ left: x(price), background: "var(--ink)" }} title="price" />
      <div className="absolute top-12 -translate-x-1/2 text-xs num" style={{ left: x(price) }}>now {usd(price)}</div>
      {keys.map((k) => {
        const s = scenarios[k];
        const good = ret(s.price) >= 0;
        return (
          <div key={k} className="absolute -translate-x-1/2 text-center" style={{ left: x(s.price), top: 0 }}>
            <div className="text-xs font-semibold">{k} · {(s.probability * 100).toFixed(0)}%</div>
            <div className="mx-auto mt-0.5 h-3 w-3 rounded-full" style={{ background: good ? "var(--up)" : "var(--down)" }} />
            <div className="text-xs num">{usd(s.price)} ({pct(ret(s.price))})</div>
          </div>
        );
      })}
    </div>
  );
}

export default async function IdeaPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const sb = await supabaseServer();
  const { data: idea } = await sb.from("ideas").select("*").eq("id", id).single();
  if (!idea) notFound();
  const user = await currentUser();
  const mine = user?.id === idea.user_id;
  const { data: snaps } = await sb.from("price_snapshots").select("at, price, return_since_pitch, return_vs_spy, nearest_scenario")
    .eq("idea_id", id).order("at", { ascending: false }).limit(30);
  const p = idea.pitch || {};
  const r = idea.returns || {};
  const rt = idea.red_team || {};
  const v = idea.verify || {};
  const model = parseCsv(idea.model_csv);
  const gates = idea.gates ? Object.entries(idea.gates as Record<string, { pass: boolean; why: string }>) : [];
  const attackFull = p && idea.red_team;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex-1">
          <div className="flex items-center gap-2">
            <span className="num text-lg font-bold">{idea.ticker}</span>
            <span className={`chip chip-${idea.direction}`}>{idea.direction}</span>
            <span className="chip">{idea.horizon_months}m</span>
            <span className="chip">mandate: {idea.mandate || "general"}</span>
            {!idea.published && <span className="chip warn">private</span>}
          </div>
          <h1 className="mt-1 text-xl font-bold">{idea.title}</h1>
          <p className="mt-1">{idea.thesis}</p>
          <p className="mt-1 text-xs muted">{idea.company} · pitch price {usd(idea.price)} on {idea.as_of}</p>
        </div>
        {mine && (
          <form action={setPublished.bind(null, id, !idea.published)}>
            <button className={`btn ${idea.published ? "" : "btn-primary"}`}>{idea.published ? "Unpublish" : "Publish"}</button>
          </form>
        )}
      </div>

      <div className="grid gap-4 md:grid-cols-4">
        {[
          ["Target", `${usd(idea.target_price)}`, pct(r.base_return)],
          ["Prob-weighted, net of carry", pct(r.pw_net, 1), `gross ${pct(r.pw_gross, 1)}, carry ${pct(r.carry, 1)}`],
          ["Reward / risk", r.reward_risk != null ? Number(r.reward_risk).toFixed(2) : "–", `bear loss ${pct(-r.downside)}`],
          ["Since pitch", pct(snaps?.[0]?.return_since_pitch, 1), snaps?.[0] ? `vs SPY ${pct(snaps[0].return_vs_spy, 1)} · nearest: ${snaps[0].nearest_scenario}` : "not repriced yet"],
        ].map(([k, a, b]) => (
          <div key={k} className="panel p-3">
            <div className="text-xs muted">{k}</div>
            <div className="num text-lg font-semibold">{a}</div>
            <div className="text-xs muted">{b}</div>
          </div>
        ))}
      </div>

      <section className="panel p-4">
        <h2 className="font-semibold">Scenarios</h2>
        <ScenarioBar price={Number(idea.price)} scenarios={idea.scenarios || {}} direction={idea.direction} />
      </section>

      <div className="grid gap-4 md:grid-cols-2">
        <section className="panel p-4">
          <h2 className="font-semibold">Red team</h2>
          <p className="mt-1"><span className="num font-semibold">{rt.severity ?? "–"}/10</span> <span className="muted">severity</span> · {rt.one_line}</p>
          {rt.kill_shot && <p className="mt-2"><span className="font-semibold">Kill shot:</span> {rt.kill_shot}</p>}
          {!attackFull && <p className="muted">No attack recorded.</p>}
        </section>
        <section className="panel p-4">
          <h2 className="font-semibold">Fact-check</h2>
          <p className="mt-1 num">{v.n_supported ?? "–"} supported · {v.n_partial ?? "–"} partial · {v.n_struck ?? "–"} struck of {v.n_claims ?? "–"} claims</p>
          <p className="mt-1 text-xs muted">Every claim cites a cached source; a separate model re-opened each source and checked the quote and number.</p>
        </section>
      </div>

      <section className="panel p-4">
        <h2 className="font-semibold">Catalysts</h2>
        <table className="tbl mt-2"><tbody>
          {(idea.catalysts || []).map((c: { date: string; event: string; hard: boolean; tests?: string }, i: number) => (
            <tr key={i}><td className="num whitespace-nowrap">{c.date}</td><td>{c.event} {c.hard ? "" : <span className="chip">soft</span>}
              {c.tests && <div className="text-xs muted">tests: {c.tests}</div>}</td></tr>
          ))}
        </tbody></table>
      </section>

      <section className="panel p-5 prose-memo">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{idea.memo_md || ""}</ReactMarkdown>
      </section>

      {model.length > 1 && (
        <section className="panel overflow-x-auto p-4">
          <h2 className="font-semibold">Model</h2>
          <table className="tbl mt-2 num text-xs">
            <thead><tr>{model[0].map((h, i) => <th key={i} className={i ? "r" : ""}>{h}</th>)}</tr></thead>
            <tbody>{model.slice(1).map((row, i) => (
              <tr key={i}>{row.map((c, j) => <td key={j} className={j && j < row.length - 1 ? "r" : ""}>{c}</td>)}</tr>
            ))}</tbody>
          </table>
        </section>
      )}

      {gates.length > 0 && (
        <section className="panel p-4">
          <h2 className="font-semibold">Gates passed</h2>
          <ul className="mt-2 grid gap-1 text-xs md:grid-cols-2">
            {gates.map(([k, g]) => (
              <li key={k} title={g.why}><span className={g.pass ? "up" : "down"}>{g.pass ? "✓" : "✗"}</span> {k}</li>
            ))}
          </ul>
        </section>
      )}

      {idea.legwork_md && (
        <section className="panel p-4 prose-memo">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{idea.legwork_md}</ReactMarkdown>
        </section>
      )}

      <section className="panel p-4">
        <h2 className="font-semibold">Sources cited</h2>
        <ul className="mt-2 space-y-1 text-xs">
          {(idea.sources || []).map((s: { id: string; url?: string; title?: string; kind?: string }) => (
            <li key={s.id}><span className="num muted">{s.id}</span> <span className="chip">{s.kind}</span>{" "}
              {s.url && s.url.startsWith("http") ? <a href={s.url} target="_blank" rel="noreferrer noopener">{s.title || s.url}</a> : (s.title || "")}</li>
          ))}
        </ul>
      </section>

      {snaps && snaps.length > 0 && (
        <section className="panel p-4">
          <h2 className="font-semibold">Outcome tracking</h2>
          <table className="tbl mt-2 num text-xs">
            <thead><tr><th>Date</th><th className="r">Price</th><th className="r">Since pitch</th><th className="r">vs SPY</th><th>Nearest scenario</th></tr></thead>
            <tbody>{snaps.map((s, i) => (
              <tr key={i}><td>{s.at.slice(0, 10)}</td><td className="r">{usd(s.price)}</td>
                <td className={`r ${Number(s.return_since_pitch) >= 0 ? "up" : "down"}`}>{pct(s.return_since_pitch, 1)}</td>
                <td className="r">{pct(s.return_vs_spy, 1)}</td><td>{s.nearest_scenario}</td></tr>
            ))}</tbody>
          </table>
        </section>
      )}

      <p className="text-xs muted"><Link href={`/runs/${idea.run_id}`}>Run that produced this idea</Link> (visible to its owner).</p>
    </div>
  );
}
