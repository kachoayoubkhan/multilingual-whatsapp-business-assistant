import { makeWindow, parseLimit, publicStock } from "../../../lib/stock.mjs";

const retryAfter = makeWindow();
export const dynamic = "force-dynamic";

export function GET(request) {
  const limit = parseLimit(new URL(request.url).searchParams);
  const headers = { "Cache-Control": "no-store" };
  if (limit === null) {
    return Response.json({ error: "Invalid query" }, { status: 400, headers });
  }
  const wait = retryAfter(Date.now());
  if (wait) {
    headers["Retry-After"] = String(wait);
    return Response.json({ error: "Try later" }, { status: 429, headers });
  }
  return Response.json({ items: publicStock(limit) }, { headers });
}
