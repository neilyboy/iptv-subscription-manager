const state = {
  customers: [],
  subscriptions: [],
  dashboard: null,
  settings: null,
  query: '',
  tab: 'dashboard',
};

const titles = {
  dashboard: ['Dashboard', 'Renewals, connections, and expiry alerts at a glance.'],
  customers: ['People', 'Everyone whose IPTV service you manage.'],
  services: ['Services', 'Provider access, connection counts, and renewal dates.'],
  settings: ['Settings', 'Notification delivery and reminder behavior.'],
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

function escapeHtml(value = '') {
  return String(value).replace(/[&<>'"]/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
  }[char]));
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      if (Array.isArray(body.detail)) {
        detail = body.detail.map(item => item.msg || JSON.stringify(item)).join('; ');
      } else if (body.detail) {
        detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
      }
    } catch (_) {}
    if (response.status === 401) showAuth(false);
    throw new Error(detail);
  }
  if (response.status === 204) return null;
  return response.json();
}

function toast(message, type = 'success') {
  const node = document.createElement('div');
  node.className = `toast ${type}`;
  node.textContent = message;
  $('#toast-root').append(node);
  setTimeout(() => node.remove(), 4600);
}

function showAuth(setupRequired) {
  $('#app').classList.add('hidden');
  $('#auth-view').classList.remove('hidden');
  $('#auth-copy').textContent = setupRequired
    ? 'Create the administrator password for this installation.'
    : 'Sign in to manage subscriptions.';
  $('#auth-button').textContent = setupRequired ? 'Create password' : 'Sign in';
  $('#auth-password').autocomplete = setupRequired ? 'new-password' : 'current-password';
  $('#setup-token-field').classList.toggle('hidden', !setupRequired);
  $('#setup-token-help').classList.toggle('hidden', !setupRequired);
  $('#auth-setup-token').required = setupRequired;
  $('#auth-form').dataset.mode = setupRequired ? 'setup' : 'login';
  $('#auth-password').focus();
}

async function showApp() {
  $('#auth-view').classList.add('hidden');
  $('#app').classList.remove('hidden');
  await loadAll();
}

async function loadAll() {
  const [customers, subscriptions, dashboard, settings] = await Promise.all([
    api('/api/customers'),
    api('/api/subscriptions'),
    api('/api/dashboard'),
    api('/api/settings'),
  ]);
  Object.assign(state, { customers, subscriptions, dashboard, settings });
  renderAll();
}

function renderAll() {
  renderDashboard();
  renderCustomers();
  renderServices();
  renderSettings();
}

function matchesQuery(...values) {
  if (!state.query) return true;
  const query = state.query.toLowerCase();
  return values.some(value => String(value || '').toLowerCase().includes(query));
}

function expiryMeta(daysLeft, active = true) {
  if (!active) return ['Inactive', ''];
  if (daysLeft === null || daysLeft === undefined) return ['No date', ''];
  if (daysLeft < 0) return [`Expired ${Math.abs(daysLeft)}d ago`, 'bad'];
  if (daysLeft === 0) return ['Expires today', 'bad'];
  if (daysLeft <= 7) return [`${daysLeft}d left`, 'warn'];
  if (daysLeft <= 30) return [`${daysLeft}d left`, 'warn'];
  return [`${daysLeft}d left`, 'good'];
}

function renderDashboard() {
  const d = state.dashboard || {};
  const stats = [
    ['People', d.customers ?? 0, ''],
    ['Active services', d.active_subscriptions ?? 0, ''],
    ['Connections', d.connections ?? 0, ''],
    ['Expiring soon', d.expiring_30_days ?? 0, 'warn'],
    ['Expired', d.expired ?? 0, 'bad'],
  ];
  $('#stats').innerHTML = stats.map(([label, value, tone]) => `
    <div class="stat-card ${tone}"><span>${label}</span><strong>${value}</strong></div>
  `).join('');

  const upcoming = (d.upcoming || []).filter(item => matchesQuery(item.customer_name, item.service_name, item.provider));
  $('#upcoming-list').innerHTML = upcoming.length ? upcoming.map(item => {
    const [label, tone] = expiryMeta(item.days_left, item.active);
    return `
      <article class="upcoming-item">
        <div>
          <strong>${escapeHtml(item.customer_name)} · ${escapeHtml(item.service_name)}</strong>
          <small>${escapeHtml(item.provider || 'Provider not set')} · ${item.connections} connection${item.connections === 1 ? '' : 's'} · expires ${escapeHtml(item.expiry_date)}</small>
        </div>
        <span class="badge ${tone}">${label}</span>
        <button class="ghost" data-action="edit-subscription" data-id="${item.id}">Open</button>
      </article>`;
  }).join('') : '<div class="empty">No matching subscriptions need attention right now.</div>';
}

