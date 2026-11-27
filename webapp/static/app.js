import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';

const $ = (id) => document.getElementById(id);
const toastEl = $('toast');
let toastTimer;
let currentRow = null;
let syncEnabled = true;
let syncing = false;

function toast(message, ms = 3600) {
  toastEl.textContent = message;
  toastEl.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove('show'), ms);
}

async function api(url, options = {}) {
  const response = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
}

function formatNumber(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return Number(value).toLocaleString('ru-RU', { maximumFractionDigits: digits });
}

function makeViewer(mountId, color) {
  const mount = $(mountId);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0a1420);
  const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 100000);
  camera.up.set(0, 0, 1);
  camera.position.set(220, -250, 190);
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.25;
  mount.prepend(renderer.domElement);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.075;
  controls.screenSpacePanning = true;
  controls.target.set(0, 0, 0);
  controls.update();

  scene.add(new THREE.HemisphereLight(0xcde6ff, 0x17202c, 2.1));
  const keyLight = new THREE.DirectionalLight(0xffffff, 2.4);
  keyLight.position.set(240, -180, 300);
  scene.add(keyLight);
  const rimLight = new THREE.DirectionalLight(0x69b9e9, 1.2);
  rimLight.position.set(-220, 160, 120);
  scene.add(rimLight);

  const axes = new THREE.AxesHelper(100);
  axes.renderOrder = 3;
  scene.add(axes);
  const grid = new THREE.GridHelper(240, 24, 0x3c566e, 0x25394d);
  grid.rotation.x = Math.PI / 2;
  grid.position.z = -0.01;
  grid.material.transparent = true;
  grid.material.opacity = 0.35;
  scene.add(grid);

  let model = null;
  let axisHelper = axes;
  let gridHelper = grid;
  let baseSize = 100;

  function resize() {
    const width = Math.max(1, mount.clientWidth);
    const height = Math.max(1, mount.clientHeight);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height, false);
  }
  const observer = new ResizeObserver(resize);
  observer.observe(mount);
  resize();

  function clearModel() {
    if (model) {
      scene.remove(model);
      model.geometry.dispose();
      model.material.dispose();
      model = null;
    }
  }

  function fitTo(mesh) {
    const box = new THREE.Box3().setFromObject(mesh);
    const center = box.getCenter(new THREE.Vector3());
    mesh.position.sub(center);
    const centeredBox = new THREE.Box3().setFromObject(mesh);
    const size = centeredBox.getSize(new THREE.Vector3());
    baseSize = Math.max(size.x, size.y, size.z, 1);
    controls.target.set(0, 0, 0);
    camera.position.set(baseSize * 1.8, -baseSize * 2.15, baseSize * 1.65);
    camera.near = Math.max(0.01, baseSize / 1000);
    camera.far = baseSize * 100;
    camera.updateProjectionMatrix();
    controls.update();
    axes.scale.setScalar(baseSize / 100);
    grid.scale.setScalar(baseSize / 240);
    grid.position.z = -baseSize * 0.52;
  }

  async function load(url) {
    clearModel();
    const old = mount.querySelector('.viewer-placeholder');
    if (old) old.remove();
    const loader = new STLLoader();
    const geometry = await new Promise((resolve, reject) => loader.load(url, resolve, undefined, reject));
    geometry.computeVertexNormals();
    const material = new THREE.MeshStandardMaterial({
      color,
      metalness: 0.28,
      roughness: 0.34,
      side: THREE.DoubleSide,
    });
    model = new THREE.Mesh(geometry, material);
    scene.add(model);
    fitTo(model);
  }

  function reset() {
    if (!model) return;
    fitTo(model);
  }

  function animate() {
    requestAnimationFrame(animate);
    controls.update();
    renderer.render(scene, camera);
  }
  animate();

  return { camera, controls, load, reset, get hasModel() { return Boolean(model); } };
}

const beforeViewer = makeViewer('beforeViewer', 0x64b8e7);
const afterViewer = makeViewer('afterViewer', 0x52d5a0);

beforeViewer.controls.addEventListener('change', () => syncCamera(beforeViewer, afterViewer));
afterViewer.controls.addEventListener('change', () => syncCamera(afterViewer, beforeViewer));
function syncCamera(source, target) {
  if (!syncEnabled || syncing || !source.hasModel || !target.hasModel) return;
  syncing = true;
  target.camera.position.copy(source.camera.position);
  target.camera.quaternion.copy(source.camera.quaternion);
  target.controls.target.copy(source.controls.target);
  target.camera.updateProjectionMatrix();
  target.controls.update();
  syncing = false;
}

