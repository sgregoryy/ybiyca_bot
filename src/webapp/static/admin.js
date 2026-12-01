/* Админ-панель мини-аппа. Загружается только для сотрудников; права проверяются на сервере. */
(function () {
  const root = () => document.getElementById('tab-admin');
  let perms = [], role = '', stack = [], cur = {name: 'summary', p: {}}, token = 0, plansCache = null;
  let listVersion = 0, searchTimer, actionToken = null, initialized = false;
  const has = p => perms.includes(p);
  const ROLE = {owner: '👑 Владелец', manager: '🧑‍💼 Менеджер', master: '🔧 Мастер'};
  const SECTIONS = [
    ['summary', '📊 Сводка', null], ['repairs', '🔧 Ремонты', 'repairs'], ['clients', '👥 Клиенты', 'users'],
    ['expiring', '⏳ Истекают', 'users'], ['finance', '💰 Финансы', 'finance'],
  ];

  const css = document.createElement('style');
  css.textContent = `
  .adm-chips{display:flex;gap:8px;overflow-x:auto;padding:2px 0 12px;scrollbar-width:none}
  .adm-chips::-webkit-scrollbar{display:none}
  .chip{flex:none;border:1px solid var(--line);background:var(--field);color:var(--muted);border-radius:99px;padding:8px 14px;font:600 13px Manrope,-apple-system,system-ui,sans-serif;cursor:pointer;white-space:nowrap}
  .chip.on{color:#c4ffda;border-color:rgba(102,255,155,.35);background:rgba(102,255,155,.10)}
  .kpis{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:4px}
  .kpi{background:linear-gradient(145deg,rgba(27,25,40,.94),rgba(15,15,23,.96));border:1px solid var(--line);border-radius:18px;padding:14px;cursor:default}
  .kpi[data-a]{cursor:pointer}
  .kpi .v{font-size:21px;font-weight:800;letter-spacing:-.02em}.kpi .l{color:var(--muted);font-size:12.5px;margin-top:2px}
  .bars{display:flex;align-items:flex-end;gap:3px;height:90px;margin-top:12px}
  .bars i{flex:1;background:linear-gradient(var(--green),var(--violet));border-radius:4px 4px 0 0;min-height:2px}
  .li{cursor:pointer}.li:active{transform:scale(.985)}
  .btnrow{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
  .btn.sm{width:auto;display:inline-block;padding:10px 14px;font-size:14px;margin-top:0}
  .inl{display:flex;gap:8px;align-items:stretch;margin-top:8px}.inl input,.inl select{flex:1;min-width:0}
  .inl .btn{margin-top:0;width:auto;flex:none;padding:0 16px}
  select{width:100%;background:var(--field);color:var(--text);border:1px solid var(--line);border-radius:14px;padding:13px 12px;font:inherit;font-size:16px}
  .adm-toast{position:fixed;left:50%;transform:translateX(-50%);bottom:calc(96px + var(--sab));background:#f1eefc;color:#101014;padding:10px 16px;border-radius:99px;font-weight:700;font-size:13.5px;z-index:20;max-width:90%;text-align:center}
  .adm-toast.err{background:#ff7b8a}
  .note-i{border-top:1px solid var(--line);padding:8px 0;font-size:14px}.note-i:first-child{border-top:0}
  .tg-link{color:var(--violet);text-decoration:none}
  .chip,.li,.kpi[data-a]{transition:transform 120ms ease,background 160ms ease,color 160ms ease}
  .chip:active:not(:disabled),.kpi[data-a]:active{transform:scale(.97)}
  .chip:disabled{opacity:.5;cursor:default}
  .adm-toast{animation:toast-in 180ms ease-out;overflow-wrap:anywhere}
  @keyframes toast-in{from{opacity:0;transform:translate(-50%,6px)}to{opacity:1;transform:translate(-50%,0)}}
  .adm-enter{animation:rise 180ms ease-out}
  .kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.kpi .v{overflow-wrap:anywhere}
  .chip:focus-visible,.li:focus-visible,.kpi:focus-visible{outline:2px solid var(--violet);outline-offset:2px}
  @media(max-width:360px){.kpi{padding:10px}.kpi .v{font-size:18px}.inl .btn{padding-inline:10px}.btn.sm{padding-inline:10px}}

  `;
  document.head.appendChild(css);

  const $r = s => root().querySelector(s);
  const rub = n => (Number(n) || 0).toLocaleString('ru-RU', {maximumFractionDigits:2}) + ' ₽';
  const ask = text => new Promise(res => {
    try { if (tg.showConfirm) { tg.showConfirm(text, res); return; } } catch (e) {}
    res(window.confirm(text));
  });
  function flash(msg, isErr) {
    document.querySelectorAll('.adm-toast').forEach(x => x.remove());
    const d = document.createElement('div');
    d.className = 'adm-toast' + (isErr ? ' err' : ''); d.textContent = msg; d.setAttribute('role', isErr ? 'alert' : 'status');
    document.body.appendChild(d); setTimeout(() => d.remove(), 2600);
  }
  async function act(btn, fn) {
    // Подтверждение могло завершиться после перехода в другую карточку.
    if (actionToken !== token || !btn?.isConnected) return;
    try { await fn(); haptic('impact'); }
    catch (e) { flash(e.message || 'Ошибка', true); if (e.status === 401) showAuthError(e); }
  }
  const post = (path, body) => api('/api/admin' + path, {method: 'POST', body: JSON.stringify(body || {})});
  const get = path => api('/api/admin' + path);
  const bars = d => {
    if (!d || !d.length) return '';
    const max = Math.max(...d.map(x => x.v), 1);
    return `<div class="bars">${d.map(x => `<i title="${esc(x.d)}: ${rub(x.v)}" style="height:${Math.max(x.v / max * 100, 2)}%"></i>`).join('')}</div>
      <div class="row muted" style="font-size:11px;margin-top:4px"><span>${esc(d[0].d)}</span><span>${esc(d[d.length - 1].d)}</span></div>`;
  };
  const tgLink = (id, username, label) =>
    `<a class="tg-link" href="${username ? 'https://t.me/' + esc(username) : 'tg://user?id=' + id}" target="_blank" rel="noopener">${label}</a>`;

  // ---------- навигация ----------
  function go(name, p, push) {
    clearTimeout(searchTimer); listVersion++;
    if (push) stack.push(cur);
    else stack = [];
    cur = {name, p: p || {}};
    render();
  }
  function back() {
    if (!stack.length) return false;
    clearTimeout(searchTimer); listVersion++; cur = stack.pop(); render(); return true;
  }
  const chips = () => `<div class="adm-chips">${SECTIONS.filter(s => !s[2] || has(s[2])).map(s =>
    `<button class="chip${(cur.name === s[0] || (s[0] === 'repairs' && cur.name === 'repair') || (s[0] === 'clients' && cur.name === 'client')) ? ' on' : ''}" data-a="nav" data-v="${s[0]}">${s[1]}</button>`).join('')}</div>`;

  async function render() {
    const my = ++token; clearTimeout(searchTimer); listVersion++;
    root().innerHTML = chips() + '<div id="adm-body"><div class="skeleton">Загрузка…</div></div>';
    try {
      const v = VIEWS[cur.name];
      const html = await v.shell(cur.p);
      if (my !== token) return;
      const body = $r('#adm-body'); body.innerHTML = html; body.classList.add('adm-enter');
      makeKeyboardAccessible(body);
      if (v.after) await v.after(cur.p, my);
    } catch (e) {
      if (my === token) $r('#adm-body').innerHTML = errorCard(e, 'admin-view');
      if (e.status === 401) showAuthError(e);
    }
  }

  // ---------- сводка ----------
  const VIEWS = {};
  VIEWS.summary = {
    async shell() {
      const s = await get('/summary');
      let h = `<div class="muted" style="margin-bottom:8px">${ROLE[s.role] || ''}</div>`;
      if (s.finance) {
        h += `<div class="kpis">
          <div class="kpi" data-a="nav" data-v="finance"><div class="v">${rub(s.finance.today)}</div><div class="l">сегодня</div></div>
          <div class="kpi" data-a="nav" data-v="finance"><div class="v">${rub(s.finance.week)}</div><div class="l">за 7 дней</div></div>
          <div class="kpi" data-a="nav" data-v="finance"><div class="v">${rub(s.finance.month)}</div><div class="l">за 30 дней</div></div>
          <div class="kpi"><div class="v">${s.pending_payments}</div><div class="l">оплат ждут проверки</div></div></div>
          <div class="card" style="margin-top:12px"><b>Выручка за 14 дней</b>${bars(s.chart)}</div>`;
      }
      h += '<div class="kpis" style="margin-top:12px">';
      if (s.repairs) h += `
        <div class="kpi" data-a="rep-open" data-f="new"><div class="v">${s.repairs.new}</div><div class="l">новых заявок</div></div>
        <div class="kpi" data-a="rep-open" data-f="work"><div class="v">${s.repairs.work}</div><div class="l">ремонтов в работе</div></div>
        <div class="kpi" data-a="rep-open" data-f="ready"><div class="v">${s.repairs.ready}</div><div class="l">готовы / в пути</div></div>`;
      if (s.active_subs !== undefined) h += `
        <div class="kpi"><div class="v">${s.active_subs}</div><div class="l">активных подписок</div></div>
        <div class="kpi" data-a="nav" data-v="expiring"><div class="v">${s.expiring_3}</div><div class="l">истекают за 3 дня</div></div>
        <div class="kpi"><div class="v">${s.new_users_today}</div><div class="l">новых сегодня</div></div>`;
      return h + '</div>';
    },
  };

  // ---------- ремонты ----------
  VIEWS.repairs = {
    shell: p => `<input id="rep-q" maxlength="100" placeholder="Поиск: номер, модель, имя, город" value="${esc(p.q || '')}" enterkeyhint="search">
      <div class="adm-chips" id="rep-chips" style="margin-top:10px"></div><div id="adm-list"></div>`,
    after: async p => loadRepairs(p),
  };
  async function loadRepairs(p) {
    const f = p.f || 'open', q = p.q || '';
    const list = $r('#adm-list'), chipsEl = $r('#rep-chips'); if (!list || !chipsEl) return;
    const version = ++listVersion;
    list.setAttribute('aria-busy','true');
    try {
      const r = await get(`/repairs?f=${encodeURIComponent(f)}&q=${encodeURIComponent(q)}`);
      if (version !== listVersion || !list.isConnected || cur.name !== 'repairs') return;
      chipsEl.innerHTML = q ? '' : r.filters.map(x =>
        `<button class="chip${x.key === f ? ' on' : ''}" data-a="rep-filter" data-f="${x.key}">${esc(x.title)} · ${r.counts[x.key] ?? 0}</button>`).join('');
      list.innerHTML = r.items.length ? r.items.map(x => `
        <div class="card li" data-a="repair" data-id="${x.id}">
          <div class="row"><b>#${x.id} ${esc(x.model)}${x.warranty ? ' 🛡' : ''}</b><span class="muted">${esc(x.updated)}</span></div>
          <div class="muted" style="margin-top:4px">${esc(x.status_title)}</div>
          <div class="muted">${esc(x.client)}${x.username ? ' · @' + esc(x.username) : ''} · ${esc(x.city)}${x.price ? ' · ' + rub(x.price) : ''}</div>
        </div>`).join('') : '<div class="card muted">Ничего не найдено.</div>';
      makeKeyboardAccessible(list);
    } catch (e) { if (version === listVersion && list.isConnected) list.innerHTML = errorCard(e, 'admin-view'); }
    finally { if (version === listVersion) list.removeAttribute('aria-busy'); }
  }

  function repairHtml(r) {
    const notes = r.notes.length ? r.notes.map(n => `<div class="note-i"><span class="muted">${esc(n.at)}</span> ${esc(n.text)}</div>`).join('')
      : '<div class="muted">Заметок пока нет.</div>';
    return `
    <div class="card">
      <div class="row"><h3>#${r.id} ${esc(r.model)}</h3><span class="muted">${esc(r.updated)}</span></div>
      <div style="margin:4px 0 8px">${esc(r.status_title)}</div>
      <div class="muted">👤 ${tgLink(r.tg_user_id, r.username, esc(r.client || 'клиент'))}${r.username ? ' · @' + esc(r.username) : ''}</div>
      <div class="muted">🏙 ${esc(r.city)}${r.contact ? ' · 📞 ' + esc(r.contact) : ''}</div>
      <div style="margin-top:8px">🛠 ${esc(r.problem)}</div>
    </div>
    <div class="card"><b>Статус</b> <span class="muted">(клиент получит уведомление)</span>
      <div class="inl"><select id="r-status">${r.statuses.map(s => `<option value="${s.code}"${s.code === r.status ? ' selected' : ''}>${esc(s.title)}</option>`).join('')}</select>
      <button class="btn" data-a="r-status" data-id="${r.id}">Сменить</button></div></div>
    <div class="card"><b>Стоимость</b> <span class="muted">${r.price ? '· сейчас ' + rub(r.price) : ''}</span>
      <div class="inl"><input id="r-price" inputmode="decimal" placeholder="Сумма, ₽"><button class="btn" data-a="r-price" data-id="${r.id}">Сохранить</button></div>
      <div class="muted" style="margin-top:6px">Статус станет «Согласование», клиент увидит сумму.</div></div>
    <div class="card"><b>Трек обратно</b> <span class="muted">${r.track_out ? '· ' + esc(r.track_out) : ''}</span>
      <div class="inl"><input id="r-track" maxlength="60" placeholder="Трек-номер СДЭК"><button class="btn" data-a="r-track" data-id="${r.id}">Сохранить</button></div></div>
    <div class="card"><b>🛡 Гарантия</b> <span class="muted">${r.warranty_until ? '· до ' + esc(r.warranty_until) : '· не задана'}</span>
      <div class="btnrow">${[14, 30, 90, 180].map(d => `<button class="chip" data-a="r-war" data-id="${r.id}" data-d="${d}">${d} дн.</button>`).join('')}
      ${r.warranty_until ? `<button class="chip" data-a="r-war" data-id="${r.id}" data-d="0">Убрать</button>` : ''}</div></div>
    <div class="card"><b>📝 Заметки</b> <span class="muted">(клиент не видит)</span>
      <div style="margin-top:6px">${notes}</div>
      <textarea id="r-note" maxlength="1500" placeholder="Что меняли, какая деталь…" style="min-height:70px;margin-top:8px"></textarea>
      <button class="btn" data-a="r-note" data-id="${r.id}">Добавить заметку</button></div>`;
  }
  VIEWS.repair = {
    async shell(p) { return repairHtml(await get('/repairs/' + p.id)); },
  };

  // ---------- клиенты ----------
  VIEWS.clients = {
    shell: p => `<input id="cl-q" maxlength="100" placeholder="@username, ID или имя (от 2 символов)" value="${esc(p.q || '')}" enterkeyhint="search">
      <div id="adm-list" style="margin-top:10px"><div class="card muted">Начните вводить имя, @username или Telegram ID клиента.</div></div>`,
    after: async p => { if ((p.q || '').trim().length >= 2) loadClients(p); },
  };
  async function loadClients(p) {
    const list = $r('#adm-list'); if (!list) return;
    const q = (p.q || '').trim(), version = ++listVersion;
    if (q.length < 2) { list.innerHTML = '<div class="card muted">Начните вводить имя, @username или Telegram ID клиента.</div>'; return; }
    try {
      const r = await get('/clients?q=' + encodeURIComponent(q));
      if (version !== listVersion || !list.isConnected || cur.name !== 'clients') return;
      list.innerHTML = r.items.length ? r.items.map(u => `
        <div class="card li" data-a="client" data-id="${u.tg_id}"><b>${esc(u.name || u.tg_id)}</b>
        <div class="muted">${u.username ? '@' + esc(u.username) + ' · ' : ''}ID ${u.tg_id}</div></div>`).join('') : '<div class="card muted">Никого не найдено.</div>';
      makeKeyboardAccessible(list);
    } catch (e) { if (version === listVersion && list.isConnected) list.innerHTML = errorCard(e, 'admin-view'); }
  }

  function clientHtml(c, plans) {
    const sub = c.sub;
    const subLine = !sub ? '➖ Подписки не было'
      : sub.active ? `✅ <b>${esc(sub.plan)}</b> до ${esc(sub.end)} <span class="muted">(ещё ${sub.days_left} ${plural(sub.days_left, 'день', 'дня', 'дней')})</span>`
      : `⌛ «${esc(sub.plan)}» закончилась ${esc(sub.end)}`;
    const list = (title, items) => items.length ? `<div class="card"><b>${title}</b>${items.join('')}</div>` : '';
    return `
    <div class="card"><h3>${esc(c.name || c.tg_id)}</h3>
      <div class="muted">${tgLink(c.tg_id, c.username, c.username ? '@' + esc(c.username) : 'написать')} · ID ${c.tg_id} · с ${esc(c.since)}</div>
      <div style="margin-top:10px">${subLine}</div>
      ${c.blocked ? `<div style="color:var(--red);margin-top:8px">⛔ Доступ заблокирован${c.blocked_until ? ' до ' + esc(c.blocked_until) : ' навсегда'}</div>` : ''}
      ${c.muted ? `<div style="color:var(--red);margin-top:6px">🔕 Мут до ${esc(c.muted_until)}</div>` : ''}
      <div class="muted" style="margin-top:6px">💰 Всего оплатил: <b style="color:var(--text)">${rub(c.total_rub)}</b></div></div>
    <div class="card"><b>Управление подпиской</b>
      ${sub && sub.active ? `<div class="btnrow">${[7, 30, 90].map(d => `<button class="chip" data-a="c-ext" data-id="${c.tg_id}" data-d="${d}">+${d} дн.</button>`).join('')}</div>
      <div class="inl"><input id="c-days" inputmode="numeric" placeholder="Своё число дней"><button class="btn" data-a="c-ext-own" data-id="${c.tg_id}">Продлить</button></div>` : ''}
      <div class="inl"><select id="c-plan">${plans.map(p => `<option value="${p.id}">${esc(p.name)} · ${rub(p.price)} · ${p.days} дн.</option>`).join('')}</select>
      <button class="btn" data-a="c-grant" data-id="${c.tg_id}">🎁 Выдать</button></div>
      <div class="inl"><input id="c-gift-days" inputmode="numeric" placeholder="На сколько дней (пусто = по тарифу)"></div>
      ${sub && sub.active ? `<div class="card" style="margin-top:12px"><b>Сменить тариф без отзыва доступа</b>
        <div class="muted">Работает только для тарифов одного канала.</div>
        <div class="inl"><select id="c-switch-plan">${plans.map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join('')}</select>
        <button class="btn" data-a="c-switch" data-id="${c.tg_id}">Сменить</button></div>
        <label class="muted"><input type="checkbox" id="c-keep-end" checked> Сохранить действующий срок подписки</label></div>
        <button class="btn ghost" style="margin-top:12px;color:var(--red)" data-a="c-revoke" data-id="${c.tg_id}">⛔️ Отозвать подписку</button>` : ''}</div>
    ${role === 'owner' ? `<div class="card"><b>Ограничения клиента</b>
      <div class="inl"><input id="c-block-days" type="number" min="1" max="3650" placeholder="Дней (пусто = навсегда)"></div>
      <input id="c-block-reason" maxlength="500" placeholder="Причина блокировки (необязательно)" style="width:100%;margin-top:8px">
      <div class="btnrow">${c.blocked ? `<button class="btn sm" data-a="c-unblock" data-id="${c.tg_id}">Разблокировать</button>` : `<button class="btn sm ghost" data-a="c-block" data-id="${c.tg_id}">Заблокировать</button>`}</div>
      <div class="inl"><input id="c-mute-days" type="number" min="1" max="3650" placeholder="Мут на N дней"></div>
      <div class="btnrow">${c.muted ? `<button class="btn sm" data-a="c-unmute" data-id="${c.tg_id}">Снять мут</button>` : `<button class="btn sm ghost" data-a="c-mute" data-id="${c.tg_id}">Мут</button>`}</div>
      <div class="muted">Мут ограничивает сообщения боту, не блокируя действующую подписку или канал.</div></div>` : ''}
    ${list('💳 Последние оплаты', c.payments.map(p => `<div class="row" style="padding:5px 0"><span class="muted">${esc(p.d)}</span><span>${p.amount} ${esc(p.cur)}</span></div>`))}
    ${list('🧩 Услуги', c.orders.map(o => `<div class="row" style="padding:5px 0"><span>${esc(o.name)}</span><span class="muted">${esc(o.d)} · ${rub(o.amount)}</span></div>`))}
    ${list('🔧 Ремонты', c.repairs.map(r => `<div class="li row" data-a="repair" data-id="${r.id}" data-push="1" style="padding:7px 0"><span>#${r.id} ${esc(r.model)}</span><span class="muted">${esc(r.status_title)}</span></div>`))}`;
  }
  VIEWS.client = {
    async shell(p) {
      plansCache = (await get('/plans')).items;
      return clientHtml(await get('/clients/' + p.id), plansCache);
    },
  };

  // ---------- истекающие ----------
  VIEWS.expiring = {
    shell: p => `<div class="adm-chips">${[1, 3, 7, 14].map(d =>
      `<button class="chip${(p.days || 3) === d ? ' on' : ''}" data-a="exp-days" data-d="${d}">${d} ${plural(d, 'день', 'дня', 'дней')}</button>`).join('')}</div><div id="adm-list"></div>`,
    after: async p => {
      const list = $r('#adm-list'); if (!list) return;
      const version = ++listVersion;
      try {
        const r = await get('/expiring?days=' + (p.days || 3));
        if (version !== listVersion || !list.isConnected || cur.name !== 'expiring') return;
        list.innerHTML = (r.items.length ? `<div class="muted" style="margin-bottom:8px">Заканчиваются: ${r.items.length}</div>` +
          r.items.map(u => `<div class="card"><div class="row"><b>${esc(u.name)}</b><span class="muted">до ${esc(u.end)}</span></div>
            <div class="muted">${esc(u.plan)} · осталось ${u.days_left} ${plural(u.days_left, 'день', 'дня', 'дней')}</div>
            <div class="btnrow"><button class="btn sm" data-a="exp-remind" data-id="${u.tg_id}">📩 Напомнить</button>
            <button class="btn sm ghost" data-a="client" data-id="${u.tg_id}" data-push="1">Карточка</button></div></div>`).join('') +
          `<button class="btn" data-a="exp-all">📩 Напомнить всем (${r.items.length})</button>`
          : '<div class="card muted">Никого, всё спокойно 👍</div>');
        list._items = r.items;
      } catch (e) { if (version === listVersion && list.isConnected) list.innerHTML = errorCard(e, 'admin-view'); }
    },
  };

  // ---------- финансы ----------
  VIEWS.finance = {
    async shell() {
      const f = await get('/finance'), s = f.summary;
      return `<div class="kpis">
        <div class="kpi"><div class="v">${rub(s.today)}</div><div class="l">сегодня</div></div>
        <div class="kpi"><div class="v">${rub(s.week)}</div><div class="l">7 дней</div></div>
        <div class="kpi"><div class="v">${rub(s.month)}</div><div class="l">30 дней · ${s.count_month} платежей</div></div>
        <div class="kpi"><div class="v">${rub(s.all)}</div><div class="l">всего</div></div></div>
        <div class="card" style="margin-top:12px"><b>Выручка за 30 дней</b>${bars(f.chart)}
          <div class="muted" style="margin-top:8px">Подписки ${rub(s.subs_month)} · услуги ${rub(s.svc_month)}</div></div>
        ${f.by_method.length ? `<div class="card"><b>По способам оплаты (30 дн.)</b>${f.by_method.map(m => `<div class="row" style="padding:5px 0"><span>${esc(m.name)}</span><span>${rub(m.v)}</span></div>`).join('')}</div>` : ''}
        <div class="card"><b>Последние платежи</b>${f.rows.map(r => `<div style="padding:7px 0;border-top:1px solid var(--line)">
          <div class="row"><span>${esc(r.kind)}: ${esc(r.title)}</span><b>${r.amount} ${esc(r.cur)}</b></div>
          <div class="muted" style="font-size:13px">${esc(r.d)} · ${esc(r.user)}</div></div>`).join('') || '<div class="muted">Платежей пока нет.</div>'}</div>
        <div class="muted" style="font-size:12.5px">CSV для бухгалтерии: в боте «💰 Финансы».</div>`;
    },
  };

  // ---------- действия ----------
  const showRepair = r => { if (actionToken === token && cur.name === 'repair' && String(r.id) === String(cur.p.id)) $r('#adm-body').innerHTML = repairHtml(r); };
  const showClient = c => { if (actionToken === token && cur.name === 'client' && String(c.tg_id) === String(cur.p.id)) { $r('#adm-body').innerHTML = clientHtml(c, plansCache || []); makeKeyboardAccessible($r('#adm-body')); } };
  const NAV = new Set(['nav','rep-open','rep-filter','repair','client','exp-days']);
  function makeKeyboardAccessible(parent) {
    parent.querySelectorAll('div[data-a]').forEach(x => { x.setAttribute('role','button'); x.tabIndex = 0; });
  }
  async function onClick(e) {
    const retry = e.target.closest('[data-retry="admin-view"]');
    if (retry) { e.stopPropagation(); render(); return; }
    const el = e.target.closest('[data-a]');
    if (!el || !root().contains(el) || el.disabled) return;
    const a = el.dataset.a, id = el.dataset.id, d = el.dataset.d;
    if (NAV.has(a)) { await handleAction(el, a, id, d); return; }
    if (actionToken !== null) { flash('Дождитесь завершения предыдущего действия', true); return; }
    actionToken = token;
    const buttons = [...root().querySelectorAll('button[data-a]')].filter(x => !NAV.has(x.dataset.a) && !x.disabled);
    buttons.forEach(x => x.disabled = true);
    try { await handleAction(el, a, id, d); }
    catch(e) { flash(e.message || 'Ошибка', true); }
    finally { actionToken = null; buttons.forEach(x => { if (x.isConnected && !x.dataset.sent) x.disabled = false; }); }
  }
  async function handleAction(el, a, id, d) {
    switch (a) {
      case 'nav': haptic(); go(el.dataset.v, {}, false); break;
      case 'rep-open': haptic(); go('repairs', {f: el.dataset.f}, false); break;
      case 'rep-filter': clearTimeout(searchTimer); cur.p = {f: el.dataset.f}; if ($r('#rep-q')) $r('#rep-q').value = ''; haptic(); loadRepairs(cur.p); break;
      case 'repair': haptic(); go('repair', {id}, true); try { tg.BackButton.show(); } catch (_) {} break;
      case 'client': haptic(); go('client', {id}, true); break;
      case 'exp-days': haptic(); go('expiring', {days: +d}, false); break;

      case 'r-status': {
        const status = $r('#r-status').value;
        if (!await ask('Сменить статус? Клиент получит уведомление.')) return;
        await act(el, async () => { showRepair(await post(`/repairs/${id}/status`, {status})); flash('Статус изменён'); });
        break;
      }
      case 'r-price': {
        const raw = ($r('#r-price').value || '').trim().replace(',', '.');
        const price = /^\d+(?:\.\d+)?$/.test(raw) ? Number(raw) : NaN;
        if (!Number.isFinite(price) || price < 0 || price > 10000000) return flash('Введите сумму', true);
        if (!await ask(`Сохранить стоимость ${rub(price)}? Клиент получит уведомление.`)) return;
        await act(el, async () => { showRepair(await post(`/repairs/${id}/price`, {price})); flash('Стоимость сохранена'); });
        break;
      }
      case 'r-track': {
        const track = ($r('#r-track').value || '').trim();
        if (!track) return flash('Введите трек-номер', true);
        if (!await ask('Сохранить трек? Статус станет «Отправлен», клиент получит уведомление.')) return;
        await act(el, async () => { showRepair(await post(`/repairs/${id}/track`, {track})); flash('Трек сохранён'); });
        break;
      }
      case 'r-war': if (+d === 0 && !await ask('Снять гарантию с ремонта?')) return; await act(el, async () => { showRepair(await post(`/repairs/${id}/warranty`, {days: +d})); flash(+d ? 'Гарантия сохранена' : 'Гарантия снята'); }); break;
      case 'r-note': {
        const text = ($r('#r-note').value || '').trim();
        if (text.length < 2) return flash('Напишите заметку', true);
        await act(el, async () => { showRepair(await post(`/repairs/${id}/note`, {text})); flash('Заметка добавлена'); });
        break;
      }

      case 'c-ext': if (!await ask(`Продлить подписку на ${d} дней?`)) return; await act(el, async () => { showClient(await post(`/clients/${id}/extend`, {days: +d})); flash(`Продлено на ${d} дн.`); }); break;
      case 'c-ext-own': {
        const raw = $r('#c-days').value.trim();
        const days = /^\d+$/.test(raw) ? Number(raw) : NaN;
        if (!Number.isInteger(days) || days < 1 || days > 3650) return flash('Введите целое число от 1 до 3650', true);
        if (!await ask(`Продлить подписку на ${days} дней?`)) return;
        await act(el, async () => { showClient(await post(`/clients/${id}/extend`, {days})); flash(`Продлено на ${days} дн.`); });
        break;
      }
      case 'c-grant': {
        const plan_id = +$r('#c-plan').value;
        const raw = ($r('#c-gift-days').value || '').trim();
        const days = raw ? (/^\d+$/.test(raw) ? Number(raw) : NaN) : null;
        if (!plan_id) return flash('Нет доступных тарифов', true);
        if (raw && !(Number.isInteger(days) && days >= 1 && days <= 3650)) return flash('Дней должно быть от 1 до 3650', true);
        if (!await ask(`Выдать этот тариф бесплатно${days ? ' на ' + days + ' дн.' : ' (срок по тарифу)'}? Клиент получит уведомление со ссылкой на канал.`)) return;
        await act(el, async () => { showClient(await post(`/clients/${id}/grant`, {plan_id, days})); flash('Тариф выдан'); });
        break;
      }
      case 'c-switch': {
        const plan_id = +$r('#c-switch-plan').value;
        if (!plan_id) return flash('Нет доступных тарифов', true);
        const preserve_until = !!$r('#c-keep-end').checked;
        if (!await ask('Сменить тариф клиента? Новые списания не производятся.')) return;
        await act(el, async () => { showClient(await post(`/clients/${id}/switch`, {plan_id, preserve_until})); flash('Тариф изменён'); });
        break;
      }
      case 'c-block': {
        const raw = ($r('#c-block-days').value || '').trim();
        const days = raw ? Number(raw) : null;
        if (raw && (!Number.isInteger(days) || days < 1 || days > 3650)) return flash('Укажите от 1 до 3650 дней', true);
        const reason = ($r('#c-block-reason').value || '').trim();
        if (!await ask('Заблокировать доступ клиента к боту и приложению?')) return;
        await act(el, async () => { showClient(await post(`/clients/${id}/block`, {days, reason})); flash('Клиент заблокирован'); });
        break;
      }
      case 'c-unblock': {
        if (!await ask('Разблокировать клиента?')) return;
        await act(el, async () => { showClient(await post(`/clients/${id}/unblock`)); flash('Доступ восстановлен'); }); break;
      }
      case 'c-mute': {
        const days = Number(($r('#c-mute-days').value || '').trim());
        if (!Number.isInteger(days) || days < 1 || days > 3650) return flash('Укажите от 1 до 3650 дней', true);
        if (!await ask(`Ограничить сообщения на ${days} дней?`)) return;
        await act(el, async () => { showClient(await post(`/clients/${id}/mute`, {days})); flash('Мут включён'); }); break;
      }
      case 'c-unmute': {
        await act(el, async () => { showClient(await post(`/clients/${id}/unmute`)); flash('Мут снят'); }); break;
      }

      case 'c-revoke':
        if (!await ask('Отозвать подписку? Клиент будет удалён из канала.')) return;
        await act(el, async () => { const r = await post(`/clients/${id}/revoke`); showClient(r); r.warning ? flash(r.warning, true) : flash('Подписка отозвана'); });
        break;

      case 'exp-remind': await act(el, async () => { await post(`/expiring/${id}/remind`); el.textContent = '✅ Отправлено'; el.dataset.sent = '1'; el.disabled = true; }); break;
      case 'exp-all': {
        const list = $r('#adm-list');
        const sentIds = new Set([...list.querySelectorAll('[data-sent]')].map(b => String(b.dataset.id)));
        const items = (list._items || []).filter(u => !sentIds.has(String(u.tg_id)));
        if (!items.length || !await ask(`Отправить напоминание ${items.length} клиентам?`)) return;
        await act(el, async () => {
          let ok = 0;
          for (const u of items) {
            if (actionToken !== token) break;
            try { await post(`/expiring/${u.tg_id}/remind`); ok++; const b = list.querySelector(`[data-a="exp-remind"][data-id="${u.tg_id}"]`); if (b) { b.dataset.sent = '1'; b.disabled = true; b.textContent = '✅ Отправлено'; } } catch (_) {}
            await new Promise(r => setTimeout(r, 80));
          }
          flash(`Отправлено: ${ok} из ${items.length}`);
        });
        break;
      }
    }
  }

  function onInput(e) {
    const t = e.target;
    if (t.id !== 'rep-q' && t.id !== 'cl-q') return;
    clearTimeout(searchTimer); listVersion++;
    const my = token;
    searchTimer = setTimeout(() => {
      if (my !== token || !t.isConnected) return;
      if (t.id === 'rep-q') { cur.p = {f: (cur.p && cur.p.f) || 'open', q: t.value.trim()}; loadRepairs(cur.p); }
      else { cur.p = {q: t.value}; loadClients(cur.p); }
    }, 350);
  }

  window.AdminApp = {
    init(info) {
      const next = info.perms || [];
      const changed = role !== info.role || JSON.stringify(perms) !== JSON.stringify(next);
      perms = next; role = info.role || '';
      if (!initialized) {
        initialized = true;
        root().addEventListener('click', onClick);
        root().addEventListener('input', onInput);
        root().addEventListener('keydown', e => {
          const el = e.target.closest('div[data-a]');
          if (el && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); el.click(); }
        });
      }
      if (changed) { this.resetView(); if (currentTab === 'admin') this.open(); }
    },
    resetView() { token++; listVersion++; clearTimeout(searchTimer); stack = []; cur = {name:'summary',p:{}}; plansCache = null; delete root().dataset.ready; root().innerHTML = ''; },
    reset() { perms = []; role = ''; this.resetView(); },
    close() { token++; listVersion++; clearTimeout(searchTimer); },
    open() { if (!root().dataset.ready) { root().dataset.ready = '1'; go('summary', {}, false); } else render(); },
    back,
  };
})();
