// 主界面外壳 `.app` 的列定义与笔记本列表工具条的换行守卫。
//
// 起因(2026-10-22):笔记本列表页在 1024、768、375 宽下都横向溢出到 1102px。`.app` 是
// `display: grid`,只写了行、没写列,于是唯一的一列是隐式的 `auto`。`auto` 列不会窄于
// 子项的 min-content;而 `.notebook-grid` 是 `repeat(auto-fill, minmax(250px, 1fr))` 加
// `max-width: 1200px`,算固有尺寸时 auto-fill 按 1200 定出 4 条轨道,min-content 就是
// 4×250 + 3×18 = 1054px。外壳列被撑到 1054 + 48(`.page` 左右留白)= 1102px,顶栏右侧的
// 状态灯/铃铛/账户和工具条上的「新建」被推出视口。卡片里的长名称早有
// `overflow-wrap: anywhere`,不是元凶(Browser pane 实测:注入 minmax(0, 1fr) 后三个宽度
// 都是 scrollWidth == clientWidth)。
//
// 外壳列按视口宽度排版后,另外两处版式要一并钉住:
//   - 笔记本列表页的工具条:以前被撑到 1102px 宽,从没遇到「放不下」;现在 761~850px
//     (以及搜索框展开时)一行放不下,按钮会被挤到字折行(「全/部」「最/近」);
//   - ≤760px 的顶栏本来就设计成可换行,但外壳第一行定死 56px,换到第二行的入口溢出顶栏、
//     压在页面上。这条与笔记本列表无关:群组页、私有记忆页在修复前的 375 宽下就已经
//     溢出(群组页上压住「返回主页」和「新建群组」),只有笔记本列表页因整页被撑宽、
//     顶栏不换行才没露出来;
//   - 列表视图的列下限之和(≤1100 时 777px)在 768~840 宽超出内容区,表格必须在自己内部
//     横向滚动,不能再把整页撑出横向滚动条。
//
// 判据全部是语义的(PostCSS 规则/声明),不含行号;jsdom 不做 grid/flex 布局,量出来的
// rect 恒为 0,所以这些约束只能在样式表里钉。覆盖边界:本文件只证明形态,像素结果由
// Browser pane 实测(PR 描述里有三个宽度的前后数字)。
import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import postcss from "postcss";
import ts from "typescript";
import { parseModule } from "../../test-support/semantic-source.mjs";

const [css, pageAst, circuitsViewAst, circuitsToolbarAst] = await Promise.all([
  readFile(new URL("../../app/globals.css", import.meta.url), "utf8"),
  parseModule("page.tsx"),
  parseModule("home-circuits-view.tsx"),
  parseModule("home-circuits-toolbar.tsx"),
]);
const stylesheet = postcss.parse(css);

const NARROW_MEDIA = "(max-width: 760px)";

function normalize(value) {
  return value.replace(/\s+/g, " ").trim();
}

/** 规则所在的作用域:顶层为 "",@media 内为其条件。 */
function scopeOf(rule) {
  return rule.parent?.type === "atrule" ? normalize(rule.parent.params) : "";
}

/** 选择器列表里含 `selector` 这一项的全部规则。 */
function rulesFor(selector) {
  const found = [];
  stylesheet.walkRules((rule) => {
    if (rule.selectors.map(normalize).includes(selector)) found.push(rule);
  });
  return found;
}

/** 某作用域下某选择器最终声明的某属性值(同作用域内后写的赢)。 */
function declared(selector, property, scope = "") {
  let value;
  for (const rule of rulesFor(selector)) {
    if (scopeOf(rule) !== scope) continue;
    rule.walkDecls(property, (decl) => { value = normalize(decl.value); });
  }
  return value;
}

test(".app 的唯一一列写成 minmax(0, 1fr),不让子项的 min-content 撑宽外壳", () => {
  assert.equal(
    declared(".app", "grid-template-columns"),
    "minmax(0, 1fr)",
    "隐式 auto 列会被 .notebook-grid 的 1054px min-content 撑到 1102px,整页横向溢出",
  );
});

/** 选择器的主语(最后一个复合选择器)是否带 `.app` 类:`.app`、`.app.workspace-mode`、
 *  `body > .app` 都算;`.app .topbar` 的主语是 `.topbar`,不算。 */
function subjectIsApp(selector) {
  const subject = normalize(selector).split(/\s*[>+~]\s*|\s+/).pop();
  return /\.app(?![\w-])/.test(subject);
}

/** 简写 `grid-template` / `grid` 的列部分(斜杠之后);没有斜杠就是没写列,等于把列重置回 none。 */
function shorthandColumns(value) {
  const slash = normalize(value).indexOf("/");
  return slash === -1 ? "" : normalize(value).slice(slash + 1).trim();
}

