"use client";

import { CircuitBoard, LayoutGrid, List as ListIcon, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";

export type CircuitViewMode = "grid" | "list";
export type CircuitSortMode = "recent" | "name";

interface HomeCircuitsToolbarProps {
  searchQuery: string;
  onSearchChange: (query: string) => void;
  viewMode: CircuitViewMode;
  onViewModeChange: (mode: CircuitViewMode) => void;
  sortMode: CircuitSortMode;
  onSortModeChange: (mode: CircuitSortMode) => void;
  loading: boolean;
  refreshLabel: string;
  onRefresh: () => void;
}

const sortLabels = { recent: "最近更新", name: "名称" };

export function HomeCircuitsToolbar({
  searchQuery, onSearchChange, viewMode, onViewModeChange, sortMode, onSortModeChange,
  loading, refreshLabel, onRefresh,
}: HomeCircuitsToolbarProps) {
  const searchInput = useRef<HTMLInputElement>(null);
  const sortWrap = useRef<HTMLDivElement>(null);
  const sortTrigger = useRef<HTMLButtonElement>(null);
  const [sortOpen, setSortOpen] = useState(false);

  useEffect(() => {
    if (!sortOpen) return;
    const dismissOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !sortWrap.current?.contains(event.target)) setSortOpen(false);
    };
    const dismissOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setSortOpen(false);
        sortTrigger.current?.focus();
      }
    };
    document.addEventListener("pointerdown", dismissOutside);
    document.addEventListener("keydown", dismissOnEscape);
    return () => {
      document.removeEventListener("pointerdown", dismissOutside);
      document.removeEventListener("keydown", dismissOnEscape);
    };
  }, [sortOpen]);

  return (
    <>
      <div className={`collection-search ${searchQuery ? "search-open" : ""}`}>
        <button type="button" className="icon-button" title="搜索" aria-label="搜索" onClick={() => searchInput.current?.focus()}>⌕</button>
        <input ref={searchInput} type="search" value={searchQuery}
          aria-label="搜索电路、作者、说明" placeholder="搜索电路、作者、说明"
          onChange={(event) => onSearchChange(event.target.value)} />
      </div>
      <div className="segmented" role="group" aria-label="显示方式">
        {([
          ["grid", LayoutGrid, "卡片视图"],
          ["list", ListIcon, "列表视图"],
        ] as const).map(([mode, Icon, label]) => (
          <button type="button" key={mode} className={viewMode === mode ? "active" : ""}
            aria-label={label} title={label} aria-pressed={viewMode === mode} onClick={() => onViewModeChange(mode)}>
            <Icon size={16} aria-hidden="true" />
          </button>
        ))}
      </div>
      <div className="sort-menu-wrap" ref={sortWrap}>
        <button type="button" ref={sortTrigger} className="sort-button" aria-expanded={sortOpen}
          onClick={() => setSortOpen(!sortOpen)}>
          {sortLabels[sortMode]} <span aria-hidden="true">▾</span>
        </button>
        {sortOpen && (
          <div className="popover sort-menu">
            {(["recent", "name"] as const).map((mode) => (
              <button type="button" key={mode} aria-pressed={sortMode === mode}
                onClick={() => {
                  onSortModeChange(mode);
                  setSortOpen(false);
                  sortTrigger.current?.focus();
                }}>
                {sortLabels[mode]}
              </button>
            ))}
          </div>
        )}
      </div>
      <button type="button" className="sort-button home-circuit-refresh-button" disabled={loading} onClick={onRefresh}>
        <RefreshCw size={14} className={loading ? "busy-spin" : undefined} aria-hidden="true" />
        <span aria-live="polite">{loading ? "刷新中…" : refreshLabel || "刷新"}</span>
      </button>
      <a className="new-pill home-canvas-cta" href="/canvas">
        <CircuitBoard size={15} aria-hidden="true" /> 打开电路画布
      </a>
    </>
  );
}
