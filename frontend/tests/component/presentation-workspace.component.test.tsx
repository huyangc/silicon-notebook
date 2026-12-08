import { useState, type ComponentProps } from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { clearToken, setToken } from "../../app/auth-session";
import Home from "../../app/page";
import type { PresentationCatalogResponse, PresentationDetail, PresentationSummary } from "../../features/presentations/presentation-api";
import { PresentationWorkspace } from "../../features/presentations/presentation-workspace";

const notebookId = "nb-1";
const basePath = `/notebooks/${notebookId}/presentations`;
const jobPath = `${basePath}/job-1`;
const catalog: PresentationCatalogResponse = {
  available: true, llm_ready: true, unavailable_reason: "", default_preset_id: "preset-1", max_slides: 10,
  presets: [], modes: [{ id: "mode-1", name: "教学讲解", description: "" }],
  visual_styles: [
    { id: "blueprint", name: "工程蓝图", group: "信息设计", description: "" },
    { id: "ink-wash", name: "水墨", group: "手工", description: "" },
  ],
};

function job(overrides: Partial<PresentationSummary> = {}): PresentationSummary {
  return {
    id: "job-1", notebook_id: notebookId, answer_id: "answer-1", title: "实验复盘", status: "planning", stage: "planning",
    completed_pages: 0, total_pages: 0, outline: null, slides: [], download_ready: false,
    style_config: {
      preset_id: "preset-1", visual_style: "blueprint", mode: "mode-1", page_range: "auto", canvas_format: "ppt169",
      generation_flow: "outline_first", with_notes: true, native_charts_and_tables: true, custom_instructions: "",
    },
    pptx_filename: "", error_code: "", user_message: "", created_at: "2026-12-07", updated_at: "2026-12-07", ...overrides,
  };
}

function mockRequests(records: PresentationSummary[], other: (path: string, init?: RequestInit) => Response | Promise<Response>) {
  setToken("presentation-test-token");
  const requests = vi.fn((url: string, init?: RequestInit) => {
    const path = new URL(url).pathname.replace(/^\/api(?=\/)/, "");
    if (path === "/presentations/catalog") return Promise.resolve(Response.json(catalog));
    if (path === basePath) return Promise.resolve(Response.json(records));
    return Promise.resolve(other(path, init));
  });
  vi.stubGlobal("fetch", requests);
  return requests;
}

function Workspace(props: Partial<ComponentProps<typeof PresentationWorkspace>>) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  return <PresentationWorkspace notebookId={notebookId} selectedPresentationId={selectedId} onSelectPresentation={setSelectedId}
    onOpenAsk={() => {}} onReconfigure={() => {}} {...props} />;
}

afterEach(() => {
  cleanup();
  clearToken();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});

test("列表显示文稿元信息，删除后可从空态返回问答", async () => {
  const user = userEvent.setup();
  const record = job({ total_pages: 5, status: "cancelled" });
  let finish!: (response: Response) => void;
  mockRequests([record], (path, init) => {
    expect(path).toBe(jobPath);
    if (init?.method === "DELETE") return new Promise((resolve) => { finish = resolve; });
    return Response.json(record);
  });
  const onOpenAsk = vi.fn();
  render(<Workspace onOpenAsk={onOpenAsk} />);
  const list = within(screen.getByRole("region", { name: "演示文稿列表" }));
  const card = await list.findByRole("button", { name: /实验复盘.*已取消.*工程蓝图 · 5 页 · 16:9/ });
  expect(card).toHaveAttribute("aria-pressed", "true");
  expect(list.getByText("共 1 份")).toBeVisible();
  const remove = list.getByRole("button", { name: "删除 实验复盘" });
  await user.click(remove);
  expect(remove).toBeDisabled();
  finish(new Response(null, { status: 204 }));
  const ask = await list.findByRole("button", { name: "问答页" });
  expect(ask).toHaveClass("link-button", "inline-action");
  expect(list.getByText("已删除")).toBeVisible();
  expect(card).not.toBeInTheDocument();
  await user.click(ask);
  expect(onOpenAsk).toHaveBeenCalledOnce();
});

