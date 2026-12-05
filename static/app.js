const S = {
  token: localStorage.getItem('chat_token') || '',
  user: JSON.parse(localStorage.getItem('chat_user') || 'null'),
  rooms: [],
  agents: [],
  roomAgents: [],
  stickers: [],
  room: null,
  roomId: null,
  ws: null,
  wsRoomId: null,
  seen: new Set(),
};

const app = document.getElementById('app');
const esc = (v) =>
  String(v ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (S.token) headers.Authorization = `Bearer ${S.token}`;
  if (options.body && !(options.body instanceof FormData)) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || data.message || `HTTP ${response.status}`);
  return data;
}

const go = (path) => {
  location.hash = path;
};

function header(active) {
  const name = S.user?.nickname || S.user?.username || '';
  const avatar = S.user?.avatar || name.slice(0, 1).toUpperCase();
  return `
    <header class="topbar">
      ${active === 'login' ? '<span class="logo">聊天室</span>' : '<a class="logo" href="#/lobby">聊天室</a>'}
      <nav class="nav">
        <a class="nav-item ${active === 'lobby' ? 'active' : ''}" href="#/lobby">大厅</a>
        <a class="nav-item ${active === 'agents' ? 'active' : ''}" href="#/agents">Agent</a>
        ${S.user?.is_admin ? `<a class="nav-item ${active === 'admin' ? 'active' : ''}" href="#/admin">管理</a>` : ''}
      </nav>
      ${S.user ? `<div class="user-chip">
        <span class="avatar">${esc(avatar)}</span><span>${esc(name)}</span>
        <button class="link" id="logout">退出</button>
      </div>` : ''}
    </header>`;
}

function bindHeader() {
  document.getElementById('logout')?.addEventListener('click', () => {
    localStorage.removeItem('chat_token');
    localStorage.removeItem('chat_user');
    S.token = '';
    S.user = null;
    if (S.ws) S.ws.close();
    go('#/login');
  });
}

/* ---------------- login ---------------- */
async function renderLogin() {
  app.innerHTML = `
    ${header('login')}
    <main class="auth">
      <div class="card auth-card">
        <h1 id="authTitle">登录</h1>
        <div class="tabs">
          <button class="tab active" data-mode="login">登录</button>
          <button class="tab" data-mode="register">注册</button>
        </div>
        <form id="authForm">
          <label>用户名<input id="f_user" minlength="6" maxlength="32" autocomplete="username" required /></label>
          <label>密码<input id="f_pass" type="password" minlength="6" maxlength="64" required /></label>
          <div id="registerOnly" hidden>
            <label>昵称<input id="f_nick" maxlength="20" /></label>
            <label>头像<input id="f_avatar" maxlength="4" placeholder="留空用昵称首字" /></label>
          </div>
          <p class="error" id="authError"></p>
          <button class="btn primary" type="submit" id="authSubmit">登录</button>
        </form>
      </div>
    </main>`;
  bindHeader();

  let mode = 'login';
  document.querySelectorAll('.tab').forEach((tab) =>
    tab.addEventListener('click', () => {
      mode = tab.dataset.mode;
      document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === tab));
      document.getElementById('registerOnly').hidden = mode !== 'register';
      document.getElementById('authTitle').textContent = mode === 'register' ? '注册' : '登录';
      document.getElementById('authSubmit').textContent = mode === 'register' ? '注册并进入' : '登录';
    }),
  );

  document.getElementById('authForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const error = document.getElementById('authError');
    error.textContent = '';
    try {
      const body = {
        username: document.getElementById('f_user').value.trim(),
        password: document.getElementById('f_pass').value,
      };
      if (mode === 'register') {
        body.nickname = document.getElementById('f_nick').value.trim();
        body.avatar = document.getElementById('f_avatar').value.trim();
      }
      const data = await api(`/api/${mode}`, { method: 'POST', body: JSON.stringify(body) });
      S.token = data.token;
      S.user = data.user;
      localStorage.setItem('chat_token', S.token);
      localStorage.setItem('chat_user', JSON.stringify(S.user));
      go('#/lobby');
    } catch (err) {
      error.textContent = err.message;
    }
  });
}

