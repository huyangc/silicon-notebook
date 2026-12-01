"use client";

import { createPortal } from "react-dom";
import { HomeCircuitsToolbar, type CircuitSortMode, type CircuitViewMode } from "./home-circuits-toolbar";
import { Pagination } from "./Pagination";
import { cardTone, NOTEBOOK_COLLECTION_PAGE_SIZE } from "./notebook-collection-section";
import { useClientPagination } from "./use-client-pagination";
import { CircuitBoard, ExternalLink, Globe, Search, Users } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { requestCanvasJson } from "./api-client";
import { clearCircuitPreviewCache } from "./circuit-preview-loader";
import { CircuitPreviewThumb } from "./circuit-preview-thumb";
import { toUserMessage } from "./errors";

type CircuitsScope = "personal" | "groups" | "public";

/** Number of group tabs rendered per page in the home circuit library strip. */
const HOME_CIRCUIT_GROUP_PAGE_SIZE = 20;

interface CircuitSummary {
  id: string;
  name: string;
  updatedAt: string;
  revision?: number;
  authorName?: string;
  description?: string;
}

interface CanvasGroupSummary {
  id: string;
  name: string;
  kind: string;
  description: string;
  isPublic?: boolean;
  isAdmin: boolean;
  memberCount: number;
  approvedProjectCount: number;
  approvedComponentCount: number;
}

function timestamp(value: string): number {
  const time = Date.parse(value);
  return Number.isFinite(time) ? time : Number.MIN_SAFE_INTEGER;
}

