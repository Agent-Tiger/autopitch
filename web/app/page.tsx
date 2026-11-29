import Link from "next/link";
import { listIdeas, publicStats } from "@/lib/ideas";
import { pct, usd } from "@/lib/format";
import Dots from "@/components/dots";
import Terminal from "@/components/terminal";
import { Side } from "@/components/ui";
import { CONTACT, REPO_URL } from "@/lib/site";

export const dynamic = "force-dynamic";

const STEPS = [
  ["read", "primary sources first", "Separate agents each take one job in a fresh context: the business and its KPI tree, eight quarters of earnings calls, what the price already implies, positioning, alternative data, incentives, competitors and recent events. Every page fetched is cached under a fingerprint. A claim can only cite something in that cache."],
  ["argue", "several theses, both directions", "Agents with different instructions (long only, short only, contradict consensus, alternative data only) propose theses. A ranker keeps the one that differs most from consensus and can be evidenced. A theory that is already widely published is demoted."],
  ["write", "one pitch with a model", "The writer states what is priced in, why that is wrong and what will close the gap. It builds a bridge to consensus, a model, bear, base and bull prices with probabilities, dated catalysts and the results that would prove it wrong."],
  ["gate", "arithmetic checked by code", "Before any model judges the pitch, ordinary code recomputes it: market cap from the share count, the consensus bridge, the earnings-per-share chain, and whether the scenarios match the model. A bear case must exist and lose money."],
  ["check", "every claim against its source", "A different model reopens each cited document and rules each claim supported, partial or not supported. Unsupported claims are struck from the pitch."],
  ["attack", "a red team that does research", "An adversary searches for evidence against the thesis and names the single question that would end it."],
  ["revise", "answer, or concede", "The writer must answer that question with new evidence or withdraw the idea. A judge compares the new version with the old one. Only an improvement survives. Then the loop returns to the gates."],
] as const;

const READERS = [
  ["analysts", "A first pass with an audit trail: the debate, the variant view against consensus, the model and the questions that still need a phone call."],
  ["funds", "Cheap breadth. Screen a universe for free, then spend research only where the disagreement is live."],
  ["students", "A worked example of how a pitch is built and broken, including the claims that failed. Check your competition's AI rules first."],
  ["individual investors", "Both sides before a decision: the bear case, the odds assigned to it, and what would show the thesis is wrong."],
] as const;

const LIMITS = [
  ["The judge is unproven.", "On real competition decks it agreed with human placings 39% of the time across 18 pairs. That is no better than chance, so a ranking here is only a reading order."],
  ["There is no backtest.", "The screen's weights are my own priors. Outcome tracking has only started."],
  ["The data is free data.", "US companies that file 10-Ks only. Consensus can rest on very few analysts. Borrow cost is often unknown. Banks and insurers fit the model badly."],
  ["It never talks to anyone.", "Expert calls and channel checks, often where the real edge is, are listed for a person to do."],
  ["Models check models.", "The fact-checker catches many errors, not all. An audit of earlier output found a stale share count and numbers that did not recompute. Both now have code checks."],
] as const;

function Section({ id, n, label, title, children }: { id: string; n: number; label: string; title: string; children: React.ReactNode }) {
  return (
    <section id={id} className="section">
      <div className="section-title">{n} · ~/{label}</div>
      <h2 className="section-head">{title}</h2>
      {children}
    </section>
  );
}