test("在工作台选择待审大纲，编辑与增删后按连续页码提交", async () => {
  const user = userEvent.setup();
  const submit = vi.fn();
  const first = { page_number: 1, title: "开篇", role: "cover", key_points: [], image_refs: [], visual_notes: "", speaker_notes: "" } as const;
  const records = [
    job({ id: "job-2", title: "较新的记录", status: "failed" }),
    job({ status: "outline_ready", outline: { title: "实验复盘", subtitle: "", palette: {}, slides: [
      { ...first, key_points: [], image_refs: [] },
      { ...first, page_number: 2, title: "结果", role: "content", key_points: ["原要点"], image_refs: ["source-image"] },
    ] } }),
  ];
  mockRequests(records, (path, init) => {
    if (init?.method !== "POST") return Response.json(records.find((record) => path === `${basePath}/${record.id}`));
    expect(path).toBe(`${jobPath}/confirm-outline`);
    submit(init?.method, JSON.parse(String(init?.body)));
    return Response.json(job({ status: "generating", stage: "drawing" }), { status: 202 });
  });
  render(<Workspace />);
  await user.click(await screen.findByRole("button", { name: /实验复盘.*待审大纲/ }));
  fireEvent.change(screen.getByLabelText("主标题"), { target: { value: "可复现实验" } });
  await user.click(screen.getAllByRole("button", { name: "删除此页" })[0]);
  expect(screen.getByRole("button", { name: "删除此页" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/要点/), { target: { value: "记录对照组\n\n复核结果" } });
  await user.click(screen.getByRole("button", { name: "新增一页" }));
  fireEvent.change(screen.getAllByLabelText("页标题")[1], { target: { value: "总结" } });
  await user.click(screen.getByRole("button", { name: "确认大纲并开始绘制" }));
  expect(submit).toHaveBeenCalledExactlyOnceWith("POST", {
    title: "可复现实验", subtitle: "", slides: [
      expect.objectContaining({ page_number: 1, title: "结果", key_points: ["记录对照组", "复核结果"], image_refs: ["source-image"] }),
      expect.objectContaining({ page_number: 2, title: "总结", key_points: [] }),
    ],
  });
  expect(await screen.findByText("正在绘制幻灯片")).toBeVisible();
});

test("完成后鉴权预览、翻页、下载并清理 Blob URL", async () => {
  const user = userEvent.setup();
  const createUrl = vi.fn<() => string>().mockReturnValueOnce("blob:first").mockReturnValueOnce("blob:second").mockReturnValueOnce("blob:download");
  const revokeUrl = vi.fn();
  class TestURL extends URL {
    static createObjectURL = createUrl;
    static revokeObjectURL = revokeUrl;
  }
  vi.stubGlobal("URL", TestURL);
  const anchor = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
  const paths: string[] = [];
  const done = job({ status: "done", download_ready: true, pptx_filename: "实验复盘.pptx", slides: [
    { page_number: 1, title: "封面", role: "cover", has_preview: true, speaker_notes: "介绍实验背景。" },
    { page_number: 2, title: "结果", role: "content", has_preview: true, speaker_notes: "说明对照组差异。" },
  ] });
  mockRequests([done], (path, init) => {
    if (path === jobPath) return Response.json(done);
    paths.push(path);
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer presentation-test-token");
    return new Response(path.endsWith("/download") ? "pptx" : "<svg></svg>");
  });
  const view = render(<Workspace />);
  expect(await screen.findByRole("img", { name: "封面" })).toHaveAttribute("src", "blob:first");
  expect(screen.getByText("介绍实验背景。")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "下一页" }));
  expect(await screen.findByRole("img", { name: "结果" })).toHaveAttribute("src", "blob:second");
  expect(screen.getByText("说明对照组差异。")).toBeVisible();
  expect(revokeUrl).toHaveBeenCalledWith("blob:first");
  await user.click(screen.getByRole("button", { name: "下载 PPTX" }));
  expect(await screen.findByText("已开始下载")).toBeVisible();
  expect(anchor.mock.contexts[0]).toHaveProperty("download", "实验复盘.pptx");
  expect(paths).toEqual([`${jobPath}/slides/1/preview`, `${jobPath}/slides/2/preview`, `${jobPath}/download`]);
  expect(revokeUrl).toHaveBeenCalledWith("blob:download");
  view.unmount();
  expect(revokeUrl).toHaveBeenCalledWith("blob:second");
});

