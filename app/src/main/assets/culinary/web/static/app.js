'use strict';
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const img = u => u ? '/img?u=' + encodeURIComponent(u) : '';
const fmt = m => !m ? 'время не указано' : m < 60 ? m + ' мин' : Math.floor(m / 60) + ' ч' + (m % 60 ? ' ' + m % 60 + ' мин' : '');
const norm = s => String(s).toLowerCase().replace(/ё/g, 'е');
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d } catch { return d } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)) } catch {} }
};
async function api(url, opt) {
  const r = await fetch(url, opt), j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}

const S = {
  view: 'diet', kinds: {}, diets: [], dietSel: new Set(),
  all: [], products: [], chosen: new Set(), removed: [],
  details: {}, previews: {}, res: null, lan: null
};
const VIEWS = ['diet', 'pick', 'res'];
const SUB = {
  diet: 'Шаг 1 из 3 · Диета и аллергии',
  pick: 'Шаг 2 из 3 · Отметьте продукты, которые у вас есть',
  res: 'Шаг 3 из 3 · Рецепты по вашим продуктам'
};

/* ---------- запуск ---------- */
async function init() {
  try {
    const [d, p, i] = await Promise.all([api('/api/diets'), api('/api/products'), api('/api/info')]);
    S.kinds = d.kinds; S.diets = d.diets; S.all = p; S.lan = i.lan_url;
    store.get('cai.diets', []).filter(id => S.diets.some(x => x.id === id)).forEach(id => S.dietSel.add(id));
    await applyDiets();
    history.replaceState({view: 'diet'}, '');
    setView('diet');
  } catch (e) {
    $('v-diet').hidden = false;
    $('v-diet').innerHTML = `<p class="empty">Не удалось загрузить данные: ${esc(e.message)}</p>`;
  }
}

/* ---------- навигация ---------- */
function nav(view) { history.pushState({view}, ''); setView(view); }

function setView(view) {
  if (view === 'res' && !S.res) view = 'pick';
  S.view = view;
  VIEWS.forEach(v => $('v-' + v).hidden = v !== view);
  $('sub').textContent = SUB[view];
  [...$('steps').children].forEach((li, i) => {
    const k = VIEWS.indexOf(view);
    li.className = i < k ? 'done' : i === k ? 'on' : '';
  });
  $('dock').hidden = view === 'res';
  if (view === 'diet') renderDiets();
  if (view === 'pick') renderPick();
  window.scrollTo(0, 0);
}

window.addEventListener('popstate', e => {
  const wasOpen = $('ov').classList.contains('open');
  hideModal();
  const v = (e.state && e.state.view) || 'diet';
  if (!(wasOpen && v === S.view)) setView(v);
});

/* ---------- шаг 1: диеты ---------- */
function renderDiets() {
  const kinds = Object.keys(S.kinds);
  $('diets').innerHTML = kinds.map(k => {
    const list = S.diets.filter(d => d.kind === k);
    if (!list.length) return '';
    return `<div class="dkind">${esc(S.kinds[k])}</div><div class="dgrid">${list.map(d => `
      <button class="dcard ${S.dietSel.has(d.id) ? 'on' : ''}" data-act="diet" data-id="${esc(d.id)}" aria-pressed="${S.dietSel.has(d.id)}">
        <b>${esc(d.name)}</b>
        <small>${esc(d.description)}</small>
        <small class="ex">Исключает: ${esc(d.excludes.join(', ') || '—')}</small>
      </button>`).join('')}</div>`;
  }).join('');
  const n = S.dietSel.size;
  $('go').textContent = n ? `Далее · выбрано: ${n} →` : 'Без ограничений — далее →';
  $('go').disabled = false;
  const local = ['localhost', '127.0.0.1'].includes(location.hostname);
  $('phone').hidden = !(S.lan && local);
  if (S.lan && local) $('phone').innerHTML = `Открыть на телефоне (в той же Wi-Fi сети): <b>${esc(S.lan)}</b>`;
}

async function applyDiets() {
  const ids = [...S.dietSel];
  S.products = ids.length ? await api('/api/products?diets=' + encodeURIComponent(ids.join(','))) : S.all;
  const ok = new Set(S.products.map(p => p.product_id));
  S.removed = [...S.chosen].filter(id => !ok.has(id)).map(id => (S.all.find(p => p.product_id === id) || {}).name).filter(Boolean);
  [...S.chosen].forEach(id => { if (!ok.has(id)) S.chosen.delete(id); });
  store.set('cai.diets', ids);
}

