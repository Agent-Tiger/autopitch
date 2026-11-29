"use client";

import { useEffect, useState } from "react";

export type Tab = { id: string; label: string; content: React.ReactNode };

/** Every panel is rendered on the server; switching only shows and hides. The open tab is kept in the URL hash. */
export default function Tabs({ tabs }: { tabs: Tab[] }) {
  const [open, setOpen] = useState(tabs[0]?.id);
  useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash.slice(1);
      if (tabs.some((t) => t.id === h)) setOpen(h);
    };
    fromHash();
    window.addEventListener("hashchange", fromHash);
    return () => window.removeEventListener("hashchange", fromHash);
  }, [tabs]);
  return (
    <div className="space-y-5">
      <div className="tabs" role="tablist">
        {tabs.map((t) => (
          <button key={t.id} type="button" role="tab" id={`tab-${t.id}`} aria-selected={open === t.id} aria-controls={`panel-${t.id}`}
            className="tab" onClick={() => { setOpen(t.id); window.history.replaceState(null, "", `#${t.id}`); }}>
            {t.label}
          </button>
        ))}
      </div>
      {tabs.map((t) => (
        <div key={t.id} role="tabpanel" id={`panel-${t.id}`} aria-labelledby={`tab-${t.id}`} hidden={open !== t.id} className="space-y-4">
          {t.content}
        </div>
      ))}
    </div>
  );
}
