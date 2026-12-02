"use client";

import { createPortal } from "react-dom";
import { HomeCircuitsToolbar, type CircuitSortMode, type CircuitViewMode } from "./home-circuits-toolbar";
import { Pagination } from "./Pagination";
import { cardTone, NOTEBOOK_COLLECTION_PAGE_SIZE } from "./notebook-collection-section";
import { useClientPagination } from "./use-client-pagination";
import { CircuitBoard, ExternalLink, Globe, Search, Users } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { requestCanvasJson } from "./api-client";
import {
  buildCircuitProjectsQuery,
  CIRCUIT_LIBRARY_SEARCH_DEBOUNCE_MS,
  clampedServerPage,
  resolveServerTotal,
  resolveServerTotalAll,
} from "./circuit-library-pagination";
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
  previewRevision?: string;
  authorName?: string;
  description?: string;
}

interface ProjectsResponse {
  projects: CircuitSummary[];
  total?: number;
  totalCount?: number;
  totalAll?: number;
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
  const [personalServerPaged, setPersonalServerPaged] = useState(false);
  const [personalServerTotal, setPersonalServerTotal] = useState<number | null>(null);
  const [personalTotalAll, setPersonalTotalAll] = useState<number | null>(null);
  const [groups, setGroups] = useState<CanvasGroupSummary[]>([]);
  const [selectedPrivateGroupId, setSelectedPrivateGroupId] = useState("");
  const [selectedPublicGroupId, setSelectedPublicGroupId] = useState("");
  const [groupProjects, setGroupProjects] = useState<CircuitSummary[]>([]);
  const [groupServerPaged, setGroupServerPaged] = useState(false);
  const [groupServerTotal, setGroupServerTotal] = useState<number | null>(null);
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
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [serverPageState, setServerPageState] = useState({ key: "", page: 0 });
  const [manualRefresh, setManualRefresh] = useState(false);
  const [outcome, setOutcome] = useState("");
  const personalSeqRef = useRef(0);
  const personalFetchedKeyRef = useRef("");
  const personalFetchedReloadRef = useRef(-1);
  const groupsSeqRef = useRef(0);
  const groupSeqRef = useRef(0);

  const privateGroups = useMemo(
    () => groups.filter((group) => !group.isPublic),
    [groups],
  );
  const publicGroups = useMemo(
    () => groups.filter((group) => group.isPublic === true),
    [groups],
  );

  const shared = scope !== "personal";
  const scopeGroups = scope === "public" ? publicGroups : privateGroups;
  const activeGroupId =
    scope === "public" ? selectedPublicGroupId : selectedPrivateGroupId;
  const activeGroup = useMemo(
    () => scopeGroups.find((group) => group.id === activeGroupId) ?? null,
    [scopeGroups, activeGroupId],
  );

  useEffect(() => {
    const trimmed = searchQuery.trim();
    if (!trimmed) {
      setDebouncedSearch("");
      return;
    }
    const timer = window.setTimeout(
      () => setDebouncedSearch(trimmed),
      CIRCUIT_LIBRARY_SEARCH_DEBOUNCE_MS,
    );
    return () => window.clearTimeout(timer);
  }, [searchQuery]);

  const activeServerPaged = shared ? groupServerPaged : personalServerPaged;
  const activeServerTotal = shared ? groupServerTotal : personalServerTotal;

  const pageResetKey = JSON.stringify([
    scope,
    shared ? activeGroupId : "",
    activeServerPaged ? debouncedSearch : searchQuery.trim(),
    sortMode,
    viewMode,
  ]);
  let currentServerPage = serverPageState.page;
  if (serverPageState.key !== pageResetKey) {
    setServerPageState({ key: pageResetKey, page: 0 });
    currentServerPage = 0;
  }
  function setCurrentServerPage(nextPage: number) {
    setServerPageState({ key: pageResetKey, page: Math.max(0, nextPage) });
  }

  // Only vary server request parameters when the server supports pagination;
  // legacy servers return the full list once and are filtered/sorted/paged locally.
  const personalQueryPage = !shared && personalServerPaged ? currentServerPage : 0;
  const personalQuerySearch = !shared && personalServerPaged ? debouncedSearch : "";
  const personalQuerySort: CircuitSortMode = !shared && personalServerPaged ? sortMode : "recent";

  const groupQueryPage = shared && groupServerPaged ? currentServerPage : 0;
  const groupQuerySearch = shared && groupServerPaged ? debouncedSearch : "";
  const groupQuerySort: CircuitSortMode = shared && groupServerPaged ? sortMode : "recent";

