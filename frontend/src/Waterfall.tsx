// Draws the net income waterfall directly in SVG.
// Each bar uses the start/end (cumulative height) the server computed as is. This component only does "value -> screen coordinates".
import type { Bar, Unit } from "./api";
import { formatMoney, unitName } from "./api";

const BASE_W = 720; // viewBox width with few bars. The actual screen width is set by CSS (width: 100%)
const MIN_SLOT = 64; // minimum width per bar. With many bars (Valero has 10) the drawing widens and scrolls horizontally
const PLOT_H = 206;
const CHAR_W = 6.2; // approximate width of one 11px character (for label room)
const ANGLE = 35; // angle of the slanted labels below
const MAX_CHARS = 22; // longer labels are shortened; the full name shows on hover
const SCALE_FLOOR = 0.8; // text never shrinks below 80% of its size on narrow screens: it scrolls instead
const COLORS = { total: "#888780", up: "#2a78d6", down: "#e34948" };

type Props = { bars: Bar[]; unit: Unit; selected: number | null; onSelect: (index: number) => void };

export function Waterfall({ bars, unit, selected, onSelect }: Props) {
  // Vertical axis range: starting at 0 hides the change. Cut a little below the lowest step (and mark the cut)
  const lows = bars.flatMap((b) => (b.kind === "total" ? [b.end] : [b.start, b.end]));
  const highs = bars.flatMap((b) => [b.start, b.end]);
  const span = Math.max(...highs) - Math.min(...lows);
  const step = niceStep(span / 4);
  const yMin = Math.max(0, Math.floor((Math.min(...lows) - span * 0.25) / step) * step);
  const yMax = Math.ceil((Math.max(...highs) + span * 0.1) / step) * step;

  // Margins fit the label lengths: compute how far slanted text reaches left and down so it is not clipped
  const names = bars.map((b) => fit(displayName(b)));
  const longest = Math.max(...names.map((n) => n.length)) * CHAR_W;
  const rad = (ANGLE * Math.PI) / 180;
  const W = Math.max(BASE_W, 56 + 12 + bars.length * MIN_SLOT);
  const slot0 = (W - 68) / bars.length;
  const firstReach = names[0].length * CHAR_W * Math.cos(rad) - slot0 / 2; // how far the first label reaches left of its bar's center
  const PAD = { top: 24, right: 12, bottom: Math.ceil(longest * Math.sin(rad)) + 44, left: Math.max(56, Math.ceil(firstReach) + 8) };
  const H = PAD.top + PLOT_H + PAD.bottom;
  const plotW = W - PAD.left - PAD.right;
  const plotH = PLOT_H;
  const y = (v: number) => PAD.top + ((yMax - Math.max(v, yMin)) / (yMax - yMin)) * plotH;
  const slot = plotW / bars.length;
  const barW = Math.min(slot * 0.6, 48);

  const ticks: number[] = [];
  for (let t = yMin; t <= yMax; t += step) ticks.push(t);

  return (
    <div className="waterfall-scroll">
    <svg viewBox={`0 0 ${W} ${H}`} className="waterfall" role="img" style={{ minWidth: Math.round(W * SCALE_FLOOR) }}
         aria-label="Waterfall from prior-year to current-year net income, one bar per income statement driver">
      {ticks.map((t) => (
        <g key={t}>
          <line x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} className="grid" />
          <text x={PAD.left - 6} y={y(t) + 4} className="tick" textAnchor="end">{formatMoney(t, unit)}</text>
        </g>
      ))}
      {yMin > 0 && (
        // A mark that the axis does not start at 0: the first and last bars really do stand from 0
        <text x={PAD.left} y={H - 8} className="axis-note">
          Axis starts at {formatMoney(yMin, unit)} (statement unit: {unitName(unit)}); total bars rise from 0.
        </text>
      )}

      {bars.map((b, i) => {
        const x = PAD.left + i * slot + (slot - barW) / 2;
        const top = b.kind === "total" ? y(b.end) : y(Math.max(b.start, b.end));
        const bottom = b.kind === "total" ? y(yMin) : y(Math.min(b.start, b.end));
        const label = b.kind === "total" ? formatMoney(b.value, unit) : `${b.value > 0 ? "+" : ""}${formatMoney(b.value, unit)}`;
        const next = bars[i + 1];
        return (
          <g key={i} className={`bar${selected === i ? " selected" : ""}`} onClick={() => onSelect(i)}>
            <title>{`${b.label}: ${label}`}</title>
            <rect x={x} y={top} width={barW} height={Math.max(bottom - top, 1)} rx={3} fill={COLORS[b.kind]} />
            <text x={x + barW / 2} y={top - 6} className="value" textAnchor="middle">{label}</text>
            <text x={x + barW / 2} y={H - PAD.bottom + 14} className="tick"
                  textAnchor="end" transform={`rotate(-${ANGLE} ${x + barW / 2} ${H - PAD.bottom + 14})`}>
              {names[i]}
            </text>
            {next && next.kind !== "total" && (
              // Lines joining the steps: where this bar ends = where the next bar starts
              <line x1={x + barW} x2={x + slot} y1={y(b.end)} y2={y(b.end)} className="connector" />
            )}
          </g>
        );
      })}
    </svg>
    </div>
  );
}

// Short names come from the key (item). Even when companies' source labels differ (Valero 'Net income (loss) attributable to
// noncontrolling interests'), the same item gets the same name. The full source label shows on hovering over the bar
const SHORT: Record<string, string> = {
  net_revenue: "Revenue",
  cost_of_products_sold: "Cost of sales",
  gross_profit: "Gross profit",
  rd_e: "R&D",
  marketing_selling: "Marketing",
  general_admin: "G&A",
  sg_a: "SG&A",
  restructuring: "Restructuring",
  impairment: "Impairment",
  depreciation_amortization: "D&A",
  other_operating_expenses: "Other opex",
  interest_expense: "Interest",
  other_income_net: "Other income",
  tax_provision: "Income taxes",
  noncontrolling_interests: "Noncontrolling int.",
  preferred_dividends: "Preferred div.",
  discontinued_operations: "Discontinued ops",
};

function displayName(b: Bar): string {
  if (b.kind === "total") return b.label; // 'FY2024 net income'
  return SHORT[b.item] ?? short(b.label);
}

function fit(name: string): string {
  return name.length <= MAX_CHARS ? name : `${name.slice(0, MAX_CHARS - 1)}…`;
}

function niceStep(raw: number): number {
  const p = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].map((m) => m * p).find((s) => s >= raw) ?? 10 * p;
}

function short(label: string): string {
  return label
    .replace("Provision for income taxes", "Income taxes")
    .replace("Interest and other income (expense), net", "Other income")
    .replace("Research, development and engineering", "RD&E")
    .replace("General and administrative", "G&A")
    .replace("Marketing and selling", "Marketing")
    .replace("Selling, general, and administrative", "SG&A")
    .replace("Income tax expense", "Income taxes")
    .replace("Other income (expense), net", "Other income")
    .replace("Restructuring charges, net - operating expenses", "Restructuring");
}