function formatCircuitTime(value: string): string {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "";
  return parsed.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function HomeCircuitsView({
  isSystemAdmin,
  onOpenGroups,
  toolbarTarget,
}: {
  toolbarTarget?: HTMLElement | null;
  isSystemAdmin: boolean;
  onOpenGroups: () => void;
}) {
  const [scope, setScope] = useState<CircuitsScope>("personal");
  const [personalProjects, setPersonalProjects] = useState<CircuitSummary[]>([]);
  const [groups, setGroups] = useState<CanvasGroupSummary[]>([]);
  const [selectedPrivateGroupId, setSelectedPrivateGroupId] = useState("");
  const [selectedPublicGroupId, setSelectedPublicGroupId] = useState("");
  const [groupProjects, setGroupProjects] = useState<CircuitSummary[]>([]);
  const [loadedGroupId, setLoadedGroupId] = useState("");
  const [loadingPersonal, setLoadingPersonal] = useState(true);
  const [loadingGroups, setLoadingGroups] = useState(true);
  const [loadingGroupItems, setLoadingGroupItems] = useState(false);
  const [personalError, setPersonalError] = useState("");
  const [groupsError, setGroupsError] = useState("");
  const [groupError, setGroupError] = useState("");
  const [reloadTick, setReloadTick] = useState(0);
  const [previewEpoch, setPreviewEpoch] = useState(0);
  const [viewMode, setViewMode] = useState<CircuitViewMode>("grid");
  const [sortMode, setSortMode] = useState<CircuitSortMode>("recent");
  const [searchQuery, setSearchQuery] = useState("");
  const [manualRefresh, setManualRefresh] = useState(false);
  const [outcome, setOutcome] = useState("");
  const baseSeqRef = useRef(0);
  const groupSeqRef = useRef(0);

  const privateGroups = useMemo(
    () => groups.filter((group) => !group.isPublic),
    [groups],
  );
  const publicGroups = useMemo(
    () => groups.filter((group) => group.isPublic === true),
    [groups],
  );

  const activeGroupId =
    scope === "public" ? selectedPublicGroupId : selectedPrivateGroupId;
  const activeGroup = useMemo(
    () =>
      (scope === "public" ? publicGroups : privateGroups).find(
        (group) => group.id === activeGroupId,
      ) ?? null,
    [scope, publicGroups, privateGroups, activeGroupId],
  );

  const loadBase = useCallback(async () => {
    const seq = ++baseSeqRef.current;
    setLoadingPersonal(true);
    setLoadingGroups(true);
    setPersonalError("");
    setGroupsError("");
    const [projOutcome, groupsOutcome] = await Promise.allSettled([
      requestCanvasJson<{ projects: CircuitSummary[] }>("projects", {
        tag: "home-circuits-personal",
      }),
      requestCanvasJson<{ groups: CanvasGroupSummary[] }>("notebook/groups", {
        tag: "home-circuits-groups",
      }),
    ]);
    if (baseSeqRef.current !== seq) return;
    if (projOutcome.status === "fulfilled") {
      setPersonalProjects(
        Array.isArray(projOutcome.value.projects) ? projOutcome.value.projects : [],
      );
    } else {
      setPersonalError(
        toUserMessage(
          projOutcome.reason,
          "无法加载个人云端电路，请确认电路画布服务已启动。",
        ),
      );
    }
    setLoadingPersonal(false);

    if (groupsOutcome.status === "fulfilled") {
      const nextGroups = Array.isArray(groupsOutcome.value.groups)
        ? groupsOutcome.value.groups
        : [];
      setGroups(nextGroups);
      const nextPrivate = nextGroups.filter((group) => !group.isPublic);
      const nextPublic = nextGroups.filter((group) => group.isPublic === true);
      setSelectedPrivateGroupId((prev) =>
        prev && nextPrivate.some((group) => group.id === prev)
          ? prev
          : (nextPrivate[0]?.id ?? ""),
      );
      setSelectedPublicGroupId((prev) =>
        prev && nextPublic.some((group) => group.id === prev)
          ? prev
          : (nextPublic[0]?.id ?? ""),
      );
    } else {
      setGroupsError(
        toUserMessage(
          groupsOutcome.reason,
          "无法加载群组与公共电路库，请稍后重试。",
        ),
      );
    }
    setLoadingGroups(false);
  }, []);

  useEffect(() => {
    void loadBase();
    const seq = baseSeqRef.current;
    return () => { baseSeqRef.current = seq + 1; };
  }, [loadBase, reloadTick]);

  useEffect(() => {
    if (scope === "personal") {
      setLoadedGroupId("");
      setGroupProjects([]);
      setGroupError("");
      setLoadingGroupItems(false);
      return;
    }
    if (!activeGroupId) {
      setLoadedGroupId("");
      setGroupProjects([]);
      setGroupError("");
      setLoadingGroupItems(false);
      return;
    }
    const seq = ++groupSeqRef.current;
    setLoadingGroupItems(true);
    setGroupError("");
    requestCanvasJson<{ projects: CircuitSummary[] }>(
      `notebook/groups/${encodeURIComponent(activeGroupId)}/projects?status=approved`,
      { tag: "home-circuits-group-projects" },
    )
      .then((res) => {
        if (groupSeqRef.current !== seq) return;
        setGroupProjects(Array.isArray(res.projects) ? res.projects : []);
      })
      .catch((err) => {
        if (groupSeqRef.current !== seq) return;
        setGroupProjects([]);
        setGroupError(toUserMessage(err, "加载该群组的电路工程失败。"));
      })
      .finally(() => {
        if (groupSeqRef.current === seq) {
          setLoadedGroupId(activeGroupId);
          setLoadingGroupItems(false);
        }
      });
    return () => { groupSeqRef.current = seq + 1; };
  }, [scope, activeGroupId, reloadTick]);

  const shared = scope !== "personal";
  const scopeGroups = scope === "public" ? publicGroups : privateGroups;
  const awaitingGroup = shared && !!activeGroup && loadedGroupId !== activeGroupId;
  const loading = loadingPersonal || loadingGroups || loadingGroupItems || awaitingGroup;
  const error = shared ? groupsError || (!awaitingGroup && groupError) : personalError;
  const scopeLoading = shared ? loadingGroups || loadingGroupItems || awaitingGroup : loadingPersonal;
  const query = searchQuery.trim().toLocaleLowerCase();
  const projects = useMemo(() => {
    const source = shared ? groupProjects : personalProjects;
    const filtered = source.filter((project) => {
      const fields = shared
        ? [project.name, project.authorName, project.description]
        : [project.name];
      return fields.some((field) => (field || "").toLocaleLowerCase().includes(query));
    });
    if (sortMode === "name") {
      return [...filtered].sort((a, b) =>
        (a.name || "未命名电路").localeCompare(b.name || "未命名电路", "zh-CN"),
      );
    }
    return filtered
      .map((project) => ({ project, updated: timestamp(project.updatedAt) }))
      .sort((a, b) => b.updated - a.updated)
      .map((entry) => entry.project);
  }, [shared, groupProjects, personalProjects, query, sortMode]);
  const groupStripPage = useClientPagination(scopeGroups, HOME_CIRCUIT_GROUP_PAGE_SIZE, scope);
  const { setPage: setGroupStripPage } = groupStripPage;
  const activeGroupIndex = shared && activeGroupId
    ? scopeGroups.findIndex((group) => group.id === activeGroupId)
    : -1;
  const activeGroupPage = activeGroupIndex >= 0
    ? Math.floor(activeGroupIndex / HOME_CIRCUIT_GROUP_PAGE_SIZE)
    : -1;
  useEffect(() => {
    if (activeGroupPage >= 0) setGroupStripPage(activeGroupPage);
  }, [scope, activeGroupPage, setGroupStripPage]);
  const page = useClientPagination(projects, NOTEBOOK_COLLECTION_PAGE_SIZE,
    JSON.stringify([scope, shared && activeGroupId, searchQuery, sortMode, viewMode]));
  const groupHref = `/canvas/?group=${encodeURIComponent(activeGroupId)}`;

  function refresh() {
    clearCircuitPreviewCache();
    setPreviewEpoch((value) => value + 1);
    setManualRefresh(true);
    setOutcome("");
    setLoadingPersonal(true);
    setLoadingGroups(true);
    if (shared && activeGroupId) setLoadingGroupItems(true);
    setReloadTick((tick) => tick + 1);
  }
  useEffect(() => {
    if (manualRefresh && !loading) {
      setManualRefresh(false);
      if (error) setOutcome("刷新失败");
      else if (personalError || groupsError || groupError) setOutcome("部分失败");
      else setOutcome("已刷新");
    }
  }, [loading, manualRefresh, error, personalError, groupsError, groupError]);
  useEffect(() => {
    if (!outcome) return;
    const timer = window.setTimeout(() => setOutcome(""), 2400);
    return () => window.clearTimeout(timer);
  }, [outcome]);

  const toolbar = <HomeCircuitsToolbar
    viewMode={viewMode} onViewModeChange={setViewMode} sortMode={sortMode} onSortModeChange={setSortMode}
    loading={loading} refreshLabel={outcome} onRefresh={refresh} />;
  const publicBadge = scope === "public" && <span className="group-chip">公共</span>;
  const cards = viewMode === "grid";
  const Title = shared ? "h3" : "h2";
  const rows = page.pageItems.map((project, index) => {
    const id = encodeURIComponent(project.id);
    const href = shared ? `${groupHref}&groupProject=${id}` : `/canvas/?project=${id}`;
    const name = project.name || "未命名电路";
    const author = project.authorName || "未知";
    const date = formatCircuitTime(project.updatedAt) || "未知";
    const open = <a className="home-circuit-open-pill" href={href}><ExternalLink size={12} aria-hidden="true" />在画布中打开</a>;
    if (!cards) return (
      <div role="row" className="notebook-list-row" key={project.id}>
        <div role="cell" className="home-circuit-list-title">
          <div className="home-circuit-list-title-row"><a href={href}>{name}</a>{publicBadge}</div>
          {shared && project.description && <small>{project.description}</small>}
        </div>
        {shared && <div role="cell" className="home-circuit-list-cell">{author}</div>}
        <div role="cell" className="home-circuit-list-cell">{date}</div>
        <div role="cell" className="home-circuit-list-cell">{open}</div>
      </div>
    );
    const previewPath = shared
      ? `notebook/groups/${encodeURIComponent(activeGroupId)}/projects/${id}/preview.svg`
      : `projects/${id}/preview.svg?v=${project.revision}`;
    return (
      <article key={project.id} className={`notebook-card home-circuit-card ${cardTone(page.page * page.pageSize + index)}`}>
        <a className="home-circuit-card-main" href={href}>
          <div className="home-circuit-thumb">
            <CircuitPreviewThumb
              key={`${previewPath}:${previewEpoch}`}
              previewPath={previewPath}
              alt=""
              tag="home-circuit-preview"
              imgClassName="home-circuit-thumb-img"
              placeholderClassName="home-circuit-thumb-placeholder"
            />
          </div>
          <Title className="home-circuit-card-title">{name}</Title>
          {shared && project.description && <p className="home-circuit-description">{project.description}</p>}
        </a>
        <div className="notebook-card-footer home-circuit-card-footer">
          <span className="notebook-card-meta">{shared ? `作者：${author} · ${date}` : `更新于 ${date}`}</span>
          <div className="notebook-card-footer-actions">{publicBadge}{open}</div>
        </div>
      </article>
    );
  });

  function renderResults() {
    if (error) return <div role="alert" className="home-circuits-error">
      {error} <button type="button" className="sort-button" disabled={loading} onClick={refresh}>重试</button>
    </div>;
    if (scopeLoading) return <div className="empty-state" role="status">正在加载电路库…</div>;
    if (shared && !activeGroup) return (
      <div className="empty-state">
        <strong>{scope === "public" ? "暂未配置公共电路库" : "还没有加入任何群组"}</strong>
        <p><button className="link-button inline-action" type="button" onClick={onOpenGroups}>前往群组页面</button>
          {scope === "public" && isSystemAdmin ? "创建全员可见的公共群组。" : "查看可访问的群组。"}</p>
      </div>
    );
    if (!page.total) {
      if (query) return <div className="empty-state"><strong>没有找到匹配的电路</strong>
        <p>试试其他关键词，或<button type="button" className="link-button inline-action" onClick={() => setSearchQuery("")}>清空搜索</button>。</p>
      </div>;
      return <div className="empty-state">
        <strong>{shared ? "该库还没有已入库的电路工程" : "还没有个人云端电路"}</strong>
        <p>{shared ? <><a className="link-button inline-action" href={`${groupHref}&view=projects`}>前往画布发布电路</a>
          {activeGroup?.isAdmin ? "，发布后即可在这里查看。" : "，审核通过后即可在这里查看。"}</>
          : <><a className="link-button inline-action" href="/canvas">打开电路画布</a>，绘制并保存到云端后即可在这里查看。</>}</p>
      </div>;
    }
    return <>
      {cards ? <div className="notebook-grid">
        {!shared && !query && <a className="notebook-card create-card home-circuit-create-card" href="/canvas">
          <div className="create-circle">＋</div><h2>新建电路</h2>
        </a>}
        {rows}
      </div> : <div role="table" aria-label="电路列表" className="notebook-list home-circuit-list" data-shared={shared}>
        <div role="rowgroup">
          <div role="row" className="notebook-list-header">
            <span role="columnheader">名称</span>{shared && <span role="columnheader">作者</span>}
            <span role="columnheader">更新时间</span><span role="columnheader">操作</span>
          </div>
        </div>
        <div role="rowgroup">{rows}</div>
      </div>}
      <Pagination page={page.page} pageSize={page.pageSize} total={page.total} onPage={page.setPage} label="电路分页" />
    </>;
  }

  return (
    <section className="home-circuits-section">
      {toolbarTarget === undefined && (
        <div className="library-actions home-circuits-fallback-toolbar">{toolbar}</div>
      )}
      {toolbarTarget && createPortal(toolbar, toolbarTarget)}
      <div className="collection-title collection-title-with-search">
        <div className="collection-title-heading">
          <h1>我的电路库</h1>
          <p>{query && !error && !scopeLoading ? `找到 ${page.total} 个匹配的电路` : "浏览你的云端电路、群组共享电路和公共电路库。"}</p>
        </div>
        <label className="collection-search">
          <Search size={16} aria-hidden="true" className="collection-search-icon" />
          <input
            type="search"
            value={searchQuery}
            aria-label="搜索电路、作者、说明"
            placeholder="搜索电路、作者、说明"
            onChange={(event) => setSearchQuery(event.target.value)}
          />
        </label>
      </div>
      <div className="home-circuits-scope-bar">
        <div className="home-circuits-scope-tabs" role="tablist" aria-label="电路库范围">
          {([
            ["personal", "我的云端电路", personalProjects.length, CircuitBoard],
            ["groups", "群组电路库", privateGroups.length, Users],
            ["public", "公共电路库", publicGroups.length, Globe],
          ] as const).map(([value, label, count, Icon]) => (
            <button className="home-circuits-scope-tab" type="button" role="tab" aria-selected={scope === value}
              key={value} onClick={() => setScope(value)}>
              <Icon size={15} aria-hidden="true" />{label}<span className="home-circuits-count-muted">{count}</span>
            </button>
          ))}
        </div>
      </div>
      {shared && !groupsError && !loadingGroups && <>
        {scopeGroups.length > 1 && <>
          <div className="home-circuits-group-strip" role="tablist" aria-label="选择群组">
            {groupStripPage.pageItems.map((group) => <button type="button" role="tab" className="home-circuits-group-tab"
              aria-selected={activeGroupId === group.id} key={group.id}
              onClick={() => (scope === "public" ? setSelectedPublicGroupId : setSelectedPrivateGroupId)(group.id)}>
              {group.name}<span className="home-circuits-count-muted">{group.approvedProjectCount}</span>
            </button>)}
          </div>
          <Pagination
            compact
            page={groupStripPage.page}
            pageSize={groupStripPage.pageSize}
            total={groupStripPage.total}
            onPage={groupStripPage.setPage}
            label="群组列表分页"
          />
        </>}
        {activeGroup && <div className="home-circuits-group-banner">
          <div>
            <div className="home-circuits-group-title-row"><h2>{activeGroup.name}</h2>
              {activeGroup.isPublic && <span className="group-chip">全员公共</span>}
            </div>
            <p>已入库 {activeGroup.approvedProjectCount} 个电路 · {activeGroup.approvedComponentCount} 个器件</p>
            {activeGroup.description && <p>{activeGroup.description}</p>}
          </div>
          <div className="home-circuits-group-actions">
            <a className="sort-button" href={`${groupHref}&view=projects`}><CircuitBoard size={14} aria-hidden="true" />在画布中管理工程库</a>
            <a className="sort-button" href={`${groupHref}&view=components`}><ExternalLink size={14} aria-hidden="true" />器件库</a>
          </div>
        </div>}
      </>}
      {renderResults()}
    </section>
  );
}
