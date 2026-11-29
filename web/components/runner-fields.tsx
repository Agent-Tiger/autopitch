"use client";

import { useState } from "react";
import { CLOUD_WORKER } from "@/lib/options";

/** Where the job runs. Normally on the user's own computer with their own Claude login.
 * If a cloud worker is deployed, an Anthropic API key used for one job is the other option. */
export default function RunnerFields({ isOwner, defaultBudget, freeNote }: { isOwner: boolean; defaultBudget: number; freeNote?: string }) {
  const [runner, setRunner] = useState(isOwner ? "local" : "personal");
  if (!CLOUD_WORKER) return <p className="text-xs muted">Runs on your computer, with your own Claude login.</p>;
  return (
    <fieldset className="space-y-3 rounded-md border p-3" style={{ borderColor: "var(--line)" }}>
      <legend className="px-1 text-sm font-semibold">Where it runs</legend>
      {freeNote && <p className="text-xs muted">{freeNote}</p>}
      <label className="flex gap-2">
        <input type="radio" name="runner" value={isOwner ? "local" : "personal"} checked={runner !== "cloud"} onChange={() => setRunner(isOwner ? "local" : "personal")} />
        <span>My computer (my own Claude login; the worker must be running)</span>
      </label>
      <label className="flex gap-2">
        <input type="radio" name="runner" value="cloud" checked={runner === "cloud"} onChange={() => setRunner("cloud")} />
        <span>Cloud, with my Anthropic API key</span>
      </label>
      {runner === "cloud" && (
        <>
          <div>
            <label className="label" htmlFor="api_key">Anthropic API key</label>
            <input id="api_key" name="api_key" type="password" className="input num" placeholder="sk-ant-…" autoComplete="off" />
            <p className="mt-1 text-xs muted">
              Encrypted before it is stored, used only for this job, and deleted when the job ends. Usage is billed to
              your Anthropic account. Use a key with a spend limit.
            </p>
          </div>
          <div>
            <label className="label" htmlFor="budget">Hard spend cap for this job (USD)</label>
            <input id="budget" name="budget" type="number" min={1} max={400} step={1} defaultValue={defaultBudget} className="input num w-32" />
            <p className="mt-1 text-xs muted">The engine stops making model calls at this amount and keeps whatever it has finished.</p>
          </div>
        </>
      )}
    </fieldset>
  );
}
