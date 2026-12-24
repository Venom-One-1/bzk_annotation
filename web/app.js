'use strict';

const statusNames = {new: '未标注', draft: '标注中', done: '已标注'};
const eyeNames = {OD: '右眼（OD）', OS: '左眼（OS）'};
const findings = {positive: '阳性', negative: '阴性'};
const patientIdOrder = new Intl.Collator('en', {numeric: true});
const state = {tasks: [], vocabulary: [], active: null, busy: true, filter: 'all'};
const byId = id => document.getElementById(id);
const apiPath = id => '/api/tasks/' + encodeURIComponent(id);

async function request(url, options) {
  const response = await annotator.fetch(url, {cache: 'no-store', ...options});
  if (!response.ok) {
    const error = new Error('请求失败（' + response.status + '）');
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function matchesStatus(task, filter) {
  return filter === 'all' || task.status === filter;
}

function filteredTasks(filter) {
  const rows = state.tasks.filter(task => matchesStatus(task, filter));
  if (filter === 'draft' || filter === 'done') {
    // UTC timestamps have fixed precision. Stable sorting keeps full-list order for ties.
    rows.sort((a, b) => (b.updated_at ?? '').localeCompare(a.updated_at ?? ''));
  }
  return rows;
}

function qualityCandidates(slot, info) {
  return slot === 'bottom' ? info.candidates.filter(image => image.modality === 'OCT') : info.candidates;
}

function selectedImages(task) {
  const selected = {};
  for (const [eye, info] of Object.entries(task.eyes)) {
    const defaultOCT = info.bottom.candidates[info.bottom.default_index];
    selected[eye] = {top: info.top.default_index, bottom: qualityCandidates('bottom', info.bottom).indexOf(defaultOCT)};
  }
  return selected;
}

async function makeSession(task) {
  const ctx = {task, selected: selectedImages(task), version: 0, saved: 0, timer: null, saving: null, conflict: false, error: '',
    confirmed: packAnswers(task.answers), sent: [], recovery: ''};
  await restoreDraft(ctx);
  updateSummary(task);
  return ctx;
}

// Stable field order also makes the sent snapshot independent of later edits.
function packAnswers(answers) {
  const normalized = {};
  for (const eye of Object.keys(eyeNames)) {
    const answer = answers[eye];
    if (!answer) continue;
    const quality = answer.image_quality || {};
    // Independent clicks can insert diseases in a different order than the server returns.
    const choices = answer.choices && Object.fromEntries(Object.keys(answer.choices).sort().map(d => [d, answer.choices[d]]));
    normalized[eye] = {
      choice: answer.choice === 'other' ? null : answer.choice,
      choices,
      disease_tags: (answer.disease_tags || []).filter(name => name.trim()),
      image_quality: Object.fromEntries(Object.keys(quality).sort().map(url => [url, quality[url]]))
    };
  }
  return JSON.stringify(normalized);
}

function cacheKey(taskId) {
  return 'bzk-review-v2:' + encodeURIComponent(annotator.username) + ':' + taskId;
}

// Old source drafts may use different diseases and image identifiers. Never replay them as a merged answer.
function sourceDraftWarnings(task) {
  const warnings = [];
  for (const id of task.source_task_ids ?? []) {
    try {
      const pending = JSON.parse(sessionStorage.getItem(cacheKey(id)));
      if (!pending?.latest) continue;
      const answers = JSON.parse(pending.latest);
      const original = {...task, disease: '', diseases: null};
      warnings.push('本页有待核对的旧草稿 ' + id + '　' + describeDraft({task: original}, answers));
    } catch {
      warnings.push('无法读取旧任务 ' + id + ' 的本地草稿，请核对标注。');
    }
  }
  return warnings;
}

function cacheDraft(ctx) {
  const key = cacheKey(ctx.task.id);
  try {
    if (ctx.saved === ctx.version) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify({
      tagEditor: true, revision: ctx.task.revision, status: ctx.task.status, base: ctx.confirmed,
      sent: ctx.sent, latest: packAnswers(ctx.task.answers)
    }));
  } catch {
    // The unsaved-changes prompt still protects tabs where storage is unavailable.
  }
}

function knownWrite(server, revision, sent) {
  if (server.revision !== revision + 1 || server.status === 'done') return false;
  return sent.includes(packAnswers(server.answers));
}

function conclusionText(task, answer) {
  const wholeEye = {indeterminate: '无法判断', normal: '未见异常', other: '其他'};
  if (wholeEye[answer.choice]) return wholeEye[answer.choice];
  if (task.diseases?.length > 1) {
    return task.diseases.filter(d => answer.choices?.[d])
      .map(d => d + findings[answer.choices[d]]).join(', ');
  }
  return answer.choice ? task.disease + findings[answer.choice] : '';
}

function describeDraft(ctx, answers) {
  return Object.entries(answers).map(([eye, a]) => {
    const values = [conclusionText(ctx.task, a) || '未选阳性或阴性', ...(a.disease_tags || []).map(displayTag),
      a.note, a.doctor_note, ...(a.selected_labels || [])];
    for (const slot of ['top', 'bottom']) {
      for (const [index, candidate] of qualityCandidates(slot, ctx.task.eyes[eye][slot]).entries()) {
        const quality = a.image_quality?.[candidate.original_url];
        if (typeof quality === 'boolean') {
          values.push(slotCaption(slot, candidate) + ' 第' + (index + 1) + '张' + (quality ? '质量差' : '质量过关'));
        }
      }
    }
    return eyeNames[eye] + ' ' + values.filter(Boolean).join('，');
  }).join('；');
}

// A tab may have been refreshed during the last write from the previous form.
// Recover that draft using its original fields before opening the new editor.
async function restoreLegacyDraft(ctx, pending, latest) {
  const task = ctx.task;
  const path = apiPath(task.id);
  const snapshot = answers => {
    const normalized = {};
    for (const [eye, a] of Object.entries(answers)) {
      normalized[eye] = {doctor_note: '', selected_labels: [], ...a};
    }
    return JSON.stringify(normalized, ['OD', 'OS', 'choice', 'note', 'doctor_note', 'selected_labels']);
  };
  const sent = pending.sent.map(value => JSON.parse(value));
  const matchesSent = remote => remote.revision === pending.revision + 1 && remote.status !== 'done' &&
    Object.values(remote.answers).every(a => !a.disease_tags.some(Boolean) && !Object.keys(a.image_quality || {}).length) &&
    sent.some(a => snapshot(a) === snapshot(remote.answers));
  const current = snapshot(task.answers);
  const sameBase = task.revision === pending.revision && task.status === pending.status &&
    snapshot(JSON.parse(pending.base)) === current;
  try {
    if (!sameBase && !matchesSent(task)) throw new Error('服务器版本已变化');
    // Settle a possible in-flight write before restoring a local undo of that edit.
    const writes = [];
    if (sameBase && current === snapshot(latest)) {
      const outstanding = sent.find(a => snapshot(a) !== current);
      if (outstanding) writes.push(outstanding);
    }
    if (writes.length || current !== snapshot(latest)) writes.push(latest);
    let revision = task.revision;
    for (const answers of writes) {
      const put = () => request(path + '/review', {method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({answers, revision, complete: false})});
      try {
        revision = (await put()).revision;
      } catch (error) {
        if (error.status !== 409) throw error;
        const remote = await request(path);
        if (!matchesSent(remote)) throw error;
        revision = remote.revision;
        if (snapshot(remote.answers) !== snapshot(answers)) revision = (await put()).revision;
      }
    }
    if (writes.length) Object.assign(task, await request(path));
    ctx.confirmed = packAnswers(task.answers);
    cacheDraft(ctx);
  } catch {
    ctx.recovery = '请核对升级前本页待保存的修改：' + describeDraft(ctx, latest);
  }
}

function isNormalTag(value) {
  const name = value.toLowerCase().replace(/[\s_]+/g, ' ').trim();
  return name === 'no abnormality' || name === '未见异常';
}

// Pending snapshots from the three-input form must match the server's view of legacy normal-only answers.
function restoreNormalChoice(snapshot, stored) {
  const answers = JSON.parse(snapshot);
  for (const [eye, answer] of Object.entries(answers)) {
    if (stored[eye]?.unresolved_normal_tag) continue;
    const tags = answer.disease_tags.filter(tag => tag.trim());
    if (answer.choice === null && !Object.keys(answer.choices ?? {}).length && tags.length && tags.every(isNormalTag)) {
      answer.choice = 'normal';
      answer.disease_tags = [];
    }
  }
  return JSON.stringify(answers);
}

async function restoreDraft(ctx) {
  const task = ctx.task;
  try {
    const pending = JSON.parse(sessionStorage.getItem(cacheKey(task.id)));
    if (!pending) return;
    let answers = JSON.parse(pending.latest);
    const eyes = Object.keys(task.eyes);
    const oldEyes = Object.keys(answers);
    if (!Array.isArray(pending.sent) || !Number.isInteger(pending.revision) ||
        !eyes.every(eye => answers[eye]) || !oldEyes.every(eye => Object.hasOwn(eyeNames, eye))) return;
    if (oldEyes.length > eyes.length) {
      // Compare the old tab's baseline, in-flight writes and latest edit for the retained eye only.
      const project = snapshot => {
        const both = JSON.parse(snapshot);
        return JSON.stringify(Object.fromEntries(eyes.map(eye => [eye, both[eye]])));
      };
      pending.base = project(pending.base);
      pending.sent = pending.sent.map(project);
      pending.latest = project(pending.latest);
      answers = JSON.parse(pending.latest);
      if (pending.status === 'draft' && task.status === 'new') pending.status = 'new';
    }
    if (eyes.every(eye => !Object.hasOwn(answers[eye], 'disease_tags'))) {
      await restoreLegacyDraft(ctx, pending, answers);
      return;
    }
    if (!pending.tagEditor) {
      pending.base = restoreNormalChoice(pending.base, task.answers);
      pending.sent = pending.sent.map(snapshot => restoreNormalChoice(snapshot, task.answers));
      pending.latest = restoreNormalChoice(pending.latest, task.answers);
      answers = JSON.parse(pending.latest);
    }
    // A cached grade belongs to the exact image shown before the refresh.
    // Never replay a removed frame's grade against its replacement.
    const base = JSON.parse(pending.base);
    const sent = pending.sent.map(snapshot => JSON.parse(snapshot));
    for (const eye of eyes) {
      const {top, bottom} = task.eyes[eye];
      const current = new Set([...top.candidates, ...qualityCandidates('bottom', bottom)].map(i => i.original_url));
      if ([base, ...sent, answers].some(snapshot =>
        Object.keys(snapshot[eye].image_quality || {}).some(url => !current.has(url)))) {
        ctx.recovery = '影像已更换，请重新核对图像质量和上次未保存的修改。' + describeDraft(ctx, answers);
        return;
      }
    }
    // Older tag editors stored three padded slots and had no image quality field.
    pending.base = packAnswers(base);
    pending.sent = sent.map(packAnswers);
    pending.latest = packAnswers(answers);
    answers = JSON.parse(pending.latest);
    if (!eyes.every(eye => {
      const a = answers[eye];
      if (task.diseases?.length > 1) {
        if (!a.choices || (a.choice !== null && !isExclusiveChoice(a.choice))) return false;
        if (Object.entries(a.choices).some(([disease, value]) =>
          a.choice !== null || !task.diseases.includes(disease) || !Object.hasOwn(findings, value))) return false;
      } else if (a.choices) return false;
      return [null, 'indeterminate', 'normal', 'positive', 'negative'].includes(a.choice) &&
        a.disease_tags.every(value => typeof value === 'string') &&
        Object.values(a.image_quality).every(value => typeof value === 'boolean');
    })) return;
    const sameBase = pending.revision === task.revision && pending.status === task.status &&
      pending.base === ctx.confirmed;
    if (pending.latest === ctx.confirmed && !(sameBase && pending.sent.some(a => a !== ctx.confirmed))) {
      cacheDraft(ctx);
      return;
    }
    if (!sameBase && !knownWrite(task, pending.revision, pending.sent)) {
      ctx.recovery = '已载入服务器上的新记录。请核对本页上次未保存的修改：' + describeDraft(ctx, answers);
      return;
    }
    task.answers = answers;
    ctx.sent = sameBase ? pending.sent : [];
    ctx.version++;
    cacheDraft(ctx);
    ctx.timer = setTimeout(() => saveDraft(ctx), 0);
  } catch {
    // A malformed or unavailable local draft cannot replace the server record.
  }
}

function isExclusiveChoice(choice) {
  return choice === 'normal' || choice === 'indeterminate';
}

function canComplete(ctx) {
  return Object.values(ctx.task.answers).every(answer => {
    const tags = answer.disease_tags.filter(name => name.trim());
    if (isExclusiveChoice(answer.choice)) return !tags.length;
    if (tags.some(isNormalTag)) return false;
    if (ctx.task.diseases?.length > 1) {
      return ctx.task.diseases.every(d => Object.hasOwn(findings, answer.choices?.[d]));
    }
    return answer.choice === 'positive' || answer.choice === 'negative' || tags.length > 0;
  });
}

function clearTimer(ctx) {
  clearTimeout(ctx.timer);
  ctx.timer = null;
}

async function putReview(ctx, complete, answers = JSON.parse(packAnswers(ctx.task.answers))) {
  const result = await request(apiPath(ctx.task.id) + '/review', {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({answers, complete, revision: ctx.task.revision})
  });
  applyServerReview(ctx, result);
}

function updateSummary({id, status, updated_at}) {
  Object.assign(state.tasks.find(task => task.id === id), {status, updated_at});
}

function applyServerReview(ctx, result) {
  const changed = result.status !== ctx.task.status;
  const reordered = state.filter === result.status && result.updated_at !== ctx.task.updated_at;
  ctx.task.status = result.status;
  ctx.task.revision = result.revision;
  ctx.task.updated_at = result.updated_at;
  ctx.error = '';
  updateSummary(ctx.task);
  if (changed || reordered) renderList();
  if (reordered && !state.busy) revealCurrentRow();
}

function reportWriteError(ctx, error) {
  if (error.status === 401) {
    ctx.error = '登录已过期。请在新标签页打开个人阅片链接或重新登录，再回本页重试保存。';
    return;
  }
  ctx.conflict = error.status === 409;
  ctx.error = ctx.conflict
    ? '此任务已在其他窗口更新。请记下本页修改，刷新后核对。'
    : '保存失败。请检查连接后重试。';
}

// Serialize revisions. Edits made during a request are sent in the next iteration.
function saveDraft(ctx) {
  clearTimer(ctx);
  if (ctx.conflict) return Promise.resolve(false);
  if (ctx.saving) return ctx.saving;
  if (ctx.saved === ctx.version) return Promise.resolve(true);
  const run = async () => {
    try {
      while (ctx.saved !== ctx.version) {
        const snapshot = ctx.version;
        const latest = packAnswers(ctx.task.answers);
        // If the user reverted an edit during an unacknowledged write, first
        // settle that write so it cannot arrive after a no-op save of the base.
        const sent = latest === ctx.confirmed ? ctx.sent.find(a => a !== latest) || latest : latest;
        if (!ctx.sent.includes(sent)) ctx.sent.push(sent);
        cacheDraft(ctx);
        try {
          await putReview(ctx, false, JSON.parse(sent));
          ctx.confirmed = sent;
          if (sent === latest) ctx.saved = snapshot;
        } catch (error) {
          if (error.status !== 409) throw error;
          const remote = await request(apiPath(ctx.task.id));
          const received = packAnswers(remote.answers);
          if (received === packAnswers(ctx.task.answers)) ctx.saved = ctx.version;
          else if (!knownWrite(remote, ctx.task.revision, ctx.sent)) throw error;
          applyServerReview(ctx, remote);
          ctx.confirmed = received;
        }
        ctx.sent = [];
        cacheDraft(ctx);
      }
      return true;
    } catch (error) {
      reportWriteError(ctx, error);
      return false;
    }
  };
  ctx.saving = run().finally(() => {
    ctx.saving = null;
    if (ctx === state.active) renderControls();
  });
  renderControls();
  return ctx.saving;
}

// Capture the default grade only when a new review is written or an existing
// review is explicitly completed. Opening a historical record leaves it intact.
function fillDefaultQuality(task) {
  for (const [eye, {top, bottom}] of Object.entries(task.eyes)) {
    const quality = task.answers[eye].image_quality ??= {};
    for (const image of [...top.candidates, ...qualityCandidates('bottom', bottom)]) {
      quality[image.original_url] ??= false;
    }
  }
}

function markEdited(ctx, delay) {
  if (ctx !== state.active || state.busy || ctx.conflict) return;
  if (ctx.task.status === 'new') fillDefaultQuality(ctx.task);
  ctx.version++;
  ctx.error = '';
  ctx.recovery = '';
  cacheDraft(ctx);
  clearTimer(ctx);
  ctx.timer = setTimeout(() => saveDraft(ctx), delay);
  renderControls();
}

function setBusy(value) {
  state.busy = value;
  renderControls();
}

async function switchTask(id, {filter = state.filter, reveal = true} = {}) {
  if (state.busy) return;
  const previous = state.active;
  setBusy(true);
  try {
    if (previous && !(await saveDraft(previous))) return;
    if (typeof id === 'function') id = id();
    if (previous?.task.id !== id) {
      const data = id ? await request(apiPath(id)) : null;
      state.active = data ? await makeSession(data) : null;
    }
    state.filter = filter;
    renderScreen(reveal);
    updateLocation();
  } catch (error) {
    showError('任务载入失败。请检查连接后重试。');
  } finally {
    filterControl().value = filterValues[state.filter];
    setBusy(false);
  }
}

function changeFilter(filter) {
  return switchTask(() => {
    const matches = filteredTasks(filter);
    const previous = matches.find(task => task.id === state.active?.task.id);
    return previous?.id || matches[0]?.id || null;
  }, {filter});
}

function navigate(direction) {
  const target = state.active?.neighbors?.[direction];
  if (target) switchTask(target);
}

function updateLocation() {
  const url = new URL(location.href);
  url.searchParams.delete('task');
  if (state.active) {
    const task = state.active.task;
    url.searchParams.set('patient', task.patient_id);
    if (state.tasks.some(t => t.patient_id === task.patient_id && t.id !== task.id)) url.searchParams.set('task', task.id);
  } else url.searchParams.delete('patient');
  history.replaceState(history.state, '', url);
}

async function finishTask() {
  const ctx = state.active;
  if (state.busy || !ctx || ctx.conflict || !canComplete(ctx)) return;
  // Saving can move the current row out of the filter. Use the next row visible at click time.
  const nextId = ctx.neighbors?.next;
  setBusy(true);
  try {
    if (!(await saveDraft(ctx))) return;
    fillDefaultQuality(ctx.task);
    try {
      await putReview(ctx, true);
    } catch (error) {
      // A lost response can follow a committed write. Verify the exact result before advancing.
      const latest = await request(apiPath(ctx.task.id)).catch(() => null);
      if (latest?.status !== 'done' || packAnswers(latest.answers) !== packAnswers(ctx.task.answers)) {
        reportWriteError(ctx, error);
        return;
      }
      applyServerReview(ctx, latest);
    }
    ctx.confirmed = packAnswers(ctx.task.answers);
    ctx.task.review_warnings = [];
    ctx.recovery = '';
    cacheDraft(ctx);
    state.tasks = (await request('/api/tasks')).tasks.sort(compareTaskOrder);
    if (nextId) {
      state.active = await makeSession(await request(apiPath(nextId)));
      updateLocation();
    }
    renderScreen();
  } catch (error) {
    showError('审核结果已保存。下一任务载入失败，请使用任务列表重新打开。');
  } finally {
    setBusy(false);
  }
}

const filterValues = {all: 'all', new: 'unannotated', draft: 'in_progress', done: 'completed'};
const filterControl = () => byId('status-filter');
const cloneTemplate = id => byId(id).content.firstElementChild.cloneNode(true);

function showError(message) {
  const error = byId('app-error');
  error.textContent = message;
  error.hidden = !message;
}

function announceAllDone() {
  const element = byId('save-state');
  element.textContent = '全部任务已审核完成';
}

function shortPatientId(patientId) {
  return patientId.slice(patientId.lastIndexOf('/') + 1);
}

function compareTaskOrder(a, b) {
  return patientIdOrder.compare(shortPatientId(a.patient_id), shortPatientId(b.patient_id)) || a.number - b.number;
}

function displayTaskNumber(number) {
  const value = byId('task-number');
  value.textContent = number ?? '';
  value.parentElement.hidden = number == null;
}

function renderList() {
  const totals = {new: 0, draft: 0, done: 0};
  const diseasesByPatient = new Map();
  for (const task of state.tasks) {
    totals[task.status]++;
    const patient = shortPatientId(task.patient_id);
    if (!diseasesByPatient.has(patient)) diseasesByPatient.set(patient, new Set());
    diseasesByPatient.get(patient).add(task.disease);
  }
  byId('count-unannotated').textContent = totals.new;
  byId('count-in-progress').textContent = totals.draft;
  byId('count-completed').textContent = totals.done;
  const list = byId('task-list');
  const rows = [];
  const visible = filteredTasks(state.filter);
  const active = visible.findIndex(task => task.id === state.active?.task.id);
  displayTaskNumber(active < 0 ? null : active + 1);
  // If saving moves the open task out of the filter, retain its last visible neighbors.
  if (active >= 0) {
    state.active.neighbors = {previous: visible[active - 1]?.id, next: visible[active + 1]?.id};
  }
  for (const [index, task] of visible.entries()) {
    // Keep the scrolled rows in place while selection and review status change.
    let row = list.children[index];
    if (row?.dataset.task !== task.id) {
      row = cloneTemplate('task-row-template');
      row.dataset.task = task.id;
      row.dataset.patient = task.patient_id;
      row.addEventListener('click', () => switchTask(task.id, {reveal: false}));
    }
    const patient = shortPatientId(task.patient_id);
    const label = diseasesByPatient.get(patient).size > 1 ? patient + ' · ' + task.disease : patient;
    const number = row.querySelector('.row-number');
    const name = row.querySelector('.row-patient');
    if (number.textContent !== String(index + 1)) number.textContent = index + 1;
    if (name.textContent !== label) name.textContent = label;
    const tag = row.querySelector('.row-status');
    if (tag.dataset.state !== filterValues[task.status]) {
      tag.textContent = statusNames[task.status];
      tag.dataset.state = filterValues[task.status];
    }
    row.setAttribute('aria-current', String(task.id === state.active?.task.id));
    rows.push(row);
  }
  if (list.childElementCount !== rows.length || rows.some(row => row.parentNode !== list)) {
    list.replaceChildren(...rows);
  }
  byId('list-empty').hidden = rows.length > 0;
}

function renderControls() {
  const ctx = state.active;
  const {previous, next} = ctx?.neighbors ?? {};
  filterControl().disabled = state.busy;
  byId('export-reviewed').disabled = state.busy || !state.tasks.length;
  byId('prev-task').disabled = state.busy || !previous;
  byId('next-task').disabled = state.busy || !next;
  byId('task-list').inert = state.busy;
  byId('eyes').inert = state.busy;
  byId('complete-task').disabled = state.busy || !ctx || ctx.conflict || !canComplete(ctx) ||
    (ctx.task.status === 'done' && ctx.version === ctx.saved);
  if (!ctx) return;
  displayStatus(ctx.task.status);
  for (const fieldset of byId('eyes').querySelectorAll('.assessment')) fieldset.disabled = ctx.conflict;
  for (const button of byId('eyes').querySelectorAll('.quality-toggle')) button.disabled = ctx.conflict;
  const save = byId('save-state');
  save.dataset.state = ctx.error ? 'error' : ctx.saving ? 'saving' : 'saved';
  if (ctx.error) {
    save.textContent = ctx.error;
    if (!ctx.conflict) {
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.textContent = '重试保存';
      retry.disabled = state.busy;
      retry.addEventListener('click', () => ctx.version !== ctx.saved ? saveDraft(ctx) : finishTask());
      save.append(' ', retry);
    }
  } else if (ctx.recovery) {
    save.textContent = ctx.recovery;
    const discard = document.createElement('button');
    discard.type = 'button';
    discard.textContent = '采用服务器记录';
    discard.addEventListener('click', () => {
      ctx.recovery = '';
      cacheDraft(ctx);
      renderControls();
    });
    save.append(' ', discard);
  } else if (ctx.saving || ctx.version !== ctx.saved) save.textContent = '正在保存…';
  else if (ctx.task.status === 'done' && state.tasks.every(t => t.status === 'done')) announceAllDone();
  else save.textContent = {new: '尚未填写', draft: '草稿已保存', done: '审核已完成'}[ctx.task.status];
}

function slotCaption(slot, candidate) {
  if (slot === 'bottom') return candidate.modality === 'OCTA' ? '历史 OCTA 结构 B 扫描' : '独立 OCT';
  return candidate.modality === 'CFP' ? '彩照（CFP）' : 'SLO';
}

function buildSlot(ctx, eye, name, readOnly) {
  const info = ctx.task.eyes[eye][name];
  const el = cloneTemplate('slot-template');
  el.dataset.slot = name;
  const title = name === 'top' ? '彩照 / SLO' : 'OCT 结构扫描';
  el.querySelector('.slot-title').textContent = title;
  const selector = el.querySelector('.candidate-select');
  selector.setAttribute('aria-label', eyeNames[eye] + ' ' + title + '候选影像');
  const quality = el.querySelector('.quality-toggle');
  const unrecorded = el.querySelector('.quality-unrecorded');
  const answer = ctx.task.answers[eye];
  const source = el.querySelector('.source-name');
  const date = el.querySelector('.capture-date');
  const frame = el.querySelector('.slot-frame');
  const image = el.querySelector('.slot-image');
  const button = el.querySelector('.image-button');
  const empty = el.querySelector('.slot-empty');
  const message = el.querySelector('.slot-message');
  const candidates = qualityCandidates(name, info);
  const historical = readOnly && name === 'bottom' ? info.candidates.filter(image => image.modality === 'OCTA') : [];
  const list = candidates.concat(historical);
  for (const [index, candidate] of candidates.entries()) {
    const label = [String(index + 1) + '/' + candidates.length, slotCaption(name, candidate),
      candidate.capture_date || '日期不详'];
    selector.add(new Option(label.join(' · '), String(index)));
  }
  if (historical.length) {
    const group = document.createElement('optgroup');
    group.label = '历史 OCTA';
    for (const [index, candidate] of historical.entries()) {
      const label = [slotCaption(name, candidate), candidate.capture_date || '日期不详'];
      group.append(new Option(label.join(' · '), String(candidates.length + index)));
    }
    selector.append(group);
  }
  selector.hidden = list.length < 2;
  function updateQuality(candidate) {
    const canGrade = candidate && candidate.modality !== 'OCTA';
    const grade = answer.image_quality?.[candidate?.original_url];
    unrecorded.hidden = !canGrade || !readOnly || typeof grade === 'boolean';
    quality.hidden = !canGrade || !unrecorded.hidden;
    quality.disabled = readOnly || !!ctx.conflict;
    quality.setAttribute('aria-pressed', String(grade === true));
  }
  if (!readOnly) quality.addEventListener('click', () => {
    if (ctx.conflict || state.busy) return;
    const candidate = list[ctx.selected[eye][name]];
    const grades = answer.image_quality ??= {};
    grades[candidate.original_url] = !grades[candidate.original_url];
    markEdited(ctx, 0);
    updateQuality(candidate);
  });
  const update = () => {
    const index = ctx.selected[eye][name];
    const candidate = list[index];
    updateQuality(candidate);
    button.hidden = !candidate;
    empty.hidden = !!candidate;
    source.hidden = !candidate;
    date.hidden = !candidate;
    frame.hidden = candidate?.frame_index == null;
    if (!candidate) {
      message.textContent = info.missing || '缺少影像';
      return;
    }
    selector.value = String(index);
    source.textContent = slotCaption(name, candidate);
    date.textContent = candidate.capture_date || '日期不详';
    frame.textContent = candidate.frame_index == null ? '' : '帧号 ' + candidate.frame_index;
    const description = [ctx.task.patient_id, eyeNames[eye], source.textContent, date.textContent,
      frame.textContent].filter(Boolean).join(' · ');
    image.alt = description;
    image.src = candidate.url;
    button.setAttribute('aria-label', '放大 ' + description);
  };
  image.addEventListener('error', () => {
    button.hidden = true;
    empty.hidden = false;
    message.textContent = '影像加载失败';
  });
  selector.addEventListener('change', () => {
    ctx.selected[eye][name] = Number(selector.value);
    update();
  });
  button.addEventListener('click', () => {
    const candidate = list[ctx.selected[eye][name]];
    if (candidate) openViewer(candidate.original_url || candidate.url, image.alt, candidate.url);
  });
  update();
  return el;
}

function buildEye(ctx, eye, readOnly) {
  const details = ctx.task.eyes[eye];
  const answer = ctx.task.answers[eye];
  const element = cloneTemplate('eye-template');
  element.dataset.eye = eye;
  element.querySelector('.eye-title').textContent = eyeNames[eye];
  element.querySelector('.eye-code').textContent = eye;
  if (readOnly) {
    const reference = cloneTemplate('research-reference-template');
    reference.hidden = !details.label && !details.note;
    reference.querySelector('.reference-label').textContent = details.label;
    reference.querySelector('.reference-note-row').hidden = !details.note;
    reference.querySelector('.reference-note').textContent = details.note || '';
    const summary = cloneTemplate('review-summary-template');
    const tags = answer.disease_tags || [];
    summary.querySelector('.review-conclusion').textContent = conclusionText(ctx.task, answer) ||
      (tags.some(tag => tag.trim()) ? '仅填写病种' : '未填写');
    const displayTags = (ctx.task.display_tags?.[eye] ?? tags).filter(Boolean);
    if (!displayTags.length) summary.querySelector('.review-disease-tags').textContent = '—';
    for (const [index, value] of displayTags.entries()) {
      const tag = document.createElement('span');
      tag.textContent = value;
      tag.setAttribute('aria-label', '病种 ' + (index + 1) + '：' + tag.textContent);
      summary.querySelector('.review-disease-tags').append(tag);
    }
    const historical = [
      ['.review-legacy-choice', answer.legacy_other?.choice === 'other' ? '其他' : ''],
      ['.review-other-note', answer.legacy_other?.note || answer.note],
      ['.review-doctor-note', answer.doctor_note],
      ['.review-selected-labels', answer.selected_labels?.join('、')]
    ];
    for (const [selector, value] of historical) {
      if (!value) continue;
      const field = summary.querySelector(selector);
      field.textContent = value;
      field.parentElement.hidden = false;
    }
    element.querySelector('.assessment').replaceWith(reference, summary);
  } else {
    bindAssessment(ctx, eye, element, answer);
  }
  element.querySelector('.image-slots').replaceChildren(buildSlot(ctx, eye, 'top', readOnly), buildSlot(ctx, eye, 'bottom', readOnly));
  return element;
}

function bindAssessment(ctx, eye, element, answer) {
  const chips = element.querySelector('.disease-chips');
  const controls = element.querySelector('.disease-choices');
  const diseases = ctx.task.diseases ?? [ctx.task.disease];
  const multiple = diseases.length > 1;
  for (const disease of diseases) {
    for (const [value, suffix] of Object.entries(findings)) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'choice-label';
      button.value = value;
      button.dataset.disease = disease;
      button.textContent = disease + suffix;
      controls.append(button);
    }
  }
  const buttons = controls.querySelectorAll('.choice-label');
  const input = element.querySelector('.disease-tag');
  const feedback = element.querySelector('.tag-feedback');
  const title = element.querySelector('.doctor-note-title');
  input.id = 'disease-tag-' + eye;
  input.placeholder = '输入病种简称或名称';
  title.htmlFor = input.id;
  title.textContent = '请确认除' + ctx.task.disease + '以外的病种(如果有)';
  const list = element.querySelector('.disease-suggestions');
  const closeSuggestions = bindTagSuggestions(input, list, eye, confirm);
  const saved = answer.disease_tags.filter(value => value.trim());
  input.value = displayTag(saved.at(-1) || '');

  function render() {
    element.classList.toggle('exclusive-choice', isExclusiveChoice(answer.choice));
    for (const button of buttons) {
      const disease = button.dataset.disease;
      const selected = multiple && disease ? answer.choices[disease] : answer.choice;
      button.setAttribute('aria-pressed', String(button.value === selected));
    }
    chips.replaceChildren();
    for (const [index, value] of answer.disease_tags.entries()) {
      if (!value.trim()) continue;
      const chip = document.createElement('span');
      chip.className = 'disease-chip';
      const name = document.createElement('span');
      name.className = 'tag-name';
      name.textContent = displayTag(value);
      const remove = document.createElement('button');
      remove.className = 'remove-tag';
      remove.type = 'button';
      remove.textContent = '×';
      remove.setAttribute('aria-label', '删除 ' + name.textContent);
      remove.addEventListener('click', () => {
        answer.disease_tags.splice(index, 1);
        if (input.value === name.textContent) input.value = '';
        render();
        input.focus();
        markEdited(ctx, 0);
      });
      chip.append(name, remove);
      chips.append(chip);
    }
    feedback.textContent = answer.disease_tags.some(isNormalTag)
      ? '请删除历史未见异常标签，或点击“未见异常”确认本眼结论。' : '';
  }

  input.addEventListener('input', () => {
    if (!input.value || !isExclusiveChoice(answer.choice)) return;
    answer.choice = null;
    render();
    markEdited(ctx, 0);
  });

  function confirm(typed, entry) {
    if (!typed || input.matches(':disabled')) return;
    if (isNormalTag(typed)) {
      feedback.textContent = '请点击“未见异常”按钮确认。';
      return;
    }
    const value = entry ? entry.key : typed;
    const name = entry ? entry.abbreviation : typed;
    const current = answer.disease_tags.filter(tag => tag.trim());
    if (!current.some(tag => displayTag(tag).toLowerCase() === name.toLowerCase())) {
      current.push(value);
      answer.disease_tags = current;
      markEdited(ctx, 0);
    }
    input.value = name;
    render();
    input.select();
  }

  for (const button of buttons) {
    const mark = document.createElement('span');
    mark.className = 'choice-mark';
    mark.setAttribute('aria-hidden', 'true');
    const face = document.createElement('span');
    face.className = 'choice-face';
    face.append(mark, button.textContent);
    button.replaceChildren(face);
    button.addEventListener('click', () => {
      const disease = button.dataset.disease;
      if (multiple && disease) {
        answer.choice = null;
        if (answer.choices[disease] === button.value) delete answer.choices[disease];
        else answer.choices[disease] = button.value;
      } else {
        answer.choice = answer.choice === button.value ? null : button.value;
      }
      if (isExclusiveChoice(answer.choice)) {
        if (multiple) answer.choices = {};
        answer.disease_tags = [];
        input.value = '';
      }
      closeSuggestions();
      render();
      markEdited(ctx, 0);
    });
  }
  render();
}

