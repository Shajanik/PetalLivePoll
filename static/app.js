const app = document.getElementById('app'), nav = document.getElementById('nav');
let me = null, ws = null;
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const $ = s => app.querySelector(s);
async function api(p, method = 'GET', body) {
  try {
    const r = await fetch('/api' + p, {method, headers: {'Content-Type': 'application/json'}, body: body ? JSON.stringify(body) : undefined});
    const d = await r.json().catch(() => ({}));
    
    if (!r.ok) {
      // Try to get detailed error message
      let errorMsg = 'Something went wrong';
      if (typeof d.detail === 'string') {
        errorMsg = d.detail;
      } else if (d.message) {
        errorMsg = d.message;
      } else if (typeof d === 'string') {
        errorMsg = d;
      } else if (r.status === 401) {
        errorMsg = 'Please log in to continue';
      } else if (r.status === 403) {
        errorMsg = 'You don\'t have permission to do this';
      } else if (r.status === 404) {
        errorMsg = 'Resource not found';
      } else if (r.status === 500) {
        errorMsg = 'Server error - please try again later';
      }
      throw new Error(errorMsg);
    }
    return d;
  } catch (error) {
    if (error.message === 'Failed to fetch') {
      throw new Error('Network error - please check your connection');
    }
    throw error;
  }
}
function toast(m) { const t = document.getElementById('toast'); t.textContent = m; t.classList.add('on'); setTimeout(() => t.classList.remove('on'), 2600); }
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };

function drawNav() {
  nav.innerHTML = me ? `<a href="#/create">New quiz</a><a href="#/review">Review</a><button id="out">Log out</button>` : `<a href="#/auth">Log in</a>`;
  const o = document.getElementById('out');
  if (o) o.onclick = guard(async () => { await api('/logout', 'POST'); me = null; drawNav(); location.hash = '#/'; });
}

/* ---------- home ---------- */
async function home() {
  app.innerHTML = `<section class="hero"><h1>Quizzes that remember you back.</h1>
    <p>Let AI draft a quiz, play it with friends live, and meet your missed questions again until they stick.</p>
    <div class="row"><input id="code" inputmode="numeric" maxlength="6" placeholder="6-digit room code" aria-label="Room code">
    <input id="nick" maxlength="20" placeholder="Your name" aria-label="Your name"><button class="btn alt" id="join">Join room</button></div></section>
    <div id="lib"></div>`;
  $('#join').onclick = () => { 
    const c = $('#code').value.trim(); 
    if (c.length !== 6) return toast('Enter the 6-digit code'); 
    location.hash = `#/join/${c}/${encodeURIComponent($('#nick').value || 'Guest')}`; 
  };
  if (!me) return $('#lib').innerHTML = `<div class="card"><h2>Make your own</h2><p class="muted">Log in to generate quizzes with AI, host rooms and track what you miss.</p><a class="btn" href="#/auth">Get started</a></div>`;
  const list = await api('/quizzes');
  $('#lib').innerHTML = `<h2>Your library</h2>` + (list.length ? list.map(q => `<div class="card"><b>${esc(q.title)}</b> <span class="muted">${q.n} questions</span>
    <div class="row"><a class="btn" href="#/play/${q.id}">Play</a><button class="btn alt" onclick="tryHostLive('${q.id}')">Host live</button>
    <button class="btn alt" data-s="${q.id}">Copy share link</button></div></div>`).join('') : `<div class="card">No quizzes yet. <a href="#/create">Create your first one.</a></div>`);
  app.querySelectorAll('[data-s]').forEach(b => b.onclick = () => navigator.clipboard.writeText(`${location.origin}/#/play/${b.dataset.s}`).then(() => toast('Link copied')));
}

/* ---------- auth ---------- */
function auth() {
  let mode = 'login';
  const draw = () => {
    app.innerHTML = `<div class="card"><h2>${mode === 'login' ? 'Welcome back' : 'Create your account'}</h2>
      ${mode === 'signup' ? '<p><input id="n" placeholder="Name"></p>' : ''}
      <p><input id="e" type="email" placeholder="Email"></p><p><input id="p" type="password" placeholder="Password (6+ characters)"></p>
      <button class="btn" id="go">${mode === 'login' ? 'Log in' : 'Sign up'}</button>
      <button class="btn alt" id="sw">${mode === 'login' ? 'Need an account?' : 'Have an account?'}</button></div>`;
    $('#sw').onclick = () => { mode = mode === 'login' ? 'signup' : 'login'; draw(); };
    $('#go').onclick = guard(async () => {
      const d = await api('/' + mode, 'POST', {email: $('#e').value, password: $('#p').value, name: $('#n')?.value || ''});
      me = d.name; drawNav(); location.hash = '#/';
    });
  };
  draw();
}