test("调整完成文稿的框架，按页序保留标识并提交增量调整", async () => {
  const user = userEvent.setup();
  const done = job({
    status: "done", stage: "done", total_pages: 2, completed_pages: 2, download_ready: true,
    outline: { title: "实验复盘", subtitle: "", palette: {}, slides: [
      { slide_id: "s-cover", page_number: 1, title: "封面", role: "cover", key_points: [], image_refs: [], visual_notes: "", speaker_notes: "" },
      { slide_id: "s-result", page_number: 2, title: "结果", role: "content", key_points: ["原要点"], image_refs: [], visual_notes: "", speaker_notes: "" },
    ] },
  });
  const submit = vi.fn();
  let finish!: (response: Response) => void;
  mockRequests([done], (path, init) => {
    if (path === jobPath) return Response.json(done);
    expect(path).toBe(`${jobPath}/framework`);
    submit(init?.method, JSON.parse(String(init?.body)));
    return new Promise((resolve) => { finish = resolve; });
  });
  render(<Workspace />);
  await user.click(await screen.findByRole("button", { name: "调整框架" }));
  const supplement = screen.getByRole("checkbox", { name: "为新增或修改的页面从笔记本检索补充信息" });
  expect(screen.getByText("仅调整页面顺序或备注，无需重绘，将快速重新导出")).toBeVisible();
  expect(supplement).toBeDisabled();
  expect(screen.getAllByRole("button", { name: "上移" })[0]).toBeDisabled();
  expect(screen.getAllByRole("button", { name: "下移" })[1]).toBeDisabled();
  await user.click(screen.getAllByRole("button", { name: "上移" })[1]);
  expect(screen.getAllByLabelText("页标题")[0]).toHaveValue("结果");
  await user.click(screen.getAllByRole("button", { name: "下移" })[0]);
  expect(screen.getAllByLabelText("页标题")[0]).toHaveValue("封面");
  await user.click(screen.getAllByRole("button", { name: "下移" })[0]);
  expect(screen.getByText("仅调整页面顺序或备注，无需重绘，将快速重新导出")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "新增页面" }));
  fireEvent.change(screen.getAllByLabelText("页标题")[2], { target: { value: "总结" } });
  expect(screen.getByText("将增量重绘 1 页，其余 2 页保持原样")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("视觉风格"), "ink-wash");
  expect(screen.getByText("更改视觉风格或画幅将重绘全部 3 页")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("视觉风格"), "blueprint");
  await user.selectOptions(screen.getByLabelText("画幅比例"), "ppt43");
  expect(screen.getByText("更改视觉风格或画幅将重绘全部 3 页")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("画幅比例"), "ppt169");
  await user.click(supplement);
  await user.click(screen.getByRole("button", { name: "应用框架调整" }));
  expect(screen.getByRole("button", { name: "正在提交…" })).toBeDisabled();
  expect(submit).toHaveBeenCalledExactlyOnceWith("POST", {
    title: "实验复盘", subtitle: "", visual_style: "blueprint", mode: "mode-1", canvas_format: "ppt169",
    supplement_from_notebook: true, slides: [
      expect.objectContaining({ slide_id: "s-result", page_number: 1, title: "结果", key_points: ["原要点"] }),
      expect.objectContaining({ slide_id: "s-cover", page_number: 2, title: "封面" }),
      expect.objectContaining({ slide_id: "", page_number: 3, title: "总结" }),
    ],
  });
  finish(Response.json({ ...done, status: "generating", stage: "updating_framework", total_pages: 3 }, { status: 202 }));
  expect(await screen.findByText("正在调整框架")).toBeVisible();
  expect(screen.getByRole("button", { name: "取消框架调整" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "下载 PPTX" })).toBeEnabled();
});

test.each([false, true])("提交当前页修改并显示后台失败原因（补充信息 %s）", async (supplement) => {
  const user = userEvent.setup();
  const done = job({ status: "done", stage: "done", download_ready: true, total_pages: 2, slides: [
    { page_number: 1, title: "封面", role: "cover", has_preview: false, speaker_notes: "" },
    { page_number: 2, title: "结果", role: "content", has_preview: false, speaker_notes: "" },
  ] });
  const notice = "第 2 页的修改未通过质量检查，请精简文字或减少页面元素后重试。";
  let detail = done;
  let finish!: (response: Response) => void;
  const submit = vi.fn();
  mockRequests([done], (path, init) => {
    if (path === jobPath) return Response.json(detail);
    expect(path).toBe(`${jobPath}/slides/2/revise`);
    expect(init?.method).toBe("POST");
    submit(JSON.parse(String(init?.body)));
    return new Promise((resolve) => { finish = resolve; });
  });
  render(<Workspace />);
  await user.click(await screen.findByRole("button", { name: "第 2 页 · 结果" }));
  const panel = screen.getByRole("form", { name: "调整第 2 页" });
  const field = within(panel).getByPlaceholderText("输入对第 2 页的调整要求（如精简文字、改为左右对比、突出关键指标）");
  fireEvent.change(field, { target: { value: "幅".repeat(1001) } });
  expect(field).toHaveAttribute("aria-invalid", "true");
  expect(within(panel).getByRole("button", { name: "修改这一页" })).toBeDisabled();
  expect(within(panel).getByText("请将调整要求缩短至 1000 字以内。")).toBeVisible();
  fireEvent.change(field, { target: { value: "" } });
  await user.type(field, "突出对照组");
  if (supplement) await user.click(within(panel).getByRole("checkbox", { name: "从笔记本检索补充信息" }));
  await user.click(within(panel).getByRole("button", { name: "修改这一页" }));
  expect(within(panel).getByRole("button", { name: "正在提交…" })).toBeDisabled();
  expect(submit).toHaveBeenCalledExactlyOnceWith({ instruction: "突出对照组", supplement_from_notebook: supplement });
  detail = { ...done, revision_notice: notice, updated_at: "2026-12-07T13:00:00" };
  await act(async () => finish(Response.json({ ...done, status: "generating", stage: "revising", completed_pages: 1 }, { status: 202 })));
  expect(screen.getByText("正在调整幻灯片")).toBeVisible();
  expect(await screen.findByText(notice, undefined, { timeout: 3500 })).toBeVisible();
  expect(screen.getByRole("form", { name: "调整第 2 页" })).toBeVisible();
  expect(screen.getByRole("button", { name: "下载 PPTX" })).toBeEnabled();
  await user.click(screen.getByRole("button", { name: "关闭" }));
  expect(screen.queryByText(notice)).not.toBeInTheDocument();
});

