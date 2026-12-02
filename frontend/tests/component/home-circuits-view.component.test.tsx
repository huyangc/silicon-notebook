import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { clearCircuitPreviewCache } from "../../app/circuit-preview-loader";
import { HomeCircuitsView } from "../../app/home-circuits-view";

const { read, readBlob } = vi.hoisted(() => ({
  read: vi.fn<(path: string) => Promise<unknown>>(),
  readBlob: vi.fn<(path: string) => Promise<Blob | null>>(),
}));
vi.mock("../../app/api-client", () => ({
  requestCanvasJson: read,
  requestCanvasBlob: readBlob,
}));

function project(name: string, updatedAt: string, id = name) {
  return { id, name, updatedAt, revision: 1 };
}

function group(id: string, name: string, isPublic = false) {
  return {
    id, name, isPublic, kind: "group", isAdmin: false, description: "",
    memberCount: 2, approvedProjectCount: 1, approvedComponentCount: 0,
  };
}

const alpha = project("Alpha", "2026-01-01", "a/b");
const zeta = project("Zeta", "2026-01-02");
const responses = new Map<string, (path: string) => Promise<unknown>>();
function serve(path: string, data: unknown) {
  responses.set(path, async () => data);
}
function lookupResponse(path: string) {
  const exact = responses.get(path);
  if (exact) return exact;
  // Legacy test fixtures register paths without pagination query params; match base path + status.
  const [base, rawQuery = ""] = path.split("?");
  if (responses.has(base)) return responses.get(base);
  const status = new URLSearchParams(rawQuery).get("status");
  if (status && responses.has(`${base}?status=${status}`)) {
    return responses.get(`${base}?status=${status}`);
  }
  return undefined;
}

beforeEach(() => {
  clearCircuitPreviewCache();
  responses.clear();
  serve("projects", { projects: [alpha, zeta] });
  serve("notebook/groups", { groups: [] });
  read.mockReset().mockImplementation(async (path) => {
    const response = lookupResponse(path);
    if (!response) throw new Error(`测试未配置接口 ${path}`);
    return response(path);
  });
  readBlob.mockReset().mockResolvedValue(null);
});

function mount(isSystemAdmin = false) {
  const onOpenGroups = vi.fn();
  render(<HomeCircuitsView isSystemAdmin={isSystemAdmin} onOpenGroups={onOpenGroups} />);
  return onOpenGroups;
}

function filter(value: string) {
  fireEvent.change(screen.getByRole("searchbox"), { target: { value } });
}

function selectScope(name: RegExp) {
  fireEvent.click(screen.getByRole("tab", { name }));
}

it("waits for the toolbar target and mounts the controls inside it", async () => {
  const props = { isSystemAdmin: false, onOpenGroups: vi.fn() };
  const { container, rerender } = render(<HomeCircuitsView {...props} toolbarTarget={null} />);
  await screen.findByRole("heading", { name: "Alpha" });
  expect(within(container).queryByRole("button", { name: "卡片视图" })).toBeNull();
  expect(within(container).getByRole("searchbox")).toBeVisible();

  const target = document.createElement("div");
  rerender(<HomeCircuitsView {...props} toolbarTarget={target} />);
  expect(target).toContainElement(within(target).getByRole("button", { name: "卡片视图" }));
  expect(within(target).queryByRole("searchbox")).toBeNull();
  expect(within(container).queryByRole("button", { name: "卡片视图" })).toBeNull();
  const heading = within(container).getByRole("heading", { name: "我的电路库" });
  const titleRow = heading.closest(".collection-title-with-search") as HTMLElement | null;
  expect(titleRow).not.toBeNull();
  expect(within(titleRow!).getByRole("searchbox")).toBeVisible();
});

