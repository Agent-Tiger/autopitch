export default function Methodology() {
  return (
    <article className="prose-memo mx-auto max-w-3xl space-y-3">
      <h1>How autopitch works, and what it cannot do</h1>

      <h2>1. Screen (free, no AI)</h2>
      <p>For each US-listed 10-K filer in the universe the screen pulls SEC filings, analyst estimates, prices, short interest
        and insider trades, and computes three scores, each a cross-sectional percentile over the names in the run:</p>
      <ul>
        <li><b>Debate</b>: how live and unresolved the disagreement is: estimate and target dispersion, revision breadth,
          revisions moving against the price, earnings-day reactions, non-routine 8-Ks, insider buying in size, thin
          coverage, and valuation at an extreme. Direction-agnostic.</li>
        <li><b>Long setup</b> and <b>short setup</b>: how the evidence leans. A short setup is discounted when the stock has
          already fallen more than 35%: the easy trade has usually happened.</li>
      </ul>
      <p>Names under $5M of average daily dollar volume are dropped. The weights are hand-set priors. They have not been
        fitted to forward returns, and there is no backtest yet.</p>

      <h2>2. Research one name</h2>
      <p>Agents with tools for EDGAR, XBRL series, consensus, market data, prediction markets, hiring, product adoption,
        Wayback and public datasets each run one task in a fresh context and write notes: the business and its KPI tree, the
        last eight quarters and the analyst Q&amp;A, management's language over time, what is priced in (consensus with
        analyst counts, a reverse DCF, the option-implied move), positioning, alternative data, incentives, competitors and
        counterparties, recent events, and a map of the public debate. Every fetched document is cached under a hash;
        claims can only cite cached documents.</p>

      <h2>3. Theses, then one pitch</h2>
      <p>Independent runs with different mandates (open, long only, short only, contradict the consensus, alternative data
        only) propose candidate theses. A ranker scores them on how differentiated, how evidencable and how much they would
        move the numbers; a web check demotes theses that are already public. The best is built into a full pitch with a
        model.</p>

      <h2>4. Deterministic gates</h2>
      <p>Before any model judges a pitch, code checks it. Among the gates:</p>
      <ul>
        <li>market cap recomputed from the cited price and the SEC share count by period end, and cross-checked against a
          quote source (catches stale share counts across splits);</li>
        <li>the bridge to consensus recomputed (percentage points for metrics that are already percentages);</li>
        <li>every consensus figure carries its analyst count; fewer than five must be labelled thin;</li>
        <li>the model's EPS chain recomputes from its own rows, and its price row matches the scenarios;</li>
        <li>the bear case loses at least 8% and carries at least 15% probability; reward/risk net of dividend and borrow;</li>
        <li>any "last of N peers" claim must list every peer tried and why any was dropped;</li>
        <li>a catalyst must test the thesis variable, and a 12-month thesis needs one beyond the next print.</li>
      </ul>
      <p>There is <b>no return floor</b> in the default mandate. A floor makes the writer tune probabilities to clear it.</p>

      <h2>5. Fact-check, red team, revision</h2>
      <p>A separate model re-opens every cited source and marks each claim supported, partial, unsupported or not found;
        struck claims are removed. A red team then researches against the pitch with the same tools and names the one
        question that would end it. The writer must answer that question with new evidence or concede and lower its
        conviction. A severe attack earns one extra revision.</p>

      <h2>6. Ranking</h2>
      <p>Across ideas, a pairwise judge (two model families, both orderings) places each idea by binary insertion and a
        Bradley-Terry fit. <b>This ranking is provisional.</b> In an evaluation on real competition decks the judge matched
        human placings 39% of the time on 18 pairs, which is chance level. Use the ranking as a reading order.</p>

      <h2>7. Outcome tracking</h2>
      <p>Every published idea is marked to market: the direction-adjusted move since the pitch date, the move against SPY,
        which scenario the price sits closest to, and which catalysts have passed. That is the only real test of whether any
        of this picks winners.</p>

      <h2>Limits</h2>
      <ul>
        <li>US 10-K filers only (no ADRs, no foreign filers). Financial and insurance statements are not modelled specially.</li>
        <li>Consensus comes from free public aggregates; some figures rest on very few analysts.</li>
        <li>Borrow cost is rarely verifiable from free sources and is often reported as unknown.</li>
        <li>The engine never contacts people. Calls and channel checks are listed for a human to make.</li>
        <li>It is research input, not advice, and not acceptable where AI-generated work is banned.</li>
      </ul>
    </article>
  );
}
