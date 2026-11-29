import "server-only";
import { createHash, randomBytes } from "node:crypto";
import { supabaseAdmin } from "./supabase";
import { N, O, S, type Obj } from "./safe";
import { TICKER_RE } from "./options";

export const TOKEN_PREFIX = "apw_";
export const hashToken = (token: string) => createHash("sha256").update(token).digest("hex");
export const newToken = () => TOKEN_PREFIX + randomBytes(32).toString("base64url");

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

const LIMITS = { events: 500, eventsPerRun: 20_000, ideasPerRun: 12, ideasPerUser: 300, idea: 1_500_000, screen: 1_000_000, progress: 20_000 };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

type Admin = ReturnType<typeof supabaseAdmin>;

/** The token's user. Updates "last seen", which the site shows as the worker being online. */
async function authenticate(db: Admin, header: string | null): Promise<string> {
  const token = /^Bearer\s+(\S+)$/i.exec(header || "")?.[1] ?? "";
  if (!token.startsWith(TOKEN_PREFIX) || token.length > 100) throw new ApiError(401, "invalid token");
  const { data, error } = await db.from("worker_tokens").update({ last_seen_at: new Date().toISOString() })
    .eq("token_hash", hashToken(token)).eq("revoked", false).select("user_id").maybeSingle();
  if (error) {
    console.error("worker token lookup failed", error.message);
    throw new ApiError(500, "could not check the token");
  }
  if (!data) throw new ApiError(401, "invalid or revoked token");
  return data.user_id as string;
}

/** A running personal job of this user. Nothing else can be written to. */
async function runningRun(db: Admin, userId: string, runId: unknown) {
  const id = S(runId);
  if (!UUID.test(id)) throw new ApiError(400, "bad run id");
  const { data } = await db.from("runs").select("id, status, cancel_requested")
    .eq("id", id).eq("user_id", userId).eq("runner", "personal").maybeSingle();
  if (!data) throw new ApiError(404, "no such run");
  if (data.status !== "running") throw new ApiError(409, `run is ${data.status}`);
  return data;
}

const text = (x: unknown, max: number): string | null => { const s = S(x); return s ? s.slice(0, max) : null; };
const json = (x: unknown): unknown => (x && typeof x === "object" ? x : null);
const size = (x: unknown) => Buffer.byteLength(JSON.stringify(x ?? null));

function progressValues(body: Obj) {
  if (body.progress === undefined) return {};
  const progress = O(body.progress);
  if (size(progress) > LIMITS.progress) return {};
  const cost = Math.min(Math.max(N(progress.cost_usd) ?? 0, 0), 100_000);
  return { progress, cost_usd: cost };
}

/** Only these columns are accepted from a worker; ownership and visibility are set here. */
function cleanIdea(raw: unknown) {
  const r = O(raw);
  const ticker = S(r.ticker).toUpperCase();
  const direction = S(r.direction);
  const price = N(r.price), target = N(r.target_price);
  if (!TICKER_RE.test(ticker)) throw new ApiError(400, "bad ticker");
  if (direction !== "long" && direction !== "short") throw new ApiError(400, "bad direction");
  if (!S(r.idea_key) || price === null || price <= 0 || !json(r.pitch)) throw new ApiError(400, "incomplete idea");
  if (size(r) > LIMITS.idea) throw new ApiError(413, "idea too large");
  const horizon = N(r.horizon_months), rank = N(r.rank);
  const asOf = S(r.as_of);
  return {
    idea_key: S(r.idea_key).slice(0, 40), ticker, direction, price, target_price: target,
    company: text(r.company, 200), title: text(r.title, 600), thesis: text(r.thesis, 3000),
    as_of: /^\d{4}-\d{2}-\d{2}$/.test(asOf) && !Number.isNaN(Date.parse(asOf)) ? asOf : null,
    horizon_months: horizon === null ? null : Math.round(Math.min(Math.max(horizon, 0), 600)),
    rank: rank === null ? null : Math.round(Math.min(Math.max(rank, 0), 100000)),
    mandate: text(r.mandate, 60), memo_md: text(r.memo_md, 400_000), model_csv: text(r.model_csv, 200_000),
    legwork_md: text(r.legwork_md, 100_000), returns: json(r.returns), scenarios: json(r.scenarios),
    catalysts: json(r.catalysts), verify: json(r.verify), red_team: json(r.red_team), gates: json(r.gates),
    sources: json(r.sources), extras: json(r.extras), pitch: json(r.pitch),
  };
}

