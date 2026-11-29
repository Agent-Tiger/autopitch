import Link from "next/link";
import type { Metadata } from "next";
import CodeBlock from "@/components/copy";
import { currentUser } from "@/lib/supabase";
import { revokeWorkerToken } from "@/lib/actions";
import { isOnline, listWorkerTokens } from "@/lib/worker-status";
import { ago } from "@/lib/format";
import { INSTALL_CMD, REPO_URL } from "@/lib/site";
import TokenPanel from "./panel";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Run it yourself" };

function Step({ n, title, done, children }: { n: number; title: string; done?: boolean; children: React.ReactNode }) {
  return (
    <li className="panel p-5">
      <div className="flex items-center gap-3">
        <span className="step-dot num" style={done ? { color: "var(--up)", borderColor: "rgba(74,222,128,.45)" } : undefined}>{done ? "✓" : n}</span>
        <h2 className="h3">{title}</h2>
      </div>
      <div className="mt-3 space-y-3 text-sm">{children}</div>
    </li>
  );
}

export default async function Run() {
  const user = await currentUser();
  const owner = Boolean(user?.profile.is_owner);
  const tokens = user ? await listWorkerTokens(user.id) : [];
  const online = tokens.some((t) => isOnline(t.last_seen_at));
  const ready = Boolean(user) && (owner || online);
  return (
    <div className="page col space-y-6">
      <header className="space-y-3">
        <div className="eyebrow">~/run it</div>
        <h1 className="h1">your computer, your claude<span className="acc">.</span></h1>
        <p className="prose">
          This site queues a job and shows its progress. The research runs on your machine with your own Claude login,
          which never leaves it. Nobody else&apos;s plan is used.
        </p>
      </header>

      {ready && (
        <div className="panel flex flex-wrap items-center gap-3 p-5" style={{ borderColor: "rgba(224,112,42,.45)" }}>
          <span className="text-sm"><span className="up">●</span> {owner ? "Signed in as the owner. Start your local worker, then pick a job." : "Your computer is connected. Pick a job."}</span>
          <span className="ml-auto flex gap-3">
            <Link className="btn" href="/screen/new">free screen</Link>
            <Link className="btn btn-primary" href="/research/new">research a ticker</Link>
          </span>
        </div>
      )}

      <ol className="space-y-3">
        <Step n={1} title="Sign in" done={Boolean(user)}>
          {user ? <p className="muted">Signed in as {user.profile.display_name || user.email}.</p> : (
            <>
              <p className="muted">Reading is open to everyone. Signing in lets you queue runs that only you can see.</p>
              <Link className="btn btn-primary" href="/login?next=/try">sign in with GitHub</Link>
            </>
          )}
        </Step>
        {owner ? (
          <Step n={2} title="Start your local worker" done={false}>
            <p className="muted">Owner jobs go to your own worker.</p>
            <CodeBlock code="python worker/worker.py --runner local" />
          </Step>
        ) : (
          <>
            <Step n={2} title="Install the engine" done={online}>
              <p className="muted">
                Needs Python 3.11 or newer, <a href="https://pipx.pypa.io" target="_blank" rel="noreferrer noopener">pipx</a> and{" "}
                <a href="https://git-scm.com" target="_blank" rel="noreferrer noopener">git</a>. AI research also needs{" "}
                <a href="https://claude.com/claude-code" target="_blank" rel="noreferrer noopener">Claude Code</a>, signed in to your plan. The free screen does not.
              </p>
              <CodeBlock label="in a terminal" code={INSTALL_CMD} />
            </Step>
            <Step n={3} title="Connect your computer" done={online}>
              {user ? <TokenPanel /> : <p className="muted">Sign in first. This step then gives you the command to paste.</p>}
              {tokens.length > 0 && (
                <div className="scroll-x">
                  <table className="tbl text-sm">
                    <thead><tr><th>computer</th><th>created</th><th>last seen</th><th></th></tr></thead>
                    <tbody>{tokens.map((t) => (
                      <tr key={t.id}>
                        <td>{isOnline(t.last_seen_at) && <span className="up">● </span>}{t.label}</td>
                        <td className="muted">{ago(t.created_at)}</td>
                        <td className="muted">{t.last_seen_at ? ago(t.last_seen_at) : "never"}</td>
                        <td className="r"><form action={revokeWorkerToken.bind(null, t.id)}><button className="btn btn-sm">revoke</button></form></td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              )}
            </Step>
          </>
        )}
        <Step n={owner ? 3 : 4} title="Start a run">
          <p className="muted">Begin with a free screen to test the connection. Then research one ticker. Results stay private until you publish them.</p>
          <div className="flex flex-wrap gap-3">
            <Link className="btn" href="/screen/new">free screen</Link>
            <Link className="btn" href="/research/new">research a ticker</Link>
          </div>
        </Step>
      </ol>

      <section className="panel p-5 text-sm">
        <h2 className="h3">What a run costs</h2>
        <p className="mt-2 muted">
          The site is free. AI runs count against your own Claude plan limits. A quick pitch is roughly $10 to $15 of
          usage at API prices, which can take most of a Pro plan&apos;s 5-hour window. The engine pauses at the limit and
          resumes. If your plan has paid extra usage switched on, it pauses before spending it.
        </p>
      </section>
      <section className="panel space-y-3 p-5 text-sm">
        <h2 className="h3">Command line only</h2>
        <p className="muted">No account and no website needed.</p>
        <CodeBlock code={`autopitch screen --tickers CROX,DECK,ONON\nautopitch research CROX --profile quick`} />
        <p className="muted">All options are in the <a href={REPO_URL} target="_blank" rel="noreferrer noopener">repository</a>.</p>
      </section>
    </div>
  );
}
