"use client";

import { useState } from "react";

export default function CodeBlock({ code, label }: { code: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-3">
        <span className="text-xs faint">{label}</span>
        <button type="button" className="btn btn-sm" onClick={async () => {
          try {
            await navigator.clipboard.writeText(code);
            setDone(true);
            setTimeout(() => setDone(false), 1600);
          } catch { /* the text is still selectable */ }
        }}>{done ? "Copied" : "Copy"}</button>
      </div>
      <pre className="code">{code}</pre>
    </div>
  );
}
