// Left sidebar: company folders, their documents and processing status, PDF uploads.
// The server (DB) holds the true state. This component only draws the list the parent (App) polls and passes down:
// polling continues in App even when switching folders (9-5 check question 1).
//
// Rename: folders change only name and ticker (company_id is the key in chunks and filters, so it stays); documents only their display name
// (the citation label 'FY2025 10-K' stays). Delete: only documents the user uploaded and empty folders, after asking again.
// Move: a document uploaded to the wrong folder goes to another folder (the server reprocesses it there, no parsing cost).
// Shared samples (Phase 11-3): visible to all, but the change buttons are hidden (the server also blocks with 403). Admins share folders as samples.
import { Fragment, useEffect, useRef, useState } from "react";
import type { DragEvent } from "react";
import type { Company, Doc, UploadResult } from "./api";
import {
  ApiError, STEPS, canDelete, correctDoc, createCompany, deleteCompany, deleteDoc, docLabel, isWorking,
  moveDoc, renameCompany, renameDoc, restoreSamples, retryDoc, shareCompany, uploadDoc,
} from "./api";

type Props = {
  companies: Company[];
  companyId: string | null;
  docs: Doc[];
  collapsed: boolean;
  onToggle: () => void;
  onSelect: (companyId: string) => void;
  onChanged: (companyId: string) => void; // after upload, retry or correction: the parent fetches the list again
  onCreated: (company: Company) => void;
  onDeleted: (companyId: string) => void;
  movingTo: Record<string, string>; // old doc_id -> name of the destination folder
  isAdmin: boolean; // admins see the 'share as sample' menu
  onOpen: (doc: Doc) => void; // clicking a document name opens its PDF on the right (feedback 3.2)
};

const STEP_TEXT: Record<string, string> = {
  uploaded: "Waiting", parsing: "Reading the PDF", chunking: "Splitting into passages",
  indexing: "Indexing for search", extracting: "Extracting statements", ready: "Ready", failed: "Failed",
  deleting: "Deleting…",
};

/** 'Lam Research' + 'LRCX' -> 'lrcx'. Server rule: lowercase, digits, -. The server prefixes 'u{user}-', so up to 24 characters */
const slug = (name: string, ticker: string) =>
  (ticker || name).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 24);

/** Edit one thing at a time: what is being edited */
type Editing =
  | { kind: "new-folder" }
  | { kind: "folder"; id: string }
  | { kind: "delete-folder"; id: string }
  | { kind: "doc-name"; id: string }
  | { kind: "doc-year"; id: string }
  | { kind: "delete-doc"; id: string }
  | { kind: "doc-move"; id: string }
  | null;

/** "company mismatch: cover page says 'Alphabet Inc.', but this folder is 'Google'" -> 'Alphabet Inc.' */
const COVER_SAYS = /company mismatch: cover page says '(.*?)', but this folder is /;
const coverName = (warning?: string | null) => (warning ? COVER_SAYS.exec(warning)?.[1] ?? null : null);

