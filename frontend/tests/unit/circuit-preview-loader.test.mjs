import assert from "node:assert/strict";
import test from "node:test";

import { createCircuitPreviewLoader } from "../../app/circuit-preview-loader.ts";

function svgBlob(label) {
  return new Blob([`<svg>${label}</svg>`], { type: "image/svg+xml" });
}

test("limits simultaneous preview fetches and drains the queue in order", async () => {
  const started = [];
  const resolvers = new Map();
  let inFlight = 0;
  let peakInFlight = 0;

  const loader = createCircuitPreviewLoader({
    maxConcurrent: 4,
    getScopeKey: () => "user-a",
    fetchBlob(path) {
      started.push(path);
      inFlight += 1;
      peakInFlight = Math.max(peakInFlight, inFlight);
      return new Promise((resolve) => {
        resolvers.set(path, () => {
          inFlight -= 1;
          resolve(svgBlob(path));
        });
      });
    },
  });

  const paths = Array.from({ length: 10 }, (_, i) => `projects/p-${i + 1}/preview.svg`);
  const pending = paths.map((path) => loader.load(path, { tag: "test" }));

  assert.equal(peakInFlight, 4);
  assert.deepEqual(started, paths.slice(0, 4));
  assert.deepEqual(loader.stats(), { active: 4, queued: 6, cached: 0 });

  for (const path of paths) {
    assert.ok(resolvers.has(path), `expected ${path} to be started`);
    resolvers.get(path)();
    await Promise.resolve();
    await Promise.resolve();
  }

  const blobs = await Promise.all(pending);
  assert.equal(peakInFlight, 4);
  assert.deepEqual(started, paths);
  assert.equal(blobs.filter(Boolean).length, 10);
  assert.deepEqual(loader.stats(), { active: 0, queued: 0, cached: 10 });
});

test("aborted queued previews never hit the network and aborted in-flight previews free slots", async () => {
  const started = [];
  const aborted = [];
  const resolvers = new Map();

  const loader = createCircuitPreviewLoader({
    maxConcurrent: 2,
    getScopeKey: () => "user-a",
    fetchBlob(path, { signal }) {
      started.push(path);
      return new Promise((resolve, reject) => {
        signal?.addEventListener("abort", () => {
          aborted.push(path);
          reject(new DOMException("aborted", "AbortError"));
        }, { once: true });
        resolvers.set(path, () => resolve(svgBlob(path)));
      });
    },
  });

  const c1 = new AbortController();
  const c2 = new AbortController();
  const c3 = new AbortController();
  const c4 = new AbortController();

  const p1 = loader.load("p1", { tag: "test", signal: c1.signal });
  const p2 = loader.load("p2", { tag: "test", signal: c2.signal });
  const p3 = loader.load("p3", { tag: "test", signal: c3.signal });
  const p4 = loader.load("p4", { tag: "test", signal: c4.signal });

  assert.deepEqual(started, ["p1", "p2"]);
  // Abort queued p3 before it ever starts.
  c3.abort();
  assert.equal(await p3, null);
  assert.deepEqual(loader.stats(), { active: 2, queued: 1, cached: 0 });

  // Abort in-flight p1; p4 should immediately start instead of p3.
  c1.abort();
  assert.equal(await p1, null);
  assert.deepEqual(aborted, ["p1"]);
  assert.deepEqual(started, ["p1", "p2", "p4"]);

  resolvers.get("p2")();
  resolvers.get("p4")();
  assert.ok(await p2);
  assert.ok(await p4);
  assert.deepEqual(started, ["p1", "p2", "p4"]);
});