export default async function Home() {
  const [ideas, stats] = await Promise.all([listIdeas({ collection: "showcase", limit: 12 }), publicStats()]);
  const priced = ideas.filter((i) => i.since != null);
  return (
    <>
      <header className="hero">
        <Dots className="hero-art" />
        <div className="hero-inner">
          <div className="hero-meta">
            <span>a research project · 2026</span>
            <span><span className="up">●</span> in active development</span>
          </div>
          <h1 className="hero-name rise">autopitch<span className="acc">.</span></h1>
          <p className="hero-sub rise" style={{ ["--i" as string]: 1 }}>
            An autoresearch loop for equity research. It writes a stock pitch, checks every claim, attacks its own
            thesis, and keeps a revision only when it is better.
          </p>
          <div className="rise mt-7 flex flex-wrap gap-3" style={{ ["--i" as string]: 2 }}>
            <Link className="btn btn-primary btn-lg" href="/ideas">read the pitches</Link>
            <Link className="btn btn-lg" href="/try">run it yourself</Link>
            <Link className="btn btn-lg" href="/#overview">how it works ↓</Link>
          </div>
          <Terminal />
        </div>
      </header>

      {ideas.length > 0 && (
        <div className="ticker" aria-label="Published pitches and their return since the pitch date">
          <div className="ticker-track">
            {[0, 1].map((copy) => (
              <div key={copy} className="ticker-run" aria-hidden={copy === 1}>
                {[...ideas, ...ideas].map((i, n) => (
                  <Link key={`${i.id}-${n}`} href={`/ideas/${i.id}`} tabIndex={copy || n >= ideas.length ? -1 : 0}>
                    <b>{i.ticker}</b> <span className="faint">{i.direction}</span> {usd(i.price)}
                    {i.since != null && <span className={i.since >= 0 ? "up" : "down"}> {pct(i.since, 1)}</span>}
                  </Link>
                ))}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="col px-6">
        <Section id="overview" n={1} label="overview" title="What this is">
          <p className="prose">
            A stock pitch is an argument that the market has something wrong. Most of the work is not writing it. It is
            gathering evidence, checking that the numbers are true, and finding the reason you are mistaken before
            someone else does. <b>autopitch is my attempt to make that work systematic.</b>
          </p>
          <p className="prose">
            Give it a ticker and it reads the filings and calls, takes a side against consensus, builds a model, and then
            tries to break what it built. What comes out is a pitch with its whole research trail attached: each claim
            beside the quoted passage behind it, the checks it passed, the red team&apos;s attack, and what is still unknown.
          </p>
          <div className="figure panel grid grid-cols-3 divide-x text-center" style={{ borderColor: "var(--line)" }}>
            {[[stats.ideas, "published pitches"], [stats.claims, "claims fact-checked"], [stats.read || stats.cited, stats.read ? "sources read" : "sources cited"]].map(([v, k]) => (
              <div key={String(k)} className="px-3 py-5" style={{ borderColor: "var(--line)" }}>
                <div className="num text-2xl">{Number(v).toLocaleString("en-US")}</div>
                <div className="mt-1 text-xs faint">{k}</div>
              </div>
            ))}
          </div>
        </Section>

        <Section id="method" n={2} label="method" title="The research process">
          <p className="prose">
            The design borrows Andrej Karpathy&apos;s <i>autoresearch</i> pattern: let an agent change something, score the
            change with a test it cannot edit, and keep it only if the score improves. Karpathy applied it to
            machine-learning code. Here the thing being changed is an investment thesis.
          </p>
          <blockquote className="epigraph">The agent may rewrite the pitch. It may not rewrite the tests.</blockquote>
          <div className="figure rows">
            {STEPS.map(([name, short, long], i) => (
              <details key={name} className="row" open={i === 0}>
                <summary><span className="row-name">{i + 1}. {name}</span><span className="row-short">{short}</span></summary>
                <div className="row-body">{long}</div>
              </details>
            ))}
          </div>
          <p className="figcap">Figure 1. The inner loop, run once per company. Steps 4 to 7 repeat until the budget is spent or revisions stop helping. Open a step to read it.</p>

          <div className="figure rows">
            {[["funnel", "what deserves research?", "A free quantitative screen over any set of US stocks measures how live the disagreement is and which way the evidence leans. No AI is used. A cheap model then triages the top names into a short queue."],
              ["outer loop", "which idea is best?", "Each experiment is one new company. Finished ideas are compared head to head and placed on a leaderboard."],
              ["inner loop", "can this idea get better?", "The seven steps above."]].map(([name, q, text], i) => (
              <div key={name} className="item" style={{ marginLeft: `min(${i * 24}px, ${i * 4}vw)` }}>
                <span className="num acc text-xs">{i + 1}</span>
                <div><div className="text-[13px]"><b>{name}</b> <span className="faint">· {q}</span></div><p className="mt-1 text-sm muted">{text}</p></div>
              </div>
            ))}
          </div>
          <p className="figcap">Figure 2. Three nested loops.</p>
        </Section>

        <Section id="results" n={3} label="results" title="What it has produced">
          <p className="prose">
            These pitches are real output, published with their flaws. Open one to see the thesis, consensus bridge,
            scenarios, model, red team, fact-check and sources.
          </p>
          {ideas.length > 0 && (
            <div className="figure rows">
              {ideas.map((i) => (
                <Link key={i.id} href={`/ideas/${i.id}`} className="panel card-link p-4">
                  <div className="flex flex-wrap items-center gap-3">
                    <b className="num">{i.ticker}</b><Side direction={i.direction} />
                    <span className="num text-xs faint">{usd(i.price)} → {usd(i.target)}</span>
                    {i.since != null && <span className={`num ml-auto text-sm ${i.since >= 0 ? "up" : "down"}`}>{pct(i.since, 1)}</span>}
                  </div>
                  <p className="mt-2 line-clamp-2 text-sm muted">{i.title}</p>
                  <p className="mt-2 text-xs faint">{i.claims != null ? `${i.supported ?? 0} of ${i.claims} claims fully supported` : ""}{i.severity != null ? ` · red team ${i.severity}/10` : ""} · priced {i.as_of}</p>
                </Link>
              ))}
            </div>
          )}
          <p className="figcap">
            Table 1. Hand-picked pitches from an earlier version of the engine.
            {priced.length > 0 && ` The percentage is the direction-adjusted price move since the pitch date: ${priced.filter((i) => (i.since as number) > 0).length} of ${priced.length} are positive.`}
            {" "}A small chosen sample over a few weeks is <b>not a track record</b>. That version also required a 20%
            expected return, which made its estimates optimistic. The requirement is gone.
          </p>
        </Section>

        <Section id="use" n={4} label="who it helps" title="Where it is useful">
          <p className="prose">
            It does in hours the reading and checking that takes days, and it shows its work, so you can disagree with it
            at a specific line.
          </p>
          <div className="figure rows">
            {READERS.map(([who, text]) => (
              <div key={who} className="item">
                <span className="acc">→</span>
                <div><b className="text-[13px]">{who}</b><p className="mt-1 text-sm muted">{text}</p></div>
              </div>
            ))}
          </div>
        </Section>

        <Section id="limits" n={5} label="limits" title="What it cannot do yet">
          <div className="rows">
            {LIMITS.map(([t, d]) => (
              <div key={t} className="item"><span className="warn">!</span><p className="text-sm muted"><b style={{ color: "var(--ink)" }}>{t}</b> {d}</p></div>
            ))}
          </div>
          <p className="prose mt-5">
            I keep working on it. Next: a better judge, a backtest of the screen, and a way to feed primary research,
            such as call notes and channel checks, back into the loop.
          </p>
        </Section>

        <Section id="run" n={6} label="run it" title="Try it on a company you know">
          <p className="prose">
            The research runs on your computer, with your own Claude login. The site queues the job and shows progress.
            The screen is free and uses no AI.
          </p>
          <div className="mt-5 flex flex-wrap gap-3">
            <Link className="btn btn-primary btn-lg" href="/try">set it up</Link>
            <a className="btn btn-lg" href={REPO_URL} target="_blank" rel="noreferrer noopener">read the code</a>
          </div>
        </Section>

        <Section id="author" n={7} label="author" title="Who made it">
          <p className="prose">
            I am Hamza Usman, a student at UT Austin working across finance and code. I pitch stocks, and I built this to
            find out how much of good research can be turned into a process that checks itself. If you work in research
            or investing and think it is wrong somewhere, I would like to hear it.
          </p>
          <p className="mt-4 text-sm">
            <a className="link" href={CONTACT.site} target="_blank" rel="noreferrer noopener">hamzau.xyz ↗</a>{"  "}
            <a className="link ml-4" href={`mailto:${CONTACT.email}`}>{CONTACT.email}</a>
          </p>
        </Section>
      </div>
    </>
  );
}