test("任何作用域里都不许把 .app 的列改回不以 0 为下限的写法", () => {
  // 例如在某个 @media 里写 `grid-template-columns: 1fr` —— `1fr` 的下限是 auto,
  // 等于把同一个 bug 换个断点放回来。简写同样会重置列:`grid-template: 56px 1fr`
  // 没有斜杠,列被重置成 none(隐式 auto),守卫必须一并拦住,不能只看长写。
  let checked = 0;
  stylesheet.walkRules((rule) => {
    if (!rule.selectors.some(subjectIsApp)) return;
    const where = `${rule.selector}${scopeOf(rule) ? ` @media ${scopeOf(rule)}` : ""}`;
    rule.walkDecls("grid-template-columns", (decl) => {
      checked += 1;
      assert.match(normalize(decl.value), /^minmax\(0(?:px)?, /, `${where} 的列没有 0 下限`);
    });
    rule.walkDecls(/^(?:grid-template|grid)$/, (decl) => {
      checked += 1;
      assert.match(
        shorthandColumns(decl.value),
        /^minmax\(0(?:px)?, /,
        `${where} 的简写 ${decl.prop}: ${decl.value} 把列重置成了没有 0 下限的写法`,
      );
    });
  });
  assert.ok(checked >= 1, "一条 .app 的列声明都没扫到,选择器匹配失效");
});

test("subjectIsApp 认复合选择器,不误伤 .app 的后代", () => {
  assert.equal(subjectIsApp(".app"), true);
  assert.equal(subjectIsApp(".app.workspace-mode"), true);
  assert.equal(subjectIsApp("body > .app"), true);
  assert.equal(subjectIsApp("div.app"), true);
  assert.equal(subjectIsApp(".app .topbar"), false);
  assert.equal(subjectIsApp(".app-shell"), false);
});

test("不靠在外壳上裁掉溢出来掩盖问题", () => {
  // 修的是根因(列的下限)。在 html/body/.app/.page 上写 overflow-x: hidden 或 clip,
  // 真正放不下的内容会被静默裁掉、用户连滚动都滚不到。
  for (const selector of ["html", "body", ".app", ".page", ".collection-view"]) {
    for (const rule of rulesFor(selector)) {
      rule.walkDecls(/^overflow(?:-x)?$/, (decl) => {
        assert.doesNotMatch(
          normalize(decl.value),
          /\b(?:hidden|clip)\b/,
          `${selector} 上的 ${decl.prop}: ${decl.value} 会把溢出裁掉而不是修好`,
        );
      });
    }
  }
});

test("工具条放不下一行时整组换行,而不是把按钮挤到字折行", () => {
  assert.equal(declared(".library-toolbar", "flex-wrap"), "wrap");
  // flex-basis 为 0:换行判定按动作组的 min-content(搜索框取下限),1024 宽展开搜索
  // 时仍留在同一行;同一行时占满剩余宽度、按钮贴右,与原先 space-between 观感一致。
  assert.match(declared(".library-actions", "flex") ?? "", /^1 1 0(?:px|%)?$/, "flex-basis 必须是 0 的等价写法");
  assert.equal(declared(".library-actions", "justify-content"), "flex-end");
  assert.equal(declared(".library-toolbar .tab", "white-space"), "nowrap");
  assert.equal(declared(".library-actions button", "white-space"), "nowrap");
  // 三个标签在 320px 这种极窄屏上可以换到第二行,但不许溢出。
  assert.equal(declared(".tabs", "flex-wrap"), "wrap");
});

test("窄屏堆叠布局里动作组靠左,不继承宽屏的贴右", () => {
  assert.equal(declared(".library-toolbar", "display", NARROW_MEDIA), "grid");
  assert.equal(declared(".library-actions", "justify-content", NARROW_MEDIA), "flex-start");
});

test("窄屏顶栏换行时外壳第一行跟着长高,入口不溢出顶栏", () => {
  // 前提:窄屏顶栏本身是 height: auto + 可换行。前提变了,这一条要跟着重估。
  assert.equal(declared(".topbar", "height", NARROW_MEDIA), "auto");
  assert.equal(declared(".topbar", "flex-wrap", NARROW_MEDIA), "wrap");
  const rows = declared(".app", "grid-template-rows", NARROW_MEDIA);
  assert.ok(rows, "窄屏缺 .app 的行定义,第一行仍是定死的 56px");
  assert.match(rows, /^minmax\(56px, auto\) /, "第一行必须能随顶栏换行长高");
  // 工作区不显示顶栏,它的单行定义必须仍然压过上面那条(两类选择器 > 一类)。
  assert.equal(declared(".app.workspace-mode", "grid-template-rows"), "1fr");
});

test("列表视图在任何宽度下都在自身内部横向滚动,不撑宽整页", () => {
  // 列表行的列下限之和(≤1100 时 777px)在 768~840 宽超出内容区。`overflow-x: auto`
  // 必须写在基础规则上(对所有宽度生效),不能只写在 ≤760 的 @media 里,否则 768~840 宽
  // 整页又被撑出横向滚动条(评审探针量到 scrollWidth=801 / clientWidth=753)。
  assert.equal(declared(".notebook-list", "overflow-x"), "auto");
  stylesheet.walkRules((rule) => {
    if (!rule.selectors.map(normalize).includes(".notebook-list")) return;
    rule.walkDecls(/^overflow(?:-x)?$/, (decl) => {
      assert.doesNotMatch(
        normalize(decl.value),
        /\bvisible\b/,
        `${rule.selector}${scopeOf(rule) ? ` @media ${scopeOf(rule)}` : ""} 把列表的滚动关掉了`,
      );
    });
  });
});

test("列表视图里不带空格的超长标题在本列内折行,不压到「来源」列上", () => {
  // 标题格是行网格的网格项,默认 min-width: auto 会被长名称的 min-content 撑开,
  // 文字溢出到右边的列上(768 / 375 宽实测)。`min-width: 0` 加 `overflow-wrap: anywhere`
  // 让它在本列内折行;网格卡片里的标题早就是同一种写法。
  assert.match(declared(".notebook-list-title", "min-width") ?? "", /^0(?:px)?$/);
  assert.match(declared(".notebook-list-title strong", "overflow-wrap") ?? "", /^(?:anywhere|break-word)$/);
});

function jsxClassTokens(node) {
  const attrs = ts.isJsxElement(node)
    ? node.openingElement.attributes.properties
    : ts.isJsxSelfClosingElement(node)
      ? node.attributes.properties
      : [];
  const tokens = new Set();
  const add = (classList) => {
    for (const token of classList.split(/\s+/).filter(Boolean)) tokens.add(token);
  };
  const collect = (expr) => {
    if (!expr) return;
    if (ts.isStringLiteralLike(expr)) add(expr.text);
    else if (ts.isTemplateExpression(expr)) {
      add(expr.head.text);
      for (const span of expr.templateSpans) {
        collect(span.expression);
        add(span.literal.text);
      }
    } else if (ts.isConditionalExpression(expr)) {
      collect(expr.whenTrue);
      collect(expr.whenFalse);
    } else if (ts.isJsxExpression(expr) || ts.isParenthesizedExpression(expr)) {
      collect(expr.expression);
    }
  };
  for (const attr of attrs) {
    if (ts.isJsxAttribute(attr) && attr.name.getText() === "className") collect(attr.initializer);
  }
  return tokens;
}

function findElementsWithClass(ast, className) {
  const matches = [];
  const visit = (node) => {
    if ((ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) && jsxClassTokens(node).has(className)) {
      matches.push(node);
    }
    ts.forEachChild(node, visit);
  };
  visit(ast);
  return matches;
}

function hasAncestorWithClass(node, className) {
  let cursor = node.parent;
  while (cursor) {
    if (ts.isJsxElement(cursor) && jsxClassTokens(cursor).has(className)) return true;
    cursor = cursor.parent;
  }
  return false;
}

test("首页搜索框常驻标题行右侧,不再占工具条宽度引发整组换行", () => {
  // 首页 `.library-toolbar` 宽 1200px，页签 + 动作组已占 ~1100px，把展开式搜索框
  // 塞进 `.library-actions` 后，弹开时必然超宽换行。搜索框归入标题行右侧后：
  // 1) `.library-actions` 与电路库工具条都不再放 `.collection-search`；
  // 2) 笔记本列表与我的电路库均把 `.collection-search` 放在 `.collection-title-with-search` 中；
  // 3) 样式为定宽常驻输入框，不再靠 `grid-template-columns` 伸缩；窄屏铺满整行。
  assert.equal(findElementsWithClass(circuitsToolbarAst, "collection-search").length, 0);

  for (const [label, ast] of [
    ["page.tsx", pageAst],
    ["home-circuits-view.tsx", circuitsViewAst],
  ]) {
    const searchNodes = findElementsWithClass(ast, "collection-search");
    assert.equal(searchNodes.length, 1, `${label} 应渲染一处 .collection-search`);
    assert.equal(
      hasAncestorWithClass(searchNodes[0], "library-actions"),
      false,
      `${label} 的 .collection-search 不能放回 .library-actions`,
    );
    assert.equal(
      hasAncestorWithClass(searchNodes[0], "collection-title-with-search"),
      true,
      `${label} 的 .collection-search 必须位于 .collection-title-with-search 内`,
    );
  }

  assert.equal(declared(".collection-title-with-search", "display"), "flex");
  assert.equal(declared(".collection-title-with-search", "flex-wrap"), "wrap");
  assert.equal(declared(".collection-title-with-search", "justify-content"), "space-between");
  assert.equal(declared(".collection-search", "display"), "flex");
  assert.equal(declared(".collection-search", "grid-template-columns"), undefined);
  assert.equal(rulesFor(".collection-search.search-open").length, 0);
  assert.equal(declared(".collection-search", "width", NARROW_MEDIA), "100%");
});
