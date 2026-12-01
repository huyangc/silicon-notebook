import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import Home from "../../app/page";
import { setToken } from "../../app/auth";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});

function stubNotebookHomeServer() {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), window.location.origin).pathname;
    if (path === "/api/ready") return Response.json({ ready: true });
    if (path === "/api/auth/capabilities") {
      return Response.json({ sso_login: false, local_login: true, local_registration: false });
    }
    if (path === "/api/me") {
      return Response.json({ id: "user-1", username: "alice", role: "user", ui_mode: "auto", search_profile: null });
    }
    if (path === "/api/health") return Response.json({ status: "ok", llm_configured: false });
    if (path === "/api/notebooks") {
      return Response.json([
        {
          id: "nb-1",
          name: "模拟前端笔记",
          purpose: "",
          primary_domain: "analog",
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-02T00:00:00Z",
          counts: { sources: 1, memory: 0 },
        },
      ]);
    }
    if (path === "/api/me/pending-actions") return Response.json({ count: 0, items: [] });
    if (path === "/api/me/notebook-deletions") return Response.json({ items: [] });
    if (path === "/api/me/pending-actions/stream") return new Promise<Response>(() => {});
    if (path === "/api/notebooks/nb-1/search") return Response.json({ matches: [] });
    return Response.json({ detail: "not provided by this fixture" }, { status: 404 });
  }));
}

test("notebook collection search renders beside the heading and outside the top toolbar", async () => {
  stubNotebookHomeServer();
  setToken("local-session");
  const { container } = render(<Home />);

  const heading = await screen.findByRole("heading", { name: "我的笔记本" });
  const toolbar = container.querySelector(".library-toolbar") as HTMLElement | null;
  const titleRow = heading.closest(".collection-title-with-search") as HTMLElement | null;

  expect(toolbar).not.toBeNull();
  expect(titleRow).not.toBeNull();
  expect(within(toolbar!).queryByRole("searchbox")).toBeNull();

  const searchbox = within(titleRow!).getByRole("searchbox", { name: "搜索笔记本、来源、元素" });
  expect(searchbox).toBeVisible();

  fireEvent.change(searchbox, { target: { value: "模拟前端" } });
  expect(within(titleRow!).getByText(/搜索 “模拟前端”/)).toBeVisible();
});
