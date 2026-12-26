'use strict';

const $ = (id) => document.getElementById(id);
const state = {
  projectPath: null,
  scan: null,
  inputs: [],        // 本地素材对应的输入定义（含 local_id）
  synced: {},        // local_id -> {key, number, title, type}
  sdSelected: new Set(), // 勾选要上 Stream Deck 的 Vmix 源 key
  sdAudioSelected: new Set(), // 勾选要上 Stream Deck（子菜单按钮）的音频源 key
  vmixInputs: [],    // 当前 Vmix 全部源
  vmixConnected: false,
  sdTargetConnected: false, // Stream Deck MCP 是否可用
  dynamics: [],      // 动态数据源（人名条等）
  titleSig: null,    // 上次看到的 Vmix 标题源签名
};

function toast(msg) {
  const t = $('toast');
  t.className = 'toast';
  t.textContent = msg;
  t.classList.remove('hidden');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add('hidden'), 2600);
}

async function api(path, options) {
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || '请求失败');
  return data;
}

function escHtml(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function fmtSize(n) {
  if (!n) return '';
  return n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : (n / 1024).toFixed(0) + ' KB';
}

/* ---------- 素材清单（本地） ---------- */
function renderScan(scan, inputs, synced) {
  state.scan = scan;
  state.inputs = inputs || [];
  state.synced = synced || {};
  const projName = scan.project_root.split(/[\\/]/).pop() || '项目';
  const s = scan.summary;
  $('scan-summary').textContent = `${projName}：${s.root_count} 项 · ${s.group_count} 组`;
  $('scan-summary').title = `${projName}：${s.root_count} 个素材 · ${s.group_count} 个分组`;
  $('scan-summary').classList.remove('hidden');
  $('btn-sync-all').disabled = false;

  const list = $('material-list');
  list.innerHTML = '';
  const kindLabel = { video: '视频', image: '图片', audio: '音频', excel: '表格', other: '其他' };

  if (scan.root_items.length) {
    const g = document.createElement('div');
    g.className = 'mat-group';
    g.innerHTML = '<div class="mat-group-title">根目录 · 单独播放</div>';
    const mediaItems = scan.root_items.filter(i => i.kind !== 'excel');
    if (mediaItems.length) {
      mediaItems.forEach(i => {
        g.appendChild(makeMatRow(i, `file:${i.relpath}`, kindLabel[i.kind] || i.kind, fmtSize(i.size)));
      });
      list.appendChild(g);
    }
  }

  scan.loop_groups.forEach(group => {
    const g = document.createElement('div');
    g.className = 'mat-group';
    g.innerHTML = `<div class="mat-group-title">循环组 · ${group.name}（${group.count} 项，作为 1 个 List 源）</div>`;
    g.appendChild(makeMatRow({ name: group.name }, `group:${group.name}`, 'VideoList 循环', `${group.count} 个视频`));
    list.appendChild(g);
  });

  if (scan.warnings.length) {
    const w = document.createElement('div');
    w.className = 'mat-group-title';
    w.style.color = 'var(--amber)';
    w.textContent = '注意：' + scan.warnings.join('；');
    list.appendChild(w);
  }
}

function makeMatRow(item, localId, kindText, sizeText) {
  const d = document.createElement('div');
  d.className = 'mat-item';
  const info = document.createElement('div');
  info.className = 'mat-info';
  const nameEl = document.createElement('span');
  nameEl.className = 'mat-name';
  nameEl.textContent = item.name;
  const kindEl = document.createElement('span');
  kindEl.className = 'kind';
  kindEl.textContent = kindText + (sizeText ? ' · ' + sizeText : '');
  info.append(nameEl, kindEl);
  d.appendChild(info);

  const actions = document.createElement('div');
  actions.className = 'mat-actions';
  const ren = document.createElement('button');
  ren.className = 'btn tiny ghost';
  ren.textContent = '改名';
  ren.title = localId.indexOf('group:') === 0
    ? '重命名这个循环组文件夹；若已同步 Vmix，对应源标题也会一起改'
    : '重命名这个本地文件（扩展名不变）；若已同步 Vmix，对应源标题也会一起改';
  ren.onclick = () => startMaterialRename(d, info, nameEl, actions, item, localId);
  actions.appendChild(ren);
  const syncedInfo = state.synced[localId];
  if (syncedInfo) {
    const tag = document.createElement('span');
    tag.className = 'synced-tag';
    tag.textContent = `已同步 #${syncedInfo.number}`;
    actions.appendChild(tag);
    const del = document.createElement('button');
    del.className = 'btn tiny danger';
    del.textContent = '从 Vmix 删除';
    del.onclick = () => removeFromVmix(localId, del);
    actions.appendChild(del);
  } else {
    const add = document.createElement('button');
    add.className = 'btn tiny primary';
    add.textContent = '同步到 Vmix';
    add.onclick = () => addToVmix(localId, add);
    actions.appendChild(add);
  }
  d.appendChild(actions);
  return d;
}

/* ---------- 本地素材行内改名 ---------- */
function startMaterialRename(row, info, nameEl, actions, item, localId) {
  if (row.querySelector('.rename-input')) return;
  const oldName = item.name;
  const isGroup = localId.indexOf('group:') === 0;
  nameEl.classList.add('hidden');
  const inp = document.createElement('input');
  inp.type = 'text';
  inp.className = 'rename-input';
  inp.value = oldName;
  inp.maxLength = 80;
  inp.title = isGroup ? '新的循环组文件夹名' : '新的素材名（扩展名保持不变）';
  info.insertBefore(inp, nameEl.nextSibling);

  const oldBtns = Array.from(actions.children);
  oldBtns.forEach(b => b.classList.add('hidden'));
  const save = document.createElement('button');
  save.type = 'button'; save.className = 'btn tiny primary'; save.textContent = '保存';
  const cancel = document.createElement('button');
  cancel.type = 'button'; cancel.className = 'btn tiny ghost'; cancel.textContent = '取消';
  actions.append(save, cancel);

  const restore = () => {
    inp.remove(); nameEl.classList.remove('hidden');
    save.remove(); cancel.remove();
    oldBtns.forEach(b => b.classList.remove('hidden'));
  };
  cancel.onclick = restore;
  inp.onkeydown = (e) => {
    if (e.key === 'Enter') { e.preventDefault(); save.click(); }
    else if (e.key === 'Escape') { e.preventDefault(); restore(); }
  };
  save.onclick = async () => {
    const val = inp.value.trim();
    if (!val) { toast('名称不能为空'); inp.focus(); return; }
    if (val === oldName) { restore(); return; }
    const tip = isGroup
      ? `把循环组文件夹「${oldName}」改名为「${val}」？\n磁盘上的文件夹会一起改名；若该组已同步 Vmix，对应源标题也会改为新名称。`
      : `把本地素材「${oldName}」改名为「${val}」？\n磁盘上的文件会一起改名（扩展名不变）；若已同步 Vmix，对应源标题也会改为新文件名。`;
    if (!confirm(tip)) return;
    save.disabled = true; save.textContent = '保存中…'; cancel.disabled = true; inp.disabled = true;
    try {
      const data = await api('/api/material/rename', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ local_id: localId, name: val }),
      });
      state.synced = data.synced || {};
      renderScan(data.scan, data.inputs, state.synced);
      await refreshVmixSources();
      let msg = `已改名为「${data.name}」`;
      if (data.vmix && data.vmix.attempted) {
        msg += data.vmix.ok ? '，Vmix 源标题已同步修改' : '（Vmix 源标题未生效，仍是「' + (data.vmix.title || '') + '」）';
      }
      toast(msg);
    } catch (err) {
      toast('改名失败：' + err.message);
      save.disabled = false; save.textContent = '保存'; cancel.disabled = false; inp.disabled = false;
      inp.focus(); inp.select();
    }
  };
  inp.focus();
  setTimeout(() => inp.select(), 0);
}

async function addToVmix(localId, btn) {
  if (!state.vmixConnected) { toast('Vmix 未连接，无法同步'); return; }
  const orig = btn.textContent;
  btn.textContent = '同步中…'; btn.disabled = true;
  try {
    const data = await api('/api/vmix/add', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ local_id: localId }),
    });
    if (!data.ok) throw new Error(data.resp || 'Vmix 返回失败');
    state.synced = data.synced;
    toast(`已同步：${data.actual_title || localId}（#${data.number}）`);
    renderScan(state.scan, state.inputs, state.synced);
    await refreshVmixSources();
  } catch (err) {
    toast('同步失败：' + err.message);
    btn.textContent = orig; btn.disabled = false;
  }
}

async function removeFromVmix(localId, btn) {
  if (!confirm('从 Vmix 中删除这个源？')) return;
  const orig = btn.textContent;
  btn.textContent = '删除中…'; btn.disabled = true;
  try {
    const data = await api('/api/vmix/remove', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ local_id: localId }),
    });
    if (!data.ok) throw new Error(data.resp || 'Vmix 返回失败');
    state.synced = data.synced;
    toast('已从 Vmix 删除');
    renderScan(state.scan, state.inputs, state.synced);
    await refreshVmixSources();
  } catch (err) {
    toast('删除失败：' + err.message);
    btn.textContent = orig; btn.disabled = false;
  }
}

$('btn-sync-all').addEventListener('click', async () => {
  if (!state.vmixConnected) { toast('Vmix 未连接，无法同步'); return; }
  const todo = state.inputs.filter(i => !state.synced[i.local_id]);
  if (!todo.length) { toast('所有素材都已同步'); return; }
  if (!confirm(`将同步 ${todo.length} 个素材到 Vmix（已同步的会跳过），继续？`)) return;
  const btn = $('btn-sync-all');
  btn.disabled = true; btn.textContent = '同步中…';
  let ok = 0;
  for (const i of todo) {
    try {
      const data = await api('/api/vmix/add', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ local_id: i.local_id }),
      });
      if (data.ok) { state.synced = data.synced; ok++; }
    } catch (e) {}
  }
  btn.textContent = '全部同步到Vmix'; btn.disabled = false;
  toast(`已同步 ${ok}/${todo.length} 个`);
  renderScan(state.scan, state.inputs, state.synced);
  await refreshVmixSources();
});

/* ---------- Vmix 源列表（管理 + 勾选） ---------- */
// 标题源（人名条/GT/Xaml）签名：用于检测「Vmix 里新增/删除人名条源」
function titleSignature(inputs) {
  const t = inputs.filter(x => ['GT', 'Xaml', 'Title', 'PowerPoint'].includes(x.type));
  return t.map(x => `${x.number}:${x.key}:${x.type}:${x.title}`).sort().join('|');
}

async function discoverDynamics(notify) {
  try {
    const d = await api('/api/dynamic/discover', { method: 'POST' });
    state.dynamics = d.dynamics || [];
    renderDynamics(state.dynamics);
    if (notify && d.added) {
      toast(`已为 ${d.added} 个人名条/标题源生成对应 Excel，填写保存后自动同步`);
    }
  } catch (e) {}
}

async function refreshVmixSources() {
  try {
    const info = await api('/api/vmix/info');
    state.vmixConnected = info.connected;
    state.vmixInputs = info.inputs || [];
    if (state.scan) state.synced = info.synced || state.synced;
    // 清理已不存在的勾选
    const keys = new Set(state.vmixInputs.map(x => x.key));
    state.sdSelected = new Set([...state.sdSelected].filter(k => keys.has(k)));
    // 自愈：任何原因导致本地素材区被清空时，用已恢复的状态重新绘制
    if (state.scan && !$('material-list').querySelector('.mat-item')) {
      renderScan(state.scan, state.inputs, state.synced);
    }
    // Vmix 中标题源发生变化（如新建人名条）→ 自动生成/更新对应 Excel
    const sig = titleSignature(state.vmixInputs);
    if (state.scan && sig !== state.titleSig) {
      state.titleSig = sig;
      await discoverDynamics(true);
    }
    renderVmixSources();
    await loadCsvSources();
  } catch (e) {}
}

function renderVmixSources() {
  const box = $('vmix-source-list');
  // 正在行内改名时不重绘（后台每 5 秒刷新源列表，重绘会吞掉输入框）
  if (box.querySelector('.rename-input')) return;
  const inputs = state.vmixInputs;
  $('vmix-source-count').textContent = `${inputs.length} 个源`;
  if (!inputs.length) {
    box.innerHTML = '<div class="empty">' + (state.vmixConnected ? 'Vmix 中暂无源' : 'Vmix 未连接') + '</div>';
    return;
  }
  box.innerHTML = '';
  inputs.forEach(src => {
    const row = document.createElement('div');
    row.className = 'vmix-src-row' + (state.sdSelected.has(src.key) ? ' selected' : '');
    const chk = document.createElement('input');
    chk.type = 'checkbox';
    chk.checked = state.sdSelected.has(src.key);
    chk.onchange = () => {
      if (chk.checked) state.sdSelected.add(src.key); else state.sdSelected.delete(src.key);
      row.classList.toggle('selected', chk.checked);
      updateSdCount();
    };
    const label = document.createElement('span');
    label.className = 'vmix-src-label';
    const numEl = document.createElement('b');
    numEl.textContent = `#${src.number}`;
    const titleEl = document.createElement('span');
    titleEl.className = 'vmix-src-title';
    titleEl.textContent = src.title || '(无标题)';
    const kindEl = document.createElement('span');
    kindEl.className = 'kind';
    kindEl.textContent = (src.type || '') + (src.loop === 'True' ? ' · 循环' : '');
    label.append(numEl, titleEl, kindEl);
    const ren = document.createElement('button');
    ren.type = 'button'; ren.className = 'btn tiny ghost'; ren.textContent = '改名';
    ren.title = '修改这个源在 Vmix 里的显示名称';
    const del = document.createElement('button');
    del.className = 'btn tiny danger';
    del.textContent = '删除';
    del.onclick = () => removeVmixKey(src.key, del);
    ren.onclick = () => startVmixRename(row, label, src, ren, del, chk);
    row.append(chk, label, ren, del);
    box.appendChild(row);
  });
  $('chk-select-all').checked = inputs.length > 0 && inputs.every(x => state.sdSelected.has(x.key));
  updateSdCount();
}