/* ---------------- lobby ---------------- */
async function renderLobby() {
  const data = await api('/api/rooms');
  S.rooms = data.rooms;
  const world = S.rooms.find((room) => room.world);
  const others = S.rooms.filter((room) => !room.world);
  const card = (room) => `
    <a class="room-card" href="#/room/${room.id}">
      <div class="room-card-top">
        <strong>${esc(room.name)}</strong>
        <span class="tag">${room.world ? '世界' : room.is_public ? '公开' : '房间号'}</span>
      </div>
      <span class="muted">${room.members || 0} 人在线</span>
    </a>`;

  app.innerHTML = `
    ${header('lobby')}
    <main class="page">
      <section class="section">
        <h1>大厅</h1>
        <p class="muted">世界聊天室所有人可见；公开房直接列出，房间号房需要输入号码。</p>
      </section>
      <section class="section">
        <h2>世界聊天室</h2>
        <div class="grid">${world ? card(world) : ''}</div>
      </section>
      <section class="section">
        <div class="section-head"><h2>房间</h2><span class="muted">我创建 ${data.my_rooms}/${data.max_rooms}</span></div>
        <div class="grid">${others.length ? others.map(card).join('') : '<p class="muted">还没有其他房间</p>'}</div>
      </section>
      <section class="section two-col">
        <form class="card form" id="createForm">
          <h2>创建房间</h2>
          <label>房间名<input id="c_name" maxlength="24" required /></label>
          <label>房间号<input id="c_code" maxlength="12" placeholder="4-12 位字母数字，留空=公开" /></label>
          <p class="error" id="createError"></p>
          <button class="btn primary" type="submit">创建</button>
        </form>
        <form class="card form" id="joinForm">
          <h2>用房间号加入</h2>
          <label>房间号<input id="j_code" maxlength="12" required /></label>
          <p class="error" id="joinError"></p>
          <button class="btn" type="submit">加入</button>
        </form>
      </section>
    </main>`;
  bindHeader();

  document.getElementById('createForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const error = document.getElementById('createError');
    try {
      const data = await api('/api/rooms', {
        method: 'POST',
        body: JSON.stringify({
          name: document.getElementById('c_name').value.trim(),
          code: document.getElementById('c_code').value.trim(),
        }),
      });
      go(`#/room/${data.room.id}`);
    } catch (err) {
      error.textContent = err.message;
    }
  });

  document.getElementById('joinForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const error = document.getElementById('joinError');
    try {
      const data = await api('/api/rooms/join', {
        method: 'POST',
        body: JSON.stringify({ code: document.getElementById('j_code').value.trim() }),
      });
      go(`#/room/${data.room.id}`);
    } catch (err) {
      error.textContent = err.message;
    }
  });
}

/* ---------------- agents ---------------- */
async function renderAgents() {
  const data = await api('/api/agents');
  S.agents = data.agents;
  app.innerHTML = `
    ${header('agents')}
    <main class="page">
      <section class="section">
        <a class="back-btn" href="#/lobby">←</a>
        <h1>AI Agent</h1>
        <p class="muted">房间里默认没有 Agent，需要在聊天页点「＋」→ 添加 Bot 才会进群。</p>
      </section>
      <section class="section"><div class="grid">
        ${data.agents.length
          ? data.agents
              .map(
                (agent) => `<div class="card agent-card"><strong>${esc(agent.name)}</strong>
                  <p class="muted">${esc(agent.style || '未填写人设')}</p></div>`,
              )
              .join('')
          : '<p class="muted">还没有 Agent</p>'}
      </div></section>
      <section class="section">
        <form class="card form" id="agentForm">
          <h2>新建 Agent</h2>
          <label>名字<input id="a_name" maxlength="12" required /></label>
          <label>人设<textarea id="a_style" maxlength="300" rows="3"></textarea></label>
          <p class="error" id="agentError"></p>
          <button class="btn primary" type="submit" ${data.can_create_today ? '' : 'disabled'}>
            ${data.can_create_today ? '创建' : '今天的名额已用完'}
          </button>
        </form>
      </section>
    </main>`;
  bindHeader();
  document.getElementById('agentForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const error = document.getElementById('agentError');
    try {
      await api('/api/agents', {
        method: 'POST',
        body: JSON.stringify({
          name: document.getElementById('a_name').value.trim(),
          style: document.getElementById('a_style').value.trim(),
        }),
      });
      await renderAgents();
    } catch (err) {
      error.textContent = err.message;
    }
  });
}