function displayTag(value) {
  if (isNormalTag(value)) return 'No Abnormality';
  return state.vocabulary.find(entry => entry.key === value)?.abbreviation ?? value;
}

function editDistance(queryCharacters, name) {
  let previous = Array.from({length: name.length + 1}, (_, index) => index);
  let current = new Array(previous.length);
  for (let row = 0; row < queryCharacters.length; row++) {
    current[0] = row + 1;
    for (let column = 1; column <= name.length; column++) {
      const substitution = previous[column - 1] + (queryCharacters[row] === name[column - 1] ? 0 : 1);
      current[column] = Math.min(previous[column] + 1, current[column - 1] + 1, substitution);
    }
    [previous, current] = [current, previous];
  }
  return previous[name.length];
}

function tagMatchPriority(query, shortName, fullName) {
  if (shortName === query || fullName === query) return 1;
  const words = fullName.match(/[a-z0-9]+/g) ?? [];
  if (words.includes(query)) return 2;
  if (query.length >= 2 && words.map(word => word[0]).join('') === query) return 2;
  if (shortName.includes(query) || fullName.includes(query)) return 3;
  return 4;
}

function suggestTags(text) {
  const query = text.trim().toLowerCase();
  if (!query) return [];
  const entries = state.vocabulary.map(entry => {
    const shortName = entry.abbreviation.toLowerCase();
    const fullName = entry.full_name.toLowerCase();
    return {entry, shortName, fullName, priority: tagMatchPriority(query, shortName, fullName)};
  });
  // Use the entire vocabulary for spelling suggestions only when all three match tiers are empty.
  const matches = entries.filter(item => item.priority <= 3);
  const candidates = matches.length ? matches : entries;
  const characters = Array.from(query);
  const ranked = candidates.map(({entry, shortName, fullName, priority}) => {
    const shortDistance = editDistance(characters, shortName);
    const distance = shortName === fullName ? shortDistance : Math.min(shortDistance, editDistance(characters, fullName));
    return {entry, priority, distance};
  });
  // Stable sorting preserves vocabulary order within a tie.
  ranked.sort((left, right) => left.priority - right.priority || left.distance - right.distance);
  return ranked.map(item => item.entry);
}