function renderCustomers() {
  const rows = state.customers.filter(c => matchesQuery(c.name, c.contact, c.notes));
  $('#customers-table').innerHTML = rows.length ? rows.map(customer => `
    <tr>
      <td data-label="Name" class="cell-main"><strong>${escapeHtml(customer.name)}</strong></td>
      <td data-label="Contact">${escapeHtml(customer.contact || '—')}</td>
      <td data-label="Services">${customer.subscription_count || 0}</td>
      <td data-label="Notes">${escapeHtml(customer.notes || '—')}</td>
      <td data-label="Actions"><div class="row-actions">
        <button class="icon-btn" title="Add service" data-action="new-subscription" data-customer="${customer.id}">＋</button>
        <button class="icon-btn" title="Edit" data-action="edit-customer" data-id="${customer.id}">Edit</button>
        <button class="icon-btn" title="Delete" data-action="delete-customer" data-id="${customer.id}">Delete</button>
      </div></td>
    </tr>`).join('') : '<tr><td colspan="5"><div class="empty">No people found. Add your first person, then attach services to them.</div></td></tr>';
}

function renderServices() {
  const rows = state.subscriptions.filter(s => matchesQuery(
    s.customer_name, s.service_name, s.provider, s.host, s.username, s.notes
  ));
  $('#services-table').innerHTML = rows.length ? rows.map(service => {
    const [label, tone] = expiryMeta(service.days_left, service.active);
    return `
    <tr>
      <td data-label="Person" class="cell-main"><strong>${escapeHtml(service.customer_name)}</strong></td>
      <td data-label="Service" class="cell-main">
        <strong>${escapeHtml(service.service_name)}</strong>
        <small>${escapeHtml(service.provider || '')}</small>
      </td>
      <td data-label="Access" class="cell-main">
        <strong>${escapeHtml(service.username || '—')}</strong>
        <small>${escapeHtml(service.host || 'No host saved')}</small>
      </td>
      <td data-label="Connections">${service.connections}</td>
      <td data-label="Expires">${escapeHtml(service.expiry_date)}</td>
      <td data-label="Status"><span class="badge ${tone}">${label}</span></td>
      <td data-label="Actions"><div class="row-actions">
        <button class="icon-btn" title="Copy password" data-action="copy-password" data-id="${service.id}">Copy</button>
        <button class="icon-btn" title="Edit" data-action="edit-subscription" data-id="${service.id}">Edit</button>
        <button class="icon-btn" title="Delete" data-action="delete-subscription" data-id="${service.id}">Delete</button>
      </div></td>
    </tr>`;
  }).join('') : '<tr><td colspan="7"><div class="empty">No services found. Add a service to start tracking expiry dates.</div></td></tr>';
}

function renderSettings() {
  if (!state.settings) return;
  $('#notifications-enabled').checked = !!state.settings.notifications_enabled;
  $('#ntfy-server').value = state.settings.ntfy_server || '';
  $('#ntfy-topic').value = state.settings.ntfy_topic || '';
  $('#ntfy-token').value = '';
  $('#ntfy-token').placeholder = state.settings.ntfy_token_configured
    ? 'Token saved — leave blank to keep it'
    : 'Optional bearer token';
  $('#reminder-time').value = state.settings.reminder_time || '09:00';
  $('#reminder-days').value = state.settings.reminder_days || '30,14,7,3,1,0';
  $('#app-url').value = state.settings.app_url || '';
}

function switchTab(tab) {
  state.tab = tab;
  $$('.nav').forEach(button => button.classList.toggle('active', button.dataset.tab === tab));
  $$('.tab').forEach(section => section.classList.toggle('active', section.id === tab));
  const [title, subtitle] = titles[tab];
  $('#page-title').textContent = title;
  $('#page-subtitle').textContent = subtitle;
}

function closeModal() {
  $('#modal-root').innerHTML = '';
}

function modalShell(title, body) {
  $('#modal-root').innerHTML = `
    <div class="modal-backdrop">
      <div class="modal" role="dialog" aria-modal="true">
        <div class="modal-head"><h2>${title}</h2><button class="close" data-action="close-modal" aria-label="Close">×</button></div>
        ${body}
      </div>
    </div>`;
}