test("撤销后按新版本重新加载当前页，并在操作处显示恢复结果", async () => {
  const user = userEvent.setup();
  const createUrl = vi.fn<() => string>().mockReturnValueOnce("blob:changed").mockReturnValueOnce("blob:restored");
  const revokeUrl = vi.fn();
  class TestURL extends URL {
    static createObjectURL = createUrl;
    static revokeObjectURL = revokeUrl;
  }
  vi.stubGlobal("URL", TestURL);
  const slide = { page_number: 1, title: "封面", role: "cover", has_preview: true, speaker_notes: "", revision: 1, can_revert: true };
  const done: PresentationDetail = job({ status: "done", stage: "done", total_pages: 1, slides: [slide] });
  const loadPreview = vi.fn();
  let finish!: (response: Response) => void;
  mockRequests([done], (path, init) => {
    if (path === jobPath) return Response.json(done);
    if (path === `${jobPath}/slides/1/preview`) {
      loadPreview();
      return new Response("<svg></svg>");
    }
    expect(path).toBe(`${jobPath}/slides/1/revert`);
    expect(init?.method).toBe("POST");
    return new Promise((resolve) => { finish = resolve; });
  });
  render(<Workspace />);
  expect(await screen.findByRole("img", { name: "封面" })).toHaveAttribute("src", "blob:changed");
  const panel = within(screen.getByRole("form", { name: "调整第 1 页" }));
  await user.click(panel.getByRole("button", { name: "撤销上次修改" }));
  expect(panel.getByRole("button", { name: "正在恢复…" })).toBeDisabled();
  vi.useFakeTimers();
  await act(async () => finish(Response.json({ ...done, slides: [{ ...slide, revision: 2, can_revert: false }] })));
  expect(screen.getByRole("img", { name: "封面" })).toHaveAttribute("src", "blob:restored");
  expect(loadPreview).toHaveBeenCalledTimes(2);
  expect(revokeUrl).toHaveBeenCalledWith("blob:changed");
  expect(panel.queryByRole("button", { name: "撤销上次修改" })).not.toBeInTheDocument();
  expect(panel.getByText("已恢复上一版")).toBeVisible();
  act(() => vi.advanceTimersByTime(2500));
  expect(panel.queryByText("已恢复上一版")).not.toBeInTheDocument();
});

test("原始素材显示问题、回答和引文，并定位来源", async () => {
  const user = userEvent.setup();
  const originalAnswer = "保留原回答。\n<img src='external-image' onerror='alert(1)'>";
  const done: PresentationDetail = {
    ...job({ status: "done" }),
    source_materials: {
      kind: "answer", question: "实验如何复现？", answer: originalAnswer, image_count: 0,
      citations: [{ label: "实验说明", source_id: "source-1", element_id: "element-1",
        source_file_name: "实验手册.pdf", location_label: "第 2 页", quoted_span: "保留对照组。" }],
    },
  };
  mockRequests([done], () => Response.json(done));
  const onOpenSource = vi.fn();
  render(<Workspace onOpenSource={onOpenSource} />);
  expect(await screen.findByText("本页暂无演讲备注。")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "原始素材" }));
  expect(screen.getByRole("heading", { name: "原始问题" })).toBeVisible();
  expect(screen.getByText("实验如何复现？")).toBeVisible();
  expect(screen.getByText(originalAnswer, { normalizer: (value) => value })).toBeVisible();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(screen.getByText("第 2 页")).toBeVisible();
  expect(screen.getByText("保留对照组。")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "实验手册.pdf" }));
  expect(onOpenSource).toHaveBeenCalledExactlyOnceWith("source-1", "element-1");
  await user.click(screen.getByRole("button", { name: "演讲备注" }));
  expect(screen.queryByText("实验如何复现？")).not.toBeInTheDocument();
});

test("早期演示文稿显示原始素材空态", async () => {
  const done: PresentationDetail = { ...job({ status: "done" }), source_materials: null };
  mockRequests([done], () => Response.json(done));
  render(<Workspace />);
  await userEvent.setup().click(await screen.findByRole("button", { name: "原始素材" }));
  expect(screen.getByText("这份较早生成的演示文稿未保存原始素材快照。")).toBeVisible();
});

