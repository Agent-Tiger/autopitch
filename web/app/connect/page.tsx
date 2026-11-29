import Link from "next/link";
import { redirect } from "next/navigation";
import type { Metadata } from "next";
import { currentUser } from "@/lib/supabase";
import { revokeWorkerToken } from "@/lib/actions";
import { isOnline, listWorkerTokens } from "@/lib/worker-status";
import { ago } from "@/lib/format";
import CodeBlock from "@/components/copy";
import { PageHead } from "@/components/ui";
import { INSTALL_CMD } from "@/lib/site";
import TokenPanel from "./panel";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Connect your computer" };

export default async function Connect() {
  const user = await currentUser();
  if (!user) redirect("/login?next=/connect");
  const tokens = await listWorkerTokens(user.id);
  const online = tokens.some((t) => isOnline(t.last_seen_at));
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <PageHead eyebrow="Connect" title="Connect your computer">
        Runs you queue here execute on your machine, with your own Claude login. A token lets your computer see your jobs
        and nobody else&apos;s.
      </PageHead>
      <p className="panel p-4 text-sm">
        {online ? <><span className="up">●</span> Connected. <Link href="/research/new">Research a ticker</Link> or <Link href="/screen/new">run a free screen</Link>.</>
          : <><span className="warn">●</span> No computer connected right now.</>}
      </p>
      {user.profile.is_owner && <p className="panel p-4 text-sm muted">You are the site owner, so your jobs go to your local worker (<code className="num">worker/worker.py --runner local</code>). Tokens here are for testing the visitor path.</p>}
      <section className="panel space-y-3 p-6">
        <h2 className="h3">1 · Install the engine</h2>
        <CodeBlock code={INSTALL_CMD} />
      </section>
      <section className="panel space-y-3 p-6">
        <h2 className="h3">2 · Create a token and connect</h2>
        <TokenPanel />
      </section>
      {tokens.length > 0 && (
        <section className="panel scroll-x p-3">
          <table className="tbl text-sm">
            <thead><tr><th>Computer</th><th>Created</th><th>Last seen</th><th></th></tr></thead>
            <tbody>{tokens.map((t) => (
              <tr key={t.id}>
                <td>{isOnline(t.last_seen_at) && <span className="up">● </span>}{t.label}</td>
                <td className="muted">{ago(t.created_at)}</td>
                <td className="muted">{t.last_seen_at ? ago(t.last_seen_at) : "never"}</td>
                <td className="r"><form action={revokeWorkerToken.bind(null, t.id)}><button className="btn btn-sm">Revoke</button></form></td>
              </tr>
            ))}</tbody>
          </table>
        </section>
      )}
    </div>
  );
}