function setModelStats(elementId, metrics, status) {
  const el = $(elementId);
  const b = metrics?.bounds_mm || {};
  el.innerHTML = `
    <div><small>ОБЪЁМ</small><strong>${metrics ? `${formatNumber(metrics.volume_mm3, 1)} мм³` : '—'}</strong></div>
    <div><small>ГАБАРИТЫ</small><strong>${metrics ? `${formatNumber(b.x, 1)} × ${formatNumber(b.y, 1)} × ${formatNumber(b.z, 1)}` : '—'}</strong></div>
    <div><small>СТАТУС</small><strong class="${metrics?.valid ? '' : 'muted-value'}">${status}</strong></div>`;
}

async function loadRow(index) {
  $('loadRowBtn').disabled = true;
  $('loadRowBtn').textContent = '…';
  try {
    const row = await api(`/api/row/${encodeURIComponent(index)}`);
    currentRow = row;
    $('rowIndex').value = row.row_index;
    $('codeEditor').value = row.execution_code || row.code;
    $('codeState').textContent = 'КОД ЗАГРУЖЕН';
    const meta = $('rowMeta');
    meta.classList.remove('hidden');
    meta.innerHTML = `<strong>${escapeHtml(row.source_id || `row_${row.row_index}`)}</strong><span>${escapeHtml(row.path || '')}</span><span>${escapeHtml([row.source, row.collection, ...(row.feature_tags || [])].filter(Boolean).join(' · '))}</span>${row.adapter_message ? `<span class="adapter-note">${escapeHtml(row.adapter_message)}</span>` : ''}`;
    $('searchResults').classList.add('hidden');
    toast(`Строка ${row.row_index} загружена. Нажми «Построить исходную 3D-модель», чтобы выполнить CadQuery-код.`);
  } catch (error) {
    toast(error.message, 6000);
  } finally {
    $('loadRowBtn').disabled = false;
    $('loadRowBtn').textContent = '↓';
  }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
}

async function previewCode(showToast = true) {
  const code = $('codeEditor').value.trim();
  if (!code) return toast('Сначала загрузи строку датасета или вставь CadQuery-код.');
  if (!$('confirmExecution').checked) return toast('Подтверди доверие к Python-коду перед построением модели.');
  $('previewBtn').disabled = true;
  $('previewBtn').textContent = 'Строю 3D-модель…';
  try {
    const result = await api('/api/preview', { method: 'POST', body: JSON.stringify({ code, confirm_execution: true }) });
    await beforeViewer.load(result.mesh_url);
    setModelStats('beforeStats', result.metrics, result.metrics.valid ? 'Геометрия OK' : 'Ошибка');
    if (showToast) toast('Исходная 3D-модель построена.');
  } catch (error) {
    toast(error.message, 7000);
  } finally {
    $('previewBtn').disabled = false;
    $('previewBtn').innerHTML = 'Построить исходную 3D-модель <span>↗</span>';
  }
}

async function searchRows() {
  const q = $('searchInput').value.trim();
  if (q.length < 2) return toast('Для поиска введи минимум 2 символа.');
  $('searchBtn').disabled = true;
  $('searchBtn').textContent = '…';
  try {
    const data = await api(`/api/search?q=${encodeURIComponent(q)}&length=12`);
    const container = $('searchResults');
    container.classList.remove('hidden');
    if (!data.results.length) {
      container.innerHTML = '<div class="search-result">Ничего не найдено.</div>';
    } else {
      container.innerHTML = data.results.map(item => `
        <button class="search-result" data-row="${Number(item.row_index)}">
          ${escapeHtml(item.source_id || `row ${item.row_index}`)}
          <small>#${item.row_index} · ${escapeHtml(item.path || '')}</small>
        </button>`).join('');
      container.querySelectorAll('[data-row]').forEach(btn => btn.addEventListener('click', () => loadRow(Number(btn.dataset.row))));
    }
    toast(`Найдено записей: ${formatNumber(data.total ?? data.results.length, 0)}`);
  } catch (error) {
    toast(error.message, 6000);
  } finally {
    $('searchBtn').disabled = false;
    $('searchBtn').textContent = 'Найти';
  }
}