export async function handle(action: string, authorization: string | null, body: Obj): Promise<Obj> {
  const db = supabaseAdmin();
  const userId = await authenticate(db, authorization);

  if (action === "claim") {
    await db.rpc("requeue_stale");
    const { data, error } = await db.rpc("claim_personal_job", { p_user: userId, p_worker: S(body.worker).slice(0, 120) || "personal" });
    if (error) throw new ApiError(500, "could not claim a job");
    const run = Array.isArray(data) ? data[0] : null;
    return { run: run ? { id: run.id, kind: run.kind, backend: run.backend, title: run.title, params: run.params, budget_usd: run.budget_usd, user_id: run.user_id } : null };
  }

  const run = await runningRun(db, userId, body.run_id);

  if (action === "heartbeat") {
    await db.from("runs").update({ heartbeat_at: new Date().toISOString(), ...progressValues(body) }).eq("id", run.id);
    return { cancel: Boolean(run.cancel_requested) };
  }

  if (action === "events") {
    const lines = (Array.isArray(body.lines) ? body.lines : []).slice(0, LIMITS.events).map((l) => S(l).slice(0, 2000)).filter(Boolean);
    if (!lines.length) return { ok: true };
    const { count } = await db.from("run_events").select("id", { count: "exact", head: true }).eq("run_id", run.id);
    if ((count ?? 0) >= LIMITS.eventsPerRun) return { ok: true, dropped: lines.length };
    const { error } = await db.from("run_events").insert(lines.map((line) => ({ run_id: run.id, line })));
    if (error) throw new ApiError(500, "could not store the log");
    return { ok: true };
  }

  const bundlePath = `${userId}/${run.id}.json`;

  if (action === "upload-url") {
    const { data, error } = await db.storage.from("run-bundles").createSignedUploadUrl(bundlePath, { upsert: true });
    if (error || !data) throw new ApiError(500, "could not create an upload link");
    return { url: data.signedUrl, path: bundlePath };
  }

  if (action === "idea") {
    const idea = cleanIdea(body.idea);
    const { data: existing } = await db.from("ideas").select("idea_key").eq("run_id", run.id);
    const known = (existing ?? []).some((e) => e.idea_key === idea.idea_key);
    if (!known) {
      if ((existing?.length ?? 0) >= LIMITS.ideasPerRun) throw new ApiError(429, "too many ideas for one run");
      const { count } = await db.from("ideas").select("id", { count: "exact", head: true }).eq("user_id", userId);
      if ((count ?? 0) >= LIMITS.ideasPerUser) throw new ApiError(429, "idea limit reached for this account");
    }
    // New ideas start private; a re-upload keeps whatever the user chose.
    const row = { ...idea, run_id: run.id, user_id: userId, collection: "community" };
    const { error } = await db.from("ideas").upsert(row, { onConflict: "run_id,idea_key" });
    if (error) throw new ApiError(400, "could not save the idea");
    return { ok: true };
  }

  if (action === "finish") {
    const status = S(body.status);
    if (!["succeeded", "failed", "cancelled"].includes(status)) throw new ApiError(400, "bad status");
    const screen = O(body.screen);
    const keepScreen = Array.isArray(screen.rows) && screen.rows.length <= 300 && size(screen) <= LIMITS.screen;
    const { error } = await db.from("runs").update({
      status, error: text(body.error, 1000), finished_at: new Date().toISOString(), ...progressValues(body),
      ...(S(body.result_path) === bundlePath ? { result_path: bundlePath } : {}),
      ...(keepScreen ? { screen } : {}),
    }).eq("id", run.id);
    if (error) throw new ApiError(500, "could not record the result");
    return { ok: true };
  }

  throw new ApiError(404, "unknown action");
}
