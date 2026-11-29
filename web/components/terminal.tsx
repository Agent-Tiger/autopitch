"use client";

import { useEffect, useState } from "react";

const LINES = [
  "reading filings and eight quarters of calls",
  "arguing both sides against consensus",
  "recomputing the model in code",
  "reopening every cited source",
  "attacking its own thesis",
  "keeping the revision only if it is better",
];

/** A one-line prompt that types through the research steps. */
export default function Terminal() {
  const [line, setLine] = useState(0);
  const [chars, setChars] = useState(LINES[0].length);
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const done = chars >= LINES[line].length;
    const t = setTimeout(() => {
      if (done) { setLine((line + 1) % LINES.length); setChars(0); } else setChars(chars + 1);
    }, done ? 1700 : 32);
    return () => clearTimeout(t);
  }, [line, chars]);
  return (
    <div className="terminal" aria-label={`autopitch research: ${LINES.join(", ")}`}>
      <div className="faint"><span className="acc">$</span> autopitch research &lt;ticker&gt;</div>
      <div className="muted" aria-hidden="true">&gt; {LINES[line].slice(0, chars)}<span className="caret" /></div>
    </div>
  );
}
