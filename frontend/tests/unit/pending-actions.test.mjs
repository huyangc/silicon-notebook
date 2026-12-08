import test from "node:test";
import assert from "node:assert/strict";

import {
  itemSig,
  doneMessage,
  doneSig,
  currentSigs,
  pruneSigs,
  pendingView,
  askElapsedLabel,
  pendingItemOrigin,
  presentationInProgress,
  presentationLabel,
  transferInProgress,
  transferLabel,
} from "../../app/pending-actions.ts";

const report = { type: "report_outline", notebook_id: "nb1", notebook_name: "NB1", report_id: "r1", title: "T" };
const gov = { type: "governance", notebook_id: "nb2", notebook_name: "NB2", subtype: "merge", count: 334 };
const idx = { type: "index", notebook_id: "nb3", notebook_name: "NB3", state: "suggested" };

const presentation = { type: "presentation", presentation_id: "p1", state: "generating", stage: "drawing", progress: { done: 3, total: 5 } };

test("presentation signatures ignore progress and renew on state changes", () => {
  const sig = itemSig(presentation);
  assert.equal(sig, "presentation:p1:generating");
  const progress = { ...presentation, stage: "repairing", progress: { done: 4, total: 5 } };
  assert.equal(itemSig(progress), sig);
  assert.deepEqual(pendingView([progress], [], [], [sig]).visibleItems, []);
  for (const state of ["outline_ready", "done", "failed"]) {
    const item = { ...presentation, state };
    assert.equal(itemSig(item), `presentation:p1:${state}`);
    assert.equal(pendingView([item], [], [], [sig]).unread, 1);
  }
});

test("presentation labels cover each stage and expose the failure reason", () => {
  assert.equal(presentationLabel({ ...presentation, state: "planning" }), "正在规划大纲");
  assert.equal(presentationLabel({ ...presentation, state: "outline_ready" }), "大纲已就绪，请审阅");
  for (const [stage, label] of [
    ["drawing", "正在绘制"], ["checking", "正在检查质量"],
    ["repairing", "正在修正"], ["exporting", "正在导出"],
  ]) {
    assert.equal(presentationLabel({ ...presentation, stage }), `${label} · 3 / 5 页`);
  }
  assert.equal(presentationLabel({ ...presentation, state: "done" }), "演示文稿已生成，点击预览或下载");
  assert.equal(presentationLabel({ ...presentation, state: "failed" }), "演示文稿生成失败");
  assert.equal(presentationLabel({ ...presentation, state: "failed", user_message: "请精简本页内容" }), "请精简本页内容");
});

test("presentation badges count only outline review and terminal tasks", () => {
  const items = ["planning", "generating", "outline_ready", "done", "failed"].map((state) => ({ ...presentation, state }));
  assert.deepEqual(items.map(presentationInProgress), [true, true, false, false, false]);
  assert.equal(presentationInProgress({ ...report, state: "planning" }), false);
  assert.deepEqual(pendingView(items, [], [], []), { visibleItems: items, visibleDone: [], unread: 3 });
  assert.equal(pendingView(items, [], [itemSig(items[2]), itemSig(items[3])], []).unread, 1);
});

test("itemSig is stable per identity; governance count is part of the signature", () => {
  assert.equal(itemSig(report), "report:r1");
  assert.equal(itemSig(gov), "gov:nb2:merge:334");
  assert.equal(itemSig({ ...gov, count: 335 }), "gov:nb2:merge:335"); // 计数变 → 新签名(重现)
  assert.equal(itemSig(idx), "index:nb3:suggested");
  assert.equal(doneSig("nb9"), "done:nb9");
});

test("pendingView: dismissed items are hidden and uncounted", () => {
  const v = pendingView([report, gov, idx], [], [], [itemSig(gov)]);
  assert.deepEqual(v.visibleItems.map(itemSig), ["report:r1", "index:nb3:suggested"]);
  assert.equal(v.unread, 2);
});

