import Link from "next/link";
import { listIdeas, publicStats } from "@/lib/ideas";
import { IdeaCard } from "@/components/ui";
import LoopDiagram from "@/components/loop-diagram";
import { AUTHOR, AUTHOR_BLURB, LINKEDIN_URL, REPO_URL } from "@/lib/site";

export const dynamic = "force-dynamic";

const AUDIENCE = [
  ["Hedge funds", "A first-pass idea engine with an audit trail. Screen a universe free, then get a debate map, a variant view against consensus, and the questions only a human can answer."],
  ["Equity research analysts", "Hand off the grind: eight quarters of calls, KPI trees, consensus with analyst counts, a model that recomputes, and a red team before your PM provides one."],
  ["Students", "See what a researched pitch looks like from the inside, including what got struck and why. Learn the craft from the trail. Check your competition's AI rules first."],
  ["Retail investors", "Read both sides before you act. Every pitch shows the bear case, the odds it assigns, and what would prove it wrong."],
] as const;

const ROADMAP = [
  ["Shipped", "Run it on your own computer with your own Claude, with live progress on the site."],
  ["Shipped", "Gates that recompute market cap, bridge, model and scenarios after an audit of real output found errors."],
  ["Shipped", "Outcome tracking: published ideas are marked to market against their scenarios."],
  ["Next", "A better judge. It matched human placings only 39% of the time on 18 competition decks."],
  ["Next", "Backtest the screen weights against forward returns."],
  ["Next", "Primary-research kits: who to call, what to ask, and how to feed answers back in."],
] as const;

export default async function Home() {
  const [ideas, stats] = await Promise.all([listIdeas({ limit: 6 }), publicStats()]);
  const tiles = [
    [stats.ideas, "published pitches"],
    [stats.claims, "claims fact-checked"],
    [stats.read || stats.cited, stats.read ? "sources read" : "sources cited"],
  ].filter(([n]) => Number(n) > 0);
  return (
    <div className="space-y-24">
      <section className="hero pb-2 pt-8 text-center md:pt-16">
        <div className="rise chip chip-accent">Karpathy&apos;s autoresearch loop, applied to equity research</div>
        <h1 className="rise mx-auto mt-5 max-w-3xl text-[clamp(36px,6.4vw,66px)] font-semibold leading-[1.05] tracking-[-0.035em]" style={{ ["--i" as string]: 1 }}>
          Stock pitches that have to <span className="grad">survive their own attack</span>
        </h1>
        <p className="rise mx-auto mt-5 max-w-2xl text-lg muted" style={{ ["--i" as string]: 2 }}>
          autopitch is an autonomous research analyst. It reads the filings, takes a position against consensus,
          fact-checks every claim, hires a red team against itself, and keeps a revision only when it is better.
        </p>
        <div className="rise mt-8 flex flex-wrap justify-center gap-3" style={{ ["--i" as string]: 3 }}>
          <Link className="btn btn-primary btn-lg" href="/ideas">Read the research</Link>
          <Link className="btn btn-lg" href="/try">Run it on your computer</Link>
        </div>
        {tiles.length > 0 && (
          <dl className="rise mx-auto mt-14 flex max-w-2xl flex-wrap justify-center gap-x-14 gap-y-5" style={{ ["--i" as string]: 4 }}>
            {tiles.map(([n, label]) => (
              <div key={String(label)}>
                <dd className="num text-3xl font-semibold">{Number(n).toLocaleString("en-US")}</dd>
                <dt className="text-sm faint">{label}</dt>
              </div>
            ))}
          </dl>
        )}
      </section>

      {ideas.length > 0 && (
        <section className="space-y-6">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div className="space-y-2">
              <div className="eyebrow">Real output</div>
              <h2 className="h2">See how deep it goes</h2>
              <p className="max-w-xl muted">Open any pitch to read the thesis, the consensus bridge, the model, the red team, and each claim next to the quote that supports it.</p>
            </div>
            <Link className="btn" href="/ideas">All ideas</Link>
          </div>
          <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {ideas.map((i, n) => <IdeaCard key={i.id} idea={i} index={n} />)}
          </div>
        </section>
      )}

      <section className="space-y-6">
        <div className="space-y-2">
          <div className="eyebrow">How it works</div>
          <h2 className="h2">Propose, test, keep only what improves</h2>
          <p className="max-w-2xl muted">
            Andrej Karpathy&apos;s <i>autoresearch</i> pattern lets an agent change something, scores the change with a fixed
            test, and keeps it only if the score goes up. Here the thing being changed is an investment thesis. The agent
            can rewrite the pitch. It cannot rewrite the tests.
          </p>
        </div>
        <LoopDiagram />
        <Link className="btn" href="/how-it-works">The full method, and its limits</Link>
      </section>

      <section className="space-y-6">
        <div className="space-y-2">
          <div className="eyebrow">Who it is for</div>
          <h2 className="h2">Anyone who has to defend an idea</h2>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          {AUDIENCE.map(([who, text]) => (
            <div key={who} className="panel p-6">
              <div className="h3">{who}</div>
              <p className="mt-2 muted">{text}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="grid gap-4 lg:grid-cols-2">
        <div className="panel p-7">
          <div className="eyebrow">Built by</div>
          <h2 className="h2 mt-2">{AUTHOR}</h2>
          <p className="mt-3 muted">{AUTHOR_BLURB}</p>
          <p className="mt-3 muted">
            I built autopitch because a good pitch is mostly verification and argument, and both can be made systematic.
            I keep developing it, and I publish what it gets wrong alongside what it gets right.
          </p>
          <div className="mt-5 flex flex-wrap gap-3">
            <a className="btn" href={REPO_URL} target="_blank" rel="noreferrer noopener">Read the code</a>
            {LINKEDIN_URL && <a className="btn" href={LINKEDIN_URL} target="_blank" rel="noreferrer noopener">LinkedIn</a>}
          </div>
        </div>
        <div className="panel p-7">
          <div className="eyebrow">Continuously in development</div>
          <h2 className="h2 mt-2">What changed, what is next</h2>
          <ul className="mt-4 space-y-3">
            {ROADMAP.map(([tag, text]) => (
              <li key={text} className="flex gap-3">
                <span className={`chip mt-0.5 h-fit ${tag === "Shipped" ? "chip-long" : "chip-accent"}`}>{tag}</span>
                <span className="text-sm muted">{text}</span>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className="hero panel overflow-hidden px-6 py-12 text-center">
        <h2 className="h2">Point it at a ticker you know</h2>
        <p className="mx-auto mt-3 max-w-xl muted">
          Sign in, connect your computer, and it runs on your own Claude login. The screen is free and uses no AI.
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <Link className="btn btn-primary btn-lg" href="/try">Get started</Link>
          <Link className="btn btn-lg" href="/ideas">Browse first</Link>
        </div>
      </section>
    </div>
  );
}