function bindTagSuggestions(input, list, eye, confirm) {
  list.id = 'tag-options-' + eye;
  list.setAttribute('aria-label', eyeNames[eye] + '病种候选');
  input.setAttribute('aria-controls', list.id);
  let active = -1;

  function close() {
    list.hidden = true;
    list.replaceChildren();
    active = -1;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }
  function choose(entry) {
    close();
    confirm(entry.abbreviation, entry);
  }
  function showMatches() {
    close();
    const matches = suggestTags(input.value);
    if (!matches.length) return;
    for (const [position, entry] of matches.entries()) {
      const item = document.createElement('li');
      item.setAttribute('role', 'option');
      item.setAttribute('aria-selected', 'false');
      item.id = list.id + '-' + position;
      item.textContent = entry.label;
      item.addEventListener('mousedown', event => event.preventDefault());
      item.addEventListener('click', () => choose(entry));
      list.append(item);
    }
    list.hidden = false;
    list.scrollTop = 0;
    input.setAttribute('aria-expanded', 'true');
  }
  input.addEventListener('input', () => {
    const singleLine = input.value.replace(/[\r\n\v\f\u0085\u2028\u2029]+/g, ' ');
    if (input.value !== singleLine) input.value = singleLine;
    showMatches();
  });
  input.addEventListener('blur', close);
  input.addEventListener('keydown', event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      if (active >= 0) list.children[active].click();
      else {
        const typed = input.value.trim();
        const query = typed.toLowerCase();
        const exact = state.vocabulary.find(entry =>
          entry.abbreviation.toLowerCase() === query || entry.full_name.toLowerCase() === query);
        close();
        confirm(typed, exact);
      }
    } else if (event.key === 'Escape' && !list.hidden) {
      event.preventDefault();
      close();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (list.hidden) showMatches();
      if (list.hidden) return;
      event.preventDefault();
      const options = list.children;
      if (active >= 0) options[active].setAttribute('aria-selected', 'false');
      active = event.key === 'ArrowDown' ? Math.min(active + 1, options.length - 1) :
        active <= 0 ? options.length - 1 : active - 1;
      options[active].setAttribute('aria-selected', 'true');
      input.setAttribute('aria-activedescendant', options[active].id);
      options[active].scrollIntoView({block: 'nearest'});
    }
  });
  return close;
}