test("pendingView: seen items still show but do not count toward unread", () => {
  const seen = [itemSig(report), itemSig(gov), itemSig(idx)];
  const v = pendingView([report, gov, idx], [], seen, []);
  assert.equal(v.visibleItems.length, 3); // 全部仍展示
  assert.equal(v.unread, 0);              // 已读 → 徽标 0
});

test("pendingView: done items count as unread until seen; passed through", () => {
  const done = [{ notebook_id: "nbD", notebook_name: "D", ts: 1 }];
  const v1 = pendingView([], done, [], []);
  assert.equal(v1.unread, 1);
  assert.equal(v1.visibleDone.length, 1);
  const v2 = pendingView([], done, [doneSig("nbD")], []);
  assert.equal(v2.unread, 0); // 已读 done 不计
});

test("currentSigs + pruneSigs bound the stored set to what is present now", () => {
  const cur = currentSigs([report, gov], [{ notebook_id: "nbD", notebook_name: "D", ts: 1 }]);
  assert.deepEqual(cur, ["report:r1", "gov:nb2:merge:334", "done:nbD"]);
  // 旧签名(gov 334 被计数变化淘汰、以及已消失项)从存储里剪掉
  assert.deepEqual(pruneSigs(["gov:nb2:merge:334", "gov:nb2:merge:300", "stale"], cur), ["gov:nb2:merge:334"]);
});

// --- paper_meta / kind-aware done 覆盖(本 diff 新增分支) --------------------

test("itemSig: paper_meta and index on the same notebook do not collide", () => {
  const pm = { type: "paper_meta", notebook_id: "nbX", notebook_name: "X", state: "building" };
  const ix = { type: "index", notebook_id: "nbX", notebook_name: "X", state: "building" };
  assert.equal(itemSig(pm), "paper_meta:nbX:building");
  assert.notEqual(itemSig(pm), itemSig(ix)); // 同 notebook、不同类型 → 不撞签名
});

test("doneSig: kind distinguishes the two completion events; omitting kind is backward-compatible", () => {
  assert.equal(doneSig("nb"), "done:nb");                                  // 旧签名(kind 省略)
  assert.equal(doneSig("nb", "paper_meta_done"), "done:nb:paper_meta_done");
  assert.notEqual(doneSig("nb", "paper_meta_done"), doneSig("nb", "index_done")); // 两种完成事件不撞
});

test("paper metadata completion copy distinguishes all-non-paper runs", () => {
  assert.match(
    doneMessage("paper_meta_done", {
      notebook_name: "Papers",
      stored: 0,
      not_paper: 3,
    }),
    /3 篇均非论文、无需补全/,
  );
  assert.match(
    doneMessage("paper_meta_done", {
      notebook_name: "Papers",
      stored: 2,
      not_paper: 1,
    }),
    /已补全 2 篇,另有 1 篇非论文/,
  );
  assert.equal(doneMessage("unknown", {}), null);
});

test("mixed-kind done items on one notebook are signed and counted independently", () => {
  const done = [
    { notebook_id: "nbM", notebook_name: "M", ts: 1, kind: "index_done" },
    { notebook_id: "nbM", notebook_name: "M", ts: 2, kind: "paper_meta_done" },
  ];
  // 同 notebook 两种 done 各自独立签名(不被折叠成一个)
  assert.deepEqual(currentSigs([], done), ["done:nbM:index_done", "done:nbM:paper_meta_done"]);
  // 都未读 → unread 记 2(不是 1)
  assert.equal(pendingView([], done, [], []).unread, 2);
  // 只把 index_done 标为已读 → 仅 paper_meta_done 仍未读
  assert.equal(pendingView([], done, [doneSig("nbM", "index_done")], []).unread, 1);
});

// --- 进行中的提问(待确认中心「问答进行中」分组) ---------------------------

