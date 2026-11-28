import "./globals.css";
import Link from "next/link";
import type { Metadata } from "next";
import { currentUser } from "@/lib/supabase";
import { signOut } from "@/lib/actions";

export const metadata: Metadata = {
  title: "autopitch: equity research engine",
  description: "Screen a universe for free, research any US-listed stock with gated, fact-checked, red-teamed AI research, and track how the ideas actually do.",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const user = await currentUser().catch(() => null);
  return (
    <html lang="en">
      <body>
        <header className="border-b" style={{ borderColor: "var(--line)" }}>
          <nav className="mx-auto flex max-w-6xl items-center gap-5 px-4 py-3">
            <Link href="/" className="font-bold" style={{ color: "var(--ink)" }}>autopitch</Link>
            <Link href="/">Ideas</Link>
            <Link href="/research/new">Research a ticker</Link>
            <Link href="/screen/new">Screen &amp; rank</Link>
            {user && <Link href="/runs">My runs</Link>}
            <Link href="/methodology">Methodology</Link>
            <span className="ml-auto flex items-center gap-3">
              {user ? (
                <>
                  <span className="muted">{user.profile.display_name || user.email}{user.profile.is_owner ? " · owner" : ""}</span>
                  <form action={signOut}><button className="btn">Sign out</button></form>
                </>
              ) : (
                <Link className="btn" href="/login">Sign in</Link>
              )}
            </span>
          </nav>
        </header>
        <main className="mx-auto max-w-6xl px-4 py-6">{children}</main>
        <footer className="mx-auto max-w-6xl px-4 pb-10 pt-6 text-xs muted">
          AI-generated research from public sources. Not investment advice, not a recommendation to buy or sell any
          security, and not reviewed by a licensed professional. Rankings are provisional. Do not submit this output to
          competitions or courses that ban AI-generated work.
        </footer>
      </body>
    </html>
  );
}
