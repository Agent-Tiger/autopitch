"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { supabaseBrowser } from "@/lib/supabase-browser";

export default function Login() {
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [email, setEmail] = useState("");
  // null until known. The email link is offered only while GitHub sign-in is not switched on.
  const [github, setGithub] = useState<boolean | null>(null);

  useEffect(() => {
    fetch(`${process.env.NEXT_PUBLIC_SUPABASE_URL}/auth/v1/settings`, { headers: { apikey: process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY! } })
      .then((r) => r.json()).then((s) => setGithub(Boolean(s?.external?.github))).catch(() => setGithub(true));
  }, []);

  const redirectTo = () => {
    const next = new URLSearchParams(window.location.search).get("next") || "/try";
    return `${window.location.origin}/auth/callback?next=${encodeURIComponent(next)}`;
  };

  useEffect(() => {
    if (new URLSearchParams(window.location.search).has("error")) setMsg("Sign-in did not finish. Please try again.");
  }, []);

  async function signIn() {
    setBusy(true);
    setMsg(null);
    const { error } = await supabaseBrowser().auth.signInWithOAuth({ provider: "github", options: { redirectTo: redirectTo() } });
    if (error) {
      setMsg(error.message);
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-sm space-y-5 px-6 py-20 text-center">
      <h1 className="h2">Sign in to run your own</h1>
      <p className="muted">Reading the research needs no account. An account lets you queue runs that execute on your computer.</p>
      {github === false ? (
        <form className="panel space-y-3 p-5 text-left" onSubmit={async (e) => {
          e.preventDefault();
          const { error } = await supabaseBrowser().auth.signInWithOtp({ email, options: { emailRedirectTo: redirectTo() } });
          setMsg(error ? error.message : "Check your email for a sign-in link.");
        }}>
          <label className="label" htmlFor="email">Email me a sign-in link</label>
          <input id="email" type="email" required className="input" value={email} onChange={(e) => setEmail(e.target.value)} />
          <button className="btn btn-primary w-full">Send link</button>
        </form>
      ) : (
      <button className="btn btn-primary btn-lg w-full" onClick={signIn} disabled={busy || github === null}>
        <svg width="18" height="18" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z" />
        </svg>
        {busy ? "Opening GitHub…" : "Continue with GitHub"}
      </button>
      )}
      {msg && <p className="text-sm muted" role="status">{msg}</p>}
      <p className="text-xs faint">Your name and email are used only to keep your runs yours. <Link href="/ideas">Keep browsing without signing in</Link>.</p>
    </div>
  );
}
