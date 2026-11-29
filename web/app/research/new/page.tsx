import Link from "next/link";
import { currentUser } from "@/lib/supabase";
import WorkerBanner from "@/components/worker-banner";
import ResearchForm from "./form";

export default async function NewResearch({ searchParams }: { searchParams: Promise<{ ticker?: string }> }) {
  const { ticker } = await searchParams;
  const user = await currentUser();
  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <h1 className="h2">Research one ticker</h1>
      <p className="muted">
        US-listed companies that file 10-Ks. The agents read the filings, recent quarters, consensus with analyst
        counts, positioning, alternative data, competitors and recent events; then (except for a research file) propose
        long and short theses, build the strongest, and put it through gates, a fact-check and a red team.
      </p>
      {user ? (
        <>
          <WorkerBanner userId={user.id} isOwner={Boolean(user.profile.is_owner)} />
          <ResearchForm isOwner={Boolean(user.profile.is_owner)} defaultTicker={(ticker || "").toUpperCase().slice(0, 10)} />
        </>
      ) : (
        <p className="panel p-4"><Link href="/login?next=/research/new">Sign in with GitHub</Link> to start a run.</p>
      )}
    </div>
  );
}