test("预览图与放映按钮都打开同一页，可用快捷键翻页和退出并切换备注", async () => {
  const user = userEvent.setup();
  let previewCount = 0;
  class TestURL extends URL {
    static createObjectURL = () => `blob:preview-${++previewCount}`;
    static revokeObjectURL = vi.fn();
  }
  vi.stubGlobal("URL", TestURL);
  const done = job({ status: "done", download_ready: true, slides: [
    { page_number: 1, title: "封面", role: "cover", has_preview: true, speaker_notes: "介绍实验背景。" },
    { page_number: 2, title: "结果", role: "content", has_preview: true, speaker_notes: "说明对照组差异。" },
  ] });
  const read = vi.fn((path: string) => path === jobPath ? Response.json(done) : new Response("<svg></svg>"));
  mockRequests([done], read);
  render(<Workspace />);
  await user.click(await screen.findByRole("img", { name: "封面" }));
  const stage = within(screen.getByRole("dialog", { name: "全屏放映" }));
  expect(stage.getByRole("img", { name: "封面" })).toHaveAttribute("src", "blob:preview-1");
  expect(read.mock.calls.filter(([path]) => path.endsWith("/slides/1/preview"))).toHaveLength(1);
  expect(stage.getByRole("button", { name: "上一页" })).toBeDisabled();
  expect(stage.getByRole("button", { name: "下载 PPTX" })).toBeEnabled();
  expect(stage.queryByText("介绍实验背景。")).not.toBeInTheDocument();
  await user.click(stage.getByRole("button", { name: "备注" }));
  expect(stage.getByText("介绍实验背景。")).toBeVisible();
  await user.keyboard("{ArrowRight}");
  expect(await stage.findByRole("img", { name: "结果" })).toBeVisible();
  expect(stage.getByText("2 / 2")).toBeVisible();
  expect(stage.getByText("说明对照组差异。")).toBeVisible();
  await user.keyboard("{ArrowLeft}");
  expect(await stage.findByRole("img", { name: "封面" })).toBeVisible();
  await user.keyboard("[Space]");
  expect(await stage.findByRole("img", { name: "结果" })).toBeVisible();
  await user.click(stage.getByRole("button", { name: "上一页" }));
  expect(await stage.findByRole("img", { name: "封面" })).toBeVisible();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog", { name: "全屏放映" })).not.toBeInTheDocument();
  await user.keyboard("{ArrowRight}");
  expect(screen.getByRole("img", { name: "封面" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "全屏放映" }));
  const reopened = screen.getByRole("dialog", { name: "全屏放映" });
  expect(within(reopened).getByRole("img", { name: "封面" })).toBeVisible();
});

test("浏览器原生全屏切换保留放映，浏览器处理 Esc 时关闭放映", async () => {
  const user = userEvent.setup();
  const done = job({ status: "done", slides: [
    { page_number: 1, title: "封面", role: "cover", has_preview: true, speaker_notes: "" },
  ] });
  class TestURL extends URL {
    static createObjectURL = () => "blob:preview";
    static revokeObjectURL = vi.fn();
  }
  vi.stubGlobal("URL", TestURL);
  mockRequests([done], (path) => path === jobPath ? Response.json(done) : new Response("<svg></svg>"));
  render(<Workspace />);
  await user.click(await screen.findByRole("button", { name: "全屏放映" }));
  const stage = screen.getByRole("dialog", { name: "全屏放映" });
  const controls = within(stage);
  const toggle = controls.getByRole("button", { name: "浏览器全屏" });
  let fullscreenElement: HTMLElement | null = null;
  function changeFullscreen(element: HTMLElement | null) {
    fullscreenElement = element;
    document.dispatchEvent(new Event("fullscreenchange"));
  }
  Object.defineProperty(HTMLElement.prototype, "requestFullscreen", {
    configurable: true, value: async function (this: HTMLElement) { changeFullscreen(this); },
  });
  Object.defineProperties(document, {
    fullscreenElement: { configurable: true, get: () => fullscreenElement },
    exitFullscreen: { configurable: true, value: async () => changeFullscreen(null) },
  });
  try {
    await user.click(toggle);
    expect(fullscreenElement).toContainElement(toggle);
    expect(fullscreenElement).not.toBeInstanceOf(HTMLDialogElement);
    await user.click(controls.getByRole("button", { name: "退出浏览器全屏" }));
    expect(fullscreenElement).toBeNull();
    expect(stage).toBeVisible();
    await user.click(toggle);
    act(() => changeFullscreen(null));
    expect(stage).not.toBeInTheDocument();
  } finally {
    Reflect.deleteProperty(HTMLElement.prototype, "requestFullscreen");
    Reflect.deleteProperty(document, "fullscreenElement");
    Reflect.deleteProperty(document, "exitFullscreen");
  }
});

