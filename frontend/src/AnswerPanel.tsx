// Left side: question input, example questions, answer sentences and source chips.
import { useState } from "react";
import type { AskResponse, SavedAnswer, Source } from "./api";
import { sameQuestion, sendFeedback, whenText } from "./api";

// Questions that work in any company folder (no company names: the question goes to the selected folder)
const EXAMPLES = [
  "Why did net income change in the latest fiscal year?",
  "Why did diluted EPS change more than net income?",
  "How much was spent on share repurchases and dividends?",
];

const RECENT_MAX = 6;

/** Text for copying: each sentence gets its source label, so the evidence travels into notes or emails */
function answerAsText(answer: AskResponse): string {
  const lines = answer.sentences.map((s, i) => {
    const refs = s.citations.map((c) => answer.sources[c]).filter(Boolean)
      .map((src) => (src.kind === "computed" ? `calculated: ${src.heading}` : src.label));
    return `${i + 1}. ${s.text}${s.inferred ? " (inferred)" : ""}${refs.length ? ` [${refs.join("; ")}]` : ""}`;
  });
  return [`Q: ${answer.question}`, ...lines, answer.missing ? `Not found: ${answer.missing}` : ""]
    .filter(Boolean).join("\n");
}

const STATUS_TEXT = {
  answered: "Answered",
  partial: "Partly answered",
  no_evidence: "No evidence found",
} as const;

type Props = {
  companyId: string;
  companyName: string;
  loading: boolean;
  error: string | null;
  answer: AskResponse | null;
  selected: string | null;
  saved: SavedAnswer[]; // this folder's answer history (server, newest first)
  savedAt: string | null; // the time it was saved, if the answer shown is a saved one
  onAsk: (question: string) => void;
  onOpenSaved: (id: number) => void; // view a saved answer: no LLM call
  onDeleteSaved: (ids: number[]) => void; // delete from history (every record of the same question)
  onClearSaved: () => void; // delete all of this folder's history
  onSelect: (sourceId: string) => void;
};

function chipText(source: Source): string {
  return source.kind === "computed" ? `Calculated: ${source.heading}` : source.label;
}

