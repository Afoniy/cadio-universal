import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
import {STLLoader} from 'three/addons/loaders/STLLoader.js';

const $ = (id) => document.getElementById(id);
const codeEl = $('code'), promptEl = $('prompt'), statusEl = $('status');
let lastInterpret = null, viewers = [];

function status(message, type='') { statusEl.textContent = message; statusEl.className = `status ${type}`; }
function escapeHtml(value) { return String(value ?? '').replace(/[&<>\"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',"'":'&#39;'}[ch])); }
async function loadDatasetRow(index) {
  status('Запрашиваю строку Hugging Face…');
  const data = await api(`/api/row/${index}`);
  codeEl.value = data.code;
  $('rowIndex').value = data.row_index ?? index;
  lastInterpret = null;
  status(`Загружена строка ${index}: ${data.source_id || ''}. Код вставлен в редактор; Python пока не запускался.`, 'success');
}
async function api(url, options={}) {
  const response = await fetch(url, {headers:{'Content-Type':'application/json'}, ...options});
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data));
  return data;
}
function taskCard(data) {
  const host = $('taskSummary');
  const task = data.task || {};
  const analysis = data.analysis || {};
  const support = data.optimization_supported;
  host.className = '';
  host.innerHTML = `
    <div class="support-badge ${support?'supported':'unsupported'}">${support?'Поддерживается текущим ядром':'Нужен другой адаптер или расширение семейства'}</div>
    <div class="summary-grid">
      <div><small>Целевая функция</small><strong>${task.objective || '—'}</strong></div>
      <div><small>Ось</small><strong>${task.bending_axis || '—'}</strong></div>
      <div><small>Мин. стенка</small><strong>${task.min_wall_mm ?? '—'} мм</strong></div>
      <div><small>Профили в cut()</small><strong>${analysis.profile_count ?? 0}</strong></div>
      <div><small>Габариты сохранены</small><strong>${task.preserve_outer_dimensions?'Да':'Нет'}</strong></div>
      <div><small>Материал сохранён</small><strong>${task.preserve_material?'Да':'Нет'}</strong></div>
    </div>
    <div class="small-section"><b>Найденные профили</b><pre>${JSON.stringify(analysis.profiles_in_cuts || [], null, 2)}</pre></div>
    <div class="small-section"><b>Ограничения и замечания</b><ul>${[...(data.limitations||[]),...(task.defaults_used||[])].map(x=>`<li>${x}</li>`).join('') || '<li>Дополнительных предупреждений нет.</li>'}</ul></div>
    <div class="small-section security">${data.execution_warning || ''}</div>`;
}
$('loadRow').addEventListener('click', async()=>{
  try { const index=Number($('rowIndex').value); await loadDatasetRow(index); }
  catch(e){status(e.message,'error');}
});
$('searchDataset').addEventListener('click', async()=>{
  const query=$('datasetQuery').value.trim();
  if(query.length<2){status('Для поиска нужно минимум два символа.','error');return;}
  const host=$('datasetSearchResults'); $('searchDataset').disabled=true;
  try {
    status(`Ищу записи CADEvolve по запросу «${query}»…`);
    const data=await api(`/api/search?q=${encodeURIComponent(query)}&offset=0&length=12`);
    host.className='search-results';
    if(!data.results.length){host.className='search-results empty compact';host.textContent='Совпадений не найдено.';}
    else {
      host.innerHTML=data.results.map(row=>`<button type="button" class="search-result" data-row="${Number(row.row_index)}"><span><strong>Строка ${Number(row.row_index)} · ${escapeHtml(row.source_id||'')}</strong><small>${escapeHtml(row.path||'')}<br>Теги: ${escapeHtml((row.tags||[]).join(', ')||'—')}</small></span><em>Загрузить →</em></button>`).join('');
      host.querySelectorAll('[data-row]').forEach(button=>button.addEventListener('click',async()=>{try{await loadDatasetRow(Number(button.dataset.row));}catch(e){status(e.message,'error');}}));
    }
    status(`Найдено ${data.total ?? data.results.length} записей; показаны первые ${data.results.length}.`, 'success');
  } catch(e){status(e.message,'error');}
  finally {$('searchDataset').disabled=false;}
});
$('analyze').addEventListener('click', async()=>{
  try { status('Анализирую AST и перевожу промпт в формальные условия…'); const data=await api('/api/cadio/interpret',{method:'POST',body:JSON.stringify({code:codeEl.value,prompt:promptEl.value})}); lastInterpret=data; taskCard(data); status(data.optimization_supported?'Анализ завершён: модель входит в поддерживаемое параметрическое семейство.':'Анализ завершён: оптимизация этим ядром пока не разрешена. Смотри причины справа.',data.optimization_supported?'success':''); }
  catch(e){status(e.message,'error');}
});
$('optimize').addEventListener('click', async()=>{
  if (!$('consent').checked){status('Сначала подтверди доверие к исходному Python-коду.','error');return;}
  try {
    $('optimize').disabled=true; status('Оптимизация запущена. CADio перестраивает B-Rep и проверяет ограничения…');
    if (!lastInterpret) { const data=await api('/api/cadio/interpret',{method:'POST',body:JSON.stringify({code:codeEl.value,prompt:promptEl.value})}); lastInterpret=data; taskCard(data); }
    const data=await api('/api/cadio/optimize',{method:'POST',body:JSON.stringify({code:codeEl.value,prompt:promptEl.value,confirm_execution:true,steps:200,objective_mode:'cad'})});
    renderResult(data);
    status(`CADio завершил расчёт. Изменение ${data.report.relative_improvement_percent.toFixed(4)}%; все геометрические проверки пройдены.`, 'success');
  } catch(e){status(e.message,'error');}
  finally {$('optimize').disabled=false;}
});
$('audit').addEventListener('click', async()=>{
  try {
    $('audit').disabled=true; status('Запрашиваю строки из CADEvolve и выполняю только статический AST-анализ…');
    const data=await api('/api/cadio/dataset-audit',{method:'POST',body:JSON.stringify({start_row:Number($('auditStart').value),count:Number($('auditCount').value),prompt:promptEl.value})});
    $('auditSummary').className='empty compact'; $('auditSummary').textContent=`Получено ${data.summary.rows_received} строк. Подходят под текущую задачу: ${data.summary.rectangular_beam_supported}. Только анализ без исполнения кода: ${data.executed_python ? 'нет' : 'да'}.`;
    $('auditTable').innerHTML=`<table class="audit-table"><thead><tr><th>Строка</th><th>Профили</th><th>Плоскости</th><th>Статус</th><th>Причина</th></tr></thead><tbody>${data.items.map(x=>`<tr><td><a href="${x.dataset_url||'#'}" target="_blank" rel="noreferrer">${x.row_index}</a></td><td>${escapeHtml((x.profile_types||[]).join(', ')||'—')} (${x.profile_count||0})</td><td>${escapeHtml((x.workplanes||[]).join(', ')||'—')}</td><td class="${x.cadio_rectangular_beam_supported?'supported':'unsupported'}">${x.cadio_rectangular_beam_supported?'Поддерживается':'Только анализ'}</td><td>${escapeHtml(x.reason||'Поддерживаемое семейство')}</td></tr>`).join('')}</tbody></table>`;
    status('Аудит CADEvolve завершён. Ни одна CAD-модель не исполнялась.', 'success');
  } catch(e){status(e.message,'error');}
  finally {$('audit').disabled=false;}
});

function makeViewer(hostId) {
  const host=$(hostId); host.innerHTML='';
  const scene=new THREE.Scene(); scene.background=new THREE.Color(0x0b141d);
  const camera=new THREE.PerspectiveCamera(38,1,0.1,100000); camera.position.set(140,120,150);
  const renderer=new THREE.WebGLRenderer({antialias:true,alpha:false}); renderer.setPixelRatio(Math.min(devicePixelRatio,2)); renderer.outputColorSpace=THREE.SRGBColorSpace; host.appendChild(renderer.domElement);
  scene.add(new THREE.HemisphereLight(0xdcecff,0x19232e,2.0));
  const key=new THREE.DirectionalLight(0xffffff,2.2); key.position.set(120,180,160); scene.add(key);
  const grid=new THREE.GridHelper(240,24,0x355064,0x1c2b38); grid.position.y=-50; scene.add(grid);
  const axes=new THREE.AxesHelper(80); scene.add(axes);
  const controls=new OrbitControls(camera,renderer.domElement); controls.enableDamping=true;
  const viewer={host,scene,camera,renderer,controls,mesh:null,load(url){
    new STLLoader().load(url,geo=>{geo.computeVertexNormals();const mat=new THREE.MeshStandardMaterial({color:hostId==='beforeViewer'?0x79aeda:0x4bd6a0,metalness:.18,roughness:.36});
      if(this.mesh){scene.remove(this.mesh);this.mesh.geometry.dispose();this.mesh.material.dispose();}
      this.mesh=new THREE.Mesh(geo,mat);scene.add(this.mesh); geo.computeBoundingBox();const size=new THREE.Vector3();geo.boundingBox.getSize(size);const center=new THREE.Vector3();geo.boundingBox.getCenter(center);this.mesh.position.sub(center);const max=Math.max(size.x,size.y,size.z,1);camera.position.set(max*1.35,max*1.15,max*1.45);camera.near=max/1000;camera.far=max*20;camera.updateProjectionMatrix();controls.target.set(0,0,0);controls.update();
    },undefined,err=>status(`Не удалось загрузить STL: ${err.message||err}`,'error'));
  }};
  function resize(){const w=Math.max(host.clientWidth,1),h=Math.max(host.clientHeight,1);renderer.setSize(w,h,false);camera.aspect=w/h;camera.updateProjectionMatrix();}
  const observer=new ResizeObserver(resize);observer.observe(host);resize();
  function animate(){requestAnimationFrame(animate);controls.update();renderer.render(scene,camera);}animate();viewers.push(viewer);return viewer;
}
const beforeViewer=makeViewer('beforeViewer'), afterViewer=makeViewer('afterViewer');
// Synchronize view orientation and target; do not copy zoom to avoid jitter.
let syncLock=false;
for (const [from,to] of [[beforeViewer,afterViewer],[afterViewer,beforeViewer]]) from.controls.addEventListener('change',()=>{if(syncLock)return;syncLock=true;to.camera.position.copy(from.camera.position);to.camera.quaternion.copy(from.camera.quaternion);to.controls.target.copy(from.controls.target);to.camera.updateProjectionMatrix();to.controls.update();syncLock=false;});
function renderResult(data){
  beforeViewer.load(data.before_mesh_url);afterViewer.load(data.after_mesh_url);
  const r=data.report, a=r.initial, b=r.optimized;
  $('beforeVolume').textContent=`${a.volume_mm3.toFixed(2)} mm³`;$('afterVolume').textContent=`${b.volume_mm3.toFixed(2)} mm³`;
  const vals=[['Начальный I'+r.objective_metric,a.objective_cad_mm4.toFixed(2)+' мм⁴'],['Итоговый I'+r.objective_metric,b.objective_cad_mm4.toFixed(2)+' мм⁴'],['Улучшение',r.relative_improvement_percent.toFixed(4)+'%'],['Объём',r.volume_change_percent.toFixed(6)+'%']];
  $('metrics').innerHTML=vals.map(([k,v],i)=>`<div class="metric"><span>${k}</span><strong class="${i===2?'good':''}">${v}</strong></div>`).join('');
  $('downloads').innerHTML=Object.entries(data.files).map(([k,v])=>`<a href="${v}" download>${k}</a>`).join('');
}