/* ---------- create (AI via Groq) ---------- */
function create() {
  if (!me) return location.hash = '#/auth';
  
  app.innerHTML = `<div class="card"><h2>Create Quiz with AI</h2>
    <p class="muted">Enter a topic and AI will generate a quiz for you automatically.</p>
    <div class="row"><input id="topic" placeholder="Topic, e.g. Photosynthesis for Class 10">
      <select id="cnt" style="width:90px"><option>5</option><option>8</option><option>10</option></select><button class="btn" id="gen">Generate Quiz</button></div>
    <div id="status" style="margin-top: 16px; text-align: center;"></div></div>`;
  
  $('#gen').onclick = guard(async () => {
    const t = $('#topic').value.trim(); 
    if (!t) return toast('Please enter a topic');
    
    $('#gen').disabled = true; 
    $('#gen').textContent = 'AI is thinking…';
    $('#status').innerHTML = '<p class="muted">AI is generating your quiz…</p>';
    
    try { 
      const draft = await api('/ai/quiz', 'POST', {topic: t, count: +$('#cnt').value}); 
      toast('Quiz generated successfully!');
      
      // Auto-save the generated quiz
      $('#status').innerHTML = '<p class="muted">Saving your quiz…</p>';
      const r = await api('/quizzes', 'POST', draft); 
      
      toast('Quiz saved!');
      location.hash = '#/play/' + r.id;
    } catch (error) {
      $('#gen').disabled = false;
      $('#gen').textContent = 'Generate Quiz';
      $('#status').innerHTML = '';
      throw error;
    }
  });
}

/* ---------- solo play + review (shared engine) ---------- */
async function play(id) { const q = await api(id === 'review' ? '/review' : '/quizzes/' + id); run(q); }
function run(q) {
  if (!q.items.length) return app.innerHTML = `<div class="card"><h2>All caught up</h2><p class="muted">Nothing is due right now. Questions you answer wrong in any quiz will show up here.</p><a class="btn" href="#/">Home</a></div>`;
  let i = 0, score = 0;
  const show = () => {
    if (i >= q.items.length) return app.innerHTML = `<div class="card"><h2>You scored ${score} / ${q.items.length}</h2>
      <p class="muted">${me ? 'Missed questions will come back in your Review.' : 'Log in to keep missed questions for review.'}</p><a class="btn" href="#/">Home</a></div>`;
    const it = q.items[i];
    app.innerHTML = `<div class="card"><p class="muted">${esc(q.title)} · ${i + 1} of ${q.items.length}</p><div class="bar"><i style="width:${i / q.items.length * 100}%"></i></div>
      <h2>${esc(it.q)}</h2>${it.options.map((o, j) => `<button class="opt" data-c="${j}">${esc(o)}</button>`).join('')}<div id="fb"></div></div>`;
    app.querySelectorAll('.opt').forEach(b => b.onclick = guard(async () => {
      app.querySelectorAll('.opt').forEach(x => x.disabled = true);
      const r = await api(`/quizzes/${it.quiz}/answer`, 'POST', {qi: it.qi, c: +b.dataset.c});
      if (r.ok) score++;
      b.classList.add(r.ok ? 'ok' : 'bad'); app.querySelectorAll('.opt')[r.answer].classList.add('ok');
      $('#fb').innerHTML = `<div class="note"><b>${r.ok ? 'Correct!' : 'Not quite.'}</b> ${esc(r.explanation)}</div><p><button class="btn" id="nx">Next</button></p>`;
      $('#nx').onclick = () => { i++; show(); };
    }));
  };
  show();
}