export function AnswerPanel({ companyName, loading, error, answer, selected, saved, savedAt, onAsk, onOpenSaved,
                             onDeleteSaved, onClearSaved, onSelect }: Props) {
  const [confirmClear, setConfirmClear] = useState(false);
  const [question, setQuestion] = useState(answer?.question ?? "");
  const [copied, setCopied] = useState(false);
  // The same question was sent again: let the user choose the saved answer (free, instant) or asking again (rereads the documents)
  const [repeat, setRepeat] = useState<SavedAnswer | null>(null);

  const copy = async () => {
    if (!answer) return;
    try {
      await navigator.clipboard.writeText(answerAsText(answer));
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false); // environments without clipboard permission
    }
  };
  const [reporting, setReporting] = useState(false);
  const [report, setReport] = useState("");
  const [reported, setReported] = useState<string | null>(null);

  const submitReport = async () => {
    if (!answer) return;
    try {
      // Save what was wrong together with the answer at the time: material for golden questions or rule fixes later (decision 034)
      const firstDoc = Object.values(answer.sources).find((s) => s.kind === "chunk")?.doc_id ?? null;
      await sendFeedback("answer", report.trim(), firstDoc, {
        company: companyName, question: answer.question, status: answer.status, answer_id: answer.answer_id ?? null,
        sentences: answer.sentences.map((s) => ({ text: s.text, citations: s.citations })),
      });
      setReported("Thanks, the report was saved.");
      setReporting(false);
      setReport("");
    } catch (e) {
      setReported(`Could not save the report: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const submit = (q: string, force = false) => {
    setQuestion(q);
    setRepeat(null);
    if (q.trim().length < 3) return;
    const same = saved.find((s) => !s.stale && sameQuestion(s.question, q));
    if (same && !force) {
      setRepeat(same);
      return;
    }
    onAsk(q.trim());
  };

  // Recent questions: only the latest of identical questions
  const recent = saved.filter((s, i) => saved.findIndex((t) => sameQuestion(t.question, s.question)) === i)
    .slice(0, RECENT_MAX);

  return (
    <section className="answer-panel">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit(question);
        }}
      >
        <label className="hint">Questions go to the <strong>{companyName}</strong> folder only.</label>
        <textarea value={question} onChange={(e) => setQuestion(e.target.value)} rows={3}
                  placeholder={EXAMPLES[0]}
                  onKeyDown={(e) => {
                    // Ctrl+Enter (Cmd+Enter on Mac) sends. Enter alone adds a line break
                    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !loading) {
                      e.preventDefault();
                      submit(question);
                    }
                    // Tab or → in an empty box: use the grey example sentence as is
                    if (!question && (e.key === "Tab" || e.key === "ArrowRight")) {
                      e.preventDefault();
                      setQuestion(EXAMPLES[0]);
                    }
                  }} />
        <button type="submit" disabled={loading} title="Ctrl+Enter">
          {loading ? "Thinking…" : "Ask"}
        </button>
      </form>

      {repeat && (
        <div className="repeat">
          You asked this on {whenText(repeat.created_at)}.
          <button type="button" onClick={() => { onOpenSaved(repeat.id); setRepeat(null); }}>Show saved answer</button>
          <button type="button" onClick={() => submit(question, true)}>Ask again</button>
        </div>
      )}
      {recent.length > 0 && (
        <div className="examples recent">
          <span className="hint recent-head">
            Recent
            {confirmClear ? (
              <>
                {" "}· Clear all?{" "}
                <button type="button" className="link small danger" onClick={() => { onClearSaved(); setConfirmClear(false); }}>
                  Yes
                </button>{" "}
                <button type="button" className="link small" onClick={() => setConfirmClear(false)}>No</button>
              </>
            ) : (
              <button type="button" className="link small" disabled={loading} onClick={() => setConfirmClear(true)}>Clear</button>
            )}
          </span>
          {recent.map((s) => (
            // Saved answers open at once. Answers whose documents changed since are not shown; the question is asked again
            <div key={s.id} className="recent-item">
              <button type="button" disabled={loading} className={s.stale ? "stale" : ""}
                      title={s.stale ? "Documents changed since this answer: click to ask again"
                        : `Saved ${whenText(s.created_at)}: click to show it`}
                      onClick={() => (s.stale ? submit(s.question, true) : onOpenSaved(s.id))}>
                {s.question}{s.stale ? " ↻" : ""}
              </button>
              <button type="button" className="remove" disabled={loading} title="Remove from history"
                      aria-label={`Remove "${s.question}" from history`}
                      onClick={() => onDeleteSaved(saved.filter((t) => sameQuestion(t.question, s.question)).map((t) => t.id))}>
                ×
              </button>
            </div>
          ))}
        </div>
      )}
      <div className="examples">
        {EXAMPLES.filter((q) => !recent.some((s) => sameQuestion(s.question, q))).map((q) => (
          <button key={q} type="button" onClick={() => submit(q)} disabled={loading}>
            {q}
          </button>
        ))}
      </div>

      {loading && <p className="hint">Routing, searching the reports and checking every citation…</p>}
      {error && <p className="error">{error}</p>}

      {answer && !loading && (
        <div className="answer">
          <div className="answer-head">
            <p className="asked">Q: {answer.question}{savedAt && <span className="saved-at"> · saved {whenText(savedAt)}</span>}</p>
            <button type="button" className="link small" onClick={copy}>{copied ? "Copied ✓" : "Copy answer"}</button>
          </div>
          <p className={`status status-${answer.status}`}>{STATUS_TEXT[answer.status]}</p>
          <ol>
            {answer.sentences.map((s, i) => (
              <li
                key={i}
                className={s.inferred ? "sentence inferred" : "sentence"}
                // Clicking a sentence opens its first source
                onClick={() => s.citations[0] && onSelect(s.citations[0])}
              >
                <span>{s.text}</span>
                {s.inferred && <span className="tag">inferred</span>}
                <div className="chips">
                  {s.citations.map((cid) => {
                    const src = answer.sources[cid];
                    if (!src) return null;
                    return (
                      <button
                        key={cid}
                        type="button"
                        className={`chip chip-${src.kind}${cid === selected ? " active" : ""}`}
                        onClick={(e) => {
                          e.stopPropagation(); // so it does not also trigger the sentence click
                          onSelect(cid);
                        }}
                      >
                        {chipText(src)}
                      </button>
                    );
                  })}
                </div>
              </li>
            ))}
          </ol>
          {answer.missing && <p className="missing">Not found in the retrieved sections: {answer.missing}</p>}
          {answer.route.decomposed && (
            <p className="hint">Explained with a bridge: {answer.route.drivers.join(", ")}</p>
          )}
          {answer.problems.length > 0 && <p className="error">Checks: {answer.problems.join("; ")}</p>}
          {reporting ? (
            <form className="report" onSubmit={(e) => { e.preventDefault(); submitReport(); }}>
              <textarea rows={2} value={report} onChange={(e) => setReport(e.target.value)} required minLength={3}
                        placeholder="What is wrong? e.g. the total is the SCT total, not Total Direct Compensation" />
              <div className="row">
                <button type="submit">Send report</button>
                <button type="button" onClick={() => setReporting(false)}>Cancel</button>
              </div>
            </form>
          ) : (
            <button type="button" className="link small" onClick={() => { setReporting(true); setReported(null); }}>
              Something wrong? Report it
            </button>
          )}
          {reported && <p className="hint">{reported}</p>}
        </div>
      )}
    </section>
  );
}