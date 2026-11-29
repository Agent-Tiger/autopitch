import Link from "next/link";
import type { Metadata } from "next";
import LoopDiagram from "@/components/loop-diagram";
import { PageHead } from "@/components/ui";

export const metadata: Metadata = { title: "How it works" };

const LOOPS = [
  ["1 · Funnel", "What deserves research?", "A free quantitative screen over a universe, then a cheap AI triage and a head-to-head tournament. Output: a short research queue."],
  ["2 · Outer loop", "Which idea is best?", "Each experiment is one new ticker. Finished ideas are compared pairwise by a judge and placed on a leaderboard."],
  ["3 · Inner loop", "Can this idea get better?", "For one ticker: research, write, gate, fact-check, red team, revise. A revision replaces the old pitch only if it wins."],
] as const;

const GATES = [
  "Market cap is recomputed from the cited price and the SEC share count, then cross-checked against a quote source. This catches stale share counts across stock splits.",
  "The bridge to consensus is recomputed, in percentage points for metrics that are already percentages.",
  "Every consensus figure carries its analyst count. Fewer than five must be labelled thin.",
  "The model's earnings-per-share chain must recompute from its own rows, and its price row must match the scenarios.",
  "The bear case must lose at least 8% and carry at least 15% probability. Reward-to-risk is net of dividend and borrow cost.",
  "Any “last of N peers” claim must list every peer tried and why any was dropped.",
  "A catalyst must test the thesis variable, and a 12-month thesis needs one beyond the next earnings report.",
];

function Part({ eyebrow, title, children }: { eyebrow: string; title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-4">
      <div className="space-y-2"><div className="eyebrow">{eyebrow}</div><h2 className="h2">{title}</h2></div>
      {children}
    </section>
  );
}

export default function HowItWorks() {
  return (
    <div className="space-y-20">
      <PageHead eyebrow="Method" title="How autopitch researches a stock">
        It borrows Andrej Karpathy&apos;s <i>autoresearch</i> pattern: give an agent a thing it may change and a test it may
        not, let it try, and keep only what scores better. Karpathy used it on machine-learning code. Here the thing being
        changed is an investment pitch.
      </PageHead>

      <Part eyebrow="The pattern" title="Change, test, keep or discard">
        <div className="grid gap-4 md:grid-cols-3">
          {[["What the agent may change", "The thesis, the evidence, the model and the memo."],
            ["What it may not change", "The gates, the fact-checker, the scoring rubric and the return arithmetic."],
            ["What counts as progress", "A revision that passes the gates and beats the previous version head to head. Everything else is thrown away."]].map(([t, d]) => (
            <div key={t} className="panel p-5"><div className="h3">{t}</div><p className="mt-2 text-sm muted">{d}</p></div>
          ))}
        </div>
      </Part>

      <Part eyebrow="Architecture" title="Three loops, one inside the other">
        <div className="space-y-3">
          {LOOPS.map(([name, question, text], i) => (
            <div key={name} className="panel grid gap-2 p-5 md:grid-cols-[170px_1fr]" style={{ marginLeft: `min(${i * 28}px, ${i * 4}vw)` }}>
              <div><div className="num text-sm" style={{ color: "var(--accent)" }}>{name}</div><div className="h3">{question}</div></div>
              <p className="text-sm muted">{text}</p>
            </div>
          ))}
        </div>
      </Part>

      <Part eyebrow="Step by step" title="Inside one research run"><LoopDiagram /></Part>

      <Part eyebrow="Screen" title="Free, and no AI at all">
        <p className="max-w-3xl muted">
          For each US-listed 10-K filer, the screen pulls filings, analyst estimates, prices, short interest and insider
          trades. It scores <b>debate</b> (how live and unresolved the disagreement is) and, separately, how the evidence
          leans <b>long</b> or <b>short</b>. A short setup is discounted after a large drawdown. Illiquid names are dropped.
          The weights are hand-set priors. They have not been fitted to forward returns.
        </p>
      </Part>

      <Part eyebrow="Research" title="Many narrow agents, one shared evidence cache">
        <p className="max-w-3xl muted">
          Each agent takes one job in a fresh context: the business and its KPI tree, eight quarters of calls, what is priced
          in, positioning, alternative data, incentives, competitors, recent events and the public debate. Every fetched
          document is cached under a fingerprint, and a claim can only cite a cached document. Separate agents then propose
          theses under different mandates, including long only, short only and contradict-the-consensus. Theses that are
          already public are demoted.
        </p>
      </Part>

      <Part eyebrow="Gates" title="Code checks the pitch before any model judges it">
        <ul className="grid gap-3 md:grid-cols-2">
          {GATES.map((g) => <li key={g} className="panel p-4 text-sm"><span className="up mr-2">✓</span>{g}</li>)}
        </ul>
        <p className="max-w-3xl text-sm muted">
          There is no minimum expected return by default. An earlier version required 20%, and the writer learned to tune
          probabilities until it cleared the bar. That is why archived pitches here carry a warning.
        </p>
      </Part>

      <Part eyebrow="Adversaries" title="A fact-checker and a red team">
        <p className="max-w-3xl muted">
          A separate model reopens every cited source and marks each claim supported, partial or struck. A red team then
          researches against the pitch with the same tools and names the question that would end it. The writer must answer
          with new evidence, or concede and withdraw the idea.
        </p>
      </Part>

      <Part eyebrow="Honesty" title="What it cannot do">
        <ul className="grid gap-3 md:grid-cols-2">
          {[["The judge is unproven.", "On real competition decks it matched human placings 39% of the time over 18 pairs, which is no better than chance. Treat any ranking as a reading order."],
            ["No backtest yet.", "Screen weights are priors. Outcome tracking has only started, and a few weeks of returns prove nothing."],
            ["US 10-K filers only.", "No ADRs or foreign filers. Banks and insurers fit the model template poorly."],
            ["Thin free data.", "Consensus comes from free aggregates and can rest on very few analysts. Borrow cost is often unknown."],
            ["No phone calls.", "It never contacts people. Expert calls and channel checks are listed for a human to make."],
            ["Research input, not advice.", "It can be wrong in confident prose. Check the sources. Do not submit it where AI-generated work is banned."]].map(([t, d]) => (
            <li key={t} className="panel p-5"><div className="h3">{t}</div><p className="mt-2 text-sm muted">{d}</p></li>
          ))}
        </ul>
        <div className="flex flex-wrap gap-3 pt-2">
          <Link className="btn btn-primary btn-lg" href="/ideas">See the output</Link>
          <Link className="btn btn-lg" href="/try">Run it yourself</Link>
        </div>
      </Part>
    </div>
  );
}