/* ---------- Vmix 源行内改名 ---------- */
function startVmixRename(row, label, src, renBtn, delBtn, chk) {
  if (row.querySelector('.rename-input')) return;
  const oldTitle = src.title || '';
  label.innerHTML = '';
  const numEl = document.createElement('b');
  numEl.textContent = `#${src.number}`;
  const inp = document.createElement('input');
  inp.type = 'text';
  inp.className = 'rename-input vmix-rename-input';
  inp.value = oldTitle;
  inp.maxLength = 80;
  inp.title = 'Vmix 里这个源的显示名称';
  label.append(numEl, inp);
  renBtn.classList.add('hidden');
  delBtn.classList.add('hidden');
  chk.disabled = true;
  const save = document.createElement('button');
  save.type = 'button'; save.className = 'btn tiny primary'; save.textContent = '保存';
  const cancel = document.createElement('button');
  cancel.type = 'button'; cancel.className = 'btn tiny ghost'; cancel.textContent = '取消';
  row.append(save, cancel);
  const restore = () => { inp.remove(); renderVmixSources(); };
  cancel.onclick = restore;
  inp.onkeydown = (e) => {
    if (e.key === 'Enter') { e.preventDefault(); save.click(); }
    else if (e.key === 'Escape') { e.preventDefault(); restore(); }
  };
  save.onclick = async () => {
    const val = inp.value.trim();
    if (!val) { toast('名称不能为空'); inp.focus(); return; }
    if (val === oldTitle) { restore(); return; }
    const isTitle = ['GT', 'Xaml', 'Title', 'PowerPoint'].includes(src.type);
    let tip = `把 Vmix 源 #${src.number} 的名称从「${oldTitle}」改为「${val}」？`;
    if (isTitle) tip += '\n这是人名条/标题类源：它对应的 Excel 文件名保持不变。';
    if (state.sdSelected.has(src.key)) tip += '\n该源已勾选 Stream Deck，按钮文字要等下次「同步到 Stream Deck」才会更新。';
    if (!confirm(tip)) return;
    save.disabled = true; save.textContent = '保存中…'; cancel.disabled = true; inp.disabled = true;
    let data;
    try {
      data = await api('/api/vmix/rename', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: src.key, title: val }),
      });
    } catch (err) {
      toast('改名失败：' + err.message);
      save.disabled = false; save.textContent = '保存'; cancel.disabled = false; inp.disabled = false;
      inp.focus(); inp.select();
      return;
    }
    // 改名已生效：先收起行内输入框再刷新；否则 renderVmixSources 的「编辑中不重绘」保护
    // 会让整行一直停在「保存中…」
    inp.remove(); save.remove(); cancel.remove();
    const hit = state.vmixInputs.find(x => x.key === src.key);
    if (hit) hit.title = data.title;
    renderVmixSources();
    toast(`Vmix 源 #${data.number} 已改名为「${data.title}」`);
    await refreshVmixSources();
  };
  inp.focus();
  setTimeout(() => inp.select(), 0);
}

function updateSdCount() {
  const n = state.sdSelected.size;
  const na = state.sdAudioSelected.size;
  const total = n + na;
  $('sd-count').textContent = na ? `已选 ${total} 个（含 ${na} 路音频）` : `已选 ${total} 个`;
  $('btn-download-sd').disabled = total === 0;
  $('btn-sd-sync').disabled = total === 0 || !state.sdTargetConnected;
  audioUpdateCount();
}

async function loadSdTarget() {
  try {
    const t = await api('/api/streamdeck/target');
    state.sdTargetConnected = !!t.connected;
    if (t.connected) {
      // 展示层统一为 Vmix（首字母大写）；Stream Deck 中真实 profile 名保持原值不变
      const profileLabel = t.profile ? t.profile[0].toUpperCase() + t.profile.slice(1) : t.profile;
      $('sd-target').innerHTML = `目标：<b>${t.device}</b> · profile「<b>${profileLabel}</b>」· ${t.columns}×${t.rows} · 当前 ${t.total_actions} 个按钮`;
      $('sd-target').className = 'sd-target ok';
    } else {
      $('sd-target').textContent = 'Stream Deck 未连接：' + (t.error || '未检测到');
      $('sd-target').className = 'sd-target err';
    }
    updateSdCount();
  } catch (e) {}
}

async function removeVmixKey(key, btn) {
  if (!confirm('从 Vmix 中删除这个源？')) return;
  btn.textContent = '删除中…'; btn.disabled = true;
  try {
    const data = await api('/api/vmix/remove', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: key }),
    });
    if (!data.ok) throw new Error(data.resp || 'Vmix 返回失败');
    state.synced = data.synced;
    state.sdSelected.delete(key);
    toast('已删除 #源');
    if (state.scan) renderScan(state.scan, state.inputs, state.synced);
    await refreshVmixSources();
  } catch (err) {
    toast('删除失败：' + err.message);
    btn.textContent = '删除'; btn.disabled = false;
  }
}

$('btn-refresh-vmix').addEventListener('click', async () => {
  await refreshVmixSources();
  await discoverDynamics(false); // 显式刷新时也检查/生成人名条 Excel
  await detectVmix();
  toast('源列表已刷新');
});
$('chk-select-all').addEventListener('change', (e) => {
  if (e.target.checked) state.vmixInputs.forEach(x => state.sdSelected.add(x.key));
  else state.sdSelected.clear();
  renderVmixSources();
});

/* ---------- Stream Deck ---------- */
$('btn-sd-preview').addEventListener('click', async () => {
  if (!state.sdSelected.size) { toast('请先勾选要上 Stream Deck 的源'); return; }
  try {
    const data = await api('/api/streamdeck/buttons', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys: [...state.sdSelected] }),
    });
    const box = $('sd-preview');
    box.innerHTML = `<div class="sd-preview-head">将生成 ${data.button_count} 个按钮</div>` +
      data.buttons.map(b => `<div class="sd-btn"><span>${b.index + 1}</span> ${b.label} <span class="kind">${b.hint}</span></div>`).join('');
    box.classList.remove('hidden');
    toast('预览已生成');
  } catch (err) { toast('生成失败：' + err.message); }
});

$('btn-download-sd').addEventListener('click', async () => {
  // 先把勾选同步到后端，再下载
  try {
    await api('/api/streamdeck/buttons', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys: [...state.sdSelected] }),
    });
    window.location.href = '/api/streamdeck/download';
  } catch (err) { toast('失败：' + err.message); }
});

$('btn-sd-sync').addEventListener('click', async () => {
  const n = state.sdSelected.size;
  const na = state.sdAudioSelected.size;
  if (!n && !na) { toast('请先勾选要同步的源或音频'); return; }
  if (!confirm(`将把勾选的画面源 ${n} 个、音频 ${na} 路写入 Stream Deck 的 Vmix 配置页：` +
    `覆盖上次同步的按钮并删除多余的，保留你手动配置的其它按钮。` +
    (na ? `\n每路音频是一个文件夹按钮，按一下打开子菜单（M / A / B 与静音开关）。` : '') + `\n继续？`)) return;
  const btn = $('btn-sd-sync');
  const orig = btn.textContent;
  btn.textContent = '同步中…'; btn.disabled = true;
  try {
    const data = await api('/api/streamdeck/sync', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys: [...state.sdSelected], audio_keys: [...state.sdAudioSelected] }),
    });
    const box = $('sd-sync-result');
    const okList = data.written.filter(w => w.ok);
    box.innerHTML = `已覆盖同步：删除上次按钮 <b>${data.deleted ?? 0}</b> 个，写入 <b>${data.success}/${data.total}</b> 个到「${data.profile}」：<br>` +
      okList.map(w => w.kind === 'audio'
        ? `♫ ${w.title} → 键位(${w.col},${w.row})，子菜单含 M/A/B/静音${w.controls && w.controls.every(c => c.ok) ? '' : '（部分开关写入失败）'}`
        : `${w.title} → 键位(${w.col},${w.row})${w.icon === false ? '（预览图生成失败）' : ''}`).join('<br>');
    box.classList.remove('hidden');
    loadSdTarget(); // 同步后刷新「当前 N 个按钮」等信息
    toast(`同步完成：${data.success}/${data.total} 个按钮`);
  } catch (err) {
    toast('同步失败：' + err.message);
  } finally {
    btn.textContent = orig; btn.disabled = false;
    updateSdCount();
  }
});

/* ---------- 粘贴文本 → 写入具体人名条源对应的 CSV ---------- */
let csvSourcesCache = [];

function updateCsvHint() {
  const sel = $('csv-source-select');
  if (!sel) return;
  if (!csvSourcesCache.length) {
    sel.title = '将写入 人名条.csv，之后自行导入 Vmix。';
    return;
  }
  const cur = csvSourcesCache.find(s => s.key === sel.value) || csvSourcesCache[0];
  sel.title = `将覆盖写入「${cur.csv}」（Vmix #${cur.number} ${cur.title}），之后自行导入 Vmix。` +
    (csvSourcesCache.length > 1 ? ` 共 ${csvSourcesCache.length} 个源，请先选具体哪一个。` : '');
}

async function loadCsvSources() {
  const sel = $('csv-source-select');
  try {
    const d = await api('/api/csv/sources');
    csvSourcesCache = d.sources || [];
    const keep = sel.value;
    sel.innerHTML = '';
    if (!csvSourcesCache.length) {
      const o = document.createElement('option');
      o.value = ''; o.textContent = '（未发现人名条源，将写入通用 人名条.csv）';
      sel.appendChild(o);
    } else {
      csvSourcesCache.forEach(s => {
        const o = document.createElement('option');
        o.value = s.key;
        o.textContent = `Vmix #${s.number} · ${s.title} → ${s.csv}`;
        sel.appendChild(o);
      });
      if (keep && csvSourcesCache.some(s => s.key === keep)) sel.value = keep;
    }
    updateCsvHint();
  } catch (e) {}
}

$('csv-source-select').addEventListener('change', updateCsvHint);

$('btn-csv-fill').addEventListener('click', async () => {
  const text = $('csv-paste-input').value;
  const res = $('csv-fill-result');
  if (!text.trim()) { toast('请先粘贴人名文本'); return; }
  if (csvSourcesCache.length > 1 && !$('csv-source-select').value) {
    toast('请先选择要写入哪个人名条源'); return;
  }
  const btn = $('btn-csv-fill');
  const orig = btn.textContent;
  btn.textContent = 'AI 识别中…'; btn.disabled = true;
  res.className = 'csv-fill-result';
  res.textContent = '正在让 AI 理解文本并整理人名…';
  try {
    const data = await api('/api/csv/fill', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text, root: $('path-input').value.trim(),
        source: $('csv-source-select').value,
      }),
    });
    const preview = data.preview || [];
    const lines = preview.map(p => {
      const cells = (p.cells || []).filter(Boolean).map(escHtml).join(' ／ ');
      return `<div>${cells || escHtml(p.name)}</div>`;
    }).join('');
    const more = data.count > preview.length ? `<div>… 共 ${data.count} 条</div>` : '';
    const mode = data.ai
      ? 'AI 解析'
      : '本地规则解析' + (data.note ? `（${escHtml(data.note)}）` : '');
    res.innerHTML = `已写入 <b>${data.count}</b> 条到 <b>${escHtml(data.csv)}</b>` +
      (data.source ? `（Vmix #${escHtml(data.source.number)}）` : '') +
      ` · ${mode}；请在 Vmix 人名条数据源里重新导入该 CSV。` +
      `<div class="csv-preview">${lines}${more}</div>`;
    res.className = 'csv-fill-result ok';
    toast(`已写入 ${data.count} 条到 ${data.csv}，请在 Vmix 里重新导入`);
    loadCsvSources();
  } catch (err) {
    res.textContent = '失败：' + err.message;
    res.className = 'csv-fill-result err';
    toast('写入 CSV 失败：' + err.message);
  } finally {
    btn.textContent = orig; btn.disabled = false;
  }
});

/* ---------- 人名粘贴框语音输入：麦克风图标录音 → 语音识别接口转文字（后台 /api/llm/asr） ---------- */
let voiceRecorder = null;
let voiceRecChunks = [];
let voiceActive = false;
let voiceBusy = false;
let voiceByAlt = false;
let voiceBase = '';
let voiceEndTimer = null;

function voiceViewActive() {
  const v = $('view-project');
  return !!v && !v.classList.contains('hidden');
}

function setVoiceUI(mode) {
  // mode: 'idle' | 'recording' | 'busy'
  voiceActive = mode === 'recording';
  const b = $('btn-csv-voice');
  if (!b) return;
  b.classList.toggle('recording', mode === 'recording');
  b.classList.toggle('busy', mode === 'busy');
  b.disabled = mode === 'busy';
  b.title = mode === 'recording'
    ? '正在录音…再点一次结束并识别（或松开 Alt）'
    : mode === 'busy'
      ? '正在识别语音…'
      : '语音输入：点击开始/停止；长按 Alt 说话松开结束；Ctrl+D 切换';
}

function blobToWav(blob) {
  // MediaRecorder 默认产出的 webm/ogg 部分平台不支持；这里统一转成 16 位 PCM WAV 交给后端语音识别。
  return new Promise((resolve) => {
    if (!blob.type || blob.type.indexOf('audio/wav') < 0) {
      const fr = new FileReader();
      fr.onload = () => {
        const ac = new (window.AudioContext || window.webkitAudioContext)();
        ac.decodeAudioData(fr.result).then((buf) => {
          resolve(encodeWav(buf));
        }).catch(() => resolve(blob));
      };
      fr.onerror = () => resolve(blob);
      fr.readAsArrayBuffer(blob);
    } else {
      resolve(blob);
    }
  });
}

function encodeWav(audioBuf) {
  const numCh = Math.min(2, audioBuf.numberOfChannels);
  const sampleRate = audioBuf.sampleRate;
  const samples = audioBuf.getChannelData(0);
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };
  writeStr(0, 'RIFF'); view.setUint32(4, 36 + samples.length * 2, true); writeStr(8, 'WAVE');
  writeStr(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, numCh, true);
  view.setUint32(24, sampleRate, true); view.setUint32(28, sampleRate * numCh * 2, true);
  view.setUint16(32, numCh * 2, true); view.setUint16(34, 16, true);
  writeStr(36, 'data'); view.setUint32(40, samples.length * 2, true);
  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
  }
  return new Blob([view], { type: 'audio/wav' });
}

async function startVoice(byAlt) {
  if (voiceActive || voiceBusy) return;
  const el = $('csv-paste-input');
  voiceBase = el ? el.value.trim() : '';
  voiceByAlt = !!byAlt;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    toast('当前环境不支持麦克风，请使用 Chrome / Edge'); return;
  }
  if (typeof MediaRecorder === 'undefined') {
    toast('当前浏览器不支持录音'); return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    let mime = '';
    if (MediaRecorder.isTypeSupported('audio/webm')) mime = 'audio/webm';
    else if (MediaRecorder.isTypeSupported('audio/ogg')) mime = 'audio/ogg';
    else if (MediaRecorder.isTypeSupported('audio/mp4')) mime = 'audio/mp4';
    voiceRecorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    voiceRecChunks = [];
    voiceRecorder.ondataavailable = (e) => { if (e.data && e.data.size > 0) voiceRecChunks.push(e.data); };
    voiceRecorder.onstop = () => {
      stream.getTracks().forEach(t => t.stop());
      const blob = new Blob(voiceRecChunks, { type: voiceRecorder.mimeType || mime || 'audio/webm' });
      transcribeVoice(blob);
    };
    voiceRecorder.start();
    setVoiceUI('recording');
  } catch (err) {
    toast('无法访问麦克风：' + err.message);
    setVoiceUI('idle');
  }
}