it("opens the canvas from the leading create card, project card and list row", async () => {
  mount();
  const heading = await screen.findByRole("heading", { name: "Alpha" });
  const create = screen.getByRole("link", { name: /新建电路/ });
  expect(create).toHaveAttribute("href", "/canvas");
  expect(create.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(heading.closest("a")).toHaveAttribute("href", "/canvas/?project=a%2Fb");
  const card = heading.closest("article")!;
  expect(within(card).getByRole("link", { name: "在画布中打开" })).toHaveAttribute("href", "/canvas/?project=a%2Fb");
  fireEvent.click(screen.getByRole("button", { name: "列表视图" }));
  for (const label of ["名称", "更新时间", "操作"]) expect(screen.getByText(label)).toBeVisible();
  expect(screen.queryByRole("link", { name: /新建电路/ })).toBeNull();
  expect(screen.getAllByRole("link", { name: "在画布中打开" }).map(link => link.getAttribute("href")))
    .toContain("/canvas/?project=a%2Fb");
});

it("filters by case-insensitive name and clears an empty search inline", async () => {
  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  filter("ALp");
  expect(screen.getByRole("heading", { name: "Alpha" })).toBeVisible();
  expect(screen.queryByText("Zeta")).toBeNull();
  expect(screen.queryByRole("link", { name: /新建电路/ })).toBeNull();
  expect(screen.getByRole("heading", { name: "我的电路库" }).parentElement?.querySelector("p")).toHaveTextContent("1");
  filter("no result");
  expect(screen.getByText("没有找到匹配的电路")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "清空搜索" }));
  expect(screen.getByRole("searchbox")).toHaveValue("");
  expect(screen.getByRole("heading", { name: "Zeta" })).toBeVisible();
});

it("orders projects by update time or name and dismisses sort choices", async () => {
  const user = userEvent.setup();
  serve("projects", { projects: [alpha, project("Old", "invalid"), zeta] });
  mount();
  await screen.findByRole("heading", { name: "Zeta" });
  const names = () => screen.getAllByRole("article").map(card => within(card).getByRole("heading").textContent);
  expect(names()).toEqual(["Zeta", "Alpha", "Old"]);
  const trigger = screen.getByRole("button", { name: /最近/ });
  await user.click(trigger);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("button", { name: "名称" })).toBeNull();
  await user.click(trigger);
  await user.click(screen.getByRole("heading", { name: "我的电路库" }));
  expect(screen.queryByRole("button", { name: "名称" })).toBeNull();
  await user.click(trigger);
  await user.click(screen.getByRole("button", { name: "名称" }));
  expect(names()).toEqual(["Alpha", "Old", "Zeta"]);
  expect(screen.queryByRole("button", { name: "最近更新" })).toBeNull();
});

it("pages through 25 circuits and returns to the first page when switching views", async () => {
  const projects = Array.from({ length: 25 }, (_, i) => project(`电路 ${i + 1}`, `2026-01-${String(i + 1).padStart(2, "0")}`));
  serve("projects", { projects });
  mount();
  await screen.findByRole("heading", { name: "电路 25" });
  expect(screen.getAllByRole("article")).toHaveLength(24);
  expect(screen.queryByText("电路 1")).toBeNull();
  const pager = screen.getByRole("navigation", { name: "电路分页" });
  fireEvent.click(within(pager).getByRole("button", { name: "下一页" }));
  expect(screen.getAllByRole("article")).toHaveLength(1);
  expect(screen.getByRole("heading", { name: "电路 1" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "列表视图" }));
  expect(screen.getByText("电路 25")).toBeVisible();
  expect(screen.queryByText("电路 1")).toBeNull();
});

