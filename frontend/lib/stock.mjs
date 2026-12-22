import { z } from "zod";
import { timingSafeEqual, createHash } from "node:crypto";

// Synthetic subset of ProductOut. Never read an actual shop's database.
const stock = [
  ["SG-01", "Sugar", "8.000", "10.000", "kg"],
  ["TE-04", "Tea", "0.000", "5.000", "packs"],
  ["RC-08", "Rice", "12.000", "12.000", "kg"],
].map(([sku, name, stock_quantity, reorder_level, unit]) => ({
  sku, name, stock_quantity, reorder_level, unit, business_id: "training-shop",
}));

export function publicStock(limit = 3) {
  return stock.slice(0, limit).map(({ name, stock_quantity, reorder_level, unit }) =>
    ({ name, stock_quantity, reorder_level, unit }));
}

const query = z.strictObject({limit: z.enum(["1","2","3"]).default("3")});
export function parseLimit(params) {
  if (params.size > 1) return null;
  const parsed = query.safeParse(Object.fromEntries(params));
  return parsed.success ? Number(parsed.data.limit) : null;
}

// One shared budget for this process and this public sample only.
export function makeWindow() {
  let until = 0, used = 0;
  return (now) => {
    if (now >= until) { until = now + 60000; used = 0; }
    if (used >= 3) return Math.ceil((until - now) / 1000);
    used++;
    return 0;
  };
}

function hash(text) {
  return createHash("sha256").update(text).digest();
}

// This capability grants read access to one synthetic export only.
export function exportRows(header, key) {
  if (!key || !header || !timingSafeEqual(hash(header), hash("Bearer " + key))) return null;
  return stock.map(({sku, stock_quantity}) => ({sku, stock_quantity}));
}
