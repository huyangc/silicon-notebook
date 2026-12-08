// frontend/app/pending-center.tsx
"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode, type Ref } from "react";
import { Bell } from "lucide-react";
import { performApiRequest } from "./api-client.ts";
import { getToken } from "./auth";
import { itemSig, currentSigs, doneMessage, isAccessChangeEvent, pruneSigs, pendingView, askElapsedLabel, pendingItemOrigin, presentationLabel, transferLabel } from "./pending-actions";
import { bellDeletionHint, bellDeletionLabel } from "./notebook-deletion-copy.ts";
import { TransferBellActions } from "./notebook-transfer-panel.tsx";

// 「进行中的提问」在铃铛打开时的重算间隔。快照只在提问起止时推送,已进行时长要
// 自己走时钟;只在面板打开且真有在途提问时起表,关掉即停。
const ASK_ELAPSED_TICK_MS = 30000;

// localStorage 读写(私密模式/SSR 容错):待办的「已读/关掉」状态按用户存本地。
const loadSigs = (key: string): string[] => {
  try { const v = window.localStorage.getItem(key); return v ? JSON.parse(v) : []; } catch { return []; }
};
const saveSigs = (key: string, v: string[]) => {
  try { window.localStorage.setItem(key, JSON.stringify(v)); } catch { /* ignore */ }
};

export type PendingItem = {
  type:
    | "report_outline" | "governance" | "index" | "paper_meta" | "share_request" | "ask" | "presentation"
    | "notebook_pending_delete" | "notebook_transfer";
  // notebook_transfer:网页导出/导入笔记本的作业(job_id、state、kind、phase)。行内只给
  // 两种动作:完成的导出「下载」、已经发布的导入「打开笔记本」(TransferBellActions);
  // 完整的进度与取消在设置里的「导出」一节和「导入」弹窗。
  kind?: "export" | "import";
  phase?: string;
  // 失败作业的稳定码(其余为 ""):发布之后才失败的导入(笔记本已在)靠它认出来。
  failure_code?: string;
  // notebook_pending_delete:正在一天删除窗口里、与我有关的笔记本(我是主人,或我在那里
  // 有记忆)。计入未读;点击在通知面板展开该笔记本的操作。
  delete_after?: string;
  is_owner?: boolean;
  memory_count?: number;
  transferable_count?: number;
  // share_request 是**组维度**的项——没有 notebook,所以这两个字段对它是可选/空。
  notebook_id?: string;
  notebook_name?: string;
  group_id?: string;    // share_request:待审批申请所属的群组
  group_name?: string;  // share_request:群组名(行标签)
  subtype?: "merge" | "edge" | "promotion";
  report_id?: string;
  presentation_id?: string;
  answer_id?: string;
  stage?: string;
  user_message?: string;
  // ask:后端只带回 job/会话两个 id + 问题摘要(不是全文)+ 提交时刻。点击靠
  // conversation_id 打开会话,接回逻辑由会话详情自己承担,铃铛不碰 job 流。
  job_id?: string;
  conversation_id?: string;
  asked_at?: string;
  // ask:「notebook」是笔记本内的提问(点击打开那本库里的会话);「global」是全局问答,
  // 不属于任何一本库(notebook_id/notebook_name 为空),点击打开全局问答窗口里的会话。
  scope?: "notebook" | "global";
  title?: string;
  count?: number;
  state?: string;
  // index 是 %，paper_meta 和 presentation 是 {done,total};notebook_transfer 是 {bytes} / {rows,rows_total}。
  progress?: number | { done: number; total: number } | Record<string, number>;
  _key?: string;  // 客户端 done 项用
};
export type DoneToast = { notebook_id: string; notebook_name: string; ts: number; kind?: string; text?: string };

export type Snapshot = { count: number; items: PendingItem[] };

/**
 * `onAccessChanged`:收到改变访问权的推送(`isAccessChangeEvent`,如「被添加为编辑者」)时调用,
 * 参数是那本笔记本的 id。宿主据此重取清单并对账工作区。经 ref 读,换回调不重连推送流。
 */