it("pages, jumps, searches, and sorts server-paged 8,000+ public circuit libraries", async () => {
  const pubGroup = { ...group("pub-1", "公共电路库", true), approvedProjectCount: 8412 };
  serve("notebook/groups", { groups: [pubGroup] });
  responses.set("notebook/groups/pub-1/projects?status=approved", async (fullPath) => {
    const params = new URLSearchParams(fullPath.split("?")[1] ?? "");
    const page = Number(params.get("page") ?? "1");
    const q = params.get("q") ?? "";
    const order = params.get("order") ?? "newest";
    if (q === "opamp") {
      return {
        projects: [{
          id: "op-1", name: "Two-Stage OpAmp", updatedAt: "2026-01-01",
          authorId: "lin", authorName: "Lin", description: "", status: "approved",
        }],
        total: 1,
        totalCount: 1,
        page: 1,
        pageSize: 24,
      };
    }
    const items = Array.from({ length: 24 }, (_, idx) => {
      const num = (page - 1) * 24 + idx + 1;
      return {
        id: `pub-${order}-${num}`,
        name: order === "name" ? `A-电路 ${num}` : `公共电路 ${num}`,
        updatedAt: "2026-01-01",
        authorId: "lin",
        authorName: "Lin",
        description: "",
        status: "approved",
      };
    });
    return { projects: items, total: 8412, totalCount: 8412, page, pageSize: 24 };
  });

  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  selectScope(/公共电路库/);

  expect(await screen.findByRole("heading", { name: "公共电路 1" })).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(24);
  // Both top compact pager and bottom full pager render the full 8,412 total (351 pages).
  const topPager = screen.getByRole("navigation", { name: "电路顶部分页" });
  const bottomPager = screen.getByRole("navigation", { name: "电路分页" });
  expect(within(topPager).getByText("1–24 / 8412")).toBeVisible();
  expect(within(bottomPager).getByText("第 1 / 351 页")).toBeVisible();

  // Flip to page 2 from top pager.
  fireEvent.click(within(topPager).getByRole("button", { name: "下一页" }));
  expect(await screen.findByRole("heading", { name: "公共电路 25" })).toBeVisible();
  expect(read.mock.calls.some(([p]) => p.includes("page=2") && p.includes("includeStats=0"))).toBe(true);

  // Jump directly to page 200.
  const jump = within(bottomPager).getByRole("spinbutton", { name: "跳到第几页" });
  fireEvent.change(jump, { target: { value: "200" } });
  fireEvent.keyDown(jump, { key: "Enter" });
  expect(await screen.findByRole("heading", { name: "公共电路 4777" })).toBeVisible();
  expect(read.mock.calls.some(([p]) => p.includes("page=200"))).toBe(true);

  // Server-side sort resets to page 1 with order=name.
  fireEvent.click(screen.getByRole("button", { name: /最近/ }));
  fireEvent.click(screen.getByRole("button", { name: "名称" }));
  expect(await screen.findByRole("heading", { name: "A-电路 1" })).toBeVisible();
  expect(read.mock.calls.some(([p]) => p.includes("order=name") && p.includes("page=1"))).toBe(true);

  // Server-side search queries the full 8,412 library via q=opamp.
  filter("opamp");
  expect(await screen.findByRole("heading", { name: "Two-Stage OpAmp" })).toBeVisible();
  expect(read.mock.calls.some(([p]) => p.includes("q=opamp"))).toBe(true);
});

it("preserves personal totalAll on the scope tab badge while searching server-paged personal circuits", async () => {
  responses.set("projects", async (fullPath) => {
    const params = new URLSearchParams(fullPath.split("?")[1] ?? "");
    const q = params.get("q") ?? "";
    if (q === "alpha") {
      return { projects: [alpha], total: 1, totalAll: 50, page: 1, pageSize: 24 };
    }
    return { projects: [alpha, zeta], total: 50, totalAll: 50, page: 1, pageSize: 24 };
  });

  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  expect(screen.getByRole("tab", { name: /我的云端电路.*50/ })).toBeVisible();

  filter("alpha");
  await vi.waitFor(() => expect(read.mock.calls.some(([p]) => p.includes("q=alpha"))).toBe(true));
  expect(screen.getByRole("tab", { name: /我的云端电路.*50/ })).toBeVisible();
  expect(screen.queryByRole("navigation", { name: "电路分页" })).toBeNull();
});

it("keeps a stable error state when a server-paged group search fails instead of looping", async () => {
  const pubGroup = { ...group("pub-err", "公共错误组", true), approvedProjectCount: 100 };
  serve("notebook/groups", { groups: [pubGroup] });
  let badCalls = 0;
  responses.set("notebook/groups/pub-err/projects?status=approved", async (fullPath) => {
    const params = new URLSearchParams(fullPath.split("?")[1] ?? "");
    if (params.get("q") === "boom") {
      badCalls += 1;
      throw new Error("search failed");
    }
    return {
      projects: [{
        id: "p-1", name: "正常电路", updatedAt: "2026-01-01",
        authorId: "lin", authorName: "Lin", description: "", status: "approved",
      }],
      total: 100,
      totalCount: 100,
      page: 1,
      pageSize: 24,
    };
  });

  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  selectScope(/公共电路库/);
  await screen.findByRole("heading", { name: "正常电路" });

  filter("boom");
  expect(await screen.findByRole("alert")).toBeVisible();
  // Wait a tick to ensure no automatic retry loop occurs.
  await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
  expect(badCalls).toBe(1);
  expect(screen.getByRole("alert")).toBeVisible();
});

