import "./globals.css";
import Link from "next/link";
import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import { currentUser } from "@/lib/supabase";
import { signOut } from "@/lib/actions";
import { AUTHOR, REPO_URL, SITE_URL } from "@/lib/site";

const sans = Geist({ subsets: ["latin"], variable: "--font-sans" });
const mono = Geist_Mono({ subsets: ["latin"], variable: "--font-mono" });

const description = "An autonomous research analyst that writes stock pitches, then fact-checks and attacks them. Browse real output, or run it on your own computer with your own Claude.";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: "autopitch: equity research that argues with itself", template: "%s · autopitch" },
  description,
  openGraph: { title: "autopitch", description, url: SITE_URL, siteName: "autopitch", type: "website" },
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const user = await currentUser().catch(() => null);
  const links = [
    ["/ideas", "Ideas"], ["/how-it-works", "How it works"], ["/try", "Run it yourself"],
    ...(user ? [["/research/new", "Research"], ["/screen/new", "Screen"], ["/runs", "My runs"], ["/connect", "Connect"]] : []),
  ];
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable}`}>
      <body>
        <header className="site-header">
          <nav className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-5 py-3">
            <Link href="/" className="flex items-center gap-2 text-[17px] font-bold tracking-tight" style={{ color: "var(--ink)" }}>
              <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M20 12a8 8 0 1 1-3-6.25" fill="none" stroke="var(--accent)" strokeWidth="2.6" strokeLinecap="round" />
                <path d="M8 15l3.2-3.4 2.3 2.1L21 6" fill="none" stroke="var(--accent-2)" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              autopitch
            </Link>
            <div className="order-3 flex w-full gap-5 overflow-x-auto md:order-none md:w-auto">
              {links.map(([href, label]) => <Link key={href} href={href} className="nav-link">{label}</Link>)}
            </div>
            <div className="ml-auto flex items-center gap-3">
              {user ? (
                <>
                  <span className="hidden text-sm faint lg:inline">{user.profile.display_name || user.email}{user.profile.is_owner ? " · owner" : ""}</span>
                  <form action={signOut}><button className="btn btn-sm">Sign out</button></form>
                </>
              ) : (
                <>
                  <a className="nav-link hidden sm:inline" href={REPO_URL} target="_blank" rel="noreferrer noopener">GitHub</a>
                  <Link className="btn btn-sm" href="/login">Sign in</Link>
                </>
              )}
            </div>
          </nav>
        </header>
        <main className="mx-auto max-w-6xl px-5 py-10">{children}</main>
        <footer className="mt-16 border-t" style={{ borderColor: "var(--line)" }}>
          <div className="mx-auto flex max-w-6xl flex-col gap-4 px-5 py-8 text-xs faint md:flex-row md:justify-between">
            <p className="max-w-2xl">
              AI-generated research from public sources. Not investment advice, not a recommendation to buy or sell any
              security, and not reviewed by a licensed professional. It can be wrong. Rankings are provisional. Do not
              submit this output to competitions or courses that ban AI-generated work.
            </p>
            <p className="whitespace-nowrap">Built by {AUTHOR} · <a href={REPO_URL} target="_blank" rel="noreferrer noopener">Source on GitHub</a></p>
          </div>
        </footer>
      </body>
    </html>
  );
}
