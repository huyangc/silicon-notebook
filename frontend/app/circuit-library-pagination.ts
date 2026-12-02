/** Debounce delay (ms) before sending server-side circuit search queries while typing. */
export const CIRCUIT_LIBRARY_SEARCH_DEBOUNCE_MS = 220;

export type CircuitLibrarySortMode = "recent" | "name";

export interface ServerPagedPayload {
  total?: unknown;
  totalCount?: unknown;
  totalAll?: unknown;
}

/** Build query string for auto-canvas project list endpoints (`projects`, `notebook/groups/:id/projects`, `notebook/notebooks/:id/projects`). */
export function buildCircuitProjectsQuery({
  status,
  page,
  pageSize,
  search,
  sortMode,
}: {
  status?: string;
  page: number;
  pageSize: number;
  search?: string;
  sortMode?: CircuitLibrarySortMode;
}): string {
  const params = new URLSearchParams();
  if (status) params.set("status", status);
  params.set("page", String(Math.max(0, Math.floor(page)) + 1));
  params.set("pageSize", String(Math.max(1, Math.floor(pageSize))));
  if (sortMode) params.set("order", sortMode === "name" ? "name" : "newest");
  const trimmed = search?.trim() ?? "";
  if (trimmed) params.set("q", trimmed);
  // Skip heavy facet-count aggregations when only rendering a page of circuits.
  params.set("includeStats", "0");
  return params.toString();
}

/** Build query string for auto-canvas component list endpoints (`notebook/notebooks/:id/components`). */
export function buildCircuitComponentsQuery({
  status,
  page,
  pageSize,
}: {
  status: string;
  page: number;
  pageSize: number;
}): string {
  const safePage = Math.max(0, Math.floor(page));
  const safeSize = Math.max(1, Math.floor(pageSize));
  const params = new URLSearchParams({
    status,
    limit: String(safeSize),
    offset: String(safePage * safeSize),
  });
  return params.toString();
}

/** Extract authoritative server total count when the endpoint returns server-side pagination metadata; null signals a legacy unpaginated server. */
export function resolveServerTotal(payload: ServerPagedPayload | null | undefined): number | null {
  if (!payload || typeof payload !== "object") return null;
  if (typeof payload.total === "number" && Number.isFinite(payload.total) && payload.total >= 0) {
    return Math.floor(payload.total);
  }
  if (
    typeof payload.totalCount === "number"
    && Number.isFinite(payload.totalCount)
    && payload.totalCount >= 0
  ) {
    return Math.floor(payload.totalCount);
  }
  return null;
}

/** Extract total unfiltered personal circuit count for scope tab badges. */
export function resolveServerTotalAll(
  payload: ServerPagedPayload | null | undefined,
  hasSearch: boolean,
): number | null {
  if (!payload || typeof payload !== "object") return null;
  if (
    typeof payload.totalAll === "number"
    && Number.isFinite(payload.totalAll)
    && payload.totalAll >= 0
  ) {
    return Math.floor(payload.totalAll);
  }
  return hasSearch ? null : resolveServerTotal(payload);
}

/** Clamp a 0-based page index against the server-reported total count. */
export function clampedServerPage(currentPage: number, total: number, pageSize: number): number {
  if (total <= 0) return 0;
  const lastPage = Math.max(0, Math.ceil(total / Math.max(1, pageSize)) - 1);
  return Math.min(Math.max(0, Math.floor(currentPage)), lastPage);
}