function displayStatus(value) {
  const status = byId('task-status');
  status.dataset.state = filterValues[value];
  status.textContent = statusNames[value];
}

// Horizontal gaps follow the actual rendered '无法判断' button, including its borders.
const choiceSpacing = new ResizeObserver(entries => {
  for (const entry of entries) {
    entry.target.parentElement.style.columnGap = (entry.borderBoxSize[0].inlineSize / 2) + 'px';
  }
});

function displayTask(ctx, readOnly) {
  const task = ctx.task;
  byId('patient-id').textContent = readOnly ? task.patient_id : shortPatientId(task.patient_id);
  const identity = task.final_group + '/' + task.final_patient_id;
  const finalIdentity = byId('final-identity');
  finalIdentity.hidden = !readOnly || identity === task.patient_id;
  finalIdentity.textContent = finalIdentity.hidden ? '' : '最终编号 ' + identity;
  byId('target-disease').textContent = task.disease;
  const warnings = [...(task.review_warnings ?? []), ...sourceDraftWarnings(task)];
  const warning = byId('review-warnings');
  warning.hidden = !warnings.length;
  warning.textContent = warnings.length ? ['请重新核对合并前的记录', ...warnings].join('\n') : '';
  const eyes = byId('eyes');
  choiceSpacing.disconnect();
  eyes.replaceChildren(...Object.keys(task.eyes).map(eye => buildEye(ctx, eye, readOnly)));
  for (const button of eyes.querySelectorAll('.choice-label[value="indeterminate"]')) {
    choiceSpacing.observe(button, {box: 'border-box'});
  }
}

