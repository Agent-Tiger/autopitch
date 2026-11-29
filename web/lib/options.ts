// Choices the forms offer. The server re-validates every value against these lists.

export const PROFILES = {
  notes: { label: "Research file only", desc: "Base research load (filings, 8 quarters, consensus, positioning, alt data, competitors, events, debate map). No thesis.", estUsd: 6, defaultBudget: 15 },
  quick: { label: "Quick pitch", desc: "Research load, long and short theses sampled, one pitch built, fact-checked, red-teamed and revised once.", estUsd: 12, defaultBudget: 25 },
  standard: { label: "Standard", desc: "Full research load, five thesis mandates, two pitches with up to four judged revisions each.", estUsd: 40, defaultBudget: 70 },
  deep: { label: "Deep", desc: "Everything plus a staged deep dive (creative strategist, investigation fronts, synthesis) and successive halving.", estUsd: 110, defaultBudget: 180 },
} as const;
export type ProfileKey = keyof typeof PROFILES;

export const MANDATES = {
  general: "General (no return floor; 3-24 month horizon; market cap ≥ $1B)",
  "long-only": "Long only",
  "bam-2026": "2026 BAM competition rules (≥ $3B, 12 months, 20% floor)",
  "point72-2026": "2026 Point72 case rules (12 months)",
} as const;
export type MandateKey = keyof typeof MANDATES;

export const SECTORS = { tmt: "Technology, media, telecom", industrial: "Industrials", consumer: "Consumer" } as const;

export const LIMITS = { researchPerDay: 5, screenPerDay: 6, rankPerDay: 2, maxScreenTickers: 150, maxRankExperiments: 10, maxBudgetUsd: 400 };

// Set NEXT_PUBLIC_CLOUD_WORKER=1 only after a cloud worker is deployed (docs/deploy.md).
export const CLOUD_WORKER = process.env.NEXT_PUBLIC_CLOUD_WORKER === "1";
export const OWNER_ONLY = "Starting runs is limited to the site owner for now. Published research is open to everyone.";

export const TICKER_RE = /^[A-Z][A-Z0-9.\-]{0,9}$/;