test("计划和绘制的进度卡显示实时动态与运行时长", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-07T10:22:15Z"));
  const planning = job({ created_at: "2026-12-07T10:21:10Z" });
  const timestamp = "2026-12-07T10:22:13Z";
  const reading = { timestamp, stage: "", message: "正在阅读 ppt-master 规范与视觉风格文档" };
  const drawing = { timestamp, stage: "drawing", message: "正在绘制第 1 页（01_cover.svg）" };
  const detail = vi.fn()
    .mockReturnValueOnce(Response.json(planning))
    .mockReturnValueOnce(Response.json({ ...planning, activity_log: [reading] }))
    .mockReturnValueOnce(Response.json({ ...planning, status: "generating", stage: "drawing", total_pages: 3,
      activity_log: [reading, drawing] }));
  mockRequests([planning], (path) => {
    expect(path).toBe(jobPath);
    return detail();
  });
  render(<Workspace />);
  await act(async () => {});
  const progress = within(screen.getByLabelText("生成进度"));
  expect(progress.getByText("正在启动演示文稿引擎…")).toBeVisible();
  expect(progress.getByText("已运行 1 分 5 秒")).toBeVisible();
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  const list = within(progress.getByRole("log", { name: "执行记录" }));
  expect(progress.getByRole("heading", { name: "实时执行动态" })).toBeVisible();
  expect(list.getByText(reading.message)).toBeVisible();
  expect(list.getByText(/^\d{2}:\d{2}:\d{2}$/)).toHaveAttribute("datetime", timestamp);
  expect(progress.getByText("已运行 1 分 7 秒")).toBeVisible();
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  expect(list.getByText(drawing.message)).toBeVisible();
  expect(progress.getByText("0 / 3 页")).toBeVisible();
});

test("绘制期间逐页显示预览，保留实时动态和选页", async () => {
  vi.useFakeTimers();
  class TestURL extends URL {
    static createObjectURL = vi.fn(() => "blob:live-slide");
    static revokeObjectURL = vi.fn();
  }
  vi.stubGlobal("URL", TestURL);
  const first = { page_number: 1, title: "开篇", role: "cover", has_preview: false, speaker_notes: "第一页备注", revision: 0 };
  const second = { ...first, page_number: 2, title: "结果", role: "content", speaker_notes: "" };
  const generating = job({ status: "generating", stage: "drawing", total_pages: 2, slides: [first, second] });
  const activity = { timestamp: "2026-12-07T10:22:13Z", stage: "drawing", message: "已完成第 1 页绘制" };
  let detail: PresentationDetail = generating;
  const requests = mockRequests([generating], (path) => path === jobPath
    ? Response.json(detail) : new Response("<svg></svg>", { headers: { "Content-Type": "image/svg+xml" } }));
  render(<Workspace />);
  await act(async () => {});
  expect(screen.queryByRole("navigation", { name: "幻灯片页码" })).toBeNull();

  detail = { ...generating, completed_pages: 1, activity_log: [activity], slides: [{ ...first, has_preview: true }, second] };
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  const progress = within(screen.getByLabelText("生成进度"));
  expect(progress.getByRole("progressbar")).toHaveAttribute("value", "1");
  expect(progress.getByRole("heading", { name: "实时执行动态" })).toBeVisible();
  expect(progress.getByText(activity.message)).toBeVisible();
  expect(progress.getByRole("button", { name: "取消生成" })).toBeEnabled();
  expect(screen.getByRole("img", { name: "开篇" })).toBeVisible();
  expect(screen.getByText("第一页备注")).toBeVisible();
  const pages = within(screen.getByRole("navigation", { name: "幻灯片页码" }));
  expect(pages.getByRole("button", { name: "第 1 页 · 开篇" })).toBeEnabled();
  const pending = pages.getByRole("button", { name: "第 2 页绘制中" });
  expect(pending).toBeDisabled();
  expect(pending).toHaveAttribute("title", "绘制中");
  expect(screen.queryByRole("button", { name: /下载 PPTX|调整第 1 页|调整框架/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "放大查看幻灯片" }));
  const lightbox = within(screen.getByRole("dialog", { name: "全屏放映" }));
  expect(lightbox.getByRole("img", { name: "开篇" })).toBeVisible();
  expect(lightbox.getByRole("button", { name: "下一页" })).toBeDisabled();
  fireEvent.click(lightbox.getByRole("button", { name: "退出（Esc）" }));

  detail = { ...detail, completed_pages: 2, slides: [detail.slides[0], { ...second, has_preview: true }] };
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  fireEvent.click(pages.getByRole("button", { name: "第 2 页 · 结果" }));
  await act(async () => {});
  expect(screen.getByRole("img", { name: "结果" })).toBeVisible();
  detail = { ...detail, stage: "repairing", slides: [detail.slides[0], { ...detail.slides[1], revision: 1 }] };
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  expect(pages.getByRole("button", { name: "第 2 页 · 结果" })).toHaveAttribute("aria-current", "page");
  expect(requests.mock.calls.filter(([url]) => new URL(url).pathname.endsWith("/slides/2/preview"))).toHaveLength(2);
});

