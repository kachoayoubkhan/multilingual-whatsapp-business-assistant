import "server-only";
import { exportRows } from "../../../lib/stock.mjs";

export const dynamic = "force-dynamic";

export function GET(request) {
  const headers = { "Cache-Control": "private, no-store" };
  const rows = exportRows(request.headers.get("authorization"), process.env.STOCK_KEY);
  if (!rows) {
    headers["WWW-Authenticate"] = "Bearer";
    return Response.json({ error: "Unauthorized" }, { status: 401, headers });
  }
  return Response.json({ items: rows }, { headers });
}
