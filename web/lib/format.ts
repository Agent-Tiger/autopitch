export const pct = (x: number | null | undefined, digits = 0) =>
  x === null || x === undefined || Number.isNaN(Number(x)) ? "–" : `${Number(x) >= 0 ? "+" : ""}${(Number(x) * 100).toFixed(digits)}%`;

export const usd = (x: number | null | undefined, digits = 2) =>
  x === null || x === undefined ? "–" : `$${Number(x).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;

export const bn = (x: number | null | undefined) =>
  x === null || x === undefined ? "–" : `$${(Number(x) / 1e9).toFixed(1)}B`;

export const ago = (iso: string | null | undefined) => {
  if (!iso) return "–";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
};

export function parseCsv(text: string | null | undefined): string[][] {
  if (!text) return [];
  const rows: string[][] = [];
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) continue;
    const out: string[] = [];
    let cur = "", q = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (q) {
        if (ch === '"' && line[i + 1] === '"') { cur += '"'; i++; }
        else if (ch === '"') q = false;
        else cur += ch;
      } else if (ch === '"') q = true;
      else if (ch === ",") { out.push(cur); cur = ""; }
      else cur += ch;
    }
    out.push(cur);
    rows.push(out);
  }
  return rows;
}
