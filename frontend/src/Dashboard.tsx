// Dashboard: what shows without asking anything. Key metric cards and the net income waterfall.
// Clicking a card or bar highlights the income statement row holding that number in the PDF on the right.
//
// The selected item survives changing documents: viewing FY2025's "Income taxes" and switching to FY2024
// selects the same bar in FY2024 and highlights its row (comparing one item across two years).
// Fetched summaries are stored per document (and processing time) and not fetched again.
//
// Phase 9: only the selected folder's documents are shown. The parent (App) polls the document list and passes it down.
// Amounts are shown like $7.0B based on the unit the server sent (AMAT millions, Lam thousands of dollars).
import { useEffect, useState } from "react";
import type { Bar, Doc, Source, Summary } from "./api";
import { docLabel, formatMoney, formatValue, getSummary, unitName } from "./api";
import { Waterfall } from "./Waterfall";

type Props = {
  companyId: string;
  docs: Doc[];
  onShow: (source: Source) => void;
  onWhy: (question: string) => void;
};

/** A reprocessed document may have different numbers: the processing time goes into the key too */
const cacheKey = (d: Doc) => `${d.doc_id}@${d.updated_at}`;

/** A key pointing at a bar regardless of document. The starting and ending net income share an item, so they are told apart by position. */
function barKey(bar: Bar, index: number, bars: Bar[]): string {
  if (bar.kind !== "total") return bar.item;
  return index === 0 ? "start" : index === bars.length - 1 ? "end" : bar.item;
}

