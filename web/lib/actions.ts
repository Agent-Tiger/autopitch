"use server";

import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";
import { currentUser, supabaseAdmin, supabaseServer } from "./supabase";
import { encryptSecret } from "./crypto";
import { CLOUD_WORKER, OWNER_ONLY, LIMITS, MANDATES, PROFILES, SECTORS, TICKER_RE, type MandateKey, type ProfileKey } from "./options";

type Result = { error?: string };

function parseTickers(raw: string): string[] {
  return Array.from(new Set(raw.toUpperCase().split(/[\s,;]+/).map((t) => t.trim()).filter(Boolean)));
}

async function checkKey(key: string): Promise<string | null> {
  if (!/^sk-ant-[A-Za-z0-9_\-]{20,}$/.test(key)) return "That does not look like an Anthropic API key (sk-ant-...).";
  try {
    const r = await fetch("https://api.anthropic.com/v1/models?limit=1", {
      headers: { "x-api-key": key, "anthropic-version": "2023-06-01" },
      cache: "no-store",
    });
    if (r.status === 401 || r.status === 403) return "Anthropic rejected that API key.";
  } catch {
    return null; // network hiccup: let the worker report a real failure
  }
  return null;
}

async function underDailyLimit(userId: string, kind: "research" | "screen" | "rank"): Promise<boolean> {
  const admin = supabaseAdmin();
  const since = new Date(Date.now() - 86400_000).toISOString();
  const { count } = await admin.from("runs").select("id", { count: "exact", head: true })
    .eq("user_id", userId).eq("kind", kind).gte("created_at", since);
  const cap = kind === "research" ? LIMITS.researchPerDay : kind === "screen" ? LIMITS.screenPerDay : LIMITS.rankPerDay;
  return (count ?? 0) < cap;
}

/** Decide where a job runs and with what credentials. Strangers never get the owner's local worker. */
async function placement(isOwner: boolean, form: FormData, needsModel: boolean) {
  if (!CLOUD_WORKER) {
    // No cloud worker is deployed: only the owner can start runs, and they run on the owner's computer.
    if (!isOwner) return { error: OWNER_ONLY };
    return { runner: "local" as const, backend: needsModel ? ("cli" as const) : ("none" as const), key: null };
  }
  const runner = String(form.get("runner") || (isOwner ? "local" : "cloud"));
  if (!needsModel) return { runner: "cloud" as const, backend: "none" as const, key: null };
  if (runner === "local") {
    if (!isOwner) return { error: "Only the site owner's computer runs jobs on a Claude subscription. Use your own API key." };
    return { runner: "local" as const, backend: "cli" as const, key: null };
  }
  const key = String(form.get("api_key") || "").trim();
  if (!key) return { error: "An Anthropic API key is needed to run AI research in the cloud." };
  const bad = await checkKey(key);
  if (bad) return { error: bad };
  return { runner: "cloud" as const, backend: "api" as const, key };
}

async function insertRun(row: Record<string, unknown>, key: string | null): Promise<string> {
  const admin = supabaseAdmin();
  const { data, error } = await admin.from("runs").insert(row).select("id").single();
  if (error || !data) throw new Error(error?.message || "could not create the run");
  if (key) {
    const { error: e2 } = await admin.from("run_secrets").insert({ run_id: data.id, ciphertext: encryptSecret(key) });
    if (e2) {
      await admin.from("runs").delete().eq("id", data.id);
      throw new Error("could not store the key securely; nothing was queued");
    }
  }
  return data.id as string;
}