/* ---------- live rooms ---------- */
const lb = l => `<ol class="lb">${l.map(x => `<li><span>${esc(x.n)}</span><span>${x.s}</span></li>`).join('')}</ol>`;
function connect(code, name, asHost = false) {
  if (ws) ws.close();
  
  // Show connecting message
  app.innerHTML = `<div class="card" style="text-align:center"><h2>Connecting to room ${code}</h2><p class="muted">Establishing connection...</p></div>`;
  
  const wsUrl = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/${code}?name=${encodeURIComponent(name)}${asHost ? '&host=1' : ''}`;
  ws = new WebSocket(wsUrl);
  
  let isHost = false, players = [];
  const send = o => ws.send(JSON.stringify(o));
  const lobby = () => app.innerHTML = `<div class="card" style="text-align:center"><p class="muted">${isHost ? 'Share this code' : 'You are in room'}</p><div class="code">${code}</div>
    <div>${players.map(p => `<span class="pill">${esc(p)}</span>`).join('') || '<p class="muted">Waiting for players…</p>'}</div>
    ${isHost ? '<p><button class="btn" id="nx">Start quiz</button></p>' : '<p class="muted">Waiting for the host to start.</p>'}</div>`;
  
  // Handle WebSocket errors
  ws.onerror = (error) => {
    console.error('WebSocket error:', error);
    toast('Could not connect to the room. Is the server running?');
    location.hash = '#/';
  };
  
  ws.onopen = () => {
    console.log('WebSocket connected');
  };
  
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.t === 'err') { 
      toast(m.m); 
      location.hash = '#/'; 
    }
    if (m.t === 'hello') { isHost = m.host; lobby(); bindHost(); }
    if (m.t === 'players') { players = m.p; if (!app.querySelector('.opt') && !app.querySelector('.lb')) { lobby(); bindHost(); } }
    if (m.t === 'q') {
      app.innerHTML = `<div class="card"><p class="muted">Question ${m.i + 1} of ${m.n}</p><h2>${esc(m.q)}</h2>
        ${m.o.map((o, j) => `<button class="opt" data-c="${j}">${esc(o)}</button>`).join('')}
        ${isHost ? '<button class="btn" id="rv">Reveal answer</button>' : '<p class="muted" id="st"></p>'}</div>`;
      app.querySelectorAll('.opt').forEach(b => b.onclick = () => { send({t: 'answer', c: +b.dataset.c}); app.querySelectorAll('.opt').forEach(x => x.disabled = true); b.style.borderColor = 'var(--pink)'; });
      if (isHost) $('#rv').onclick = () => send({t: 'reveal'});
    }
    if (m.t === 'locked') $('#st') && ($('#st').textContent = 'Answer locked in. Waiting for reveal…');
    if (m.t === 'reveal') {
      app.querySelectorAll('.opt')[m.a].classList.add('ok');
      app.querySelector('.card').insertAdjacentHTML('beforeend', `<div class="note">${esc(m.e)}</div>${lb(m.lb)}${isHost ? '<button class="btn" id="nx">Next</button>' : ''}`);
      bindHost(); const r = $('#rv'); if (r) r.remove();
    }
    if (m.t === 'end') app.innerHTML = `<div class="card"><h2>Final leaderboard</h2>${lb(m.lb)}<a class="btn" href="#/">Home</a></div>`;
  };
  const bindHost = () => { const n = $('#nx'); if (n) n.onclick = () => send({t: 'next'}); };
  ws.onclose = () => { 
    if (location.hash.startsWith('#/host') || location.hash.startsWith('#/join')) {
      toast('Disconnected from room'); 
    }
  };
}
const host = guard(async id => {
  if (!me) { location.hash = '#/auth'; return; }
  const r = await api('/rooms/' + id, 'POST');
  connect(r.code, me, true);
});
const join = (code, name) => connect(code, decodeURIComponent(name));

window.tryHostLive = id => host(id);

/* ---------- router ---------- */
async function route() {
  const [, p, a, b] = location.hash.split('/');
  if (ws && !['host', 'join'].includes(p)) { ws.close(); ws = null; }
  try {
    if (!p) await home();
    else if (p === 'auth') auth();
    else if (p === 'create') create();
    else if (p === 'review') await play('review');
    else if (p === 'play') await play(a);
    else if (p === 'host') await host(a);
    else if (p === 'join') join(a, b || 'Guest');
  } catch (e) { toast(e.message); }
}
window.addEventListener('hashchange', route);
(async () => { try { me = (await api('/me')).name; } catch {} drawNav(); route(); })();
