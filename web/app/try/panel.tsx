"use client";

import { useActionState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { createWorkerToken } from "@/lib/actions";
import CodeBlock from "@/components/copy";
import { SITE_URL } from "@/lib/site";

export default function TokenPanel() {
  const [state, action, pending] = useActionState(createWorkerToken, {});
  const router = useRouter();
  // Re-check every 15 s so "connected" appears without a reload.
  useEffect(() => {
    const t = setInterval(() => router.refresh(), 15_000);
    return () => clearInterval(t);
  }, [router]);
  const origin = typeof window === "undefined" ? SITE_URL : window.location.origin;
  const site = origin === SITE_URL ? "" : ` --site ${origin}`;
  return (
    <div className="space-y-4">
      <form action={action} className="flex flex-wrap gap-3">
        <input name="label" className="input max-w-xs" placeholder="Name this computer (optional)" maxLength={60} />
        <button className="btn btn-primary" disabled={pending}>{pending ? "Creating…" : "Create a token"}</button>
      </form>
      {state.error && <p className="down text-sm">{state.error}</p>}
      {state.token && (
        <div className="space-y-2">
          <CodeBlock label="Paste into your terminal. Replace the email with your own." code={`autopitch connect --token ${state.token} --contact you@example.com${site}`} />
          <p className="text-sm warn">This token is shown once. After the first run, plain <code className="num">autopitch connect</code> is enough.</p>
          <p className="text-xs faint">The contact is sent only to public data sources such as SEC EDGAR, which asks every client to identify itself.</p>
        </div>
      )}
    </div>
  );
}
