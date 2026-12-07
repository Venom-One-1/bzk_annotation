'use strict';

const statusNames = {new: '未标注', draft: '标注中', done: '已标注'};
const eyeNames = {OD: '右眼（OD）', OS: '左眼（OS）'};
const state = {tasks: [], active: null, busy: true, filter: 'all'};
const byId = id => document.getElementById(id);
const apiPath = id => '/api/tasks/' + encodeURIComponent(id);

async function request(url, options) {
  const response = await fetch(url, {cache: 'no-store', ...options});
  if (!response.ok) {
    const error = new Error('请求失败（' + response.status + '）');
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function currentTasks() {
  return state.tasks.filter(task => state.filter === 'all' || task.status === state.filter);
}

function selectedImages(task) {
  const selected = {};
  for (const [eye, info] of Object.entries(task.eyes)) {
    selected[eye] = {top: info.top.default_index, bottom: info.bottom.default_index};
  }
  return selected;
}

function makeSession(task) {
  const ctx = {task, selected: selectedImages(task), version: 0, saved: 0, timer: null, saving: null, conflict: false, error: '',
    confirmed: packAnswers(task.answers), sent: [], recovery: ''};
  restoreDraft(ctx);
  return ctx;
}

// Stable field order also makes the sent snapshot independent of later edits.
function packAnswers(answers) {
  const normalized = {};
  for (const [eye, answer] of Object.entries(answers)) {
    normalized[eye] = {doctor_note: '', ...answer};
  }
  return JSON.stringify(normalized, ['OD', 'OS', 'choice', 'note', 'doctor_note']);
}

function cacheKey(ctx) {
  const doctor = byId('campus-logout')?.dataset.doctor;
  return (doctor ? 'bzk-review:' + doctor + ':draft:' : 'bzk-review:draft:') + ctx.task.id;
}

function cacheDraft(ctx) {
  const key = cacheKey(ctx);
  try {
    if (ctx.saved === ctx.version) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify({
      revision: ctx.task.revision, status: ctx.task.status, base: ctx.confirmed,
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

function restoreDraft(ctx) {
  const task = ctx.task;
  try {
    const pending = JSON.parse(sessionStorage.getItem(cacheKey(ctx)));
    if (!pending) return;
    const answers = JSON.parse(pending.latest);
    const eyes = Object.keys(task.eyes);
    if (eyes.length !== Object.keys(answers).length || !eyes.every(eye => {
      const a = answers[eye];
      return a && [null, 'positive', 'negative', 'other'].includes(a.choice) &&
        typeof a.note === 'string' && (a.choice === 'other' || a.note === '') &&
        (a.doctor_note === undefined || typeof a.doctor_note === 'string');
    }) || !Array.isArray(pending.sent) || !Number.isInteger(pending.revision)) {
      cacheDraft(ctx);
      return;
    }
    // Drafts cached before doctor notes were introduced omit this field in all three snapshots.
    pending.latest = packAnswers(answers);
    pending.base = packAnswers(JSON.parse(pending.base));
    pending.sent = pending.sent.map(snapshot => packAnswers(JSON.parse(snapshot)));
    const sameBase = pending.revision === task.revision && pending.status === task.status &&
      pending.base === ctx.confirmed;
    if (pending.latest === ctx.confirmed && !(sameBase && pending.sent.some(a => a !== ctx.confirmed))) {
      cacheDraft(ctx);
      return;
    }
    if (!sameBase && !knownWrite(task, pending.revision, pending.sent)) {
      const choices = {positive: task.disease + '阳性', negative: task.disease + '阴性', other: '其他'};
      const local = eyes.map(eye => {
        const a = answers[eye];
        const result = (choices[a.choice] || '未填写') + (a.note ? '（' + a.note + '）' : '');
        return eyeNames[eye] + ' ' + result + (a.doctor_note ? '，医生备注：' + a.doctor_note : '');
      });
      ctx.recovery = '已载入服务器上的新记录。请核对本页上次未保存的修改：' + local.join('，');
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

function canComplete(ctx) {
  return Object.keys(ctx.task.eyes).every(eye => {
    const answer = ctx.task.answers[eye];
    return answer?.choice === 'positive' || answer?.choice === 'negative' ||
      (answer?.choice === 'other' && answer.note.trim().length > 0);
  });
}

function clearTimer(ctx) {
  clearTimeout(ctx.timer);
  ctx.timer = null;
}

async function putReview(ctx, complete, answers = ctx.task.answers) {
  const result = await request(apiPath(ctx.task.id) + '/review', {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({answers, complete, revision: ctx.task.revision})
  });
  applyServerReview(ctx, result);
}

function applyServerReview(ctx, result) {
  const changed = result.status !== ctx.task.status;
  ctx.task.status = result.status;
  ctx.task.revision = result.revision;
  ctx.error = '';
  const taskSummary = state.tasks.find(task => task.id === ctx.task.id);
  taskSummary.status = result.status;
  if (changed) renderList();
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

function markEdited(ctx, delay) {
  if (ctx !== state.active || state.busy || ctx.conflict) return;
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

async function switchTask(id, filter = state.filter) {
  if (state.busy) return;
  const previous = state.active;
  setBusy(true);
  try {
    if (previous && !(await saveDraft(previous))) return;
    if (typeof id === 'function') id = id();
    if (previous?.task.id !== id) {
      const data = id ? await request(apiPath(id)) : null;
      state.active = data ? makeSession(data) : null;
      if (data) state.tasks.find(task => task.id === data.id).status = data.status;
    }
    state.filter = filter;
    renderScreen();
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
    const matches = state.tasks.filter(task => filter === 'all' || task.status === filter);
    const previous = matches.find(task => task.id === state.active?.task.id);
    return previous?.id || matches[0]?.id || null;
  }, filter);
}

function neighbors() {
  const rows = currentTasks();
  const number = state.active?.task.number;
  const previous = rows.filter(task => task.number < number).at(-1);
  const next = rows.find(task => task.number > number);
  return {previous, next};
}

function navigate(direction) {
  const target = neighbors()[direction];
  if (target) switchTask(target.id);
}

function updateLocation() {
  const url = new URL(location.href);
  if (state.active) url.searchParams.set('patient', state.active.task.patient_id);
  else url.searchParams.delete('patient');
  history.replaceState(null, '', url);
}

async function finishTask() {
  const ctx = state.active;
  if (state.busy || !ctx || ctx.conflict || !canComplete(ctx)) return;
  setBusy(true);
  try {
    if (!(await saveDraft(ctx))) return;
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
    ctx.recovery = '';
    cacheDraft(ctx);
    state.tasks = (await request('/api/tasks')).tasks;
    const index = state.tasks.findIndex(task => task.id === ctx.task.id);
    const remaining = [...state.tasks.slice(index + 1), ...state.tasks.slice(0, index)];
    const next = remaining.find(task => task.status === 'new') || remaining.find(task => task.status === 'draft');
    if (next) {
      state.active = makeSession(await request(apiPath(next.id)));
      next.status = state.active.task.status;
      if (state.filter !== 'all' && next.status !== state.filter) state.filter = 'all';
      updateLocation();
    }
    renderScreen();
    if (!next) announceAllDone();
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

function renderList() {
  const totals = {new: 0, draft: 0, done: 0};
  for (const task of state.tasks) totals[task.status]++;
  byId('count-unannotated').textContent = totals.new;
  byId('count-in-progress').textContent = totals.draft;
  byId('count-completed').textContent = totals.done;
  const rows = document.createDocumentFragment();
  for (const task of currentTasks()) {
    const row = cloneTemplate('task-row-template');
    row.dataset.task = task.id;
    row.dataset.patient = task.patient_id;
    row.querySelector('.row-number').textContent = task.number;
    row.querySelector('.row-patient').textContent = task.patient_id;
    const tag = row.querySelector('.row-status');
    tag.textContent = statusNames[task.status];
    tag.dataset.state = filterValues[task.status];
    row.setAttribute('aria-current', String(task.id === state.active?.task.id));
    row.addEventListener('click', () => switchTask(task.id));
    rows.appendChild(row);
  }
  byId('task-list').replaceChildren(rows);
  byId('list-empty').hidden = !!byId('task-list').childElementCount;
}

function renderControls() {
  const ctx = state.active;
  const {previous, next} = neighbors();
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
  for (const el of byId('eyes').querySelectorAll('input,textarea')) el.disabled = ctx.conflict;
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
  if (slot === 'bottom') return candidate.modality === 'OCTA' ? 'OCTA 结构 B 扫描' : '独立 OCT';
  return candidate.modality === 'CFP' ? '彩照（CFP）' : 'SLO';
}

function buildSlot(ctx, eye, name) {
  const info = ctx.task.eyes[eye][name];
  const el = cloneTemplate('slot-template');
  el.dataset.slot = name;
  const title = name === 'top' ? '彩照 / SLO' : 'OCT 结构扫描';
  el.querySelector('.slot-title').textContent = title;
  const selector = el.querySelector('.candidate-select');
  selector.setAttribute('aria-label', eyeNames[eye] + ' ' + title + '候选影像');
  const source = el.querySelector('.source-name');
  const date = el.querySelector('.capture-date');
  const frame = el.querySelector('.slot-frame');
  const image = el.querySelector('.slot-image');
  const button = el.querySelector('.image-button');
  const empty = el.querySelector('.slot-empty');
  const message = el.querySelector('.slot-message');
  const list = info.candidates;
  for (const [index, candidate] of list.entries()) {
    const label = [String(index + 1) + '/' + list.length, slotCaption(name, candidate),
      candidate.capture_date || '日期不详'];
    selector.add(new Option(label.join(' · '), String(index)));
  }
  selector.hidden = list.length < 2;
  const update = () => {
    const index = ctx.selected[eye][name];
    const candidate = list[index];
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
  element.querySelector('.reference-label').textContent = details.label;
  const noteRow = element.querySelector('.reference-note-row');
  noteRow.hidden = !details.note;
  element.querySelector('.reference-note').textContent = details.note || '';
  const labels = {positive: ctx.task.disease + '阳性', negative: ctx.task.disease + '阴性', other: '其他'};
  if (readOnly) {
    const summary = cloneTemplate('review-summary-template');
    summary.querySelector('.review-conclusion').textContent = labels[answer.choice] || '未填写';
    summary.querySelector('.review-other-note').textContent = answer.note || '—';
    summary.querySelector('.review-doctor-note').textContent = answer.doctor_note || '—';
    element.querySelector('.assessment').replaceWith(summary);
  } else {
    bindAssessment(ctx, eye, element, answer, labels);
  }
  element.querySelector('.image-slots').replaceChildren(buildSlot(ctx, eye, 'top'), buildSlot(ctx, eye, 'bottom'));
  return element;
}

function bindAssessment(ctx, eye, element, answer, labels) {
  const doctorNote = element.querySelector('.doctor-note');
  doctorNote.value = answer.doctor_note || '';
  element.querySelector('.doctor-note-entry').open = Boolean(doctorNote.value);
  doctorNote.setAttribute('aria-label', eyeNames[eye] + '医生备注（选填）');
  doctorNote.addEventListener('input', () => {
    answer.doctor_note = doctorNote.value;
    markEdited(ctx, 300);
  });
  const choices = element.querySelector('.choices');
  const otherRow = element.querySelector('.other-row');
  const field = element.querySelector('.other-note');
  otherRow.hidden = answer.choice !== 'other';
  field.required = answer.choice === 'other';
  field.value = answer.note || '';
  field.setAttribute('aria-label', eyeNames[eye] + '其他说明');
  field.addEventListener('input', () => {
    answer.note = field.value;
    markEdited(ctx, 300);
  });
  for (const input of choices.querySelectorAll('input[type=radio]')) {
    input.name = 'answer-' + eye;
    input.checked = input.value === answer.choice;
    input.closest('label').querySelector('.choice-label').textContent = labels[input.value];
    input.addEventListener('change', () => {
      answer.choice = input.value;
      const other = answer.choice === 'other';
      otherRow.hidden = !other;
      field.required = other;
      if (!other) {
        answer.note = '';
        field.value = '';
      }
      markEdited(ctx, 0);
      if (other) field.focus({preventScroll: true});
    });
  }
}

function displayStatus(value) {
  const status = byId('task-status');
  status.dataset.state = filterValues[value];
  status.textContent = statusNames[value];
}

function displayTask(ctx, readOnly) {
  const task = ctx.task;
  byId('task-number').textContent = task.number;
  byId('patient-id').textContent = task.patient_id;
  byId('target-disease').textContent = task.disease;
  byId('eyes').replaceChildren(...Object.keys(task.eyes).map(eye => buildEye(ctx, eye, readOnly)));
}

function renderScreen() {
  const ctx = state.active;
  byId('export-feedback').textContent = '';
  showError('');
  renderList();
  filterControl().value = filterValues[state.filter];
  byId('task-detail').hidden = !ctx;
  byId('detail-empty').hidden = !!ctx;
  if (!ctx) {
    byId('eyes').replaceChildren();
    byId('detail-empty').textContent = '当前筛选下没有任务';
    renderControls();
    return;
  }
  displayTask(ctx, false);
  renderControls();
  const current = byId('task-list').querySelector('[aria-current=true]');
  if (current) current.scrollIntoView({block: 'nearest', inline: 'nearest'});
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
    await downloadWorkbook('/api/research/export.xlsx?status=done', 'BZK260824_已审核结果.xlsx');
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
    if (!state.active || await saveDraft(state.active)) location.assign('/research');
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
  link.textContent = '返回研究结果';
  try {
    const id = params.get('task');
    if (!id) throw new Error('缺少任务编号');
    const task = await request(apiPath(id));
    displayTask({task, selected: selectedImages(task)}, true);
    displayStatus(task.status);
    const excluded = Object.keys(eyeNames).filter(eye => !task.eyes[eye]);
    if (excluded.length) {
      const note = byId('excluded-eye');
      note.textContent = excluded.map(eye => eyeNames[eye] + ' · 无影像、未参与审核').join('，');
      note.hidden = false;
    }
    byId('task-detail').hidden = false;
    byId('detail-empty').hidden = true;
  } catch (error) {
    byId('detail-empty').textContent = '无法载入此任务，请返回研究结果重新打开。';
  }
}

async function start() {
  setupViewer();
  const params = new URLSearchParams(location.search);
  if (params.get('mode') === 'research') return showResearchTask(params);
  const logout = byId('campus-logout');
  logout?.addEventListener('submit', async event => {
    event.preventDefault();
    if (state.busy) return;
    setBusy(true);
    try {
      if (!state.active || await saveDraft(state.active)) logout.submit();
    } finally {
      setBusy(false);
    }
  });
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
    const data = await request('/api/tasks');
    state.tasks = data.tasks;
    const patient = new URL(location.href).searchParams.get('patient');
    const first = state.tasks.find(task => task.patient_id === patient) || state.tasks[0];
    state.busy = false;
    renderList();
    await switchTask(first?.id || null);
  } catch (error) {
    byId('detail-empty').textContent = '任务列表载入失败';
    setBusy(false);
    showError('无法读取任务列表。请检查连接并刷新页面。');
  }
}

start();
