import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import postcss from "postcss";
import ts from "typescript";
import { parseModule } from "../../test-support/semantic-source.mjs";

const [view, css] = await Promise.all([
  parseModule("home-circuits-view.tsx"),
  readFile(new URL("../../app/globals.css", import.meta.url), "utf8"),
]);
const stylesheet = postcss.parse(css);

function classesInView() {
  const classes = new Set();
  function add(classList) {
    for (const token of classList.split(/\s+/).filter(Boolean)) classes.add(token);
  }
  function collect(value) {
    if (!value) return;
    if (ts.isStringLiteralLike(value)) add(value.text);
    else if (ts.isTemplateExpression(value)) {
      add(value.head.text);
      for (const span of value.templateSpans) {
        collect(span.expression);
        add(span.literal.text);
      }
    } else if (ts.isConditionalExpression(value)) {
      collect(value.whenTrue);
      collect(value.whenFalse);
    } else if (ts.isJsxExpression(value) || ts.isParenthesizedExpression(value)) {
      collect(value.expression);
    }
  }
  function visit(node) {
    if (ts.isJsxAttribute(node) && node.name.getText() === "className") collect(node.initializer);
    ts.forEachChild(node, visit);
  }
  visit(view);
  return classes;
}

// Include media rules when checking for overrides, but require the rail and
// the scroll container to work at the default breakpoint on their own.
function declarations(selector, baseOnly = false) {
  const entries = [];
  stylesheet.walkRules((rule) => {
    if (baseOnly && rule.parent !== stylesheet) return;
    if (!rule.selectors.includes(selector)) return;
    rule.walkDecls((decl) => { entries.push([decl.prop, decl.value]); });
  });
  return entries;
}

test("home circuit classes have styles and keep drawer presentation independent", () => {
  const styled = new Set();
  stylesheet.walkRules((rule) => {
    for (const match of rule.selector.matchAll(/\.([\w-]+)/g)) styled.add(match[1]);
  });
  const used = classesInView();
  assert.ok(used.has("home-circuits-section"));
  for (const token of used) {
    assert.ok(styled.has(token), `Missing style for .${token}`);
    assert.doesNotMatch(token, /^circuit-lib-(bar|pill|card)$/);
  }
});

test("circuit collection shares the full centered 1200px notebook measure", () => {
  const selector = ".home-circuits-section";
  const base = Object.fromEntries(declarations(selector, true));
  assert.equal(base.width, "100%");
  assert.equal(base["max-width"], "1200px");
  assert.equal(base["margin-inline"] ?? base["margin-left"], "auto");
  assert.equal(base["margin-inline"] ?? base["margin-right"], "auto");
  for (const [property, value] of declarations(selector)) {
    if (property === "padding") {
      const [top, right = top, , left = right] = value.split(/\s+/);
      assert.match(right, /^0(?:px)?$/);
      assert.match(left, /^0(?:px)?$/);
    } else if (/^padding-(?:inline(?:-start|-end)?|left|right)$/.test(property)) {
      assert.match(value, /^0(?:px)?(?: 0(?:px)?)?$/);
    }
  }
});

test("circuit list owns horizontal scrolling and wraps long titles", () => {
  const selector = ".home-circuit-list";
  assert.equal(Object.fromEntries(declarations(selector, true))["overflow-x"], "auto");
  stylesheet.walkRules((rule) => {
    // Match the subject (including variants), not its descendant cells.
    if (!rule.selectors.some((part) => /\.home-circuit-list(?![\w-])/.test(part.split(/[\s>+~]+/).pop()))) return;
    rule.walkDecls(/^overflow(?:-x)?$/, (decl) => {
      assert.match(decl.value.split(/\s+/)[0], /^(auto|scroll)$/);
    });
  });
  const title = Object.fromEntries(declarations(".home-circuit-list-title", true));
  assert.equal(title["min-width"], "0");
  assert.equal(title["overflow-wrap"], "anywhere");
});
