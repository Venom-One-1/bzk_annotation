'use strict';

const filterNames = ['disease', 'status', 'choice'];
const byId = id => document.getElementById(id);
const filterSelect = name => byId(name + '-filter');
const exportLink = byId('export-results');
let pendingRequest;
let pendingExport;

function readFilters() {
  const params = new URLSearchParams();
  for (const name of filterNames) {
    const value = filterSelect(name).value;
    if (value) params.set(name, value);
  }
  return params;
}

function endpoint(base, params) {
  const query = params.toString();
  return query ? base + '?' + query : base;
}

function readLocation() {
  const params = new URLSearchParams(location.search);
  for (const name of filterNames) {
    const select = filterSelect(name);
    select.querySelector('option[data-from-url]')?.remove();
    const value = params.get(name) || '';
    if (value && !Array.from(select.options).some(option => option.value === value)) {
      const label = name === 'choice' && value === 'excluded' ? '未参与审核（旧筛选）' : value;
      const option = new Option(label, value);
      option.dataset.fromUrl = 'true';
      select.add(option);
    }
    select.value = value;
  }
}

function updateDiseases(diseases, chosen) {
  const select = filterSelect('disease');
  const options = [new Option('全部疾病', '')];
  for (const disease of diseases) options.push(new Option(disease, disease));
  if (chosen && !diseases.includes(chosen)) {
    const unknown = new Option(chosen, chosen);
    unknown.dataset.fromUrl = 'true';
    options.push(unknown);
  }
  select.replaceChildren(...options);
  select.value = chosen;
}

function renderRow(data, filters) {
  const row = byId('result-template').content.firstElementChild.cloneNode(true);
  const element = selector => row.querySelector(selector);
  const put = (selector, value) => { element(selector).textContent = value; };
  row.dataset.patient = data.patient_id;
  row.dataset.eye = data.eye;
  put('.patient-id', data.patient_id);
  element('.patient-id').title = data.final_group + '/' + data.final_patient_id;
  put('.eye-identity', '任务 ' + data.number + ' · ' + (data.eye === 'OD' ? '右眼 OD' : '左眼 OS'));
  put('.disease', data.disease);
  put('.initial-label', data.label || '—');
  const excluded = data.participation === '无影像、未参与审核';
  const conclusion = element('.conclusion');
  conclusion.textContent = data.conclusion || (excluded ? '' : '尚未填写');
  conclusion.classList.toggle('muted', !data.conclusion);
  const participation = element('.participation');
  participation.textContent = data.participation;
  participation.hidden = !excluded;

  put('.other-note-text', data.other_note || '');
  const tags = data.disease_tags ??
    [data.disease_tag_1, data.disease_tag_2, data.disease_tag_3].filter(name => name?.trim());
  put('.disease-tag-text', tags.join('\n'));
  put('.doctor-note-text', data.doctor_note || '');
  element('.doctor-note-text').hidden = tags.length > 0 && !data.doctor_note;

  element('.source-trace').hidden = excluded;
  element('.no-images').hidden = !excluded;
  if (!excluded) {
    put('.top-source', data.top_source || '缺少彩照或 SLO');
    put('.bottom-source', data.bottom_source || '缺少 OCT 及 OCTA 结构 B 扫描');
    element('.top-source').classList.toggle('source-missing', !data.top_path);
    element('.bottom-source').classList.toggle('source-missing', !data.bottom_path);
    put('.top-quality', data.top_quality ?? '未记录');
    put('.bottom-quality', data.bottom_quality ?? '未记录');
    put('.top-path', data.top_path || '无');
    put('.top-date', data.top_date || (data.top_path ? '日期不详' : '—'));
    put('.bottom-path', data.bottom_path || '无');
    put('.bottom-date', data.bottom_date || (data.bottom_path ? '日期不详' : '—'));
    put('.frame-index', data.bottom_frame ?? '—');
  }
  const status = element('.state-label');
  status.textContent = data.status;
  status.dataset.state = {'未标注': 'new', '标注中': 'draft', '已标注': 'done'}[data.status] || '';
  const link = element('.task-review-link');
  const target = new URLSearchParams({task: data.task_id, mode: 'research'});
  for (const [name, value] of filters) target.set(name, value);
  link.href = endpoint('/', target);
  link.setAttribute('aria-label', '回看任务 ' + data.number + '，' + data.patient_id);
  return row;
}