it("clears loading state when cancelling an in-flight personal search back to cached page 1", async () => {
  const inflight = Promise.withResolvers<unknown>();
  responses.set("projects", async (fullPath) => {
    const params = new URLSearchParams(fullPath.split("?")[1] ?? "");
    if (params.get("q") === "slow") return inflight.promise;
    return { projects: [alpha], total: 50, totalAll: 50, page: 1, pageSize: 24 };
  });

  mount();
  await screen.findByRole("heading", { name: "Alpha" });

  filter("slow");
  await vi.waitFor(() => expect(read.mock.calls.some(([p]) => p.includes("q=slow"))).toBe(true));

  // Clear search while the slow request is still in flight; cached page 1 must render without hanging.
  filter("");
  expect(await screen.findByRole("heading", { name: "Alpha" })).toBeVisible();
  expect(screen.getByRole("button", { name: "刷新" })).toBeEnabled();
});

it("commits server page reset when toggling grid -> list -> grid from page 2", async () => {
  responses.set("projects", async (fullPath) => {
    const params = new URLSearchParams(fullPath.split("?")[1] ?? "");
    const page = Number(params.get("page") ?? "1");
    return {
      projects: [project(`第${page}页电路`, "2026-01-01", `p-${page}`)],
      total: 50,
      totalAll: 50,
      page,
      pageSize: 24,
    };
  });

  mount();
  await screen.findByRole("heading", { name: "第1页电路" });
  fireEvent.click(within(screen.getByRole("navigation", { name: "电路分页" })).getByRole("button", { name: "下一页" }));
  expect(await screen.findByRole("heading", { name: "第2页电路" })).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "列表视图" }));
  expect(await screen.findByText("第1页电路")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "卡片视图" }));
  expect(await screen.findByRole("heading", { name: "第1页电路" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "第2页电路" })).toBeNull();
});

it("switches groups and public libraries, preserves deep links, and searches authors and descriptions", async () => {
  serve("notebook/groups", { groups: [group("a", "第一组"), group("b/c", "第二组"), group("p", "公共组", true)] });
  serve("notebook/groups/a/projects?status=approved", { projects: [] });
  const shared = { id: alpha.id, name: alpha.name, updatedAt: alpha.updatedAt, description: "CMOS 放大器", authorId: "lin", authorName: "Lin", status: "approved" };
  serve("notebook/groups/b%2Fc/projects?status=approved", { projects: [shared] });
  serve("notebook/groups/p/projects?status=approved", { projects: [{ ...shared, name: "公开电路" }] });
  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  selectScope(/群组电路库/);
  expect(await screen.findByRole("link", { name: "前往画布发布电路" })).toHaveAttribute("href", "/canvas/?group=a&view=projects");
  selectScope(/第二组/);
  await screen.findByRole("heading", { name: "Alpha", level: 3 });
  expect(screen.getByRole("heading", { name: "第二组", level: 2 })).toBeVisible();
  expect(screen.getByRole("link", { name: "在画布中管理工程库" })).toHaveAttribute("href", "/canvas/?group=b%2Fc&view=projects");
  expect(screen.getByRole("link", { name: "器件库" })).toHaveAttribute("href", "/canvas/?group=b%2Fc&view=components");
  expect(screen.getByRole("link", { name: "在画布中打开" })).toHaveAttribute("href", "/canvas/?group=b%2Fc&groupProject=a%2Fb");
  for (const term of ["lin", "cmos"]) {
    filter(term);
    expect(screen.getByRole("heading", { name: "Alpha" })).toBeVisible();
  }
  filter("");
  selectScope(/公共电路库/);
  await screen.findByRole("heading", { name: "公开电路" });
  fireEvent.click(screen.getByRole("button", { name: "列表视图" }));
  const table = screen.getByRole("table", { name: "电路列表" });
  const groups = within(table).getAllByRole("rowgroup");
  expect(groups).toHaveLength(2);
  const header = within(groups[0]).getByRole("row");
  expect(within(header).getAllByRole("columnheader").map(cell => cell.textContent))
    .toEqual(["名称", "作者", "更新时间", "操作"]);
  const row = within(groups[1]).getByRole("row");
  const title = within(row).getByRole("cell", { name: /公开电路/ });
  expect(within(title).getByText("公共")).toBeVisible();
  expect(within(title).getByText(shared.description)).toBeVisible();
  expect(within(row).getByRole("cell", { name: "Lin" })).toBeVisible();
});

