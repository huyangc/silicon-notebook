"use client";

import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Check, X } from "lucide-react";

import { toUserMessage } from "../../app/errors";
import { FloatingModalCard } from "../../app/floating-modal-card";
import { countCodePoints } from "../../app/input-limits";
import { useDialogFocus } from "../../app/use-dialog-focus";
import {
  createPresentationFromAnswer, fetchPresentationCatalog, listAnswerPresentations, PRESENTATION_INPUT_LIMITS,
  type PresentationCatalogResponse, type PresentationDetail, type PresentationStyleConfig, type PresentationSummary,
} from "./presentation-api";
import { VisualStylePreview } from "./style-preview";

const MIN_TARGET_PAGES = 3;
const TARGET_PAGE_OPTIONS = [5, 8, 10, 12];

type ModalProps = {
  open: boolean;
  notebookId: string;
  answerId: string;
  answerQuestion: string;
  onCreated: (detail: PresentationDetail) => void;
  onOpenWorkspace: (presentationId: string) => void;
  onClose: () => void;
  onBackdrop?: () => void;
  onEscape?: () => void;
  interactive?: boolean;
  zIndex?: number;
};

function PresentationConfig({ catalog, blocked, busy, result, children, onCancel, onSubmit }: {
  catalog: PresentationCatalogResponse;
  blocked: boolean;
  busy: boolean;
  result?: string;
  children: ReactNode;
  onCancel: () => void;
  onSubmit: (config: PresentationStyleConfig) => void;
}) {
  const [config, setConfig] = useState<Omit<PresentationStyleConfig, "page_range" | "target_pages">>({
    preset_id: catalog.default_preset_id, visual_style: "", mode: "",
    canvas_format: "ppt169", generation_flow: "outline_first", with_notes: true,
    native_charts_and_tables: true, custom_instructions: "",
    ...(catalog.supports_notebook_retrieval ? {
      notebook_retrieval_enabled: true,
      notebook_retrieval_level: catalog.default_retrieval_level ?? "standard",
    } : {}),
  });
  const [customPages, setCustomPages] = useState({ text: "", badInput: false });
  const [presetPages, setPresetPages] = useState<number | null>(null);
  const targetPages = customPages.text ? Number(customPages.text) : presetPages;
  const invalidPages = customPages.badInput || (targetPages !== null
    && (!Number.isInteger(targetPages) || targetPages < MIN_TARGET_PAGES || targetPages > catalog.max_slides));
  const pageErrorId = useId();
  const flowId = useId();
  const retrievalId = useId();
  const groupNames = [...new Set(catalog.visual_styles.map((style) => style.group))];
  const selectedPreset = catalog.presets.find((preset) => preset.id === config.preset_id);
  const effectiveVisualStyle = config.visual_style || selectedPreset?.visual_style || "";
  const visualStyleOption = catalog.visual_styles.find((style) => style.id === effectiveVisualStyle);
  const instructionsTooLong = countCodePoints(config.custom_instructions) > PRESENTATION_INPUT_LIMITS.instructions;
  const update = <K extends keyof typeof config>(key: K, value: (typeof config)[K]) =>
    setConfig((current) => ({ ...current, [key]: value }));

  return (
    <form className="presentation-modal-form" onSubmit={(event) => {
      event.preventDefault();
      if (!blocked && !busy && !instructionsTooLong && !invalidPages) {
        onSubmit({ ...config, page_range: "auto", target_pages: targetPages });
      }
    }}>
      <div className="presentation-modal-body presentation-stack">
        {children}
        <fieldset className="presentation-stack" disabled={busy}>
          <legend>场景预设</legend>
          <div className="presentation-preset-grid">
            {catalog.presets.map((preset) => (
              <label key={preset.id} className="presentation-preset-card">
                <input className="sr-only" type="radio" name="presentation-preset" value={preset.id} checked={config.preset_id === preset.id}
                  onChange={() => update("preset_id", preset.id)} />
                <span className="presentation-preset-preview">
                  <VisualStylePreview visualStyle={preset.visual_style} />
                  {config.preset_id === preset.id && <span className="presentation-preset-check" aria-hidden="true"><Check size={14} /></span>}
                </span>
                <strong>{preset.name}</strong>
                <small>{preset.description}</small>
              </label>
            ))}
          </div>
          <fieldset className="presentation-target-pages">
            <legend>大纲页数</legend>
            <div className="presentation-actions">
              {[null, ...TARGET_PAGE_OPTIONS].map((pages) => (
                <button key={pages ?? "auto"} type="button" className="sort-button"
                  aria-pressed={!customPages.text && !customPages.badInput && presetPages === pages}
                  disabled={pages !== null && pages > catalog.max_slides}
                  onClick={() => { setPresetPages(pages); setCustomPages({ text: "", badInput: false }); }}>
                  {pages === null ? "自动" : `${pages} 页`}
                </button>
              ))}
              <label className="presentation-field presentation-custom-pages">
                <input type="number" min={MIN_TARGET_PAGES} max={catalog.max_slides} placeholder="自定义"
                  aria-label="自定义页数" aria-invalid={invalidPages} aria-describedby={invalidPages ? pageErrorId : undefined}
                  value={customPages.text} onChange={(event) => {
                    setPresetPages(null);
                    setCustomPages({ text: event.currentTarget.value, badInput: event.currentTarget.validity.badInput });
                  }} />
              </label>
            </div>
            {invalidPages && <small id={pageErrorId} className="presentation-error" role="status">
              请输入 {MIN_TARGET_PAGES} 至 {catalog.max_slides} 之间的整数页数。
            </small>}
          </fieldset>
          <fieldset>
            <legend>生成方式</legend>
            <div className="presentation-flow-grid">
              <label className="presentation-flow-card">
                <input className="sr-only" type="radio" name="presentation-flow" checked={config.generation_flow === "outline_first"}
                  aria-labelledby={`${flowId}-outline`} aria-describedby={`${flowId}-outline-description`}
                  onChange={() => update("generation_flow", "outline_first")} />
                <strong id={`${flowId}-outline`}>先审大纲再生成</strong>
                <small id={`${flowId}-outline-description`}>先查看并微调每页提纲，再开始绘制</small>
              </label>
              <label className="presentation-flow-card">
                <input className="sr-only" type="radio" name="presentation-flow" checked={config.generation_flow === "direct"}
                  aria-labelledby={`${flowId}-direct`} aria-describedby={`${flowId}-direct-description`}
                  onChange={() => update("generation_flow", "direct")} />
                <strong id={`${flowId}-direct`}>一键直出</strong>
                <small id={`${flowId}-direct-description`}>跳过大纲确认，直接生成演示文稿</small>
              </label>
            </div>
          </fieldset>
          {catalog.supports_notebook_retrieval && (
            <fieldset className="presentation-retrieval">
              <legend>资料补充</legend>
              <label className="presentation-retrieval-toggle">
                <input type="checkbox" checked={config.notebook_retrieval_enabled}
                  aria-labelledby={`${retrievalId}-toggle`} aria-describedby={`${retrievalId}-hint`}
                  onChange={(event) => update("notebook_retrieval_enabled", event.currentTarget.checked)} />
                <strong id={`${retrievalId}-toggle`}>生成时动态检索当前笔记本</strong>
                <small id={`${retrievalId}-hint`}>遇到缺失数据、细节或原图时自动回查当前笔记本，并将新引文记入原始素材。</small>
              </label>
              {config.notebook_retrieval_enabled ? (
                <div className="presentation-retrieval-grid">
                  {catalog.retrieval_levels?.map((level) => {
                    const id = `${retrievalId}-${level.id}`;
                    const selected = config.notebook_retrieval_level === level.id;
                    return (
                      <label key={level.id} className="presentation-retrieval-card">
                        <input className="sr-only" type="radio" name={retrievalId} value={level.id} checked={selected}
                          aria-labelledby={id} aria-describedby={`${id}-description ${id}-budget`}
                          onChange={() => update("notebook_retrieval_level", level.id)} />
                        <span className="presentation-retrieval-card-heading">
                          <strong id={id}>{level.name}</strong>
                          {selected && <span className="presentation-retrieval-check" aria-hidden="true"><Check size={14} /></span>}
                        </span>
                        <small id={`${id}-budget`} className="presentation-retrieval-budget">
                          最多 {level.max_searches} 次检索 · {level.max_images} 张原图
                        </small>
                        <small id={`${id}-description`}>{level.description}</small>
                      </label>
                    );
                  })}
                </div>
              ) : (
                <small>仅使用当前回答与已有引文生成，不额外检索当前笔记本。</small>
              )}
            </fieldset>
          )}
          <details className="presentation-custom">
            <summary>自定义风格与选项</summary>
            <div className="presentation-stack">
              <div className="presentation-custom-grid">
                <label className="presentation-field">视觉风格
                  <select value={config.visual_style} onChange={(event) => update("visual_style", event.target.value)}>
                    <option value="">跟随预设</option>
                    {groupNames.map((group) => (
                      <optgroup key={group} label={group}>
                        {catalog.visual_styles.filter((style) => style.group === group).map((style) => (
                          <option key={style.id} value={style.id}>{style.name}</option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                </label>
                <div className="presentation-style-preview-box">
                  <VisualStylePreview visualStyle={effectiveVisualStyle} />
                  {visualStyleOption && <div>
                    <strong>{visualStyleOption.name}</strong>
                    <small>{visualStyleOption.group}</small>
                    <p>{visualStyleOption.description}</p>
                  </div>}
                </div>
              </div>
              <div className="presentation-custom-grid">
                <label className="presentation-field">论证方式
                  <select value={config.mode} onChange={(event) => update("mode", event.target.value)}>
                    <option value="">跟随预设</option>
                    {catalog.modes.map((mode) => <option key={mode.id} value={mode.id}>{mode.name}</option>)}
                  </select>
                </label>
                <label className="presentation-field">画幅比例
                  <select value={config.canvas_format} onChange={(event) => update("canvas_format", event.target.value as PresentationStyleConfig["canvas_format"])}>
                    <option value="ppt169">16:9 宽屏</option>
                    <option value="ppt43">4:3 标准</option>
                  </select>
                </label>
                <label className="presentation-checkbox"><input type="checkbox" checked={config.with_notes} onChange={(event) => update("with_notes", event.target.checked)} />生成演讲备注</label>
                <label className="presentation-checkbox"><input type="checkbox" checked={config.native_charts_and_tables} onChange={(event) => update("native_charts_and_tables", event.target.checked)} />导出可编辑原生图表与表格</label>
                <label className="presentation-field presentation-instructions">补充要求（可选，最多 {PRESENTATION_INPUT_LIMITS.instructions} 字）
                  <textarea rows={3} value={config.custom_instructions} aria-invalid={instructionsTooLong}
                    onChange={(event) => update("custom_instructions", event.target.value)} />
                </label>
              </div>
            </div>
          </details>
        </fieldset>
      </div>
      <div className="presentation-modal-footer">
        {instructionsTooLong && <span className="presentation-error" role="status">请将补充要求缩短至 {PRESENTATION_INPUT_LIMITS.instructions} 字以内。</span>}
        {result && <span className="presentation-error" role="status">{result}</span>}
        <div className="presentation-actions">
          <button type="button" className="button secondary" onClick={onCancel}>取消</button>
          <button type="submit" className="button" disabled={blocked || busy || instructionsTooLong || invalidPages}>{busy ? "正在提交…" : "生成演示文稿"}</button>
        </div>
      </div>
    </form>
  );
}

// Reopening the same answer waits for its previous submission before reading history.
const pendingCreates = new Map<string, Promise<PresentationDetail>>();

export function PresentationModal({ open, ...props }: ModalProps) {
  if (!open) return null;
  return <OpenPresentationModal key={JSON.stringify([props.notebookId, props.answerId])} {...props} />;
}

function OpenPresentationModal({
  notebookId, answerId, answerQuestion, onCreated, onOpenWorkspace, onClose, onBackdrop, onEscape,
  interactive = true, zIndex,
}: Omit<ModalProps, "open">) {
  const scope = JSON.stringify([notebookId, answerId]);
  const titleId = useId();
  const dialogRef = useRef<HTMLElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  useDialogFocus({ containerRef: dialogRef, active: interactive, initialFocusRef: closeRef, onEscape });

  const [catalog, setCatalog] = useState<PresentationCatalogResponse>();
  const [jobs, setJobs] = useState<PresentationSummary[]>([]);
  const [loadError, setLoadError] = useState("");
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const activeRef = useRef<AbortController>(null);
  const feedbackTimer = useRef<number>(undefined);

  useLayoutEffect(() => {
    const active = new AbortController();
    activeRef.current = active;
    return () => {
      active.abort();
      window.clearTimeout(feedbackTimer.current);
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function loadHistory() {
      await pendingCreates.get(scope)?.catch(() => undefined);
      if (signal.aborted) return [];
      return listAnswerPresentations(notebookId, answerId, signal);
    }
    Promise.all([fetchPresentationCatalog(signal), loadHistory()]).then(([nextCatalog, records]) => {
      if (signal.aborted) return;
      setCatalog(nextCatalog);
      setJobs(records);
    }).catch((error: unknown) => {
      if (!signal.aborted) setLoadError(toUserMessage(error, "无法加载演示文稿配置，请重试。"));
    });
    return () => controller.abort();
  }, [answerId, notebookId, scope, loadAttempt]);

  async function start(config: PresentationStyleConfig) {
    const signal = activeRef.current?.signal;
    if (!signal || signal.aborted || pendingCreates.has(scope)) return;
    setBusy(true);
    setSubmitError("");
    window.clearTimeout(feedbackTimer.current);
    const task = createPresentationFromAnswer(notebookId, { ...config, answer_id: answerId });
    pendingCreates.set(scope, task);
    try {
      const detail = await task;
      if (!signal.aborted) onCreated(detail);
    } catch (error) {
      if (!signal.aborted) {
        setSubmitError(toUserMessage(error, "无法提交生成，请重试。"));
        feedbackTimer.current = window.setTimeout(() => setSubmitError(""), 2_500);
      }
    } finally {
      pendingCreates.delete(scope);
      if (!signal.aborted) setBusy(false);
    }
  }

  const latest = jobs[0];
  const unavailable = catalog && !catalog.available;
  const llmMissing = catalog && !catalog.llm_ready;
  return (
    <section ref={dialogRef} className="utility-modal" role="dialog" aria-labelledby={titleId}
      aria-modal={interactive} aria-hidden={!interactive} inert={interactive ? undefined : true} style={{ zIndex }}
      onClick={(event) => { if (event.currentTarget === event.target) onBackdrop?.(); }}>
      <FloatingModalCard storageKey="presentation.window" className="utility-modal-card presentation-modal-card">
        {(floating) => <>
          <header className="source-modal-header" {...floating.dragHandleProps}>
            <div><h2 id={titleId}>制作演示文稿</h2>{answerQuestion && <p>{answerQuestion}</p>}</div>
            <button type="button" className="icon-button" ref={closeRef} aria-label="关闭" onClick={onClose}><X size={20} /></button>
          </header>
          {catalog ? (
            <PresentationConfig catalog={catalog} blocked={Boolean(unavailable || llmMissing)} busy={busy} result={submitError} onCancel={onClose} onSubmit={start}>
              {latest && <p className="presentation-history-hint">这条回答已有 {jobs.length} 份演示文稿，
                <button type="button" className="link-button inline-action" disabled={busy} onClick={() => onOpenWorkspace(latest.id)}>前往「演示文稿」查看</button>
              </p>}
              {unavailable && <p className="presentation-notice" role="status">演示文稿生成工具暂不可用，请联系管理员检查工具配置。</p>}
              {llmMissing && <p className="presentation-notice" role="status">演示文稿生成所需的模型服务尚未配置，请联系管理员配置。</p>}
            </PresentationConfig>
          ) : <div className="presentation-modal-body presentation-stack">
            {loadError ? <p className="presentation-error" role="status">{loadError}
              <button type="button" className="link-button inline-action" onClick={() => { setLoadError(""); setLoadAttempt((value) => value + 1); }}>重试</button>
            </p> : <p role="status" className="presentation-muted">正在加载演示文稿配置…</p>}
          </div>}
        </>}
      </FloatingModalCard>
    </section>
  );
}