function setBusy(busy) {
  $('optimizeBtn').disabled = busy;
  $('optimizeBtn').querySelector('span:nth-child(2)').textContent = busy ? 'Идёт оптимизация…' : 'Запустить оптимизацию';
  if (busy) {
    $('resultStatus').textContent = 'ВЫПОЛНЯЕТСЯ';
    $('resultStatus').classList.remove('ok');
  } else if (!$('resultStatus').classList.contains('ok') && $('resultStatus').textContent !== 'ОШИБКА') {
    $('resultStatus').textContent = 'НЕТ РАСЧЁТА';
  }
}

const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));

async function waitForOptimization(jobId) {
  const started = Date.now();
  while (Date.now() - started < 12 * 60 * 1000) {
    const state = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    $('resultMessage').textContent = state.progress || 'Задача выполняется…';
    if (state.status === 'success') return state.result;
    if (state.status === 'failed') throw new Error(state.error || 'Оптимизация завершилась с ошибкой.');
    await sleep(1200);
  }
  throw new Error('Истекло время ожидания результата. Проверь очередь задач и сервер PowerShell.');
}

async function optimize() {
  const code = $('codeEditor').value.trim();
  if (!code) return toast('Сначала загрузи или вставь код модели.');
  if (!$('confirmExecution').checked) return toast('Подтверди доверие к Python-коду перед оптимизацией.');
  const payload = {
    code,
    row_index: currentRow?.row_index ?? null,
    confirm_execution: true,
    bending_axis: $('axisSelect').value,
    min_wall: Number($('minWall').value),
    b_min: Number($('minSize').value),
    steps: Number($('steps').value),
    restarts: Number($('restarts').value),
    patience: Number($('patience').value),
    preserve_area: $('preserveArea').checked,
    optimizer: $('optimizer').value,
  };
  if (!Number.isFinite(payload.min_wall) || payload.min_wall <= 0 || !Number.isFinite(payload.b_min) || payload.b_min <= 0 || !Number.isInteger(payload.restarts) || payload.restarts < 0 || !Number.isInteger(payload.patience) || payload.patience < 1) {
    return toast('Проверь минимальную стенку, размер отверстия, перезапуски и терпение.');
  }
  setBusy(true);
  $('resultMessage').textContent = 'CadQuery строит B-Rep, затем агент оптимизирует профиль и проверяет ограничения. Не закрывай вкладку.';
  $('downloadLinks').innerHTML = '';
  try {
    const queued = await api('/api/optimize/start', { method: 'POST', body: JSON.stringify(payload) });
    $('resultMessage').textContent = `Задача ${queued.job_id} поставлена в очередь. CAD-операции выполняются последовательно.`;
    const data = await waitForOptimization(queued.job_id);
    await Promise.all([beforeViewer.load(data.before_mesh_url), afterViewer.load(data.after_mesh_url)]);
    setModelStats('beforeStats', data.before_metrics, 'Исходная');
    setModelStats('afterStats', data.after_metrics, data.verification?.passed ? 'Проверена' : 'Есть замечания');
    const s = data.summary || {};
    $('improvementValue').textContent = `${Number(s.improvement_percent || 0) >= 0 ? '+' : ''}${formatNumber(s.improvement_percent, 3)}%`;
    $('inertiaBefore').textContent = formatNumber(s.initial_inertia_mm4, 0);
    $('inertiaAfter').textContent = formatNumber(s.optimized_inertia_mm4, 0);
    $('volumeChange').textContent = `${Number(s.volume_change_percent || 0) >= 0 ? '+' : ''}${formatNumber(s.volume_change_percent, 3)}%`;
    $('resultStatus').textContent = data.verification?.passed ? 'ПРОВЕРКА ПРОЙДЕНА' : 'ТРЕБУЕТ ВНИМАНИЯ';
    $('resultStatus').classList.toggle('ok', Boolean(data.verification?.passed));
    const violations = data.verification?.errors?.length || 0;
    $('resultMessage').textContent = `Оптимизировано отверстий: ${s.holes_optimized ?? '—'} · Минимальная стенка: ${formatNumber(s.minimum_wall_mm, 2)} мм · Ошибок проверки: ${violations}.${data.adapter_message ? ` Адаптер: ${data.adapter_message}` : ''}`;
    const links = data.files || {};
    const items = [
      ['STEP', links.optimized_step],
      ['CadQuery PY', links.optimized_model],
      ['JSON-отчёт', links.report],
    ].filter(item => item[1]);
    $('downloadLinks').innerHTML = items.map(([label, href]) => `<a href="${href}" download>${label} ↓</a>`).join('');
    $('resultStatus').classList.add('ok');
    toast(`Готово: улучшение ${formatNumber(s.improvement_percent, 3)}%`);
  } catch (error) {
    $('resultStatus').textContent = 'ОШИБКА';
    $('resultMessage').textContent = error.message;
    toast(error.message, 8000);
  } finally {
    setBusy(false);
    $('resultStatus').textContent = $('resultStatus').classList.contains('ok') ? 'ПРОВЕРКА ПРОЙДЕНА' : ($('resultStatus').textContent === 'ОШИБКА' ? 'ОШИБКА' : 'НЕТ РАСЧЁТА');
  }
}