export function Folders(props: Props) {
  const { companies, companyId, docs, collapsed, onToggle, onSelect, onChanged, onCreated, onDeleted, movingTo, isAdmin,
    onOpen } = props;
  const [menu, setMenu] = useState<string | null>(null); // the folder whose ⋯ menu is open
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menu) return;
    // Close on a click outside the menu or on Esc
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !menuRef.current?.contains(e.target as Node)) setMenu(null);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [menu]);
  const [editing, setEditing] = useState<Editing>(null);
  const [text, setText] = useState(""); // edit box 1 (name, year)
  const [text2, setText2] = useState(""); // edit box 2 (ticker)
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needYear, setNeedYear] = useState<File | null>(null); // a file whose year could not be read from the cover
  const [dragOver, setDragOver] = useState(false);

  const edit = (next: Editing, first = "", second = "") => {
    setEditing(next);
    setText(first);
    setText2(second);
    setError(null);
  };

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await work();
      setEditing(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const upload = (file: File, fiscalYear?: number) =>
    run(async () => {
      if (!companyId) return;
      try {
        const r: UploadResult = await uploadDoc(companyId, file, fiscalYear);
        const d = r.detected;
        setMessage(r.created
          ? `Read from the cover: ${d.company_name ?? "?"} · ${d.doc_type} · FY${r.document.fiscal_year}. ` +
            "Processing takes a few minutes; you can keep working."
          : `Already in this folder (${docLabel(r.document)}). Nothing was processed again.`);
        setNeedYear(null);
        onChanged(companyId);
      } catch (e) {
        if (e instanceof ApiError && e.status === 422) {
          setNeedYear(file); // the fiscal year could not be read from the cover: ask the user
          throw new Error(`${e.message} Enter it below.`, { cause: e }); // the server words it according to whether it is a proxy
        }
        throw e;
      }
    });

  const current = companies.find((c) => c.company_id === companyId);
  const readOnly = !!current?.read_only; // a regular user viewing a shared sample
  const writable = companies.filter((c) => !c.read_only && !c.deleting); // valid move destinations

  if (collapsed) {
    return (
      <aside className="folders collapsed">
        <button type="button" className="icon" title="Show folders" aria-label="Show folders" onClick={onToggle}>»</button>
      </aside>
    );
  }

  // Drag and drop: dropping anywhere on the sidebar uploads to the selected folder
  const dropProps = {
    onDragOver: (e: DragEvent) => {
      if (!companyId || readOnly || !e.dataTransfer.types.includes("Files")) return;
      e.preventDefault(); // without this the browser opens the PDF in a new tab
      setDragOver(true);
    },
    onDragLeave: (e: DragEvent) => {
      if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragOver(false);
    },
    onDrop: (e: DragEvent) => {
      e.preventDefault();
      setDragOver(false);
      const file = [...e.dataTransfer.files].find((f) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"));
      if (!file) {
        setError("Drop a PDF file.");
        return;
      }
      upload(file);
    },
  };

  return (
    <aside className={`folders${dragOver ? " drag-over" : ""}`} {...dropProps}>
      {dragOver && <div className="drop-hint">Drop the PDF to upload it to {current?.name}</div>}
      <div className="folders-head">
        <h2>Folders</h2>
        <button type="button" className="icon" title="Hide folders" aria-label="Hide folders" onClick={onToggle}>«</button>
      </div>
      <ul className="company-list">
        {companies.map((c) => {
          const working = Object.entries(c.documents).filter(([s]) => s !== "ready" && s !== "failed")
            .reduce((n, [, k]) => n + k, 0);
          if (editing?.kind === "folder" && editing.id === c.company_id) {
            return (
              <li key={c.company_id}>
                <form className="stack" onSubmit={(e) => {
                  e.preventDefault();
                  run(async () => { await renameCompany(c.company_id, text.trim(), text2.trim()); onChanged(c.company_id); });
                }}>
                  <input value={text} onChange={(e) => setText(e.target.value)} required minLength={2} autoFocus />
                  <input value={text2} onChange={(e) => setText2(e.target.value)} placeholder="Ticker" maxLength={10} />
                  <div className="row">
                    <button type="submit" disabled={busy}>Save</button>
                    <button type="button" onClick={() => setEditing(null)}>Cancel</button>
                  </div>
                </form>
              </li>
            );
          }
          return (
            <Fragment key={c.company_id}>
            <li className={c.company_id === companyId ? "active" : ""}>
              <button type="button" className="name" onClick={() => onSelect(c.company_id)} title={c.name}>
                {c.name}
                {working > 0 && <span className="badge working" title="processing">⟳{working}</span>}
                {(c.documents.failed ?? 0) > 0 && <span className="badge failed" title="failed">!</span>}
                {c.shared && <span className="badge sample" title="Shared sample: everyone can read it">Sample</span>}
              </button>
              {c.company_id === companyId && !c.deleting && !c.read_only && (
                <div className="menu-wrap" ref={menu === c.company_id ? menuRef : undefined}>
                  <button type="button" className="icon" title="Folder options" aria-label="Folder options"
                          aria-haspopup="menu" aria-expanded={menu === c.company_id}
                          onClick={() => setMenu(menu === c.company_id ? null : c.company_id)}>⋯</button>
                  {menu === c.company_id && (
                    <div className="menu" role="menu">
                      <button type="button" role="menuitem"
                              onClick={() => { setMenu(null); edit({ kind: "folder", id: c.company_id }, c.name, c.ticker ?? ""); }}>
                        Rename
                      </button>
                      {isAdmin && (
                        <button type="button" role="menuitem"
                                title={c.shared ? "Only you will see this folder" : "Everyone signed in can read it; only you can change it"}
                                onClick={() => {
                                  setMenu(null);
                                  run(async () => {
                                    await shareCompany(c.company_id, !c.shared);
                                    onChanged(c.company_id);
                                    setMessage(c.shared ? `“${c.name}” is private again.` : `“${c.name}” is now a shared sample.`);
                                  });
                                }}>
                          {c.shared ? "Make private" : "Share as sample"}
                        </button>
                      )}
                      {docs.every((d) => d.file.startsWith("uploads/")) ? (
                        <button type="button" role="menuitem" className="danger"
                                onClick={() => { setMenu(null); edit({ kind: "delete-folder", id: c.company_id }); }}>
                          Delete…
                        </button>
                      ) : (
                        <span className="menu-note">Built-in samples can’t be deleted</span>
                      )}
                    </div>
                  )}
                </div>
              )}
            </li>
            {editing?.kind === "delete-folder" && editing.id === c.company_id && (
              <li className="row confirm">
                {docs.length
                  ? `Delete “${c.name}” and its ${docs.length} document${docs.length > 1 ? "s" : ""}?`
                  : `Delete “${c.name}”?`}
                <button type="button" className="danger" disabled={busy}
                        onClick={() => run(async () => { await deleteCompany(c.company_id); onDeleted(c.company_id); })}>
                  Delete
                </button>
                <button type="button" onClick={() => setEditing(null)}>Cancel</button>
              </li>
            )}
            </Fragment>
          );
        })}
      </ul>

      {editing?.kind === "new-folder" ? (
        <form className="stack" onSubmit={(e) => {
          e.preventDefault();
          run(async () => {
            const company = await createCompany(slug(text, text2), text.trim(), text2.trim().toUpperCase());
            onCreated({ ...company, documents: {} });
          });
        }}>
          <input placeholder="Company name" value={text} onChange={(e) => setText(e.target.value)} required minLength={2} autoFocus />
          <input placeholder="Ticker (optional)" value={text2} onChange={(e) => setText2(e.target.value)} maxLength={10} />
          <div className="row">
            <button type="submit" disabled={busy || slug(text, text2).length < 2}>Create</button>
            <button type="button" onClick={() => setEditing(null)}>Cancel</button>
          </div>
        </form>
      ) : (
        <div className="row">
          <button type="button" className="link" onClick={() => edit({ kind: "new-folder" })}>+ New folder</button>
          {!isAdmin && (
            <button type="button" className="link" disabled={busy} title="Bring back sample filings you deleted"
              onClick={() => run(async () => {
                const { restored } = await restoreSamples();
                setMessage(restored.length ? `Restored ${restored.length} sample filing(s).` : "All samples are already here.");
                if (companyId) onChanged(companyId); else onDeleted(""); // fetch the folder list again
              })}>Restore samples</button>
          )}
        </div>
      )}

      {current && (
        <>
          <h2>Documents</h2>
          {docs.length === 0 && <p className="hint">No documents yet. Upload a 10-K, 10-Q or proxy (DEF 14A) PDF.</p>}
          {current.deleting ? <p className="warn">Deleting this folder…</p> : null}
          {readOnly && <p className="hint">Shared sample: you can ask questions about it. Create your own folder to upload.</p>}
          <ul className="doc-list">
            {docs.map((d) => {
              const step = STEPS.indexOf(d.status as (typeof STEPS)[number]);
              // Progress within a step (decision 063): indexing takes longest, and the step name alone made it look stuck
              const part = d.progress_total ? Math.min(d.progress_done ?? 0, d.progress_total) / d.progress_total : 0;
              const count = d.progress_total ? ` · ${d.progress_done ?? 0}/${d.progress_total} passages` : "";
              const mine = editing && "id" in editing && editing.id === d.doc_id ? editing.kind : null;
              return (
                <li key={d.doc_id} className={`doc ${d.status}`}>
                  {mine === "doc-name" ? (
                    <form className="row" onSubmit={(e) => {
                      e.preventDefault();
                      run(async () => { await renameDoc(d.doc_id, text.trim()); onChanged(d.company_id); });
                    }}>
                      <input value={text} onChange={(e) => setText(e.target.value)} maxLength={80} autoFocus
                             placeholder={`FY${d.fiscal_year} ${d.doc_type}`} />
                      <button type="submit" disabled={busy}>Save</button>
                    </form>
                  ) : (
                    <div className="doc-head">
                      {d.status === "deleting" ? <strong>{docLabel(d)}</strong> : (
                        <button type="button" className="doc-open" onClick={() => onOpen(d)}
                                title={`Open the PDF${d.title ? ` (FY${d.fiscal_year} ${d.doc_type})` : ""}`}>
                          {docLabel(d)}
                        </button>
                      )}
                      <span className="doc-status">
                        {isWorking(d) ? `${STEP_TEXT[d.status]} ${step}/${STEPS.length - 1}${count}` : STEP_TEXT[d.status]}
                      </span>
                    </div>
                  )}
                  {isWorking(d) && d.status !== "deleting" && <progress max={STEPS.length - 1} value={step + part} />}
                  {d.warning && <p className="warn">⚠ {d.warning}</p>}
                  {coverName(d.warning) && current && !current.read_only && (
                    // When the folder name (the brand 'Google') and the cover name ('Alphabet Inc.') differ: fix it in one click (decision 061).
                    // The server re-judges and clears this folder's documents' warnings while renaming
                    <button type="button" className="link" disabled={busy}
                      onClick={() => run(async () => {
                        await renameCompany(current.company_id, coverName(d.warning)!, current.ticker ?? "");
                        onChanged(current.company_id);
                      })}>Rename folder to '{coverName(d.warning)}'</button>
                  )}
                  {movingTo[d.doc_id] && (
                    <p className="hint">Moving to {movingTo[d.doc_id]}… this copy is removed when processing there finishes.</p>
                  )}
                  {d.status === "failed" && <p className="error">{d.error}</p>}

                  {mine === "doc-year" && (
                    <form className="row" onSubmit={(e) => {
                      e.preventDefault();
                      run(async () => {
                        await correctDoc(d.doc_id, { fiscal_year: Number(text) }, "fiscal year corrected in the UI");
                        onChanged(d.company_id);
                      });
                    }}>
                      <input type="number" min={1990} max={2100} value={text} onChange={(e) => setText(e.target.value)} required autoFocus />
                      <button type="submit" disabled={busy}>Save year</button>
                    </form>
                  )}
                  {mine === "delete-doc" && (
                    <div className="row confirm">
                      {isWorking(d) ? "Stop processing and delete this upload?" : "Delete this document and its search data?"}
                      <button type="button" className="danger" disabled={busy}
                              onClick={() => run(async () => { await deleteDoc(d.doc_id); onChanged(d.company_id); })}>
                        {isWorking(d) ? "Stop & delete" : "Delete"}
                      </button>
                    </div>
                  )}

                  {mine === "doc-move" && (
                    <form className="row confirm" onSubmit={(e) => {
                      e.preventDefault();
                      const to = companies.find((c) => c.company_id === text);
                      run(async () => {
                        await moveDoc(d.doc_id, text);
                        onChanged(d.company_id);
                        onChanged(text);
                        setMessage(`Moved to ${to?.name ?? text}. It is processed again there (no new parsing cost).`);
                      });
                    }}>
                      Move to
                      <select value={text} onChange={(e) => setText(e.target.value)} required>
                        {writable.filter((c) => c.company_id !== d.company_id).map((c) => (
                          <option key={c.company_id} value={c.company_id}>{c.name}</option>
                        ))}
                      </select>
                      <button type="submit" disabled={busy || !text}>Move</button>
                    </form>
                  )}

                  {!readOnly && isWorking(d) && canDelete(d) && mine !== "delete-doc" && (
                    // Processing: stop and delete when the current step finishes (if a LlamaParse request already went out, that cost is spent)
                    <div className="doc-actions">
                      <button type="button" className="link small danger" onClick={() => edit({ kind: "delete-doc", id: d.doc_id })}>
                        Cancel upload
                      </button>
                    </div>
                  )}
                  {isWorking(d) && mine === "delete-doc" && (
                    <div className="doc-actions">
                      <button type="button" className="link small" onClick={() => setEditing(null)}>Keep processing</button>
                    </div>
                  )}

                  {!readOnly && !isWorking(d) && (
                    <div className="doc-actions">
                      {mine ? (
                        <button type="button" className="link small" onClick={() => setEditing(null)}>Cancel</button>
                      ) : (
                        <>
                          {/* failed: retry. ready: reprocess after processing rules (extraction, etc.) change. Parsing is cached, so it costs nothing */}
                          <button type="button" className="link small" disabled={busy}
                                  title={d.status === "failed" ? "Process this document again"
                                    : "Process again with the current rules (no new parsing cost)"}
                                  onClick={() => run(async () => { await retryDoc(d.doc_id); onChanged(d.company_id); })}>
                            {d.status === "failed" ? "Retry" : "Reprocess"}
                          </button>
                          <button type="button" className="link small" onClick={() => edit({ kind: "doc-name", id: d.doc_id }, d.title ?? "")}>Rename</button>
                          <button type="button" className="link small" onClick={() => edit({ kind: "doc-year", id: d.doc_id }, String(d.fiscal_year ?? ""))}>Wrong year?</button>
                          {canDelete(d) && !movingTo[d.doc_id] && writable.some((c) => c.company_id !== d.company_id) && (
                            <button type="button" className="link small"
                                    onClick={() => edit({ kind: "doc-move", id: d.doc_id },
                                                        writable.find((c) => c.company_id !== d.company_id)?.company_id ?? "")}>
                              Move…
                            </button>
                          )}
                          {canDelete(d) && (
                            <button type="button" className="link small danger" onClick={() => edit({ kind: "delete-doc", id: d.doc_id })}>Delete</button>
                          )}
                        </>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>

          {!readOnly && <label className={`upload${busy ? " disabled" : ""}`}>
            + Upload a 10-K, 10-Q or proxy PDF
            <span className="small-hint">or drag it here</span>
            <input type="file" accept="application/pdf" disabled={busy} hidden
                   onChange={(e) => {
                     const file = e.target.files?.[0];
                     e.target.value = ""; // so onChange fires even when the same file is picked again
                     if (file) upload(file);
                   }} />
          </label>}
          {needYear && (
            <form className="row" onSubmit={(e) => { e.preventDefault(); upload(needYear, Number(text)); }}>
              <input type="number" placeholder="Fiscal year" min={1990} max={2100} value={text}
                     onChange={(e) => setText(e.target.value)} required />
              <button type="submit" disabled={busy}>Upload</button>
            </form>
          )}
        </>
      )}
      {busy && <p className="hint">Working…</p>}
      {message && <p className="hint">{message}</p>}
      {error && <p className="error">{error}</p>}
    </aside>
  );
}