test("绘制进度每两秒刷新，取消后停止轮询", async () => {
  vi.useFakeTimers();
  const generating = job({ status: "generating", stage: "drawing", total_pages: 3 });
  const detail = vi.fn()
    .mockReturnValueOnce(Response.json(generating))
    .mockReturnValueOnce(Response.json({ ...generating, completed_pages: 1 }))
    .mockReturnValueOnce(Response.json({ ...generating, status: "cancelled", user_message: "这次生成已取消。" }));
  mockRequests([generating], (path, init) => {
    if (path === `${jobPath}/cancel` && init?.method === "POST") return Response.json({ ...generating, completed_pages: 1 });
    expect(path).toBe(jobPath);
    return detail();
  });
  render(<Workspace />);
  await act(async () => {});
  expect(detail).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "0");
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  expect(detail).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "1");
  fireEvent.click(screen.getByRole("button", { name: "取消生成" }));
  await act(async () => {});
  expect(screen.getByRole("button", { name: "取消请求已提交" })).toBeDisabled();
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  expect(screen.getByText("这次生成已取消。")).toBeVisible();
  await act(() => vi.advanceTimersByTimeAsync(4_000));
  expect(detail).toHaveBeenCalledTimes(3);
});

test("切换定位目标或离开工作台会停止旧任务的轮询", async () => {
  vi.useFakeTimers();
  const running = job();
  const failed = job({ id: "job-2", status: "failed" });
  const reads = vi.fn((path: string) => Response.json(path === jobPath ? running : failed));
  mockRequests([running, failed], reads);
  const view = render(<Workspace selectedPresentationId={running.id} />);
  await act(async () => {});
  expect(screen.getByText("正在规划大纲")).toBeVisible();
  view.rerender(<Workspace selectedPresentationId={failed.id} />);
  await act(async () => {});
  await act(() => vi.advanceTimersByTimeAsync(4_000));
  expect(reads.mock.calls.map(([path]) => path)).toEqual([jobPath, `${basePath}/job-2`]);
  view.rerender(<Workspace selectedPresentationId={running.id} />);
  await act(async () => {});
  view.unmount();
  await act(() => vi.advanceTimersByTimeAsync(4_000));
  expect(reads).toHaveBeenCalledTimes(3);
});

test("重新生成提交重试并更新原演示文稿卡片", async () => {
  const user = userEvent.setup();
  const failed = job({ status: "failed", error_code: "svg_draw_failed", user_message: "第 1 页生成失败。" });
  const other = job({ id: "job-2", title: "另一份文稿", status: "cancelled" });
  let finish!: (response: Response) => void;
  const requests = mockRequests([failed, other], (path, init) => {
    if (path === `${jobPath}/retry` && init?.method === "POST") {
      return new Promise((resolve) => { finish = resolve; });
    }
    expect(path).toBe(jobPath);
    return Response.json(failed);
  });
  render(<Workspace />);
  const list = within(screen.getByRole("region", { name: "演示文稿列表" }));
  const detail = within(screen.getByRole("region", { name: "演示文稿详情" }));
  const card = await list.findByRole("button", { name: /实验复盘.*生成失败/ });
  await user.click(await detail.findByRole("button", { name: "重新生成" }));
  expect(detail.getByRole("button", { name: "重新提交中…" })).toBeDisabled();
  expect(detail.getByRole("button", { name: "重新配置并新建" })).toBeDisabled();
  const posts = requests.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(posts.map(([url]) => new URL(url).pathname)).toEqual([`/api${jobPath}/retry`]);

  await act(async () => finish(Response.json(job({ status: "generating", stage: "drawing", total_pages: 1 }))));
  expect(detail.getByText("正在绘制幻灯片")).toBeVisible();
  expect(detail.getByText("已提交重新生成")).toBeVisible();
  expect(list.getByRole("button", { name: /实验复盘.*绘制中/ })).toBe(card);
  expect(card).toHaveAttribute("aria-pressed", "true");
  expect(list.getByRole("button", { name: /另一份文稿.*已取消/ })).toBeVisible();
  expect(list.getAllByRole("button", { name: /^实验复盘/ })).toHaveLength(1);
  expect(list.getByText("共 2 份")).toBeVisible();
});

