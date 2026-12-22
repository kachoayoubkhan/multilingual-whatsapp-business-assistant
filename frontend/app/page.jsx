import { publicStock } from "../lib/stock.mjs";
import StockList from "./stock-list";

export default function Home() {
  return <main>
    <header><strong><span aria-hidden="true">◫</span> Business Assistant</strong><small>Read-only demo</small></header>
    <section>
      <div className="kicker">INVENTORY REVIEW</div>
      <h1>Low stock</h1>
      <p>Items at or below their reorder level in the sample shop.</p>
      <StockList items={publicStock()} />
    </section>
    <footer>Synthetic inventory only. No connection to WhatsApp or live business records.</footer>
  </main>;
}