/* ---------------- room ---------------- */
async function renderRoom(roomId) {
  S.roomId = roomId;
  const [rooms, history, roomAgents, agents] = await Promise.all([
    api('/api/rooms'),
    api(`/api/rooms/${roomId}/messages`),
    api(`/api/rooms/${roomId}/agents`),
    api('/api/agents'),
  ]);
  S.rooms = rooms.rooms;
  S.agents = agents.agents;
  S.roomAgents = roomAgents.agents;
  S.room = S.rooms.find((r) => r.id === roomId) || { id: roomId, name: `房间 ${roomId}` };
  S.seen = new Set();

  app.innerHTML = `
    ${header('lobby')}
    <main class="page room-page">
      <div class="room-head">
        <div class="head-left">
          <a class="back-btn" href="#/lobby" aria-label="返回大厅">←</a>
          <div>
            <h1>${esc(S.room.name)}</h1>
            <p class="muted" id="presence"></p>
          </div>
        </div>
      </div>
      <div class="fab-group">
        <a class="fab" href="#/lobby">大厅</a>
      </div>

      <div class="card chat">
        <div class="messages" id="messages"></div>
        <div class="composer">
          <input type="file" id="imageInput" accept="image/*" hidden />
          <div class="tray" id="tray" hidden>
            <div class="tray-tabs">
              <button class="tray-tab" data-tab="image">图片</button>
              <button class="tray-tab" data-tab="sticker">表情</button>
              <button class="tray-tab" data-tab="bot">Bot</button>
            </div>
            <div class="tray-body" id="trayBody"></div>
          </div>
          <div class="composer-row">
            <button class="plus-btn" id="plusBtn" title="更多">＋</button>
            <input id="msgInput" class="msg-input" maxlength="1000" placeholder="说点什么" />
            <button class="btn primary" id="sendBtn">发送</button>
          </div>
        </div>
      </div>
    </main>`;

  bindHeader();
  history.messages.forEach(appendMessage);
  if (!S.stickers.length) S.stickers = await loadStickerList();

  const tray = document.getElementById('tray');
  const trayBody = document.getElementById('trayBody');
  let trayTab = '';

  const renderTray = (tab) => {
    trayTab = tab;
    document.querySelectorAll('.tray-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    if (tab === 'image') {
      trayBody.innerHTML = '<button class="btn" id="pickImage">选择本地图片</button>';
      document.getElementById('pickImage').addEventListener('click', () => document.getElementById('imageInput').click());
    } else if (tab === 'sticker') {
      trayBody.innerHTML = `<div class="sticker-panel">${S.stickers
        .map((item) => `<img src="${item.url}" alt="${esc(item.name)}" title="${esc(item.name)}" data-name="${esc(item.name)}" />`)
        .join('')}</div>`;
      trayBody.querySelectorAll('img').forEach((img) =>
        img.addEventListener('click', () => {
          insertToken(`[e:${img.dataset.name}]`);
        }),
      );
    } else if (tab === 'bot') {
      renderBotTray();
    }
  };

  const closeTray = () => {
    tray.hidden = true;
    trayTab = '';
    document.querySelectorAll('.tray-tab').forEach((b) => b.classList.remove('active'));
  };

  document.getElementById('plusBtn').addEventListener('click', () => {
    if (!tray.hidden) {
      closeTray();
      return;
    }
    tray.hidden = false;
    renderTray(trayTab || 'sticker');
  });

  document.querySelectorAll('.tray-tab').forEach((btn) =>
    btn.addEventListener('click', () => renderTray(btn.dataset.tab)),
  );

  document.getElementById('imageInput').addEventListener('change', async (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    try {
      const form = new FormData();
      form.append('file', file);
      const data = await api('/api/upload', { method: 'POST', body: form });
      S.ws?.send(JSON.stringify({ type: 'msg', text: '', sticker: '', image: data.url }));
      closeTray();
    } catch (err) {
      alert(err.message);
    }
  });

  function renderBotTray() {
    const inRoom = new Set(S.roomAgents.map((a) => a.id));
    const available = S.agents.filter((a) => !inRoom.has(a.id));
    trayBody.innerHTML = `
      <p class="muted">群里的 Bot</p>
      <div class="bot-list">
        ${S.roomAgents.length
          ? S.roomAgents.map((a) => `<span class="bot-chip">${esc(a.name)}<button data-remove="${a.id}">×</button></span>`).join('')
          : '<span class="muted">暂无</span>'}
      </div>
      <p class="muted">可添加</p>
      <div class="bot-list">
        ${available.length
          ? available.map((a) => `<button class="bot-add" data-add="${a.id}">＋ ${esc(a.name)}</button>`).join('')
          : '<span class="muted">没有可添加的 Agent</span>'}
      </div>`;
    trayBody.querySelectorAll('[data-add]').forEach((btn) =>
      btn.addEventListener('click', async () => {
        await api(`/api/rooms/${S.roomId}/agents`, { method: 'POST', body: JSON.stringify({ agent_id: Number(btn.dataset.add) }) });
        S.roomAgents = (await api(`/api/rooms/${S.roomId}/agents`)).agents;
        renderBotTray();
      }),
    );
    trayBody.querySelectorAll('[data-remove]').forEach((btn) =>
      btn.addEventListener('click', async () => {
        await api(`/api/rooms/${S.roomId}/agents/${btn.dataset.remove}`, { method: 'DELETE' });
        S.roomAgents = (await api(`/api/rooms/${S.roomId}/agents`)).agents;
        renderBotTray();
      }),
    );
  }

  document.getElementById('sendBtn').addEventListener('click', sendMessage);
  document.getElementById('msgInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') sendMessage();
  });

  connectRoom(roomId);
}

