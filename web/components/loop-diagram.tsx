const STEPS = [
  ["Research", "Agents read filings, calls, consensus, positioning and alternative data. Every page is cached."],
  ["Propose", "Independent agents argue for longs and shorts. Already-public theses are demoted."],
  ["Gate", "Code recomputes market cap, the consensus bridge, the model and the scenarios."],
  ["Fact-check", "A separate model reopens each cited source and rules on every claim."],
  ["Red team", "An adversary researches against the pitch and names the question that would kill it."],
  ["Revise", "The writer answers with new evidence, or concedes and withdraws."],
  ["Keep or discard", "A judge compares the new version with the old one. Only an improvement survives."],
] as const;

export default function LoopDiagram() {
  return (
    <div>
      <ol className="loop grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {STEPS.map(([name, text], i) => (
          <li key={name} className="panel step p-4" style={{ ["--i" as string]: i }}>
            <div className="flex items-center gap-2.5">
              <span className="step-dot num">{i + 1}</span>
              <span className="h3">{name}</span>
            </div>
            <p className="mt-2 text-[13.5px] muted">{text}</p>
          </li>
        ))}
        <li className="flex items-center justify-center rounded-[14px] border border-dashed p-4 text-center text-[13.5px] muted" style={{ borderColor: "var(--line-2)" }}>
          Then it loops back to step 3 until the budget is spent or revisions stop helping.
        </li>
      </ol>
    </div>
  );
}