async function transcribeVoice(blob) {
  voiceBusy = true;
  setVoiceUI('busy');
  try {
    const wav = await blobToWav(blob);
    const fd = new FormData();
    fd.append('file', wav, wav.type && wav.type.indexOf('wav') >= 0 ? 'voice.wav' : 'voice.webm');
    const resp = await fetch('/api/llm/asr', { method: 'POST', body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || '识别失败');
    const el = $('csv-paste-input');
    const sep = (voiceBase || '').indexOf('\n') >= 0 ? '\n' : ' ';
    el.value = [voiceBase, (data.text || '').trim()].filter(Boolean).join(sep);
    toast('语音识别完成，请核对人名后点「识别并写入 CSV」');
  } catch (err) {
    toast('语音识别失败：' + err.message);
  } finally {
    voiceBusy = false;
    voiceRecorder = null;
    setVoiceUI('idle');
  }
}

function stopVoice() {
  voiceByAlt = false;
  if (voiceRecorder && voiceRecorder.state === 'recording') {
    clearTimeout(voiceEndTimer);
    voiceEndTimer = setTimeout(() => {
      try { voiceRecorder.stop(); } catch (e) {}
    }, 80);
  } else if (!voiceBusy) {
    setVoiceUI('idle');
  }
}

function toggleVoice() { if (voiceActive) stopVoice(); else startVoice(false); }

if ($('btn-csv-voice')) $('btn-csv-voice').addEventListener('click', toggleVoice);
document.addEventListener('keydown', (e) => {
  if (!voiceViewActive()) return;
  if (e.key === 'Alt' && !e.repeat && !e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    startVoice(true);
  } else if (e.ctrlKey && !e.altKey && !e.metaKey && (e.key === 'd' || e.key === 'D')) {
    e.preventDefault();
    toggleVoice();
  }
});
document.addEventListener('keyup', (e) => {
  if (e.key === 'Alt' && voiceActive && voiceByAlt) {
    e.preventDefault();
    stopVoice();
  }
});
window.addEventListener('blur', () => { if (voiceActive && voiceByAlt) stopVoice(); });

/* ---------- 动态数据源（人名条） ---------- */
/* 6 区精简：只列出人名条文件与对应源，不展开具体人名，不再放 Excel 重读按钮 */
function renderDynamics(dynamics) {
  state.dynamics = dynamics || [];
  const box = $('dynamic-list');
  if (!state.dynamics.length) {
    box.innerHTML = '<div class="empty">扫描后显示对应的人名条文件</div>';
    box.className = '';
    return;
  }
  box.innerHTML = '';
  state.dynamics.forEach(d => {
    const wrap = document.createElement('div');
    wrap.className = 'dyn-card';
    const bind = d.vmix_input_number ? `→ Vmix 输入 #${d.vmix_input_number}` : '';
    const count = (d.rows || []).length;
    wrap.title = `${d.title} ${bind} · ${d.excel_relpath} · ${count} 条人名`;
    wrap.innerHTML = `<b>${d.title}</b> <span class="dyn-bind">${bind}</span>` +
      `<span class="hint"> · ${d.excel_relpath} · ${count} 条人名</span>`;
    box.appendChild(wrap);
  });
  box.className = '';
}

/* 填写并保存 Excel 后自动同步到 Vmix：低频轮询后端文件变更监听 */
async function watchDynamics() {
  try {
    const d = await api('/api/dynamic/watch');
    if (d.changed) {
      renderDynamics(d.dynamics || []);
      const applied = (d.applied || []).filter(a => a && a.ok);
      toast(applied.length
        ? `Excel 已保存，自动同步到 Vmix #${applied.map(a => a.input).join('、')}`
        : 'Excel 内容已更新');
    }
  } catch (e) {}
}

/* ---------- 目录浏览器（Finder 式：左侧快捷位置 + 右侧纵向文件夹列表） ---------- */
let browseCurrent = '';
let browseRoots = { shortcuts: [], drives: [] };
const BROWSE_SVG = {
  folder: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  drive: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M3 14h18"/><circle cx="7.2" cy="16.4" r=".9" fill="currentColor" stroke="none"/></svg>',
  desktop: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>',
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10m0 0 4-4m-4 4-4-4M5 19h14"/></svg>',
  doc: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h4"/></svg>',
  workspace: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="7" width="18" height="13" rx="2.5"/><path d="M9 7V5.5A1.5 1.5 0 0 1 10.5 4h3A1.5 1.5 0 0 1 15 5.5V7"/></svg>',
  up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5m0 0-6 6m6-6 6 6"/></svg>',
  chevron: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>'
};
function sideIconFor(name) {
  const n = String(name || '');
  if (n.indexOf('桌面') >= 0) return 'desktop';
  if (n.indexOf('下载') >= 0) return 'download';
  if (n.indexOf('文档') >= 0) return 'doc';
  if (n.indexOf('工作区') >= 0) return 'workspace';
  return 'folder';
}
function normBrowsePath(p) {
  return String(p || '').replace(/[\\/]+$/, '').toLowerCase();
}
function parentOfPath(p) {
  const s = String(p || '').replace(/[\\/]+$/, '');
  const i = Math.max(s.lastIndexOf('\\'), s.lastIndexOf('/'));
  if (i <= 0) return '';
  const parent = s.slice(0, i);
  return /^[A-Za-z]:$/.test(parent) ? parent + '\\' : parent;
}
function makeSideItem(kind, name, path, active) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'side-item' + (active ? ' active' : '');
  b.title = path;
  b.innerHTML = BROWSE_SVG[kind] || BROWSE_SVG.folder;
  const sp = document.createElement('span');
  sp.textContent = name;
  b.appendChild(sp);
  b.onclick = () => openBrowser(path);
  return b;
}
function makeBrowserRow(opts) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'browser-row' + (opts.cls ? ' ' + opts.cls : '');
  const ic = document.createElement('span');
  ic.className = 'browser-row-icon';
  ic.innerHTML = BROWSE_SVG[opts.icon] || BROWSE_SVG.folder;
  const tx = document.createElement('span');
  tx.className = 'browser-row-text';
  const ti = document.createElement('span');
  ti.className = 'browser-row-title';
  ti.textContent = opts.title;
  tx.appendChild(ti);
  if (opts.sub) {
    const su = document.createElement('span');
    su.className = 'browser-row-sub';
    su.textContent = opts.sub;
    tx.appendChild(su);
  }
  b.append(ic, tx);
  if (opts.chevron) {
    const ch = document.createElement('span');
    ch.className = 'browser-row-chevron';
    ch.innerHTML = BROWSE_SVG.chevron;
    b.appendChild(ch);
  }
  b.onclick = opts.onClick;
  return b;
}
function addBrowseGroup(list, title) {
  const g = document.createElement('div');
  g.className = 'browser-group-title';
  g.textContent = title;
  list.appendChild(g);
}
function renderBrowser(data) {
  browseCurrent = data.current || '';
  // 子路径的 /api/browse 响应会附带空的 shortcuts=[]，根位置列表只在根层刷新
  if (!browseCurrent) {
    if (Array.isArray(data.shortcuts)) browseRoots.shortcuts = data.shortcuts;
    if (Array.isArray(data.drives)) browseRoots.drives = data.drives;
  }
  const cur = normBrowsePath(browseCurrent);
  const pathEl = $('browser-path');
  pathEl.textContent = browseCurrent || '本机磁盘';
  pathEl.title = browseCurrent || '本机磁盘';
  const anyShortcutActive = browseRoots.shortcuts.some(s => cur && cur === normBrowsePath(s.path));

  const quick = $('browser-quick');
  quick.innerHTML = '';
  browseRoots.shortcuts.forEach(s => {
    quick.appendChild(makeSideItem(sideIconFor(s.name), s.name, s.path, cur === normBrowsePath(s.path)));
  });
  if (!browseRoots.shortcuts.length) quick.innerHTML = '<div class="browser-side-empty">无</div>';

  const drivesEl = $('browser-drives');
  drivesEl.innerHTML = '';
  browseRoots.drives.forEach(d => {
    const dp = normBrowsePath(d.path);
    const active = !!cur && !anyShortcutActive && dp && cur.startsWith(dp);
    drivesEl.appendChild(makeSideItem('drive', d.name, d.path, active));
  });

  const list = $('browser-list');
  list.innerHTML = '';
  const selectBtn = $('btn-select-current');
  selectBtn.disabled = !browseCurrent;
  const hint = $('browser-hint');
  if (hint) hint.textContent = browseCurrent ? '已进入文件夹，可继续进入子文件夹或直接选择它' : '选择一个磁盘或快捷位置开始浏览';

  if (!browseCurrent) {
    if (browseRoots.shortcuts.length) {
      addBrowseGroup(list, '快捷位置');
      browseRoots.shortcuts.forEach(s => list.appendChild(makeBrowserRow({
        icon: sideIconFor(s.name), title: s.name, sub: s.path, chevron: true, onClick: () => openBrowser(s.path)
      })));
    }
    if (browseRoots.drives.length) {
      addBrowseGroup(list, '磁盘');
      browseRoots.drives.forEach(d => list.appendChild(makeBrowserRow({
        icon: 'drive', title: d.name, sub: '本地磁盘', chevron: true, cls: 'kind-drive', onClick: () => openBrowser(d.path)
      })));
    }
    if (!list.children.length) list.innerHTML = '<div class="empty">没有可浏览的目录</div>';
    return;
  }
  const parent = parentOfPath(browseCurrent);
  if (parent) {
    list.appendChild(makeBrowserRow({
      icon: 'up', title: '上级目录', sub: parent, cls: 'up', onClick: () => openBrowser(parent)
    }));
  }
  // 隐藏系统/回收站等无关目录，让列表只显示可用的项目文件夹
  const children = (data.children || []).filter(c => {
    const n = String(c.name || '');
    const l = n.toLowerCase();
    return !/^[$~.]/.test(n) && l !== 'system volume information' && l !== '__pycache__';
  });
  children.forEach(c => {
    list.appendChild(makeBrowserRow({
      icon: 'folder', title: c.name, chevron: true, onClick: () => openBrowser(c.path)
    }));
  });
  if (!children.length) {
    const e = document.createElement('div');
    e.className = 'empty';
    e.textContent = '此文件夹没有子文件夹';
    list.appendChild(e);
  }
}
async function openBrowser(path) {
  try {
    const data = await api('/api/browse', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: path || '' })
    });
    renderBrowser(data);
    const list = $('browser-list');
    if (list) list.scrollTop = 0;
  } catch (err) { toast(err.message); }
}
async function showBrowser() {
  $('browser-modal').classList.remove('hidden');
  $('browser-quick').innerHTML = '';
  $('browser-drives').innerHTML = '';
  $('browser-list').innerHTML = '<div class="empty">读取中…</div>';
  try {
    const roots = await api('/api/browse/roots');
    renderBrowser({ current: '', drives: roots.drives, shortcuts: roots.shortcuts, children: [] });
  } catch (err) { toast(err.message); }
}

$('btn-browse').addEventListener('click', showBrowser);
$('btn-close-browser').addEventListener('click', () => $('browser-modal').classList.add('hidden'));
$('browser-modal').addEventListener('click', (e) => {
  if (e.target === $('browser-modal')) $('browser-modal').classList.add('hidden');
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !$('browser-modal').classList.contains('hidden')) {
    $('browser-modal').classList.add('hidden');
  }
});

/* ---------- 拖入文件夹 ---------- */
function folderNameFromDrop(dt) {
  // 浏览器不提供绝对路径，只给出文件夹名；由后端按名称定位完整路径
  for (const it of Array.from(dt.items || [])) {
    const entry = it.webkitGetAsEntry && it.webkitGetAsEntry();
    if (entry && entry.isDirectory) return entry.name;
  }
  for (const f of Array.from(dt.files || [])) {
    if (f.webkitRelativePath) {
      const seg = f.webkitRelativePath.split('/')[0];
      if (seg) return seg;
    }
  }
  return '';
}
const dropRow = $('path-row');
['dragenter', 'dragover'].forEach(ev => dropRow.addEventListener(ev, (e) => {
  e.preventDefault(); dropRow.classList.add('drag');
}));
['dragleave', 'drop'].forEach(ev => dropRow.addEventListener(ev, (e) => {
  e.preventDefault(); dropRow.classList.remove('drag');
}));
dropRow.addEventListener('drop', async (e) => {
  e.preventDefault();
  const name = folderNameFromDrop(e.dataTransfer);
  if (!name) { toast('未能识别拖入的文件夹，请粘贴完整路径或点「浏览…」'); return; }
  toast('正在定位「' + name + '」…');
  try {
    const d = await api('/api/browse/find', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name }),
    });
    if (!d.matches.length) { toast('未在本机常见位置找到该文件夹，请粘贴完整路径'); return; }
    const path = d.matches[0];
    if (d.matches.length > 1) toast(`找到 ${d.matches.length} 个同名文件夹，使用：${path}`);
    $('path-input').value = path;
    await doScan(path);
  } catch (err) { toast('定位失败：' + err.message); }
});
$('btn-select-current').addEventListener('click', async () => {
  if (!browseCurrent) { toast('请先进入一个文件夹'); return; }
  $('browser-modal').classList.add('hidden');
  $('path-input').value = browseCurrent;
  await doScan(browseCurrent);
});
$('btn-path-scan').addEventListener('click', async () => {
  const p = $('path-input').value.trim();
  if (!p) { toast('请输入文件夹路径'); return; }
  await doScan(p);
});

async function doScan(rootPath) {
  try {
    toast('正在扫描文件夹…');
    const data = await api('/api/scan', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ root: rootPath })
    });
    state.projectPath = rootPath;
    try { localStorage.setItem('escaleta_path', rootPath); } catch (e) {}
    state.sdSelected.clear();
    renderScan(data.scan, data.inputs, data.synced);
    renderDynamics(data.dynamics || []);
    await refreshVmixSources();
    toast('扫描完成');
  } catch (err) { toast('扫描失败：' + err.message); }
}

/* ---------- 大模型设置 ---------- */

async function loadLlmConfig() {
  try {
    const d = await api('/api/llm/config');
    $('llm-base-url').value = d.base_url || '';
    $('llm-model').value = d.model || '';
    $('llm-api-key').value = '';
    $('llm-status').textContent = d.has_key ? `已配置 ${d.key_mask}` : '未配置 API Key';
    $('llm-status').classList.remove('hidden');
  } catch (e) {}
}
$('btn-llm-save').addEventListener('click', async () => {
  try {
    const d = await api('/api/llm/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_url: $('llm-base-url').value.trim(),
        model: $('llm-model').value.trim(),
        api_key: $('llm-api-key').value.trim(),
      }),
    });
    $('llm-api-key').value = '';
    $('llm-result').textContent = '已保存';
    $('llm-result').className = 'csv-fill-result ok';
    await loadLlmConfig();
    toast('大模型配置已保存');
  } catch (err) { toast('保存失败：' + err.message); }
});
$('btn-llm-test').addEventListener('click', async () => {
  const b = $('btn-llm-test'); b.disabled = true; b.textContent = '测试中…';
  try {
    const d = await api('/api/llm/test', { method: 'POST' });
    $('llm-result').textContent = d.ok ? `连接成功（${d.latency_ms} ms）` : '失败：' + d.error;
    $('llm-result').className = 'csv-fill-result ' + (d.ok ? 'ok' : 'err');
  } catch (err) { $('llm-result').textContent = '失败：' + err.message; $('llm-result').className = 'csv-fill-result err'; }
  finally { b.disabled = false; b.textContent = '测试连接'; }
});

/* ---------- Stream Deck 配置页 ---------- */
let sdConfigCache = { default_action: 'cut', per_source: {} };

async function loadSdConfig() {
  try {
    const cfg = await api('/api/streamdeck/config');
    sdConfigCache = { default_action: cfg.default_action || 'cut', per_source: cfg.per_source || {} };
    $('sd-default-action').value = sdConfigCache.default_action;
    if (!state.sdSelected.size && (cfg.selected_keys || []).length) {
      state.sdSelected = new Set(cfg.selected_keys);
      renderVmixSources();
    }
    state.sdAudioSelected = new Set(cfg.audio_selected || []);
    if (audio.loaded) audioRender();
    updateSdCount();
    renderSdConfig();
  } catch (e) {}
}

function renderSdConfig() {
  const srcBox = $('sd-per-source');
  srcBox.innerHTML = '';
  const sources = state.vmixInputs.length ? state.vmixInputs : [];
  if (!sources.length) {
    srcBox.innerHTML = '<div class="empty">Vmix 中暂无源</div>';
    return;
  }
  sources.forEach(s => {
    const spec = sdConfigCache.per_source[s.key] || {};
    const row = document.createElement('div');
    row.className = 'sd-cfg-row';
    const name = document.createElement('span');
    name.className = 'cfg-name'; name.textContent = `#${s.number} ${s.title}`;
    const sel = document.createElement('select');
    sel.className = 'cfg-select';
    [['', '沿用默认'], ['cut', '切输出 PGM'], ['preview', '切预切 PVW']].forEach(([v, label]) => {
      const o = document.createElement('option'); o.value = v; o.textContent = label; sel.appendChild(o);
    });
    sel.value = spec.type || '';
    sel.onchange = () => {
      const tv = sel.value;
      if (tv) sdConfigCache.per_source[s.key] = { type: tv };
      else delete sdConfigCache.per_source[s.key];
      renderSdConfig();
    };
    row.append(name, sel);
    srcBox.appendChild(row);
  });
}

