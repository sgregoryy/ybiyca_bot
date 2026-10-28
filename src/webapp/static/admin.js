/* Админ-панель мини-аппа. Загружается только для сотрудников; права проверяются на сервере. */
(function () {
  const root = () => document.getElementById('tab-admin');
  let perms = [], role = '', stack = [], cur = {name: 'summary', p: {}}, token = 0, plansCache = null;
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
  `;
  document.head.appendChild(css);

  const $r = s => root().querySelector(s);
  const rub = n => Math.round(Number(n) || 0).toLocaleString('ru-RU') + ' ₽';
  const ask = text => new Promise(res => {
    try { if (tg.showConfirm) { tg.showConfirm(text, res); return; } } catch (e) {}
    res(window.confirm(text));
  });
  function flash(msg, isErr) {
    document.querySelectorAll('.adm-toast').forEach(x => x.remove());
    const d = document.createElement('div');
    d.className = 'adm-toast' + (isErr ? ' err' : ''); d.textContent = msg;
    document.body.appendChild(d); setTimeout(() => d.remove(), 2600);
  }
  async function act(btn, fn) {
    if (btn) btn.disabled = true;
    try { await fn(); haptic('impact'); } catch (e) { flash(e.message || 'Ошибка', true); }
    finally { if (btn) btn.disabled = false; }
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
    if (push) stack.push(cur);
    else stack = [];
    cur = {name, p: p || {}};
    render();
  }
  function back() {
    if (!stack.length) return false;
    cur = stack.pop(); render(); return true;
  }
  const chips = () => `<div class="adm-chips">${SECTIONS.filter(s => !s[2] || has(s[2])).map(s =>
    `<button class="chip${(cur.name === s[0] || (s[0] === 'repairs' && cur.name === 'repair') || (s[0] === 'clients' && cur.name === 'client')) ? ' on' : ''}" data-a="nav" data-v="${s[0]}">${s[1]}</button>`).join('')}</div>`;

  async function render() {
    const my = ++token;
    root().innerHTML = chips() + '<div id="adm-body"><div class="skeleton">Загрузка…</div></div>';
    try {
      const v = VIEWS[cur.name];
      const html = await v.shell(cur.p);
      if (my !== token) return;
      $r('#adm-body').innerHTML = html;
      if (v.after) await v.after(cur.p, my);
    } catch (e) {
      if (my === token) $r('#adm-body').innerHTML = errorCard(e, null);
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
    shell: p => `<input id="rep-q" placeholder="Поиск: номер, модель, имя, город" value="${esc(p.q || '')}" enterkeyhint="search">
      <div class="adm-chips" id="rep-chips" style="margin-top:10px"></div><div id="adm-list"></div>`,
    after: async p => loadRepairs(p),
  };
  async function loadRepairs(p) {
    const f = p.f || 'open', q = p.q || '';
    const list = $r('#adm-list'); if (!list) return;
    try {
      const r = await get(`/repairs?f=${encodeURIComponent(f)}&q=${encodeURIComponent(q)}`);
      if (!$r('#rep-chips')) return;
      $r('#rep-chips').innerHTML = q ? '' : r.filters.map(x =>
        `<button class="chip${x.key === f ? ' on' : ''}" data-a="rep-filter" data-f="${x.key}">${esc(x.title)} · ${r.counts[x.key] ?? 0}</button>`).join('');
      list.innerHTML = r.items.length ? r.items.map(x => `
        <div class="card li" data-a="repair" data-id="${x.id}">
          <div class="row"><b>#${x.id} ${esc(x.model)}${x.warranty ? ' 🛡' : ''}</b><span class="muted">${esc(x.updated)}</span></div>
          <div class="muted" style="margin-top:4px">${esc(x.status_title)}</div>
          <div class="muted">${esc(x.client)}${x.username ? ' · @' + esc(x.username) : ''} · ${esc(x.city)}${x.price ? ' · ' + rub(x.price) : ''}</div>
        </div>`).join('') : '<div class="card muted">Ничего не найдено.</div>';
    } catch (e) { list.innerHTML = errorCard(e, null); }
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
      <div class="inl"><input id="r-track" placeholder="Трек-номер СДЭК"><button class="btn" data-a="r-track" data-id="${r.id}">Сохранить</button></div></div>
    <div class="card"><b>🛡 Гарантия</b> <span class="muted">${r.warranty_until ? '· до ' + esc(r.warranty_until) : '· не задана'}</span>
      <div class="btnrow">${[14, 30, 90, 180].map(d => `<button class="chip" data-a="r-war" data-id="${r.id}" data-d="${d}">${d} дн.</button>`).join('')}
      ${r.warranty_until ? `<button class="chip" data-a="r-war" data-id="${r.id}" data-d="0">Убрать</button>` : ''}</div></div>
    <div class="card"><b>📝 Заметки</b> <span class="muted">(клиент не видит)</span>
      <div style="margin-top:6px">${notes}</div>
      <textarea id="r-note" placeholder="Что меняли, какая деталь…" style="min-height:70px;margin-top:8px"></textarea>
      <button class="btn" data-a="r-note" data-id="${r.id}">Добавить заметку</button></div>`;
  }
  VIEWS.repair = {
    async shell(p) { return repairHtml(await get('/repairs/' + p.id)); },
  };

  // ---------- клиенты ----------
  VIEWS.clients = {
    shell: p => `<input id="cl-q" placeholder="@username, ID или имя (от 2 символов)" value="${esc(p.q || '')}" enterkeyhint="search">
      <div id="adm-list" style="margin-top:10px"><div class="card muted">Начните вводить имя, @username или Telegram ID клиента.</div></div>`,
    after: async p => { if ((p.q || '').trim().length >= 2) loadClients(p); },
  };
  async function loadClients(p) {
    const list = $r('#adm-list'); if (!list) return;
    const q = (p.q || '').trim();
    if (q.length < 2) { list.innerHTML = '<div class="card muted">Начните вводить имя, @username или Telegram ID клиента.</div>'; return; }
    try {
      const r = await get('/clients?q=' + encodeURIComponent(q));
      list.innerHTML = r.items.length ? r.items.map(u => `
        <div class="card li" data-a="client" data-id="${u.tg_id}"><b>${esc(u.name || u.tg_id)}</b>
        <div class="muted">${u.username ? '@' + esc(u.username) + ' · ' : ''}ID ${u.tg_id}</div></div>`).join('') : '<div class="card muted">Никого не найдено.</div>';
    } catch (e) { list.innerHTML = errorCard(e, null); }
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
      <div class="muted" style="margin-top:6px">💰 Всего оплатил: <b style="color:var(--text)">${rub(c.total_rub)}</b></div></div>
    <div class="card"><b>Управление подпиской</b>
      ${sub && sub.active ? `<div class="btnrow">${[7, 30, 90].map(d => `<button class="chip" data-a="c-ext" data-id="${c.tg_id}" data-d="${d}">+${d} дн.</button>`).join('')}</div>
      <div class="inl"><input id="c-days" inputmode="numeric" placeholder="Своё число дней"><button class="btn" data-a="c-ext-own" data-id="${c.tg_id}">Продлить</button></div>` : ''}
      <div class="inl"><select id="c-plan">${plans.map(p => `<option value="${p.id}">${esc(p.name)} · ${rub(p.price)} · ${p.days} дн.</option>`).join('')}</select>
      <button class="btn" data-a="c-grant" data-id="${c.tg_id}">🎁 Выдать</button></div>
      ${sub && sub.active ? `<button class="btn ghost" style="margin-top:12px;color:var(--red)" data-a="c-revoke" data-id="${c.tg_id}">⛔️ Отозвать подписку</button>` : ''}</div>
    ${list('💳 Последние оплаты', c.payments.map(p => `<div class="row" style="padding:5px 0"><span class="muted">${esc(p.d)}</span><span>${p.amount} ${esc(p.cur)}</span></div>`))}
    ${list('🧩 Услуги', c.orders.map(o => `<div class="row" style="padding:5px 0"><span>${esc(o.name)}</span><span class="muted">${esc(o.d)} · ${rub(o.amount)}</span></div>`))}
    ${list('🔧 Ремонты', c.repairs.map(r => `<div class="li row" data-a="repair" data-id="${r.id}" data-push="1" style="padding:7px 0"><span>#${r.id} ${esc(r.model)}</span><span class="muted">${esc(r.status_title)}</span></div>`))}`;
  }
  VIEWS.client = {
    async shell(p) {
      if (!plansCache) plansCache = (await get('/plans')).items;
      return clientHtml(await get('/clients/' + p.id), plansCache);
    },
  };

  // ---------- истекающие ----------
  VIEWS.expiring = {
    shell: p => `<div class="adm-chips">${[1, 3, 7, 14].map(d =>
      `<button class="chip${(p.days || 3) === d ? ' on' : ''}" data-a="exp-days" data-d="${d}">${d} ${plural(d, 'день', 'дня', 'дней')}</button>`).join('')}</div><div id="adm-list"></div>`,
    after: async p => {
      const list = $r('#adm-list'); if (!list) return;
      try {
        const r = await get('/expiring?days=' + (p.days || 3));
        list.innerHTML = (r.items.length ? `<div class="muted" style="margin-bottom:8px">Заканчиваются: ${r.items.length}</div>` +
          r.items.map(u => `<div class="card"><div class="row"><b>${esc(u.name)}</b><span class="muted">до ${esc(u.end)}</span></div>
            <div class="muted">${esc(u.plan)} · осталось ${u.days_left} ${plural(u.days_left, 'день', 'дня', 'дней')}</div>
            <div class="btnrow"><button class="btn sm" data-a="exp-remind" data-id="${u.tg_id}">📩 Напомнить</button>
            <button class="btn sm ghost" data-a="client" data-id="${u.tg_id}" data-push="1">Карточка</button></div></div>`).join('') +
          `<button class="btn" data-a="exp-all">📩 Напомнить всем (${r.items.length})</button>`
          : '<div class="card muted">Никого, всё спокойно 👍</div>');
        list._items = r.items;
      } catch (e) { list.innerHTML = errorCard(e, null); }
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
  const showRepair = r => { $r('#adm-body').innerHTML = repairHtml(r); };
  const showClient = async c => { $r('#adm-body').innerHTML = clientHtml(c, plansCache || []); };
  let searchTimer;

  async function onClick(e) {
    const el = e.target.closest('[data-a]');
    if (!el || !root().contains(el)) return;
    const a = el.dataset.a, id = el.dataset.id, d = el.dataset.d;
    switch (a) {
      case 'nav': haptic(); go(el.dataset.v, {}, false); break;
      case 'rep-open': haptic(); go('repairs', {f: el.dataset.f}, false); break;
      case 'rep-filter': cur.p = {f: el.dataset.f}; haptic(); loadRepairs(cur.p); break;
      case 'repair': haptic(); go('repair', {id}, true); try { tg.BackButton.show(); } catch (_) {} break;
      case 'client': haptic(); go('client', {id}, true); break;
      case 'exp-days': haptic(); go('expiring', {days: +d}, false); break;

      case 'r-status': {
        const status = $r('#r-status').value;
        if (!await ask('Сменить статус? Клиент получит уведомление.')) return;
        act(el, async () => { showRepair(await post(`/repairs/${id}/status`, {status})); flash('Статус изменён'); });
        break;
      }
      case 'r-price': {
        const price = parseFloat(($r('#r-price').value || '').replace(',', '.'));
        if (!(price >= 0)) return flash('Введите сумму', true);
        if (!await ask(`Сохранить стоимость ${rub(price)}? Клиент получит уведомление.`)) return;
        act(el, async () => { showRepair(await post(`/repairs/${id}/price`, {price})); flash('Стоимость сохранена'); });
        break;
      }
      case 'r-track': {
        const track = ($r('#r-track').value || '').trim();
        if (!track) return flash('Введите трек-номер', true);
        if (!await ask('Сохранить трек? Статус станет «Отправлен», клиент получит уведомление.')) return;
        act(el, async () => { showRepair(await post(`/repairs/${id}/track`, {track})); flash('Трек сохранён'); });
        break;
      }
      case 'r-war': act(el, async () => { showRepair(await post(`/repairs/${id}/warranty`, {days: +d})); flash(+d ? 'Гарантия сохранена' : 'Гарантия снята'); }); break;
      case 'r-note': {
        const text = ($r('#r-note').value || '').trim();
        if (text.length < 2) return flash('Напишите заметку', true);
        act(el, async () => { showRepair(await post(`/repairs/${id}/note`, {text})); flash('Заметка добавлена'); });
        break;
      }

      case 'c-ext': act(el, async () => { showClient(await post(`/clients/${id}/extend`, {days: +d})); flash(`Продлено на ${d} дн.`); }); break;
      case 'c-ext-own': {
        const days = parseInt($r('#c-days').value, 10);
        if (!(days >= 1)) return flash('Введите число дней', true);
        act(el, async () => { showClient(await post(`/clients/${id}/extend`, {days})); flash(`Продлено на ${days} дн.`); });
        break;
      }
      case 'c-grant': {
        const plan_id = +$r('#c-plan').value;
        if (!await ask('Выдать этот тариф бесплатно? Клиент получит уведомление со ссылкой на канал.')) return;
        act(el, async () => { showClient(await post(`/clients/${id}/grant`, {plan_id})); flash('Тариф выдан'); });
        break;
      }
      case 'c-revoke':
        if (!await ask('Отозвать подписку? Клиент будет удалён из канала.')) return;
        act(el, async () => { showClient(await post(`/clients/${id}/revoke`)); flash('Подписка отозвана'); });
        break;

      case 'exp-remind': act(el, async () => { await post(`/expiring/${id}/remind`); el.textContent = '✅ Отправлено'; el.disabled = true; }); break;
      case 'exp-all': {
        const items = ($r('#adm-list')._items || []);
        if (!items.length || !await ask(`Отправить напоминание ${items.length} клиентам?`)) return;
        act(el, async () => {
          let ok = 0;
          for (const u of items) { try { await post(`/expiring/${u.tg_id}/remind`); ok++; } catch (_) {} await new Promise(r => setTimeout(r, 80)); }
          flash(`Отправлено: ${ok} из ${items.length}`);
        });
        break;
      }
    }
  }

  function onInput(e) {
    const t = e.target;
    if (t.id !== 'rep-q' && t.id !== 'cl-q') return;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      if (t.id === 'rep-q') { cur.p = {f: (cur.p && cur.p.f) || 'open', q: t.value.trim()}; loadRepairs(cur.p); }
      else { cur.p = {q: t.value}; loadClients(cur.p); }
    }, 350);
  }

  window.AdminApp = {
    init(info) {
      perms = info.perms || []; role = info.role || '';
      root().addEventListener('click', onClick);
      root().addEventListener('input', onInput);
    },
    open() { if (!root().dataset.ready) { root().dataset.ready = '1'; go('summary', {}, false); } else render(); },
    back,
  };
})();
