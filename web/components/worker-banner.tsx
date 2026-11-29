import Link from "next/link";
import { isOnline, listWorkerTokens } from "@/lib/worker-status";

/** Tells a visitor, before they queue a job, whether their computer is listening. */
export default async function WorkerBanner({ userId, isOwner }: { userId: string; isOwner: boolean }) {
  if (isOwner) return <p className="panel p-4 text-sm muted">Runs on your computer. The local worker must be running.</p>;
  const online = (await listWorkerTokens(userId)).some((t) => isOnline(t.last_seen_at));
  return online ? (
    <p className="panel p-4 text-sm"><span className="up">●</span> Your computer is connected. Queued jobs start within a minute.</p>
  ) : (
    <p className="panel p-4 text-sm"><span className="warn">●</span> Your computer is not connected, so a job will wait in the queue.{" "}
      <Link href="/try" className="link">Connect it</Link> (about two minutes). AI runs use your own Claude plan.</p>
  );
}
