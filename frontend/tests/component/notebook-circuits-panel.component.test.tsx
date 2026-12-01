import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { clearCircuitPreviewCache } from "../../app/circuit-preview-loader";
import { NotebookCircuitsPanel } from "../../app/notebook-circuits-panel";

const { readJson, readBlob } = vi.hoisted(() => ({
  readJson: vi.fn<(path: string, init?: RequestInit) => Promise<unknown>>(),
  readBlob: vi.fn<(path: string, init?: RequestInit) => Promise<Blob>>(),
}));

vi.mock("../../app/api-client", () => ({
  requestCanvasJson: readJson,
  requestCanvasBlob: readBlob,
}));

function makeProjects(count: number, notebookId = "nb-1") {
  return Array.from({ length: count }, (_, i) => ({
    id: `proj-${i + 1}`,
    notebookId,
    authorId: "u-1",
    authorName: "Lin",
    name: `电路工程 ${String(i + 1).padStart(2, "0")}`,
    description: "",
    status: "approved" as const,
    reviewerName: null,
    reviewNote: "",
    updatedAt: "2026-01-01T00:00:00Z",
  }));
}

function makeComponents(count: number, notebookId = "nb-1") {
  return Array.from({ length: count }, (_, i) => ({
    id: `comp-${i + 1}`,
    notebookId,
    authorId: "u-1",
    authorName: "Lin",
    name: `自定义器件 ${String(i + 1).padStart(2, "0")}`,
    description: "",
    status: "approved" as const,
    capability: "with-circuit",
    pinCount: 3,
    reviewerName: null,
    reviewNote: "",
    updatedAt: "2026-01-01T00:00:00Z",
  }));
}

const jsonResponses = new Map<string, () => Promise<unknown>>();

function serveJson(path: string, payload: unknown) {
  jsonResponses.set(path, async () => payload);
}

const origCreateObjectURL = URL.createObjectURL;
const origRevokeObjectURL = URL.revokeObjectURL;

beforeEach(() => {
  clearCircuitPreviewCache();
  jsonResponses.clear();
  readJson.mockReset().mockImplementation(async (path) => {
    const handler = jsonResponses.get(path);
    if (!handler) throw new Error(`未配置测试接口 ${path}`);
    return handler();
  });
  readBlob.mockReset().mockImplementation(async () => new Blob(["<svg/>"], { type: "image/svg+xml" }));
  URL.createObjectURL = vi.fn(() => "blob:preview");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  cleanup();
  URL.createObjectURL = origCreateObjectURL;
  URL.revokeObjectURL = origRevokeObjectURL;
  vi.restoreAllMocks();
});

it("paginates projects at 24 per page and only fetches previews for the visible page", async () => {
  const meta = { id: "nb-1", name: "模拟电路", access: "owner", isAdmin: true };
  serveJson("notebook/notebooks/nb-1/projects?status=approved", {
    notebook: meta,
    projects: makeProjects(27),
    pendingCount: 0,
  });
  serveJson("notebook/notebooks/nb-1/components?status=approved", {
    notebook: meta,
    components: [],
    pendingCount: 0,
  });

  render(<NotebookCircuitsPanel notebookId="nb-1" notebookName="模拟电路" />);

  expect(await screen.findByRole("heading", { name: "电路工程 01" })).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(24);
  expect(screen.queryByRole("heading", { name: "电路工程 25" })).toBeNull();

  // Only page 1 items (proj-1..proj-24) request SVG previews; off-page proj-25..27 never fetch.
  const fetchedPage1 = readBlob.mock.calls.map(([path]) => path);
  expect(fetchedPage1.some((path) => path.includes("proj-25"))).toBe(false);
  expect(fetchedPage1.some((path) => path.includes("proj-27"))).toBe(false);

  const pager = screen.getByRole("navigation", { name: "电路工程分页" });
  expect(within(pager).getByText("1–24 / 27")).toBeVisible();

  fireEvent.click(within(pager).getByRole("button", { name: "下一页" }));
  expect(await screen.findByRole("heading", { name: "电路工程 25" })).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(3);
  expect(screen.queryByRole("heading", { name: "电路工程 01" })).toBeNull();
  expect(readBlob.mock.calls.some(([path]) => path.includes("proj-25"))).toBe(true);
});

