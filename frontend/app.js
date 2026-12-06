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

// Image with emoji fallback (demo images are optional: drop files in frontend/img/).
function imgHTML(item) {
  const emoji = esc(item.emoji || "🎁");
  if (!item.image) return emoji;
  return `${emoji}<img src="${esc(item.image)}" alt="" onerror="this.remove()">`;
}

const brandHTML = `<div class="brand"><div class="logo">🎁</div>Giftr<small>gifts they'll actually want</small></div>`;