function openCustomerModal(customer = null) {
  modalShell(customer ? 'Edit person' : 'Add person', `
    <form id="customer-form">
      <div class="form-grid">
        <label class="wide">Name<input name="name" required maxlength="120" value="${escapeHtml(customer?.name || '')}"></label>
        <label class="wide">Contact<input name="contact" placeholder="Phone, email, Discord, etc." value="${escapeHtml(customer?.contact || '')}"></label>
        <label class="wide">Notes<textarea name="notes">${escapeHtml(customer?.notes || '')}</textarea></label>
      </div>
      <div class="form-actions">
        <button class="ghost" type="button" data-action="close-modal">Cancel</button>
        <button class="primary" type="submit">${customer ? 'Save person' : 'Add person'}</button>
      </div>
    </form>`);
  $('#customer-form').addEventListener('submit', async event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.target));
    try {
      if (customer) await api(`/api/customers/${customer.id}`, { method: 'PUT', body: JSON.stringify(data) });
      else await api('/api/customers', { method: 'POST', body: JSON.stringify(data) });
      closeModal();
      toast(customer ? 'Person updated' : 'Person added');
      await loadAll();
    } catch (error) { toast(error.message, 'error'); }
  });
}

function customerOptions(selectedId) {
  return state.customers.map(customer => `
    <option value="${customer.id}" ${Number(selectedId) === customer.id ? 'selected' : ''}>${escapeHtml(customer.name)}</option>
  `).join('');
}

function datePlusDays(days) {
  const date = new Date();
  date.setDate(date.getDate() + days);
  return date.toISOString().slice(0, 10);
}

async function openSubscriptionModal(service = null, presetCustomer = null) {
  if (!state.customers.length) {
    toast('Add a person before adding a service', 'error');
    openCustomerModal();
    return;
  }
  let password = '';
  let passwordLoadFailed = false;
  if (service?.has_password) {
    try {
      password = (await api(`/api/subscriptions/${service.id}/password`)).password || '';
      passwordLoadFailed = !password;
    } catch (_) {
      passwordLoadFailed = true;
    }
  }
  modalShell(service ? 'Edit service' : 'Add service', `
    <form id="subscription-form">
      <div class="form-grid">
        <label>Person<select name="customer_id" required>${customerOptions(service?.customer_id || presetCustomer || state.customers[0].id)}</select></label>
        <label>Service name<input name="service_name" required maxlength="160" value="${escapeHtml(service?.service_name || '')}" placeholder="Premium TV"></label>
        <label>Provider<input name="provider" value="${escapeHtml(service?.provider || '')}" placeholder="Supplier or panel name"></label>
        <label>Host / portal<input name="host" value="${escapeHtml(service?.host || '')}" placeholder="http://example.com:8080"></label>
        <label>Username<input name="username" value="${escapeHtml(service?.username || '')}"></label>
        <label>Password<input name="password" type="password" autocomplete="off" value="${escapeHtml(password)}" ${passwordLoadFailed ? 'disabled' : ''}></label>
        ${passwordLoadFailed ? '<p class="muted small wide">The saved password could not be loaded, so it is disabled here and will be preserved unchanged.</p>' : ''}
        <label>Connections<input name="connections" type="number" min="1" max="100" value="${service?.connections || 1}"></label>
        <label>Cost<input name="cost" type="number" min="0" step="0.01" value="${service?.cost ?? ''}"></label>
        <label>Start date<input name="start_date" type="date" value="${escapeHtml(service?.start_date || '')}"></label>
        <label>Expiry date<input name="expiry_date" type="date" required value="${escapeHtml(service?.expiry_date || datePlusDays(30))}"></label>
        <label class="wide">Renewal URL<input name="renewal_url" type="url" value="${escapeHtml(service?.renewal_url || '')}" placeholder="Panel, invoice, or payment link"></label>
        <label class="wide">Reminder override<input name="reminder_days" value="${escapeHtml(service?.reminder_days || '')}" placeholder="Blank uses global days; example: 21,7,1,0"></label>
        <label class="wide">Notes<textarea name="notes">${escapeHtml(service?.notes || '')}</textarea></label>
        <label class="switch-row wide"><span><strong>Active</strong><small>Inactive services are hidden from reminders</small></span><input name="active" type="checkbox" ${service?.active === false ? '' : 'checked'}></label>
        <div class="verify-row wide">
          <button class="ghost" type="button" id="verify-provider-btn">Verify with provider</button>
          <span class="muted small">Checks the host's Xtream API and can fill expiry and connections for you.</span>
        </div>
        <div id="verify-result" class="verify-result wide hidden"></div>
      </div>
      <div class="form-actions">
        <button class="ghost" type="button" data-action="close-modal">Cancel</button>
        <button class="primary" type="submit">${service ? 'Save service' : 'Add service'}</button>
      </div>
    </form>`);
  const verifyBtn = $('#verify-provider-btn');
  const verifyBox = $('#verify-result');
  const formEl = $('#subscription-form');
  ['host', 'username', 'password'].forEach(name => {
    formEl.elements[name].addEventListener('input', () => verifyBox.classList.add('hidden'));
  });
  verifyBtn.addEventListener('click', async () => {
    const form = $('#subscription-form');
    const host = form.elements.host.value.trim();
    const username = form.elements.username.value.trim();
    const password = form.elements.password.value;
    if (!host || !username || !password) {
      toast('Enter host, username, and password to verify', 'error');
      return;
    }
    verifyBtn.disabled = true;
    verifyBox.classList.remove('hidden');
    verifyBox.className = 'verify-result wide';
    verifyBox.textContent = 'Contacting provider…';
    try {
      const result = await api('/api/provider/verify', { method: 'POST', body: JSON.stringify({ host, username, password }) });
      renderVerifyResult(result, form, verifyBox);
    } catch (error) {
      verifyBox.className = 'verify-result wide error';
      verifyBox.textContent = `Verification failed: ${error.message}`;
    } finally {
      verifyBtn.disabled = false;
    }
  });
  $('#subscription-form').addEventListener('submit', async event => {
    event.preventDefault();
    const form = new FormData(event.target);
    const data = Object.fromEntries(form);
    if (passwordLoadFailed) delete data.password;
    data.customer_id = Number(data.customer_id);
    data.connections = Number(data.connections || 1);
    data.cost = data.cost === '' ? null : Number(data.cost);
    data.active = form.has('active');
    try {
      let saved;
      if (service) saved = await api(`/api/subscriptions/${service.id}`, { method: 'PUT', body: JSON.stringify(data) });
      else saved = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify(data) });
      closeModal();
      toast(service ? 'Service updated' : 'Service added');
      if (saved?.verification) reportVerification(saved.verification);
      await loadAll();
    } catch (error) { toast(error.message, 'error'); }
  });
}