async function saveSdConfig() {
  sdConfigCache.default_action = $('sd-default-action').value;
  const d = await api('/api/streamdeck/config', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(sdConfigCache),
  });
  sdConfigCache = { default_action: d.default_action || 'cut', per_source: d.per_source || {} };
  return d;
}

$('btn-sd-cfg-save').addEventListener('click', async () => {
  try { await saveSdConfig(); toast('按钮配置已保存'); }
  catch (err) { toast('保存失败：' + err.message); }
});

$('btn-sd-cfg-sync').addEventListener('click', async () => {
  const res = $('sd-cfg-result');
  try {
    await saveSdConfig();
    const d = await api('/api/streamdeck/sync', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys: [...state.sdSelected], audio_keys: [...state.sdAudioSelected] }),
    });
    const okList = (d.written || []).filter(w => w.ok);
    res.innerHTML = `已写入 ${d.success}/${d.total} 个：` + okList.map(w =>
      w.kind === 'audio'
        ? `${w.title}（音频子菜单：M/A/B/静音）`
        : `${w.title}（${w.action === 'preview' ? '切预切' : '切输出'}）`).join('、');
    res.className = 'csv-fill-result ok';
    loadSdTarget();
    toast(`同步完成：${d.success}/${d.total}`);
  } catch (err) {
    res.textContent = '失败：' + err.message; res.className = 'csv-fill-result err';
    toast('同步失败：' + err.message);
  }
});

/* ================= 直播监控（只读快照 /api/monitor） ================= */
const monitor = { data: null, lastSeq: null, inflight: false };

function monNum(v, d) { const n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d); }
function monDur(sec) {
  const s = Math.max(0, Math.round(monNum(sec, 0)));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  const p = (n) => String(n).padStart(2, '0');
  return h ? `${h}:${p(m)}:${p(r)}` : `${p(m)}:${p(r)}`;
}
function monAgo(sec) {
  const s = Math.round(monNum(sec, 0));
  if (s < 10) return '刚刚';
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.round(s / 60)} 分钟前`;
  if (s < 86400) return `${(s / 3600).toFixed(1)} 小时前`;
  return `${(s / 86400).toFixed(1)} 天前`;
}
function monLevelPct(m) { const x = monNum(m, 0); return Math.max(0, Math.min(100, x <= 1 ? x * 100 : x)); }
function monBar(pct, cls) {
  const p = Math.max(0, Math.min(100, monNum(pct, 0)));
  return `<div class="mon-bar"><i class="${cls || ''}" style="width:${p.toFixed(1)}%"></i></div>`;
}
function monCard(span, title, sub, inner) {
  return `<section class="mon-card span-${span}"><div class="mon-card-head"><h3>${escHtml(title)}</h3>${sub ? `<span class="mon-sub" title="${escHtml(sub)}">${escHtml(sub)}</span>` : ''}</div>${inner}</section>`;
}

/* ---------- 顶栏胶囊：推流/录制/外部/多录/全屏 + 规格/版本 + 连接点/版本绿色发光 ---------- */
function monTopState(id, dotId, on, onText, offText, cls) {
  const el = $(id), dot = $(dotId);
  if (el) {
    el.textContent = on ? onText : offText;
    el.className = 'value' + (on && cls ? ' ' + cls : '');
    const chip = el.closest('.live-item');
    if (chip) chip.classList.toggle('is-on', !!on);
  }
  if (dot) dot.className = 'dot' + (on && cls ? ' ' + cls : '');
}

function setVmixConn(ok, title) {
  const dot = $('vmix-dot');
  if (dot) { dot.className = 'conn-dot ' + (ok ? 'ok' : 'err'); if (title) dot.title = title; }
  const ver = $('li-version');
  if (ver) ver.classList.toggle('is-conn', !!ok);
}

function renderTopbarFromMonitor(d) {
  if (!d) return;
  const v = d.vmix || null;
  const connected = !!(d.connected && v);
  const f = connected ? (v.flags || {}) : {};
  monTopState('st-streaming', 'st-streaming-dot', !!f.streaming, '推流中', connected ? '未推流' : '未连接', 'on-stream');
  monTopState('st-recording', 'st-recording-dot', !!f.recording, '录制中', connected ? '未录制' : '未连接', 'on-rec');
  monTopState('st-external', 'st-external-dot', !!f.external, '外部输出', '外部输出', 'on-ext');
  monTopState('st-multicorder', 'st-multicorder-dot', !!f.multiCorder, '多路录制', '多路录制', 'on-multi');
  monTopState('st-fullscreen', 'st-fullscreen-dot', !!f.fullscreen, '全屏输出', '全屏输出', 'on-full');

  const st = d.stream || {}, pr = st.progress || {};
  const live = !!(connected && f.streaming && st.is_live && pr && pr.fps != null);
  const ex = $('st-fps');
  if (ex) ex.textContent = live ? monNum(pr.fps, 0).toFixed(1) + ' fps' : '';

  const li = $('li-streaming');
  if (li) {
    const act = (d.active_alerts || []).filter(a => ['fps', 'speed', 'drop', 'stale', 'vmix_off'].indexOf(a.key) >= 0);
    const lvl = act.some(a => a.level === 'crit') ? 'crit' : (act.length ? 'warn' : '');
    li.className = 'live-item' + (f.streaming ? ' is-on' : '') + (lvl ? ' ' + lvl : '');
    let tip = connected ? (f.streaming ? ('正在推流' + (live ? ` · ${monNum(pr.fps, 0).toFixed(1)} fps / 速度 ${monNum(pr.speed, 1).toFixed(2)}x` : '')) : '未推流') : 'vMix 未连接';
    if (act.length) tip += ' · ' + act.map(a => a.text).join('；');
    li.title = tip;
  }

  const o = d.output || {};
  const fmt = $('st-format'), ver = $('st-version');
  if (fmt) {
    fmt.textContent = o.label || '—';
    fmt.parentElement.title = o.size ? `主输出 ${o.size} · ${o.fps} fps${o.interlaced ? ' · 隔行' : ''}${o.virtual_size ? ' · 虚拟/NDI ' + (o.virtual_label || o.virtual_size) : ''}` : '输出规格';
  }
  if (ver) {
    ver.textContent = connected ? `v${v.version} · ${v.edition}` : 'v—';
    ver.parentElement.title = connected ? `vMix ${v.version}（${v.edition} 版）` : 'vMix 版本';
  }

  setVmixConn(connected, connected ? `Vmix ${v.version} 已连接` : 'Vmix 未连接');
  state.vmixConnected = connected;
}

/* ---------- 告警 Toast ---------- */
function monitorToast(a) {
  const t = $('toast');
  if (!t) return;
  t.textContent = a.text;
  t.className = 'toast lv-' + (a.level || 'info');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add('hidden'), a.level === 'info' ? 3200 : 6000);
}
function handleMonitorAlerts(d) {
  const list = d.alerts || [];
  const maxSeq = list.reduce((m, a) => Math.max(m, a.seq || 0), 0);
  if (monitor.lastSeq === null) { monitor.lastSeq = maxSeq; return; }
  const fresh = list.filter(a => (a.seq || 0) > monitor.lastSeq).sort((a, b) => a.seq - b.seq);
  monitor.lastSeq = Math.max(monitor.lastSeq, maxSeq);
  if (fresh.length) monitorToast(fresh[fresh.length - 1]);
}

/* ---------- 监控卡片：直播状态（实时编码） ---------- */
function monHeroCard(d) {
  const v = d.vmix || {};
  const st = d.stream || {}, cmd = st.command || {}, pr = st.progress || {}, stats = st.stats || {};
  const connected = !!d.connected;
  const streaming = !!(connected && v.flags && v.flags.streaming);
  const exists = !!(st.available && pr);
  const live = !!(streaming && st.is_live && pr && pr.fps != null);

  let stateCls = 'off', stateText = '当前未推流';
  if (!connected) { stateCls = 'off'; stateText = 'vMix 未连接'; }
  else if (live) { stateCls = 'live'; stateText = `正在推流 · 已播 ${monDur(pr.time_s)}`; }
  else if (streaming) { stateCls = 'warn'; stateText = '推流中 · 等待编码日志'; }
  else if (exists && st.started) {
    stateText = `当前未推流 · 上一场 ${String(st.started).slice(5, 16)} · 时长 ${monDur(pr.time_s)}` + (st.ended ? '' : '（未正常结束）');
  }

  let h = `<div class="mon-live-bar"><span class="mon-state ${stateCls}"><span class="sdot"></span>${escHtml(stateText)}</span>`;
  if (exists) {
    const logName = String(st.name || '').replace(/^streaming\d*\s*/i, '').replace(/\.log$/i, '');
    if (logName) h += `<span class="mon-meta-item" title="编码日志：${escHtml(st.name || '')}">日志 ${escHtml(logName)}</span>`;
    h += `<span class="mon-meta-item">更新于 ${escHtml(monAgo(st.age_s))}</span>`;
  }
  h += `</div>`;

  if (!exists) {
    h += `<div class="empty">${connected ? '暂无推流编码日志。开始推流后，这里会实时显示帧率、编码速度、掉帧与已输出大小。' : 'vMix 未连接，无法读取实时状态。'}</div>`;
    return monCard(12, '直播状态', '', h);
  }

  const fpsVal = monNum(pr.fps, 0);
  const spd = monNum(pr.speed, 1);
  const target = monNum(cmd.fps, 0);
  const drop = monNum(stats.drop_est, 0);
  const dpct = monNum(stats.drop_pct, 0);
  const fpsBad = live && target && fpsVal < target * 0.95;
  const spdBad = live && spd < 0.95;
  const stat = (k, val, unit, sub, cls) =>
    `<div class="mon-stat ${cls || ''}"><div class="k">${escHtml(k)}</div><div class="v">${escHtml(val)}${unit ? `<small>${escHtml(unit)}</small>` : ''}</div><div class="s" title="${escHtml(sub)}">${escHtml(sub)}</div></div>`;
  const minFps = stats.min_fps != null && monNum(stats.min_fps, 0) > 0 ? monNum(stats.min_fps, 0).toFixed(1) : null;
  const minSpd = stats.min_speed != null ? monNum(stats.min_speed, 0).toFixed(2) : '—';
  h += `<div class="mon-stats">` + [
    stat('实时帧率', fpsVal.toFixed(1), 'fps', `设定 ${target ? Math.round(target) : '—'} fps` + (minFps ? ` · 最低 ${minFps} fps` : ''), fpsBad ? (fpsVal < target * 0.85 ? 'crit' : 'warn') : ''),
    stat('编码速度', spd.toFixed(2), 'x', `最低 ${minSpd}x · 低于 0.95x 会掉帧`, spdBad ? (spd < 0.85 ? 'crit' : 'warn') : ''),
    stat('掉帧估算', Math.round(drop).toLocaleString('en-US'), '帧', `${dpct.toFixed(1)}% · 慢帧记录 ${monNum(stats.low_speed_records, 0)} 次`, drop > 0 ? 'warn' : ''),
    stat('已编码帧', Math.round(monNum(pr.frames, 0)).toLocaleString('en-US'), '', `已播 ${monDur(pr.time_s)}`, ''),
    stat('量化 Q', monNum(pr.q, 0).toFixed(1), '', '越小画质越好（受码率约束）', ''),
  ].join('') + `</div>`;

  const specs = [];
  if (cmd.video_codec) specs.push(['编码器', cmd.video_codec]);
  if (cmd.size) specs.push(['分辨率', cmd.size]);
  if (cmd.video_bitrate) specs.push(['码率', cmd.video_bitrate + (cmd.maxrate ? ' · 峰值 ' + cmd.maxrate : '')]);
  if (cmd.gop) specs.push(['GOP', cmd.gop + ' 帧' + (cmd.gop_sec ? `（${cmd.gop_sec}s）` : '')]);
  if (cmd.preset) specs.push(['编码预设', cmd.preset]);
  if (cmd.profile) specs.push(['Profile', cmd.profile]);
  if (cmd.pix_fmt) specs.push(['像素格式', cmd.pix_fmt]);
  if (cmd.audio_codec) specs.push(['音频编码', cmd.audio_codec + (cmd.audio_bitrate ? ' ' + cmd.audio_bitrate : '')]);
  if (cmd.format) specs.push(['封装', cmd.format]);
  if (st.totals) {
    const vkb = monNum(st.totals.video_kb, 0), asz = `${(monNum(st.totals.audio_kb, 0) / 1024).toFixed(1)} MB 音频`;
    const vsz = vkb >= 1048576 ? `${(vkb / 1048576).toFixed(2)} GB 视频` : `${(vkb / 1024).toFixed(vkb >= 1024 ? 1 : 2)} MB 视频`;
    specs.push(['已输出', `${vsz} · ${asz}`]);
  }
  if (specs.length) {
    h += `<div class="mon-specs">` + specs.map(([k, val]) => `<div class="mon-spec"><span class="sk">${escHtml(k)}</span><span class="sv" title="${escHtml(val)}">${escHtml(val)}</span></div>`).join('') + `</div>`;
  }
  if (cmd.target_display) h += `<div class="mon-target"><span class="tk">输出目标</span><code title="${escHtml(cmd.target_display)}">${escHtml(cmd.target_display)}</code></div>`;
  if ((st.warnings || []).length) {
    h += `<div class="mon-warns">${st.warnings.map(w => `<span class="mon-warn">${escHtml(w.label)} × ${monNum(w.count, 0)}</span>`).join('')}</div>`;
  }
  return monCard(12, '直播状态', live ? '直播中 · 实时编码' : '上一场编码记录', h);
}

/* ---------- 监控卡片：系统资源 ---------- */
function monSysCard(d) {
  const s = d.system || {}, g = s.gpu || {}, mem = s.mem || {}, net = s.net || {}, proc = s.vmix_proc || {};
  const cls = (p, hi, mid) => { if (p == null) return ''; return p >= (hi == null ? 88 : hi) ? 'r' : (p >= (mid == null ? 70 : mid) ? 'o' : ''); };
  const row = (k, bar, val) => `<div class="mon-metric"><span class="mk">${escHtml(k)}</span>${bar}<span class="mv" title="${escHtml(val)}">${escHtml(val)}</span></div>`;
  const rows = [];
  const cpu = s.cpu == null ? null : monNum(s.cpu, 0);
  rows.push(row('CPU', monBar(cpu == null ? 0 : cpu, cls(cpu)), cpu == null ? '—' : cpu.toFixed(1) + '%'));
  const mp = mem.percent == null ? null : monNum(mem.percent, 0);
  rows.push(row('内存', monBar(mp == null ? 0 : mp, cls(mp)), mp == null ? '—' : `${mp.toFixed(0)}% · ${monNum(mem.used_gb).toFixed(1)}/${monNum(mem.total_gb).toFixed(1)} GB`));
  if (g.ok) {
    rows.push(row('GPU', monBar(monNum(g.util, 0), cls(monNum(g.util, 0))), `${monNum(g.util, 0)}%`));
    const gm = monNum(g.mem_total, 0) ? monNum(g.mem_used, 0) * 100 / monNum(g.mem_total, 1) : 0;
    rows.push(row('显存', monBar(gm, cls(gm, 90, 75)), `${monNum(g.mem_used, 0)} / ${monNum(g.mem_total, 0)} MB`));
  } else {
    rows.push(row('GPU', monBar(0), '不可用'));
  }
  let h = `<div class="mon-metrics">${rows.join('')}</div>`;

  const up = net.up_mbps == null ? null : monNum(net.up_mbps, 0);
  const dn = net.down_mbps == null ? null : monNum(net.down_mbps, 0);
  h += `<div class="mon-net"><div class="mon-nettile"><span>↑ 上行</span><b>${up == null ? '—' : up.toFixed(2) + ' Mbps'}</b></div><div class="mon-nettile"><span>↓ 下行</span><b>${dn == null ? '—' : dn.toFixed(2) + ' Mbps'}</b></div></div>`;

  const notes = [];
  if (g.ok) notes.push(['显卡', `${g.name || '—'} · ${monNum(g.temp, 0)}°C`]);
  if (proc && proc.pid) {
    const pm = monNum(proc.mem_mb, 0);
    notes.push(['vMix 进程', `#${proc.pid} · 内存 ${pm >= 1024 ? (pm / 1024).toFixed(1) + ' GB' : pm + ' MB'}${proc.cpu != null ? ' · CPU ' + monNum(proc.cpu, 0).toFixed(1) + '%' : ''}`]);
  }
  if (notes.length) h += `<div class="mon-note-list">` + notes.map(([k, val]) => `<div class="mon-noterow"><span>${escHtml(k)}</span><b title="${escHtml(val)}">${escHtml(val)}</b></div>`).join('') + `</div>`;
  return monCard(4, '系统资源', '本机实时', h);
}