function statusLabel(status) {
  return ({
    analyzed: 'ПРОАНАЛИЗИРОВАНО', success: 'УСПЕХ', warning: 'ПРЕДУПРЕЖДЕНИЕ',
    unsupported: 'НЕ ПОДДЕРЖИВАЕТСЯ', blocked: 'ЗАБЛОКИРОВАНО', failed: 'ОШИБКА',
  })[status] || String(status || '—').toUpperCase();
}

async function refreshCompatibility() {
  const code = $('codeEditor').value.trim();
  const box = $('compatibilityBox');
  if (!code) {
    box.innerHTML = '<span class="compat-muted">Вставь или загрузи код, чтобы проверить совместимость.</span>';
    return;
  }
  box.innerHTML = '<span class="compat-muted">Проверяю структуру CadQuery без запуска кода…</span>';
  try {
    const data = await api('/api/analyze', {
      method: 'POST',
      body: JSON.stringify({ code, row_index: currentRow?.row_index ?? null }),
    });
    const analysis = data.analysis || {};
    const compatible = Boolean(analysis.likely_agent_compatible || data.agent_compatible_after_known_adapter);
    const status = !data.preflight_passed ? 'ЗАБЛОКИРОВАН ФИЛЬТРОМ' : (compatible ? 'ПОХОЖ НА ПОДДЕРЖИВАЕМЫЙ' : 'НУЖНА АДАПТАЦИЯ');
    const profiles = (analysis.profile_types || []).map(escapeHtml).join(', ') || 'профили в cut() не найдены';
    const planes = (analysis.workplanes || []).map(escapeHtml).join(', ') || 'не определены';
    const featureTypes = (analysis.all_profile_feature_types || []).map(escapeHtml).join(', ') || '—';
    const aliasCount = Number(analysis.profiles_via_variables || 0);
    const adaptable = Boolean(analysis.potentially_adaptable);
    box.innerHTML = `
      <div class="compat-head ${compatible && data.preflight_passed ? 'compat-good' : 'compat-warn'}"><strong>${status}</strong><span>${analysis.profile_count ?? 0} профилей-кандидатов · ${analysis.cut_operations ?? 0} cut</span></div>
      <div class="compat-line"><small>КАНДИДАТЫ</small><span>${profiles}</span></div>
      <div class="compat-line"><small>ВСЕ ПРОФИЛИ</small><span>${featureTypes} · ${analysis.all_profile_feature_count ?? 0} операций</span></div>
      <div class="compat-line"><small>ПЛОСКОСТИ</small><span>${planes} · через переменные: ${aliasCount}</span></div>
      <div class="compat-line"><small>АДАПТАЦИЯ</small><span>${adaptable ? 'структура может быть нормализована' : 'не подтверждена'}</span></div>
      <p>${escapeHtml(data.safety_error || analysis.recommendation || 'Анализ завершён.')}</p>
      ${data.adapter_message ? `<p class="adapter-note">${escapeHtml(data.adapter_message)}</p>` : ''}
      <small class="compat-foot">AST-анализ не запускает код и не доказывает корректность B-Rep. ${escapeHtml(data.security_note || '')}</small>`;
  } catch (error) {
    box.innerHTML = `<span class="compat-warn-text">Ошибка анализа: ${escapeHtml(error.message)}</span>`;
  }
}