function renderScreen(reveal = true) {
  const ctx = state.active;
  byId('export-feedback').textContent = '';
  showError('');
  renderList();
  filterControl().value = filterValues[state.filter];
  byId('task-detail').hidden = !ctx;
  byId('detail-empty').hidden = !!ctx;
  if (!ctx) {
    choiceSpacing.disconnect();
    byId('eyes').replaceChildren();
    byId('detail-empty').textContent = '当前筛选下没有任务';
    renderControls();
    return;
  }
  displayTask(ctx, false);
  renderControls();
  if (reveal) revealCurrentRow();
}

function revealCurrentRow() {
  const list = byId('task-list');
  const current = list.querySelector('[aria-current=true]');
  if (!current) return;
  const view = list.getBoundingClientRect();
  const row = current.getBoundingClientRect();
  // Round outwards to the nearest device pixel when the browser is zoomed.
  const scale = window.devicePixelRatio;
  if (row.top < view.top) list.scrollTop -= Math.ceil((view.top - row.top) * scale) / scale;
  else if (row.bottom > view.bottom) list.scrollTop += Math.ceil((row.bottom - view.bottom) * scale) / scale;
}

let viewerZoom = 1;
function resizeViewer() {
  const stage = byId('viewer-stage');
  const image = byId('viewer-image');
  if (!image.naturalWidth || !stage.clientWidth || !stage.clientHeight) return;
  const fit = viewerFitScale();
  image.style.width = Math.max(1, Math.round(image.naturalWidth * fit * viewerZoom)) + 'px';
  image.style.height = 'auto';
  image.style.maxWidth = 'none';
  image.style.maxHeight = 'none';
  stage.classList.toggle('can-pan', image.offsetWidth > stage.clientWidth || image.offsetHeight > stage.clientHeight);
  byId('zoom-level').textContent = Math.round(fit * viewerZoom * 100) + '%';
  byId('zoom-out').disabled = viewerZoom <= 0.5;
  byId('zoom-in').disabled = viewerZoom >= viewerMaximum();
}

