import "./globals.css";
import Link from "next/link";
import type { Metadata } from "next";
import { Inter, Lora, Space_Mono } from "next/font/google";
import { currentUser } from "@/lib/supabase";
import { signOut } from "@/lib/actions";
import { AUTHOR, CONTACT, REPO_URL, SITE_URL } from "@/lib/site";
import Nav from "@/components/nav";
import ContactIcons from "@/components/contact";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });
const space = Space_Mono({ subsets: ["latin"], weight: ["400", "700"], variable: "--font-space" });
const lora = Lora({ subsets: ["latin"], style: ["italic"], variable: "--font-lora" });

const description = "A research project by Hamza Usman: an AI loop that writes a stock pitch, fact-checks it, attacks it, and keeps only the revisions that improve it. Read the output or run it yourself.";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: "autopitch · an autoresearch loop for equity research", template: "%s · autopitch" },
  description,
  authors: [{ name: AUTHOR, url: CONTACT.site }],
  openGraph: { title: "autopitch", description, url: SITE_URL, siteName: "autopitch", type: "article" },
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const user = await currentUser().catch(() => null);
  return (
    <html lang="en" className={`${inter.variable} ${space.variable} ${lora.variable}`}>
      <body>
        <nav className="nav">
          <div className="nav-inner">
            <Link href="/" className="nav-brand">autopitch<span className="acc">.</span></Link>
            <Nav signedIn={Boolean(user)} />
            <div className="ml-auto pl-2">
              {user ? (
                <form action={signOut}><button className="btn btn-sm" title={`Signed in as ${user.profile.display_name || user.email}${user.profile.is_owner ? " (owner)" : ""}`}>sign out</button></form>
              ) : (
                <Link className="btn btn-sm" href="/login">sign in</Link>
              )}
            </div>
          </div>
        </nav>
        <main>{children}</main>
        <footer className="footer">
          <div className="footer-inner">
            <div className="flex flex-wrap items-center justify-between gap-5">
              <a href={`mailto:${CONTACT.email}`} className="sans text-lg hover:text-[var(--accent)]">say hello →</a>
              <ContactIcons />
            </div>
            <p className="mt-6 text-xs faint">
              AI-generated research from public sources. Not investment advice, not a recommendation to buy or sell any
              security, and not reviewed by a licensed professional. It can be wrong. Do not submit this output to
              competitions or courses that ban AI-generated work.
            </p>
            <p className="mt-3 text-xs faint">
              built by <a className="link" href={CONTACT.site} target="_blank" rel="noreferrer noopener">{AUTHOR.toLowerCase()}</a>
              {" · "}<a className="link" href={REPO_URL} target="_blank" rel="noreferrer noopener">source</a>
            </p>
          </div>
        </footer>
      </body>
    </html>
  );
}
