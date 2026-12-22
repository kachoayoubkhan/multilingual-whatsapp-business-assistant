"use client";
import { useState } from "react";

export default function StockList({items}) {
  const [emptyOnly, setEmptyOnly] = useState(false);
  const empty = row => Number(row.stock_quantity) === 0;
  const rows = emptyOnly ? items.filter(empty) : items;
  return <>
    <nav aria-label="Filter inventory">
      <button aria-pressed={!emptyOnly} onClick={() => setEmptyOnly(false)}>All items ({items.length})</button>
      <button aria-pressed={emptyOnly} onClick={() => setEmptyOnly(true)}>Out of stock</button>
    </nav>
    <table aria-label="Low stock">
      <thead><tr><th>Product</th><th>On hand</th><th>Reorder at</th><th>Status</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.name}>
        <th scope="row">{row.name}</th>
        <td>{Number(row.stock_quantity)} {row.unit}</td>
        <td>{Number(row.reorder_level)} {row.unit}</td>
        <td><span className={empty(row) ? "empty" : "low"}>{empty(row) ? "Out" : "Low"}</span></td>
      </tr>)}</tbody>
    </table>
  </>;
}