function viewerFitScale() {
  const image = byId('viewer-image');
  const stage = byId('viewer-stage');
  // Use the available space at fit even when the current zoom has scrollbars.
  return Math.min(stage.offsetWidth / image.naturalWidth, stage.offsetHeight / image.naturalHeight, 1) || 1;
}

function viewerMaximum() {
  return Math.max(4, 1 / viewerFitScale());
}

function openViewer(url, title, fallbackUrl) {
  const dialog = byId('viewer');
  const image = byId('viewer-image');
  viewerZoom = 1;
  byId('viewer-title').textContent = title;
  byId('viewer-error').hidden = true;
  image.alt = title;
  image.onload = resizeViewer;
  image.onerror = () => {
    if (image.getAttribute('src') !== fallbackUrl) {
      byId('viewer-error').textContent = '原图加载失败，当前显示预览图。';
      byId('viewer-error').hidden = false;
      image.src = fallbackUrl;
      return;
    }
    byId('viewer-error').hidden = false;
    byId('viewer-error').textContent = '影像加载失败';
  };
  dialog.showModal();
  byId('viewer-stage').scrollTo(0, 0);
  image.src = url;
}

function zoomViewerBy(factor, pointer) {
  const image = byId('viewer-image');
  if (!image.naturalWidth) return;
  const next = Math.max(0.5, Math.min(viewerMaximum(), viewerZoom * factor));
  if (next === viewerZoom) return;
  const before = image.getBoundingClientRect();
  viewerZoom = next;
  resizeViewer();
  if (pointer && before.width && before.height) {
    // Use both rendered rectangles: the margins change when the image stops fitting.
    const after = image.getBoundingClientRect();
    const x = (pointer.clientX - before.left) / before.width;
    const y = (pointer.clientY - before.top) / before.height;
    byId('viewer-stage').scrollBy(after.left + x * after.width - pointer.clientX,
                                  after.top + y * after.height - pointer.clientY);
  }
}

