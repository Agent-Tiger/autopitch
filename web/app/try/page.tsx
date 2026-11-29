import Link from "next/link";
import type { Metadata } from "next";
import CodeBlock from "@/components/copy";
import { PageHead } from "@/components/ui";
import { INSTALL_CMD, REPO_URL, SITE_URL } from "@/lib/site";

export const metadata: Metadata = { title: "Run it yourself" };

function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <li className="panel p-6">
      <div className="flex items-center gap-3"><span className="step-dot num">{n}</span><h2 className="h3">{title}</h2></div>
      <div className="mt-3 space-y-3 text-sm">{children}</div>
    </li>
  );
}

export default function Try() {
  return (
    <div className="mx-auto max-w-3xl space-y-8">
      <PageHead eyebrow="Run it yourself" title="Your computer, your Claude, your research">
        The site queues the job and shows progress. The research runs on your machine with your own Claude login. Your
        Claude credentials never leave your computer, and nobody else&apos;s plan is used.
      </PageHead>
      <div className="panel p-5 text-sm">
        <div className="h3">You need</div>
        <ul className="mt-2 list-disc space-y-1 pl-5 muted">
          <li>Python 3.11 or newer, <a href="https://pipx.pypa.io" target="_blank" rel="noreferrer noopener">pipx</a> and <a href="https://git-scm.com" target="_blank" rel="noreferrer noopener">git</a>.</li>
          <li>For AI research: <a href="https://claude.com/claude-code" target="_blank" rel="noreferrer noopener">Claude Code</a>, signed in to your own Claude plan. The free screen needs no Claude.</li>
        </ul>
      </div>
      <ol className="space-y-4">
        <Step n={1} title="Sign in with GitHub">
          <p className="muted">Browsing is open to everyone. Signing in lets you queue runs.</p>
          <Link className="btn btn-primary" href="/login?next=/connect">Sign in</Link>
        </Step>
        <Step n={2} title="Install the engine">
          <CodeBlock label="In a terminal" code={INSTALL_CMD} />
          <p className="muted">Check Claude Code is signed in with <code className="num">claude auth status</code>.</p>
        </Step>
        <Step n={3} title="Connect your computer">
          <p className="muted">Create a personal token on the Connect page. It shows the exact command to paste.</p>
          <Link className="btn" href="/connect">Open Connect</Link>
        </Step>
        <Step n={4} title="Start a run">
          <p className="muted">Begin with a free screen to check the connection, then research one ticker. Progress streams to the run page. Results stay private until you publish them.</p>
          <div className="flex flex-wrap gap-3"><Link className="btn" href="/screen/new">Free screen</Link><Link className="btn" href="/research/new">Research a ticker</Link></div>
        </Step>
      </ol>
      <section className="panel p-6 text-sm">
        <h2 className="h3">What a run costs you</h2>
        <p className="mt-2 muted">
          The site is free. AI runs count against your own Claude plan limits. A quick pitch is roughly $10 to $15 of usage
          at API prices, which can take most of a Pro plan&apos;s 5-hour window. The engine pauses at the limit and resumes.
          If your plan has paid extra usage switched on, it pauses before spending it.
        </p>
      </section>
      <section className="panel space-y-3 p-6 text-sm">
        <h2 className="h3">Prefer the command line only?</h2>
        <p className="muted">The engine also works with no account and no website.</p>
        <CodeBlock code={`autopitch screen --tickers CROX,DECK,ONON\nautopitch research CROX --profile quick`} />
        <p className="muted">Full options are in the <a href={REPO_URL} target="_blank" rel="noreferrer noopener">repository</a>. Site address: <span className="num">{SITE_URL}</span></p>
      </section>
    </div>
  );
}