/* ---------- шаг 2: продукты ---------- */
function renderPick() {
  const q = norm($('q').value.trim());
  const chip = p => `<button class="chip ${S.chosen.has(p.product_id) ? 'on' : ''}" data-act="prod" data-id="${p.product_id}">${esc(p.name)}</button>`;
  const names = S.diets.filter(d => S.dietSel.has(d.id));
  const hidden = S.all.length - S.products.length;
  $('ctx').innerHTML =
    (names.length ? names.map(d => `<span class="pill">${esc(d.name)}</span>`).join('') +
      `<span>скрыто продуктов: ${hidden}</span>` : '<span>Диеты не выбраны</span>') +
    ` <button class="btn" data-act="to-diet">Изменить диету</button>` +
    (S.removed.length ? `<div class="warnbox">Убрано из выбранного из-за диеты: ${esc(S.removed.join(', '))}</div>` : '');
  $('sel').innerHTML = S.products.filter(p => S.chosen.has(p.product_id)).map(chip).join('');
  const rest = S.products.filter(p => !S.chosen.has(p.product_id) && norm(p.name).includes(q));
  $('all').innerHTML = rest.map(chip).join('') || (q ? '<p class="empty">Ничего не найдено.</p>' : '');
  $('go').disabled = !S.chosen.size;
  $('go').textContent = `Найти рецепты (${S.chosen.size})`;
}

/* ---------- шаг 3: рецепты ---------- */
async function find() {
  $('go').disabled = true;
  try {
    const r = await api('/api/recommend', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({products: [...S.chosen], diets: [...S.dietSel]})
    });
    S.res = r;
    const names = S.diets.filter(d => S.dietSel.has(d.id)).map(d => d.name);
    $('resnote').textContent = names.length
      ? `Диеты: ${names.join(', ')}. Рецептов скрыто из-за диеты: ${r.hidden_by_diet}.` : '';
    grid('ready', r.ready_now, 'Нет рецептов, для которых хватает всех продуктов.');
    grid('buy', r.need_to_buy, 'Ничего не найдено.');
    nav('res');
    watchCards();
  } catch (e) {
    alert('Не удалось найти рецепты: ' + e.message);
  } finally {
    $('go').disabled = !S.chosen.size;
  }
}

function grid(id, list, emptyText) {
  $(id).innerHTML = list.length ? list.map(x => `
    <button class="card" data-act="recipe" data-id="${x.recipe_id}">
      <div class="ph" id="ph${x.recipe_id}"></div>
      <div class="cb"><h3>${esc(x.title)}</h3>
        <div class="time" id="t${x.recipe_id}">загрузка…</div>
        <div class="ing">${x.matched_names.map(n => `<span class="have">${esc(n)}</span>`).join('')}${x.missing_names.map(n => `<span class="miss">${esc(n)}</span>`).join('')}</div>
      </div></button>`).join('') : `<p class="empty">${emptyText}</p>`;
}

function fetchDetails(id) {
  if (!S.details[id]) {
    S.details[id] = api('/api/recipe/' + id).then(d => {
      if (d.error) delete S.details[id];  // нет связи с сайтом — при следующем открытии попробуем снова
      return d;
    }).catch(e => { delete S.details[id]; return {title: '', ingredient_lines: [], steps: [], error: e.message}; });
  }
  return S.details[id];
}

/* Фото и время карточки грузим только для тех, что на экране и в двух рядах ниже. Шаги — только при открытии рецепта. */
let io = null;
const pending = new Map();   // карточка -> таймер: быстро пролистанные мимо карточки не запрашиваем

function applyPreview(id, d) {
  const ph = $('ph' + id); if (ph && d.image) ph.style.backgroundImage = `url("${img(d.image)}")`;
  const t = $('t' + id); if (t) t.textContent = fmt(d.minutes);
}

function loadPreview(id) {
  if (S.previews[id]) return S.previews[id];
  S.previews[id] = api('/api/preview/' + id).then(d => {
    if (d.error) delete S.previews[id];   // нет связи — попробуем снова, когда карточка опять попадёт в зону
    else applyPreview(id, d);
    return d;
  }).catch(() => { delete S.previews[id]; });
  return S.previews[id];
}