test("reuses cached previews with LRU eviction, skips oversized blobs, and isolates sessions", async () => {
  let scope = "token-alice";
  const fetched = [];
  const loader = createCircuitPreviewLoader({
    maxConcurrent: 4,
    maxCacheEntries: 2,
    maxCacheBytes: 64,
    getScopeKey: () => scope,
    async fetchBlob(path) {
      fetched.push(`${scope}:${path}`);
      if (path === "huge") return new Blob(["x".repeat(128)], { type: "image/svg+xml" });
      return svgBlob(path);
    },
  });

  assert.ok(await loader.load("a", { tag: "test" }));
  assert.ok(await loader.load("b", { tag: "test" }));
  // Touch "a" so "b" becomes least recently used.
  assert.ok(await loader.load("a", { tag: "test" }));
  assert.deepEqual(fetched, ["token-alice:a", "token-alice:b"]);

  // Loading "c" evicts "b", keeping "a" and "c".
  assert.ok(await loader.load("c", { tag: "test" }));
  assert.ok(await loader.load("a", { tag: "test" }));
  assert.ok(await loader.load("b", { tag: "test" }));
  assert.deepEqual(fetched, [
    "token-alice:a",
    "token-alice:b",
    "token-alice:c",
    "token-alice:b",
  ]);

  // Oversized blobs are returned but not cached.
  assert.ok(await loader.load("huge", { tag: "test" }));
  assert.ok(await loader.load("huge", { tag: "test" }));
  assert.equal(fetched.filter((entry) => entry === "token-alice:huge").length, 2);

  // Switching session scope clears cached previews so another user never sees them.
  scope = "token-bob";
  assert.ok(await loader.load("b", { tag: "test" }));
  assert.equal(fetched.at(-1), "token-bob:b");
});

test("clear prevents stale in-flight responses from repopulating the cache", async () => {
  let resolveFirst;
  let calls = 0;
  const loader = createCircuitPreviewLoader({
    getScopeKey: () => "user-a",
    fetchBlob(path) {
      calls += 1;
      if (calls === 1) {
        return new Promise((resolve) => {
          resolveFirst = () => resolve(svgBlob("stale"));
        });
      }
      return Promise.resolve(svgBlob(`${path}-fresh`));
    },
  });

  const first = loader.load("p1", { tag: "test" });
  loader.clear();
  resolveFirst();
  assert.ok(await first);
  assert.equal(loader.stats().cached, 0);

  const second = await loader.load("p1", { tag: "test" });
  assert.ok(second);
  assert.equal(calls, 2);
  assert.equal(loader.stats().cached, 1);
});

test("discards queued and in-flight previews when the session token changes", async () => {
  let scope = "token-alice";
  const started = [];
  const aborted = [];
  const resolvers = new Map();

  const loader = createCircuitPreviewLoader({
    maxConcurrent: 1,
    getScopeKey: () => scope,
    fetchBlob(path, { signal }) {
      const key = `${scope}:${path}`;
      started.push(key);
      return new Promise((resolve, reject) => {
        signal?.addEventListener("abort", () => {
          aborted.push(key);
          reject(new DOMException("aborted", "AbortError"));
        }, { once: true });
        resolvers.set(key, () => resolve(svgBlob(key)));
      });
    },
  });

  // Alice starts p1 (in-flight) and queues p2, p3.
  const alice1 = loader.load("p1", { tag: "test" });
  const alice2 = loader.load("p2", { tag: "test" });
  const alice3 = loader.load("p3", { tag: "test" });
  assert.deepEqual(started, ["token-alice:p1"]);
  assert.deepEqual(loader.stats(), { active: 1, queued: 2, cached: 0 });

  // Session switches to Bob before Alice's queue drains.
  scope = "token-bob";
  // Even if Alice's in-flight request finishes first without a new Bob load(),
  // pump() must detect the token change and discard Alice's queued tasks.
  resolvers.get("token-alice:p1")();
  assert.equal(await alice1, null);
  assert.equal(await alice2, null);
  assert.equal(await alice3, null);
  assert.deepEqual(started, ["token-alice:p1"]);
  assert.deepEqual(loader.stats(), { active: 0, queued: 0, cached: 0 });

  // Also test switching session via a new load() while an older session is in-flight + queued.
  scope = "token-carol";
  const carol1 = loader.load("c1", { tag: "test" });
  const carol2 = loader.load("c2", { tag: "test" });
  assert.deepEqual(started, ["token-alice:p1", "token-carol:c1"]);

  scope = "token-dave";
  const dave1 = loader.load("d1", { tag: "test" });
  assert.equal(await carol1, null);
  assert.equal(await carol2, null);
  assert.ok(aborted.includes("token-carol:c1"));
  assert.deepEqual(started, ["token-alice:p1", "token-carol:c1", "token-dave:d1"]);

  resolvers.get("token-dave:d1")();
  assert.ok(await dave1);
  assert.deepEqual(loader.stats(), { active: 0, queued: 0, cached: 1 });
});
