"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

const SECTIONS = [["overview", "overview"], ["method", "method"], ["results", "results"], ["use", "who it helps"], ["limits", "limits"]] as const;

/** On the write-up, the tabs follow the section being read. Elsewhere they show the current page. */
export default function Nav({ signedIn }: { signedIn: boolean }) {
  const path = usePathname();
  const [section, setSection] = useState("");
  useEffect(() => {
    setSection("");
    if (path !== "/") return;
    const seen = () => {
      let current = "";
      for (const [id] of SECTIONS) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top < window.innerHeight * 0.4) current = id;
      }
      setSection(current);
    };
    seen();
    window.addEventListener("scroll", seen, { passive: true });
    return () => window.removeEventListener("scroll", seen);
  }, [path]);

  const pages: [string, string, (p: string) => boolean][] = [
    ["/ideas", "pitches", (p) => p.startsWith("/ideas")],
    ["/try", "run it", (p) => ["/try", "/research", "/screen"].some((s) => p.startsWith(s))],
    ...(signedIn ? ([["/runs", "my runs", (p: string) => p.startsWith("/runs")]] as [string, string, (p: string) => boolean][]) : []),
  ];
  return (
    <div className="nav-tabs">
      {SECTIONS.map(([id, label]) => (
        <Link key={id} href={`/#${id}`} className={`nav-tab hidden md:block ${path === "/" && section === id ? "active" : ""}`}>~/{label}</Link>
      ))}
      <span className="hidden self-center px-2 md:block" style={{ color: "var(--line-2)" }} aria-hidden="true">|</span>
      {pages.map(([href, label, on]) => (
        <Link key={href} href={href} className={`nav-tab ${on(path) ? "active" : ""}`} aria-current={on(path) ? "page" : undefined}>~/{label}</Link>
      ))}
    </div>
  );
}
