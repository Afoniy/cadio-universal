import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
import {STLLoader} from 'three/addons/loaders/STLLoader.js';

const $ = id => document.getElementById(id);
const statusEl = $('status');
let lastAnalysis = null;
let viewers = [];
for (const id of ['code','prompt','bendingAxis','sectionAxis']) {
  const node = $(id);
  node.addEventListener('input', () => { lastAnalysis = null; });
  node.addEventListener('change', () => { lastAnalysis = null; });
}

function status(message, kind='') { statusEl.textContent = message; statusEl.className = `status ${kind}`; }
function esc(value) { return String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch])); }
async function api(url, options={}) {
  const response = await fetch(url, {headers:{'Content-Type':'application/json'}, ...options});
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data));
  return data;
}
function requestBody() {
  const section = $('sectionAxis').value;
  return {
    code: $('code').value,
    prompt: $('prompt').value,
    bending_axis: $('bendingAxis').value,
    section_axis: section === 'auto' ? null : section,
  };
}
async function loadRow(index) {
  status(`Запрашиваю строку ${index} из Hugging Face…`);
  const data = await api(`/api/row/${index}`);
  $('code').value = data.code;
  $('rowIndex').value = data.row_index ?? index;
  lastAnalysis = null;
  status(`Загружена строка ${index}: ${data.source_id || 'CADEvolve'}. Используется исходный код без специального адаптера.`, 'success');
}
function renderAnalysis(data) {
  lastAnalysis = data;
  const host = $('analysisSummary');
  const a = data.analysis || {}, task = data.task || {};
  if (Number.isFinite(Number(task.min_wall_mm))) $('minWall').value = Number(task.min_wall_mm);
  host.className = '';
  const features = (a.cut_features || []).map(f => `
    <div class="feature-row">
      <strong>#${Number(f.index)+1} · ${esc(f.operation)} · ${esc(f.plane)} → ось сечения ${esc(f.section_axis)}</strong>
      <small>Типы: ${esc((f.profile_types||[]).join(', ') || 'не определены')} · Параметризация: ${esc(f.parameter_kind)}<br>Переменные: ${esc((f.variable_chain||[]).join(' → ') || 'встроенная цепочка')}</small>
    </div>`).join('');
  const reasons = [...(data.limitations || []), ...(task.warnings || [])];
  host.innerHTML = `
    <div class="support-badge ${data.optimization_supported?'supported':'unsupported'}">${data.optimization_supported?'Совместимость подтверждена статически':'Нужна корректировка задания или модели'}</div>
    <div class="kv-grid">
      <div><small>Цель</small><strong>${esc(task.objective || '—')}</strong></div>
      <div><small>Ось сечения</small><strong>${esc(task.section_axis || (a.planes||[]).join(', ') || 'не определена')}</strong></div>
      <div><small>Независимые профили</small><strong>${Number(a.independent_profile_parameter_count || 0)}</strong></div>
      <div><small>Операции cut</small><strong>${Number(a.cut_feature_count || 0)}</strong></div>
      <div><small>Минимальный зазор</small><strong>${Number(task.min_wall_mm ?? 2)} мм</strong></div>
      <div><small>Плоскости</small><strong>${esc((a.planes||[]).join(', ') || '—')}</strong></div>
    </div>
    <div class="analysis-card"><h3>Обнаруженные операции</h3><div class="feature-list">${features || '<div class="empty">Распознаваемых cut-профилей не найдено.</div>'}</div></div>
    <div class="analysis-card"><h3>Поддерживаемые возможности</h3><ul class="note-list">${(a.capabilities||[]).map(x=>`<li>${esc(x)}</li>`).join('') || '<li>Нет данных.</li>'}</ul></div>
    ${reasons.length ? `<div class="warning-box"><b>Ограничения / замечания</b><ul>${reasons.map(x=>`<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
    <div class="small-section security">${esc(data.execution_warning || '')}</div>`;
}

$('loadRow').addEventListener('click', async()=>{
  try { await loadRow(Number($('rowIndex').value)); }
  catch(e) { status(e.message,'error'); }
});
$('searchRows').addEventListener('click', async()=>{
  const q=$('searchQuery').value.trim();
  if(q.length<2){status('Введи не менее двух символов для поиска.','error');return;}
  $('searchRows').disabled=true;
  try {
    status(`Ищу CADEvolve по запросу «${q}»…`);
    const data=await api(`/api/search?q=${encodeURIComponent(q)}&offset=0&length=15`);
    const host=$('searchResults');
    if(!data.results.length){host.className='search-results empty compact';host.textContent='Совпадений не найдено.';}
    else {
      host.className='search-results';
      host.innerHTML=data.results.map(r=>`<button type="button" class="search-result" data-row="${Number(r.row_index)}"><span><strong>Строка ${Number(r.row_index)} · ${esc(r.source_id||'')}</strong><small>${esc(r.path||'')}<br>${esc((r.tags||[]).join(', '))}</small></span><em>Загрузить →</em></button>`).join('');
      host.querySelectorAll('[data-row]').forEach(b=>b.addEventListener('click',async()=>{try{await loadRow(Number(b.dataset.row));}catch(e){status(e.message,'error');}}));
    }
    status(`Найдено записей: ${data.total ?? data.results.length}. Показано ${data.results.length}.`,'success');
  } catch(e) { status(e.message,'error'); }
  finally { $('searchRows').disabled=false; }
});
$('analyze').addEventListener('click', async()=>{
  $('analyze').disabled=true;
  try {
    status('Анализирую AST, цепочки переменных, плоскости и профили…');
    const data=await api('/api/cadio/universal/analyze',{method:'POST',body:JSON.stringify(requestBody())});
    renderAnalysis(data);
    status(data.optimization_supported?'Анализ завершён. Можно запускать геометрическую оптимизацию.':'Анализ завершён, но текущие условия нельзя безопасно оптимизировать. Смотри причины справа.',data.optimization_supported?'success':'error');
  } catch(e) { status(e.message,'error'); }
  finally { $('analyze').disabled=false; }
});
$('audit').addEventListener('click', async()=>{
  $('audit').disabled=true;
  try {
    status('Получаю строки CADEvolve и выполняю только статический анализ…');
    const body={start_row:Number($('auditStart').value),count:Number($('auditCount').value),prompt:$('prompt').value,bending_axis:$('bendingAxis').value,section_axis:$('sectionAxis').value==='auto'?null:$('sectionAxis').value};
    const data=await api('/api/cadio/universal/dataset-audit',{method:'POST',body:JSON.stringify(body)});
    $('auditSummary').className='empty compact';
    $('auditSummary').textContent=`Проверено ${data.summary.rows_received} строк. Статических кандидатов: ${data.summary.static_candidates}. Только диагностика: ${data.summary.diagnostic_only}. Исполнение кода: нет.`;
    $('auditTable').innerHTML=`<table class="audit-table"><thead><tr><th>Строка</th><th>Профили</th><th>Операции</th><th>Статус</th><th>Причина</th></tr></thead><tbody>${data.items.map(x=>`<tr><td><a href="${x.dataset_url||'#'}" target="_blank" rel="noreferrer">${x.row_index}</a></td><td>${esc((x.profile_types||[]).join(', ')||'—')}</td><td>${esc((x.cut_operations||[]).map(f=>f.operation+' '+f.plane).join('; ')||'—')}</td><td class="${x.optimization_supported_static?'supported':'unsupported'}">${x.optimization_supported_static?'AST поддерживается':'Только анализ'}</td><td>${esc(x.reason||'Требуется B-Rep проверка')}</td></tr>`).join('')}</tbody></table>`;
    status('Аудит завершён. Ни одна модель из набора не исполнялась.','success');
  } catch(e) { status(e.message,'error'); }
  finally { $('audit').disabled=false; }
});
$('optimize').addEventListener('click', async()=>{
  if(!$('consent').checked){status('Подтверди доверие к исходному Python-коду перед его выполнением.','error');return;}
  $('optimize').disabled=true;
  try {
    if(!lastAnalysis){
      status('Сначала выполняю анализ совместимости…');
      const a=await api('/api/cadio/universal/analyze',{method:'POST',body:JSON.stringify(requestBody())});
      renderAnalysis(a);
      if(!a.optimization_supported) throw new Error(JSON.stringify(a.limitations));
    } else if(!lastAnalysis.optimization_supported) {
      throw new Error('Последний анализ показал несовместимость. Исправь промпт/модель и запусти анализ заново.');
    }
    const body={...requestBody(),confirm_execution:true,min_wall:Number($('minWall').value),steps:Number($('steps').value),max_axis_scale:Number($('maxScale').value),objective_stations:Number($('stations').value),optimize_sizes:$('optimizeSizes').checked,max_size_scale:Number($('maxSizeScale').value),max_volume_change_percent:Number($('maxVolumeChange').value),clearance_stations:Number($('clearanceStations').value),seed:42,restarts:Number($('restarts').value),optimize_positions:$('optimizePositions').checked,require_single_solid:!$('allowMultipleSolids').checked,diagnose_3d_thickness:$('diagnose3dThickness').checked,thickness_max_samples:2048};
    status('Оптимизация запущена. Каждый кандидат заново строится через CadQuery/OpenCascade; проверяются B-Rep, габариты, допустимый объём и выборочные зазоры…');
    const queued=await api('/api/cadio/universal/optimize',{method:'POST',body:JSON.stringify(body)});
    let job=null;
    const pollStarted=Date.now();
    while(true){
      if(Date.now()-pollStarted>30*60*1000) throw new Error('Превышено время ожидания CAD-задачи. Проверь статус сервера и папку runs.');
      await new Promise(resolve=>setTimeout(resolve,700));
      job=await api(queued.poll_url);
      if(job.status==='success') break;
      if(job.status==='failed') {
        if(job.validation) renderValidation(job.validation);
        throw new Error(job.error || 'CAD-задача завершилась ошибкой.');
      }
      const elapsedSeconds = Math.floor((Date.now() - pollStarted) / 1000);
      const elapsedLabel = elapsedSeconds >= 60
        ? `${Math.floor(elapsedSeconds / 60)} мин ${elapsedSeconds % 60} с`
        : `${elapsedSeconds} с`;
      status(`${job.progress || 'Обработка…'} · прошло ${elapsedLabel}`);
    }
    const data=job.result;
    if(!data) throw new Error('Задача завершилась без отчёта.');
    renderValidation(data.validation || data.report?.validation || null);
    renderResult(data);
    const r=data.report;
    status(`Готово. Изменение среднего момента инерции ${r.relative_improvement_percent.toFixed(4)}%. B-Rep валиден; изменение объёма ${r.volume_change_percent.toFixed(5)}%.`,'success');
  } catch(e) { status(e.message,'error'); }
  finally { $('optimize').disabled=false; }
});

function makeViewer(hostId) {
  const host=$(hostId); host.innerHTML='';
  const scene=new THREE.Scene(); scene.background=new THREE.Color(0x0b141d);
  const camera=new THREE.PerspectiveCamera(38,1,0.1,100000);
  const renderer=new THREE.WebGLRenderer({antialias:true,alpha:false}); renderer.setPixelRatio(Math.min(devicePixelRatio,2)); renderer.outputColorSpace=THREE.SRGBColorSpace; host.appendChild(renderer.domElement);
  scene.add(new THREE.HemisphereLight(0xdcecff,0x19232e,2.0));
  const key=new THREE.DirectionalLight(0xffffff,2.2); key.position.set(120,180,160); scene.add(key);
  const grid=new THREE.GridHelper(240,24,0x355064,0x1c2b38); grid.position.y=-50; scene.add(grid);
  scene.add(new THREE.AxesHelper(80));
  const controls=new OrbitControls(camera,renderer.domElement); controls.enableDamping=true;
  const viewer={host,scene,camera,renderer,controls,mesh:null,load(url){
    new STLLoader().load(url,geo=>{
      geo.computeVertexNormals();
      const mat=new THREE.MeshStandardMaterial({color:hostId==='beforeViewer'?0x79aeda:0x4bd6a0,metalness:.18,roughness:.36,side:THREE.DoubleSide});
      if(this.mesh){scene.remove(this.mesh);this.mesh.geometry.dispose();this.mesh.material.dispose();}
      this.mesh=new THREE.Mesh(geo,mat); scene.add(this.mesh);
      geo.computeBoundingBox(); const size=new THREE.Vector3();geo.boundingBox.getSize(size);const center=new THREE.Vector3();geo.boundingBox.getCenter(center);this.mesh.position.sub(center);
      const max=Math.max(size.x,size.y,size.z,1);camera.position.set(max*1.55,max*1.35,max*1.65);camera.near=max/1000;camera.far=max*30;camera.updateProjectionMatrix();controls.target.set(0,0,0);controls.update();
      grid.scale.setScalar(Math.max(max/240,0.1));
    },undefined,err=>status(`Не удалось загрузить STL: ${err.message||err}`,'error'));
  }};
  function resize(){const w=Math.max(host.clientWidth,1),h=Math.max(host.clientHeight,1);renderer.setSize(w,h,false);camera.aspect=w/h;camera.updateProjectionMatrix();}
  const observer=new ResizeObserver(resize);observer.observe(host);resize();
  function animate(){requestAnimationFrame(animate);controls.update();renderer.render(scene,camera);}animate();
  viewers.push(viewer);return viewer;
}
function validationLabel(status){
  if(status==='passed') return 'ПРОЙДЕНО';
  if(status==='failed') return 'НАРУШЕНИЕ';
  return 'НЕ ДОКАЗАНО / НЕДОСТАТОЧНО ДАННЫХ';
}
function renderValidation(validation){
  const summary=$('validationSummary'), host=$('validationChecks'), thickness=$('thicknessDiagnostic');
  if(!validation){summary.textContent='Сервер не вернул validation report.';host.innerHTML='';return;}
  summary.className='validation-summary';
  summary.textContent=`Статус отчёта: ${validationLabel(validation.status)} · Допуск кандидата: ${validationLabel(validation.candidate_status)}`;
  const finalReport=validation.final || validation;
  const checks=finalReport.checks || [];
  host.innerHTML=checks.map(check=>{
    const m=check.metrics||{};
    const hasCoverage=['requested','evaluated','missing','failed'].some(key=>m[key]!==undefined);
    const coverage=hasCoverage?` · Станции: запрошено ${m.requested??'—'}, рассчитано ${m.evaluated??'—'}, пропущено ${m.missing??'—'}, нарушений ${m.failed??'—'}`:'';
    return `<div class="validation-row ${check.status==='passed'?'is-passed':check.status==='failed'?'is-failed':'is-unknown'}"><div><strong>${esc(check.name)}</strong><small>${esc(check.message)}${esc(coverage)}</small></div><span>${validationLabel(check.status)}</span><em>${check.required?'ОБЯЗАТЕЛЬНАЯ':'ДИАГНОСТИКА'}</em></div>`;
  }).join('') || '<div class="empty">Нет отдельных результатов проверок.</div>';
  const diagnostic=checks.find(check=>check.name==='wall_thickness_3d');
  if(!diagnostic){thickness.textContent=validation.thickness_diagnostic_requested?'3D thickness report отсутствует.':'3D thickness sampling не запускался.';return;}
  const m=diagnostic.metrics||{};
  thickness.className='analysis-card';
  const warnings=(diagnostic.details?.warnings||[]).map(String);
  thickness.textContent=`Экспериментальная 3D-оценка: ${validationLabel(diagnostic.status)}. Минимум выборки: ${m.minimum_sampled_mm ?? 'нет данных'} мм; выборок: ${m.sample_count ?? 0}; ray hits: ${m.ray_hit_count ?? 0}; coverage: ${m.sample_coverage ?? 0}. ${warnings.length?'Предупреждения: '+warnings.join('; ')+'. ':''}Это не глобальный сертификат минимальной толщины.`;
}
const beforeViewer=makeViewer('beforeViewer'), afterViewer=makeViewer('afterViewer');
let syncLock=false;
for(const [from,to] of [[beforeViewer,afterViewer],[afterViewer,beforeViewer]]) from.controls.addEventListener('change',()=>{
  if(syncLock)return;syncLock=true;to.camera.position.copy(from.camera.position);to.camera.quaternion.copy(from.camera.quaternion);to.controls.target.copy(from.controls.target);to.camera.updateProjectionMatrix();to.controls.update();syncLock=false;
});
function metric(label,value,good=false){return `<div class="metric"><span>${esc(label)}</span><strong class="${good?'good':''}">${esc(value)}</strong></div>`;}
function renderResult(data){
  beforeViewer.load(data.before_mesh_url);afterViewer.load(data.after_mesh_url);
  const r=data.report,a=r.initial,b=r.optimized;
  $('beforeInfo').textContent=`${a.volume_mm3.toFixed(2)} мм³`;$('afterInfo').textContent=`${b.volume_mm3.toFixed(2)} мм³`;
  $('metrics').innerHTML=[
    metric('Ix / Iy / Iz до',a.mean_section_inertia_mm4.toFixed(2)+' мм⁴'),
    metric('Момент инерции после',b.mean_section_inertia_mm4.toFixed(2)+' мм⁴',true),
    metric('Улучшение',r.relative_improvement_percent.toFixed(4)+'%',r.relative_improvement_percent>=0),
    metric('Изменение объёма',r.volume_change_percent.toFixed(5)+'%'),
    metric('Минимальный выборочный зазор',b.minimum_sampled_clearance_mm==null?'не подтверждён':b.minimum_sampled_clearance_mm.toFixed(3)+' мм'),
    metric('Отклонение AABB',b.bbox_max_deviation_mm.toFixed(4)+' мм'),
    metric('B-Rep',r.valid_brep?'VALID':'INVALID',r.valid_brep),
    metric('Число тел',String(r.solid_count)),
  ].join('');
  $('downloads').innerHTML=Object.entries(data.files).map(([name,url])=>`<a href="${url}" download>${esc(name)} ↓</a>`).join('');
  $('results').scrollIntoView({behavior:'smooth',block:'start'});
}
const constructionTreeLink = $('constructionTreeLink');
if (constructionTreeLink) constructionTreeLink.addEventListener('click', () => {
  try { sessionStorage.setItem('cadioConstructionGraphCode', $('code').value); } catch (_) {}
});
const constructionTreeReturnCode = (() => {
  try {
    const value = sessionStorage.getItem('cadioUniversalCode');
    if (value !== null) sessionStorage.removeItem('cadioUniversalCode');
    return value;
  } catch (_) { return null; }
})();

// Load the known dataset example on the first page visit; this only fetches text.
if (constructionTreeReturnCode) {
  $('code').value = constructionTreeReturnCode;
  lastAnalysis = null;
  status('Код возвращён из дерева построения. Выполни анализ или продолжи оптимизацию.', 'success');
} else {
  loadRow(32).catch(e=>status(`Сайт готов. Не удалось автоматически загрузить строку 32: ${e.message}`,'error'));
}
