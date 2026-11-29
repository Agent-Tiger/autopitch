import Link from "next/link";

export default function JobSwitch({ current }: { current: "research" | "screen" }) {
  return (
    <div className="tabs">
      {([["research", "/research/new", "research one ticker"], ["screen", "/screen/new", "screen many (free) or rank"]] as const).map(([key, href, label]) => (
        <Link key={key} href={href} className="tab" aria-selected={current === key}>{label}</Link>
      ))}
    </div>
  );
}
