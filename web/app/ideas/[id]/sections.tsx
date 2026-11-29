import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { parseCsv, pct, usd } from "@/lib/format";
import { A, L, N, O, S, safeUrl, type Obj } from "@/lib/safe";

export function Markdown({ text }: { text: string }) {
  // Images are dropped: ideas can come from any visitor, and a remote image would track readers.
  return <div className="prose-memo"><ReactMarkdown remarkPlugins={[remarkGfm]} components={{ img: () => null }}>{text}</ReactMarkdown></div>;
}

function Card({ title, children, className = "" }: { title?: string; children: React.ReactNode; className?: string }) {
  return (
    <section className={`panel p-5 ${className}`}>
      {title && <h2 className="h3 mb-2">{title}</h2>}
      {children}
    </section>
  );
}

function Bullets({ items }: { items: unknown }) {
  const list = L(items).map(S).filter(Boolean);
  if (!list.length) return null;
  return <ul className="list-disc space-y-2 pl-5 text-sm">{list.map((x, i) => <li key={i}>{x}</li>)}</ul>;
}

const show = (value: unknown, unit: unknown) => {
  const n = N(value);
  const text = n === null ? S(value) : n.toLocaleString("en-US", { maximumFractionDigits: 2 });
  return text ? `${text} ${S(unit)}`.trim() : "–";
};

export function Thesis({ pitch, memo }: { pitch: Obj; memo: string }) {
  const spine = O(pitch.spine);
  const parts = [["What is priced in", spine.what_is_priced_in], ["Why that is wrong", spine.why_it_is_wrong], ["What closes the gap", spine.what_closes_the_gap]] as const;
  return (
    <>
      <div className="grid gap-4 lg:grid-cols-3">
        {parts.filter(([, v]) => S(v)).map(([k, v], i) => (
          <Card key={k}><div className="eyebrow">{i + 1} · {k}</div><p className="mt-2 text-sm">{S(v)}</p></Card>
        ))}
      </div>
      {S(pitch.why_mispricing_exists) && <Card title="Why the market has not seen it"><p className="text-sm">{S(pitch.why_mispricing_exists)}</p></Card>}
      {A(pitch.pillars).map((p, i) => (
        <Card key={i}>
          <div className="flex gap-3">
            <span className="step-dot num shrink-0">{i + 1}</span>
            <div className="min-w-0">
              <h2 className="h3">{S(p.title)}</h2>
              <p className="mt-2 text-sm muted">{S(p.argument)}</p>
              <div className="mt-3 flex flex-wrap gap-1.5">
                {L(p.evidence_type).map(S).map((e) => <span key={e} className="chip">{e}</span>)}
                <span className="chip chip-accent">{A(p.claims).length} claims</span>
              </div>
            </div>
          </div>
        </Card>
      ))}
      {memo && (
        <details className="panel p-5">
          <summary className="h3 cursor-pointer">Read the full memo</summary>
          <div className="mt-4"><Markdown text={memo} /></div>
        </details>
      )}
    </>
  );
}

