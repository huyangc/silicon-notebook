import { requestCanvasBlob } from "./api-client.ts";
import { getToken } from "./auth-session.ts";

/** Maximum simultaneous SVG preview fetches across circuit library cards. */
export const CIRCUIT_PREVIEW_MAX_CONCURRENT = 4;

/** Bounded in-memory LRU cache capacity for decoded preview blobs. */
export const CIRCUIT_PREVIEW_CACHE_MAX_ENTRIES = 96;

/** Skip caching single preview blobs larger than this byte ceiling. */
export const CIRCUIT_PREVIEW_CACHE_MAX_BYTES = 512 * 1024;

export type CircuitPreviewFetcher = (
  path: string,
  options: { tag: string; signal?: AbortSignal },
) => Promise<Blob>;

export interface CircuitPreviewLoadOptions {
  tag: string;
  signal?: AbortSignal;
  /** Session scope key for multi-user isolation; defaults to the current auth token. */
  scopeKey?: string;
}

interface QueuedPreviewTask {
  path: string;
  tag: string;
  scopeKey: string;
  explicitScope: boolean;
  sessionGen: number;
  cacheGen: number;
  cacheKey: string;
  signal?: AbortSignal;
  resolve: (blob: Blob | null) => void;
  onAbort?: () => void;
}

interface ActivePreviewTask {
  scopeKey: string;
  controller: AbortController;
}

export interface CircuitPreviewLoader {
  load: (path: string, options: CircuitPreviewLoadOptions) => Promise<Blob | null>;
  clear: () => void;
  stats: () => { active: number; queued: number; cached: number };
}

export function createCircuitPreviewLoader({
  fetchBlob = (path, options) => requestCanvasBlob(path, options),
  maxConcurrent = CIRCUIT_PREVIEW_MAX_CONCURRENT,
  maxCacheEntries = CIRCUIT_PREVIEW_CACHE_MAX_ENTRIES,
  maxCacheBytes = CIRCUIT_PREVIEW_CACHE_MAX_BYTES,
  getScopeKey = () => getToken() ?? "",
}: {
  fetchBlob?: CircuitPreviewFetcher;
  maxConcurrent?: number;
  maxCacheEntries?: number;
  maxCacheBytes?: number;
  getScopeKey?: () => string;
} = {}): CircuitPreviewLoader {
  const cache = new Map<string, Blob>();
  const queue: QueuedPreviewTask[] = [];
  const inFlight = new Set<ActivePreviewTask>();
  let activeScope: string | null = null;
  let sessionGen = 0;
  let cacheGen = 0;

  function dropStaleQueued(currentScope: string): void {
    for (let i = queue.length - 1; i >= 0; i -= 1) {
      const task = queue[i]!;
      if (task.scopeKey !== currentScope) {
        queue.splice(i, 1);
        if (task.signal && task.onAbort) {
          task.signal.removeEventListener("abort", task.onAbort);
        }
        task.resolve(null);
      }
    }
  }

  function abortStaleInFlight(currentScope: string): void {
    for (const running of inFlight) {
      if (running.scopeKey !== currentScope) {
        running.controller.abort();
      }
    }
  }

  function syncScope(scopeKey: string): void {
    if (activeScope !== null && activeScope !== scopeKey) {
      cache.clear();
      sessionGen += 1;
      cacheGen += 1;
      dropStaleQueued(scopeKey);
      abortStaleInFlight(scopeKey);
    }
    activeScope = scopeKey;
  }

  function readCache(cacheKey: string): Blob | null {
    const hit = cache.get(cacheKey);
    if (!hit) return null;
    // Refresh LRU order.
    cache.delete(cacheKey);
    cache.set(cacheKey, hit);
    return hit;
  }

  function writeCache(cacheKey: string, blob: Blob): void {
    if (maxCacheEntries <= 0 || blob.size > maxCacheBytes) return;
    if (cache.has(cacheKey)) cache.delete(cacheKey);
    cache.set(cacheKey, blob);
    while (cache.size > maxCacheEntries) {
      const oldest = cache.keys().next().value;
      if (oldest === undefined) break;
      cache.delete(oldest);
    }
  }

  function scopeMatches(task: QueuedPreviewTask): boolean {
    const liveScope = task.explicitScope ? activeScope : getScopeKey();
    if (!task.explicitScope && liveScope !== null) {
      syncScope(liveScope);
    }
    return task.scopeKey === liveScope && task.sessionGen === sessionGen;
  }

  function pump(): void {
    while (inFlight.size < maxConcurrent && queue.length > 0) {
      const task = queue.shift()!;
      if (task.signal && task.onAbort) {
        task.signal.removeEventListener("abort", task.onAbort);
      }
      if (task.signal?.aborted || !scopeMatches(task)) {
        task.resolve(null);
        continue;
      }

      const cached = readCache(task.cacheKey);
      if (cached) {
        task.resolve(cached);
        continue;
      }

      const controller = new AbortController();
      const running: ActivePreviewTask = { scopeKey: task.scopeKey, controller };
      inFlight.add(running);
      const forwardAbort = () => controller.abort();
      task.signal?.addEventListener("abort", forwardAbort, { once: true });

      const settle = (result: Blob | null) => {
        task.signal?.removeEventListener("abort", forwardAbort);
        inFlight.delete(running);
        pump();
        task.resolve(result);
      };

      fetchBlob(task.path, { tag: task.tag, signal: controller.signal })
        .then((blob) => {
          if (task.signal?.aborted || controller.signal.aborted || !blob || !scopeMatches(task)) {
            settle(null);
            return;
          }
          if (task.cacheGen === cacheGen) writeCache(task.cacheKey, blob);
          settle(blob);
        })
        .catch(() => {
          settle(null);
        });
    }
  }

  return {
    load(path, options) {
      const explicitScope = options.scopeKey !== undefined;
      const scopeKey = options.scopeKey ?? getScopeKey();
      syncScope(scopeKey);
      if (options.signal?.aborted) return Promise.resolve(null);

      const cacheKey = `${scopeKey}\0${path}`;
      const cached = readCache(cacheKey);
      if (cached) return Promise.resolve(cached);

      return new Promise<Blob | null>((resolve) => {
        const task: QueuedPreviewTask = {
          path,
          tag: options.tag,
          scopeKey,
          explicitScope,
          sessionGen,
          cacheGen,
          cacheKey,
          signal: options.signal,
          resolve,
        };
        if (options.signal) {
          const onAbort = () => {
            const idx = queue.indexOf(task);
            if (idx >= 0) {
              queue.splice(idx, 1);
              resolve(null);
            }
          };
          task.onAbort = onAbort;
          options.signal.addEventListener("abort", onAbort, { once: true });
        }
        queue.push(task);
        pump();
      });
    },
    clear() {
      cache.clear();
      cacheGen += 1;
    },
    stats() {
      return { active: inFlight.size, queued: queue.length, cached: cache.size };
    },
  };
}

const defaultPreviewLoader = createCircuitPreviewLoader();

export function loadCircuitPreview(
  path: string,
  options: CircuitPreviewLoadOptions,
): Promise<Blob | null> {
  return defaultPreviewLoader.load(path, options);
}

export function clearCircuitPreviewCache(): void {
  defaultPreviewLoader.clear();
}