/* ---------- 监控卡片：输出与推流 ---------- */
function monOutputCard(d) {
  const o = d.output || {}, v = d.vmix || null;
  const ssh = o.stream || {}, slots = ssh.slots || [], sel = monNum(ssh.selected, 0);
  const recOn = !!(v && v.flags && v.flags.recording);
  const cell = (k, val, badge, hot) => `<div class="mon-outcell"><span class="k">${escHtml(k)}</span>${badge ? `<span class="mon-badge2${hot ? ' hot' : ''}">${escHtml(badge)}</span>` : ''}<span class="v" title="${escHtml(val)}">${escHtml(val)}</span></div>`;
  let h = `<div class="mon-outgrid">`;
  h += cell('主输出', `${o.size || '—'}${o.fps ? ' · ' + monNum(o.fps, 0) + ' fps' : ''}${o.interlaced ? ' · 隔行' : ''}`, o.label || '');
  h += cell('虚拟 / NDI', o.virtual_size ? `${o.virtual_size}${o.virtual_fps ? ' · ' + monNum(o.virtual_fps, 0) + ' fps' : ''}` : '—', o.virtual_label || '');
  h += cell('NDI 输出', o.ndi_output ? '开启' : '关闭', '');
  if (o.recording) {
    const r = o.recording;
    h += cell('录制配置', `${r.size || '—'}${r.fps ? ' · ' + monNum(r.fps, 0) + ' fps' : ''}${r.filename ? ' · ' + r.filename : ''}`, recOn ? '正在录制' : '未录制', recOn);
  } else {
    h += cell('录制配置', '—', '');
  }
  h += `</div>`;

  h += `<div class="mon-sec">推流档位<em>共 ${slots.length} 档 · 当前 #${slots.length ? Math.min(sel + 1, slots.length) : '—'} · 读取自 current.config</em></div>`;
  if (!slots.length) {
    h += `<div class="empty">未读取到推流设置（current.config）</div>`;
  } else {
    h += `<div class="mon-slots">`;
    slots.forEach((sl, i) => {
      const on = i === sel;
      h += `<div class="mon-slot ${on ? 'on' : ''}">`;
      h += `<div class="mon-slot-head"><span class="mon-num">#${sl.index}</span><span class="mon-slot-res">${sl.width}×${sl.height} · ${monNum(sl.fps, 0)} fps</span>${on ? '<span class="mon-flag on">当前档位</span>' : ''}</div>`;
      const kv = [];
      if (sl.bitrate_kbps) kv.push(['码率', `${sl.bitrate_kbps} kbps`]);
      if (sl.keyframe) {
        const kf = String(sl.keyframe), m = kf.match(/^(\d+(?:\.\d+)?)\s*(?:s|sec|seconds?)$/i);
        kv.push(['关键帧', m ? `${m[1]} 秒` : (/^\d+$/.test(kf) ? `${kf} 帧` : kf)]);
      }
      kv.push(['编码', `${sl.hardware ? '硬件编码' : '软件编码'}${sl.preset ? ' · ' + sl.preset : ''}`]);
      if (sl.profile || sl.level) kv.push(['规格', [sl.profile, sl.level ? 'Level ' + sl.level : ''].filter(Boolean).join(' · ')]);
      if (sl.audio_kbps || sl.audio_format) kv.push(['音频', [sl.audio_kbps ? sl.audio_kbps + ' kbps' : '', sl.audio_format || ''].filter(Boolean).join(' · ')]);
      h += `<div class="mon-pairs">` + kv.map(([k, val]) => `<div class="mon-pair"><span class="k">${escHtml(k)}</span><span class="v" title="${escHtml(val)}">${escHtml(val)}</span></div>`).join('') + `</div>`;
      const dests = (sl.destinations || []).filter(x => x && x.provider && x.provider !== 'None' && x.url && x.url !== '—');
      h += `<div class="mon-dests">`;
      if (dests.length) {
        dests.forEach(dst => {
          h += `<div class="mon-dest"><div class="mon-dest-top"><span class="mon-dest-p" title="${escHtml(dst.provider)}">${escHtml(dst.provider)}</span>${dst.key_set ? '<span class="mon-dest-k" title="流密钥 / 密码已设置，界面不显示">含密钥</span>' : ''}</div><code title="${escHtml(dst.url)}">${escHtml(dst.url)}</code></div>`;
        });
      } else {
        h += `<div class="mon-dest-empty">未配置推流地址</div>`;
      }
      h += `</div></div>`;
    });
    h += `</div>`;
  }
  return monCard(12, '输出与推流', '配置来自 current.config + 当前预设', h);
}

/* ---------- 监控卡片：转场与叠加 ---------- */
function monTransCard(d) {
  const v = d.vmix || null;
  if (!v) return monCard(4, '转场与叠加', '', '<div class="empty">vMix 未连接</div>');
  const trs = v.transitions || [], ovs = v.overlays || [];
  const onCount = ovs.filter(o => o.on).length;
  let h = `<div class="mon-sec">转场</div><div class="mon-tgrid">`;
  trs.forEach(t => {
    h += `<div class="mon-tile"><div class="mon-tile-top"><span class="mon-num">${t.number}</span><span class="mon-tile-name" title="${escHtml(t.effect)}">${escHtml(t.effect)}</span></div><span class="mon-tile-sub">${monNum(t.duration, 0)} ms</span></div>`;
  });
  h += `</div><div class="mon-sec">叠加层 Overlay</div><div class="mon-ov-grid">`;
  ovs.forEach(o => {
    h += `<div class="mon-ov ${o.on ? 'on' : ''}"><div class="mon-ov-top"><b>Overlay ${o.index}</b></div>`;
    if (o.on) {
      h += `<span class="mon-ov-title" title="${escHtml(o.title || '')}">${escHtml(o.title || '（无标题）')}</span><em title="叠加于：${escHtml(o.base || '')}">↳ ${escHtml(o.base || '—')}</em>`;
    } else {
      h += `<span class="mon-ov-empty">空</span>`;
    }
    h += `</div>`;
  });
  h += `</div>`;
  return monCard(4, '转场与叠加', `${trs.length} 个转场 · 叠加在用 ${onCount}/${ovs.length || 8}`, h);
}

/* ---------- 监控卡片：音频总线 ---------- */
function monAudioCard(d) {
  const v = d.vmix || null;
  if (!v || !v.audio) return monCard(4, '音频总线', '', '<div class="empty">vMix 未连接</div>');
  const defs = [['master', 'Master 主输出'], ['busA', 'Bus A'], ['busB', 'Bus B']];
  let h = `<div class="mon-buses">`;
  defs.forEach(([k, name]) => {
    const a = v.audio[k];
    if (!a) return;
    const meta = [`音量 ${monNum(a.volume, 0)}`];
    if (a.headphones != null) meta.push(`耳机 ${monNum(a.headphones, 0)}`);
    h += `<div class="mon-bus"><div class="mon-bus-head"><span class="mon-bus-name">${escHtml(name)}</span>${a.muted ? '<span class="mon-flag mute">静音</span>' : ''}<span class="mon-bus-meta">${escHtml(meta.join(' · '))}</span></div>`;
    h += `<div class="mon-bus-meter"><span class="ch">L</span>${monBar(monLevelPct(a.meter1), 'g')}</div>`;
    h += `<div class="mon-bus-meter"><span class="ch">R</span>${monBar(monLevelPct(a.meter2), 'g')}</div>`;
    h += `</div>`;
  });
  h += `</div>`;
  return monCard(4, '音频总线', 'Master / Bus A / Bus B', h);
}

/* ---------- 监控卡片：告警与事件 ---------- */
function monEventsCard(d) {
  const evs = (d.alerts || []).slice(0, 24);
  let h = '';
  if (!evs.length) {
    h = `<div class="empty">暂无事件。推流开始/结束、帧率偏低、编码速度不足、掉帧、vMix 重启或掉线都会记录在这里。</div>`;
  } else {
    h = `<div class="mon-events">` + evs.map(a => {
      const lv = a.level === 'crit' ? '严重' : (a.level === 'warn' ? '警告' : '提示');
      return `<div class="mon-evt"><span class="t">${escHtml(a.time || '')}</span><span class="lv-tag lv-${escHtml(a.level || 'info')}">${lv}</span><span class="m" title="${escHtml(a.text || '')}">${escHtml(a.text || '')}</span></div>`;
    }).join('') + `</div>`;
  }
  return monCard(12, '告警与事件', evs.length ? `${evs.length} 条记录 · 最新在前` : '', h);
}

function renderMonitor(d) {
  if (!d) return;
  const up = $('mon-updated');
  if (up) up.textContent = d.time ? `更新于 ${d.time}` : '等待数据…';
  const ab = $('mon-alerts');
  const act = d.active_alerts || [];
  if (ab) {
    if (act.length) {
      ab.className = 'mon-alerts';
      ab.innerHTML = act.map(a => `<div class="mon-alert lv-${escHtml(a.level)}"><span class="lv-tag lv-${escHtml(a.level)}">${a.level === 'crit' ? '严重' : (a.level === 'warn' ? '警告' : '提示')}</span><span>${escHtml(a.text)}</span></div>`).join('');
    } else {
      ab.className = 'mon-alerts hidden';
      ab.innerHTML = '';
    }
  }
  const body = $('mon-body');
  if (!body) return;
  body.innerHTML = [
    monHeroCard(d), monOutputCard(d), monSysCard(d), monTransCard(d), monAudioCard(d), monEventsCard(d),
  ].join('');
}

async function pollMonitor() {
  if (monitor.inflight) return;
  monitor.inflight = true;
  try {
    const d = await api('/api/monitor');
    monitor.data = d;
    renderTopbarFromMonitor(d);
    handleMonitorAlerts(d);
    const view = $('view-monitor');
    if (view && !view.classList.contains('hidden')) renderMonitor(d);
    // 触发器助手左侧源列表：只在 Program / 预览 / 叠加状态变化时重绘
    if (tg.catalog && tgSrcSig() !== tg.srcSig) tgRenderSources();
  } catch (e) {
    setVmixConn(false, '监控接口不可用：' + e.message);
  } finally {
    monitor.inflight = false;
  }
}

/* ---------- 触发器助手：字典罗列 + 自然语言 → 设置方法 ---------- */
const tg = { catalog: null, plan: null, inflight: false, srcSig: '', lastCaret: null, fnOpen: null, fnClosed: new Set() };

/* 左侧 vMix 源：输入清单与 AI 方案用的完全一致，PGM/预览/叠加状态取 2 秒轮询的监控数据 */
function tgSrcSig() {
  const v = (monitor.data && monitor.data.vmix) || {};
  const c = tg.catalog || { inputs: [], existing_count: 0 };
  return [v.active, v.preview, (v.overlays || []).map(o => o.on ? o.index : 0).join(','),
    c.inputs.map(i => i.key + ':' + i.title).join('|'), c.existing_count,
    tg.plan ? (tg.plan.steps || []).map(s => s.input + '/' + s.function_input).join('|') : ''
  ].join('~');
}

function tgUsedNames() {
  const c = tg.catalog;
  if (!c || !tg.plan) return new Set();
  const set = new Set();
  (tg.plan.steps || []).forEach(s => {
    [
      { name: s.input, key: s.input_key, num: s.input_number },
      { name: s.function_input, key: s.function_input_key, num: s.function_input_number }
    ].forEach(ref => {
      const t = String(ref.name || '').trim();
      const key = String(ref.key || ''), num = String(ref.num || '');
      if (!t && !key && !num) return;
      const hit = c.inputs.find(i => (key && i.key === key) || (num && String(i.number) === num) ||
        (t && (t === String(i.title) || t === String(i.preset_title || '') || t === String(i.number) ||
          t === '#' + i.number || t === i.title + ' (#' + i.number + ')')));
      if (hit) set.add(hit.key || hit.title);
    });
  });
  return set;
}

function tgRenderSources() {
  const c = tg.catalog;
  const box = $('tg-src-list');
  if (!c || !box) return;
  tg.srcSig = tgSrcSig();
  const v = (monitor.data && monitor.data.vmix) || {};
  const act = Number(v.active), pvw = Number(v.preview);
  const ov = {};
  (v.overlays || []).forEach(o => { if (o.on && o.input != null) ov[Number(o.input)] = o.index; });
  const trigByKey = {};
  (c.existing || []).forEach(x => {
    const n = (x.triggers || []).length;
    if (n) trigByKey[x.key || x.title] = (trigByKey[x.key || x.title] || 0) + n;
  });
  const used = tgUsedNames();
  const cnt = $('tg-src-count');
  if (cnt) cnt.textContent = `${c.inputs.length} 个源${used.size ? ' · 方案用到 ' + used.size + ' 个' : ''}`;
  if (!c.inputs.length) {
    box.innerHTML = '<div class="empty">vMix 未连接，或当前工程没有输入源。</div>';
    return;
  }
  box.innerHTML = c.inputs.map(i => {
    const num = Number(i.number);
    const nTrig = trigByKey[i.key || i.title] || 0;
    const tags = [];
    if (num === act) tags.push('<span class="tg-src-tag pgm">主输出</span>');
    else if (num === pvw) tags.push('<span class="tg-src-tag pvw">预览</span>');
    if (ov[num]) tags.push(`<span class="tg-src-tag ov">叠加 ${ov[num]}</span>`);
    if (nTrig) tags.push(`<span class="tg-src-tag trg">${nTrig} 条触发器</span>`);
    const cls = 'tg-src-row' + (num === act ? ' is-pgm' : '') + (num === pvw ? ' is-pvw' : '') +
      (used.has(i.key || i.title) ? ' is-used' : '');
    return `<div class="${cls}" data-name="${escHtml(i.title || '')}" data-key="${escHtml(i.key || '')}" title="${escHtml(i.type || '')} · 点名称写入描述">
      <div class="tg-src-top"><span class="tg-src-n">#${escHtml(i.number)}</span><span class="tg-src-name">${escHtml(i.title || '(无标题)')}</span></div>
      <div class="tg-src-bot"><span class="tg-src-type">${escHtml(i.type || '—')}</span>${tags.join('')}</div>
    </div>`;
  }).join('');
}

