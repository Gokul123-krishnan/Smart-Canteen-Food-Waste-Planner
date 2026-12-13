/* Global frontend utilities for Smart Canteen Food Waste Planner */

function getCsrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.getAttribute('content') : '';
}

function showLoader(show = true) {
  const el = document.getElementById('globalLoader');
  if (!el) return;
  if (show) el.classList.add('show');
  else el.classList.remove('show');
}

function showAlert(message, type = 'info') {
  const host = document.getElementById('globalAlertHost');
  if (!host) return;
  const id = 'alert_' + Date.now();
  const wrapper = document.createElement('div');
  wrapper.innerHTML = `
    <div id="${id}" class="alert alert-${type} alert-dismissible fade show shadow-sm" role="alert">
      <div>${escapeHtml(String(message))}</div>
      <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
    </div>
  `;
  host.prepend(wrapper.firstElementChild);
  setTimeout(() => {
    const node = document.getElementById(id);
    if (node) node.remove();
  }, 7000);
}

function escapeHtml(str) {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}

async function apiFetch(url, options = {}) {
  const opts = { ...options };
  opts.headers = { ...(options.headers || {}) };
  if (opts.method && opts.method.toUpperCase() !== 'GET') {
    opts.headers['X-CSRFToken'] = getCsrfToken();
    if (!(opts.body instanceof FormData) && !opts.headers['Content-Type']) {
      opts.headers['Content-Type'] = 'application/json';
    }
  }
  showLoader(true);
  try {
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.error || data.message || `Request failed (${resp.status})`);
      err.status = resp.status;
      err.payload = data;
      throw err;
    }
    return data;
  } finally {
    showLoader(false);
  }
}

function toggleSidebar() {
  const sb = document.getElementById('appSidebar');
  if (sb) sb.classList.toggle('open');
}

function sourceBadge(src) {
  if (src === 'manual_approved') return '<span class="badge badge-manual">Manual Approved</span>';
  if (src === 'spot_count_observed') return '<span class="badge badge-spot">Spot Count Observed</span>';
  return '<span class="badge badge-synthetic">Synthetic Labelled</span>';
}