function setupViewerGestures(dialog) {
  const stage = byId('viewer-stage');
  const image = byId('viewer-image');
  stage.addEventListener('wheel', event => {
    event.preventDefault();
    const unit = event.deltaMode;
    let delta = event.deltaY;
    if (unit === WheelEvent.DOM_DELTA_LINE) delta *= 16;
    if (unit === WheelEvent.DOM_DELTA_PAGE) delta *= stage.clientHeight;
    zoomViewerBy(Math.exp(-delta * 0.002), event);
  }, {passive: false});

  let drag = null;
  function stopDrag() {
    if (!drag) return;
    const id = drag.id;
    drag = null;
    stage.classList.remove('is-panning');
    if (image.hasPointerCapture(id)) image.releasePointerCapture(id);
  }
  image.addEventListener('pointerdown', event => {
    if (event.pointerType !== 'mouse' || event.button !== 0 || !stage.classList.contains('can-pan')) return;
    event.preventDefault();
    image.setPointerCapture(event.pointerId);
    drag = {id: event.pointerId, x: event.clientX, y: event.clientY};
    stage.classList.add('is-panning');
  });
  image.addEventListener('pointermove', event => {
    if (drag?.id !== event.pointerId) return;
    if (!(event.buttons & 1)) return stopDrag();
    stage.scrollBy(drag.x - event.clientX, drag.y - event.clientY);
    drag.x = event.clientX;
    drag.y = event.clientY;
  });
  for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    image.addEventListener(name, event => {
      if (drag?.id === event.pointerId) stopDrag();
    });
  }
  window.addEventListener('blur', stopDrag);
  dialog.addEventListener('close', stopDrag);
}

