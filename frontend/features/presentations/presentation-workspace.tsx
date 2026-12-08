"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, Download, Plus, RefreshCw, Trash2 } from "lucide-react";

import { saveBlobAsFile } from "../../app/download-file";
import { toUserMessage } from "../../app/errors";
import { countCodePoints } from "../../app/input-limits";
import { formatReportTime } from "../../app/report-time";
import {
  cancelPresentation, confirmPresentationOutline, deletePresentation, downloadPresentationPptxBlob,
  fetchPresentationCatalog, fetchPresentationDetail, fetchPresentationSlidePreviewBlob,
  isRunningPresentation, listNotebookPresentations, PRESENTATION_INPUT_LIMITS,
  retryPresentation, revisePresentationSlide, revertPresentationSlide, updatePresentationFramework,
  type PresentationActivityItem, type PresentationCatalogResponse, type PresentationDetail, type PresentationFrameworkUpdateRequest, type PresentationOutline,
  type PresentationOutlineUpdateRequest, type PresentationSlideOutline, type PresentationSlidePreview,
  type PresentationSlideReviseRequest,
  type PresentationSourceMaterials, type PresentationStyleConfig, type PresentationSummary,
} from "./presentation-api";

const POLL_MS = 2_000;
const FEEDBACK_MS = 2_500;
const ACTIVITY_TIME = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const STATUS_LABEL = {
  planning: "规划中", outline_ready: "待审大纲", generating: "绘制中",
  done: "已完成", failed: "生成失败", cancelled: "已取消",
};
const STAGE_LABEL: Record<string, string> = {
  planning: "正在规划大纲", drawing: "正在绘制幻灯片", checking: "正在检查幻灯片",
  repairing: "正在修正幻灯片", exporting: "正在导出演示文稿",
  revising: "正在调整幻灯片",
  updating_framework: "正在调整框架",
};
const ROLE_OPTIONS = {
  cover: "封面", toc: "目录", section: "章节页", content: "内容页", ending: "结束页",
};

type Feedback = { text: string; failed?: boolean };

function ActionFeedback({ result }: { result?: Feedback }) {
  return <span className={result?.failed ? "presentation-error" : "presentation-result"} role="status">{result?.text}</span>;
}

function PresentationElapsed({ startedAt }: { startedAt: string }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - Date.parse(startedAt)) / 1_000));
  return <small className="presentation-muted">已运行 {Math.floor(seconds / 60)} 分 {seconds % 60} 秒</small>;
}