const ask = {
  type: "ask",
  notebook_id: "nb4",
  notebook_name: "NB4",
  job_id: "askjob-1",
  conversation_id: "conv-1",
  title: "带隙基准的温漂机理",
  state: "running",
  asked_at: "2026-09-07T10:00:00Z",
};

test("itemSig: ask is identified by its job, not by elapsed time", () => {
  assert.equal(itemSig(ask), "ask:askjob-1");
  // 时长与摘要变化不改身份——否则每半分钟就换一个新签名,关掉过的项会一直复活。
  assert.equal(itemSig({ ...ask, asked_at: "2026-09-07T11:00:00Z" }), "ask:askjob-1");
  assert.equal(itemSig({ ...ask, title: "另一段摘要" }), "ask:askjob-1");
});

test("pendingView: running asks are visible but never counted as unread", () => {
  // 与 index/paper_meta 的刻意分歧:那两类是用户没发起的后台活,仍计未读;
  // 提问是用户几秒前自己发起的,记未读会让铃铛每问一个问题就亮一次。
  const v = pendingView([ask, idx], [], [], []);
  assert.deepEqual(v.visibleItems.map(itemSig), ["ask:askjob-1", "index:nb3:suggested"]);
  assert.equal(v.unread, 1);   // 只有 index 那条
});

test("pendingView: a dismissed ask disappears like any other item", () => {
  const v = pendingView([ask], [], [], [itemSig(ask)]);
  assert.deepEqual(v.visibleItems, []);
  assert.equal(v.unread, 0);
});

test("askElapsedLabel: seconds, minutes and hours; unparseable input yields nothing", () => {
  const started = Date.parse("2026-09-07T10:00:00Z");
  assert.equal(askElapsedLabel("2026-09-07T10:00:00Z", started + 5_000), "刚刚开始");
  assert.equal(askElapsedLabel("2026-09-07T10:00:00Z", started + 59_000), "刚刚开始");
  assert.equal(askElapsedLabel("2026-09-07T10:00:00Z", started + 3 * 60_000), "已进行 3 分钟");
  assert.equal(askElapsedLabel("2026-09-07T10:00:00Z", started + 2 * 3600_000), "已进行 2 小时");
  // 空串 / 脏值:整段省略,而不是显示一个从 1970 年算起的荒谬时长。
  assert.equal(askElapsedLabel("", started), "");
  assert.equal(askElapsedLabel("not-a-time", started), "");
  // 客户端时钟快于服务端时不显示负数。
  assert.equal(askElapsedLabel("2026-09-07T10:00:00Z", started - 60_000), "刚刚开始");
});

test("pendingItemOrigin: library name for notebook items, 全局问答 for global asks", () => {
  assert.equal(pendingItemOrigin(report), "NB1");
  assert.equal(pendingItemOrigin({ type: "ask", scope: "notebook", notebook_name: "封装库", job_id: "a" }), "封装库");
  assert.equal(pendingItemOrigin({ type: "ask", scope: "global", notebook_name: "", job_id: "g" }), "全局问答");
  // 库名为空(旧数据/库已删)不渲染空格子。
  assert.equal(pendingItemOrigin({ type: "ask", notebook_name: "", job_id: "b" }), "");
  // 全局条目与笔记本条目 job id 前缀不同,签名互不相撞。
  assert.notEqual(itemSig({ type: "ask", scope: "global", job_id: "gask-1" }), itemSig({ type: "ask", job_id: "askjob-1" }));
});


test("notebook_transfer: identity is the job (two imports before publish do not collide)", () => {
  const a = { type: "notebook_transfer", kind: "import", state: "running", job_id: "xfer-a", notebook_id: "" };
  const b = { ...a, job_id: "xfer-b" };
  assert.equal(itemSig(a), "transfer:xfer-a:running");
  assert.notEqual(itemSig(a), itemSig(b));
  // 完成后是新签名:进行中时关掉过,完成/失败时重新出现。
  assert.notEqual(itemSig({ ...a, state: "failed" }), itemSig(a));
});

