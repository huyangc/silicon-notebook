import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { AnswerView } from "../../app/answer-panel";
import { clearToken, setToken } from "../../app/auth-session";
import { PendingBell, type PendingItem } from "../../app/pending-center";
import type { AskResponse } from "../../app/workspace-model";
import type { PresentationCatalogResponse, PresentationSummary } from "../../features/presentations/presentation-api";
import { PresentationModal } from "../../features/presentations/presentation-modal";
import { VisualStylePreview } from "../../features/presentations/style-preview";

const question = "如何验证实验结果？";
const answer: AskResponse = {
  answer_id: "answer-1", conversation_id: "conversation-1", conclusion: "实验结果", answer: "实验结果",
  grounded: true, anchors: [], related_knowledge: [], citations: [], llm_mode: "deterministic",
};
const style = {
  preset_id: "preset-1", visual_style: "blueprint", mode: "mode-1", page_range: "auto", canvas_format: "ppt169",
  generation_flow: "outline_first", with_notes: true, native_charts_and_tables: true, custom_instructions: "",
} as const;
const visualStyleIds = [
  "blueprint", "swiss-minimal", "data-journalism", "editorial", "dark-tech", "soft-rounded",
  "glassmorphism", "photo-editorial", "brutalist", "memphis", "zine", "vintage-poster",
  "paper-cut", "sketch-notes", "ink-notes", "chalkboard", "ink-wash", "pixel-art",
];
const catalog: PresentationCatalogResponse = {
  available: true, unavailable_reason: "", llm_ready: true, default_preset_id: "preset-1", max_slides: 3,
  supports_notebook_retrieval: true, default_retrieval_level: "standard",
  retrieval_levels: [
    { id: "light", name: "轻量补充", description: "仅补关键缺口，速度更快", max_searches: 4, max_images: 6 },
    { id: "standard", name: "标准均衡", description: "兼顾内容完整度与耗时", max_searches: 10, max_images: 12 },
    { id: "deep", name: "深度核查", description: "充分查证细节与原图，耗时较长", max_searches: 18, max_images: 18 },
  ],
  presets: visualStyleIds.slice(0, 6).map((id, index) => ({
    id: `preset-${index + 1}`, name: `场景 ${index + 1}`, description: "适用场景", visual_style: id,
    mode: style.mode, recommended_page_range: "standard",
  })),
  visual_styles: visualStyleIds.map((id, index) => ({
    id, name: `风格 ${index + 1}`, group: index % 2 ? "现代" : "信息设计", description: `风格说明 ${index + 1}`,
  })),
  modes: Array.from({ length: 5 }, (_, index) => ({ id: `mode-${index + 1}`, name: `论证 ${index + 1}`, description: "论证说明" })),
};
const notebookId = "nb-1";
const basePath = `/notebooks/${notebookId}/presentations`;
const modalProps = { open: true, notebookId, answerId: answer.answer_id, answerQuestion: question, onClose: vi.fn(), onCreated: vi.fn(), onOpenWorkspace: vi.fn() };

function job(overrides: Partial<PresentationSummary> = {}): PresentationSummary {
  return {
    id: "job-1", notebook_id: notebookId, answer_id: answer.answer_id, title: "实验复盘", status: "planning", stage: "planning",
    completed_pages: 0, total_pages: 0, style_config: style, outline: null, slides: [], download_ready: false,
    pptx_filename: "", error_code: "", user_message: "", created_at: "2026-12-07", updated_at: "2026-12-07", ...overrides,
  };
}