  // Load groups list on mount and manual refresh.
  useEffect(() => {
    const seq = ++groupsSeqRef.current;
    setLoadingGroups(true);
    setGroupsError("");
    requestCanvasJson<{ groups: CanvasGroupSummary[] }>("notebook/groups", {
      tag: "home-circuits-groups",
    })
      .then((res) => {
        if (groupsSeqRef.current !== seq) return;
        const nextGroups = Array.isArray(res.groups) ? res.groups : [];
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
      })
      .catch((err) => {
        if (groupsSeqRef.current !== seq) return;
        setGroupsError(
          toUserMessage(err, "无法加载群组与公共电路库，请稍后重试。"),
        );
      })
      .finally(() => {
        if (groupsSeqRef.current === seq) setLoadingGroups(false);
      });
    return () => { groupsSeqRef.current = seq + 1; };
  }, [reloadTick]);

  // Load personal cloud circuits (initial mount, manual refresh, and server-side page/search/sort).
  useEffect(() => {
    const reqKey = `${personalQueryPage}|${personalQuerySearch}|${personalQuerySort}|${reloadTick}`;
    if (shared && personalFetchedReloadRef.current === reloadTick) return;
    if (!shared && personalFetchedKeyRef.current === reqKey) {
      setLoadingPersonal(false);
      return;
    }
    const seq = ++personalSeqRef.current;
    personalFetchedReloadRef.current = reloadTick;
    setLoadingPersonal(true);
    setPersonalError("");
    const qs = buildCircuitProjectsQuery({
      page: personalQueryPage,
      pageSize: NOTEBOOK_COLLECTION_PAGE_SIZE,
      search: personalQuerySearch,
      sortMode: personalQuerySort,
    });
    requestCanvasJson<ProjectsResponse>(`projects?${qs}`, {
      tag: "home-circuits-personal",
    })
      .then((res) => {
        if (personalSeqRef.current !== seq) return;
        personalFetchedKeyRef.current = reqKey;
        const items = Array.isArray(res.projects) ? res.projects : [];
        const total = resolveServerTotal(res);
        const totalAll = resolveServerTotalAll(res, Boolean(personalQuerySearch));
        setPersonalProjects(items);
        setPersonalServerPaged(total !== null);
        setPersonalServerTotal(total);
        if (totalAll !== null) setPersonalTotalAll(totalAll);
        else if (total === null) setPersonalTotalAll(items.length);
        if (total !== null) {
          const clamped = clampedServerPage(personalQueryPage, total, NOTEBOOK_COLLECTION_PAGE_SIZE);
          if (clamped !== personalQueryPage) {
            setServerPageState((prev) => (prev.page === personalQueryPage ? { ...prev, page: clamped } : prev));
          }
        }
      })
      .catch((err) => {
        if (personalSeqRef.current !== seq) return;
        personalFetchedKeyRef.current = reqKey;
        setPersonalError(
          toUserMessage(err, "无法加载个人云端电路，请确认电路画布服务已启动。"),
        );
      })
      .finally(() => {
        if (personalSeqRef.current === seq) setLoadingPersonal(false);
      });
    return () => { personalSeqRef.current = seq + 1; };
  }, [shared, personalQueryPage, personalQuerySearch, personalQuerySort, reloadTick]);