function appendMessage(message) {
  const box = document.getElementById('messages');
  if (!box) return;
  if (message.id && S.seen.has(message.id)) return;
  if (message.id) S.seen.add(message.id);
  const mine = message.sender_type === 'user' && message.sender_name === (S.user?.nickname || S.user?.username);
  const el = document.createElement('div');
  el.className = `msg${mine ? ' mine' : ''}${message.sender_type === 'agent' ? ' agent' : ''}`;
  const avatar = message.avatar || (message.sender_name || '?').slice(0, 1).toUpperCase();
  el.innerHTML = `
    <button class="avatar avatar-btn" data-name="${esc(message.sender_name || '')}">${esc(avatar)}</button>
    <div class="msg-body">
      <div class="who">${esc(message.sender_name || '')}</div>
      <div class="bubble">
        ${message.image ? `<img src="${esc(message.image)}" alt="图片" loading="lazy" />` : ''}
        ${renderText(message.text || '')}
      </div>
    </div>`;
  el.querySelector('.avatar-btn').addEventListener('click', () => {
    const input = document.getElementById('msgInput');
    if (!input) return;
    input.value = `${input.value}@${message.sender_name} `;
    input.focus();
  });
  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

function insertToken(token) {
  const input = document.getElementById('msgInput');
  if (!input) return;
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? input.value.length;
  input.value = input.value.slice(0, start) + token + input.value.slice(end);
  input.selectionStart = input.selectionEnd = start + token.length;
  input.focus();
  const tray = document.getElementById('tray');
  if (tray) tray.hidden = true;
}

function renderText(text) {
  const map = new Map((S.stickers || []).map((item) => [item.name, item.url]));
  return esc(text).replace(/\[e:([^\]]+)\]/g, (all, name) => {
    const url = map.get(name);
    if (!url) return esc(all);
    return `<img class="inline-sticker" src="${url}" alt="${esc(name)}" title="${esc(name)}" loading="lazy" />`;
  });
}