it("paginates custom components and resets page when switching kind or filter", async () => {
  const meta = { id: "nb-1", name: "模拟电路", access: "owner", isAdmin: true };
  serveJson("notebook/notebooks/nb-1/projects?status=approved", {
    notebook: meta,
    projects: makeProjects(26),
    pendingCount: 0,
  });
  serveJson("notebook/notebooks/nb-1/components?status=approved", {
    notebook: meta,
    components: makeComponents(25),
    pendingCount: 0,
  });
  serveJson("notebook/notebooks/nb-1/projects?status=mine", {
    notebook: meta,
    projects: makeProjects(26),
    pendingCount: 0,
  });
  serveJson("notebook/notebooks/nb-1/components?status=mine", {
    notebook: meta,
    components: makeComponents(25),
    pendingCount: 0,
  });

  render(<NotebookCircuitsPanel notebookId="nb-1" notebookName="模拟电路" />);
  await screen.findByRole("heading", { name: "电路工程 01" });

  // Switch to components and advance to page 2.
  fireEvent.click(screen.getByRole("tab", { name: /器件库/ }));
  expect(screen.getAllByRole("article")).toHaveLength(24);
  const compPager = screen.getByRole("navigation", { name: "器件库分页" });
  fireEvent.click(within(compPager).getByRole("button", { name: "下一页" }));
  expect(screen.getByRole("heading", { name: "自定义器件 25" })).toBeVisible();

  // Switching filter resets pagination to page 1.
  fireEvent.click(screen.getByRole("tab", { name: "我的提交" }));
  expect(await screen.findByRole("heading", { name: "自定义器件 01" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "自定义器件 25" })).toBeNull();
});

it("clamps to the previous page after removing the sole item on page 3 and preserves page on refresh", async () => {
  const meta = { id: "nb-1", name: "模拟电路", access: "owner", isAdmin: true };
  let items = makeProjects(49);
  jsonResponses.set("notebook/notebooks/nb-1/projects?status=approved", async () => ({
    notebook: meta,
    projects: items,
    pendingCount: 0,
  }));
  serveJson("notebook/notebooks/nb-1/components?status=approved", {
    notebook: meta,
    components: [],
    pendingCount: 0,
  });
  jsonResponses.set("notebook/notebooks/nb-1/projects/proj-49", async () => {
    items = items.slice(0, 48);
    return { deleted: "proj-49" };
  });

  render(<NotebookCircuitsPanel notebookId="nb-1" notebookName="模拟电路" />);
  await screen.findByRole("heading", { name: "电路工程 01" });

  // Advance to page 3 (item 49).
  const pager = screen.getByRole("navigation", { name: "电路工程分页" });
  fireEvent.click(within(pager).getByRole("button", { name: "下一页" }));
  fireEvent.click(within(pager).getByRole("button", { name: "下一页" }));
  expect(screen.getByRole("heading", { name: "电路工程 49" })).toBeVisible();

  // Manual refresh on page 3 preserves page 3 when the list is unchanged.
  fireEvent.click(screen.getByRole("button", { name: "刷新电路库" }));
  expect(await screen.findByRole("heading", { name: "电路工程 49" })).toBeVisible();

  // Removing the only item on page 3 clamps to page 2 (items 25..48), not page 1.
  fireEvent.click(screen.getByRole("button", { name: "移除" }));
  expect(await screen.findByRole("heading", { name: "电路工程 25" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "电路工程 01" })).toBeNull();
});

it("disables refresh while loading, clears preview cache, and shows local refresh feedback", async () => {
  const meta = { id: "nb-1", name: "模拟电路", access: "owner", isAdmin: true };
  serveJson("notebook/notebooks/nb-1/projects?status=approved", {
    notebook: meta,
    projects: makeProjects(1),
    pendingCount: 0,
  });
  serveJson("notebook/notebooks/nb-1/components?status=approved", {
    notebook: meta,
    components: [],
    pendingCount: 0,
  });

  render(<NotebookCircuitsPanel notebookId="nb-1" notebookName="模拟电路" />);
  await screen.findByRole("heading", { name: "电路工程 01" });
  await vi.waitFor(() => expect(readBlob).toHaveBeenCalledTimes(1));

  const pending = Promise.withResolvers<unknown>();
  jsonResponses.set("notebook/notebooks/nb-1/projects?status=approved", () => pending.promise);

  vi.useFakeTimers();
  try {
    const refreshBtn = screen.getByRole("button", { name: "刷新电路库" });
    fireEvent.click(refreshBtn);
    expect(refreshBtn).toBeDisabled();

    await act(async () => {
      pending.resolve({ notebook: meta, projects: makeProjects(1), pendingCount: 0 });
    });
    expect(screen.getByText("已刷新")).toBeVisible();
    expect(refreshBtn).toBeEnabled();
    expect(readBlob).toHaveBeenCalledTimes(2);

    act(() => vi.runOnlyPendingTimers());
    expect(screen.queryByText("已刷新")).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});
