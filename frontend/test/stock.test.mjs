import { test } from "node:test";
import assert from "node:assert/strict";
import { publicStock, makeWindow, parseLimit, exportRows } from "../lib/stock.mjs";

test("the public projection excludes business and export fields", () => {
  const rows = publicStock();
  assert.equal(rows.length, 3);
  for (const row of rows) {
    assert.deepEqual(Object.keys(row), ["name","stock_quantity","reorder_level","unit"]);
    assert.ok(Number(row.stock_quantity) <= Number(row.reorder_level));
  }
});
test("bounds and default", () => {
  assert.equal(parseLimit(new URLSearchParams()), 3);
  assert.equal(parseLimit(new URLSearchParams("limit=1")), 1);
  assert.equal(publicStock(1).length, 1);
});
for (const input of ["limit=-1","limit=4","limit=1&limit=2","business_id=other","limit=1.5"]) {
  test("reject " + input, () => assert.equal(parseLimit(new URLSearchParams(input)), null));
}
test("deny absent or invalid credentials and missing configuration", () => {
  assert.equal(exportRows(null,"demo"), null);
  assert.equal(exportRows("Bearer demo",undefined), null);
  assert.equal(exportRows("Bearer wrong","demo"), null);
});
test("synthetic credential grants only the limited export", () => {
  const rows = exportRows("Bearer demo","demo");
  assert.deepEqual(Object.keys(rows[0]), ["sku", "stock_quantity"]);
});
test("window resets only after 60 seconds", () => {
  const retry = makeWindow();
  assert.deepEqual([0,1,2,3,59999,60000].map(retry), [0,0,0,60,1,0]);
});