function sendMessage() {
  const input = document.getElementById('msgInput');
  const text = input.value.trim();
  if (!text) return;
  if (!S.ws || S.ws.readyState !== WebSocket.OPEN) return;
  S.ws.send(JSON.stringify({ type: 'msg', text, sticker: '' }));
  input.value = '';
}

async function loadStickerList() {
  const items = await fetch('/stickers.json').then((r) => r.json()).catch(() => []);
  return items.map((item) => ({ name: item.name, url: `/stickers/${item.id}.png` }));
}



function connectRoom(roomId) {
  if (S.ws && S.wsRoomId === roomId && S.ws.readyState === WebSocket.OPEN) return;
  if (S.ws) S.ws.close();
  S.wsRoomId = roomId;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/room/${roomId}?token=${encodeURIComponent(S.token)}`);
  S.ws = ws;
  ws.addEventListener('message', (event) => {
    const data = JSON.parse(event.data);
    if (data.type === 'msg') appendMessage(data);
    else if (data.type === 'presence') {
      const el = document.getElementById('presence');
      if (el) el.textContent = data.users.map((u) => u.name).join('、');
    } else if (data.type === 'cleared') {
      const box = document.getElementById('messages');
      if (box) box.innerHTML = '';
      S.seen = new Set();
    }
  });
  ws.addEventListener('close', () => {
    if (S.wsRoomId !== roomId) return;
    if (location.hash.startsWith(`#/room/${roomId}`)) setTimeout(() => connectRoom(roomId), 3000);
  });
}

/* ---------------- admin ---------------- */
async function renderAdmin() {
  if (!S.user?.is_admin) {
    go('#/lobby');
    return;
  }
  const data = await api('/api/admin/overview');
  app.innerHTML = `
    ${header('admin')}
    <main class="page">
      <section class="section"><a class="back-btn" href="#/lobby">←</a><h1>管理</h1></section>
      <section class="section">
        <h2>聊天室</h2>
        <div class="card table">
          <div class="tr th"><span>房间</span><span>消息</span><span>操作</span></div>
          ${data.rooms
            .map(
              (room) => `<div class="tr"><span>${esc(room.name)}</span><span>${room.messages}</span>
                <span><button class="btn small" data-clear="${room.id}">清空记录</button></span></div>`,
            )
            .join('')}
        </div>
      </section>
      <section class="section">
        <h2>用户</h2>
        <div class="card table">
          <div class="tr th"><span>用户名</span><span>消息</span><span>操作</span></div>
          ${data.users
            .map(
              (user) => `<div class="tr"><span>${esc(user.username)}${user.is_admin ? '（管理员）' : ''}</span>
                <span>${user.messages}</span>
                <span>${user.id === S.user.id ? '—' : `<button class="btn small danger" data-del="${user.id}">删除账号</button>`}</span></div>`,
            )
            .join('')}
        </div>
      </section>
    </main>`;
  bindHeader();

  document.querySelectorAll('[data-clear]').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm('清空这个房间的全部聊天记录？')) return;
      await api(`/api/admin/rooms/${btn.dataset.clear}/messages`, { method: 'DELETE' });
      renderAdmin();
    }),
  );
  document.querySelectorAll('[data-del]').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm('删除该账号及其数据？不可恢复')) return;
      await api(`/api/admin/users/${btn.dataset.del}`, { method: 'DELETE' });
      renderAdmin();
    }),
  );
}

/* ---------------- router ---------------- */
const routes = [
  [/^#\/login$/, renderLogin],
  [/^#\/lobby$/, renderLobby],
  [/^#\/agents$/, renderAgents],
  [/^#\/admin$/, renderAdmin],
  [/^#\/room\/(\d+)$/, renderRoom],
];

async function router() {
  const hash = location.hash || '#/';
  for (const [re, view] of routes) {
    const match = hash.match(re);
    if (match) {
      if (!S.token && !hash.startsWith('#/login')) {
        go('#/login');
        return;
      }
      await view(match[1] ? Number(match[1]) : null);
      return;
    }
  }
  go(S.token ? '#/lobby' : '#/login');
}

window.addEventListener('hashchange', () => void router());
router();