export function usePendingActions(enabled: boolean, onAccessChanged?: (notebookId: string) => void) {
  const accessChangedRef = useRef(onAccessChanged);
  accessChangedRef.current = onAccessChanged;
  const [snapshot, setSnapshot] = useState<Snapshot>({ count: 0, items: [] });
  const [doneItems, setDoneItems] = useState<DoneToast[]>([]);
  const [toast, setToast] = useState<DoneToast | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const retryRef = useRef(0);
  const stoppedRef = useRef(false);

  // kind 可选:省略时保持「清掉该 notebook 全部 done」旧语义(dismissAll / 小节「×」用);
  // 传 kind 时只清该 notebook 的这一种完成事件——因为本 diff 允许同一 notebook 的
  // index_done 与 paper_meta_done 并存,单条「×」若按 notebook_id 一刀切会连带清掉另
  // 一条(doneItems 是纯内存 SSE 态、无持久化,未读的那条就永久丢了)。
  const dismissDone = useCallback((notebook_id: string, kind?: string) => {
    setDoneItems((xs) => xs.filter((d) =>
      d.notebook_id !== notebook_id || (kind !== undefined && d.kind !== kind)
    ));
  }, []);

  useEffect(() => {
    if (!enabled || !getToken()) {
      setSnapshot({ count: 0, items: [] });
      setDoneItems([]);
      setToast(null);
      return;
    }
    stoppedRef.current = false;

    // REST 兜底:先拉一次秒开
    (async () => {
      try {
        const r = await performApiRequest("/me/pending-actions", { tag: "pending-actions" });
        if (r.ok) setSnapshot(await r.json());
      } catch { /* 交给流 */ }
    })();

    const connect = async () => {
      if (stoppedRef.current) return;
      const ac = new AbortController();
      abortRef.current = ac;
      try {
        const resp = await performApiRequest("/me/pending-actions/stream", {
          signal: ac.signal,
          tag: "pending-actions",
        });
        if (!resp.ok || !resp.body) throw new Error(`stream ${resp.status}`);
        retryRef.current = 0;
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let nl: number;
          while ((nl = buffer.indexOf("\n")) >= 0) {
            const line = buffer.slice(0, nl).trim();
            buffer = buffer.slice(nl + 1);
            if (!line || line.startsWith(":")) continue;  // 跳过 keepalive
            let msg: any;
            try { msg = JSON.parse(line); } catch { continue; }
            if (msg.kind === "snapshot") {
              setSnapshot(msg.data as Snapshot);
            } else if (msg.kind === "event" && msg.event) {
              if (isAccessChangeEvent(msg.event)) accessChangedRef.current?.(String(msg.notebook_id ?? ""));
              const text = doneMessage(msg.event, msg);
              if (!text) continue;
              const d: DoneToast = {
                notebook_id: msg.notebook_id,
                notebook_name: msg.notebook_name || "",
                ts: Date.now(),
                kind: msg.event,
                text,
              };
              // 去重键含 kind:同一 notebook 的 index_done 与 paper_meta_done 各自独立展示，
              // 互不覆盖(旧逻辑仅按 notebook_id 去重，会丢掉先到的另一种完成事件)。
              setDoneItems((xs) => [d, ...xs.filter((x) => x.notebook_id !== d.notebook_id || x.kind !== d.kind)]);
              setToast(d);
            }
          }
        }
      } catch { /* 断线 → 退避重连 */ }
      if (stoppedRef.current) return;
      const delay = Math.min(30000, 1000 * 2 ** retryRef.current++);
      setTimeout(connect, delay);
    };
    connect();

    return () => { stoppedRef.current = true; abortRef.current?.abort(); };
  }, [enabled]);

  return { snapshot, doneItems, toast, setToast, dismissDone };
}

// 流水线体检的聚合提醒:一条、点击直达看板。刻意不进 PendingItem 类型体系
// (体检多是「系统能自修」,不是「待你确认」),也不复制体检详情——只提示「有可
// 修复的问题」。sig 随命中集合变化,内容变时重新提醒;健康时传 null 即不显示。
export type CheckupAlert = { sig: string; label: string; onOpen: () => void };