function renderVerifyResult(result, form, box) {
  if (!result.ok) {
    box.className = 'verify-result wide error';
    box.textContent = `Verification failed: ${result.error || 'Unknown error'}`;
    return;
  }
  box.className = 'verify-result wide success';
  const parts = [];
  if (result.insecure) parts.push('<em>plain HTTP — credentials visible on the network; prefer an https:// host when the panel supports it</em>');
  if (result.status) parts.push(`status ${escapeHtml(result.status)}`);
  if (result.expiry_date) parts.push(`expires ${escapeHtml(result.expiry_date)}`);
  if (result.max_connections !== null && result.max_connections !== undefined) {
    parts.push(`max ${result.max_connections} connection${result.max_connections === 1 ? '' : 's'}`);
  }
  if (result.active_connections !== null && result.active_connections !== undefined) parts.push(`${result.active_connections} in use`);
  if (result.is_trial) parts.push('trial account');
  box.innerHTML = `<div><strong>Verified:</strong> ${parts.join(' · ') || 'credentials accepted'}</div>
    <button class="ghost small" type="button" id="verify-apply">Apply expiry &amp; connections to form</button>`;
  $('#verify-apply').addEventListener('click', () => {
    if (result.expiry_date) form.elements.expiry_date.value = result.expiry_date;
    if (result.max_connections) form.elements.connections.value = result.max_connections;
    toast('Form updated from provider data');
  });
}

function reportVerification(verification) {
  if (!verification.ok) {
    toast(`Provider verification failed: ${verification.error || 'unknown error'} — review the saved details`, 'error');
    return;
  }
  if (verification.warnings?.length) {
    toast(`Provider mismatch: ${verification.warnings.join('; ')}`, 'error');
  } else {
    toast('Verified with provider — expiry and connections match');
  }
  if (verification.insecure) {
    toast('Note: verification used plain HTTP — use an https:// host when the panel supports it', 'error');
  }
}

async function copyPassword(id) {
  try {
    const { password } = await api(`/api/subscriptions/${id}/password`);
    if (!password) return toast('No password saved for this service', 'error');
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(password);
    } else {
      const scratch = document.createElement('textarea');
      scratch.value = password;
      scratch.style.position = 'fixed';
      scratch.style.opacity = '0';
      document.body.append(scratch);
      scratch.select();
      document.execCommand('copy');
      scratch.remove();
    }
    toast('Password copied to clipboard');
  } catch (error) { toast(error.message, 'error'); }
}

async function confirmDelete(message, callback) {
  if (confirm(message)) {
    try {
      await callback();
      await loadAll();
    } catch (error) { toast(error.message, 'error'); }
  }
}