async function runBenchmark() {
  const start = Number($('benchmarkStart').value);
  const count = Number($('benchmarkCount').value);
  const mode = $('benchmarkMode').value;
  if (!Number.isInteger(start) || start < 0 || !Number.isInteger(count) || count < 1 || count > 20) {
    return toast('Укажи начальную строку и количество от 1 до 20.');
  }
  if (mode === 'optimize' && count > 3) {
    return toast('Для реальной оптимизации можно выбрать максимум 3 строки за один запуск.');
  }
  if (mode === 'optimize' && !$('confirmExecution').checked) {
    return toast('Подтверди доверие к Python-коду перед пакетной оптимизацией.');
  }
  const btn = $('benchmarkBtn');
  btn.disabled = true;
  btn.textContent = mode === 'inspect' ? 'Анализирую записи…' : 'Оптимизирую модели…';
  $('benchmarkSummary').textContent = 'Пакет выполняется последовательно. Не закрывай вкладку и окно PowerShell.';
  $('benchmarkResults').innerHTML = '';
  try {
    const data = await api('/api/benchmark', {
      method: 'POST',
      body: JSON.stringify({
        start_row: start,
        count,
        mode,
        confirm_execution: mode === 'optimize' && $('confirmExecution').checked,
        bending_axis: $('axisSelect').value,
        min_wall: Number($('minWall').value),
        b_min: Number($('minSize').value),
        steps: Math.min(50, Number($('steps').value)),
        preserve_area: $('preserveArea').checked,
        optimizer: $('optimizer').value,
      }),
    });
    const counts = Object.entries(data.counts || {}).map(([key, value]) => `${statusLabel(key)}: ${value}`).join(' · ');
    $('benchmarkSummary').textContent = `Готово. Строки ${data.start_row}–${data.start_row + data.count - 1}. ${counts}`;
    $('benchmarkResults').innerHTML = `
      <div class="benchmark-table-wrap"><table class="benchmark-table">
        <thead><tr><th>ROW</th><th>ПРОФИЛИ</th><th>СТАТУС</th><th>УЛУЧШЕНИЕ</th></tr></thead>
        <tbody>${(data.items || []).map(item => `
          <tr>
            <td><button class="row-jump" data-load-row="${Number(item.row_index)}">#${Number(item.row_index)}</button></td>
            <td>${escapeHtml((item.profile_types || []).join(', ') || '—')}<small>${Number(item.profile_count || 0)} шт.</small></td>
            <td><span class="bench-status bench-${escapeHtml(item.status)}">${statusLabel(item.status)}</span><small>${escapeHtml(item.recommendation || item.error || item.adapter_message || '')}</small></td>
            <td>${item.improvement_percent === undefined ? '—' : `${Number(item.improvement_percent) >= 0 ? '+' : ''}${formatNumber(item.improvement_percent, 3)}%`}</td>
          </tr>`).join('')}</tbody>
      </table></div>`;
    $('benchmarkResults').querySelectorAll('[data-load-row]').forEach(button => {
      button.addEventListener('click', () => loadRow(Number(button.dataset.loadRow)));
    });
    toast(mode === 'inspect' ? 'Пакетный AST-анализ завершён.' : 'Пакетная оптимизация завершена.');
  } catch (error) {
    $('benchmarkSummary').textContent = error.message;
    toast(error.message, 8000);
  } finally {
    btn.disabled = false;
    btn.innerHTML = 'Запустить пакетный тест <span>↗</span>';
  }
}

$('loadRowBtn').addEventListener('click', () => loadRow(Number($('rowIndex').value)));
$('rowIndex').addEventListener('keydown', (event) => { if (event.key === 'Enter') loadRow(Number($('rowIndex').value)); });
$('searchBtn').addEventListener('click', searchRows);
$('searchInput').addEventListener('keydown', (event) => { if (event.key === 'Enter') searchRows(); });
$('previewBtn').addEventListener('click', () => previewCode(true));
$('codeEditor').addEventListener('input', () => { $('codeState').textContent = 'ИЗМЕНЁН'; });
$('codeEditor').addEventListener('blur', refreshCompatibility);
$('benchmarkBtn').addEventListener('click', runBenchmark);
$('optimizeBtn').addEventListener('click', optimize);
$('syncBtn').addEventListener('click', () => {
  syncEnabled = !syncEnabled;
  $('syncBtn').classList.toggle('active', syncEnabled);
  $('syncBtn').innerHTML = syncEnabled ? '<span>⟲</span> Синхронный вид' : '<span>⟲</span> Раздельный вид';
});
$('resetViewBtn').addEventListener('click', () => { beforeViewer.reset(); afterViewer.reset(); });

(async function init() {
  try {
    const health = await api('/api/health');
    const connection = document.querySelector('.connection');
    if (health.agent_found) {
      connection.classList.add('online');
      $('connectionText').textContent = `CAD Lab ${health.app_version} · Agent подключён`;
    } else {
      $('connectionText').textContent = 'Не найден cadquery_agent.py';
      toast('Сайт должен находиться в папке D:\\cadquery_agent\\webapp рядом с cadquery_agent.py.', 7000);
    }
  } catch (error) {
    $('connectionText').textContent = 'Нет соединения с сервером';
  }
  loadRow(32);
})();