export function Variant({ pitch }: { pitch: Obj }) {
  const c = O(pitch.consensus), model = O(pitch.model_summary);
  return (
    <>
      {A(pitch.variant_table).length > 0 && (
        <Card title="Where the pitch disagrees with consensus">
          <div className="scroll-x">
            <table className="tbl text-sm">
              <thead><tr><th>Metric</th><th>Period</th><th className="r">Consensus</th><th className="r">This pitch</th><th className="r">Gap</th><th>Driver</th></tr></thead>
              <tbody>{A(pitch.variant_table).map((r, i) => {
                const d = N(r.delta_pct);
                return (
                  <tr key={i}>
                    <td className="font-semibold">{S(r.metric)}</td><td className="whitespace-nowrap">{S(r.period)}</td>
                    <td className="r num whitespace-nowrap">{show(r.consensus, r.unit)}</td>
                    <td className="r num whitespace-nowrap">{show(r.ours, r.unit)}</td>
                    <td className={`r num ${d === null ? "" : d >= 0 ? "up" : "down"}`}>{d === null ? "–" : `${d >= 0 ? "+" : ""}${d.toFixed(1)}%`}</td>
                    <td className="min-w-64 text-xs muted">{S(r.driver)}</td>
                  </tr>
                );
              })}</tbody>
            </table>
          </div>
        </Card>
      )}
      {S(c.narrative) && <Card title="What consensus believes"><p className="text-sm">{S(c.narrative)}</p>{S(c.how_derived) && <p className="mt-3 text-xs faint">{S(c.how_derived)}</p>}</Card>}
      {A(c.items).length > 0 && (
        <Card title="Consensus figures used">
          <div className="scroll-x"><table className="tbl text-sm"><tbody>{A(c.items).map((r, i) => (
            <tr key={i}><td className="font-semibold">{S(r.metric)}</td><td className="r num">{show(r.value, r.unit)}</td>
              <td className="text-xs muted">{S(r.note)}{N(r.n_analysts) !== null ? ` · ${N(r.n_analysts)} analysts` : ""}</td></tr>
          ))}</tbody></table></div>
        </Card>
      )}
      {A(model.decomposition).length > 0 && (
        <Card title="What drives the number">
          <div className="scroll-x"><table className="tbl text-sm"><tbody>{A(model.decomposition).map((r, i) => (
            <tr key={i}><td>{S(r.component)}</td><td className="r num whitespace-nowrap">{show(r.value, r.unit)}</td><td className="text-xs muted">{S(r.basis)}</td></tr>
          ))}</tbody></table></div>
          {S(model.note) && <p className="mt-3 text-sm muted">{S(model.note)}</p>}
        </Card>
      )}
    </>
  );
}