function tgInsertName(name, row) {
  const t = $('tg-text');
  const focused = document.activeElement === t;
  const s = focused ? t.selectionStart : (tg.lastCaret != null ? tg.lastCaret : t.value.length);
  const e = focused ? t.selectionEnd : s;
  t.value = t.value.slice(0, s) + name + t.value.slice(e);
  const caret = s + name.length;
  t.focus(); t.setSelectionRange(caret, caret); tg.lastCaret = caret;
  if (row) { row.classList.add('is-picked'); setTimeout(() => row.classList.remove('is-picked'), 900); }
  const st = $('tg-plan-status');
  if (st) { st.textContent = `已写入「${name}」`; st.className = 'csv-fill-result ok'; }
}

function tgRenderCatalog(c) {
  tg.catalog = c;
  const up = $('tg-updated');
  if (up) {
    up.textContent = c.ok ? `vMix 已连接 · ${c.function_count} 个函数 · ${c.inputs.length} 个输入` : 'vMix 未连接';
    up.classList.toggle('is-conn', !!c.ok);
  }
  $('tg-fn-count').textContent = `${c.function_count} 个 · ${c.categories.length} 类`;
  tgRenderFns('');
  tgRenderSources();
  if (typeof tgCartRender === 'function') tgCartRender();
  if (typeof tgRenderWipeScope === 'function') tgRenderWipeScope();
}

/* 函数分类的中文对照（仅展示用，不改变官方英文分类名） */
const TG_CAT_CN = {
  Audio: '音频', Browser: '浏览器', DataSources: '数据源', General: '通用', Input: '输入',
  NDI: '网络视频', Output: '输出', Overlay: '叠加', PTZ: '云台控制', PlayList: '播放列表',
  Preset: '预设', Replay: '即时回放', Scripting: '脚本', Title: '标题', Transition: '转场'
};
const tgCatCn = name => TG_CAT_CN[name] || '';

/* 函数清单：按分类的下拉菜单，一次展开一类；搜索时自动展开命中的分类 */
function tgRenderFns(filter) {
  const c = tg.catalog;
  if (!c) return;
  const q = (filter || '').trim().toLowerCase();
  const hit = f => !q || (f.name + ' ' + f.cat + ' ' + (f.desc_cn || '') + ' ' + (f.desc || '') + ' ' + (f.contract_params || '')).toLowerCase().includes(q);
  const groups = c.categories.map(g => {
    const all = c.functions.filter(f => f.cat === g.name);
    const catHit = q && (g.name.toLowerCase().includes(q) || tgCatCn(g.name).includes(q));
    return { name: g.name, cn: tgCatCn(g.name), total: g.count || all.length, list: q ? (catHit ? all : all.filter(hit)) : all };
  }).filter(g => !q || g.list.length);
  const matched = groups.reduce((n, g) => n + g.list.length, 0);
  const cleanCn = s => (s || '').replace(/\s+(?:数值|输入|声道|持续时间|数值[,、]输入|输入[,、]数值|数值[,、]声道|数值[,、]输入[,、]持续时间)\s*=\s*\S+\s*$/, '').trim() || '—';
  const isOpen = g => q ? !tg.fnClosed.has(g.name) : tg.fnOpen === g.name;
  const head = `<div class="tg-fn-note">${q ? `匹配 ${matched} 个函数 · 点分类可收起` : `${c.categories.length} 类 · ${c.function_count} 个函数 · 点分类展开查看`}</div>`;
  if (!groups.length) { $('tg-fns').innerHTML = head + '<div class="empty">没有匹配的函数</div>'; return; }
  $('tg-fns').innerHTML = head + '<div class="tg-fn-menu">' + groups.map(g => {
    const open = isOpen(g);
    const body = open ? `<div class="tg-fn-group-body">` + (g.list.length ? g.list.map(f => {
      const pm = f.contract_params && f.contract_params !== 'None' ? f.contract_params : '无参';
      const vh = f.needs_value ? ` · 值 ${f.value_hint || '见官方说明'}` : '';
      const tip = [f.semantics, f.mistake, f.replacement && f.replacement.length ? '切到指定输入请用 ' + f.replacement.join(' / ') : ''].filter(Boolean).join('；');
      return `<div class="tg-fn"><code title="${escHtml(f.name)}：参数 ${escHtml(pm)}；${escHtml(tip)}">${escHtml(f.name)}<span class="tg-fn-param">${escHtml(pm)}${escHtml(vh)}</span></code><span class="tg-fn-cn" title="${escHtml(tip)}">${escHtml(cleanCn(f.desc_cn))}</span></div>`;
    }).join('') : '<div class="empty">该分类没有匹配的函数</div>') + `</div>` : '';
    return `<div class="tg-fn-group${open ? ' is-open' : ''}">
      <button type="button" class="tg-fn-group-head" data-cat="${escHtml(g.name)}"><span class="tg-fn-arrow">›</span><b>${escHtml(g.name)}</b><span class="tg-fn-cat-cn">${escHtml(g.cn)}</span><em>${q ? g.list.length : g.total} 个</em></button>
      ${body}
    </div>`;
  }).join('') + '</div>';
}

function tgRenderPlan(r) {
  const box = $('tg-plan'), sub = $('tg-plan-sub');
  if (!r.ok) {
    if (sub) sub.textContent = '生成失败';
    box.innerHTML = `<div class="tg-error">${escHtml(r.error || '生成失败')}</div>`;
    return;
  }
  tg.plan = r;
  if (sub) sub.textContent = `${r.steps.length} 条 · ${r.model || 'AI'}`;
  tgRenderSources();
  let h = `<div class="tg-plan-summary"><b>${escHtml(r.summary || '设置方案')}</b><span>${escHtml(r.input_text || '')}</span></div>`;
  h += `<div class="tg-steps">` + r.steps.map(st => {
    const ev = (tg.catalog ? tg.catalog.events : []).find(e => e.name === st.trigger);
    return `<div class="tg-step">
      <div class="tg-step-head"><span class="tg-step-n">${st.seq}</span><b>挂在 ${st.input_number ? '#' + escHtml(st.input_number) + ' ' : ''}${escHtml(st.input || '—')}</b><span class="tg-step-trigger">${escHtml(st.trigger)}${ev ? ' · ' + escHtml(ev.cn) : ''}</span></div>
      <div class="tg-step-ui"><span>怎么点</span><code class="tg-setup-line" title="点击复制这一条设置串">${escHtml(st.setup_line || '')}</code></div>
      <div class="tg-step-grid">
        <div><span>函数 Function</span><code>${escHtml(st.function || '—')}</code></div>
        <div><span>目标输入 Input</span><b>${escHtml(st.function_input || '—')}</b></div>
        <div><span>数值 Value</span><b>${escHtml(st.value || '—')}</b></div>
        <div><span>持续时间 Duration</span><b>${st.duration ? st.duration + ' ms' : '—'}</b></div>
        <div><span>延迟 Delay</span><b>${st.delay_ms ? st.delay_ms + ' ms' : '0 ms'}</b></div>
      </div>
      ${st.why ? `<div class="tg-step-why"><span>为什么</span>${escHtml(st.why)}</div>` : ''}
      ${(st.checks || []).map(c => `<div class="tg-step-check">⚠ ${escHtml(c)}</div>`).join('')}
    </div>`;
  }).join('') + `</div>`;
  if ((r.notes || []).length) {
    h += `<div class="tg-sec">注意事项</div><div class="tg-notes">` + r.notes.map(n => `<div class="tg-note">${escHtml(n)}</div>`).join('') + `</div>`;
  }
  if ((r.warnings || []).length) {
    h += `<div class="tg-warns">` + r.warnings.map(w => `<div class="tg-warn">⚠ ${escHtml(w)}</div>`).join('') + `</div>`;
  }
  h += `<div class="tg-plan-actions"><button type="button" class="btn primary" id="btn-tg-add-cart" style="width:auto">＋ 加入待部署清单</button><span id="tg-cart-hint" class="csv-fill-result"></span></div>`;
  box.innerHTML = h;
}

async function loadTriggersCatalog() {
  if (tg.catalog) return;
  try {
    const c = await api('/api/triggers/catalog');
    tgRenderCatalog(c);
  } catch (e) {
    $('tg-updated').textContent = '读取失败';
    $('tg-updated').classList.remove('is-conn');
    $('tg-fns').innerHTML = `<div class="empty">${escHtml(e.message)}</div>`;
  }
}

$('tg-fn-search').addEventListener('input', e => { tg.fnClosed.clear(); tgRenderFns(e.target.value); });
$('tg-fns').addEventListener('click', e => {
  const head = e.target.closest('.tg-fn-group-head');
  if (!head) return;
  const cat = head.dataset.cat, q = ($('tg-fn-search').value || '').trim();
  if (q) { if (tg.fnClosed.has(cat)) tg.fnClosed.delete(cat); else tg.fnClosed.add(cat); }
  else tg.fnOpen = (tg.fnOpen === cat) ? null : cat;
  tgRenderFns(q);
});
$('tg-src-list').addEventListener('click', e => {
  const row = e.target.closest('.tg-src-row');
  if (row) tgInsertName(row.dataset.name, row);
});
['blur', 'keyup', 'click'].forEach(ev => $('tg-text').addEventListener(ev, e => { tg.lastCaret = e.target.selectionStart; }));
$('btn-tg-refresh').addEventListener('click', async () => {
  tg.catalog = null;
  if (typeof pollMonitor === 'function') pollMonitor();
  await loadTriggersCatalog();
});
$('tg-plan').addEventListener('click', e => {
  if (e.target.closest('#btn-tg-add-cart')) { tgCartAdd(tg.plan); return; }
  const code = e.target.closest('.tg-setup-line');
  if (!code) return;
  const txt = code.textContent;
  if (navigator.clipboard) navigator.clipboard.writeText(txt).catch(() => {});
  const st = $('tg-plan-status');
  if (st) { st.textContent = '已复制：' + txt; st.className = 'csv-fill-result ok'; }
  code.classList.add('copied');
  setTimeout(() => code.classList.remove('copied'), 800);
});
$('btn-tg-plan').addEventListener('click', async () => {
  if (tg.inflight) return;
  const text = $('tg-text').value.trim();
  const status = $('tg-plan-status');
  if (!text) { status.textContent = '请先描述想要实现的效果'; status.className = 'csv-fill-result err'; return; }
  tg.inflight = true;
  const btn = $('btn-tg-plan'); btn.disabled = true; btn.textContent = 'AI 识别中…';
  status.textContent = '正在用大模型翻译为触发器设置…'; status.className = 'csv-fill-result';
  $('tg-plan-sub').textContent = '生成中…';
  try {
    const r = await api('/api/triggers/plan', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text })
    });
    tgRenderPlan(r);
    status.textContent = r.ok ? `已生成 ${r.steps.length} 条设置方法` : (r.error || '生成失败');
    status.className = 'csv-fill-result ' + (r.ok ? 'ok' : 'err');
  } catch (e) {
    status.textContent = '失败：' + e.message;
    status.className = 'csv-fill-result err';
    $('tg-plan-sub').textContent = '生成失败';
  } finally {
    tg.inflight = false; btn.disabled = false; btn.textContent = 'AI 生成设置方法';
  }
});

/* ---------- ③ 待部署清单（购物车）+ ④ 一键到底部署 ---------- */
const TG_CART_KEY = 'agan_tg_cart_v1';
tg.cart = [];
tg.cartOpen = null;

function tgCartLoad() {
  try { const a = JSON.parse(localStorage.getItem(TG_CART_KEY) || '[]'); tg.cart = Array.isArray(a) ? a : []; }
  catch (e) { tg.cart = []; }
  tgCartRender();
}
function tgCartSave() {
  try { localStorage.setItem(TG_CART_KEY, JSON.stringify(tg.cart)); } catch (e) {}
  tgCartRender();
}
function tgCartSig(steps) {
  return JSON.stringify((steps || []).map(s => [s.input_key || s.input, s.input_number || '',
    s.trigger, s.function, s.function_input_key || s.function_input, s.function_input_number || '',
    s.value || '', s.duration, s.delay_ms]));
}
function tgCartStepHint(s) {
  const c = tg.catalog;
  if (!c || !(c.inputs || []).length) return '';
  const key = String(s.input_key || ''), num = String(s.input_number || ''), raw = String(s.input || '');
  const byKey = k => c.inputs.find(i => k && i.key === k);
  let hit = byKey(key) || c.inputs.find(i => num && String(i.number) === num) ||
    c.inputs.find(i => raw && (String(i.title) === raw || String(i.preset_title || '') === raw));
  // 旧清单只存了列表换片前的旧片名：用别名台账反查 Key
  let fromHistory = false;
  if (!hit && raw) {
    const aliases = c.input_aliases || {};
    const k = Object.keys(aliases).find(k => {
      const a = aliases[k] || {};
      return (a.titles || []).includes(raw) || a.preset_title === raw || a.original_title === raw ||
        (raw.includes(' - ') && (a.titles || []).some(t => typeof t === 'string' && t.includes(' - ') && t.split(' - ')[0] === raw.split(' - ')[0]));
    });
    if (k) { hit = byKey(k); fromHistory = !!hit; }
  }
  if (!hit) return '<span class="tg-rename-tag">⚠ 挂载源未找到，部署时会校验</span>';
  if (hit.type === 'VideoList' || hit.type === 'List') {
    return `<span class="tg-rename-tag">已绑定 #${escHtml(hit.number)} · 列表换片改名不影响部署</span>`;
  }
  if (fromHistory || (raw && hit.title && raw !== String(hit.title) && raw !== String(hit.preset_title || ''))) {
    return `<span class="tg-rename-tag">源名已变「${escHtml(raw)}」→「${escHtml(hit.title)}」，按 #${escHtml(hit.number)} 对应</span>`;
  }
  return '';
}
function tgCartRender() {
  const box = $('tg-cart-list'), cnt = $('tg-cart-count');
  if (!box) return;
  const total = tg.cart.reduce((n, x) => n + (x.steps || []).length, 0);
  if (cnt) cnt.textContent = tg.cart.length ? `${tg.cart.length} 项 · 共 ${total} 条` : '0 项';
  if (!tg.cart.length) {
    box.innerHTML = '<div class="empty">在 ② 生成方案后点「＋ 加入待部署清单」，可攒多套一起部署。</div>';
    return;
  }
  box.innerHTML = tg.cart.map((item, i) => {
    const open = tg.cartOpen === item.id;
    const detail = open ? `<div class="tg-cart-detail">` + (item.steps || []).map(s =>
      `<code>${escHtml(s.setup_line || (s.trigger + ' - ' + s.function))}</code>` + tgCartStepHint(s)).join('') + `</div>` : '';
    const changed = (item.steps || []).some(s => {
      const t = tgCartStepHint(s);
      return t && t.indexOf('源名已变') >= 0;
    });
    return `<div class="tg-cart-item${open ? ' is-open' : ''}" data-id="${escHtml(item.id)}">
      <div class="tg-cart-row"><span class="tg-cart-n">${i + 1}</span><span class="tg-cart-title" title="${escHtml(item.summary || item.text || '')}">${escHtml(item.summary || item.text || '设置方案')}</span>${changed ? '<span class="tg-cart-num" title="源名已变化，部署时按 Key / 编号自动对应">源名已变</span>' : ''}<span class="tg-cart-num">${(item.steps || []).length} 条</span><button type="button" class="tg-cart-del" data-del="${escHtml(item.id)}" title="移除">×</button></div>
      ${detail}
    </div>`;
  }).join('');
}
function tgCartHint(t, cls) {
  const e = $('tg-cart-hint');
  if (e) { e.textContent = t; e.className = 'csv-fill-result ' + (cls || ''); }
}
function tgCartAdd(plan) {
  if (!plan || !plan.ok || !(plan.steps || []).length) return;
  const sig = tgCartSig(plan.steps);
  if (tg.cart.some(x => x.sig === sig)) { tgCartHint('这套方案已在清单里', 'err'); return; }
  tg.cart.push({
    id: String(Date.now()) + '_' + Math.random().toString(36).slice(2, 7),
    sig, summary: plan.summary || plan.input_text || '设置方案', text: plan.input_text || '',
    steps: plan.steps, time: new Date().toLocaleTimeString('zh-CN', { hour12: false })
  });
  tgCartSave();
  if (typeof tgRenderWipeScope === 'function') tgRenderWipeScope();
  tgCartHint(`已加入清单 · 共 ${tg.cart.length} 项`, 'ok');
}