test("notebook_transfer: in-progress items show but are not unread, like the backend count", () => {
  const running = { type: "notebook_transfer", kind: "export", state: "running", job_id: "x1", notebook_id: "nb1" };
  const queued = { ...running, job_id: "x2", state: "queued" };
  const ready = { ...running, job_id: "x3", state: "succeeded" };
  const failed = { ...running, job_id: "x4", state: "failed", kind: "import" };
  const v = pendingView([running, queued, ready, failed], [], [], []);
  assert.equal(v.visibleItems.length, 4);
  assert.equal(v.unread, 2);
  assert.equal(transferInProgress(running), true);
  assert.equal(transferInProgress(ready), false);
  assert.deepEqual([running, queued, ready, failed].map(transferLabel), [
    "导出进行中", "导出排队中", "导出完成，可以下载", "导入失败",
  ]);
});

test("notebook_transfer: an import whose notebook is published says so (the row offers 打开笔记本)", () => {
  // 发布之后的阶段(project / reembed / index / done)新笔记本已经能打开:标签要说「已导入」,
  // 与那一行的「打开笔记本」一起读。发布之前(占位行已有 notebook_id)仍是「导入进行中」。
  const base = { type: "notebook_transfer", kind: "import", job_id: "x9", notebook_id: "nb-new" };
  assert.equal(transferLabel({ ...base, state: "running", phase: "reembed" }), "已导入，正在补全检索数据");
  assert.equal(transferLabel({ ...base, state: "running", phase: "index" }), "已导入，正在补全检索数据");
  assert.equal(transferLabel({ ...base, state: "running", phase: "rows" }), "导入进行中");
  assert.equal(transferLabel({ ...base, state: "running", phase: "reembed", notebook_id: "" }), "导入进行中");
  assert.equal(transferLabel({ ...base, state: "failed", phase: "reembed" }), "已导入，后台处理没有完成");
  assert.equal(transferLabel({ ...base, state: "failed", phase: "rows" }), "导入失败");
  // 发布在 publish 阶段之后才失败(服务重启):阶段停在 publish,靠失败码认出笔记本已在——
  // 与导入面板同一个判据。
  assert.equal(transferLabel({ ...base, state: "failed", phase: "publish", failure_code: "import_followup_interrupted" }), "已导入，后台处理没有完成");
  assert.equal(transferLabel({ ...base, state: "failed", phase: "publish", failure_code: "invalid_archive" }), "导入失败");
  // 签名带上「已发布」:关掉过的「导入进行中」在发布后以新签名回来。
  assert.notEqual(
    itemSig({ ...base, state: "running", phase: "rows" }),
    itemSig({ ...base, state: "running", phase: "reembed" }),
  );
  assert.equal(itemSig({ ...base, state: "running", phase: "rows" }), "transfer:x9:running");
  // 进行中的已发布导入仍不计未读(与后端 count 同口径)。
  assert.equal(transferInProgress({ ...base, state: "running", phase: "reembed" }), true);
});

test("分享编辑 P1:「被添加为编辑者」是改变访问权的推送,铃铛里有一句可点的话", async () => {
  const { isAccessChangeEvent, NOTEBOOK_COLLABORATOR_GRANTED_EVENT } = await import("../../app/pending-actions.ts");
  assert.equal(NOTEBOOK_COLLABORATOR_GRANTED_EVENT, "notebook_collaborator_granted");
  assert.equal(isAccessChangeEvent("notebook_collaborator_granted"), true);
  for (const other of ["index_done", "paper_meta_done", ""]) assert.equal(isAccessChangeEvent(other), false, other);
  assert.equal(doneMessage("notebook_collaborator_granted", {}), "你被添加为一本笔记本的编辑者，点击查看");
});
