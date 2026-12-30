// Right side: one PDF page + highlight rectangles.
//
// Coordinate conversion: screen px = PDF points × scale, scale = drawn width on screen (px) / page's original width (pt).
// - Screen width: this pane's width (ResizeObserver) × zoom
// - Page's original width: not in the API. react-pdf reports it when it reads the page (originalWidth in onLoadSuccess)
// Coordinates follow PyMuPDF (origin at top left), so y is not flipped.
//
// Removing flicker (Phase 8-4 user feedback):
// 1) Double buffering: a new page/width is drawn offscreen and swapped in once fully drawn (onRenderSuccess).
//    Meanwhile the previous page stays visible. If only highlights change within the same page, nothing is redrawn.
// 2) Width jitter: a loop where the vertical scrollbar appears and disappears, changing the width -> redraw -> scrollbar changes.
//    Always reserve the scrollbar's room (scrollbar-gutter), round the width to 8px, and apply it only after resizing stops.
import { useCallback, useEffect, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import "react-pdf/dist/Page/TextLayer.css";
import type { Highlight, Source } from "./api";
import { firstTarget, pdfUrl } from "./api";

// The worker setup must live in this very file that uses react-pdf (react-pdf README)
pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).toString();

const ZOOMS = [0.75, 1, 1.25, 1.5, 2];

type Rendered = { docId: string; page: number; width: number; pageWidthPt: number };

export function PdfViewer({ source }: { source: Source | null }) {
  const [box, setBox] = useState<HTMLDivElement | null>(null); // the scroll pane (callback ref: remeasures even if the element changes)
  const [fitWidth, setFitWidth] = useState(800);
  const [zoom, setZoom] = useState(1);
  const [numPages, setNumPages] = useState(0);
  const [page, setPage] = useState(1);
  const [shown, setShown] = useState<Rendered | null>(null); // the page currently visible (fully drawn)
  const pendingWidthPt = useRef<number | null>(null);

  // The pane's width: only after resizing stops (150ms), in 8px steps
  useEffect(() => {
    if (!box) return;
    let timer: number | undefined;
    const observer = new ResizeObserver(([entry]) => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        const w = Math.round(Math.min(entry.contentRect.width - 24, 1000) / 8) * 8;
        setFitWidth((prev) => (Math.abs(prev - w) >= 8 ? w : prev));
      }, 150);
    });
    observer.observe(box);
    return () => {
      window.clearTimeout(timer);
      observer.disconnect();
    };
  }, [box]);

  // When the source changes, go to that source's first highlighted page (compared with the previous source during render: the pattern React's docs recommend)
  const [shownSource, setShownSource] = useState<Source | null>(null);
  if (source !== shownSource) {
    setShownSource(source);
    if (source) setPage(firstTarget(source).page);
  }

  const width = Math.round(fitWidth * zoom);
  const docId = source?.doc_id ?? null;
  const ready = shown !== null && shown.docId === docId;
  const needsRender = docId !== null && !(ready && shown.page === page && shown.width === width);

  const onRendered = useCallback(() => {
    if (docId && pendingWidthPt.current) {
      setShown({ docId, page, width, pageWidthPt: pendingWidthPt.current });
    }
  }, [docId, page, width]);

  // After swapping, scroll to the height of the first highlight
  useEffect(() => {
    if (!source || !shown || !box || shown.docId !== source.doc_id) return;
    const target = firstTarget(source);
    if (target.page === shown.page) {
      const scale = shown.width / shown.pageWidthPt;
      box.scrollTo({ top: Math.max(target.y * scale - 80, 0), behavior: "smooth" });
    }
  }, [source, shown, box]);

  const onPage = source && ready ? source.highlights.filter((h) => h.page === shown.page) : [];
  const otherPages = source ? [...new Set(source.highlights.map((h) => h.page))].filter((p) => p !== page) : [];

  return (
    <section className="pdf-viewer">
      <header>
        {source ? <strong>{source.label}</strong> : <span className="hint">No source selected</span>}
        {source && (
          <span>
            <button type="button" disabled={page <= 1} onClick={() => setPage(page - 1)} aria-label="Previous page">◀</button>
            p{page} / {numPages || "…"}
            <button type="button" disabled={numPages > 0 && page >= numPages} onClick={() => setPage(page + 1)} aria-label="Next page">▶</button>
          </span>
        )}
        <span className="zoom">
          <button type="button" disabled={zoom === ZOOMS[0]} aria-label="Zoom out"
                  onClick={() => setZoom(ZOOMS[Math.max(ZOOMS.indexOf(zoom) - 1, 0)])}>−</button>
          {Math.round(zoom * 100)}%
          <button type="button" disabled={zoom === ZOOMS[ZOOMS.length - 1]} aria-label="Zoom in"
                  onClick={() => setZoom(ZOOMS[Math.min(ZOOMS.indexOf(zoom) + 1, ZOOMS.length - 1)])}>+</button>
        </span>
        {needsRender && <span className="hint">Rendering…</span>}
        {otherPages.length > 0 && <span className="hint">also highlighted on p{otherPages.join(", p")}</span>}
      </header>

      {source?.kind === "computed" && <pre className="computed">{source.text}</pre>}

      <div className="pdf-scroll" ref={setBox}>
        {!source ? (
          <p className="hint empty">Click a card, a bar, a sentence or a source to see it highlighted in the report.</p>
        ) : (
          <Document file={pdfUrl(source.doc_id)} onLoadSuccess={(pdf) => setNumPages(pdf.numPages)}
                    loading={<p className="hint">Opening {source.label.split(" p")[0]}…</p>}>
            <div className="page-wrap">
              {ready && (
                <>
                  <Page key={`shown-${shown.page}-${shown.width}`} pageNumber={shown.page} width={shown.width}
                        renderAnnotationLayer={false} loading="" />
                  {onPage.map((h, i) => <Box key={i} h={h} scale={shown.width / shown.pageWidthPt} />)}
                </>
              )}
              {needsRender && (
                // Drawn invisibly. Once fully drawn, onRendered swaps it with the "visible page" above
                <div className={ready ? "page-pending" : undefined}>
                  <Page key={`pending-${docId}-${page}-${width}`} pageNumber={page} width={width}
                        renderAnnotationLayer={false} loading=""
                        onLoadSuccess={(p) => { pendingWidthPt.current = p.originalWidth; }}
                        onRenderSuccess={onRendered} />
                </div>
              )}
            </div>
          </Document>
        )}
      </div>
    </section>
  );
}

function Box({ h, scale }: { h: Highlight; scale: number }) {
  const [x0, y0, x1, y1] = h.bbox;
  return (
    <div className={`hl hl-${h.level}`}
         style={{ left: x0 * scale, top: y0 * scale, width: (x1 - x0) * scale, height: (y1 - y0) * scale }} />
  );
}