$('tg-cart-list').addEventListener('click', e => {
  const del = e.target.closest('[data-del]');
  if (del) { tg.cart = tg.cart.filter(x => x.id !== del.dataset.del); tgCartSave(); return; }
  const item = e.target.closest('.tg-cart-item');
  if (item) { tg.cartOpen = tg.cartOpen === item.dataset.id ? null : item.dataset.id; tgCartRender(); }
});
$('btn-tg-cart-clear').addEventListener('click', () => {
  tg.cart = []; tg.cartOpen = null; tgCartSave();
});

/* ③ 内嵌部署执行：按源整批覆盖 + 确定性校对 + 可选 AI 只读复核 */
tg.deploy = { status: null, copy: null, audit: null, scope: new Set(), pending: null };

let tgDeployMsgTimer = null;
function tgDeployMsg(text, cls) {
  const el = $('tg-deploy-msg');
  if (tgDeployMsgTimer) { clearTimeout(tgDeployMsgTimer); tgDeployMsgTimer = null; }
  if (!el) return;
  el.textContent = text || '';
  el.className = 'csv-fill-result tg-deploy-msg ' + (cls || '');
  // 结局提示只保留两行小字并尽快自动消失；进行中的状态文字由后续结局覆盖
  if (text && !/中…|正在|请先/.test(text)) {
    tgDeployMsgTimer = setTimeout(() => {
      if (el) { el.textContent = ''; el.className = 'csv-fill-result tg-deploy-msg'; }
    }, cls === 'err' ? 6000 : 3200);
  }
}
function tgRenderDeployStatus(st) { tg.deploy.status = st; return st; }
async function loadTriggersDeployStatus() {
  try { return tgRenderDeployStatus(await api('/api/triggers/deploy/status')); }
  catch (e) { return null; }
}

/* 覆盖方式与源选择 */
function tgWipeMode() { return ($('tg-wipe-mode') && $('tg-wipe-mode').value) || 'by_input'; }
function tgWipeScopeKeys() {
  if (tgWipeMode() === 'all') return [];
  return [...document.querySelectorAll('#tg-wipe-scope-list input:checked')].map(x => x.value);
}
function tgRenderWipeScope() {
  const box = $('tg-wipe-scope-list');
  if (!box || !tg.catalog || !(tg.catalog.inputs || []).length) return;
  const used = new Set();
  (tg.cart || []).forEach(item => (item.steps || []).forEach(s => {
    [s.input_key, s.input_number, s.input, s.function_input_key, s.function_input_number].forEach(v => {
      if (v) used.add(String(v));
    });
  }));
  box.innerHTML = tg.catalog.inputs.map(i => {
    const checked = tg.deploy.scope.size ? tg.deploy.scope.has(i.key) :
      (used.has(i.key) || used.has(String(i.number)) || used.has(i.title) || used.has(i.preset_title || ''));
    return `<label title="${escHtml(i.title || '')}"><input type="checkbox" value="${escHtml(i.key || '')}" ${checked ? 'checked' : ''}><span>#${escHtml(i.number)} ${escHtml(i.title || '')}</span></label>`;
  }).join('');
}
function tgHideWipeConfirm() {
  const box = $('tg-wipe-confirm');
  if (box) { box.classList.add('hidden'); box.innerHTML = ''; }
  tg.deploy.pending = null;
}
function tgShowWipeConfirm(p) {
  const box = $('tg-wipe-confirm');
  if (!box) return;
  tg.deploy.pending = p;
  const other = (p.deletions || []).filter(d => d.origin === 'other').length;
  const lines = (p.deletions || []).map(d =>
    `<div class="tg-wipe-confirm-line"><em>${d.origin === 'other' ? '未记入台账' : '上次工具'}</em><span>#${escHtml(d.number)} ${escHtml(d.title)}</span><code>${escHtml(d.trigger)} → ${escHtml(d.function)}${d.delay ? ' · ' + d.delay + 'ms' : ''}</code></div>`).join('');
  box.innerHTML = `<div class="tg-wipe-confirm-head">⚠️ 本次将覆盖 ${p.deletions.length} 条已有触发器（其中 ${other} 条未记入台账），确认后仍会先备份原预设：</div>
    <div class="tg-wipe-confirm-list">${lines || '<div class="empty">无</div>'}</div>
    <div class="tg-wipe-confirm-actions"><button type="button" id="btn-tg-wipe-ok" class="btn primary small">确认覆盖并部署</button><button type="button" id="btn-tg-wipe-no" class="btn ghost small">取消</button></div>`;
  box.classList.remove('hidden');
}

/* 确定性校对：当前已部署 + 具体改法 */
function tgFixLabel(f) {
  const to = f.to === undefined || f.to === null ? '' : String(f.to);
  switch (f.action) {
    case 'delete': return '删除';
    case 'change_delay': return `延迟改为 ${to}ms`;
    case 'set_value': return `Value 设为 ${to || '正确值'}`;
    case 'clear_target': return '去掉多余目标输入';
    case 'replace_function': return `函数改为 ${to}`;
    default: return '保留';
  }
}
function tgRenderAudit(a) {
  tg.deploy.audit = a;
  const cnt = $('tg-deployed-count'), sum = $('tg-deployed-summary'), box = $('tg-deployed-list'),
        iss = $('tg-audit-issues'), fix = $('tg-audit-fix');
  if (!a || !a.ok) {
    if (cnt) cnt.textContent = '—';
    if (sum) sum.textContent = (a && a.error) || '校对失败';
    if (box) box.innerHTML = '';
    if (iss) iss.innerHTML = '';
    if (fix) fix.innerHTML = '';
    return;
  }
  if (cnt) cnt.textContent = `${a.total} 条`;
  if (sum) sum.textContent = `${a.summary} · 校对于 ${a.audited_at}`;
  if (iss) iss.innerHTML = (a.issues || []).map(x =>
    `<div class="tg-audit-issue ${x.level === 'block' ? 'block' : ''}">${escHtml(x.level === 'block' ? '✕' : '⚠')} ${escHtml(x.text)}${
      x.fix_text ? `<div class="tg-audit-fix-item" style="margin-top:4px"><b>建议：</b>${escHtml(x.fix_text)}</div>` : ''}</div>`).join('');
  if (fix) {
    const sv = a.saved || {};
    let h = '';
    if (sv.saved) h += `<div class="tg-audit-fix-ok">${escHtml(sv.note || '已先保存当前工程')} · 备份 ${escHtml(sv.backup || '')}</div>`;
    else if (sv.ok === false) h += `<div class="tg-audit-issue block">保存当前工程失败：${escHtml(sv.reason || '')}（以下为磁盘文件校对结果）</div>`;
    if ((a.fixes || []).length) {
      h += `<div class="tg-audit-fix-title">具体修改建议 · ${escHtml(a.fix_summary || '')}</div>`;
      h += (a.fixes || []).map(f => `<div class="tg-audit-fix-item"><b>${escHtml(tgFixLabel(f))}</b> <code>${escHtml(f.line || '')}</code> · ${escHtml(f.reason || '')}</div>`).join('');
      if ((a.fixed_steps || []).length) h += `<button type="button" id="btn-tg-apply-fix" class="btn ghost small">按建议生成方案（加入待部署清单）</button>`;
    } else {
      h += `<div class="tg-audit-fix-ok">✓ 无需修改：当前预设未发现需要处理的冲突。</div>`;
    }
    fix.innerHTML = h;
  }
  const aiBox = $('tg-audit-ai-box');
  if (aiBox) aiBox.classList.add('hidden');
  if (!box) return;
  const groups = (a.groups || []).filter(g => (g.triggers || []).length);
  box.innerHTML = groups.length ? groups.map(g =>
    `<div class="tg-deployed-group"><div class="tg-deployed-group-head">#${escHtml(g.number)} ${escHtml(g.title)} <em>${g.triggers.length} 条</em></div>` +
    g.triggers.map(t => `<div class="tg-deployed-line" title="ID ${escHtml(t.id)}">
      <span class="tg-origin ${t.origin === 'tool' ? 'tool' : 'other'}">${t.origin === 'tool' ? '上次工具' : '未记台账'}</span>
      <code>${escHtml(t.trigger)} → ${escHtml(t.function)}${t.target_title ? ' → ' + escHtml(t.target_title) : ''}${t.value ? ' · 值 ' + escHtml(t.value) : ''} · ${t.delay}ms</code>
    </div>`).join('') + `</div>`).join('') : '<div class="empty">当前预设里没有触发器。</div>';
}
async function loadTriggersAudit(save = false) {
  try { return tgRenderAudit(await api('/api/triggers/deploy/audit' + (save ? '?save=1' : ''))); }
  catch (e) { tgRenderAudit({ ok: false, error: e.message }); return null; }
}
async function tgRunAuditAI() {
  const btn = $('btn-tg-audit-ai'), box = $('tg-audit-ai-box');
  const aiTxt = btn && btn.querySelector('.tg-tool-txt');
  if (btn) btn.disabled = true;
  if (aiTxt) aiTxt.textContent = '复核中…';
  try {
    const context = (tg.cart || []).map(x => x.summary || x.text || '').filter(Boolean).join('；');
    const r = await api('/api/triggers/deploy/audit_ai', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ context })
    });
    if (!r.ok) { box.innerHTML = `<div class="tg-warn">${escHtml(r.error || 'AI 复核失败')}</div>`; box.classList.remove('hidden'); return; }
    let h = `<b>AI 只读复核（${escHtml(r.model || 'AI')}，不执行任何修改）</b>`;
    if (r.saved && r.saved.ok === false) h += `<div class="tg-warn">保存当前工程失败：${escHtml(r.saved.reason || '')}</div>`;
    else if (r.saved && r.saved.saved) h += `<div class="tg-audit-fix-ok">已先保存当前工程 · 备份 ${escHtml(r.saved.backup || '')}</div>`;
    h += `<div>${escHtml(r.summary)}</div>`;
    if ((r.points || []).length) h += `<ul>${r.points.map(x => `<li>${escHtml(x)}</li>`).join('')}</ul>`;
    const sug = r.suggestions || [];
    if (r.no_change_needed) h += `<div class="tg-audit-fix-ok">✓ 无需修改</div>`;
    if (sug.length) {
      h += `<div style="margin-top:5px"><b>具体建议：</b></div>` + sug.map(x =>
        `<div class="tg-audit-fix-item"><b>${escHtml(tgFixLabel(x))}</b> <code>${escHtml(x.id.slice(0, 8))}</code> · ${escHtml(x.reason || '')}</div>`
      ).join('');
    }
    box.innerHTML = h;
    box.classList.remove('hidden');
  } catch (e) {
    box.innerHTML = `<div class="tg-warn">AI 复核失败：${escHtml(e.message)}</div>`;
    box.classList.remove('hidden');
  } finally { if (btn) btn.disabled = false; if (aiTxt) aiTxt.textContent = 'AI 复核'; }
}

