import Link from "next/link";
import { currentUser } from "@/lib/supabase";
import WorkerBanner from "@/components/worker-banner";
import JobSwitch from "@/components/job-switch";
import ScreenForm from "./form";

export default async function NewScreen() {
  const user = await currentUser();
  return (
    <div className="page col space-y-5">
      <JobSwitch current="screen" />
      <h1 className="h2">Screen and rank a universe</h1>
      <p className="muted">
        <b>Screen</b> is free and uses no AI: for every name it scores how live and under-resolved the debate is
        (estimate and target dispersion, revisions against price, earnings reactions, non-routine 8-Ks, insider buying,
        coverage, valuation extremes) and separately how the evidence leans long or short. Illiquid names are dropped.
        <b> Rank</b> then runs a cheap AI triage and tournament over the screen, researches the top N names, and orders the
        finished ideas head to head.
      </p>
      {user ? (
        <>
          <WorkerBanner userId={user.id} isOwner={Boolean(user.profile.is_owner)} />
          <ScreenForm isOwner={Boolean(user.profile.is_owner)} />
        </>
      ) : (
        <p className="panel p-4"><Link className="link" href="/login?next=/screen/new">Sign in with GitHub</Link> to start a run.</p>
      )}
    </div>
  );
}
