import Link from "next/link";
import { pct, usd } from "@/lib/format";
import type { IdeaCardData } from "@/lib/ideas";

export function Side({ direction }: { direction: string }) {
  return <span className={`chip chip-${direction}`}>{direction.toUpperCase()}</span>;
}

export function PageHead({ eyebrow, title, children }: { eyebrow?: string; title: string; children?: React.ReactNode }) {
  return (
    <div className="space-y-3">
      {eyebrow && <div className="eyebrow">{eyebrow}</div>}
      <h1 className="h1">{title}<span className="acc">.</span></h1>
      {children && <div className="prose max-w-2xl">{children}</div>}
    </div>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: React.ReactNode; sub?: React.ReactNode; tone?: "up" | "down" | "warn" }) {
  return (
    <div className="panel p-4">
      <div className="text-xs faint">{label}</div>
      <div className={`num mt-1 text-2xl font-semibold ${tone ?? ""}`}>{value}</div>
      {sub && <div className="mt-0.5 text-xs muted">{sub}</div>}
    </div>
  );
}

export function IdeaCard({ idea, index = 0 }: { idea: IdeaCardData; index?: number }) {
  return (
    <Link href={`/ideas/${idea.id}`} className="panel card-link rise flex h-full flex-col p-5" style={{ ["--i" as string]: Math.min(index, 8) }}>
      <div className="flex items-center gap-2">
        <span className="num text-lg font-bold">{idea.ticker}</span>
        <Side direction={idea.direction} />
        <span className="chip ml-auto">{idea.collection === "showcase" ? "Showcase" : "Community"}</span>
      </div>
      <div className="mt-0.5 truncate text-xs faint">{idea.company}</div>
      <p className="mt-3 line-clamp-4 text-[14px] leading-relaxed">{idea.title}</p>
      <div className="mt-auto pt-4">
        <div className="num flex items-baseline gap-2 text-sm">
          <span>{usd(idea.price)}</span><span className="faint">to</span><span className="font-semibold">{usd(idea.target)}</span>
          {idea.since != null && (
            <span className={`ml-auto ${idea.since >= 0 ? "up" : "down"}`} title="Direction-adjusted move since the pitch date">{pct(idea.since, 1)}</span>
          )}
        </div>
        <div className="mt-3 flex flex-wrap gap-1.5 border-t pt-3" style={{ borderColor: "var(--line)" }}>
          {idea.claims != null && <span className="chip">{idea.supported ?? 0}/{idea.claims} claims verified</span>}
          {idea.severity != null && <span className="chip chip-warn">red team {idea.severity}/10</span>}
          {idea.cited > 0 && <span className="chip">{idea.read ? `${idea.read} sources read` : `${idea.cited} sources cited`}</span>}
        </div>
        <div className="mt-2 text-[11.5px] faint">Priced {idea.as_of}{idea.since != null ? " · coloured figure is the return since pitch" : ""}</div>
      </div>
    </Link>
  );
}
