"use client";

import { useActionState, useState } from "react";
import { createResearchRun } from "@/lib/actions";
import { MANDATES, PROFILES, type ProfileKey } from "@/lib/options";
import RunnerFields from "@/components/runner-fields";

export default function ResearchForm({ isOwner, defaultTicker = "" }: { isOwner: boolean; defaultTicker?: string }) {
  const [state, action, pending] = useActionState(createResearchRun, {});
  const [profile, setProfile] = useState<ProfileKey>("quick");
  return (
    <form action={action} className="panel space-y-4 p-5">
      <div>
        <label className="label" htmlFor="ticker">Ticker</label>
        <input id="ticker" name="ticker" className="input num uppercase" placeholder="CROX" defaultValue={defaultTicker} required maxLength={10} autoComplete="off" />
      </div>
      <div>
        <span className="label">Depth</span>
        <div className="space-y-2">
          {(Object.keys(PROFILES) as ProfileKey[]).map((k) => (
            <label key={k} className="flex cursor-pointer gap-2">
              <input type="radio" name="profile" value={k} checked={profile === k} onChange={() => setProfile(k)} />
              <span><span className="font-semibold">{PROFILES[k].label}</span>{" "}
                <span className="muted">· about ${PROFILES[k].estUsd} of API usage</span>
                <span className="block text-xs muted">{PROFILES[k].desc}</span></span>
            </label>
          ))}
        </div>
      </div>
      <div>
        <label className="label" htmlFor="mandate">Mandate</label>
        <select id="mandate" name="mandate" className="input" defaultValue="general">
          {Object.entries(MANDATES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      <RunnerFields isOwner={isOwner} defaultBudget={PROFILES[profile].defaultBudget} />
      {state?.error && <p className="down">{state.error}</p>}
      <button className="btn btn-primary" disabled={pending}>{pending ? "Queuing…" : "Start research"}</button>
    </form>
  );
}