function watchCards() {
  if (io) io.disconnect();
  pending.forEach(clearTimeout); pending.clear();
  const cards = [...document.querySelectorAll('#ready .card, #buy .card')];
  if (!cards.length) return;
  const rowH = cards[0].offsetHeight + 16;   // высота карточки + отступ сетки
  io = new IntersectionObserver(entries => entries.forEach(e => {
    const card = e.target, id = Number(card.dataset.id);
    if (e.isIntersecting) {
      if (S.previews[id] || pending.has(card)) return;
      pending.set(card, setTimeout(() => { pending.delete(card); io.unobserve(card); loadPreview(id); }, 200));
    } else if (pending.has(card)) {
      clearTimeout(pending.get(card)); pending.delete(card);
    }
  }), {rootMargin: `0px 0px ${2 * rowH}px 0px`});   // экран + два ряда вниз
  cards.forEach(c => io.observe(c));
}

/* ---------- карточка рецепта ---------- */
async function openRecipe(id) {
  history.pushState({view: S.view, modal: id}, '');
  $('ov').classList.add('open'); document.body.classList.add('lock');
  $('det').innerHTML = '<div class="sheet-body"><p>Загрузка…</p></div>';
  const d = await fetchDetails(id);
  if (!$('ov').classList.contains('open')) return;  // успели закрыть
  if (!d.error) applyPreview(id, d);
  renderDet(d, id);
}

function renderDet(d, id) {
  const card = [...S.res.ready_now, ...S.res.need_to_buy].find(x => x.recipe_id === id) || {};
  const title = d.title || card.title || 'Рецепт';
  const steps = d.steps || [];
  $('det').innerHTML = `
    <div class="sheet-top"><button class="icon-btn" data-act="close" aria-label="Закрыть">×</button><span>${esc(title)}</span></div>
    <div class="sheet-body">
      <h2>${esc(title)}</h2>
      ${d.image ? `<img class="hero" src="${img(d.image)}" alt="">` : ''}
      <p>Время приготовления: ${fmt(d.minutes)}</p>
      <h3>Продукты</h3>
      <ul class="lines">${(d.ingredient_lines || card.ingredient_lines || []).map(l => `<li>${esc(l)}</li>`).join('')}</ul>
      <h3>Приготовление</h3>
      ${steps.length ? `<ol class="feed">${steps.map((s, i) => `
        <li><span class="num">${i + 1}</span><div class="stxt"><p>${esc(s.text)}</p>${s.image ? `<img loading="lazy" src="${img(s.image)}" alt="">` : ''}</div></li>`).join('')}</ol>`
        : `<p class="empty">Шаги не удалось загрузить${d.error ? ' (нет связи с сайтом)' : ''}.</p>`}
      <p><a data-ext href="${esc(d.source_url || card.source_url || '#')}" target="_blank" rel="noopener">Открыть рецепт на Povarenok.ru</a></p>
    </div>`;
  $('det').scrollTop = 0;
}

function hideModal() { $('ov').classList.remove('open'); document.body.classList.remove('lock'); }
function closeModal() {
  if (history.state && history.state.modal) history.back(); else hideModal();
}

/* ---------- события ---------- */
document.addEventListener('click', e => {
  if (e.target === $('ov')) return closeModal();
  const ext = e.target.closest('a[data-ext]');
  if (ext && window.pywebview && window.pywebview.api && window.pywebview.api.open_external) {
    e.preventDefault(); return window.pywebview.api.open_external(ext.href);
  }
  const t = e.target.closest('[data-act]'); if (!t) return;
  const id = t.dataset.id;
  switch (t.dataset.act) {
    case 'diet': S.dietSel.has(id) ? S.dietSel.delete(id) : S.dietSel.add(id); renderDiets(); break;
    case 'prod': { const n = Number(id); S.chosen.has(n) ? S.chosen.delete(n) : S.chosen.add(n); S.removed = []; renderPick(); break; }
    case 'recipe': openRecipe(Number(id)); break;
    case 'close': closeModal(); break;
    case 'to-pick': nav('pick'); break;
    case 'to-diet': nav('diet'); break;
  }
});

$('go').onclick = async () => {
  if (S.view === 'diet') {
    $('go').disabled = true;
    try { await applyDiets(); nav('pick'); }
    catch (e) { alert('Не удалось применить диету: ' + e.message); $('go').disabled = false; }
  } else if (S.view === 'pick') find();
};
$('q').oninput = renderPick;
document.addEventListener('keydown', e => { if (e.key === 'Escape' && $('ov').classList.contains('open')) closeModal(); });

init();