export function PendingBell(props: {
  snapshot: { count: number; items: PendingItem[] };
  doneItems: DoneToast[];
  userId?: string;
  checkup?: CheckupAlert | null;
  buttonRef?: Ref<HTMLButtonElement>;
  detail?: { key: number | null; render: (active: boolean) => ReactNode; onBack: () => void } | null;
  deletionAccess?: { onOpen: () => void; hasNotices: boolean };
  onOpenItem: (item: PendingItem) => void;
  onOpenDone: (d: DoneToast) => void;
  onDismissDone: (notebook_id: string, kind?: string) => void;
}) {
  const { snapshot, doneItems, userId, checkup, onOpenItem, onOpenDone, onDismissDone } = props;
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement | null>(null);
  const onBack = props.detail?.onBack;
  const close = useCallback(() => {
    setOpen(false);
    onBack?.();
  }, [onBack]);
  const detailKey = props.detail?.key;
  const detailActive = detailKey != null;
  useEffect(() => {
    if (detailKey != null) setOpen(true);
  }, [detailKey]);
  // 体检提醒的「已读」「关掉」——按 sig 记(纯内存,同 doneItems 不持久化)。**仍有问题时**
  // sig 变化(问题种类增减)由下面的 !== 比较自动复活;**恢复健康**(checkup=null)则由紧随的
  // effect 清空 sig——否则同一类损坏(sig 相同,如 nb:H2)修好后日后复发会被旧的 hidden/seen
  // 永久压掉(codex 第3轮 P2:签名只含 H 码集合、无「本轮/episode」区分度)。
  const [checkupSeenSig, setCheckupSeenSig] = useState<string | null>(null);
  const [checkupHiddenSig, setCheckupHiddenSig] = useState<string | null>(null);
  const checkupVisible = Boolean(checkup) && checkup!.sig !== checkupHiddenSig;
  const checkupUnread = checkupVisible && checkup!.sig !== checkupSeenSig ? 1 : 0;
  // 恢复健康是「本轮问题已了结」的明确信号:清掉 seen/hidden,下一轮(即便 sig 相同)重新提醒。
  const checkupPresent = Boolean(checkup);
  useEffect(() => {
    if (!checkupPresent) { setCheckupSeenSig(null); setCheckupHiddenSig(null); }
  }, [checkupPresent]);

  // 已读(seen)/关掉(dismissed)按用户存 localStorage。
  const seenKey = `pending:seen:${userId || "anon"}`;
  const dismKey = `pending:dismissed:${userId || "anon"}`;
  const [seen, setSeen] = useState<string[]>([]);
  const [dismissed, setDismissed] = useState<string[]>([]);
  // 「已进行多久」的时钟。默认取挂载时刻,面板打开且有在途提问时才起表(见下)。
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  // 用户切换(登录/登出)→ 重载各自的集合。
  useEffect(() => { setSeen(loadSigs(seenKey)); setDismissed(loadSigs(dismKey)); }, [seenKey, dismKey]);

  // 每次快照变化:把关掉集合剪到「仍存在」的签名(限大小 + 计数变化的项复活)。
  useEffect(() => {
    const cur = currentSigs(snapshot.items, doneItems);
    setDismissed((prev) => {
      const pruned = pruneSigs(prev, cur);
      if (pruned.length === prev.length) return prev;
      saveSigs(dismKey, pruned);
      return pruned;
    });
  }, [snapshot.items, doneItems, dismKey]);

  const view = pendingView(snapshot.items, doneItems, seen, dismissed);
  const badge = view.unread + checkupUnread;

  // 已进行时长只在**面板打开且真有在途提问**时走表:关掉面板或提问全部结束就停,
  // 铃铛平时不因为这个特性产生任何定时器。打开的瞬间先对一次时,免得屏上留着上次
  // 打开时的旧时刻。
  const hasAskItems = view.visibleItems.some((it) => it.type === "ask");
  useEffect(() => {
    if (!open || !hasAskItems) return;
    setNowMs(Date.now());
    const timer = setInterval(() => setNowMs(Date.now()), ASK_ELAPSED_TICK_MS);
    return () => clearInterval(timer);
  }, [open, hasAskItems]);

  // 打开面板即把体检提醒标为已读(徽标归零),与下方 items 的已读逻辑并行、互不干扰。
  useEffect(() => {
    if (open && checkup) setCheckupSeenSig(checkup.sig);
  }, [open, checkup?.sig]); // eslint-disable-line react-hooks/exhaustive-deps

  // 打开面板(或打开时来了新项)→ 把当前可见项全部标为已读 → 徽标归零。seen 不在依赖里,
  // 故 setSeen 不会自触发循环;dismissed/快照变化时若面板开着会重新标记。
  useEffect(() => {
    if (!open) return;
    const sigs = currentSigs(view.visibleItems, view.visibleDone);
    setSeen((prev) => {
      if (prev.length === sigs.length && sigs.every((s) => prev.includes(s))) return prev;
      saveSigs(seenKey, sigs);
      return sigs;
    });
  }, [open, snapshot.items, doneItems, dismissed, seenKey]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) close(); };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) { close(); ref.current?.querySelector<HTMLButtonElement>(".pending-bell")?.focus(); }
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, close]);

  const dismissItem = (sig: string) => {
    setDismissed((prev) => {
      if (prev.includes(sig)) return prev;
      const n = [...prev, sig];
      saveSigs(dismKey, n);
      return n;
    });
  };
  const dismissAll = () => {
    const sigs = view.visibleItems.map(itemSig);
    setDismissed((prev) => {
      const n = Array.from(new Set([...prev, ...sigs]));
      saveSigs(dismKey, n);
      return n;
    });
    view.visibleDone.forEach((d) => onDismissDone(d.notebook_id));
    if (checkup) setCheckupHiddenSig(checkup.sig);
  };
  // 小节标题「×」:关闭该小节全部(治理/报告/索引 走签名 dismissed;已完成走 onDismissDone)。
  const dismissGroup = (sigs: string[]) => {
    if (sigs.length === 0) return;
    setDismissed((prev) => {
      const n = Array.from(new Set([...prev, ...sigs]));
      saveSigs(dismKey, n);
      return n;
    });
  };

  const groups: { key: string; label: string; items: PendingItem[] }[] = [
    // 有截止时刻的排最前:过了 delete_after,里面的记忆就再也导不出来了。
    { key: "notebook_pending_delete", label: "即将永久删除的笔记本", items: view.visibleItems.filter((i) => i.type === "notebook_pending_delete") },
    // 离开页面后回来找「我刚才那个问题跑到哪了」,是打开铃铛最常见的动机。
    { key: "ask", label: "进行中的提问", items: view.visibleItems.filter((i) => i.type === "ask") },
    { key: "report_outline", label: "深度报告待确认", items: view.visibleItems.filter((i) => i.type === "report_outline") },
    { key: "presentation", label: "演示文稿", items: view.visibleItems.filter((i) => i.type === "presentation") },
    { key: "share_request", label: "共享申请", items: view.visibleItems.filter((i) => i.type === "share_request") },
    { key: "governance", label: "治理待办", items: view.visibleItems.filter((i) => i.type === "governance") },
    { key: "index", label: "索引状态", items: view.visibleItems.filter((i) => i.type === "index") },
    { key: "paper_meta", label: "论文元数据", items: view.visibleItems.filter((i) => i.type === "paper_meta") },
    { key: "notebook_transfer", label: "导出与导入", items: view.visibleItems.filter((i) => i.type === "notebook_transfer") },
  ];

  const labelFor = (it: PendingItem): string => {
    if (it.type === "notebook_pending_delete") {
      return bellDeletionLabel(it.notebook_name ?? "", it.delete_after ?? "");
    }
    if (it.type === "report_outline") return `深度报告《${it.title}》`;
    if (it.type === "presentation") return it.title || "演示文稿";
    if (it.type === "ask") {
      // 库名已由 pending-row-nb 单独呈现,这里不再重复(与报告条目同一处理)。
      // title 是后端截断过的问题摘要;摘要为空(理论上不该发生)时至少说清是什么。
      const head = it.title || "提问中";
      const elapsed = askElapsedLabel(it.asked_at ?? "", nowMs);
      return elapsed ? `${head} · ${elapsed}` : head;
    }
    if (it.type === "share_request") return `${it.group_name || "群组"} · ${it.count ?? 0} 项待审批`;
    if (it.type === "notebook_transfer") return transferLabel(it);
    if (it.type === "governance") {
      const n = it.subtype === "merge" ? "待合并" : it.subtype === "edge" ? "关系审核" : "内容审核";
      return `${it.notebook_name} · ${n} ${it.count}`;
    }
    if (it.type === "paper_meta") {
      const p = it.progress as { done: number; total: number } | undefined;
      return `${it.notebook_name} · 论文信息补全中 · ${p?.done ?? 0}/${p?.total ?? 0}`;
    }
    const s = it.state === "building" ? (it.progress != null ? `索引构建中(${it.progress}%)` : "索引构建中")
      : it.state === "queued" ? "索引已排队，将在空闲时段构建"
      : it.state === "suggested" ? "建议建立索引" : "建议重建索引";
    return `${it.notebook_name} · ${s}`;
  };

  const hasAny = view.visibleItems.length + view.visibleDone.length > 0 || checkupVisible;

  return (
    <div className="pending-center" ref={ref}>
      <button ref={props.buttonRef} className="pending-bell" onClick={() => { if (open) close(); else setOpen(true); }} aria-label="待确认中心" aria-expanded={open}>
        <Bell size={18} />
        {badge > 0 && <span className="pending-badge">{badge > 99 ? "99+" : badge}</span>}
      </button>
      {(open || props.detail) && (
        <div hidden={!open} className={`pending-popover${detailActive ? " pending-popover-detail" : ""}`}>
          {/* 面板关闭仅隐藏视图；导出下载、分页转移及结果由同一份控件状态继续持有。 */}
          {props.detail && <div hidden={!detailActive}>
            <button type="button" className="link-button inline-action pending-detail-back" onClick={props.detail.onBack}>返回通知</button>
            {props.detail.render(open && detailActive)}
          </div>}
          <div hidden={detailActive}>
          {props.deletionAccess?.hasNotices && !view.visibleItems.some((it) => it.type === "notebook_pending_delete") && (
            <button type="button" className="pending-row" onClick={props.deletionAccess.onOpen}>查看即将删除的笔记本</button>
          )}
          {hasAny && (
            <div className="pending-actions-bar">
              <button className="pending-clear" type="button" onClick={dismissAll}>全部清空</button>
            </div>
          )}
          {!hasAny && !props.deletionAccess?.hasNotices && <p className="pending-empty">暂无待确认</p>}
          {checkupVisible && checkup && (
            <div className="pending-group">
              <div className="pending-group-title">
                <span>内容体检</span>
                <span className="pending-group-x" title="关闭「内容体检」"
                      onClick={() => setCheckupHiddenSig(checkup.sig)}>×</span>
              </div>
              <button className="pending-row"
                      onClick={() => { setOpen(false); setCheckupSeenSig(checkup.sig); checkup.onOpen(); }}>
                <span className="pending-row-main">
                  <span className="pending-row-label">{checkup.label}</span>
                </span>
                <span className="pending-row-x" title="关掉"
                      onClick={(e) => { e.stopPropagation(); setCheckupHiddenSig(checkup.sig); }}>×</span>
              </button>
            </div>
          )}
          {groups.map((g) => g.items.length > 0 && (
            <div className="pending-group" key={g.key}>
              <div className="pending-group-title">
                <span>{g.label}</span>
                <span className="pending-group-x" title={`关闭全部「${g.label}」`}
                      onClick={() => dismissGroup(g.items.map(itemSig))}>×</span>
              </div>
              {g.items.map((it, idx) => it.type === "notebook_transfer" ? (
                // 行本身不跳转(导出条目的 notebook_id 是被导出的那本,点进去不是用户要的);
                // 动作是行内那几个字:「下载」「打开笔记本」,外加铃铛自己的「×」。
                // 按作业身份做 key(不按下标):行内「下载」持有自己的在途与结果,前面的条目
                // 一消失,按下标的 key 会把这份状态错交给下一条。
                <div className="pending-row pending-row-static" key={itemSig(it)} data-testid="pending-transfer-row">
                  <span className="pending-row-main">
                    {pendingItemOrigin(it) && <span className="pending-row-nb">{pendingItemOrigin(it)}</span>}
                    <span className="pending-row-label">{labelFor(it)}</span>
                    <TransferBellActions
                      kind={it.kind}
                      state={it.state}
                      phase={it.phase}
                      failureCode={it.failure_code}
                      jobId={it.job_id ?? ""}
                      notebookId={it.notebook_id ?? ""}
                      onOpenNotebook={() => { setOpen(false); onOpenItem(it); }}
                    />
                  </span>
                  <span className="pending-row-x" title="关掉"
                        onClick={() => dismissItem(itemSig(it))}>×</span>
                </div>
              ) : (
                <button className="pending-row" key={it.type === "presentation" ? it.presentation_id : `${g.key}-${idx}`}
                        onClick={() => { setOpen(false); onOpenItem(it); }}>
                  <span className="pending-row-main">
                    {/* 库名对报告条目同样要显示(群组知识共享 P1):共享库里建的报告
                        原本连库名都解析不出来,现在后端随行带回。判据从「不是报告」
                        改成「有库名」——名字为空(旧数据/库已删)时不渲染一个空格子。 */}
                    {pendingItemOrigin(it) && <span className="pending-row-nb">{pendingItemOrigin(it)}</span>}
                    <span className="pending-row-label">{labelFor(it)}</span>
                    {it.type === "presentation" && <span className="pending-row-status">{presentationLabel(it)}</span>}
                    {it.type === "notebook_pending_delete" && bellDeletionHint(Boolean(it.is_owner), it.memory_count ?? 0) && (
                      <span className="pending-row-hint">{bellDeletionHint(Boolean(it.is_owner), it.memory_count ?? 0)}</span>
                    )}
                  </span>
                  <span className="pending-row-x" title="关掉"
                        onClick={(e) => { e.stopPropagation(); dismissItem(itemSig(it)); }}>×</span>
                </button>
              ))}
            </div>
          ))}
          {view.visibleDone.length > 0 && (
            <div className="pending-group pending-group-done">
              <div className="pending-group-title">
                <span>已完成</span>
                <span className="pending-group-x" title="关闭全部「已完成」"
                      onClick={() => view.visibleDone.forEach((d) => onDismissDone(d.notebook_id))}>×</span>
              </div>
              {view.visibleDone.map((d) => (
                <button className="pending-row pending-row-done" key={`${d.notebook_id}:${d.kind ?? ""}`}
                        onClick={() => { setOpen(false); onOpenDone(d); onDismissDone(d.notebook_id, d.kind); }}>
                  <span className="pending-row-main"><span className="pending-row-label">{d.notebook_name} · {d.kind === "paper_meta_done" ? "论文信息补全完成" : "索引构建完成"}</span></span>
                  <span className="pending-row-x" title="关掉" onClick={(e) => { e.stopPropagation(); onDismissDone(d.notebook_id, d.kind); }}>×</span>
                </button>
              ))}
            </div>
          )}
          </div>
        </div>
      )}
    </div>
  );
}

export function PendingToast(props: { toast: DoneToast | null; onClose: () => void; onClick: () => void }) {
  const { toast, onClose, onClick } = props;
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(onClose, 6000);
    return () => clearTimeout(t);
  }, [toast, onClose]);
  if (!toast) return null;
  return (
    <div className="pending-toast" onClick={() => { onClick(); onClose(); }}>
      {toast.text ?? `「${toast.notebook_name}」索引构建完成,点击查看`}
    </div>
  );
}
