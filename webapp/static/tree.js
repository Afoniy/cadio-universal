(() => {
  const $ = id => document.getElementById(id);
  const codeBox = $('sourceCode');
  const statusBox = $('status');
  let graph = null;
  let selectedId = null;
  let nodeById = new Map();

  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const setStatus = (message, kind='') => { statusBox.textContent = message; statusBox.className = `status ${kind}`; };

  async function api(url, options={}) {
    const response = await fetch(url, {headers:{'Content-Type':'application/json'}, ...options});
    const payload = await response.json();
    if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : JSON.stringify(payload.detail || payload));
    return payload;
  }

  const CADEVOLVE_ROW32 = "import cadquery as cq\nwp1 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp2 = wp1.circle(58)\nwp3 = wp2.extrude(123)\nwp4 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp5 = wp4.circle(23)\nwp6 = wp5.extrude(123)\nwp7 = wp3.cut(wp6)\nwp8 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp9 = wp8.circle(100)\nwp10 = wp9.circle(58)\nwp11 = wp10.extrude(15, both=True)\nwp12 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp13 = wp12.polyline([[58, 0], [41, 41], [92, 38]])\nwp14 = wp13.close()\nwp15 = wp14.extrude(15, both=True)\nwp16 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp17 = wp16.polyline([[41, 41], [0, 58], [38, 92]])\nwp18 = wp17.close()\nwp19 = wp18.extrude(15, both=True)\nwp20 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp21 = wp20.polyline([[0, 58], [-41, 41], [-38, 92]])\nwp22 = wp21.close()\nwp23 = wp22.extrude(15, both=True)\nwp24 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp25 = wp24.polyline([[-41, 41], [-58, 0], [-92, 38]])\nwp26 = wp25.close()\nwp27 = wp26.extrude(15, both=True)\nwp28 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp29 = wp28.polyline([[-58, 0], [-41, -41], [-92, -38]])\nwp30 = wp29.close()\nwp31 = wp30.extrude(15, both=True)\nwp32 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp33 = wp32.polyline([[-41, -41], [0, -58], [-38, -92]])\nwp34 = wp33.close()\nwp35 = wp34.extrude(15, both=True)\nwp36 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp37 = wp36.polyline([[0, -58], [41, -41], [38, -92]])\nwp38 = wp37.close()\nwp39 = wp38.extrude(15, both=True)\nwp40 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp41 = wp40.polyline([[41, -41], [58, 0], [92, -38]])\nwp42 = wp41.close()\nwp43 = wp42.extrude(15, both=True)\nwp44 = wp15.union(wp19)\nwp45 = wp44.union(wp23)\nwp46 = wp45.union(wp27)\nwp47 = wp46.union(wp31)\nwp48 = wp47.union(wp35)\nwp49 = wp48.union(wp39)\nwp50 = wp49.union(wp43)\nwp51 = wp11.union(wp50)\nwp52 = wp7.union(wp51)\nwp53 = wp52.edges('>Z')\nwp54 = wp53.fillet(3)\nresult = wp54\n";

  async function loadExample() {
    codeBox.value = CADEVOLVE_ROW32;
    setStatus('Загружен встроенный пример CADEvolve 32. Интернет не требуется; код не исполняется.', 'success');
  }

  function renderStats(summary) {
    const items = [
      ['Узлы', summary.node_count], ['Связи', summary.edge_count],
      ['CadQuery-операции', summary.cadquery_operation_count], ['Вырезы', summary.cut_operation_count],
      ['Распознано cut', summary.recognized_cut_feature_count], ['Циклы / ветви', `${summary.loop_count} / ${summary.branch_count}`],
    ];
    $('stats').innerHTML = items.map(([label,value]) => `<div class="stat"><small>${esc(label)}</small><strong>${esc(value)}</strong></div>`).join('');
  }

  function renderTreeNode(node) {
    const children = (node.children || []).map(renderTreeNode).filter(Boolean).join('');
    const query = ($('filter').value || '').trim().toLowerCase();
    const searchable = [node.label,node.operation,node.category,node.snippet,node.variable,node.call_path].join(' ').toLowerCase();
    const matches = !query || searchable.includes(query);
    if (query && !matches && !children) return '';
    const selected = selectedId === node.id ? ' selected' : '';
    const meta = `L${Number(node.line)||1} · ${node.category}`;
    return `<div class="tree-item">
      <button type="button" class="tree-node cat-${esc(node.category)}${selected}" data-node-id="${esc(node.id)}">
        <span class="dot"></span><span class="node-label">${esc(node.label || node.operation || node.kind)}</span><span class="node-meta">${esc(meta)}</span>
      </button>${children ? `<div class="tree-children">${children}</div>` : ''}
    </div>`;
  }

  function renderDependencies(nodeId, edgeKind) {
    const edges = graph.edges.filter(edge => edgeKind === 'in' ? edge.target === nodeId : edge.source === nodeId);
    if (!edges.length) return '<span class="muted">Нет связей</span>';
    return `<div class="link-list">${edges.slice(0,80).map(edge => {
      const otherId = edgeKind === 'in' ? edge.source : edge.target;
      const other = nodeById.get(otherId);
      return `<button class="dep-link" data-node-id="${esc(otherId)}">${esc(other?.label || otherId)} · ${esc(edge.kind)}${edge.label ? ` — ${esc(edge.label)}` : ''}</button>`;
    }).join('')}${edges.length>80?`<span class="muted">… ещё ${edges.length-80} связей</span>`:''}</div>`;
  }

  function showDetails(nodeId) {
    selectedId = nodeId;
    const node = nodeById.get(nodeId);
    if (!node) return;
    $('selectedId').textContent = `${node.id} · строка ${node.line}`;
    const fields = [];
    fields.push(`<div class="detail-block"><h3>Операция</h3><span class="pill">${esc(node.category)}</span><span class="pill">${esc(node.kind)}</span><div><strong>${esc(node.label)}</strong></div><div class="muted">${esc(node.description || node.call_path || node.operation || '')}</div></div>`);
    if (node.arguments?.length || node.keywords?.length) {
      fields.push(`<div class="detail-block"><h3>Параметры вызова</h3><pre>${esc([...(node.arguments||[]),...(node.keywords||[])].join('\n'))}</pre></div>`);
    }
    if (node.output_variables?.length || node.variable) {
      fields.push(`<div class="detail-block"><h3>Переменные</h3>${(node.output_variables||[]).map(x=>`<span class="pill">→ ${esc(x)}</span>`).join('')} ${node.variable?`<span class="pill">${esc(node.variable)}</span>`:''}</div>`);
    }
    if (node.cut_feature) {
      const f=node.cut_feature;
      fields.push(`<div class="detail-block"><h3>Распознанный cut-профиль</h3><pre>${esc(`${f.operation} · плоскость ${f.plane} · сечение ${f.section_axis}\nПрофили: ${(f.profile_types||[]).join(', ')}\nЦепочка: ${(f.variable_chain||[]).join(' → ')}`)}</pre></div>`);
    }
    fields.push(`<div class="detail-block"><h3>Исходный код</h3><pre>${esc(node.snippet || 'Нет фрагмента кода')}</pre></div>`);
    fields.push(`<div class="detail-block"><h3>Входящие зависимости</h3>${renderDependencies(nodeId,'in')}</div>`);
    fields.push(`<div class="detail-block"><h3>Что зависит от этого узла</h3>${renderDependencies(nodeId,'out')}</div>`);
    $('details').className='details';
    $('details').innerHTML=fields.join('');
    $('tree').innerHTML = renderTreeNode(graph.tree);
  }

  function renderCoverage(data) {
    const c=data.coverage||{}, s=data.summary||{};
    const rows=[
      ['Парсер',c.parser||'—'],['Исполнение Python',c.source_is_executed?'да':'нет'],
      ['AST-вызовы в графе',`${s.represented_call_count??0} / ${s.ast_call_count??0}`],
      ['Runtime-циклы раскрыты',c.runtime_instances_expanded?'да':'нет'],
      ['История B-Rep восстановлена',c.brep_feature_history_reconstructed?'да':'нет'],
      ['Cut-профили',`${(data.recognized_cut_features||[]).length} статических кандидатов`],
    ];
    $('coverage').innerHTML=`<div class="coverage-grid">${rows.map(([a,b])=>`<div class="coverage-item"><small>${esc(a)}</small><strong>${esc(b)}</strong></div>`).join('')}</div>`;
    const warnings=[...(data.warnings||[])];
    if (!warnings.length) warnings.push('Для этого фрагмента не обнаружено дополнительных замечаний статического анализа. Это не является доказательством геометрической корректности.');
    $('warnings').innerHTML=warnings.map(w=>`<li>${esc(w)}</li>`).join('');
  }

  function render(data) {
    graph=data;
    nodeById=new Map((data.nodes||[]).map(node=>[node.id,node]));
    selectedId=data.tree?.id || null;
    renderStats(data.summary||{});
    $('graphMeta').textContent=`${data.source?.lines||0} строк · SHA-256 ${String(data.source?.sha256||'').slice(0,16)}… · AST only`;
    $('tree').innerHTML=renderTreeNode(data.tree);
    renderCoverage(data);
    $('details').className='details empty';
    $('details').textContent='Выбери узел в дереве.';
    $('selectedId').textContent='—';
    $('graphSection').classList.remove('hidden');
    if (selectedId) showDetails(selectedId);
  }

  async function build() {
    const code=codeBox.value;
    if (!code.trim()) { setStatus('Сначала вставь CadQuery-код или загрузи CADEvolve.', 'error'); return; }
    $('buildGraph').disabled=true;
    setStatus('Разбираю Python AST, переменные, цепочки операций и зависимости. Код не запускается…');
    try {
      const data=await api('/api/cadio/construction-graph',{method:'POST',body:JSON.stringify({code})});
      render(data);
      const s=data.summary||{};
      setStatus(`Дерево построено: ${s.cadquery_operation_count||0} CadQuery-операций, ${s.edge_count||0} связей. Исходный код не исполнялся.`, 'success');
    } catch (error) {
      setStatus(error.message,'error');
    } finally { $('buildGraph').disabled=false; }
  }

  const returnUniversal = $('returnUniversal');
  if (returnUniversal) returnUniversal.addEventListener('click', () => {
    try { sessionStorage.setItem('cadioUniversalCode', codeBox.value); } catch (_) {}
  });
  $('buildGraph').addEventListener('click',build);
  $('loadExample').addEventListener('click',()=>loadExample().catch(e=>setStatus(e.message,'error')));
  $('filter').addEventListener('input',()=>{if(graph){$('tree').innerHTML=renderTreeNode(graph.tree);}});
  document.addEventListener('click',event=>{
    const btn=event.target.closest('[data-node-id]');
    if(btn && graph) showDetails(btn.dataset.nodeId);
  });

  // The Universal Engine transfers the current editor contents through a
  // same-tab session value. No source code is sent anywhere except this local app.
  try {
    const transferred=sessionStorage.getItem('cadioConstructionGraphCode');
    if(transferred){codeBox.value=transferred;sessionStorage.removeItem('cadioConstructionGraphCode');build();}
    else loadExample().then(build).catch(e=>setStatus(`Не удалось загрузить CADEvolve 32 автоматически: ${e.message}. Вставь код вручную или нажми кнопку загрузки.`, 'error'));
  } catch (_) {
    loadExample().then(build).catch(e=>setStatus(`Не удалось загрузить пример: ${e.message}. Вставь код вручную или нажми кнопку загрузки.`, 'error'));
  }
})();