async function loadResults() {
  pendingRequest?.abort();
  pendingExport?.abort();
  pendingExport = null;
  const request = new AbortController();
  pendingRequest = request;
  const filters = readFilters();
  const rows = byId('result-rows');
  const message = byId('load-message');
  byId('result-table-wrap').hidden = true;
  rows.replaceChildren();
  byId('result-count').textContent = '';
  byId('research-error').hidden = true;
  message.textContent = '正在读取逐眼结果…';
  message.hidden = false;
  exportLink.removeAttribute('href');
  exportLink.setAttribute('aria-disabled', 'true');
  exportLink.tabIndex = -1;

  try {
    const response = await annotator.fetch(endpoint('/api/research', filters), {
      signal: request.signal, cache: 'no-store'
    });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const result = await response.json();
    if (request !== pendingRequest) return;
    if (!result.snapshot) throw new Error('Missing result snapshot');
    const fragment = document.createDocumentFragment();
    const tasks = new Set();
    const eyes = new Set();
    for (const data of result.rows) {
      fragment.append(renderRow(data, filters));
      tasks.add(data.task_id);
      eyes.add(JSON.stringify([data.final_group, data.final_patient_id, data.eye]));
    }
    updateDiseases(result.diseases, filters.get('disease') || '');
    rows.replaceChildren(fragment);
    byId('result-count').textContent = '共 ' + eyes.size + ' 眼 · ' + tasks.size + ' 条任务' +
      (result.rows.length > eyes.size ? ' · ' + result.rows.length + ' 条逐眼记录' : '');
    const empty = result.rows.length === 0;
    byId('result-table-wrap').hidden = empty;
    message.hidden = !empty;
    if (empty) message.textContent = '没有符合筛选条件的逐眼结果';
    const exportParams = new URLSearchParams(filters);
    exportParams.set('snapshot', result.snapshot);
    exportLink.href = endpoint('/api/research/export.xlsx', exportParams);
    exportLink.removeAttribute('aria-disabled');
    exportLink.removeAttribute('tabindex');
  } catch (error) {
    if (request !== pendingRequest) return;
    message.hidden = true;
    byId('error-message').textContent = '逐眼结果加载失败，请检查连接或调整筛选后重试。';
    byId('retry-load').textContent = '重试';
    byId('research-error').hidden = false;
  }
}

async function downloadResults(event) {
  event.preventDefault();
  if (!exportLink.hasAttribute('href') || pendingExport) return;
  const request = new AbortController();
  pendingExport = request;
  exportLink.setAttribute('aria-disabled', 'true');
  byId('research-error').hidden = true;
  try {
    await downloadWorkbook(exportLink.href, '北自科前两批_逐眼结果.xlsx', request.signal);
  } catch (error) {
    if (pendingExport !== request) return;
    if (error.status === 409) {
      exportLink.removeAttribute('href');
      exportLink.tabIndex = -1;
    }
    byId('error-message').textContent = error.status === 409
      ? '当前结果已更新。请刷新结果并核对后再导出。' : error.message;
    byId('retry-load').textContent = '刷新结果';
    byId('research-error').hidden = false;
  } finally {
    if (pendingExport === request) {
      pendingExport = null;
      if (exportLink.hasAttribute('href')) exportLink.removeAttribute('aria-disabled');
    }
  }
}

exportLink.addEventListener('click', downloadResults);
byId('research-filters').addEventListener('submit', event => event.preventDefault());
byId('research-filters').addEventListener('change', () => {
  history.pushState(history.state, '', endpoint('/research', readFilters()));
  loadResults();
});
byId('retry-load').addEventListener('click', loadResults);
window.addEventListener('popstate', () => {
  readLocation();
  loadResults();
});
window.addEventListener('pageshow', event => {
  if (event.persisted) {
    readLocation();
    loadResults();
  }
});
annotator.start().then(() => {
  readLocation();
  loadResults();
});