export function Dashboard({ companyId, docs, onShow, onWhy }: Props) {
  const [docIds, setDocIds] = useState<Record<string, string>>({}); // selected document per folder
  const [summaries, setSummaries] = useState<Record<string, Summary>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  // The dashboard shows only audited full years (10-K), only finished ones. Newest first (decision 062).
  // When a 10-K becomes ready in a folder that only had 10-Qs, polling passes down the new list and the dashboard appears by itself.
  const reports = docs.filter((d) => d.doc_type === "10-K" && d.status === "ready")
    .sort((a, b) => (b.fiscal_year ?? 0) - (a.fiscal_year ?? 0));
  const quarterOnly = docs.some((d) => d.doc_type === "10-Q" && d.status === "ready");
  const doc = reports.find((d) => d.doc_id === docIds[companyId]) ?? reports[0];
  const docId = doc?.doc_id ?? null;
  const key = doc ? cacheKey(doc) : null;

  /** Show this summary's selected bar in the PDF. Called only from events and response handling
      (changing the parent's state during render makes React warn). */
  const showSelected = (s: Summary, key: string | null) => {
    const bars = s.waterfall.bars;
    const bar = bars.find((b, i) => barKey(b, i, bars) === key);
    if (bar) onShow(bar.source);
  };

  useEffect(() => {
    if (!docId || !key || summaries[key] || errors[key]) return; // documents already fetched are not fetched again
    let cancelled = false; // when documents switch quickly, a late old response must not overwrite the new screen
    getSummary(docId)
      .then((s) => {
        if (cancelled) return;
        setSummaries((prev) => ({ ...prev, [key]: s }));
        showSelected(s, selectedKey); // even a newly fetched document shows the selected item at once
      })
      .catch((e) => !cancelled && setErrors((prev) => ({ ...prev, [key]: e instanceof Error ? e.message : String(e) })));
    return () => {
      cancelled = true;
    };
    // Must not refetch whenever showSelected/selectedKey change: fetch only when the document changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId, key, summaries, errors]);

  const summary = key ? summaries[key] : undefined;
  const bars = summary?.waterfall.bars ?? [];
  const selectedIndex = bars.findIndex((b, i) => barKey(b, i, bars) === selectedKey);
  const bar = selectedIndex >= 0 ? bars[selectedIndex] : null;

  if (!doc) {
    const processing = docs.some((d) => d.status !== "ready" && d.status !== "failed");
    if (!processing && quarterOnly) {  // a folder with only 10-Qs: explain why and what can be done now
      return <section className="dashboard">
        <p className="warn">⚠ No dashboard for this folder: summaries need financial statements (10-K only).</p>
        <p className="hint">You can still ask questions about its 10-Q in the Ask tab. The dashboard appears
          when a 10-K is added.</p></section>;
    }
    return <section className="dashboard"><p className="hint">
      {processing
        ? "A report is still being processed. The dashboard appears when it is ready."
        : "No processed 10-K in this folder yet. Upload one on the left."}
    </p></section>;
  }
  const error = key ? errors[key] : undefined;
  /** Switch documents. The selected item (selectedKey) stays, so the other year's row of the same item is highlighted */
  const selectDoc = (id: string) => {
    setDocIds((prev) => ({ ...prev, [companyId]: id }));
    const next = reports.find((d) => d.doc_id === id);
    const cached = next && summaries[cacheKey(next)];
    if (cached) showSelected(cached, selectedKey); // a fetched document shows the same item at once
  };
  const picker = (
    <select value={docId ?? ""} onChange={(e) => selectDoc(e.target.value)}>
      {reports.map((d) => <option key={d.doc_id} value={d.doc_id}>{docLabel(d)}</option>)}
    </select>
  );
  if (error) {
    // A document that failed the number checks: numbers were not stored (decision 034). Questions still work
    return <section className="dashboard"><div className="dash-head">{picker}</div>
      <p className="warn">⚠ No dashboard for this report: {error}</p>
      {doc.warning && <p className="warn">⚠ {doc.warning}</p>}
      <p className="hint">You can still ask questions about it in the Ask tab.</p></section>;
  }
  if (!summary) return <section className="dashboard"><p className="hint">Loading the financial statements…</p></section>;

  const wf = summary.waterfall;
  const money = (v: number) => formatMoney(v, wf.unit);

  return (
    <section className="dashboard">
      <div className="dash-head">
        {picker}
        <span className="hint">Fiscal {wf.prior_year} → {wf.year}. Numbers come from the statements, computed by code.</span>
        {doc.warning && <p className="warn">⚠ {doc.warning}</p>}
      </div>

      <div className="kpis">
        {summary.kpis.map((k) => (
          <button key={k.item} type="button" className="kpi" onClick={() => onShow(k.source)}>
            <span className="kpi-name">{k.name}{k.computed && " (calculated)"}</span>
            <span className="kpi-value">{formatValue(k.current, k.kind, k.unit)}</span>
            <span className={`kpi-change ${k.change >= 0 ? "up" : "down"}`}>
              {k.kind === "pct"
                ? `${k.change >= 0 ? "+" : ""}${k.change.toFixed(1)} pts`
                : `${k.change >= 0 ? "+" : ""}${formatValue(k.change, k.kind, k.unit)}${k.change_pct != null ? ` (${k.change_pct >= 0 ? "+" : ""}${k.change_pct}%)` : ""}`}
            </span>
          </button>
        ))}
      </div>

      <h2>Why net income changed: {wf.change >= 0 ? "+" : ""}{money(wf.change)}</h2>
      <Waterfall bars={bars} unit={wf.unit} selected={selectedIndex >= 0 ? selectedIndex : null}
                 onSelect={(i) => {
                   setSelectedKey(barKey(bars[i], i, bars));
                   onShow(bars[i].source);
                 }} />
      <p className="legend">
        <span className="sw total" /> net income <span className="sw up" /> raised net income <span className="sw down" /> lowered net income
      </p>

      {bar && (
        <div className="bar-detail">
          <strong>{bar.label}</strong>{" "}
          {bar.kind === "total"
            ? money(bar.value)
            : `${bar.value > 0 ? "+" : ""}${money(bar.value)} to net income`}
          <span className="hint"> (statement: {Math.abs(bar.kind === "total" ? bar.value : bar.value).toLocaleString()} {unitName(wf.unit)})</span>
          {bar.question && <button type="button" onClick={() => onWhy(bar.question!)}>Why? Ask the reports ↗</button>}
          {reports.filter((d) => d.doc_id !== docId).map((d) => (
            // The same item in another year's report: switch only the document and keep the selected item
            <button key={d.doc_id} type="button" onClick={() => selectDoc(d.doc_id)}>Compare with {docLabel(d)} →</button>
          ))}
        </div>
      )}
      {selectedKey && selectedIndex < 0 && (
        <p className="hint">This item did not change net income in {summary.label}, so it has no bar here.</p>
      )}
    </section>
  );
}