function tgRenderCopy(r) {
  const box = $('tg-deploy-detail');
  if (!r.ok) {
    const v = r.validation || {};
    box.innerHTML = `<div class="tg-error">${escHtml(r.error || '生成失败')}</div>` +
      ((v.issues || []).length ? `<div class="tg-deploy-verify">` + v.issues.map(x =>
        `<div class="${x.level === 'block' ? 'tg-deploy-block' : 'tg-warn'}">${escHtml(x.level === 'block' ? '✕' : '⚠')} ${escHtml(x.text)}</div>`).join('') + `</div>` : '');
    return;
  }
  tg.deploy.copy = r;
  const v = r.validation || {};
  let h = `<div class="tg-deploy-sum">${escHtml(r.mode_cn || '按源整批覆盖')} · ${escHtml(v.summary || '验证通过')} · 覆盖 ${(r.deletions || []).length} 条 · 新增 ${r.total_added} 条</div>`;
  h += `<div class="tg-deploy-path"><b>${escHtml(r.copy_name)}</b><span>${escHtml(r.copy)}</span></div>`;
  h += `<div class="tg-deploy-note2">基准 ${escHtml(r.base_name)} · 原文件已备份：${escHtml(r.backup)}</div>`;
  (r.changes || []).forEach(c => {
    h += `<div class="tg-deploy-group"><div class="tg-deploy-group-head">#${escHtml(c.number)} ${escHtml(c.title)} <em>${c.before} → ${c.after} 条（清空 ${c.removed_managed} / 新增 ${(c.added || []).length}）</em></div>`;
    (c.added || []).forEach(a => {
      h += `<div class="tg-deploy-line"><code>${escHtml(a.line || (a.trigger + ' - ' + a.function))}</code><span>${escHtml(a.input || '无目标输入')}${a.value ? ' · 值 ' + escHtml(a.value) : ''} · 延迟 ${a.delay}ms</span></div>`;
    });
    h += `</div>`;
  });
  if ((r.warnings || []).length) h += `<div class="tg-deploy-warn">${r.warnings.map(escHtml).join('；')}</div>`;
  box.innerHTML = h;
}
async function tgVerifyDeploy() {
  try {
    const v = await api('/api/triggers/deploy/verify');
    const box = $('tg-deploy-verify');
    if (!v.ok) {
      box.innerHTML = `<div class="tg-warn">回读校准：${escHtml((v.issues || []).join('；') || '未核对通过')}</div>`;
      return;
    }
    box.innerHTML = `<div class="tg-deploy-sum">回读校准通过 · ${escHtml(v.checked_preset)} · 共 ${v.actual_total} 条触发器 · 上次工具部署 ${v.managed_count} 条</div>`;
  } catch (e) {
    $('tg-deploy-verify').innerHTML = `<div class="tg-warn">回读校准失败：${escHtml(e.message)}</div>`;
  }
}
async function tgExecuteDeploy(steps, mode, scopeKeys, confirmWipe) {
  const btn = $('btn-tg-copy');
  btn.disabled = true; btn.textContent = '部署中…'; tgDeployMsg('正在备份、生成副本并载入…');
  try {
    const r = await api('/api/triggers/deploy/copy', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ steps, inputs: (tg.catalog && tg.catalog.inputs) || [], mode, scope_keys: scopeKeys, confirm_wipe: confirmWipe })
    });
    tgRenderCopy(r);
    if (!r.ok) {
      tgDeployMsg(r.error || '验证未通过，已阻止部署', 'err');
      return;
    }
    const st = await loadTriggersDeployStatus();
    if (st && !st.safe_to_load) { tgDeployMsg('正在录制或推流，已拒绝载入', 'err'); return; }
    const lr = await api('/api/triggers/deploy/load', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: r.copy, confirm: true })
    });
    if (!lr.ok) { tgDeployMsg(lr.error || '载入失败', 'err'); return; }
    tg.cart = []; tg.cartOpen = null; tgCartSave(); tgHideWipeConfirm();
    tg.catalog = null;            // 清掉缓存，确保重新读目录
    await loadTriggersCatalog();  // 载入新副本后刷新左侧 vMix 源与别名台账
    tgDeployMsg('已部署并载入', 'ok');
    setTimeout(() => { tgVerifyDeploy(); loadTriggersAudit(); loadTriggersDeployStatus(); }, 3500);
  } catch (e) { tgDeployMsg('失败：' + e.message, 'err'); }
  finally { btn.disabled = false; btn.textContent = '部署执行'; }
}
$('btn-tg-copy').addEventListener('click', async () => {
  tgHideWipeConfirm();
  if (!tg.cart.length) { tgDeployMsg('请先在 ② 生成方案并加入待部署清单', 'err'); return; }
  const steps = tg.cart.flatMap(x => x.steps || []);
  const mode = tgWipeMode(), scopeKeys = tgWipeScopeKeys();
  tgDeployMsg('正在预检覆盖范围与冲突…');
  try {
    const p = await api('/api/triggers/deploy/copy', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ steps, inputs: (tg.catalog && tg.catalog.inputs) || [], mode, scope_keys: scopeKeys, preview: true })
    });
    if (!p.ok) {
      tgRenderCopy(p);
      tgDeployMsg(p.error || '验证未通过，已阻止部署', 'err');
      return;
    }
    if (p.needs_confirm) { tgShowWipeConfirm(p); tgDeployMsg('请先核对上方将覆盖的触发器', 'err'); return; }
    await tgExecuteDeploy(steps, mode, scopeKeys, false);
  } catch (e) { tgDeployMsg('失败：' + e.message, 'err'); }
});
$('tg-wipe-confirm').addEventListener('click', async e => {
  if (e.target.closest('#btn-tg-wipe-no')) { tgHideWipeConfirm(); tgDeployMsg('已取消覆盖'); return; }
  if (!e.target.closest('#btn-tg-wipe-ok') || !tg.deploy.pending) return;
  const p = tg.deploy.pending;
  const steps = tg.cart.flatMap(x => x.steps || []);
  await tgExecuteDeploy(steps, p.mode, tgWipeScopeKeys(), true);
});
$('btn-tg-scope').addEventListener('click', () => {
  tgRenderWipeScope();
  $('tg-wipe-scope').classList.toggle('hidden');
});
$('tg-wipe-scope-list').addEventListener('change', e => {
  if (e.target.matches('input[type=checkbox]')) {
    tg.deploy.scope = new Set([...document.querySelectorAll('#tg-wipe-scope-list input:checked')].map(x => x.value));
  }
});
$('tg-wipe-mode').addEventListener('change', () => {
  tgHideWipeConfirm();
  $('btn-tg-scope').disabled = tgWipeMode() === 'all';
  $('tg-wipe-scope').classList.add('hidden');
});
$('btn-tg-audit').addEventListener('click', async () => {
  const btn = $('btn-tg-audit'), txt = btn.querySelector('.tg-tool-txt');
  btn.disabled = true;
  if (txt) txt.textContent = '保存并校对…';
  try { await loadTriggersAudit(true); }
  finally { btn.disabled = false; if (txt) txt.textContent = '校对'; }
});
$('btn-tg-audit-ai').addEventListener('click', () => tgRunAuditAI());
$('tg-audit-fix').addEventListener('click', e => {
  if (!e.target.closest('#btn-tg-apply-fix')) return;
  const a = tg.deploy.audit;
  if (!a || !(a.fixed_steps || []).length) return;
  tgCartAdd({ ok: true, summary: '按校对建议修正', steps: a.fixed_steps });
});
$('btn-tg-deployed-toggle').addEventListener('click', () => $('tg-deployed-list').classList.toggle('hidden'));
$('btn-tg-restore').addEventListener('click', async () => {
  const btn = $('btn-tg-restore');
  const st = await loadTriggersDeployStatus();
  if (st && !st.safe_to_load) { tgDeployMsg('正在录制或推流，已拒绝载入', 'err'); return; }
  const path = (st && st.last_copy && st.last_copy.before_preset) || (st && st.current_preset);
  if (!path) { tgDeployMsg('没有可恢复的预设', 'err'); return; }
  btn.disabled = true; btn.textContent = '恢复中…';
  try {
    const r = await api('/api/triggers/deploy/load', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, confirm: true, restore: true })
    });
    tgDeployMsg(r.ok ? '已回到载入前的预设' : (r.error || '恢复失败'), r.ok ? 'ok' : 'err');
    if (r.ok) {
      tg.catalog = null;
      await loadTriggersCatalog();
      setTimeout(() => { loadTriggersAudit(); loadTriggersDeployStatus(); }, 2500);
    }
  } catch (e) { tgDeployMsg('失败：' + e.message, 'err'); }
  finally { btn.disabled = false; btn.textContent = '回到载入前'; }
});
$('btn-tg-help').addEventListener('click', () => $('tg-deploy-help').classList.toggle('hidden'));
tgCartLoad();

/* ---------- 启动 ---------- */
async function detectVmix() {
  try {
    const info = await api('/api/vmix/info');
    state.vmixConnected = info.connected;
    setVmixConn(!!info.connected, info.connected ? `Vmix ${info.version} 已连接` : 'Vmix 未连接');
  } catch (e) {
    setVmixConn(false, 'Vmix 未连接');
  }
}

/* ---------- 顶栏菜单：视图切换（事件委托，避免缓存/重建导致绑定失效） ---------- */
const VIEWS = ['project', 'triggers', 'monitor', 'sd', 'model'];
function switchView(name) {
  if (!VIEWS.includes(name)) return;
  document.body.dataset.view = name;
  document.querySelectorAll('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  VIEWS.forEach(v => $('view-' + v).classList.toggle('hidden', v !== name));
  if (name === 'sd') loadSdConfig();
  if (name === 'model') loadLlmConfig();
  if (name === 'project') loadAudio();
  if (name === 'monitor') { if (monitor.data) renderMonitor(monitor.data); pollMonitor(); }
  if (name === 'triggers') { loadTriggersCatalog(); loadTriggersDeployStatus(); loadTriggersAudit(); }
}
const topnav = $('topnav');
if (topnav) {
  topnav.addEventListener('click', (e) => {
    const btn = e.target.closest('.nav-item');
    if (btn && topnav.contains(btn)) switchView(btn.dataset.view);
  });
}

/* ---------- 启动时恢复项目状态（刷新页面不丢扫描结果与同步状态） ---------- */
async function restoreState() {
  try {
    const d = await api('/api/state');
    if (d.active && d.state && d.state.scan) {
      const s = d.state;
      state.projectPath = s.root;
      $('path-input').value = s.root;
      try { localStorage.setItem('escaleta_path', s.root); } catch (e) {}
      state.sdSelected = new Set(s.sd_selected_keys || []);
      renderScan(s.scan, s.inputs || [], s.synced || {});
      renderDynamics(s.dynamics || []);
      return true;
    }
  } catch (e) {}
  // 后端状态丢失（如服务重启）时，用上次保存的路径自动重新扫描
  let cached = '';
  try { cached = localStorage.getItem('escaleta_path') || ''; } catch (e) {}
  if (cached) {
    $('path-input').value = cached;
    await doScan(cached);
    return true;
  }
  return false;
}

async function bootstrap() {
  detectVmix();
  loadSdTarget();
  pollMonitor();
  await restoreState();
  await refreshVmixSources();
  await Promise.all([loadAudio(), loadSdConfig(), loadLlmConfig()]);
}
bootstrap();

// 直播监控（只读快照）与源列表定时刷新
setInterval(pollMonitor, 2000);
setInterval(async () => {
  if (state.vmixConnected) await refreshVmixSources();
}, 5000);
// Excel 保存后自动同步到 Vmix 标题源
setInterval(() => { if (state.projectPath) watchDynamics(); }, 2500);

/* ================= 音频面板：vMix 里的音频源 ================= */
const AUDIO_BUSES = ['M', 'A', 'B'];
const audio = { connected: false, sources: [], buses: {}, loaded: false, busy: false };

function audioEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function audioKey(s) { return String(s.key || s.number || ''); }

async function saveAudioSelection() {
  try {
    await api('/api/streamdeck/audio-select', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys: [...state.sdAudioSelected] }),
    });
  } catch (e) { toast('保存音频勾选失败：' + e.message); }
}

function audioUpdateCount() {
  const el = $('audio-count');
  if (!el || !audio.loaded) return;
  if (!audio.connected) { el.textContent = '未连接'; return; }
  const picked = state.sdAudioSelected ? state.sdAudioSelected.size : 0;
  el.textContent = picked ? `${audio.sources.length} 路音频 · 已勾 ${picked}` : `${audio.sources.length} 路音频`;
}

function audioApply(d) {
  audio.connected = !!d.connected;
  audio.sources = d.sources || [];
  audio.buses = d.buses || {};
  audio.loaded = true;
  // 已勾选但 vMix 里已不存在的音频源（被删除）：从勾选里剔除并保存
  if (audio.connected && state.sdAudioSelected.size) {
    const valid = new Set(audio.sources.map(audioKey));
    const kept = [...state.sdAudioSelected].filter(k => valid.has(k));
    if (kept.length !== state.sdAudioSelected.size) {
      state.sdAudioSelected = new Set(kept);
      saveAudioSelection();
    }
  }
  audioRender();
  updateSdCount();
}

async function loadAudio() {
  try {
    audioApply(await api('/api/audio'));
  } catch (e) {
    audio.connected = false;
    audioRender();
  }
}

function audioRender() {
  const list = $('audio-list');
  if (!list) return;
  const countEl = $('audio-count');
  const busesEl = $('audio-buses');
  if (!audio.connected) {
    if (countEl) countEl.textContent = '未连接';
    if (busesEl) busesEl.innerHTML = '';
    list.innerHTML = '<div class="empty">vMix 未连接（检查 127.0.0.1:8088 的 Web Controller）</div>';
    return;
  }
  audioUpdateCount();
  if (busesEl) {
    busesEl.innerHTML = [['M', '主输出 M'], ['A', 'A 路'], ['B', 'B 路']].map(([k, label]) => {
      const b = audio.buses[k] || {};
      return `<span class="audio-bus-pill${b.muted ? ' muted' : ''}">${label} · ${audioEsc(b.volume === undefined ? '—' : b.volume)}%${b.muted ? ' · 静音' : ''}</span>`;
    }).join('');
  }
  if (!audio.sources.length) {
    list.innerHTML = '<div class="empty">vMix 里暂时没有带音频的源</div>';
    return;
  }
  list.innerHTML = audio.sources.map((s) => {
    const n = audioEsc(s.number);
    const k = audioEsc(audioKey(s));
    const on = s.buses || [];
    const busBtns = AUDIO_BUSES.map(b =>
      `<button type="button" class="audio-bus${on.includes(b) ? ' on' : ''}" data-act="bus" data-num="${n}" data-bus="${b}" title="${on.includes(b) ? '点击撤出 ' + b + ' 路' : '点击接入 ' + b + ' 路'}">${b}</button>`
    ).join('');
    const tags = [];
    if (s.on_air) tags.push('<span class="audio-tag air">在播</span>');
    if (s.muted) tags.push('<span class="audio-tag mute">静音</span>');
    const picked = state.sdAudioSelected.has(audioKey(s));
    return `<div class="audio-row${s.on_air ? ' on-air' : ''}" data-num="${n}">
      <div class="audio-row-head">
        <b class="audio-title" title="${audioEsc(s.title)}">${audioEsc(s.title)}</b>
        <span class="audio-kind">#${n} · ${audioEsc(s.type)}</span>
        ${tags.join('')}
      </div>
      <div class="audio-row-ctl">
        <span class="audio-lbl">总线</span>
        <span class="audio-bus-btns">${busBtns}</span>
        <span class="audio-lbl">音量</span>
        <input type="range" class="audio-vol" min="0" max="100" step="1" value="${audioEsc(s.volume)}" data-act="volume" data-num="${n}" title="拖动松手后生效">
        <span class="audio-vol-val">${audioEsc(s.volume)}</span>
        <button type="button" class="btn tiny audio-mute${s.muted ? ' on' : ''}" data-act="mute" data-num="${n}">${s.muted ? '取消静音' : '静音'}</button>
      </div>
      <div class="audio-row-foot">
        <label class="audio-sd" title="勾选后同步到 Stream Deck：按一下打开子菜单，内含 M / A / B 与静音开关">
          <input type="checkbox" data-act="sdchk" data-key="${k}"${picked ? ' checked' : ''}><span>上 Stream Deck</span>
        </label>
      </div>
    </div>`;
  }).join('');
}

async function audioSend(payload, okMsg) {
  if (audio.busy) return;
  audio.busy = true;
  try {
    const d = await api('/api/audio/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    if (d.state) audioApply(d.state);
    if (okMsg) toast(okMsg);
  } catch (err) {
    toast('音频操作失败：' + err.message);
    await loadAudio();
  } finally {
    audio.busy = false;
  }
}

if ($('btn-audio-refresh')) $('btn-audio-refresh').addEventListener('click', () => loadAudio());
const audioList = $('audio-list');
if (audioList) {
  audioList.addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const num = btn.dataset.num;
    const src = audio.sources.find(s => s.number === num);
    if (!src) return;
    const act = btn.dataset.act;
    if (act === 'bus') {
      const bus = btn.dataset.bus;
      const on = !(src.buses || []).includes(bus);
      audioSend({ action: 'bus', input: num, bus: bus, on: on }, `「${src.title}」${on ? '接入' : '撤出'} ${bus} 路`);
    } else if (act === 'mute') {
      audioSend({ action: 'mute', input: num, on: !src.muted }, !src.muted ? `「${src.title}」已静音` : `「${src.title}」已取消静音`);
    }
  });
  audioList.addEventListener('input', (e) => {
    const el = e.target;
    if (!el || el.dataset.act !== 'volume') return;
    const row = el.closest('.audio-row');
    const val = row && row.querySelector('.audio-vol-val');
    if (val) val.textContent = el.value;
  });
  audioList.addEventListener('change', (e) => {
    const el = e.target;
    if (!el) return;
    if (el.dataset.act === 'sdchk') {
      // 勾选 / 取消勾选「上 Stream Deck」：保存勾选并刷新计数，不整块重绘
      const k = el.dataset.key;
      if (el.checked) state.sdAudioSelected.add(k); else state.sdAudioSelected.delete(k);
      updateSdCount();
      saveAudioSelection();
      return;
    }
    if (el.dataset.act !== 'volume') return;
    audioSend({ action: 'volume', input: el.dataset.num, value: Number(el.value) }, `音量已调到 ${el.value}`);
  });
}
setInterval(() => {
  const box = $('audio-list');
  if (!box || !audio.loaded) return;
  const view = box.closest('.view');
  if (view && view.classList.contains('hidden')) return;
  const ae = document.activeElement;
  if (box.matches(':hover') || (ae && box.contains(ae))) return;
  loadAudio();
}, 3000);

/* 允许用地址栏 #sd / #model / #project 直接打开某个页面 */
(function () {
  const h = (location.hash || '').replace(/^#/, '');
  if (VIEWS.includes(h) && h !== 'project') switchView(h);
})();