function ScenarioBar({ price, scenarios, direction }: { price: number; scenarios: Obj; direction: string }) {
  const points = ["bear", "base", "bull"].map((k) => ({ k, price: N(O(scenarios[k]).price), p: N(O(scenarios[k]).probability) }))
    .filter((s): s is { k: string; price: number; p: number | null } => s.price !== null).sort((a, b) => a.price - b.price);
  if (!points.length || !price) return null;
  const all = points.map((s) => s.price).concat(price);
  const lo = Math.min(...all) * 0.9, hi = Math.max(...all) * 1.1;
  const x = (v: number) => `${((v - lo) / (hi - lo)) * 100}%`;
  const ret = (v: number) => (direction === "long" ? v / price - 1 : 1 - v / price);
  return (
    <div className="scroll-x">
      <div className="relative mx-10 mt-2 h-28 min-w-[520px]" role="img" aria-label={`Current price ${usd(price)}; ${points.map((s) => `${s.k} ${usd(s.price)}`).join(", ")}`}>
        <div className="absolute inset-x-0 top-12 h-1 rounded-full" style={{ background: "var(--line-2)" }} />
        <div className="absolute top-8 h-9 w-0.5 -translate-x-1/2" style={{ left: x(price), background: "var(--ink)" }} />
        <div className="num absolute top-[76px] -translate-x-1/2 whitespace-nowrap text-xs" style={{ left: x(price) }}>now {usd(price)}</div>
        {points.map((s) => (
          <div key={s.k} className="absolute top-0 -translate-x-1/2 whitespace-nowrap text-center" style={{ left: x(s.price) }}>
            <div className="text-xs font-semibold">{s.k}{s.p !== null ? ` · ${(s.p * 100).toFixed(0)}%` : ""}</div>
            <div className="mx-auto mt-5 h-4 w-4 rounded-full border-2" style={{ background: ret(s.price) >= 0 ? "var(--up)" : "var(--down)", borderColor: "var(--panel)" }} />
            <div className="num mt-1 text-xs muted">{usd(s.price)} ({pct(ret(s.price))})</div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function Scenarios({ pitch, scenarios, price, direction }: { pitch: Obj; scenarios: Obj; price: number; direction: string }) {
  const full = O(pitch.scenarios), val = O(pitch.valuation);
  return (
    <>
      <Card title="Price paths and the odds assigned">
        <ScenarioBar price={price} scenarios={scenarios} direction={direction} />
        <p className="mt-2 text-xs faint">Bear, base and bull describe the stock price. For a short, the price &ldquo;bull&rdquo; case is the one that pays.</p>
      </Card>
      <div className="grid gap-4 lg:grid-cols-3">
        {["bear", "base", "bull"].map((k) => {
          const s = O(full[k]);
          return S(s.narrative) ? (
            <Card key={k}>
              <div className="flex items-baseline justify-between"><h2 className="h3 capitalize">{k}</h2><span className="num">{usd(N(s.price))}</span></div>
              <p className="mt-2 text-sm">{S(s.narrative)}</p>
              {S(s.key_assumptions) && <p className="mt-3 text-xs faint">{S(s.key_assumptions)}</p>}
            </Card>
          ) : null;
        })}
      </div>
      {S(val.method) && (
        <Card title="Valuation">
          <div className="space-y-2 text-sm">
            {[val.method, val.why_this_method, val.target_math, val.reverse_dcf, val.multiple_context].map(S).filter(Boolean).map((t, i) => <p key={i} className={i ? "muted" : ""}>{t}</p>)}
          </div>
        </Card>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        {L(pitch.what_you_need_to_believe).length > 0 && <Card title="What you need to believe"><Bullets items={pitch.what_you_need_to_believe} /></Card>}
        {A(pitch.falsifiers).length > 0 && (
          <Card title="What would prove it wrong">
            <ul className="space-y-3 text-sm">{A(pitch.falsifiers).map((f, i) => (
              <li key={i}><div className="font-semibold">{S(f.statement)}</div><div className="muted">{S(f.threshold)}</div><div className="num text-xs faint">{S(f.when)}</div></li>
            ))}</ul>
          </Card>
        )}
      </div>
    </>
  );
}

export function Model({ csv, pitch }: { csv: string; pitch: Obj }) {
  const rows = parseCsv(csv);
  const m = O(pitch.model_summary);
  return (
    <>
      {rows.length > 1 ? (
        <Card title="Model">
          <div className="scroll-x"><table className="tbl num text-xs">
            <thead><tr>{rows[0].map((h, i) => <th key={i} className={i && i < rows[0].length - 1 ? "r" : ""}>{h.replaceAll("_", " ")}</th>)}</tr></thead>
            <tbody>{rows.slice(1).map((row, i) => (
              <tr key={i}>{row.map((c, j) => <td key={j} className={j && j < row.length - 1 ? "r" : j ? "min-w-72 faint" : "min-w-48"}>{c}</td>)}</tr>
            ))}</tbody>
          </table></div>
        </Card>
      ) : <Card><p className="muted">No model was saved for this idea.</p></Card>}
      {L(m.sensitivities).length > 0 && <Card title="Sensitivities"><Bullets items={m.sensitivities} /></Card>}
    </>
  );
}

export function Catalysts({ pitch, catalysts }: { pitch: Obj; catalysts: unknown }) {
  const detail = A(pitch.catalysts).length ? A(pitch.catalysts) : A(catalysts);
  if (!detail.length) return <Card><p className="muted">No catalysts recorded.</p></Card>;
  return (
    <Card title="Dated events that test the thesis">
      <ol className="mt-2 space-y-5 border-l pl-5" style={{ borderColor: "var(--line-2)" }}>
        {[...detail].sort((a, b) => S(a.date).localeCompare(S(b.date))).map((c, i) => (
          <li key={i} className="relative">
            <span className="absolute -left-[26px] top-1.5 h-3 w-3 rounded-full" style={{ background: c.hard ? "var(--accent)" : "var(--line-2)" }} />
            <div className="flex flex-wrap items-center gap-2"><span className="num text-sm font-semibold">{S(c.date)}</span><span className="chip">{c.hard ? "hard date" : "soft date"}</span></div>
            <div className="mt-1 text-sm">{S(c.event)}</div>
            {S(c.what_we_expect) && <div className="mt-1 text-sm muted">Expected: {S(c.what_we_expect)}</div>}
            {S(c.tests) && <div className="mt-1 text-xs faint">Tests: {S(c.tests)}</div>}
          </li>
        ))}
      </ol>
    </Card>
  );
}

export function RedTeam({ summary, attack, pitch }: { summary: Obj; attack: Obj; pitch: Obj }) {
  const severity = N(summary.severity) ?? N(attack.severity);
  const kill = typeof attack.kill_shot === "object" ? S(O(attack.kill_shot).question) : S(attack.kill_shot);
  const killText = S(summary.kill_shot) || kill || S(attack.what_would_kill_it);
  const texts = [["Is this really different from consensus?", attack.is_it_actually_consensus], ["Base-rate objection", attack.base_rate_objection]] as const;
  return (
    <>
      <Card>
        <div className="flex flex-wrap items-center gap-4">
          <div><div className="text-xs faint">Severity, higher is worse</div><div className="num text-3xl font-semibold warn">{severity ?? "–"}<span className="text-base faint">/10</span></div></div>
          <div className="h-2 min-w-40 flex-1 overflow-hidden rounded-full" style={{ background: "var(--line)" }}><div className="h-full rounded-full" style={{ width: `${(severity ?? 0) * 10}%`, background: "var(--warn)" }} /></div>
        </div>
        <p className="mt-3">{S(summary.one_line) || S(attack.one_line)}</p>
        {killText && <p className="mt-3 text-sm"><span className="font-semibold down">What would kill it: </span>{killText}</p>}
      </Card>
      {L(attack.strongest_counterarguments).length > 0 && <Card title="Strongest counter-arguments"><Bullets items={attack.strongest_counterarguments} /></Card>}
      {A(attack.contradicting_evidence).length > 0 && (
        <Card title="Evidence the red team found against the pitch">
          <ul className="space-y-3 text-sm">{A(attack.contradicting_evidence).map((e, i) => (
            <li key={i}><div>{S(e.finding)}</div><div className="muted">{S(e.how_it_damages_the_thesis)}</div></li>
          ))}</ul>
        </Card>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        {texts.filter(([, v]) => S(v)).map(([k, v]) => <Card key={k} title={k}><p className="text-sm">{S(v)}</p></Card>)}
        {A(attack.weakest_claims).length > 0 && (
          <Card title="Weakest claims"><ul className="space-y-3 text-sm">{A(attack.weakest_claims).map((w, i) => <li key={i}><div>{S(w.claim)}</div><div className="muted">{S(w.why)}</div></li>)}</ul></Card>
        )}
        {L(attack.unanswerable_questions).length > 0 && <Card title="Questions the pitch cannot answer yet"><Bullets items={attack.unanswerable_questions} /></Card>}
      </div>
      {A(pitch.risks).length > 0 && (
        <Card title="The writer's risk register">
          <div className="scroll-x"><table className="tbl text-sm"><thead><tr><th>Risk</th><th>Answer</th><th>Watch</th><th>Severity</th></tr></thead>
            <tbody>{A(pitch.risks).map((r, i) => (
              <tr key={i}><td className="min-w-64">{S(r.risk)}</td><td className="min-w-64 muted">{S(r.mitigant)}</td><td className="min-w-48 text-xs muted">{S(r.monitorable)}</td><td><span className="chip">{S(r.severity)}</span></td></tr>
            ))}</tbody></table></div>
        </Card>
      )}
    </>
  );
}

const VERDICT: Record<string, string> = { SUPPORTED: "chip-long", PARTIAL: "chip-warn" };

export function FactCheck({ verify, claims, pitch, sources }: { verify: Obj; claims: Obj[]; pitch: Obj; sources: Obj[] }) {
  const total = N(verify.n_claims) ?? 0;
  const bars = [["Supported", N(verify.n_supported) ?? 0, "var(--up)"], ["Partial", N(verify.n_partial) ?? 0, "var(--warn)"], ["Struck", N(verify.n_struck) ?? 0, "var(--down)"]] as const;
  const link = new Map(sources.map((s) => [S(s.id), safeUrl(s.url)]));
  // Without a saved verdict list, show the claims themselves.
  const list = claims.length ? claims : A(pitch.pillars).flatMap((p) => A(p.claims));
  return (
    <>
      <Card title={total ? `${total} claims checked against their sources` : "Claims"}>
        {total > 0 && (
          <>
            <div className="mt-2 flex h-2.5 overflow-hidden rounded-full" style={{ background: "var(--line)" }}>
              {bars.map(([k, n, c]) => <div key={k} style={{ width: `${(n / total) * 100}%`, background: c }} />)}
            </div>
            <div className="mt-2 flex flex-wrap gap-5 text-sm">{bars.map(([k, n, c]) => <span key={k}><span style={{ color: c }}>●</span> <span className="num">{n}</span> {k.toLowerCase()}</span>)}</div>
          </>
        )}
        <p className="mt-3 text-xs muted">
          A separate model reopens each cited source and rules on the claim. &ldquo;Partial&rdquo; is common for estimates: the source
          supports the inputs, not the forecast. It is still a model checking a model, so verify anything you would act on.
        </p>
      </Card>
      {list.map((c, i) => (
        <details key={i} className="panel p-4">
          <summary className="flex cursor-pointer items-start gap-3">
            {S(c.verdict) && <span className={`chip mt-0.5 shrink-0 ${VERDICT[S(c.verdict)] ?? "chip-short"}`}>{S(c.verdict).toLowerCase()}</span>}
            <span className="min-w-0 text-sm">{S(c.statement)}</span>
          </summary>
          <div className="mt-3 space-y-2 pl-1">
            {S(c.quote) && <blockquote className="quote">{S(c.quote)}</blockquote>}
            {S(c.reason) && <p className="text-sm muted">Checker: {S(c.reason)}</p>}
            <div className="flex flex-wrap gap-2 text-xs faint">
              {S(c.kind) && <span className="chip">{S(c.kind)}</span>}
              {L(c.source_ids).map(S).map((id) => (link.get(id) ? <a key={id} className="num" href={link.get(id)!} target="_blank" rel="noreferrer noopener nofollow">source {id.slice(0, 6)}</a> : <span key={id} className="num">source {id.slice(0, 6)}</span>))}
            </div>
          </div>
        </details>
      ))}
    </>
  );
}

export function Sources({ sources }: { sources: Obj[] }) {
  const linked = sources.some((s) => safeUrl(s.url) || S(s.title));
  return (
    <Card title={`${sources.length} sources cited in the accepted pitch`}>
      {!linked && <p className="mb-3 text-sm muted">This archived run is listed by source fingerprint. Each claim on the Fact-check tab shows the quoted passage it relies on.</p>}
      <ul className={linked ? "space-y-2 text-sm" : "flex flex-wrap gap-2"}>
        {sources.map((s, i) => {
          const url = safeUrl(s.url);
          if (!linked) return <li key={i} className="chip num">{S(s.id)}</li>;
          return (
            <li key={i} className="flex flex-wrap items-baseline gap-2">
              <span className="num text-xs faint">{S(s.id)}</span>
              {S(s.kind) && <span className="chip">{S(s.kind)}</span>}
              {url ? <a className="min-w-0 break-all" href={url} target="_blank" rel="noreferrer noopener nofollow">{S(s.title) || url}</a> : <span>{S(s.title)}</span>}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

export function Legwork({ pitch, legwork }: { pitch: Obj; legwork: string }) {
  return (
    <>
      {A(pitch.original_evidence).length > 0 && (
        <Card title="Evidence the research built itself">
          <ul className="space-y-4 text-sm">{A(pitch.original_evidence).map((e, i) => (
            <li key={i}><div>{S(e.description)}</div>{S(e.method) && <div className="mt-1 text-xs faint">Method: {S(e.method)}</div>}</li>
          ))}</ul>
        </Card>
      )}
      <Card title="What only a human can find out">
        <p className="mb-3 text-sm muted">The engine never contacts anyone. These are the calls to make next.</p>
        {legwork ? <Markdown text={legwork} /> : (
          <ul className="space-y-3 text-sm">{A(pitch.legwork_residual).map((l, i) => (
            <li key={i}><div className="font-semibold">{S(l.variable)}</div><div className="muted">{S(l.who_sees_it_first)}: {S(l.question)}</div></li>
          ))}</ul>
        )}
      </Card>
    </>
  );
}