function PresentationActivity({ entries }: { entries: PresentationActivityItem[] }) {
  const list = useRef<HTMLOListElement>(null);
  const latestTimestamp = entries.at(-1)?.timestamp;
  useLayoutEffect(() => {
    if (list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [latestTimestamp, entries.length]);

  if (entries.length === 0) return <small className="presentation-muted">正在启动演示文稿引擎…</small>;
  return <section className="presentation-activity" aria-label="实时执行动态">
    <h3>实时执行动态</h3>
    <ol ref={list} role="log" aria-label="执行记录" tabIndex={0}>
      {entries.map(({ timestamp, stage, message }) => <li key={`${timestamp}:${stage}:${message}`}>
        <span className="presentation-activity-dot" aria-hidden="true" />
        <time dateTime={timestamp}>{ACTIVITY_TIME.format(new Date(timestamp))}</time>
        <span>{message}</span>
      </li>)}
    </ol>
  </section>;
}

type OutlineSlideDraft = PresentationSlideOutline & { pointsText: string };
const readPoints = (value: string) => value.split("\n").filter((point) => point.trim());
const draftPoints = (slide: OutlineSlideDraft) => slide.pointsText === slide.key_points.join("\n")
  ? slide.key_points : readPoints(slide.pointsText);

function sameSlideContent(slide: OutlineSlideDraft, previous: PresentationSlideOutline) {
  return slide.role === previous.role && slide.title === previous.title
    && slide.visual_notes === previous.visual_notes
    && JSON.stringify(draftPoints(slide)) === JSON.stringify(previous.key_points)
    && JSON.stringify(slide.image_refs) === JSON.stringify(previous.image_refs);
}

function OutlineEditor({ outline, maxSlides, blocked, busy, confirming, cancelling, result, framework, onConfirm, onCancel }: {
  outline: PresentationOutline;
  maxSlides: number;
  blocked: boolean;
  busy: boolean;
  confirming: boolean;
  cancelling: boolean;
  result?: Feedback;
  framework?: { catalog: PresentationCatalogResponse; config: PresentationStyleConfig; onApply: (draft: PresentationFrameworkUpdateRequest) => void };
  onConfirm?: (draft: PresentationOutlineUpdateRequest) => void;
  onCancel: () => void;
}) {
  const [title, setTitle] = useState(outline.title);
  const [subtitle, setSubtitle] = useState(outline.subtitle);
  const [slides, setSlides] = useState<OutlineSlideDraft[]>(() => outline.slides.map((slide) => ({
    ...slide, pointsText: slide.key_points.join("\n"),
  })));
  const nextPageKey = useRef(Math.max(...outline.slides.map((slide) => slide.page_number)) + 1);
  const [style, setStyle] = useState(framework?.config.visual_style ?? "");
  const [mode, setMode] = useState(framework?.config.mode ?? "");
  const [canvas, setCanvas] = useState<PresentationStyleConfig["canvas_format"]>(framework?.config.canvas_format ?? "ppt169");
  const [supplement, setSupplement] = useState(false);
  const limits = PRESENTATION_INPUT_LIMITS;
  const tooLong = countCodePoints(title) > limits.title || countCodePoints(subtitle) > limits.subtitle || slides.some((slide) =>
    countCodePoints(slide.title) > limits.title || countCodePoints(slide.visual_notes) > limits.visualNotes
    || countCodePoints(slide.speaker_notes) > limits.speakerNotes);
  const invalid = tooLong || !title.trim() || slides.length > maxSlides || slides.some((slide) =>
    !slide.title.trim() || draftPoints(slide).length > limits.keyPoints);
  const fullRedraw = Boolean(framework && (style !== framework.config.visual_style || canvas !== framework.config.canvas_format));
  const originalById = new Map(outline.slides.filter((slide) => slide.slide_id).map((slide) => [slide.slide_id, slide]));
  const changedCount = framework ? slides.filter((slide) => {
    const previous = originalById.get(slide.slide_id);
    return !previous || !sameSlideContent(slide, previous);
  }).length : 0;
  const canSupplement = fullRedraw || changedCount > 0;

  function updateSlide(pageKey: number, patch: Partial<OutlineSlideDraft>) {
    setSlides((current) => current.map((slide) => slide.page_number === pageKey ? { ...slide, ...patch } : slide));
  }

  function addSlide() {
    const pageNumber = nextPageKey.current++;
    setSlides((current) => [...current, {
      ...(framework ? { slide_id: "" } : {}),
      page_number: pageNumber, role: "content", title: "", key_points: [], pointsText: "",
      visual_notes: "", image_refs: [], speaker_notes: "",
    }]);
  }

  function moveSlide(index: number, offset: number) {
    setSlides((current) => {
      const next = [...current];
      const target = index + offset;
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (blocked || busy || invalid) return;
    const draft = { title, subtitle, slides: slides.map(({ pointsText, ...slide }, index) => ({
      ...slide, page_number: index + 1,
      key_points: draftPoints({ ...slide, pointsText }),
    })) };
    if (framework) {
      framework.onApply({
        ...draft, visual_style: style, mode, canvas_format: canvas, supplement_from_notebook: canSupplement && supplement,
      });
    } else {
      onConfirm?.(draft);
    }
  }

  return (
    <form className="presentation-stack" onSubmit={submit}>
      <fieldset className="presentation-stack" disabled={busy}>
        <legend>{framework ? "调整框架" : "审阅大纲"}</legend>
        <div className="presentation-fields">
          <label className="presentation-field">主标题<input value={title} required aria-invalid={countCodePoints(title) > limits.title} onChange={(event) => setTitle(event.target.value)} /></label>
          <label className="presentation-field">副标题<input value={subtitle} aria-invalid={countCodePoints(subtitle) > limits.subtitle} onChange={(event) => setSubtitle(event.target.value)} /></label>
        </div>
        {framework && <div className="presentation-fields">
          <label className="presentation-field">视觉风格
            <select value={style} onChange={(event) => setStyle(event.target.value)}>
              {framework.catalog.visual_styles.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          <label className="presentation-field">论证方式
            <select value={mode} onChange={(event) => setMode(event.target.value)}>
              {framework.catalog.modes.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          <label className="presentation-field">画幅比例
            <select value={canvas} onChange={(event) => setCanvas(event.target.value as PresentationStyleConfig["canvas_format"])}>
              <option value="ppt169">16:9</option><option value="ppt43">4:3</option>
            </select>
          </label>
        </div>}
        <ol className="presentation-stack presentation-outline">
          {slides.map((slide, index) => {
            const key = slide.page_number;
            const tooManyPoints = (framework ? draftPoints(slide) : readPoints(slide.pointsText)).length > limits.keyPoints;
            return (
              <li key={key} className="presentation-stack">
                <div className="presentation-page-heading">
                  <strong>第 {index + 1} 页</strong>
                  <div className="presentation-actions presentation-page-order">
                    {framework && <>
                      <button type="button" className="sort-button" disabled={index === 0} onClick={() => moveSlide(index, -1)}>上移</button>
                      <button type="button" className="sort-button" disabled={index === slides.length - 1} onClick={() => moveSlide(index, 1)}>下移</button>
                    </>}
                    <button type="button" className="sort-button" disabled={slides.length === 1}
                      onClick={() => setSlides((current) => current.filter((item) => item.page_number !== key))}>删除此页</button>
                  </div>
                </div>
                <div className="presentation-fields">
                  <label className="presentation-field">页面角色
                    <select value={slide.role} onChange={(event) => updateSlide(key, { role: event.target.value as PresentationSlideOutline["role"] })}>
                      {Object.entries(ROLE_OPTIONS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </label>
                  <label className="presentation-field">页标题<input value={slide.title} required aria-invalid={countCodePoints(slide.title) > limits.title}
                    onChange={(event) => updateSlide(key, { title: event.target.value })} /></label>
                </div>
                <label className="presentation-field">要点（每行一条，最多 {limits.keyPoints} 条）
                  <textarea rows={3} value={slide.pointsText} aria-invalid={tooManyPoints}
                    onChange={(event) => updateSlide(key, { pointsText: event.target.value })} />
                  {tooManyPoints && <span className="presentation-error">请合并或删除超出的要点。</span>}
                </label>
                <div className="presentation-fields">
                  <label className="presentation-field">视觉说明<textarea rows={2} value={slide.visual_notes} aria-invalid={countCodePoints(slide.visual_notes) > limits.visualNotes}
                    onChange={(event) => updateSlide(key, { visual_notes: event.target.value })} /></label>
                  <label className="presentation-field">演讲备注<textarea rows={2} value={slide.speaker_notes} aria-invalid={countCodePoints(slide.speaker_notes) > limits.speakerNotes}
                    onChange={(event) => updateSlide(key, { speaker_notes: event.target.value })} /></label>
                </div>
              </li>
            );
          })}
        </ol>
        <div className="presentation-actions">
          <button className="sort-button" type="button" disabled={slides.length >= maxSlides} onClick={addSlide}><Plus size={16} />{framework ? "新增页面" : "新增一页"}</button>
          <small>{slides.length} / {maxSlides} 页</small>
        </div>
        {framework && <>
          <p className={`presentation-framework-summary${fullRedraw ? " presentation-notice" : ""}`} role="status">
            {fullRedraw ? `更改视觉风格或画幅将重绘全部 ${slides.length} 页`
              : changedCount ? `将增量重绘 ${changedCount} 页，其余 ${slides.length - changedCount} 页保持原样`
                : "仅调整页面顺序或备注，无需重绘，将快速重新导出"}
          </p>
          <label className="presentation-framework-supplement">
            <input type="checkbox" checked={canSupplement && supplement} disabled={!canSupplement}
              onChange={(event) => setSupplement(event.target.checked)} />
            为新增或修改的页面从笔记本检索补充信息
          </label>
        </>}
      </fieldset>
      {tooLong && <p role="status" className="presentation-error">请缩短超出字数的内容。主标题和页标题最多 {limits.title} 字，副标题最多 {limits.subtitle} 字，视觉说明最多 {limits.visualNotes} 字，演讲备注最多 {limits.speakerNotes} 字。</p>}
      <div className="presentation-actions">
        <button type="submit" className="button" disabled={blocked || busy || invalid}>{confirming ? "正在提交…" : framework ? "应用框架调整" : "确认大纲并开始绘制"}</button>
        <button type="button" className="sort-button" disabled={busy} onClick={onCancel}>{framework ? "返回预览" : cancelling ? "正在取消…" : "取消"}</button>
        <ActionFeedback result={result} />
      </div>
    </form>
  );
}

type OpenSource = (sourceId: string, elementId?: string) => void;

function SourceMaterials({ materials, onOpenSource }: {
  materials: PresentationSourceMaterials | null | undefined;
  onOpenSource?: OpenSource;
}) {
  if (!materials) return <p className="presentation-muted">这份较早生成的演示文稿未保存原始素材快照。</p>;
  return (
    <div className="presentation-stack presentation-source-materials">
      <section><h3>原始问题</h3><p>{materials.question}</p></section>
      <section><h3>原始回答</h3><p>{materials.answer}</p></section>
      {materials.citations.length > 0 && <section>
        <h3>引用来源</h3>
        <ul>
          {materials.citations.map((citation, index) => {
            const name = citation.source_file_name || citation.label || "引用来源";
            return <li key={index}>
              {citation.source_id && onOpenSource ? (
                <button type="button" className="link-button" onClick={() => onOpenSource(citation.source_id, citation.element_id || undefined)}>{name}</button>
              ) : <strong>{name}</strong>}
              {citation.location_label && <small className="presentation-muted">{citation.location_label}</small>}
              {citation.quoted_span && <blockquote>{citation.quoted_span}</blockquote>}
            </li>;
          })}
        </ul>
      </section>}
    </div>
  );
}

function PresentationLightbox({ job, slide, index, preview, downloadControl, canMoveBack, canMoveForward, onMove, onClose }: {
  job: PresentationDetail;
  slide: PresentationSlidePreview;
  index: number;
  preview: ReactNode;
  downloadControl: ReactNode;
  canMoveBack: boolean;
  canMoveForward: boolean;
  onMove: (delta: number) => void;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const surfaceRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const leavingNativeFullscreen = useRef(false);
  const [showNotes, setShowNotes] = useState(false);
  const [nativeFullscreen, setNativeFullscreen] = useState(false);
  const [fullscreenPending, setFullscreenPending] = useState(false);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    const surface = surfaceRef.current;
    if (!dialog || !surface) return;
    const trigger = document.activeElement;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    closeRef.current?.focus();
    let wasFullscreen = false;
    function syncFullscreen() {
      const isFullscreen = document.fullscreenElement === surface;
      // The browser can consume Esc before dispatching keydown to the stage.
      if (wasFullscreen && !isFullscreen && !leavingNativeFullscreen.current) onClose();
      wasFullscreen = isFullscreen;
      leavingNativeFullscreen.current = false;
      setNativeFullscreen(isFullscreen);
    }
    document.addEventListener("fullscreenchange", syncFullscreen);
    return () => {
      document.removeEventListener("fullscreenchange", syncFullscreen);
      if (document.fullscreenElement === surface) void document.exitFullscreen?.().catch(() => {});
      dialog.close?.();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  }, [onClose]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      switch (event.key) {
        case "Escape": if (!event.repeat) onClose(); break;
        case "ArrowLeft": onMove(-1); break;
        case "ArrowRight":
        case " ": onMove(1); break;
        default: return;
      }
      event.preventDefault();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, onMove]);

  async function toggleFullscreen() {
    const surface = surfaceRef.current;
    if (!surface?.requestFullscreen) return;
    setFullscreenPending(true);
    try {
      if (document.fullscreenElement === surface) {
        leavingNativeFullscreen.current = true;
        await document.exitFullscreen();
      } else {
        await surface.requestFullscreen();
      }
    } catch {
      // The viewport-sized stage stays available when the browser rejects fullscreen.
      leavingNativeFullscreen.current = false;
    } finally {
      setFullscreenPending(false);
    }
  }

  return (
    <dialog ref={dialogRef} className="presentation-lightbox" aria-label="全屏放映" aria-modal="true"
      onCancel={(event) => { event.preventDefault(); onClose(); }}>
      <div ref={surfaceRef} className="presentation-lightbox-surface">
        <header className="presentation-lightbox-toolbar">
          <strong>{job.title}</strong>
          <span aria-live="polite">{index + 1} / {job.slides.length}</span>
          <div className="presentation-actions">
            <button type="button" className="sort-button" aria-pressed={showNotes} onClick={() => setShowNotes((value) => !value)}>备注</button>
            <button type="button" className="sort-button" disabled={fullscreenPending} onClick={toggleFullscreen}>{nativeFullscreen ? "退出浏览器全屏" : "浏览器全屏"}</button>
            {downloadControl}
            <button type="button" ref={closeRef} className="sort-button" onClick={onClose}>退出（Esc）</button>
          </div>
        </header>
        <div className="presentation-lightbox-stage">
          <button type="button" className="icon-button" aria-label="上一页" disabled={!canMoveBack} onClick={() => onMove(-1)}><ChevronLeft /></button>
          <div className={`presentation-lightbox-canvas${job.style_config.canvas_format === "ppt43" ? " is-standard" : ""}`}>
            <div className="presentation-lightbox-slide">{preview}</div>
          </div>
          <button type="button" className="icon-button" aria-label="下一页" disabled={!canMoveForward} onClick={() => onMove(1)}><ChevronRight /></button>
        </div>
        {showNotes && <aside className="presentation-lightbox-notes" aria-label="演讲备注">
          <strong>{slide.title}</strong><p>{slide.speaker_notes || "本页暂无演讲备注。"}</p>
        </aside>}
      </div>
    </dialog>
  );
}

function SlideAdjustment({ slide, disabled, submitting, reverting, result, onRevise, onRevert }: {
  slide: PresentationSlidePreview;
  disabled: boolean;
  submitting: boolean;
  reverting: boolean;
  result?: Feedback;
  onRevise: (request: PresentationSlideReviseRequest) => void;
  onRevert: () => void;
}) {
  const [instruction, setInstruction] = useState("");
  const [supplement, setSupplement] = useState(false);
  const title = `调整第 ${slide.page_number} 页`;
  const placeholder = `输入对第 ${slide.page_number} 页的调整要求（如精简文字、改为左右对比、突出关键指标）`;
  const limit = PRESENTATION_INPUT_LIMITS.instructions;
  const tooLong = countCodePoints(instruction) > limit;
  const canSubmit = !disabled && instruction.trim() && !tooLong;
  return (
    <form className="presentation-adjustment" aria-label={title} onSubmit={(event) => {
      event.preventDefault();
      if (canSubmit) onRevise({ instruction, supplement_from_notebook: supplement });
    }}>
      <label>
        <strong>{title}</strong>
        <textarea value={instruction} placeholder={placeholder} aria-invalid={tooLong}
          rows={3} disabled={disabled} onChange={(event) => setInstruction(event.target.value)} />
      </label>
      <label className="presentation-adjustment-option">
        <input type="checkbox" checked={supplement} disabled={disabled} onChange={(event) => setSupplement(event.target.checked)} />
        从笔记本检索补充信息
      </label>
      <div className="presentation-actions">
        <button className="button" type="submit" disabled={!canSubmit}>{submitting ? "正在提交…" : "修改这一页"}</button>
        {slide.can_revert && <button className="sort-button" type="button" onClick={onRevert} disabled={disabled}>
          {reverting ? "正在恢复…" : "撤销上次修改"}
        </button>}
        <ActionFeedback result={result} />
      </div>
      {tooLong && <p className="presentation-error" role="status">请将调整要求缩短至 {limit} 字以内。</p>}
    </form>
  );
}

function SlidePreview({ job, notebookId, live, downloadControl, trailingActions, progress, onOpenSource, renderAdjustment }: {
  job: PresentationDetail;
  notebookId: string;
  live: boolean;
  downloadControl: ReactNode;
  trailingActions: ReactNode;
  progress?: ReactNode;
  onOpenSource?: OpenSource;
  renderAdjustment: (slide: PresentationSlidePreview) => ReactNode;
}) {
  const [selection, setSelection] = useState<number>();
  const [showMaterials, setShowMaterials] = useState(false);
  const [presenting, setPresenting] = useState(false);
  const available = job.status === "planning" ? [] : job.slides.flatMap((slide, position) =>
    !live || slide.has_preview ? [position] : []);
  const index = selection !== undefined && available.includes(selection) ? selection : available[0] ?? 0;
  const position = available.indexOf(index);
  const previous = available[position - 1];
  const next = available[position + 1];
  const slide = position === -1 ? undefined : job.slides[index];
  const page = slide?.has_preview ? slide.page_number : undefined;
  const revision = slide?.revision ?? 0;
  const [retry, setRetry] = useState(0);
  const [preview, setPreview] = useState<{ page: number; revision: number; attempt: number; url?: string; failureText?: string }>();
  const [dismissedNotice, setDismissedNotice] = useState<string>();
  const id = job.id;
  const slideCount = job.slides.length;
  const select = useCallback((target: number) => {
    if (target !== index) setPreview(undefined);
    setSelection(target);
  }, [index]);
  const move = useCallback((delta: number) => {
    const target = delta < 0 ? previous : next;
    if (target !== undefined) select(target);
  }, [previous, next, select]);
  const closePresentation = useCallback(() => setPresenting(false), []);

  useEffect(() => {
    if (page === undefined) return;
    const controller = new AbortController();
    let url: string | undefined;
    fetchPresentationSlidePreviewBlob(notebookId, id, page, controller.signal).then((blob) => {
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob);
      setPreview({ page, revision, attempt: retry, url });
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setPreview({ page, revision, attempt: retry, failureText: toUserMessage(error, "无法加载这一页，请重试。") });
    });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, notebookId, page, revision, retry]);

  const current = preview?.page === page && preview?.revision === revision && preview?.attempt === retry ? preview : undefined;
  const image = current?.url && slide && (
    // eslint-disable-next-line @next/next/no-img-element -- The SVG is an authenticated, browser-local Blob URL.
    <img className="presentation-slide-img" src={current.url} alt={slide.title} />
  );
  const previewStatus = current?.failureText ? <p className="presentation-error">{current.failureText}<button type="button" className="link-button inline-action" onClick={() => setRetry((value) => value + 1)}>重试</button></p>
    : <p className="presentation-muted" role="status">{page === undefined ? "这一页暂无预览。" : "正在加载预览…"}</p>;
  const canPresent = job.slides.some((item) => item.has_preview);
  return (
    <>
      <div className="presentation-stack" inert={presenting || undefined}>
        {progress}
        {(!live || slide) && <>
          <div className="presentation-actions">
            {downloadControl}
            <button type="button" className="sort-button" disabled={!canPresent} onClick={() => setPresenting(true)}>全屏放映</button>
            {trailingActions}
          </div>
          {slide ? <>
            <div className="presentation-preview-layout">
              <div className={`presentation-preview-frame${job.style_config.canvas_format === "ppt43" ? " is-standard" : ""}`}>
                {image ? <button type="button" className="presentation-zoom" aria-label="放大查看幻灯片" onClick={() => setPresenting(true)}>{image}</button> : previewStatus}
              </div>
              <nav className="presentation-preview-pages" aria-label="幻灯片页码">
                {job.slides.map((item, itemIndex) => {
                  const pending = live && !item.has_preview;
                  return (
                    <button type="button" className={pending ? "sort-button is-pending" : "sort-button"} key={item.page_number}
                      aria-current={itemIndex === index ? "page" : undefined} title={pending ? "绘制中" : undefined}
                      aria-label={pending ? `第 ${item.page_number} 页绘制中` : `第 ${item.page_number} 页 · ${item.title}`}
                      onClick={() => select(itemIndex)} disabled={pending || (!live && itemIndex === index)}>{item.page_number}</button>
                  );
                })}
              </nav>
            </div>
            <div className="presentation-actions">
              <button type="button" className="sort-button" disabled={previous === undefined} onClick={() => move(-1)}><ChevronLeft size={16} />上一页</button>
              <span>{index + 1} / {slideCount} 页</span>
              <button type="button" className="sort-button" disabled={next === undefined} onClick={() => move(1)}>下一页<ChevronRight size={16} /></button>
            </div>
          </> : <p className="presentation-muted">这份演示文稿暂无可预览的幻灯片。</p>}
          {job.status === "done" && <>
            {job.revision_notice && dismissedNotice !== job.updated_at && (
              <div className="presentation-notice presentation-adjustment-notice">
                <p role="status">{job.revision_notice}</p>
                <button type="button" className="link-button" onClick={() => setDismissedNotice(job.updated_at)}>关闭</button>
              </div>
            )}
            {slide && renderAdjustment(slide)}
          </>}
          {live ? slide && <div className="presentation-slide-notes">
            <h3>{slide.title}</h3>
            {job.style_config.with_notes && slide.speaker_notes && <p>{slide.speaker_notes}</p>}
          </div> : <>
            <div className="presentation-detail-tabs" role="group" aria-label="演示文稿资料">
              <button type="button" className="sort-button" aria-pressed={!showMaterials} onClick={() => setShowMaterials(false)}>演讲备注</button>
              <button type="button" className="sort-button" aria-pressed={showMaterials} onClick={() => setShowMaterials(true)}>原始素材</button>
            </div>
            {showMaterials ? <SourceMaterials materials={job.source_materials} onOpenSource={onOpenSource} /> : (
              <div className="presentation-slide-notes">
                {slide && <h3>{slide.title}</h3>}
                <p>{slide?.speaker_notes || "本页暂无演讲备注。"}</p>
              </div>
            )}
          </>}
        </>}
      </div>
      {presenting && slide && <PresentationLightbox job={job} slide={slide} index={index} preview={image || previewStatus}
        downloadControl={downloadControl} canMoveBack={previous !== undefined} canMoveForward={next !== undefined}
        onMove={move} onClose={closePresentation} />}
    </>
  );
}

type WorkspaceProps = {
  notebookId: string;
  selectedPresentationId: string | null;
  onSelectPresentation: (id: string | null) => void;
  onOpenAsk: () => void;
  onReconfigure: (answerId: string) => void;
  onOpenSource?: OpenSource;
};

type Operation = {
  action: "confirm" | "cancel" | "retry" | "delete" | "download" | "revise" | "revert" | "framework";
  id: string;
  source?: "list" | "detail";
  page?: number;
};

export function PresentationWorkspace(props: WorkspaceProps) {
  return <NotebookPresentationWorkspace key={props.notebookId} {...props} />;
}

function NotebookPresentationWorkspace({
  notebookId, selectedPresentationId, onSelectPresentation, onOpenAsk, onReconfigure, onOpenSource,
}: WorkspaceProps) {
  const [jobs, setJobs] = useState<PresentationSummary[]>([]);
  const [catalog, setCatalog] = useState<PresentationCatalogResponse>();
  const [catalogError, setCatalogError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [listResult, setListResult] = useState<{ attempt: number; failureText?: string }>();
  const [detailResult, setDetailResult] = useState<{ id: string; attempt: number; job?: PresentationDetail; failureText?: string }>();
  const [pollError, setPollError] = useState<{ id: string; text: string }>();
  const [busy, setBusy] = useState<Operation>();
  const [feedback, setFeedback] = useState<Operation & Feedback>();
  const [refreshFeedback, setRefreshFeedback] = useState("");
  const [cancelRequested, setCancelRequested] = useState<string[]>([]);
  const [frameworkEditor, setFrameworkEditor] = useState<string>();
  const deletedIds = useRef(new Set<string>());
  const busyRef = useRef(false);
  const activeRef = useRef<AbortController>(null);
  const feedbackTimer = useRef<number>(undefined);
  const submittedRevision = useRef<{ id: string; page: number; revision: number }>(null);
  const selectedId = selectedPresentationId ?? jobs[0]?.id;
  const selectedIdRef = useRef(selectedId);
  const details = detailResult?.id === selectedId ? detailResult : undefined;
  const job = details?.job;
  const loadingList = listResult?.attempt !== refresh;
  const loadingDetail = Boolean(selectedId && details?.attempt !== refresh);
  const running = Boolean(job && isRunningPresentation(job));

  useLayoutEffect(() => {
    const active = new AbortController();
    activeRef.current = active;
    return () => {
      active.abort();
      window.clearTimeout(feedbackTimer.current);
    };
  }, []);

  useLayoutEffect(() => {
    selectedIdRef.current = selectedId;
  }, [selectedId]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    listNotebookPresentations(notebookId, signal).then((records) => {
      if (signal.aborted) return;
      setJobs(records);
      setListResult({ attempt: refresh });
    }).catch((error: unknown) => {
      if (!signal.aborted) setListResult({ attempt: refresh, failureText: toUserMessage(error, "无法加载演示文稿列表，请重试。") });
    });
    fetchPresentationCatalog(signal).then((data) => {
      if (signal.aborted) return;
      setCatalog(data);
      setCatalogError("");
    }).catch((error: unknown) => {
      if (!signal.aborted) setCatalogError(toUserMessage(error, "无法加载演示文稿配置，请重试。"));
    });
    return () => controller.abort();
  }, [notebookId, refresh]);

  useEffect(() => {
    if (!refresh || loadingList || listResult?.failureText) return;
    setRefreshFeedback("已刷新");
    const timer = window.setTimeout(() => setRefreshFeedback(""), FEEDBACK_MS);
    return () => window.clearTimeout(timer);
  }, [loadingList, listResult?.failureText, refresh]);

  const updateJob = useCallback((updated: PresentationDetail) => {
    if (deletedIds.current.has(updated.id)) return;
    if (selectedIdRef.current === updated.id) setDetailResult({ id: updated.id, attempt: refresh, job: updated });
    if (!isRunningPresentation(updated)) {
      setCancelRequested((current) => current.filter((id) => id !== updated.id));
      const submitted = submittedRevision.current;
      if (submitted?.id === updated.id) {
        submittedRevision.current = null;
        const slide = updated.slides.find((item) => item.page_number === submitted.page);
        if (selectedIdRef.current === updated.id && (slide?.revision ?? 0) > submitted.revision) {
          window.clearTimeout(feedbackTimer.current);
          setFeedback({ action: "revise", id: submitted.id, page: submitted.page, text: "已修改这一页" });
          feedbackTimer.current = window.setTimeout(() => setFeedback(undefined), FEEDBACK_MS);
        }
      }
    }
    setJobs((records) => records.some((record) => record.id === updated.id)
      ? records.map((record) => record.id === updated.id ? updated : record)
      : [updated, ...records]);
  }, [refresh]);

  useEffect(() => {
    if (!selectedId || loadingList) return;
    const controller = new AbortController();
    fetchPresentationDetail(notebookId, selectedId, controller.signal).then((updated) => {
      if (!controller.signal.aborted && selectedIdRef.current === selectedId) updateJob(updated);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted && selectedIdRef.current === selectedId) {
        setDetailResult({ id: selectedId, attempt: refresh, failureText: toUserMessage(error, "无法加载这份演示文稿，请重试。") });
      }
    });
    return () => controller.abort();
  }, [loadingList, notebookId, refresh, selectedId, updateJob]);

  useEffect(() => {
    if (!selectedId || !running || loadingList || loadingDetail || busy) return;
    const controller = new AbortController();
    let timer = window.setTimeout(poll, POLL_MS);
    async function poll() {
      if (!selectedId) return;
      try {
        const updated = await fetchPresentationDetail(notebookId, selectedId, controller.signal);
        if (controller.signal.aborted || busyRef.current || selectedIdRef.current !== selectedId) return;
        setPollError(undefined);
        updateJob(updated);
        if (!isRunningPresentation(updated)) return;
      } catch (error) {
        if (controller.signal.aborted || busyRef.current || selectedIdRef.current !== selectedId) return;
        setPollError({ id: selectedId, text: toUserMessage(error, "无法刷新生成进度，稍后会自动重试。") });
      }
      timer = window.setTimeout(poll, POLL_MS);
    }
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [busy, loadingDetail, loadingList, notebookId, running, selectedId, updateJob]);

  const hasBackgroundRunning = jobs.some((item) => isRunningPresentation(item) && item.id !== selectedId);
  useEffect(() => {
    if (!hasBackgroundRunning || loadingList || busy) return;
    const controller = new AbortController();
    let timer = window.setTimeout(pollList, POLL_MS);
    async function pollList() {
      try {
        const summaries = await listNotebookPresentations(notebookId, controller.signal);
        if (controller.signal.aborted || busyRef.current) return;
        setListResult((current) => current ? { ...current, jobs: summaries } : current);
        if (!summaries.some((item) => isRunningPresentation(item) && item.id !== selectedIdRef.current)) return;
      } catch {
        if (controller.signal.aborted || busyRef.current) return;
      }
      timer = window.setTimeout(pollList, POLL_MS);
    }
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [busy, hasBackgroundRunning, loadingList, notebookId]);

  function refreshWorkspace() {
    setRefreshFeedback("");
    setPollError(undefined);
    setRefresh((value) => value + 1);
  }

  async function perform<T>(operation: Operation, request: (signal: AbortSignal) => Promise<T>, apply: (value: T) => string, fallback: string) {
    const signal = activeRef.current?.signal;
    if (!signal || signal.aborted || busyRef.current || loadingList) return;
    busyRef.current = true;
    setBusy(operation);
    setFeedback(undefined);
    window.clearTimeout(feedbackTimer.current);
    try {
      const value = await request(signal);
      if (!signal.aborted) setFeedback({ ...operation, text: apply(value) });
    } catch (error) {
      if (!signal.aborted) setFeedback({ ...operation, text: toUserMessage(error, fallback), failed: true });
    } finally {
      busyRef.current = false;
      if (!signal.aborted) {
        setBusy(undefined);
        feedbackTimer.current = window.setTimeout(() => setFeedback(undefined), FEEDBACK_MS);
      }
    }
  }

  function confirm(id: string, draft: PresentationOutlineUpdateRequest) {
    return perform({ action: "confirm", id }, () => confirmPresentationOutline(notebookId, id, draft), (updated) => {
      updateJob(updated);
      return "已确认大纲";
    }, "无法确认大纲，请重试。");
  }

  function applyFramework(id: string, draft: PresentationFrameworkUpdateRequest) {
    return perform({ action: "framework", id }, () => updatePresentationFramework(notebookId, id, draft), (updated) => {
      updateJob(updated);
      setFrameworkEditor(undefined);
      return isRunningPresentation(updated) ? "已提交框架调整" : "";
    }, "无法提交框架调整，请重试。");
  }

  function cancel(id: string) {
    return perform({ action: "cancel", id }, () => cancelPresentation(notebookId, id), (updated) => {
      updateJob(updated);
      setPollError(undefined);
      if (isRunningPresentation(updated)) setCancelRequested((current) => [...current, id]);
      return isRunningPresentation(updated) ? "已请求取消" : STATUS_LABEL[updated.status];
    }, "无法取消生成，请重试。");
  }

  function handleRetry(id: string) {
    return perform({ action: "retry", id }, () => retryPresentation(notebookId, id), (updated) => {
      updateJob(updated);
      setPollError((current) => current?.id === id ? undefined : current);
      return isRunningPresentation(updated) ? "已提交重新生成" : "";
    }, "无法重新生成演示文稿，请重试。");
  }

  function remove(id: string, source: "list" | "detail") {
    return perform({ action: "delete", id, source }, () => deletePresentation(notebookId, id), () => {
      deletedIds.current.add(id);
      setJobs((current) => current.filter((item) => item.id !== id));
      if (selectedIdRef.current === id) {
        setDetailResult(undefined);
        onSelectPresentation(null);
      }
      return "已删除";
    }, "无法删除演示文稿，请重试。");
  }

  function download(id: string, filename: string) {
    return perform({ action: "download", id }, (signal) => downloadPresentationPptxBlob(notebookId, id, signal), (blob) => {
      saveBlobAsFile(blob, filename || "演示文稿.pptx");
      return "已开始下载";
    }, "无法下载演示文稿，请重试。");
  }

  function revise(id: string, slide: PresentationSlidePreview, request: PresentationSlideReviseRequest) {
    const page = slide.page_number;
    return perform({ action: "revise", id, page }, () => revisePresentationSlide(notebookId, id, page, request), (updated) => {
      if (isRunningPresentation(updated)) submittedRevision.current = { id, page, revision: slide.revision ?? 0 };
      updateJob(updated);
      return isRunningPresentation(updated) ? "已提交修改" : "";
    }, "无法提交本次修改，请重试。");
  }

  function revert(id: string, page: number) {
    return perform({ action: "revert", id, page }, () => revertPresentationSlide(notebookId, id, page), (updated) => {
      updateJob(updated);
      return "已恢复上一版";
    }, "无法恢复上一版，请重试。");
  }

  function styleName(record: PresentationSummary) {
    const { visual_style, preset_id } = record.style_config;
    return catalog?.visual_styles.find((style) => style.id === visual_style)?.name
      ?? catalog?.presets.find((preset) => preset.id === preset_id)?.name;
  }

  const controlsDisabled = Boolean(busy) || loadingList;
  const detailDisabled = controlsDisabled || loadingDetail;
  const detailFeedback = feedback && feedback.id === selectedId && feedback.source !== "list" ? feedback : undefined;
  const deleted = feedback?.action === "delete" && !feedback.failed ? feedback : undefined;
  const deleteButton = job && <button type="button" className="sort-button" disabled={detailDisabled} onClick={() => remove(job.id, "detail")}>
    <Trash2 size={16} />{busy?.id === job.id && busy.action === "delete" ? "正在删除…" : "删除"}
  </button>;

  const revising = running && job?.stage === "revising";
  const updatingFramework = running && !revising && Boolean(job?.download_ready);
  const live = running && !revising && !updatingFramework;
  const cancelling = job && cancelRequested.includes(job.id);
  const progress = job && running && <div className="presentation-stack" aria-label="生成进度">
    <div className="presentation-page-heading">
      <strong>{STAGE_LABEL[job.stage] ?? STATUS_LABEL[job.status]}</strong>
      <div className="presentation-progress-metrics">
        <PresentationElapsed key={`${job.id}:${job.run_started_at || job.created_at}`} startedAt={job.run_started_at || job.created_at} />
        <span>{job.completed_pages} / {job.total_pages} 页</span>
      </div>
    </div>
    <progress aria-label="已完成页数" max={job.total_pages || 1} value={job.total_pages ? job.completed_pages : undefined} />
    <PresentationActivity entries={job.activity_log ?? []} />
    {pollError?.id === job.id && <p className="presentation-error" role="status">{pollError.text}</p>}
    <div className="presentation-actions">
      <button type="button" className="sort-button" onClick={() => cancel(job.id)} disabled={detailDisabled || cancelling}>
        {busy?.action === "cancel" ? "正在取消…" : cancelling ? "取消请求已提交" : updatingFramework ? "取消框架调整" : revising ? "取消修改" : "取消生成"}
      </button>
      <ActionFeedback result={detailFeedback} />
    </div>
    <small className="presentation-muted">任务会在后台继续运行，切换页面后仍可在右上角通知铃铛查看进度。</small>
  </div>;

  let content;
  if (details?.failureText) {
    content = <p className="presentation-error" role="status">{details.failureText}
      <button type="button" className="link-button inline-action" disabled={detailDisabled} onClick={refreshWorkspace}>重试</button>
    </p>;
  } else if (!job) {
    content = selectedId && <p className="presentation-muted" role="status">正在加载演示文稿详情…</p>;
  } else if (job.status === "outline_ready" && job.outline) {
    content = catalog
      ? <OutlineEditor key={job.id} outline={job.outline} maxSlides={catalog.max_slides} blocked={!catalog.available || !catalog.llm_ready}
          busy={detailDisabled} confirming={busy?.action === "confirm"} cancelling={busy?.action === "cancel"} result={detailFeedback}
          onConfirm={(draft) => confirm(job.id, draft)} onCancel={() => cancel(job.id)} />
      : <p role="status" className={catalogError ? "presentation-error" : "presentation-muted"}>
          {catalogError || "正在加载大纲编辑配置…"}
          {catalogError && <button type="button" className="link-button inline-action" disabled={detailDisabled} onClick={refreshWorkspace}>重试</button>}
        </p>;
  } else if (job.status === "done" && job.outline && frameworkEditor === job.id) {
    content = catalog
      ? <OutlineEditor key={job.id} outline={job.outline} maxSlides={catalog.max_slides} blocked={!catalog.available}
          busy={detailDisabled} confirming={busy?.action === "framework"} cancelling={false} result={detailFeedback}
          framework={{ catalog, config: job.style_config, onApply: (draft) => applyFramework(job.id, draft) }}
          onCancel={() => { setFrameworkEditor(undefined); setFeedback(undefined); }} />
      : <div className="presentation-stack">
          <p role="status" className={catalogError ? "presentation-error" : "presentation-muted"}>
            {catalogError || "正在加载框架编辑配置…"}
            {catalogError && <button type="button" className="link-button inline-action" disabled={detailDisabled} onClick={refreshWorkspace}>重试</button>}
          </p>
          <div className="presentation-actions">
            <button type="button" className="sort-button" onClick={() => setFrameworkEditor(undefined)}>返回预览</button>
          </div>
        </div>;
  } else if (job.status === "done" || running) {
    const downloadControl = job.download_ready && <>
      <button type="button" className="button" title="下载演示文稿（.pptx）" disabled={detailDisabled || revising} onClick={() => download(job.id, job.pptx_filename)}>
        <Download size={16} />{busy?.action === "download" ? "正在下载…" : "下载 PPTX"}
      </button>
      {detailFeedback?.action === "download" && <ActionFeedback result={detailFeedback} />}
    </>;
    content = <SlidePreview key={`${job.id}:${updatingFramework}`} job={job} notebookId={notebookId} live={live} onOpenSource={onOpenSource} progress={progress}
      renderAdjustment={(slide) => <SlideAdjustment key={slide.page_number} slide={slide} disabled={detailDisabled}
        submitting={busy?.action === "revise" && busy.page === slide.page_number}
        reverting={busy?.action === "revert" && busy.page === slide.page_number}
        result={detailFeedback?.page === slide.page_number ? detailFeedback : undefined}
        onRevise={(request) => revise(job.id, slide, request)}
        onRevert={() => revert(job.id, slide.page_number)} />}
      downloadControl={downloadControl} trailingActions={!live && <>
        {job.status === "done" && job.outline && <button type="button" className="sort-button" disabled={detailDisabled}
          onClick={() => { setFrameworkEditor(job.id); setFeedback(undefined); }}>调整框架</button>}
        {deleteButton}
        {detailFeedback?.action === "delete" && <ActionFeedback result={detailFeedback} />}
      </>} />;
  } else if (job.status === "failed" || job.status === "cancelled") {
    content = <>
      <div className="presentation-notice" role="status">
        <h3>{STATUS_LABEL[job.status]}</h3>
        <p>{job.user_message || (job.status === "failed" ? "演示文稿生成失败。" : "这次生成已取消。")}</p>
      </div>
      <div className="presentation-actions">
        <button type="button" className="button" disabled={detailDisabled} onClick={() => handleRetry(job.id)}>
          {busy?.id === job.id && busy.action === "retry" ? "重新提交中…" : "重新生成"}
        </button>
        {job.answer_id && <button type="button" className="sort-button" disabled={detailDisabled} onClick={() => onReconfigure(job.answer_id)}>重新配置并新建</button>}
        {deleteButton}
        <ActionFeedback result={detailFeedback} />
      </div>
    </>;
  }

  return (
    <div className="presentation-workspace">
      <section className="presentation-list-pane presentation-stack" aria-label="演示文稿列表">
        <header className="presentation-page-heading">
          <h2>演示文稿</h2>
          <div className="presentation-actions">
            {listResult && <small className="presentation-muted">共 {jobs.length} 份</small>}
            <button type="button" className="icon-button presentation-refresh-btn" aria-label="刷新演示文稿" title="刷新演示文稿" disabled={controlsDisabled} onClick={refreshWorkspace}>
              <RefreshCw size={16} />
            </button>
          </div>
        </header>
        {loadingList && <p className="presentation-muted" role="status">正在加载演示文稿列表…</p>}
        {!loadingList && listResult?.failureText && <p className="presentation-error" role="status">{listResult.failureText}
          <button type="button" className="link-button inline-action" disabled={controlsDisabled} onClick={refreshWorkspace}>重试</button>
        </p>}
        {!loadingList && !listResult?.failureText && !jobs.length && <p className="presentation-muted">还没有演示文稿。可在
          <button type="button" className="link-button inline-action" onClick={onOpenAsk}>问答页</button>
          的回答下方点击「生成演示文稿」开始制作。
        </p>}
        {refreshFeedback && <ActionFeedback result={{ text: refreshFeedback }} />}
        {deleted?.source === "list" && <ActionFeedback result={deleted} />}
        <ul className="presentation-list">
          {jobs.map((record) => {
            const title = record.title || "演示文稿";
            const format = record.style_config.canvas_format === "ppt43" ? "4:3" : "16:9";
            const pages = record.status === "generating" ? `${record.completed_pages}/${record.total_pages} 页` : `${record.total_pages} 页`;
            const meta = [styleName(record), `${record.total_pages} 页`, format, formatReportTime(record.created_at)].filter(Boolean).join(" · ");
            return <li className="presentation-list-item" key={record.id}>
              <button type="button" className="presentation-list-card" aria-pressed={selectedId === record.id} disabled={Boolean(busy)}
                onClick={() => { setPollError(undefined); setFeedback(undefined); setFrameworkEditor(undefined); onSelectPresentation(record.id); }}>
                <strong className="presentation-list-title">{title}</strong>
                <span className="presentation-status" data-status={record.status}>
                  {STATUS_LABEL[record.status]}{record.status === "generating" && ` ${pages}`}
                </span>
                <small className="presentation-muted">{meta}</small>
              </button>
              <button type="button" className="icon-button presentation-list-delete" aria-label={`删除 ${title}`} title={`删除 ${title}`}
                disabled={controlsDisabled || (selectedId === record.id && loadingDetail)} onClick={() => remove(record.id, "list")}>
                {busy?.action === "delete" && busy.id === record.id ? <RefreshCw size={16} aria-label="正在删除" /> : <Trash2 size={16} />}
              </button>
              {feedback?.source === "list" && feedback.id === record.id && <ActionFeedback result={feedback} />}
            </li>;
          })}
        </ul>
      </section>
      <section className="presentation-detail-pane presentation-stack" aria-label="演示文稿详情">
        {job && <header className="presentation-page-heading">
          <h2>{job.title || "演示文稿"}</h2>
          <div className="presentation-actions">
            {styleName(job) && <span className="presentation-status">{styleName(job)}</span>}
            <span className="presentation-status">{job.style_config.canvas_format === "ppt43" ? "4:3" : "16:9"}</span>
          </div>
        </header>}
        {deleted?.source === "detail" && <ActionFeedback result={deleted} />}
        {content}
      </section>
    </div>
  );
}
