import Link from "next/link";
import { supabaseServer } from "@/lib/supabase";
import { pct, usd } from "@/lib/format";

export const dynamic = "force-dynamic";

type Row = {
  id: string; ticker: string; company: string | null; direction: string; title: string | null; as_of: string | null;
  price: number; target_price: number; returns: { pw_net?: number; reward_risk?: number } | null;
  red_team: { severity?: number } | null; verify: { n_claims?: number; n_supported?: number; n_struck?: number } | null;
  created_at: string;
};

export default async function Home() {
  const sb = await supabaseServer();
  const { data: ideas } = await sb.from("ideas")
    .select("id, ticker, company, direction, title, as_of, price, target_price, returns, red_team, verify, created_at")
    .eq("published", true).eq("hidden_by_owner", false).order("created_at", { ascending: false }).limit(100);
  const ids = (ideas ?? []).map((i) => i.id);
  const { data: snaps } = ids.length
    ? await sb.from("price_snapshots").select("idea_id, at, return_since_pitch").in("idea_id", ids).order("at", { ascending: false })
    : { data: [] as { idea_id: string; at: string; return_since_pitch: number | null }[] };
  const latest = new Map<string, number | null>();
  for (const s of snaps ?? []) if (!latest.has(s.idea_id)) latest.set(s.idea_id, s.return_since_pitch);

  return (
    <div className="space-y-6">
      <section className="panel p-5">
        <h1 className="text-xl font-bold">Equity research you can check</h1>
        <p className="mt-2 max-w-3xl muted">
          A free quantitative screen over any universe of US-listed stocks, then AI research agents that read the filings,
          the last eight quarters, consensus, positioning and alternative data, propose long and short theses, build one,
          and put it through deterministic gates, a claim-by-claim fact-check against cached sources, and a red team
          that researches against it. Every idea published here is marked to market afterwards.
        </p>
        <div className="mt-4 flex gap-3">
          <Link className="btn btn-primary" href="/research/new">Research a ticker</Link>
          <Link className="btn" href="/screen/new">Screen a universe (free)</Link>
          <Link className="btn" href="/methodology">How it works, and its limits</Link>
        </div>
      </section>

      <section>
        <h2 className="mb-2 text-base font-semibold">Published ideas</h2>
        {!ideas?.length ? (
          <p className="muted">Nothing published yet.</p>
        ) : (
          <div className="panel overflow-x-auto">
            <table className="tbl">
              <thead><tr>
                <th>Ticker</th><th>Side</th><th>Thesis</th><th className="r">Price → target</th>
                <th className="r">Prob-wtd (net)</th><th className="r">Reward/risk</th><th className="r">Since pitch</th>
                <th className="r">Red team</th><th className="r">Fact-check</th>
              </tr></thead>
              <tbody>
                {(ideas as Row[]).map((i) => {
                  const r = latest.get(i.id);
                  return (
                    <tr key={i.id}>
                      <td className="num font-semibold"><Link href={`/ideas/${i.id}`}>{i.ticker}</Link></td>
                      <td><span className={`chip chip-${i.direction}`}>{i.direction}</span></td>
                      <td><Link href={`/ideas/${i.id}`} style={{ color: "var(--ink)" }}>{i.title}</Link>
                        <div className="text-xs muted">{i.company} · as of {i.as_of}</div></td>
                      <td className="r num">{usd(i.price)} → {usd(i.target_price)}</td>
                      <td className="r num">{pct(i.returns?.pw_net)}</td>
                      <td className="r num">{i.returns?.reward_risk?.toFixed(2) ?? "–"}</td>
                      <td className={`r num ${r == null ? "" : r >= 0 ? "up" : "down"}`}>{pct(r, 1)}</td>
                      <td className="r num">{i.red_team?.severity ?? "–"}/10</td>
                      <td className="r num">{i.verify ? `${i.verify.n_supported}/${i.verify.n_claims}` : "–"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <p className="mt-2 text-xs muted">
          "Since pitch" is the direction-adjusted price move since the pitch date. Red team severity is how damaging the
          strongest attack was (higher is worse). Fact-check counts claims fully supported by their cited source.
        </p>
      </section>
    </div>
  );
}