export async function createResearchRun(_: Result, form: FormData): Promise<Result> {
  const user = await currentUser();
  if (!user) return { error: "Sign in to start a run." };
  const ticker = String(form.get("ticker") || "").trim().toUpperCase();
  if (!TICKER_RE.test(ticker)) return { error: "Enter a valid US ticker (for example CROX)." };
  const profile = String(form.get("profile") || "quick") as ProfileKey;
  if (!(profile in PROFILES)) return { error: "Unknown profile." };
  const mandate = String(form.get("mandate") || "general") as MandateKey;
  if (!(mandate in MANDATES)) return { error: "Unknown mandate." };
  const budget = Math.min(Number(form.get("budget") || PROFILES[profile].defaultBudget), LIMITS.maxBudgetUsd);
  if (!(budget > 0)) return { error: "Budget must be a positive number of dollars." };
  if (!(await underDailyLimit(user.id, "research"))) return { error: `Daily limit: ${LIMITS.researchPerDay} research runs.` };
  const pl = await placement(Boolean(user.profile.is_owner), form, true);
  if ("error" in pl) return { error: pl.error };
  let id: string;
  try {
    id = await insertRun({
      user_id: user.id, kind: "research", runner: pl.runner, backend: pl.backend,
      params: { ticker, profile, mandate }, title: `${ticker} · ${PROFILES[profile].label}`,
      budget_usd: pl.backend === "api" ? budget : null,
    }, pl.key);
  } catch (e) {
    return { error: (e as Error).message };
  }
  redirect(`/runs/${id}`);
}

export async function createScreenRun(_: Result, form: FormData): Promise<Result> {
  const user = await currentUser();
  if (!user) return { error: "Sign in to start a run." };
  const mode = String(form.get("mode") || "screen");                 // screen (free) | rank (AI)
  const tickers = parseTickers(String(form.get("tickers") || ""));
  const bad = tickers.filter((t) => !TICKER_RE.test(t));
  if (bad.length) return { error: `Not valid tickers: ${bad.slice(0, 5).join(", ")}` };
  const sectors = form.getAll("sectors").map(String).filter((s) => s in SECTORS);
  const capMin = Number(form.get("cap_min") || 0) * 1e9 || null;
  const capMax = Number(form.get("cap_max") || 0) * 1e9 || null;
  const mandate = String(form.get("mandate") || "general") as MandateKey;
  if (!(mandate in MANDATES)) return { error: "Unknown mandate." };
  if (tickers.length > LIMITS.maxScreenTickers) return { error: `At most ${LIMITS.maxScreenTickers} tickers.` };
  if (!tickers.length && !sectors.length && !(user.profile.is_owner))
    return { error: "Paste a ticker list or pick at least one sector." };
  const kind = mode === "rank" ? "rank" : "screen";
  if (!(await underDailyLimit(user.id, kind))) return { error: `Daily limit reached for ${kind} runs.` };
  const pl = await placement(Boolean(user.profile.is_owner), form, kind === "rank");
  if ("error" in pl) return { error: pl.error };
  const experiments = Math.max(1, Math.min(Number(form.get("experiments") || 3), LIMITS.maxRankExperiments));
  const profile = String(form.get("profile") || "quick") as ProfileKey;
  if (kind === "rank" && !(profile in PROFILES && profile !== "notes")) return { error: "Unknown profile." };
  const budget = kind === "rank"
    ? Math.min(Number(form.get("budget") || PROFILES[profile].defaultBudget * experiments), LIMITS.maxBudgetUsd) : null;
  const label = tickers.length ? `${tickers.length} tickers` : sectors.length ? sectors.join("+") : "all US filers";
  let id: string;
  try {
    id = await insertRun({
      user_id: user.id, kind, runner: pl.runner, backend: pl.backend,
      params: { tickers, sectors, cap_min: capMin, cap_max: capMax, mandate, experiments, profile },
      title: kind === "rank" ? `Rank ${experiments} ideas · ${label}` : `Screen · ${label}`,
      budget_usd: pl.backend === "api" ? budget : null,
    }, pl.key);
  } catch (e) {
    return { error: (e as Error).message };
  }
  redirect(`/runs/${id}`);
}

export async function cancelRun(runId: string) {
  const sb = await supabaseServer();
  await sb.from("runs").update({ cancel_requested: true }).eq("id", runId);
  revalidatePath(`/runs/${runId}`);
}

export async function setPublished(ideaId: string, published: boolean) {
  const sb = await supabaseServer();
  await sb.from("ideas").update({ published }).eq("id", ideaId);
  revalidatePath(`/ideas/${ideaId}`);
  revalidatePath("/");
}

export async function signOut() {
  const sb = await supabaseServer();
  await sb.auth.signOut();
  redirect("/");
}