  // Load selected group or public library circuits.
  useEffect(() => {
    if (scope === "personal") {
      setLoadedGroupId("");
      setGroupProjects([]);
      setGroupServerTotal(null);
      setGroupError("");
      setLoadingGroupItems(false);
      return;
    }
    if (!activeGroupId) {
      setLoadedGroupId("");
      setGroupProjects([]);
      setGroupServerTotal(null);
      setGroupError("");
      setLoadingGroupItems(false);
      return;
    }
    const seq = ++groupSeqRef.current;
    setLoadingGroupItems(true);
    setGroupError("");
    const qs = buildCircuitProjectsQuery({
      status: "approved",
      page: groupQueryPage,
      pageSize: NOTEBOOK_COLLECTION_PAGE_SIZE,
      search: groupQuerySearch,
      sortMode: groupQuerySort,
    });
    requestCanvasJson<ProjectsResponse>(
      `notebook/groups/${encodeURIComponent(activeGroupId)}/projects?${qs}`,
      { tag: "home-circuits-group-projects" },
    )
      .then((res) => {
        if (groupSeqRef.current !== seq) return;
        const items = Array.isArray(res.projects) ? res.projects : [];
        const total = resolveServerTotal(res);
        setGroupProjects(items);
        setGroupServerPaged(total !== null);
        setGroupServerTotal(total);
        if (total !== null) {
          const clamped = clampedServerPage(groupQueryPage, total, NOTEBOOK_COLLECTION_PAGE_SIZE);
          if (clamped !== groupQueryPage) {
            setServerPageState((prev) => (prev.page === groupQueryPage ? { ...prev, page: clamped } : prev));
          }
        }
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
  }, [scope, activeGroupId, groupQueryPage, groupQuerySearch, groupQuerySort, reloadTick]);

  const awaitingGroup = shared && !!activeGroup && loadedGroupId !== activeGroupId;
  const loading = loadingPersonal || loadingGroups || loadingGroupItems || awaitingGroup;
  const error = shared ? groupsError || (!awaitingGroup && groupError) : personalError;
  const scopeLoading = shared ? loadingGroups || loadingGroupItems || awaitingGroup : loadingPersonal;
  const query = searchQuery.trim().toLocaleLowerCase();

  // Client-side fallback filter/sort/slice for legacy unpaginated auto-canvas deployments.
  const clientProjects = useMemo(() => {
    if (activeServerPaged) return [];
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
  }, [activeServerPaged, shared, groupProjects, personalProjects, query, sortMode]);

  const clientPage = useClientPagination(
    clientProjects,
    NOTEBOOK_COLLECTION_PAGE_SIZE,
    pageResetKey,
  );

  const visibleItems = activeServerPaged
    ? (shared ? groupProjects : personalProjects)
    : clientPage.pageItems;
  const activePage = activeServerPaged ? currentServerPage : clientPage.page;
  const activeTotal = activeServerPaged ? (activeServerTotal ?? 0) : clientPage.total;
  const onSelectPage = activeServerPaged ? setCurrentServerPage : clientPage.setPage;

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

  const groupHref = `/canvas/?group=${encodeURIComponent(activeGroupId)}`;
  const personalBadgeCount = personalTotalAll ?? personalProjects.length;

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
  const rows = visibleItems.map((project, index) => {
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
    const previewQuery = project.previewRevision
      ? `?v=${encodeURIComponent(project.previewRevision)}`
      : "";
    const previewPath = shared
      ? `notebook/groups/${encodeURIComponent(activeGroupId)}/projects/${id}/preview.svg${previewQuery}`
      : `projects/${id}/preview.svg?v=${project.revision ?? 0}`;
    return (
      <article key={project.id} className={`notebook-card home-circuit-card ${cardTone(activePage * NOTEBOOK_COLLECTION_PAGE_SIZE + index)}`}>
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

  const showTopPager = activeTotal > NOTEBOOK_COLLECTION_PAGE_SIZE;
  const keepPagerDuringServerTurn = activeServerPaged && !awaitingGroup && !loadingGroups && showTopPager;

  function renderResults() {
    if (error) return <div role="alert" className="home-circuits-error">
      {error} <button type="button" className="sort-button" disabled={loading} onClick={refresh}>重试</button>
    </div>;
    if (scopeLoading && !keepPagerDuringServerTurn) {
      return <div className="empty-state" role="status">正在加载电路库…</div>;
    }
    if (shared && !activeGroup) return (
      <div className="empty-state">
        <strong>{scope === "public" ? "暂未配置公共电路库" : "还没有加入任何群组"}</strong>
        <p><button className="link-button inline-action" type="button" onClick={onOpenGroups}>前往群组页面</button>
          {scope === "public" && isSystemAdmin ? "创建全员可见的公共群组。" : "查看可访问的群组。"}</p>
      </div>
    );
    if (!scopeLoading && !activeTotal) {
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
      {showTopPager && (
        <div className="home-circuits-top-pager">
          <Pagination
            compact
            page={activePage}
            pageSize={NOTEBOOK_COLLECTION_PAGE_SIZE}
            total={activeTotal}
            busy={scopeLoading}
            onPage={onSelectPage}
            label="电路顶部分页"
          />
        </div>
      )}
      {scopeLoading ? (
        <div className="empty-state" role="status">正在加载第 {activePage + 1} 页…</div>
      ) : cards ? <div className="notebook-grid">
        {!shared && !query && activePage === 0 && <a className="notebook-card create-card home-circuit-create-card" href="/canvas">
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
      <Pagination
        page={activePage}
        pageSize={NOTEBOOK_COLLECTION_PAGE_SIZE}
        total={activeTotal}
        busy={scopeLoading}
        onPage={onSelectPage}
        label="电路分页"
      />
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
          <p>{query && !error && !scopeLoading ? `找到 ${activeTotal} 个匹配的电路` : "浏览你的云端电路、群组共享电路和公共电路库。"}</p>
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
            ["personal", "我的云端电路", personalBadgeCount, CircuitBoard],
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