it("keeps group libraries accessible after a personal request fails and retries the failure", async () => {
  responses.set("projects", async () => { throw new Error("unavailable"); });
  serve("notebook/groups", { groups: [group("a", "研究组")] });
  serve("notebook/groups/a/projects?status=approved", { projects: [{ ...alpha, authorId: "lin", authorName: "作者", description: "", status: "approved" }] });
  mount();
  await screen.findByRole("alert");
  selectScope(/群组电路库/);
  expect(await screen.findByRole("heading", { name: "Alpha" })).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  selectScope(/我的云端电路/);
  serve("projects", { projects: [zeta] });
  fireEvent.click(within(screen.getByRole("alert")).getByRole("button", { name: "重试" }));
  expect(await screen.findByRole("heading", { name: "Zeta" })).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("disables manual refresh until the response arrives and clears its success feedback", async () => {
  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  const refresh = screen.getByRole("button", { name: "刷新" });
  const pending = Promise.withResolvers<unknown>();
  responses.set("projects", () => pending.promise);
  vi.useFakeTimers();
  try {
    fireEvent.click(refresh);
    expect(screen.getByRole("button", { name: "刷新中…" })).toBeDisabled();
    await act(async () => pending.resolve({ projects: [project("新工程", "2026-01-03")] }));
    expect(screen.getByRole("heading", { name: "新工程" })).toBeVisible();
    expect(screen.getByText("已刷新")).toBeVisible();
    act(() => vi.runOnlyPendingTimers());
    expect(screen.getByRole("button", { name: "刷新" })).toBeEnabled();
    expect(screen.queryByText("已刷新")).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});

it.each([
  [["projects"], "刷新失败"],
  [["notebook/groups"], "部分失败"],
  [["projects", "notebook/groups"], "刷新失败"],
] as const)("reports refresh failures for %j and clears the feedback", async (paths, label) => {
  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  for (const path of paths) responses.set(path, async () => { throw new Error("unavailable"); });
  vi.useFakeTimers();
  try {
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "刷新" })); });
    expect(screen.getByRole("button", { name: label })).toBeEnabled();
    act(() => vi.runOnlyPendingTimers());
    expect(screen.getByRole("button", { name: "刷新" })).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

it.each([false, true])("offers appropriate actions for empty libraries (administrator %s)", async isAdmin => {
  serve("projects", { projects: [] });
  const openGroups = mount(isAdmin);
  const empty = await screen.findByText(/还没有个人云端电路/);
  expect(within(empty.closest<HTMLElement>(".empty-state")!).getByRole("link", { name: "打开电路画布" })).toHaveAttribute("href", "/canvas");
  selectScope(/群组电路库/);
  fireEvent.click(screen.getByRole("button", { name: "前往群组页面" }));
  selectScope(/公共电路库/);
  const publicState = screen.getByText(/暂未配置公共电路库/).closest<HTMLElement>(".empty-state")!;
  if (isAdmin) expect(publicState).toHaveTextContent(/(创建|新建|设置).*公共群组/);
  else expect(publicState).not.toHaveTextContent(/创建|新建/);
  fireEvent.click(within(publicState).getByRole("button", { name: "前往群组页面" }));
  expect(openGroups).toHaveBeenCalledTimes(2);
});

it("paginates the group selector strip when a scope has more than 20 groups", async () => {
  const manyGroups = Array.from({ length: 23 }, (_, i) => group(`g-${i + 1}`, `电路群组 ${String(i + 1).padStart(2, "0")}`));
  serve("notebook/groups", { groups: manyGroups });
  serve("notebook/groups/g-1/projects?status=approved", { projects: [] });
  serve("notebook/groups/g-21/projects?status=approved", {
    projects: [{ ...alpha, name: "第21组电路", authorId: "lin", authorName: "Lin", description: "", status: "approved" }],
  });

  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  selectScope(/群组电路库/);
  await screen.findByRole("heading", { name: "电路群组 01", level: 2 });

  const strip = screen.getByRole("tablist", { name: "选择群组" });
  expect(within(strip).getAllByRole("tab")).toHaveLength(20);
  expect(within(strip).queryByRole("tab", { name: /电路群组 21/ })).toBeNull();

  const groupPager = screen.getByRole("navigation", { name: "群组列表分页" });
  fireEvent.click(within(groupPager).getByRole("button", { name: "下一页" }));
  expect(within(strip).getAllByRole("tab")).toHaveLength(3);

  fireEvent.click(within(strip).getByRole("tab", { name: /电路群组 21/ }));
  expect(await screen.findByRole("heading", { name: "第21组电路" })).toBeVisible();
});

it("follows the selected group when a refresh moves it to another strip page", async () => {
  const initialGroups = Array.from({ length: 20 }, (_, i) => group(`g-${i + 1}`, `群组 ${String(i + 1).padStart(2, "0")}`));
  serve("notebook/groups", { groups: initialGroups });
  serve("notebook/groups/g-1/projects?status=approved", { projects: [] });
  serve("notebook/groups/g-20/projects?status=approved", { projects: [] });

  mount();
  await screen.findByRole("heading", { name: "Alpha" });
  selectScope(/群组电路库/);
  await screen.findByRole("heading", { name: "群组 01", level: 2 });

  const strip = screen.getByRole("tablist", { name: "选择群组" });
  fireEvent.click(within(strip).getByRole("tab", { name: /群组 20/ }));
  await screen.findByRole("heading", { name: "群组 20", level: 2 });

  // Refresh inserts a new group at the front, pushing g-20 from page 1 to page 2.
  serve("notebook/groups", { groups: [group("g-0", "新增群组 00"), ...initialGroups] });
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByRole("button", { name: "已刷新" });
  const refreshedStrip = await screen.findByRole("tablist", { name: "选择群组" });
  expect(within(refreshedStrip).getByRole("tab", { name: /群组 20/ })).toHaveAttribute("aria-selected", "true");
  expect(within(refreshedStrip).getAllByRole("tab")).toHaveLength(1);
});

it("keeps the selected group tab visible when switching between private and public scopes both on page 2", async () => {
  const privateGroups = Array.from({ length: 21 }, (_, i) => group(`g-${i + 1}`, `私密组 ${String(i + 1).padStart(2, "0")}`));
  const publicGroups = Array.from({ length: 21 }, (_, i) => group(`p-${i + 1}`, `公共组 ${String(i + 1).padStart(2, "0")}`, true));
  serve("notebook/groups", { groups: [...privateGroups, ...publicGroups] });
  for (const id of ["g-1", "g-21", "p-1", "p-21"]) {
    serve(`notebook/groups/${id}/projects?status=approved`, { projects: [] });
  }

  mount();
  await screen.findByRole("heading", { name: "Alpha" });

  // Select private group #21 on page 2.
  selectScope(/群组电路库/);
  await screen.findByRole("heading", { name: "私密组 01", level: 2 });
  fireEvent.click(within(screen.getByRole("navigation", { name: "群组列表分页" })).getByRole("button", { name: "下一页" }));
  fireEvent.click(within(screen.getByRole("tablist", { name: "选择群组" })).getByRole("tab", { name: /私密组 21/ }));
  await screen.findByRole("heading", { name: "私密组 21", level: 2 });

  // Select public group #21 on page 2.
  selectScope(/公共电路库/);
  await screen.findByRole("heading", { name: "公共组 01", level: 2 });
  fireEvent.click(within(screen.getByRole("navigation", { name: "群组列表分页" })).getByRole("button", { name: "下一页" }));
  fireEvent.click(within(screen.getByRole("tablist", { name: "选择群组" })).getByRole("tab", { name: /公共组 21/ }));
  await screen.findByRole("heading", { name: "公共组 21", level: 2 });

  // Switch directly back to private scope (selected group is also on page 2).
  selectScope(/群组电路库/);
  await screen.findByRole("heading", { name: "私密组 21", level: 2 });
  const backStrip = screen.getByRole("tablist", { name: "选择群组" });
  expect(within(backStrip).getByRole("tab", { name: /私密组 21/ })).toHaveAttribute("aria-selected", "true");
});

it("reuses cached previews across view switches and invalidates them on manual refresh", async () => {
  readBlob.mockResolvedValue(new Blob(["<svg/>"], { type: "image/svg+xml" }));
  const origCreate = URL.createObjectURL;
  const origRevoke = URL.revokeObjectURL;
  URL.createObjectURL = vi.fn(() => "blob:home-preview");
  URL.revokeObjectURL = vi.fn();
  serve("projects", { projects: [alpha] });
  const { unmount } = render(<HomeCircuitsView isSystemAdmin={false} onOpenGroups={vi.fn()} />);
  try {
    await screen.findByRole("heading", { name: "Alpha" });
    await vi.waitFor(() => expect(readBlob).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole("button", { name: "列表视图" }));
    fireEvent.click(screen.getByRole("button", { name: "卡片视图" }));
    await screen.findByRole("heading", { name: "Alpha" });
    expect(readBlob).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await vi.waitFor(() => expect(readBlob).toHaveBeenCalledTimes(2));
  } finally {
    unmount();
    URL.createObjectURL = origCreate;
    URL.revokeObjectURL = origRevoke;
  }
});
