"use client";

import { useActionState, useState } from "react";
import { createScreenRun } from "@/lib/actions";
import { MANDATES, PROFILES, SECTORS } from "@/lib/options";
import RunnerFields from "@/components/runner-fields";

export default function ScreenForm({ isOwner }: { isOwner: boolean }) {
  const [state, action, pending] = useActionState(createScreenRun, {});
  const [mode, setMode] = useState<"screen" | "rank">("screen");
  const [experiments, setExperiments] = useState(3);
  return (
    <form action={action} className="panel space-y-4 p-5">
      <div className="flex gap-4">
        <label className="flex gap-2"><input type="radio" name="mode" value="screen" checked={mode === "screen"} onChange={() => setMode("screen")} /> Screen only (free)</label>
        <label className="flex gap-2"><input type="radio" name="mode" value="rank" checked={mode === "rank"} onChange={() => setMode("rank")} /> Screen, research and rank (AI)</label>
      </div>
      <div>
        <label className="label" htmlFor="tickers">Universe: tickers</label>
        <textarea id="tickers" name="tickers" rows={4} className="input num uppercase" placeholder="CROX, DECK, ONON, SKX, NKE …" />
        <p className="mt-1 text-xs muted">Paste up to 150 tickers, or leave empty and filter below.</p>
      </div>
      <div>
        <span className="label">…or filter all US 10-K filers</span>
        <div className="flex flex-wrap gap-4">
          {Object.entries(SECTORS).map(([k, v]) => (
            <label key={k} className="flex gap-2"><input type="checkbox" name="sectors" value={k} /> {v}</label>
          ))}
        </div>
        <div className="mt-2 flex gap-3">
          <label className="text-sm">Market cap from $<input name="cap_min" type="number" step="0.1" min="0" className="input num inline w-20" placeholder="1" />B</label>
          <label className="text-sm">to $<input name="cap_max" type="number" step="0.1" min="0" className="input num inline w-20" placeholder="30" />B</label>
        </div>
      </div>
      <div>
        <label className="label" htmlFor="mandate">Mandate</label>
        <select id="mandate" name="mandate" className="input" defaultValue="general">
          {Object.entries(MANDATES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      {mode === "rank" && (
        <>
          <div className="flex gap-4">
            <label className="text-sm">Ideas to research <input name="experiments" type="number" min={1} max={10} value={experiments}
              onChange={(e) => setExperiments(Number(e.target.value))} className="input num inline w-20" /></label>
            <label className="text-sm">Depth <select name="profile" className="input inline w-auto" defaultValue="quick">
              <option value="quick">{PROFILES.quick.label}</option><option value="standard">{PROFILES.standard.label}</option>
            </select></label>
          </div>
          <RunnerFields isOwner={isOwner} defaultBudget={Math.min(400, PROFILES.quick.defaultBudget * experiments + 10)} />
        </>
      )}
      {mode === "screen" && <p className="text-xs muted">The screen runs on your computer when the worker is on. It uses no AI.</p>}
      {state?.error && <p className="down">{state.error}</p>}
      <button className="btn btn-primary btn-lg" disabled={pending}>{pending ? "Queuing…" : mode === "rank" ? "Start ranking" : "Run free screen"}</button>
    </form>
  );
}
