// Both tabs share the single PDF viewer on the right.
// - Dashboard: metric cards and the waterfall. Clicking highlights the row holding the number.
// - Ask: question -> answer. Clicking a sentence or source highlights the evidence.
// Tabs are only hidden, never unmounted: the selected bar, question and answer survive switching tabs.
// Drag the center divider (or use the ←/→ keys) to resize the two panes. The last width is remembered in the browser.
//
// Phase 10-5: the Compare tab. Picks several companies regardless of folder (it keeps one answer, not one per folder).
//
// Phase 9: company folders on the far left. Everything on screen (documents, dashboard, questions) belongs to "the selected folder".
// - Polling for documents in progress happens here (App): it continues when switching folders, and badges update when done.
// - Answers are kept per folder: an answer to a question asked in Lam does not show on the AMAT screen, and is there on returning to Lam.
import { useCallback, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { AnswerPanel } from "./AnswerPanel";
import {
  ApiError, ask, clearAnswers, deleteAnswer, docLabel, getAnswer, getMe, isWorking, listAnswers, listCompanies,
  listCompanyDocs, streamCompare,
} from "./api";
import type { AskResponse, Company, CompareResponse, Doc, SavedAnswer, Source, User } from "./api";
import { ComparePanel } from "./ComparePanel";
import type { CompareState } from "./ComparePanel";
import { Dashboard } from "./Dashboard";
import { Folders } from "./Folders";
import Settings from "./Settings";
import { PdfViewer } from "./PdfViewer";
import "./App.css";

type Tab = "dashboard" | "ask" | "compare";
const EMPTY_COMPARE: CompareState = { answer: null, selected: null, loading: false, error: null, events: [],
                                      saved: [], savedAt: null };
type Toast = { id: number; text: string; kind: "ready" | "failed"; companyId: string };
const TOAST_MS = 8000;
// saved: this folder's answer history (server). savedAt: the time it was saved, if the answer shown is a saved one (Phase 10-7)
type AskState = { answer: AskResponse | null; selected: string | null; loading: boolean; error: string | null;
                  saved: SavedAnswer[] | null; savedAt: string | null };
const EMPTY_ASK: AskState = { answer: null, selected: null, loading: false, error: null, saved: null, savedAt: null };

/** The first source to open from an answer: the first source of the first sentence (skips registry, which has no PDF) */
function firstSource(answer: { sentences?: { citations?: string[] }[]; sources?: Record<string, Source> }): string | null {
  const sources = answer.sources ?? {};
  return (answer.sentences ?? []).flatMap((s) => s.citations ?? [])
    .find((c) => sources[c] && sources[c].kind !== "registry") ?? null;
}
// Can the screen draw a saved answer. One oddly shaped record must not turn the whole app into a white screen:
// records that cannot be drawn are skipped instead of restored (clicking to open shows only an error message)
function showable(r: unknown): boolean {
  const a = r as { sentences?: unknown; sources?: unknown } | null;
  return !!a && Array.isArray(a.sentences) && typeof a.sources === "object" && a.sources !== null;
}
const POLL_MS = 3000;
const RETRY_MS = 3000; // retry interval when the server cannot be reached
const SPLIT_KEY = "split-left-pct";
const COMPANY_KEY = "company";
const TAB_KEY = "tab";
const SIDE_KEY = "folders-width"; // sidebar width (px). 0 means collapsed
const SIDE_MIN = 150, SIDE_MAX = 360, SIDE_DEFAULT = 190;
const clampSide = (v: number) => Math.min(Math.max(v, SIDE_MIN), SIDE_MAX);
const clamp = (v: number) => Math.min(Math.max(v, 20), 80);

function savedSplit(): number {
  try {
    const v = Number(localStorage.getItem(SPLIT_KEY));
    return v ? clamp(v) : 42;
  } catch {
    return 42; // so the screen still loads where storage is unavailable
  }
}

function saved(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

/** user: the signed-in user (passed by AuthGate). Signing out removes App entirely, and that person's screen state with it */
export default function App({ user, onSignOut, onUserChange }: {
  user: User;
  onSignOut: () => void;
  onUserChange: (user: User) => void; // after changing name or password (Settings)
}) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  // Fetch usage again after questions, comparisons and uploads ('questions left today' at top right)
  const refreshMe = () => { getMe().then((u) => u && onUserChange(u)).catch(() => { /* next time */ }); };
  const q = user.usage?.question;
  const questionsLeft = q && q.limit !== null ? Math.max(0, q.limit - q.used) : null;
  // After a refresh, back to the tab you were on (Phase 10-7). First-time visitors get the dashboard
  const [tab, setTabState] = useState<Tab>(() => {
    const t = saved(TAB_KEY);
    return t === "ask" || t === "compare" || t === "dashboard" ? t : "dashboard";
  });
  const setTab = (t: Tab) => {
    setTabState(t);
    try {
      localStorage.setItem(TAB_KEY, t);
    } catch {
      /* fine if it cannot be remembered */
    }
  };
  const [companies, setCompanies] = useState<Company[]>([]);
  const [companyId, setCompanyId] = useState<string | null>(() => saved(COMPANY_KEY));
  const [docsByCompany, setDocsByCompany] = useState<Record<string, Doc[]>>({});
  const [asks, setAsks] = useState<Record<string, AskState>>({}); // question and answer per folder
  const [dashSources, setDashSources] = useState<Record<string, Source | null>>({}); // selected bar per folder
  // A PDF opened by clicking a document card (feedback 3.2). Picking a new citation or bar shows that again
  const [opened, setOpened] = useState<Source | null>(null);
  const [offline, setOffline] = useState(false); // the server cannot be reached: it retries by itself and disappears when connected
  const [sideW, setSideW] = useState(() => {
    const v = Number(saved(SIDE_KEY));
    return Number.isFinite(v) && saved(SIDE_KEY) !== null ? (v === 0 ? 0 : clampSide(v)) : SIDE_DEFAULT;
  });
  const lastSideW = useRef(sideW || SIDE_DEFAULT);
  const draggingSide = useRef(false);
  const [leftPct, setLeftPct] = useState(savedSplit);
  const mainRef = useRef<HTMLElement>(null);
  const dragging = useRef(false);
  const askSeq = useRef<Record<string, number>>({}); // number of the last question sent, per folder
  const [compare, setCompare] = useState<CompareState>(EMPTY_COMPARE);
  const compareAbort = useRef<AbortController | null>(null);

  // ---- Folder and document lists ----
  const refreshCompanies = useCallback(() =>
    listCompanies().then((list) => {
      setCompanies(list);
      setCompanyId((cur) => (cur && list.some((c) => c.company_id === cur) ? cur : list[0]?.company_id ?? null));
      return list;
    }), []);

  // When a document becomes ready, the dashboard gets the new list (and processing time) and redraws itself
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastId = useRef(0);
  const docsRef = useRef(docsByCompany); // compare polling results with the "previous state" to announce finished documents
  useEffect(() => {
    docsRef.current = docsByCompany;
  }, [docsByCompany]);

  const notify = useCallback((text: string, kind: Toast["kind"], cid: string) => {
    const id = ++toastId.current;
    setToasts((prev) => [...prev, { id, text, kind, companyId: cid }]);
    setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), TOAST_MS);
  }, []);

  const refreshDocs = useCallback((cid: string) =>
    listCompanyDocs(cid).then((docs) => {
      const before = docsRef.current[cid];
      if (before) { // do not compare the first list received (so a flood of notices does not come with every refresh)
        for (const d of docs) {
          const old = before.find((b) => b.doc_id === d.doc_id);
          if (old && isWorking(old) && !isWorking(d)) {
            notify(d.status === "ready" ? `${d.company}: ${docLabel(d)} is ready` : `${d.company}: ${docLabel(d)} failed`,
                   d.status === "ready" ? "ready" : "failed", cid);
          }
        }
      }
      setDocsByCompany((prev) => ({ ...prev, [cid]: docs }));
    }), [notify]);

  const refreshAll = useCallback(async () => {
    const list = await refreshCompanies();
    await Promise.all(list.map((c) => refreshDocs(c.company_id)));
  }, [refreshCompanies, refreshDocs]);

  useEffect(() => {
    // Fetched from the server on first open: after a refresh, documents in progress are found again and polling continues
    refreshAll().catch(() => setOffline(true));
  }, [refreshAll]);

  // If the server is not up yet or restarting: try to reconnect every few seconds without the user refreshing
  useEffect(() => {
    if (!offline) return;
    const timer = setInterval(() => {
      refreshAll().then(() => setOffline(false)).catch(() => { /* not yet: next round */ });
    }, RETRY_MS);
    return () => clearInterval(timer);
  }, [offline, refreshAll]);

  // Re-ask every few seconds only for folders with documents in progress. Stops when all are done (ready/failed).
  // Moving: when the new document (in the destination folder) becomes ready, the worker deletes the old one. Mark the old document's card,
  // and poll the old document's folder too so its disappearance shows
  const movingTo: Record<string, string> = {};
  for (const docs of Object.values(docsByCompany)) {
    for (const d of docs) if (d.replaces && isWorking(d)) movingTo[d.replaces] = d.company;
  }
  const workingCompanies = Object.entries(docsByCompany)
    .filter(([, docs]) => docs.some((d) => isWorking(d) || movingTo[d.doc_id]))
    .map(([cid]) => cid).sort().join(",");
  useEffect(() => {
    if (!workingCompanies) return;
    const timer = setInterval(() => {
      for (const cid of workingCompanies.split(",")) {
        refreshDocs(cid).catch((e) => {
          if (e instanceof ApiError && e.status === 404) {
            // The folder was deleted (the worker deleted the last document, then the folder): the server is not down
            setDocsByCompany((prev) => Object.fromEntries(Object.entries(prev).filter(([k]) => k !== cid)));
          } else {
            setOffline(true);
          }
        });
      }
      refreshCompanies().catch(() => setOffline(true));
    }, POLL_MS);
    return () => clearInterval(timer); // stop when the folders to poll change or the screen closes
  }, [workingCompanies, refreshDocs, refreshCompanies]);

  const selectCompany = (cid: string) => {
    setCompanyId(cid);
    try {
      localStorage.setItem(COMPANY_KEY, cid);
    } catch {
      /* fine if it cannot be remembered */
    }
  };

  const saveSide = (w: number) => {
    try {
      localStorage.setItem(SIDE_KEY, String(w));
    } catch {
      /* fine if it cannot be remembered */
    }
  };
  const toggleSide = () => {
    const next = sideW ? 0 : lastSideW.current;
    if (sideW) lastSideW.current = sideW;
    setSideW(next);
    saveSide(next);
  };

  // ---- Questions ----
  const setAsk = (cid: string, change: Partial<AskState>) =>
    setAsks((prev) => ({ ...prev, [cid]: { ...(prev[cid] ?? EMPTY_ASK), ...change } }));

  const onAsk = async (question: string) => {
    if (!companyId) return;
    const cid = companyId; // the folder at the moment of sending. A late answer still goes into this folder's slot
    const seq = (askSeq.current[cid] ?? 0) + 1;
    askSeq.current[cid] = seq;
    setTab("ask");
    setAsk(cid, { loading: true, error: null });
    try {
      const result = await ask(question, cid);
      if (askSeq.current[cid] !== seq) return; // asked again later in the same folder: drop the old answer
      // Open the first source of the first sentence right away, so the evidence shows as soon as the question is asked
      setAsk(cid, { answer: result, loading: false, savedAt: null,
                    selected: result.sentences.find((s) => s.citations.length)?.citations[0] ?? null });
      loadSaved(cid, false); // the answer just saved appears in the history list
      refreshMe();
    } catch (e) {
      if (askSeq.current[cid] === seq) setAsk(cid, { loading: false, error: e instanceof Error ? e.message : String(e) });
    }
  };

  // ---- Company comparison: stack progress events on the timeline as they arrive, then one answer at the end ----
  const onCompare = async (question: string, companyIds: string[]) => {
    compareAbort.current?.abort(); // if the previous question is still running, stop receiving it
    const controller = new AbortController();
    compareAbort.current = controller;
    setCompare((prev) => ({ ...EMPTY_COMPARE, saved: prev.saved, loading: true }));
    try {
      await streamCompare(question, companyIds, (e) => {
        if (controller.signal.aborted) return;
        if (e.type === "answer") {
          setCompare((prev) => ({ ...prev, answer: e.answer, selected: firstSource(e.answer), loading: false,
                                  savedAt: null }));
          loadCompareSaved(false);
          refreshMe();
        } else if (e.type === "error") {
          setCompare((prev) => ({ ...prev, error: e.message, loading: false }));
        } else {
          setCompare((prev) => ({ ...prev, events: [...prev.events, e] }));
        }
      }, controller.signal);
      // The connection ended without an event (server restart, etc.)
      setCompare((prev) => (prev.loading ? { ...prev, loading: false, error: "The connection closed before an answer." } : prev));
    } catch (e) {
      if (controller.signal.aborted) return; // the user stopped it
      setCompare((prev) => ({ ...prev, loading: false, error: e instanceof Error ? e.message : String(e) }));
    }
  };
  const stopCompare = () => {
    compareAbort.current?.abort();
    // The agent on the server runs until it finishes the current step: only the screen stops waiting
    setCompare((prev) => ({ ...prev, loading: false, error: "Stopped." }));
  };

  // ---- Answer history (Phase 10-7): the last answer survives a refresh ----
  // restore: if no answer is shown for this folder, show again the latest answer whose documents have not changed (no LLM)
  const loadSaved = useCallback((cid: string, restore: boolean) => {
    listAnswers("ask", cid).then(async (list) => {
      setAsks((prev) => ({ ...prev, [cid]: { ...(prev[cid] ?? EMPTY_ASK), saved: list } }));
      const latest = list.find((s) => !s.stale);
      if (!restore || !latest) return;
      const r = await getAnswer<AskResponse>(latest.id);
      if (!showable(r.response)) { console.warn("saved answer cannot be shown:", latest.id, r.response); return; }
      setAsks((prev) => {
        const cur = prev[cid] ?? EMPTY_ASK;
        if (cur.answer || cur.loading) return prev; // the user asked something meanwhile
        return { ...prev, [cid]: { ...cur, answer: r.response, selected: firstSource(r.response), savedAt: r.created_at } };
      });
    }).catch(() => { /* questions still work without history */ });
  }, []);

  useEffect(() => {
    if (companyId && !asks[companyId]?.saved) loadSaved(companyId, true);
  }, [companyId, asks, loadSaved]);

  // Deleting history: fetch the list from the server again afterwards. The answer currently on screen stays
  const removeSaved = (ids: number[], reload: () => void) => {
    Promise.all(ids.map((id) => deleteAnswer(id).catch(() => { /* already gone: fine */ }))).finally(reload);
  };

  const openSaved = async (cid: string, id: number) => {
    try {
      const r = await getAnswer<AskResponse>(id);
      if (!showable(r.response)) throw new Error(`Saved answer ${id} cannot be shown. Ask the question again.`);
      setAsk(cid, { answer: r.response, selected: firstSource(r.response), savedAt: r.created_at, error: null });
    } catch (e) {
      setAsk(cid, { error: e instanceof Error ? e.message : String(e) });
    }
  };

  const loadCompareSaved = useCallback((restore: boolean) => {
    listAnswers("compare").then(async (list) => {
      setCompare((prev) => ({ ...prev, saved: list }));
      const latest = list.find((s) => !s.stale);
      if (!restore || !latest) return;
      const r = await getAnswer<CompareResponse>(latest.id);
      if (!showable(r.response)) { console.warn("saved comparison cannot be shown:", latest.id, r.response); return; }
      setCompare((prev) => (prev.answer || prev.loading ? prev
        : { ...prev, answer: r.response, selected: firstSource(r.response), savedAt: r.created_at }));
    }).catch(() => { /* comparisons still work without history */ });
  }, []);

  useEffect(() => {
    loadCompareSaved(true);
  }, [loadCompareSaved]);

  const openCompareSaved = async (id: number) => {
    try {
      const r = await getAnswer<CompareResponse>(id);
      if (!showable(r.response)) throw new Error(`Saved comparison ${id} cannot be shown. Ask the question again.`);
      setCompare((prev) => ({ ...prev, answer: r.response, selected: firstSource(r.response), savedAt: r.created_at,
                              error: null, events: [] }));
    } catch (e) {
      setCompare((prev) => ({ ...prev, error: e instanceof Error ? e.message : String(e) }));
    }
  };

  const saveSplit = (pct: number) => {
    try {
      localStorage.setItem(SPLIT_KEY, String(pct));
    } catch {
      /* fine if it cannot be remembered */
    }
  };
  const onPointerMove = (e: ReactPointerEvent) => {
    if (!dragging.current || !mainRef.current) return;
    const rect = mainRef.current.getBoundingClientRect();
    setLeftPct(clamp(((e.clientX - rect.left) / rect.width) * 100));
  };
  const onPointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    dragging.current = false;
    e.currentTarget.releasePointerCapture(e.pointerId);
    saveSplit(leftPct);
  };

  const current = (companyId && asks[companyId]) || EMPTY_ASK;
  const askSource = current.answer && current.selected ? (current.answer.sources[current.selected] ?? null) : null;
  const dashSource = (companyId && dashSources[companyId]) || null;
  const compareSource = compare.answer && compare.selected ? (compare.answer.sources[compare.selected] ?? null) : null;
  const tabSource = tab === "ask" ? askSource : tab === "compare" ? compareSource : dashSource;
  const source = opened ?? tabSource;
  useEffect(() => setOpened(null), [tabSource, tab, companyId]); // newly picked evidence wins
  const docs = (companyId && docsByCompany[companyId]) || [];
  const companyName = companies.find((c) => c.company_id === companyId)?.name ?? "";

  return (
    <div className="app">
      <header className="top">
        <h1>Evidence-Based Financial Report Analyst</h1>
        <nav>
          <button type="button" className={tab === "dashboard" ? "active" : ""} onClick={() => setTab("dashboard")}>Dashboard</button>
          <button type="button" className={tab === "ask" ? "active" : ""} onClick={() => setTab("ask")}>Ask</button>
          <button type="button" className={tab === "compare" ? "active" : ""} onClick={() => setTab("compare")}>Compare</button>
        </nav>
        <div className="account">
          {questionsLeft !== null && (
            <span className={`quota${questionsLeft === 0 ? " empty" : ""}`}
                  title={`Free plan: ${q!.limit} questions a day (Ask and Compare together). Resets at midnight UTC.`}>
              {questionsLeft} question{questionsLeft === 1 ? "" : "s"} left today
            </span>
          )}
          <button type="button" className="account-name" title="Account settings" onClick={() => { refreshMe(); setSettingsOpen(true); }}>
            {user.name || user.email}
          </button>
          <button type="button" onClick={onSignOut}>Sign out</button>
        </div>
        {settingsOpen && <Settings user={user} onChanged={onUserChange} onClose={() => setSettingsOpen(false)} />}
      </header>
      {offline && <p className="offline">Cannot reach the API server. Retrying every few seconds…</p>}
      <div className="toasts" aria-live="polite">
        {toasts.map((t) => (
          // Clicking goes to that folder. Disappears by itself after a few seconds
          <button key={t.id} type="button" className={`toast ${t.kind}`}
                  onClick={() => { selectCompany(t.companyId); setToasts((prev) => prev.filter((x) => x.id !== t.id)); }}>
            {t.kind === "ready" ? "✓ " : "✕ "}{t.text}
          </button>
        ))}
      </div>
      {/* When collapsed, drop the divider column itself. Hiding it with hidden leaves the column empty and pushes main into a zero-width column */}
      <div className="body" style={{ gridTemplateColumns: sideW ? `${sideW}px 6px 1fr` : "28px 1fr" }}>
      <Folders companies={companies} companyId={companyId} docs={docs} collapsed={!sideW} onToggle={toggleSide}
               onSelect={selectCompany}
               onChanged={(cid) => { refreshDocs(cid).catch(() => {}); refreshCompanies().catch(() => {}); refreshMe(); }}
               onCreated={(c) => { setCompanies((prev) => [...prev, c]); selectCompany(c.company_id); }}
               onDeleted={() => { refreshCompanies().catch(() => {}); }} movingTo={movingTo} isAdmin={user.is_admin}
               onOpen={(d) => setOpened({ kind: "document", doc_id: d.doc_id, label: docLabel(d), page: 1,
                                          heading: "", highlights: [] })} />
      {sideW > 0 && <div
        className="divider side"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize folders"
        tabIndex={0}
        onPointerDown={(e) => {
          draggingSide.current = true;
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          if (!draggingSide.current) return;
          const left = e.currentTarget.parentElement?.getBoundingClientRect().left ?? 0;
          setSideW(clampSide(e.clientX - left));
        }}
        onPointerUp={(e) => {
          draggingSide.current = false;
          e.currentTarget.releasePointerCapture(e.pointerId);
          saveSide(sideW);
        }}
        onKeyDown={(e) => {
          if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
          const next = clampSide(sideW + (e.key === "ArrowLeft" ? -10 : 10));
          setSideW(next);
          saveSide(next);
        }}
      />}
      <main ref={mainRef} style={{ gridTemplateColumns: `${leftPct}% 8px 1fr` }}>
        <div className="left">
          <div hidden={tab !== "dashboard"} className="panel">
            {companyId && (
              <Dashboard companyId={companyId} docs={docs}
                         onShow={(s) => setDashSources((prev) => ({ ...prev, [companyId]: s }))} onWhy={onAsk} />
            )}
          </div>
          <div hidden={tab !== "ask"} className="panel">
            <AnswerPanel key={companyId ?? "none"} companyId={companyId ?? ""} companyName={companyName} loading={current.loading}
                         error={current.error} answer={current.answer} selected={current.selected}
                         saved={current.saved ?? []} savedAt={current.savedAt}
                         onOpenSaved={(id) => companyId && openSaved(companyId, id)}
                         onDeleteSaved={(ids) => companyId && removeSaved(ids, () => loadSaved(companyId, false))}
                         onClearSaved={() => companyId && clearAnswers("ask", companyId)
                           .finally(() => loadSaved(companyId, false))}
                         onAsk={onAsk} onSelect={(id) => companyId && setAsk(companyId, { selected: id })} />
          </div>
          <div hidden={tab !== "compare"} className="panel">
            <ComparePanel companies={companies} state={compare} onAsk={onCompare} onStop={stopCompare}
                          onOpenSaved={openCompareSaved}
                          onDeleteSaved={(ids) => removeSaved(ids, () => loadCompareSaved(false))}
                          onClearSaved={() => clearAnswers("compare").finally(() => loadCompareSaved(false))}
                          onSelect={(id) => setCompare((prev) => ({ ...prev, selected: id }))} />
          </div>
        </div>
        <div
          className="divider"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize panels"
          aria-valuenow={Math.round(leftPct)}
          tabIndex={0}
          onPointerDown={(e) => {
            dragging.current = true;
            e.currentTarget.setPointerCapture(e.pointerId); // keeps dragging even if the mouse leaves the line
          }}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onKeyDown={(e) => {
            if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
            const next = clamp(leftPct + (e.key === "ArrowLeft" ? -2 : 2));
            setLeftPct(next);
            saveSplit(next);
          }}
        />
        <PdfViewer source={source} />
      </main>
      </div>
    </div>
  );
}