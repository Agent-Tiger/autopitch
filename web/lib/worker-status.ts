import "server-only";
import { supabaseAdmin } from "./supabase";

export const ONLINE_WITHIN_MS = 3 * 60_000;

export async function listWorkerTokens(userId: string) {
  const { data } = await supabaseAdmin().from("worker_tokens").select("id, label, created_at, last_seen_at")
    .eq("user_id", userId).eq("revoked", false).order("created_at", { ascending: false });
  return data ?? [];
}

export const isOnline = (lastSeen: string | null) => Boolean(lastSeen) && Date.now() - new Date(lastSeen!).getTime() < ONLINE_WITHIN_MS;
