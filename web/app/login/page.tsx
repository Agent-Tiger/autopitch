"use client";

import { useState } from "react";
import { supabaseBrowser } from "@/lib/supabase-browser";

export default function Login() {
  const [email, setEmail] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const sb = supabaseBrowser();
  const next = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("next") || "/" : "/";
  const redirectTo = typeof window !== "undefined" ? `${window.location.origin}/auth/callback?next=${encodeURIComponent(next)}` : undefined;

  return (
    <div className="mx-auto max-w-sm space-y-4">
      <h1 className="text-xl font-bold">Sign in</h1>
      {process.env.NEXT_PUBLIC_GITHUB_AUTH === "1" && (
        <button className="btn w-full justify-center" onClick={() => sb.auth.signInWithOAuth({ provider: "github", options: { redirectTo } })}>
          Continue with GitHub
        </button>
      )}
      <form className="panel space-y-3 p-4" onSubmit={async (e) => {
        e.preventDefault();
        const { error } = await sb.auth.signInWithOtp({ email, options: { emailRedirectTo: redirectTo } });
        setMsg(error ? error.message : "Check your email for a sign-in link.");
      }}>
        <label className="label" htmlFor="email">Or email a magic link</label>
        <input id="email" type="email" required className="input" value={email} onChange={(e) => setEmail(e.target.value)} />
        <button className="btn btn-primary">Send link</button>
        {msg && <p className="text-sm muted">{msg}</p>}
      </form>
      <p className="text-xs muted">Browsing published research needs no account. An account is needed to start runs.</p>
    </div>
  );
}
