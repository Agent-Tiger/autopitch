import { NextResponse, type NextRequest } from "next/server";
import { ApiError, handle } from "@/lib/worker-api";
import { O } from "@/lib/safe";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_BODY = 4_000_000;

/** The personal worker's API. Authenticated by a bearer token; no cookies are read. */
export async function POST(request: NextRequest, { params }: { params: Promise<{ action: string }> }) {
  const { action } = await params;
  try {
    const raw = await request.text();
    if (raw.length > MAX_BODY) return NextResponse.json({ error: "request too large" }, { status: 413 });
    let body: unknown;
    try {
      body = raw ? JSON.parse(raw) : {};
    } catch {
      return NextResponse.json({ error: "invalid JSON" }, { status: 400 });
    }
    return NextResponse.json(await handle(action, request.headers.get("authorization"), O(body)));
  } catch (e) {
    if (e instanceof ApiError) return NextResponse.json({ error: e.message }, { status: e.status });
    console.error("worker api", action, e);
    return NextResponse.json({ error: "server error" }, { status: 500 });
  }
}