function setupViewer() {
  const dialog = byId('viewer');
  setupViewerGestures(dialog);
  const original = document.createElement('button');
  original.type = 'button';
  original.id = 'zoom-original';
  original.textContent = '1:1';
  original.setAttribute('aria-label', '原始尺寸（1:1）');
  byId('zoom-fit').before(original);
  original.addEventListener('click', () => {
    viewerZoom = 1 / viewerFitScale();
    resizeViewer();
  });
  byId('viewer-close').addEventListener('click', () => dialog.close());
  byId('zoom-in').addEventListener('click', () => zoomViewerBy(2));
  byId('zoom-out').addEventListener('click', () => zoomViewerBy(0.5));
  byId('zoom-fit').addEventListener('click', () => {
    viewerZoom = 1;
    resizeViewer();
  });
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });
  window.addEventListener('resize', () => {
    if (dialog.open) resizeViewer();
  });
}

async function exportReviewed() {
  if (state.busy) return;
  const feedback = byId('export-feedback');
  setBusy(true);
  feedback.dataset.state = 'pending';
  feedback.textContent = '正在导出…';
  try {
    if (state.active && !(await saveDraft(state.active))) {
      feedback.dataset.state = 'error';
      feedback.textContent = state.active.error;
      return;
    }
    await downloadWorkbook('/api/research/export.xlsx?status=done', '北自科前两批_已审核结果.xlsx');
    feedback.textContent = '已开始下载';
    feedback.dataset.state = 'done';
  } catch (error) {
    feedback.dataset.state = 'error';
    feedback.textContent = error.status ? error.message : '导出失败，请检查连接后重试。';
  } finally {
    setBusy(false);
  }
}

async function openResearch(event) {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (state.busy) return;
  setBusy(true);
  try {
    if (!state.active || await saveDraft(state.active)) annotator.navigate('/research');
  } finally {
    setBusy(false);
  }
}

async function showResearchTask(params) {
  document.body.classList.add('review-mode');
  document.title = '阅片回看 · 北自科';
  byId('reader-title').textContent = '阅片回看';
  byId('readonly-label').hidden = false;
  const link = byId('research-link');
  const results = new URL('/research', location.origin);
  for (const name of ['disease', 'status', 'choice']) {
    if (params.get(name)) results.searchParams.set(name, params.get(name));
  }
  link.href = results.href;
  link.textContent = '返回标注结果';
  try {
    const id = params.get('task');
    if (!id) throw new Error('缺少任务编号');
    const task = await request(apiPath(id));
    displayTaskNumber(task.number);
    displayTask({task, selected: selectedImages(task)}, true);
    displayStatus(task.status);
    byId('task-detail').hidden = false;
    byId('detail-empty').hidden = true;
  } catch (error) {
    byId('detail-empty').textContent = error.status === 410
      ? '该病例已移出本批标注范围。请返回标注结果选择其他病例。'
      : '无法载入此任务，请返回标注结果重新打开。';
  }
}

async function start() {
  await annotator.start();
  setupViewer();
  const params = new URLSearchParams(location.search);
  if (params.get('mode') === 'research') return showResearchTask(params);
  byId('export-reviewed').addEventListener('click', exportReviewed);
  byId('research-link').addEventListener('click', openResearch);
  byId('prev-task').addEventListener('click', () => navigate('previous'));
  byId('next-task').addEventListener('click', () => navigate('next'));
  byId('complete-task').addEventListener('click', finishTask);
  filterControl().addEventListener('change', event => {
    const filter = Object.keys(filterValues).find(key => filterValues[key] === event.target.value);
    if (filter) changeFilter(filter);
  });
  window.addEventListener('beforeunload', event => {
    const ctx = state.active;
    if (ctx && ctx.saved !== ctx.version) {
      event.preventDefault();
      event.returnValue = '';
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && state.active) saveDraft(state.active);
  });
  try {
    const patient = params.get('patient');
    const data = await request(patient ? '/api/tasks?' + new URLSearchParams({patient}) : '/api/tasks');
    state.tasks = data.tasks.sort(compareTaskOrder);
    state.vocabulary = data.disease_suggestions ?? [];
    const requestedTask = params.get('task');
    let first = state.tasks[0];
    if (requestedTask) {
      first = state.tasks.find(task => task.id === requestedTask) ??
        state.tasks.find(task => task.source_task_ids?.includes(requestedTask));
    } else if (patient) {
      first = state.tasks.find(task => task.patient_id === patient) ??
        state.tasks.find(task => task.source_patient_ids?.includes(patient));
      if (!first && !data.requested_patient_excluded) {
        first = state.tasks.find(task => task.patient_id === '眼底组/' + patient);
      }
    }
    renderList();
    setBusy(false);
    if ((patient || requestedTask) && !first) {
      byId('detail-empty').textContent = data.requested_patient_excluded
        ? '该病例已移出本批标注范围。请从任务列表选择其他病例。'
        : '未找到该病例，请从任务列表选择其他病例。';
      return;
    }
    await switchTask(first?.id || null);
  } catch (error) {
    byId('detail-empty').textContent = '任务列表载入失败';
    setBusy(false);
    showError('无法读取任务列表。请检查连接并刷新页面。');
  }
}

start();
