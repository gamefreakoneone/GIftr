// Shared helpers for Giftr pages.
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => (n == null ? "—" : "$" + Number(n).toFixed(2));
const giftIdFromPath = () => location.pathname.split("/").filter(Boolean)[1];

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

// Image with emoji fallback (photos live in frontend/img/; search finds in frontend/img/found/).
function imgHTML(item) {
  const emoji = esc(item.emoji || "🎁");
  if (!item.image) return emoji;
  return `${emoji}<img src="${esc(item.image)}" alt="" draggable="false" onerror="this.remove()">`;
}

// One pastel per category, used for bubbles, card backs and chips.
const CAT_TINT = {
  "Electronics": "var(--sky)", "Toys": "var(--butter)", "Skincare": "var(--pink)", "Home & Kitchen": "var(--peach)",
  "Fashion & Accessories": "var(--lilac)", "Sports": "var(--mint)", "Luggage": "var(--sage)", "Books": "var(--lavender)",
};
const tint = (cat) => CAT_TINT[cat] || "var(--pink)";

const ICON = {
  gift: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="8" width="18" height="13" rx="2"/><path d="M12 8v13M3 12h18M12 8S10.5 3 7.5 3.5 7 8 12 8zm0 0s1.5-5 4.5-4.5S17 8 12 8z"/></svg>`,
  heart: `<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 21s-7.5-4.6-9.6-9.3C1 8.4 3 4.5 6.8 4.5c2.2 0 3.6 1.3 5.2 3.2 1.6-1.9 3-3.2 5.2-3.2 3.8 0 5.8 3.9 4.4 7.2C19.5 16.4 12 21 12 21z"/></svg>`,
  x: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>`,
  undo: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 010 11H11"/></svg>`,
};

const brandHTML = `<div class="brand"><div class="logo">${ICON.gift}</div>Giftr<small>gifts they'll actually want</small></div>`;
