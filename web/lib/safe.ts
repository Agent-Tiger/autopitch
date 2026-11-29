// Idea JSON can come from any visitor's worker, so nothing about its shape is assumed.
export type Obj = Record<string, unknown>;
export const O = (x: unknown): Obj => (x && typeof x === "object" && !Array.isArray(x) ? (x as Obj) : {});
export const A = (x: unknown): Obj[] => (Array.isArray(x) ? x.map(O) : []);
export const L = (x: unknown): unknown[] => (Array.isArray(x) ? x : []);
export const S = (x: unknown): string => (typeof x === "string" ? x : typeof x === "number" || typeof x === "boolean" ? String(x) : "");
export const N = (x: unknown): number | null => {
  const n = typeof x === "number" ? x : typeof x === "string" && x.trim() ? Number(x) : NaN;
  return Number.isFinite(n) ? n : null;
};
export const safeUrl = (x: unknown): string | null => (/^https?:\/\//i.test(S(x)) ? S(x) : null);