function mockRequests(history: PresentationSummary[], other: (path: string, init?: RequestInit) => Response | Promise<Response>, options = catalog) {
  setToken("presentation-test-token");
  const mock = vi.fn((url: string, init?: RequestInit) => {
    const { pathname, search } = new URL(url);
    const path = pathname.replace(/^\/api(?=\/)/, "");
    if (path === "/presentations/catalog") return Promise.resolve(Response.json(options));
    if (path + search === `${basePath}?answer_id=${answer.answer_id}`) return Promise.resolve(Response.json(history));
    return Promise.resolve(other(path, init));
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

afterEach(() => {
  clearToken();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

test("问答操作传递回答标识和原问题，并隐藏没有承接方或标识的入口", async () => {
  const props = { answer, question, notebookId, notebookNames: {}, feedbackSent: "", buildingScaleIndex: false, memorySaved: false };
  const onCreatePresentation = vi.fn();
  const view = render(<AnswerView {...props} onCreatePresentation={onCreatePresentation} />);
  await userEvent.setup().click(screen.getByRole("button", { name: "生成演示文稿" }));
  expect(onCreatePresentation).toHaveBeenCalledExactlyOnceWith(answer.answer_id, question);
  view.rerender(<AnswerView {...props} />);
  expect(screen.queryByRole("button", { name: "生成演示文稿" })).toBeNull();
  view.rerender(<AnswerView {...props} answer={{ ...answer, answer_id: "" }} onCreatePresentation={onCreatePresentation} />);
  expect(screen.queryByRole("button", { name: "生成演示文稿" })).toBeNull();
});

test.each(["direct", "outline_first"] as const)("加载目录并提交 %s 配置", async (flow) => {
  const user = userEvent.setup();
  const create = vi.fn();
  let finish!: (response: Response) => void;
  mockRequests([], (path, init) => {
    expect(path).toBe(`${basePath}/from-answer`);
    create(init?.method, JSON.parse(String(init?.body)));
    return new Promise((resolve) => { finish = resolve; });
  });
  render(<PresentationModal {...modalProps} />);
  const dialog = screen.getByRole("dialog", { name: "制作演示文稿" });
  const presets = await within(dialog).findByRole("group", { name: "场景预设" });
  expect(within(presets).getAllByRole("radio", { name: /^场景/ })).toHaveLength(6);
  await user.click(within(presets).getByRole("radio", { name: /^场景 2/ }));
  await user.click(screen.getByText("自定义风格与选项"));
  const visual = screen.getByLabelText("视觉风格");
  const mode = screen.getByLabelText("论证方式");
  expect(within(visual).getAllByRole("option")).toHaveLength(19);
  expect(within(visual).getAllByRole("group")).toHaveLength(2);
  expect(within(mode).getAllByRole("option")).toHaveLength(6);
  await user.selectOptions(visual, "pixel-art");
  await user.selectOptions(mode, "mode-5");
  await user.selectOptions(screen.getByLabelText("画幅比例"), "ppt43");
  const instructions = screen.getByLabelText(/补充要求/);
  const allowedInstructions = "🧪".repeat(1_000);
  fireEvent.change(instructions, { target: { value: `${allowedInstructions}。` } });
  expect(screen.getByRole("button", { name: "生成演示文稿" })).toBeDisabled();
  expect(instructions).toHaveValue(`${allowedInstructions}。`);
  fireEvent.change(instructions, { target: { value: allowedInstructions } });
  const direct = screen.getByRole("radio", { name: "一键直出" });
  expect(direct).toHaveAccessibleDescription("跳过大纲确认，直接生成演示文稿");
  await user.click(direct);
  if (flow === "outline_first") {
    const outline = screen.getByRole("radio", { name: "先审大纲再生成" });
    expect(outline).toHaveAccessibleDescription("先查看并微调每页提纲，再开始绘制");
    await user.click(outline);
    await user.selectOptions(mode, "");
  }
  await user.click(screen.getByRole("button", { name: "生成演示文稿" }));
  expect(screen.getByRole("button", { name: "正在提交…" })).toBeDisabled();
  expect(create).toHaveBeenCalledExactlyOnceWith("POST", expect.objectContaining({
    answer_id: answer.answer_id, preset_id: "preset-2", visual_style: "pixel-art", mode: flow === "direct" ? "mode-5" : "",
    canvas_format: "ppt43", page_range: "auto", generation_flow: flow, custom_instructions: allowedInstructions,
  }));
  finish(Response.json(job(), { status: 202 }));
  await waitFor(() => expect(modalProps.onCreated).toHaveBeenCalledExactlyOnceWith(job()));
  expect(screen.queryByRole("progressbar")).toBeNull();
});

test.each(["deep", "disabled", "legacy"] as const)("资料补充配置随请求提交 %s", async (choice) => {
  const user = userEvent.setup();
  const create = vi.fn();
  mockRequests([], (path, init) => {
    expect(path).toBe(`${basePath}/from-answer`);
    create(JSON.parse(String(init?.body)));
    return Response.json(job(), { status: 202 });
  }, { ...catalog, supports_notebook_retrieval: choice !== "legacy" });
  render(<PresentationModal {...modalProps} />);
  const submit = await screen.findByRole("button", { name: "生成演示文稿" });
  if (choice === "legacy") {
    expect(screen.queryByRole("group", { name: "资料补充" })).not.toBeInTheDocument();
  } else {
    const retrieval = within(screen.getByRole("group", { name: "资料补充" }));
    const toggle = retrieval.getByRole("checkbox", { name: "生成时动态检索当前笔记本" });
    const standard = retrieval.getByRole("radio", { name: "标准均衡" });
    expect(toggle).toBeChecked();
    expect(standard).toBeChecked();
    expect(standard).toHaveAccessibleDescription("兼顾内容完整度与耗时 最多 10 次检索 · 12 张原图");
    if (choice === "deep") {
      standard.focus();
      await user.keyboard("{ArrowRight}");
      expect(retrieval.getByRole("radio", { name: "深度核查" })).toBeChecked();
    } else {
      await user.click(toggle);
      expect(retrieval.queryAllByRole("radio")).toHaveLength(0);
      expect(retrieval.getByText("仅使用当前回答与已有引文生成，不额外检索当前笔记本。")).toBeVisible();
    }
  }
  await user.click(submit);
  expect(create).toHaveBeenCalledOnce();
  const payload = create.mock.calls[0][0];
  if (choice === "legacy") {
    expect(payload).not.toHaveProperty("notebook_retrieval_enabled");
    expect(payload).not.toHaveProperty("notebook_retrieval_level");
  } else {
    expect(payload).toMatchObject({
      notebook_retrieval_enabled: choice === "deep",
      notebook_retrieval_level: choice === "deep" ? "deep" : "standard",
    });
  }
});

test("六种场景与十八种视觉风格显示各自的宽屏示例，跟随预设时随场景更新", async () => {
  const user = userEvent.setup();
  const fetchMock = mockRequests([], () => { throw new Error("Unexpected request"); });
  render(<PresentationModal {...modalProps} />);
  const presets = await screen.findByRole("group", { name: "场景预设" });
  const radios = within(presets).getAllByRole("radio");
  const thumbnails = [...presets.querySelectorAll(".presentation-preset-card svg.presentation-style-thumb")];
  expect(thumbnails).toHaveLength(6);
  for (const thumbnail of thumbnails) {
    expect(thumbnail).toHaveAttribute("viewBox", "0 0 160 90");
    expect(thumbnail).toHaveAttribute("aria-hidden", "true");
  }
  expect(radios[0]).toBeChecked();
  await user.click(screen.getByText("自定义风格与选项"));
  const visual = screen.getByLabelText("视觉风格");
  const dialog = screen.getByRole("dialog", { name: "制作演示文稿" });
  const preview = dialog.querySelector<HTMLElement>(".presentation-style-preview-box")!;
  const artwork = () => preview.querySelector("svg.presentation-style-thumb")!;
  expect(preview.querySelector("svg")).toHaveAttribute("viewBox", "0 0 160 90");
  expect(artwork().isEqualNode(thumbnails[0])).toBe(true);

  radios[0].focus();
  await user.keyboard("{ArrowRight}");
  expect(radios[1]).toBeChecked();
  expect(artwork().isEqualNode(thumbnails[1])).toBe(true);
  expect(within(preview).getByText(catalog.visual_styles[1].description)).toBeVisible();

  const examples = new Map<string, Node>();
  for (const option of catalog.visual_styles) {
    await user.selectOptions(visual, option.id);
    expect(within(preview).getByText(option.name)).toBeVisible();
    expect(within(preview).getByText(option.group)).toBeVisible();
    expect(within(preview).getByText(option.description)).toBeVisible();
    const example = artwork();
    expect([...examples.values()].some((previous) => previous.isEqualNode(example))).toBe(false);
    examples.set(option.id, example.cloneNode(true));
  }
  for (const [index, preset] of catalog.presets.entries()) {
    expect(thumbnails[index].isEqualNode(examples.get(preset.visual_style) ?? null)).toBe(true);
  }
  await user.selectOptions(visual, "");
  expect(artwork().isEqualNode(thumbnails[1])).toBe(true);
  await user.click(within(dialog).getByRole("button", { name: "取消" }));
  expect(modalProps.onClose).toHaveBeenCalledOnce();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

test("未知视觉风格使用通用宽屏示例", () => {
  const view = render(<VisualStylePreview visualStyle="future-style" />);
  const thumbnail = view.container.querySelector("svg")!;
  expect(thumbnail).toHaveAttribute("viewBox", "0 0 160 90");
  expect(thumbnail.children.length).toBeGreaterThan(0);
  const fallback = thumbnail.cloneNode(true);
  view.rerender(<VisualStylePreview visualStyle="blueprint" />);
  expect(thumbnail.isEqualNode(fallback)).toBe(false);
  view.rerender(<VisualStylePreview visualStyle="" />);
  expect(thumbnail.isEqualNode(fallback)).toBe(true);
});

test("已有记录时只提供内联跳转，选择最新演示文稿", async () => {
  const latest = job({ id: "new-job", title: "最新实验复盘", created_at: "2026-12-08" });
  mockRequests([latest, job()], () => { throw new Error("Unexpected request"); });
  render(<PresentationModal {...modalProps} />);
  const button = await screen.findByRole("button", { name: "前往「演示文稿」查看" });
  expect(button).toHaveClass("link-button", "inline-action");
  expect(button.parentElement).toHaveTextContent("这条回答已有 2 份演示文稿，");
  expect(screen.queryByRole("navigation", { name: "演示文稿历史记录" })).toBeNull();
  expect(screen.queryByRole("button", { name: "新建演示文稿" })).toBeNull();
  expect(screen.queryByRole("button", { name: /^删除|^最新实验复盘|^实验复盘/ })).toBeNull();
  expect(screen.getByRole("group", { name: "场景预设" })).toBeVisible();
  await userEvent.setup().click(button);
  expect(modalProps.onOpenWorkspace).toHaveBeenCalledExactlyOnceWith(latest.id);
});

test.each([null, 8, 7])("顶层大纲页数选择随请求提交 %s", async (targetPages) => {
  const user = userEvent.setup();
  const create = vi.fn();
  mockRequests([], (path, init) => {
    expect(path).toBe(`${basePath}/from-answer`);
    create(init?.method, JSON.parse(String(init?.body)));
    return Response.json(job(), { status: 202 });
  }, { ...catalog, max_slides: 10 });
  render(<PresentationModal {...modalProps} />);
  const pages = await screen.findByRole("group", { name: "大纲页数" });
  expect(screen.queryByLabelText("页数档位")).toBeNull();
  expect(within(pages).getAllByRole("button").map((button) => button.textContent)).toEqual(["自动", "5 页", "8 页", "10 页", "12 页"]);
  expect(within(pages).getByRole("button", { name: "自动" })).toHaveAttribute("aria-pressed", "true");
  expect(within(pages).getByRole("button", { name: "12 页" })).toBeDisabled();
  await user.click(within(pages).getByRole("button", { name: "8 页" }));
  const input = within(pages).getByRole("spinbutton", { name: "自定义页数" });
  const submit = screen.getByRole("button", { name: "生成演示文稿" });
  fireEvent.change(input, { target: { value: "11" } });
  expect(within(pages).getByText("请输入 3 至 10 之间的整数页数。")).toBeVisible();
  expect(submit).toBeDisabled();
  fireEvent.change(input, { target: { value: "3.5" } });
  expect(submit).toBeDisabled();
  if (targetPages === 7) fireEvent.change(input, { target: { value: "7" } });
  else await user.click(within(pages).getByRole("button", { name: targetPages === null ? "自动" : "8 页" }));
  await user.click(submit);
  expect(create).toHaveBeenCalledExactlyOnceWith("POST", expect.objectContaining({ page_range: "auto", target_pages: targetPages }));
});

test("通知条目展示任务状态和笔记本出处，点击整行打开对应演示文稿", async () => {
  const base = { type: "presentation", notebook_id: notebookId, notebook_name: "实验笔记本", answer_id: answer.answer_id } as const;
  const reason = "第 2 页未通过质量检查，请精简文字后重新生成。";
  const items: PendingItem[] = [
    { ...base, presentation_id: "job-1", title: "大纲规划", state: "planning" },
    { ...base, presentation_id: "job-2", title: "实验流程", state: "generating", stage: "drawing", progress: { done: 3, total: 8 } },
    { ...base, presentation_id: "job-3", title: "实验报告", state: "outline_ready" },
    { ...base, presentation_id: "job-4", title: "结果汇总", state: "done" },
    { ...base, presentation_id: "job-5", title: "实验复盘", state: "failed", user_message: reason },
  ];
  const labels = [
    "正在规划大纲", "正在绘制 · 3 / 8 页", "大纲已就绪，请审阅",
    "演示文稿已生成，点击预览或下载", reason,
  ];
  const onOpenItem = vi.fn();
  render(<PendingBell snapshot={{ count: 3, items }} userId="presentation-user" doneItems={[]}
    onOpenItem={onOpenItem} onOpenDone={vi.fn()} onDismissDone={vi.fn()} />);
  const user = userEvent.setup();
  const bell = screen.getByRole("button", { name: "待确认中心" });
  expect(bell).toHaveTextContent("3");
  for (const [index, item] of items.entries()) {
    await user.click(bell);
    const row = screen.getByRole("button", { name: new RegExp(item.title!) });
    expect(within(row).getByText(base.notebook_name)).toBeVisible();
    expect(within(row).getByText(labels[index])).toBeVisible();
    await user.click(row);
    expect(onOpenItem).toHaveBeenLastCalledWith(item);
  }
});