async function saveSettings(event) {
  event.preventDefault();
  const payload = {
    notifications_enabled: $('#notifications-enabled').checked,
    ntfy_server: $('#ntfy-server').value.trim(),
    ntfy_topic: $('#ntfy-topic').value.trim(),
    reminder_time: $('#reminder-time').value,
    reminder_days: $('#reminder-days').value.trim(),
    app_url: $('#app-url').value.trim(),
  };
  const token = $('#ntfy-token').value.trim();
  if (token) payload.ntfy_token = token;
  try {
    state.settings = await api('/api/settings', { method: 'PUT', body: JSON.stringify(payload) });
    renderSettings();
    toast('Settings saved');
  } catch (error) { toast(error.message, 'error'); }
}

async function handleAction(button) {
  const action = button.dataset.action;
  const id = Number(button.dataset.id || 0);
  if (action === 'close-modal') closeModal();
  if (action === 'new-customer') openCustomerModal();
  if (action === 'edit-customer') openCustomerModal(state.customers.find(c => c.id === id));
  if (action === 'delete-customer') {
    const customer = state.customers.find(c => c.id === id);
    await confirmDelete(`Delete ${customer?.name || 'this person'} and all attached services?`, async () => {
      await api(`/api/customers/${id}`, { method: 'DELETE' });
      toast('Person deleted');
    });
  }
  if (action === 'new-subscription') await openSubscriptionModal(null, button.dataset.customer || null);
  if (action === 'edit-subscription') await openSubscriptionModal(state.subscriptions.find(s => s.id === id));
  if (action === 'delete-subscription') {
    const service = state.subscriptions.find(s => s.id === id);
    await confirmDelete(`Delete ${service?.service_name || 'this service'}?`, async () => {
      await api(`/api/subscriptions/${id}`, { method: 'DELETE' });
      toast('Service deleted');
    });
  }
  if (action === 'copy-password') await copyPassword(id);
  if (action === 'generate-topic') {
    const bytes = new Uint8Array(12);
    crypto.getRandomValues(bytes);
    $('#ntfy-topic').value = `iptv-${[...bytes].map(byte => byte.toString(16).padStart(2, '0')).join('')}`;
    toast('Random topic generated — save settings to use it');
  }
  if (action === 'test-notification') {
    try {
      await api('/api/notifications/test', { method: 'POST', body: '{}' });
      toast('Test notification sent');
    } catch (error) { toast(error.message, 'error'); }
  }
  if (action === 'run-notifications') {
    try {
      const result = await api('/api/notifications/run', { method: 'POST', body: '{}' });
      const suffix = result.skipped ? ` (${result.skipped})` : '';
      if (result.failed) {
        const firstError = result.errors?.[0] ? ` First error: ${result.errors[0]}` : '';
        toast(`Reminder check finished: ${result.sent || 0} sent, ${result.failed} failed${suffix}.${firstError}`, 'error');
      } else {
        toast(`Reminder check finished: ${result.sent || 0} sent${suffix}`);
      }
    } catch (error) { toast(error.message, 'error'); }
  }
}

function bindEvents() {
  $('#auth-form').addEventListener('submit', async event => {
    event.preventDefault();
    const mode = event.target.dataset.mode;
    const password = $('#auth-password').value;
    const payload = { password };
    if (mode === 'setup') payload.setup_token = $('#auth-setup-token').value;
    try {
      await api(mode === 'setup' ? '/api/setup' : '/api/login', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      $('#auth-password').value = '';
      await showApp();
    } catch (error) { toast(error.message, 'error'); }
  });

  $('#logout').addEventListener('click', async () => {
    await api('/api/logout', { method: 'POST', body: '{}' }).catch(() => {});
    location.reload();
  });

  $$('.nav').forEach(button => button.addEventListener('click', () => switchTab(button.dataset.tab)));
  $('#quick-add').addEventListener('click', async () => openSubscriptionModal());
  $('#global-search').addEventListener('input', event => {
    state.query = event.target.value.trim();
    renderDashboard();
    renderCustomers();
    renderServices();
  });
  $('#settings-form').addEventListener('submit', saveSettings);
  document.addEventListener('click', event => {
    if (event.target.classList?.contains('modal-backdrop')) closeModal();
    const button = event.target.closest('[data-action]');
    if (button) handleAction(button);
  });
}

async function init() {
  bindEvents();
  try {
    const status = await api('/api/auth/status');
    if (status.setup_required) showAuth(true);
    else if (status.authenticated) await showApp();
    else showAuth(false);
  } catch (error) {
    showAuth(false);
    toast(error.message, 'error');
  }
}

document.addEventListener('DOMContentLoaded', init);