test("失败原因与重新配置入口针对受控选中的回答", async () => {
  const failed = job({ id: "job-2", title: "版面实验", status: "failed", answer_id: "failed-answer", user_message: "第 2 页未通过质量检查，请精简对应页文字。" });
  mockRequests([job(), failed], (path) => {
    expect(path).toBe(`${basePath}/job-2`);
    return Response.json(failed);
  });
  const onReconfigure = vi.fn();
  render(<Workspace selectedPresentationId={failed.id} onReconfigure={onReconfigure} />);
  const detail = within(screen.getByRole("region", { name: "演示文稿详情" }));
  expect(await detail.findByText(failed.user_message)).toBeVisible();
  await userEvent.setup().click(detail.getByRole("button", { name: "重新配置并新建" }));
  expect(onReconfigure).toHaveBeenCalledExactlyOnceWith(failed.answer_id);
  expect(detail.getByRole("button", { name: "删除" })).toBeVisible();
});

test.each(["collection", "same", "other"])("真实笔记本工作区从 %s 的铃铛进入目标演示文稿", async (from) => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  const target = job({ id: "notice-job", title: "通知指向的文稿", status: "cancelled" });
  const newest = job({ status: "cancelled", title: "列表首条" });
  const notebooks = [notebookId, "nb-2"].map((id) => ({
    id, name: `实验笔记本 ${id}`, purpose: "", primary_domain: "", status: "ready",
    counts: {}, created_label: "", access: "owner", can_manage_content: true, can_manage_notebook: true,
  }));
  const item = { type: "presentation", notebook_id: notebookId, notebook_name: notebooks[0].name, presentation_id: target.id, title: target.title, state: "outline_ready" };
  const requests = vi.fn(async (url: string) => {
    const path = new URL(url, window.location.origin).pathname;
    if (path === "/api/ready") return Response.json({ ready: true });
    if (path === "/api/auth/capabilities") return Response.json({ local_login: true });
    if (path === "/api/me") return Response.json({ id: "user-1", username: "alice", role: "user", ui_mode: "auto" });
    if (path === "/api/health") return Response.json({ status: "ok", llm_configured: false });
    if (path === "/api/notebooks") return Response.json(notebooks);
    if (path === "/api/me/pending-actions") return Response.json({ count: 1, items: [item] });
    if (path === "/api/me/pending-actions/stream") return new Promise<Response>(() => {});
    if (path === "/api/me/notebook-deletions") return Response.json({ items: [] });
    if (path === "/api/presentations/catalog") return Response.json(catalog);
    if (path === `/api${basePath}`) return Response.json([newest, target]);
    if (path === `/api${basePath}/${target.id}`) return Response.json(target);
    for (const notebook of notebooks) {
      const prefix = `/api/notebooks/${notebook.id}`;
      if (path === prefix) return Response.json(notebook);
      if (path === `${prefix}/conversations`) return Response.json([]);
      if (path === `${prefix}/sources`) return Response.json({ items: [], total_count: 0, visible_document_count: 0 });
    }
    return Response.json({ detail: "fixture not provided" }, { status: 503 });
  });
  vi.stubGlobal("fetch", requests);
  setToken("presentation-test-token");
  if (from !== "collection") window.history.replaceState(null, "", `/#notebook=${from === "same" ? notebookId : "nb-2"}`);
  render(<Home />);
  if (from !== "collection") await screen.findByRole("button", { name: "返回主页" });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "待确认中心" }));
  await user.click(await screen.findByRole("button", { name: /通知指向的文稿/ }));
  const detail = within(await screen.findByRole("region", { name: "演示文稿详情" }));
  expect(await detail.findByRole("heading", { name: target.title })).toBeVisible();
  const tab = screen.getByRole("button", { name: "演示文稿" });
  expect(tab).toHaveClass("active");
  expect(tab.childNodes).toHaveLength(1);
  expect(tab.firstChild?.nodeType).toBe(Node.TEXT_NODE);
  expect(screen.queryByRole("heading", { name: "Source Stack" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /通知指向的文稿.*已取消/ })).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByRole("dialog", { name: "制作演示文稿" })).toBeNull();
  expect(window.location.hash).toBe(`#notebook=${notebookId}`);
  const opened = requests.mock.calls.filter(([url]) => new URL(url).pathname === `/api/notebooks/${notebookId}`);
  expect(opened).toHaveLength(1);
  const collapsedPreference = window.localStorage.getItem("sn.sourcesCollapsed");
  await user.click(screen.getByRole("button", { name: "问答" }));
  expect(screen.getByRole("heading", { name: "Source Stack" })).toBeVisible();
  expect(window.localStorage.getItem("sn.sourcesCollapsed")).toBe(collapsedPreference);
  await user.click(tab);
  expect(screen.queryByRole("heading", { name: "Source Stack" })).not.toBeInTheDocument();
  const reopenedDetail = within(await screen.findByRole("region", { name: "演示文稿详情" }));
  expect(await reopenedDetail.findByRole("heading", { name: target.title })).toBeVisible();
});
