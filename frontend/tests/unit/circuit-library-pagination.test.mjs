import assert from "node:assert/strict";
import test from "node:test";

import {
  buildCircuitComponentsQuery,
  buildCircuitProjectsQuery,
  clampedServerPage,
  resolveServerTotal,
  resolveServerTotalAll,
} from "../../app/circuit-library-pagination.ts";

test("builds 1-indexed server pagination query for projects with includeStats=0", () => {
  assert.equal(
    buildCircuitProjectsQuery({ page: 0, pageSize: 24, sortMode: "recent" }),
    "page=1&pageSize=24&order=newest&includeStats=0",
  );
  assert.equal(
    buildCircuitProjectsQuery({
      status: "approved",
      page: 199,
      pageSize: 24,
      search: "  opamp  ",
      sortMode: "name",
    }),
    "status=approved&page=200&pageSize=24&order=name&q=opamp&includeStats=0",
  );
  assert.equal(
    buildCircuitProjectsQuery({ status: "pending", page: -3, pageSize: 24 }),
    "status=pending&page=1&pageSize=24&includeStats=0",
  );
});

test("builds limit/offset server pagination query for notebook components", () => {
  assert.equal(
    buildCircuitComponentsQuery({ status: "approved", page: 0, pageSize: 24 }),
    "status=approved&limit=24&offset=0",
  );
  assert.equal(
    buildCircuitComponentsQuery({ status: "mine", page: 2, pageSize: 24 }),
    "status=mine&limit=24&offset=48",
  );
});

test("resolves server totals and falls back to null for legacy unpaginated payloads", () => {
  assert.equal(resolveServerTotal({ total: 8412, totalCount: 8412 }), 8412);
  assert.equal(resolveServerTotal({ totalCount: 120 }), 120);
  assert.equal(resolveServerTotal({ total: 0 }), 0);
  assert.equal(resolveServerTotal({}), null);
  assert.equal(resolveServerTotal(null), null);

  assert.equal(resolveServerTotalAll({ totalAll: 50, total: 3 }, true), 50);
  assert.equal(resolveServerTotalAll({ total: 50 }, false), 50);
  assert.equal(resolveServerTotalAll({ total: 3 }, true), null);
});

test("clamps out-of-range server pages against updated totals", () => {
  assert.equal(clampedServerPage(2, 48, 24), 1);
  assert.equal(clampedServerPage(0, 0, 24), 0);
  assert.equal(clampedServerPage(5, 0, 24), 0);
  assert.equal(clampedServerPage(1, 8412, 24), 1);
  assert.equal(clampedServerPage(400, 8412, 24), 350);
});
