import { supabaseServer } from "./supabase";
import { N, O, S } from "./safe";

export type IdeaCardData = {
  id: string; ticker: string; company: string; direction: string; title: string; as_of: string;
  price: number | null; target: number | null; horizon: number | null; collection: string; rank: number | null;
  supported: number | null; claims: number | null; severity: number | null; cited: number; read: number | null;
  since: number | null;
};

/** Published ideas, showcase first, each with its latest marked-to-market return. */
export async function listIdeas(opts: { side?: string; collection?: string; limit?: number } = {}): Promise<IdeaCardData[]> {
  const sb = await supabaseServer();
  let q = sb.from("ideas")
    .select("id, ticker, company, direction, title, as_of, price, target_price, horizon_months, collection, rank, verify, red_team, sources, stats:extras->stats")
    .eq("published", true).eq("hidden_by_owner", false);
  if (opts.side === "long" || opts.side === "short") q = q.eq("direction", opts.side);
  if (opts.collection === "showcase" || opts.collection === "community") q = q.eq("collection", opts.collection);
  const { data } = await q.order("collection", { ascending: false, nullsFirst: false })
    .order("rank", { ascending: true, nullsFirst: false }).order("created_at", { ascending: false })
    .limit(opts.limit ?? 120);
  const ids = (data ?? []).map((i) => i.id as string);
  const since = new Map<string, number | null>();
  if (ids.length) {
    const { data: snaps } = await sb.from("price_snapshots").select("idea_id, return_since_pitch")
      .in("idea_id", ids).order("at", { ascending: false }).limit(1000);
    for (const s of snaps ?? []) if (!since.has(s.idea_id)) since.set(s.idea_id, N(s.return_since_pitch));
  }
  return (data ?? []).map((i) => {
    const v = O(i.verify), rt = O(i.red_team), st = O(i.stats);
    return {
      id: i.id, ticker: i.ticker, company: S(i.company), direction: i.direction, title: S(i.title), as_of: S(i.as_of),
      price: N(i.price), target: N(i.target_price), horizon: N(i.horizon_months), collection: S(i.collection),
      rank: N(i.rank), supported: N(v.n_supported), claims: N(v.n_claims), severity: N(rt.severity),
      cited: Array.isArray(i.sources) ? i.sources.length : 0, read: N(st.sources_read),
      since: since.get(i.id) ?? null,
    };
  });
}

export async function publicStats() {
  const sb = await supabaseServer();
  const { data } = await sb.from("public_stats").select("*").maybeSingle();
  const d = O(data);
  return {
    ideas: N(d.ideas) ?? 0, companies: N(d.companies) ?? 0, claims: N(d.claims_checked) ?? 0,
    cited: N(d.sources_cited) ?? 0, read: N(d.sources_read) ?? 0,
  };
}
