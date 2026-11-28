(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const codeBox = $('sourceCode');
  const statusBox = $('status');
  let graph = null;
  let selectedId = null;
  let previewNodeId = null;
  let nodeById = new Map();
  let threeState = null;
  let modelMetrics = null;
  let topologyData = null;
  let topologyType = 'faces';
  let pinnedTopology = null;
  let pinnedFaceIndex = null;
  let hoverFaceIndex = null;
  let faceMeshObjects = [];
  let faceMiniState = null;
  let lastOptimizationResult = null;
  let lastMissionAnalysis = null;
  let treeMode = 'engineering';
  const collapsedTreeGroups = new Set();

  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const setStatus = (message, kind='') => {
    statusBox.className = `status ${kind}`;
    statusBox.innerHTML = `<span class="status-light"></span><span>${esc(message)}</span>`;
  };

  async function api(url, options={}) {
    const response = await fetch(url, {headers:{'Content-Type':'application/json'}, ...options});
    let payload;
    try { payload = await response.json(); }
    catch (_) { throw new Error(`Сервер вернул HTTP ${response.status} без JSON-ответа.`); }
    if (!response.ok) {
      const detail = payload.detail;
      throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail || payload));
    }
    return payload;
  }

  function invalidateGeometry(reason='Исходный код изменён. Построй модель заново.') {
    if(threeState?.renderer){
      threeState.renderer.setAnimationLoop(null);
      threeState.observer?.disconnect();
      threeState.group?.traverse(object=>{
        object.geometry?.dispose?.();
        if(Array.isArray(object.material)) object.material.forEach(material=>material.dispose?.());
        else object.material?.dispose?.();
      });
      threeState.renderer.dispose();
      threeState.renderer.domElement.remove();
    }
    disposeFaceMiniPreview();
    threeState=null;faceMeshObjects=[];
    pinnedFaceIndex=null;hoverFaceIndex=null;pinnedTopology=null;
    topologyData=null;modelMetrics=null;
    $('topologyExplorer').classList.add('hidden');
    $('brepMetrics').className='brep-metrics empty';
    $('brepMetrics').textContent='Геометрия устарела. После подтверждения кода построй новую модель, чтобы снова исследовать B-Rep.';
    $('viewportPlaceholder').classList.remove('hidden');
    const title=$('viewportPlaceholder').querySelector('.placeholder-copy strong');
    const copy=$('viewportPlaceholder').querySelector('.placeholder-copy p');
    if(title) title.textContent='Геометрия требует перестроения';
    if(copy) copy.textContent=reason;
    $('viewportState').textContent='MODEL OUT OF DATE';
    $('viewportState').classList.remove('ready');
    $('viewportOverlay').textContent=reason;
    $('viewportOverlay').classList.remove('hidden');
    $('viewFit').disabled=true;$('viewReset').disabled=true;
  }

  const CADEVOLVE_ROW32 = "import cadquery as cq\nwp1 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp2 = wp1.circle(58)\nwp3 = wp2.extrude(123)\nwp4 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp5 = wp4.circle(23)\nwp6 = wp5.extrude(123)\nwp7 = wp3.cut(wp6)\nwp8 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp9 = wp8.circle(100)\nwp10 = wp9.circle(58)\nwp11 = wp10.extrude(15, both=True)\nwp12 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp13 = wp12.polyline([[58, 0], [41, 41], [92, 38]])\nwp14 = wp13.close()\nwp15 = wp14.extrude(15, both=True)\nwp16 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp17 = wp16.polyline([[41, 41], [0, 58], [38, 92]])\nwp18 = wp17.close()\nwp19 = wp18.extrude(15, both=True)\nwp20 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp21 = wp20.polyline([[0, 58], [-41, 41], [-38, 92]])\nwp22 = wp21.close()\nwp23 = wp22.extrude(15, both=True)\nwp24 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp25 = wp24.polyline([[-41, 41], [-58, 0], [-92, 38]])\nwp26 = wp25.close()\nwp27 = wp26.extrude(15, both=True)\nwp28 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp29 = wp28.polyline([[-58, 0], [-41, -41], [-92, -38]])\nwp30 = wp29.close()\nwp31 = wp30.extrude(15, both=True)\nwp32 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp33 = wp32.polyline([[-41, -41], [0, -58], [-38, -92]])\nwp34 = wp33.close()\nwp35 = wp34.extrude(15, both=True)\nwp36 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp37 = wp36.polyline([[0, -58], [41, -41], [38, -92]])\nwp38 = wp37.close()\nwp39 = wp38.extrude(15, both=True)\nwp40 = cq.Workplane('YZ', origin=(-54, 0, 0))\nwp41 = wp40.polyline([[41, -41], [58, 0], [92, -38]])\nwp42 = wp41.close()\nwp43 = wp42.extrude(15, both=True)\nwp44 = wp15.union(wp19)\nwp45 = wp44.union(wp23)\nwp46 = wp45.union(wp27)\nwp47 = wp46.union(wp31)\nwp48 = wp47.union(wp35)\nwp49 = wp48.union(wp39)\nwp50 = wp49.union(wp43)\nwp51 = wp11.union(wp50)\nwp52 = wp7.union(wp51)\nwp53 = wp52.edges('>Z')\nwp54 = wp53.fillet(3)\nresult = wp54\n";

  async function loadExample() {
    if(threeState || topologyData) invalidateGeometry('Загружен другой исходный код. Перестрой модель, чтобы исследовать новую геометрию.');
    codeBox.value = CADEVOLVE_ROW32;
    setStatus('Загружен CADEvolve 32. Сейчас выполняется только статический разбор исходного Python-кода.', 'success');
  }

  function renderStats(summary) {
    const items = [
      ['Узлы графа', summary.node_count], ['Связи', summary.edge_count],
      ['CadQuery-операции', summary.cadquery_operation_count], ['Булевы операции', summary.cut_operation_count],
      ['Распознанные вырезы', summary.recognized_cut_feature_count], ['Циклы / ветви', `${summary.loop_count ?? 0} / ${summary.branch_count ?? 0}`],
    ];
    $('stats').innerHTML = items.map(([label,value]) => `<div class="stat"><small>${esc(label)}</small><strong>${esc(value ?? '—')}</strong></div>`).join('');
  }

  const treeGroups = [
    {key:'profiles', title:'Эскизы и профили', icon:'◇', test:n=>n.kind==='operation' && n.category==='profile'},
    {key:'solids', title:'Формирование тела', icon:'▱', test:n=>n.kind==='operation' && ['constructor','solid_feature'].includes(n.category)},
    {key:'boolean', title:'Булевы операции', icon:'⊕', test:n=>n.kind==='operation' && n.category==='boolean'},
    {key:'modify', title:'Преобразования и правки', icon:'⌁', test:n=>n.kind==='operation' && ['modify','transform'].includes(n.category)},
    {key:'selection', title:'Выбор и рабочие плоскости', icon:'⌖', test:n=>n.kind==='operation' && n.category==='selection'},
    {key:'cadquery', title:'Другие CadQuery-операции', icon:'◈', test:n=>n.kind==='operation' && ['cadquery_other','helper_call'].includes(n.category)},
    {key:'logic', title:'Функции и управление', icon:'ƒ', test:n=>['function','control','branch','merge','return','loop'].includes(n.kind) || n.category==='function'},
    {key:'data', title:'Переменные и параметры', icon:'≡', test:n=>['variable','parameter','assignment'].includes(n.kind) || n.category==='variable'},
    {key:'other', title:'Прочие вызовы и конструкции', icon:'…', test:n=>n.kind==='operation' && n.category==='python_call' || n.kind==='opaque_statement'}
  ];
  const treeSymbols = {profile:'◇',constructor:'▱',solid_feature:'▰',boolean:'⊕',modify:'✧',transform:'↗',selection:'⌖',cadquery_other:'◈',helper_call:'ƒ',variable:'≡',parameter:'·',function:'ƒ',control:'⑂',branch:'⑂',merge:'⋈',return:'↩',python_call:'ƒ'};

  function treeNodeLabel(node) {
    if (node.kind==='variable') return node.variable || node.label || 'variable';
    if (node.kind==='parameter') return node.label || 'parameter';
    if (node.kind==='assignment') return node.label || 'assignment';
    const args = [...(node.arguments||[]), ...(node.keywords||[])];
    if (node.kind==='operation' && node.operation && args.length) {
      const joined=args.join(', ');
      return `${node.operation}(${joined.length>38?joined.slice(0,37)+'…':joined})`;
    }
    return node.label || node.operation || node.kind || 'Узел';
  }
  function treeNodeCaption(node) {
    const vars = (node.output_variables||[]).filter(Boolean);
    if (vars.length) return `${vars.join(', ')} · строка ${node.line}`;
    if (node.variable) return `переменная · строка ${node.line}`;
    if (node.category==='profile') return `2D-профиль · строка ${node.line}`;
    if (node.category==='boolean') return `булева операция · строка ${node.line}`;
    return `${node.category||node.kind} · строка ${node.line}`;
  }
  function renderTreeNode() {
    if (!graph) return '';
    const query=($('filter').value||'').trim().toLowerCase();
    const matching=graph.nodes.filter(node=>{
      if (node.kind==='module') return false;
      if (treeMode==='engineering' && !treeGroups.slice(0,7).some(group=>group.test(node))) return false;
      const haystack=[node.label,node.operation,node.category,node.snippet,node.variable,node.call_path,...(node.arguments||[]),...(node.keywords||[])].join(' ').toLowerCase();
      return !query || haystack.includes(query);
    });
    const groups=treeGroups.map(group=>({ ...group, items:matching.filter(group.test) })).filter(group=>group.items.length);
    $('treeCount').textContent=String(matching.length);
    $('treeModeHint').textContent=treeMode==='engineering'?'Профили · тела · булевы операции':'Полный AST · данные · вспомогательные вызовы';
    if (!groups.length) return '<div class="tree-empty">Ничего не найдено.<br>Измени поисковый запрос или переключи режим «Все узлы».</div>';
    return groups.map(group=>{
      const collapsed=collapsedTreeGroups.has(group.key) && !query;
      const rows=group.items.sort((a,b)=>(a.line-b.line)||String(a.id).localeCompare(String(b.id))).map(node=>{
        const selected=selectedId===node.id?' selected':'';
        const previewing=previewNodeId===node.id?' previewing':'';
        const category=node.category||'other';
        const symbol=treeSymbols[category]||treeSymbols[node.kind]||'·';
        const label=treeNodeLabel(node);
        const caption=treeNodeCaption(node);
        const marker=node.recognized_cut_feature?'cut':node.recognized_profile?'profile':'';
        return `<button type="button" class="tree-node cat-${esc(category)}${selected}${previewing}" data-node-id="${esc(node.id)}" role="treeitem" aria-selected="${selected?'true':'false'}" title="${esc(node.snippet||label)}">
          <span class="tree-icon">${symbol}</span><span class="tree-node-main"><span class="tree-label">${esc(label)}</span><span class="tree-caption">${esc(caption)}</span></span>
          <span class="tree-trailing">${marker?`<span class="tree-line">${marker}</span>`:''}<span class="tree-marker"></span></span>
        </button>`;
      }).join('');
      return `<section class="tree-group${collapsed?' collapsed':''}" data-tree-group="${group.key}">
        <button type="button" class="tree-group-head" data-tree-group-toggle="${group.key}" aria-expanded="${collapsed?'false':'true'}"><span class="tree-group-caret">▸</span><span class="tree-group-icon">${group.icon}</span><span class="tree-group-name">${esc(group.title)}</span><span class="tree-group-count">${group.items.length}</span></button>
        <div class="tree-group-items">${rows}</div>
      </section>`;
    }).join('');
  }
  function setTreeSelection(nodeId) {
    $('tree').querySelectorAll('.tree-node').forEach(button=>{
      const active=button.dataset.nodeId===nodeId;
      button.classList.toggle('selected',active);
      button.classList.toggle('previewing',active && previewNodeId===nodeId);
      button.setAttribute('aria-selected',active?'true':'false');
    });
  }

  function renderDependencies(nodeId, edgeKind) {
    const edges = graph.edges.filter(edge => edgeKind === 'in' ? edge.target === nodeId : edge.source === nodeId);
    if (!edges.length) return '<span class="math-note">Связи этого типа не найдены.</span>';
    return `<div class="link-list">${edges.slice(0,40).map(edge => {
      const otherId = edgeKind === 'in' ? edge.source : edge.target;
      const other = nodeById.get(otherId);
      return `<button class="dep-link" data-node-id="${esc(otherId)}">${esc(other?.label || otherId)} · ${esc(edge.kind)}${edge.label ? ` — ${esc(edge.label)}` : ''}</button>`;
    }).join('')}${edges.length>40?`<span class="math-note">… ещё ${edges.length-40} связей</span>`:''}</div>`;
  }

  // Deliberately small arithmetic parser: no eval(), Function(), imports or Python execution.
  // It resolves only numeric literals and elementary arithmetic expressions.
  function numericExpression(source) {
    if (source == null) return null;
    let input = String(source).trim().replace(/math\.pi|pi\b/g, String(Math.PI)).replace(/_/g, '');
    if (!input || /[A-Za-z\[\]{}:,]/.test(input)) return null;
    const tokens = input.match(/(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|\*\*|[()+\-*/%]/g);
    if (!tokens || tokens.join('') !== input.replace(/\s+/g,'')) return null;
    let pos = 0;
    const peek = () => tokens[pos];
    const take = () => tokens[pos++];
    function primary() {
      const t = take();
      if (t === '+') return primary();
      if (t === '-') return -primary();
      if (t === '(') { const v = expression(); if (take() !== ')') throw new Error(')'); return v; }
      if (!t || !/^((\d+\.?\d*)|(\.\d+))(e[+-]?\d+)?$/i.test(t)) throw new Error('number');
      return Number(t);
    }
    function power() { let a = primary(); if (peek() === '**') { take(); a = Math.pow(a, power()); } return a; }
    function product() { let a = power(); while (['*','/','%'].includes(peek())) { const op=take(), b=power(); a=op==='*'?a*b:op==='/'?a/b:a%b; } return a; }
    function expression() { let a = product(); while (['+','-'].includes(peek())) { const op=take(), b=product(); a=op==='+'?a+b:a-b; } return a; }
    try { const result=expression(); if(pos!==tokens.length || !Number.isFinite(result)) return null; return result; } catch (_) { return null; }
  }

  function callParams(node) {
    const args = (node.arguments || []).slice();
    const kwargs = {};
    for (const kw of (node.keywords || [])) {
      const i = String(kw).indexOf('=');
      if (i > 0) kwargs[String(kw).slice(0,i).trim()] = String(kw).slice(i+1).trim();
    }
    return {args,kwargs};
  }
  function param(node, names, index) {
    const {args,kwargs}=callParams(node);
    for (const name of names) if (Object.prototype.hasOwnProperty.call(kwargs,name)) return kwargs[name];
    return index < args.length ? args[index] : null;
  }
  function nparam(node,names,index) { return numericExpression(param(node,names,index)); }
  function upstreamProfileInfo(node) {
    if(!graph || !node) return {profiles:[],hasClose:false};
    const queue=[node.id], seen=new Set(), profiles=[]; let hasClose=false;
    while(queue.length && seen.size<600) {
      const id=queue.shift(); if(seen.has(id)) continue; seen.add(id);
      const current=nodeById.get(id); if(!current) continue;
      if(current.id!==node.id && current.operation==='close') hasClose=true;
      if(current.id!==node.id && current.category==='profile' && ['circle','rect','ellipse','slot2D','polyline','polygon'].includes(current.operation)) profiles.push(current);
      if(current.parent_id) queue.push(current.parent_id);
      for(const edge of graph.edges) {
        if(edge.target===id && ['chain','input','produces','binds','data'].includes(edge.kind)) queue.push(edge.source);
      }
    }
    const unique=[...new Map(profiles.map(item=>[item.id,item])).values()];
    return {profiles:unique,hasClose};
  }
  function fmt(value, digits=4) {
    if (value == null || !Number.isFinite(value)) return 'не вычислено';
    const abs=Math.abs(value);
    if (abs !== 0 && (abs >= 1e7 || abs < 1e-4)) return value.toExponential(3).replace('.',',');
    return Number(value.toFixed(digits)).toLocaleString('ru-RU',{maximumFractionDigits:digits});
  }
  function metric(label,value,unit,formula='') {
    return `<div class="metric-card"><small>${esc(label)}</small><strong>${esc(value == null ? '—' : `${fmt(value)} ${unit||''}`)}</strong>${formula?`<em>${esc(formula)}</em>`:''}</div>`;
  }
  function formula(expr,note='') { return `<div class="formula"><code>${esc(expr)}</code>${note?`<small>${esc(note)}</small>`:''}</div>`; }
  function cardGrid(items) { return `<div class="math-grid">${items.join('')}</div>`; }

  function profileMath(node) {
    const op=String(node.operation||'').toLowerCase();
    const out={title:'Параметрическая геометрия',kind:'',metrics:[],formulas:[],notes:[],svg:'',exact:false};
    const raw=callParams(node);
    if (op==='circle' || op==='hole' || op==='cborehole' || op==='cskhole') {
      const isDrill=op!=='circle';
      const d=nparam(node,['diameter','d'],0);
      const r=op==='circle'?nparam(node,['radius'],0):(d==null?null:d/2);
      if(r!=null && r>0) {
        const A=Math.PI*r*r, P=2*Math.PI*r, I=Math.PI*Math.pow(r,4)/4;
        out.kind=isDrill?'Круглое отверстие / сверление':'Круговой профиль';
        out.metrics=[metric(isDrill?'Диаметр':'Радиус',isDrill?2*r:r,'мм'),metric('Площадь сечения A',A,'мм²'),metric('Периметр',P,'мм'),metric('Ix = Iy',I,'мм⁴'),metric('Ixy',0,'мм⁴'),metric('Полярный момент J',2*I,'мм⁴'),metric('Момент сопротивления W',I/r,'мм³'),metric('Радиус инерции kx = ky',Math.sqrt(I/A),'мм')];
        out.formulas=[formula('A = π r²'),formula('Ix = Iy = π r⁴ / 4;  Ixy = 0'),formula('J = Ix + Iy = π r⁴ / 2'),formula('W = I / r;  k = √(I / A)')];
        if(isDrill) {
          // CadQuery signatures differ: hole(diameter, depth),
          // cboreHole(diameter, cboreDiameter, cboreDepth, depth),
          // cskHole(diameter, cskDiameter, cskAngle, depth).
          const depthIndex=op==='hole'?1:3;
          const depth=nparam(node,['depth'],depthIndex);
          if(depth!=null) { out.metrics.push(metric('Глубина цилиндрического отверстия',depth,'мм')); out.metrics.push(metric('Объём цилиндрической части',A*depth,'мм³','без учёта зенковки / цековки')); }
        }
        if(isDrill && op==='cborehole') {
          const cb=nparam(node,['cboreDiameter'],1), depth=nparam(node,['cboreDepth'],2);
          if(cb!=null) out.metrics.push(metric('Диаметр цековки',cb,'мм'));
          if(depth!=null) { out.metrics.push(metric('Глубина цековки',depth,'мм')); if(cb>d) out.metrics.push(metric('Объём кольцевой цековки',Math.PI*(cb*cb-d*d)*depth/4,'мм³')); }
          out.formulas.push(formula('Vцековки = π · (Dц² − d²) · hц / 4','Дополнительный объём кольцевой цилиндрической выборки; если геометрия полностью соосна.'));
        }
        if(isDrill && op==='cskhole') {
          const cs=nparam(node,['cskDiameter'],1), angle=nparam(node,['cskAngle'],2);
          if(cs!=null) out.metrics.push(metric('Диаметр зенковки',cs,'мм'));
          if(angle!=null) out.metrics.push(metric('Угол зенковки',angle,'°'));
          if(cs!=null && angle!=null && cs>d && angle>0 && angle<180) { const h=(cs-d)/(2*Math.tan(angle*Math.PI/360)); out.metrics.push(metric('Глубина конической зенковки',h,'мм')); out.metrics.push(metric('Объём конической зенковки',Math.PI*h*(cs*cs+cs*d+d*d)/12,'мм³')); }
          out.formulas.push(formula('hз = (Dз − d) / (2 · tan(α / 2))','Глубина конической части для полного угла α.'));
        }
        out.formulas.push(isDrill
          ? formula('dIx/dD = π D³ / 16','Чувствительность центрального Ix удаляемого круглого контура к диаметру.')
          : formula('dIx/dr = π r³','Чувствительность центрального Ix к изменению радиуса окружности.'));
        if(isDrill) out.notes.push('Для отверстия это характеристики удаляемого контура. При расчёте оставшегося сечения вклад отверстия вычитается с учётом теоремы Штейнера.');
        out.svg=svgCircle(r); out.exact=true; out.area=A; out.perimeter=P; out.Ix=I; out.Iy=I; out.Ixy=0;
      } else {
        out.kind=isDrill?'Параметры отверстия':'Окружность';
        out.metrics=[metric('Исходное значение',r??d,'мм','переменная или выражение')];
        out.formulas=[formula('A = π r²'),formula('Ix = Iy = π r⁴ / 4')];
        out.notes.push('Радиус или диаметр задан выражением, которое статический анализатор не смог вычислить. Само выражение показано ниже.');
        out.svg=svgCircle(1);
      }
      return out;
    }
    if(op==='rect') {
      const w=nparam(node,['xLen','width','w'],0), h=nparam(node,['yLen','height','h'],1);
      out.kind='Прямоугольный профиль';
      if(w>0 && h>0) {
        const A=w*h, Ix=w*Math.pow(h,3)/12, Iy=h*Math.pow(w,3)/12;
        out.metrics=[metric('Ширина b',w,'мм'),metric('Высота h',h,'мм'),metric('Площадь A',A,'мм²'),metric('Периметр',2*(w+h),'мм'),metric('Ix',Ix,'мм⁴'),metric('Iy',Iy,'мм⁴'),metric('Ixy',0,'мм⁴'),metric('Jp = Ix + Iy',Ix+Iy,'мм⁴'),metric('Wx = Ix / (h/2)',Ix/(h/2),'мм³'),metric('Wy = Iy / (b/2)',Iy/(w/2),'мм³'),metric('kx',Math.sqrt(Ix/A),'мм'),metric('ky',Math.sqrt(Iy/A),'мм')];
        out.formulas=[formula('A = b · h'),formula('Ix = b · h³ / 12;  Iy = h · b³ / 12'),formula('Ixy = 0;  Jp = Ix + Iy'),formula('Wx = Ix / (h/2);  Wy = Iy / (b/2)'),formula('kx = √(Ix/A);  ky = √(Iy/A)'),formula('∂Ix/∂b = h³/12;  ∂Ix/∂h = b h²/4'),formula('∂Iy/∂h = b³/12;  ∂Iy/∂b = 3 h b²/12','Локальная чувствительность к изменению размеров прямоугольника.')];
        out.svg=svgRect(w,h); out.exact=true; out.area=A; out.perimeter=2*(w+h); out.Ix=Ix; out.Iy=Iy; out.Ixy=0;
        out.notes.push('Моменты инерции приведены к центроидальным локальным осям прямоугольника. Для отверстия используйте отрицательный вклад и теорему Штейнера.');
      } else {
        out.metrics=[metric('Ширина',w,'мм'),metric('Высота',h,'мм')];
        out.formulas=[formula('A = b · h'),formula('Ix = b · h³ / 12'),formula('Iy = h · b³ / 12')];
        out.notes.push('Размеры не разрешены до чисел: проверь выражения параметров в исходном коде.');
        out.svg=svgRect(1,1);
      }
      return out;
    }
    if(op==='ellipse') {
      const a=nparam(node,['x_radius','xRadius','a'],0), b=nparam(node,['y_radius','yRadius','b'],1);
      out.kind='Эллиптический профиль';
      if(a>0 && b>0) {
        const A=Math.PI*a*b, Ix=Math.PI*a*Math.pow(b,3)/4, Iy=Math.PI*Math.pow(a,3)*b/4;
        out.metrics=[metric('Полуось a',a,'мм'),metric('Полуось b',b,'мм'),metric('Площадь A',A,'мм²'),metric('Периметр ≈',Math.PI*(3*(a+b)-Math.sqrt((3*a+b)*(a+3*b))),'мм','приближение Рамануджана'),metric('Ix',Ix,'мм⁴'),metric('Iy',Iy,'мм⁴'),metric('Ixy',0,'мм⁴'),metric('Jp',Ix+Iy,'мм⁴'),metric('Wx',Ix/b,'мм³'),metric('Wy',Iy/a,'мм³'),metric('kx',Math.sqrt(Ix/A),'мм'),metric('ky',Math.sqrt(Iy/A),'мм')];
        out.formulas=[formula('A = π a b'),formula('Ix = π a b³ / 4;  Iy = π a³ b / 4'),formula('Ixy = 0;  Jp = Ix + Iy'),formula('Wx = Ix / b;  Wy = Iy / a'),formula('kx = √(Ix/A);  ky = √(Iy/A)'),formula('∂Ix/∂a = π b³/4;  ∂Ix/∂b = 3π a b²/4'),formula('∂Iy/∂a = 3π a² b/4;  ∂Iy/∂b = π a³/4','Чувствительность главных центральных моментов к полуосям.')];
        out.svg=svgEllipse(a,b); out.exact=true; out.area=A; out.perimeter=Math.PI*(3*(a+b)-Math.sqrt((3*a+b)*(a+3*b))); out.Ix=Ix; out.Iy=Iy; out.Ixy=0; out.notes.push('Площадь и моменты инерции точные; периметр показан по приближению Рамануджана.');
        out.notes.push('Характеристики заданы по локальным главным осям эллипса.');
      } else {
        out.metrics=[metric('Полуось a',a,'мм'),metric('Полуось b',b,'мм')];
        out.formulas=[formula('A = π a b'),formula('Ix = π a b³ / 4'),formula('Iy = π a³ b / 4')];
        out.notes.push('Полуоси не удалось вычислить из выражений исходного кода.'); out.svg=svgEllipse(1,0.65);
      }
      return out;
    }
    if(op==='slot2d') {
      const L=nparam(node,['length','l'],0), W=nparam(node,['diameter','width','w'],1), angle=nparam(node,['angle'],2)??0;
      out.kind='Продолговатый паз (капсула)';
      if(L>0 && W>0 && L>=W) {
        const r=W/2,c=L-W,A=W*c+Math.PI*r*r,P=2*c+2*Math.PI*r;
        const Ix=c*Math.pow(W,3)/12+Math.PI*Math.pow(r,4)/4;
        const Iy=W*Math.pow(c,3)/12+Math.PI*Math.pow(r,4)/4+Math.PI*r*r*c*c/4;
        out.metrics=[metric('Полная длина L',L,'мм'),metric('Ширина W',W,'мм'),metric('Радиус торца r',r,'мм'),metric('Площадь A',A,'мм²'),metric('Периметр',P,'мм'),metric('Ix локальный',Ix,'мм⁴'),metric('Iy локальный',Iy,'мм⁴'),metric('Ixy локальный',0,'мм⁴'),metric('Jp',Ix+Iy,'мм⁴'),metric('Wx локальный',Ix/r,'мм³'),metric('Wy локальный',Iy/(L/2),'мм³'),metric('kx',Math.sqrt(Ix/A),'мм'),metric('ky',Math.sqrt(Iy/A),'мм'),metric('Угол',angle,'°')];
        out.formulas=[formula('A = W(L − W) + π(W/2)²'),formula('P = 2(L − W) + πW'),formula('Ix = (L−W)W³/12 + πr⁴/4'),formula('Iy = W(L−W)³/12 + πr⁴/4 + πr²(L−W)²/4'),formula('Jp = Ix + Iy','Моменты приведены к локальным осям паза до поворота.')];
        out.notes.push('Моменты рассчитаны для идеального капсульного контура и локальных осей. Поворот angle меняет компоненты Ix, Iy и Ixy в глобальной системе координат.');
        out.svg=svgSlot(L,W); out.exact=true; out.area=A; out.perimeter=P; out.Ix=Ix; out.Iy=Iy; out.Ixy=0;
      } else {
        out.metrics=[metric('Длина',L,'мм'),metric('Ширина',W,'мм'),metric('Угол',angle,'°')];
        out.formulas=[formula('A = W(L − W) + π(W/2)²')]; out.svg=svgSlot(2,1);
      }
      return out;
    }
    if(op==='polygon') {
      const sides=nparam(node,['nSides','sides'],0), diameter=nparam(node,['diameter'],1);
      const circumscribed=String(param(node,['circumscribed'],2)??'false').toLowerCase()==='true';
      out.kind='Правильный многоугольник CadQuery';
      if(sides!=null && Number.isInteger(sides) && sides>=3 && sides<=360 && diameter>0) {
        const apothem=diameter/2, R=circumscribed?apothem/Math.cos(Math.PI/sides):apothem;
        const A=sides*R*R*Math.sin(2*Math.PI/sides)/2;
        const P=2*sides*R*Math.sin(Math.PI/sides);
        const J=sides*Math.pow(R,4)*Math.sin(2*Math.PI/sides)*(2+Math.cos(2*Math.PI/sides))/12;
        const I=J/2, points=Array.from({length:sides},(_,i)=>[R*Math.cos(2*Math.PI*i/sides),R*Math.sin(2*Math.PI*i/sides)]);
        out.metrics=[metric('Число сторон n',sides,'шт'),metric(circumscribed?'Диаметр вписанной окружности':'Диаметр описанной окружности',diameter,'мм'),metric('Радиус R вершин',R,'мм'),metric('Апофема',R*Math.cos(Math.PI/sides),'мм'),metric('Площадь A',A,'мм²'),metric('Периметр P',P,'мм'),metric('Ix = Iy',I,'мм⁴'),metric('Ixy',0,'мм⁴'),metric('Полярный момент Jp',J,'мм⁴'),metric('Радиус инерции k',Math.sqrt(I/A),'мм')];
        out.formulas=[formula('A = n R² sin(2π/n) / 2'),formula('P = 2 n R sin(π/n)'),formula('Jp = n R⁴ sin(2π/n)(2 + cos(2π/n)) / 12'),formula('Ix = Iy = Jp / 2;  Ixy = 0')];
        out.notes.push(circumscribed?'Для circumscribed=True задан диаметр вписанной окружности; радиус вершин вычислен через апофему.':'Для circumscribed=False задан диаметр описанной окружности; вершины лежат на окружности радиуса D/2.');
        out.svg=svgPolygon(points); out.exact=true; out.area=A; out.perimeter=P; out.Ix=I; out.Iy=I; out.Ixy=0;
      } else {
        out.metrics=[metric('Число сторон n',sides,'шт'),metric('Диаметр',diameter,'мм')];
        out.formulas=[formula('A = n R² sin(2π/n) / 2'),formula('Ix = Iy = Jp / 2')];
        out.notes.push('Для правильного многоугольника нужны числовые nSides ≥ 3 и diameter.');
      }
      return out;
    }
    if(op==='polyline') {
      const points=extractPoints((raw.args||[]).join(' '));
      out.kind='Ломаная / контур из отрезков';
      if(points.length>=3) {
        const p=polygonMetrics(points);
        if(p) {
          out.metrics=[metric('Вершин',points.length,'шт'),metric('Площадь A',p.area,'мм²'),metric('Периметр',p.perimeter,'мм'),metric('Центроид x̄',p.cx,'мм'),metric('Центроид ȳ',p.cy,'мм'),metric('Ix',p.Ix,'мм⁴'),metric('Iy',p.Iy,'мм⁴'),metric('Ixy',p.Ixy,'мм⁴'),metric('Jp',p.Ix+p.Iy,'мм⁴'),metric('Главный I₁',p.I1,'мм⁴'),metric('Главный I₂',p.I2,'мм⁴'),metric('Угол главных осей',p.theta*180/Math.PI,'°'),metric('Минимальный Wx',p.Wx,'мм³'),metric('Минимальный Wy',p.Wy,'мм³'),metric('kx',Math.sqrt(p.Ix/p.area),'мм'),metric('ky',Math.sqrt(p.Iy/p.area),'мм')];
          out.formulas=[formula('A = ½ Σ(xᵢ yᵢ₊₁ − xᵢ₊₁ yᵢ)'),formula('Ix = ∫(y − ȳ)² dA;  Iy = ∫(x − x̄)² dA'),formula('Ixy = ∫(x − x̄)(y − ȳ) dA'),formula('I₁,₂ = (Ix+Iy)/2 ± √(((Ix−Iy)/2)² + Ixy²)'),formula('θp = ½ atan2(2Ixy, Iy−Ix)'),formula('Wx = Ix / ymax;  Wy = Iy / xmax')];
          out.notes.push('Параметры рассчитаны по формуле Гаусса (shoelace) для замкнутого многоугольника из буквальных координат. Если контур не замкнут в CadQuery, эти значения не описывают площадь реального профиля.');
          out.svg=svgPolygon(points); out.exact=true; out.area=p.area; out.perimeter=p.perimeter; out.Ix=p.Ix; out.Iy=p.Iy; out.Ixy=p.Ixy;
        }
      }
      if(!out.metrics.length) {
        out.metrics=[metric('Координаты',null,'','не распознаны как буквальный список точек')];
        out.formulas=[formula('A = ½ Σ(xᵢyᵢ₊₁ − xᵢ₊₁yᵢ)'),formula('Ix, Iy — интегралы по области')];
        out.notes.push('Для вычисления нужны числовые координаты вершин и замкнутый контур.'); out.svg=svgPolygon([[0,0],[1,0],[.7,.8],[0,.6]]);
      }
      return out;
    }
    if(op==='close') {
      const upstream=upstreamProfileInfo(node);
      const source=upstream.profiles.find(p=>p.operation==='polyline' || p.operation==='polygon');
      if(source) {
        const inherited=profileMath(source);
        inherited.kind='Замкнутый многоугольный профиль';
        inherited.notes.unshift('Геометрия унаследована от предыдущего polyline/polygon через close().');
        return inherited;
      }
      out.kind='Замыкание текущего контура';
      out.formulas=[formula('Γзамкнутый = Γисходный + отрезок (Pпоследняя → Pпервая)')];
      out.notes.push('Предшествующий контур не распознан как буквальный многоугольник.');
      return out;
    }
    if(op==='extrude') {
      const h=nparam(node,['until'],0)??numericExpression(param(node,['distance','length'],0));
      const both=String(param(node,['both'],3)??'false').toLowerCase()==='true';
      const totalH=h==null?null:h*(both?2:1);
      const upstream=upstreamProfileInfo(node);
      out.kind='Линейное выдавливание профиля';
      out.metrics=[metric('Заданная длина',h,'мм'),metric('Полная длина',totalH,'мм'),metric('Число направлений',both?2:1,'стороны')];
      out.formulas=[formula('V = Aпрофиля · h'),formula('Aповерхности = 2A + P · h','Для прямой призмы с одним замкнутым контуром без скруглений.')];
      if(upstream.profiles.length===1) {
        const source=upstream.profiles[0], p=profileMath(source);
        const closed=['circle','rect','ellipse','slot2D','polygon'].includes(source.operation) || (source.operation==='polyline' && upstream.hasClose);
        if(closed && p.area!=null && totalH!=null) {
          out.metrics.push(metric('Профиль A',p.area,'мм²'),metric('Периметр профиля P',p.perimeter,'мм'));
          out.metrics.push(metric('Объём призмы V',p.area*totalH,'мм³','аналитическая оценка до булевых операций'));
          if(p.perimeter!=null) out.metrics.push(metric('Боковая поверхность',p.perimeter*totalH,'мм²'));
          out.notes.push(`Параметры профиля взяты из ${source.operation}() в строке ${source.line}. Аналитическая призма соответствует одному замкнутому контуру; скругления и последующие boolean-операции не учитываются.`);
          out.area=p.area; out.perimeter=p.perimeter; out.volume=p.area*totalH;
        } else {
          out.notes.push('Входной профиль найден, но его замкнутость или числовая площадь не подтверждены. Объём по формуле не вычислялся.');
        }
      } else if(upstream.profiles.length>1) {
        out.metrics.push(metric('Контуры в цепочке',upstream.profiles.length,'шт'));
        out.notes.push('В цепочке найдено несколько профилей. Их вложенность, отверстия и ориентация контуров требуют анализа всего эскиза; суммировать площади автоматически небезопасно.');
      } else {
        out.notes.push('Исходный профиль не удалось однозначно связать с этой операцией. Перейди к узлу эскиза; реальный объём итогового тела доступен из B-Rep после построения модели.');
      }
      return out;
    }
    if(['cut','cutblind','cutthruall'].includes(op)) {
      out.kind='Булева разность — удаление материала';
      const depth=op==='cutblind'?nparam(node,['until','depth'],0):null;
      out.metrics=[metric('Операция',null,'',op),metric('Глубина',depth,'мм')];
      out.formulas=[formula('Sрезультат = Sоснование \ Sинструмент'),formula('Vрезультат = Vоснование − Vпересечение'),formula('ΔV = −Vудалённого материала')];
      out.notes.push('Объём пересечения зависит от фактической 3D-геометрии инструмента и тела. Его нельзя достоверно получить только из строки cut(); смотри B-Rep-метрики после построения модели.');
      return out;
    }
    if(['union','fuse','combine','intersect','common'].includes(op)) {
      out.kind='Булева операция над телами';
      out.formulas=[formula('A ∪ B — объединение'),formula('A ∩ B — пересечение'),formula('V(A ∪ B) = V(A) + V(B) − V(A ∩ B)')];
      out.notes.push('Численные характеристики зависят от геометрии пересечения и вычисляются по фактическому B-Rep.');
      return out;
    }
    if(['fillet','chamfer'].includes(op)) {
      const size=nparam(node,['radius','length','distance'],0);
      out.kind=op==='fillet'?'Скругление рёбер':'Фаска';
      out.metrics=[metric(op==='fillet'?'Радиус R':'Размер фаски',size,'мм')];
      out.formulas=[formula(op==='fillet'?'R — радиус дуги сопряжения':'d — размер фаски по выбранным рёбрам')];
      out.notes.push('Изменение площади поверхности, объёма и локальных радиусов кривизны зависит от выбранных B-Rep-рёбер.');
      return out;
    }
    if(['translate','rotate','mirror','scale','moved','located'].includes(op)) {
      out.kind='Преобразование координат';
      out.formulas=[formula('p′ = T · p','Однородные координаты: p = [x, y, z, 1]ᵀ.'),formula('RᵀR = I, det(R) = 1','Для чистого вращения без масштаба.')];
      out.notes.push('Исходные координаты и аргументы преобразования приведены в параметрах вызова. Полная матрица зависит от оси, центра и угла.');
      return out;
    }
    if(node.category==='profile') {
      out.kind='Геометрический элемент профиля';
      out.formulas=[formula('Площадь A = ∫∫ dA'),formula('Ix = ∫∫ y² dA'),formula('Iy = ∫∫ x² dA'),formula('Ixy = ∫∫ xy dA')];
      out.notes.push('Для точного интегрирования требуется полный замкнутый контур. Здесь доступны только параметры, распознанные из текущего вызова.');
      return out;
    }
    out.kind=node.description || node.category || 'Узел исходного кода';
    out.formulas=[formula('Геометрические характеристики определяются семантикой операции.')];
    out.notes.push('Для этого узла пока нет специализированной аналитической модели. Параметры исходного вызова и связи показаны ниже.');
    return out;
  }

  function extractPoints(text) {
    const match=String(text||'').match(/\[\s*\[[\s\S]*?\]\s*\]/);
    if(!match) return [];
    const pairs=[...match[0].matchAll(/\[\s*(-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*,\s*(-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*\]/gi)];
    return pairs.map(p=>[Number(p[1]),Number(p[2])]).filter(p=>p.every(Number.isFinite));
  }
  function polygonMetrics(points) {
    if(points.length<3) return null;
    let twiceA=0,cx6=0,cy6=0,ix12=0,iy12=0,ixy24=0,per=0;
    for(let i=0;i<points.length;i++) {
      const [x0,y0]=points[i], [x1,y1]=points[(i+1)%points.length], c=x0*y1-x1*y0;
      twiceA+=c; cx6+=(x0+x1)*c; cy6+=(y0+y1)*c;
      ix12+=(y0*y0+y0*y1+y1*y1)*c;
      iy12+=(x0*x0+x0*x1+x1*x1)*c;
      ixy24+=(2*x0*y0+x0*y1+x1*y0+2*x1*y1)*c;
      per+=Math.hypot(x1-x0,y1-y0);
    }
    if(Math.abs(twiceA)<1e-12) return null;
    const sign=Math.sign(twiceA), A=Math.abs(twiceA)/2, cx=cx6/(3*twiceA), cy=cy6/(3*twiceA);
    const Ixo=ix12*sign/12, Iyo=iy12*sign/12, Ixyo=ixy24*sign/24;
    const Ix=Ixo-A*cy*cy, Iy=Iyo-A*cx*cx, Ixy=Ixyo-A*cx*cy;
    const mean=(Ix+Iy)/2, rad=Math.sqrt(Math.pow((Ix-Iy)/2,2)+Ixy*Ixy);
    const ymax=Math.max(...points.map(p=>Math.abs(p[1]-cy))), xmax=Math.max(...points.map(p=>Math.abs(p[0]-cx)));
    return {area:A,cx,cy,perimeter:per,Ix,Iy,Ixy,I1:mean+rad,I2:mean-rad,theta:.5*Math.atan2(2*Ixy,Iy-Ix),Wx:ymax?Ix/ymax:null,Wy:xmax?Iy/xmax:null};
  }
  function svgCircle(r) {
    return `<svg class="shape-sketch" viewBox="0 0 220 145" role="img" aria-label="Схема окружности"><line class="axis" x1="20" y1="72" x2="200" y2="72"/><line class="axis" x1="110" y1="12" x2="110" y2="132"/><circle class="shape" cx="110" cy="72" r="43"/><path class="dim" d="M110 72 L153 72 M148 67 L153 72 L148 77"/><circle cx="110" cy="72" r="2" fill="#74d6d4"/><text x="128" y="64">r = ${esc(fmt(r,3))}</text><text x="183" y="87">x</text><text x="116" y="17">y</text></svg>`;
  }
  function svgRect(w,h) {
    const ratio=w/h, rw=ratio>=1?110:Math.max(38,110*ratio), rh=ratio>=1?Math.max(38,110/ratio):110;
    const x=110-rw/2,y=72-rh/2;
    return `<svg class="shape-sketch" viewBox="0 0 220 145" role="img" aria-label="Схема прямоугольника"><line class="axis" x1="20" y1="72" x2="200" y2="72"/><line class="axis" x1="110" y1="10" x2="110" y2="134"/><rect class="shape" x="${x}" y="${y}" width="${rw}" height="${rh}" rx="1"/><path class="dim" d="M${x} ${y-8} V${y-13} H${x+rw} V${y-8} M${x-8} ${y} H${x-13} V${y+rh} H${x-8}"/><text x="110" y="${Math.max(9,y-18)}" text-anchor="middle">b = ${esc(fmt(w,2))} мм</text><text x="${Math.max(4,x-18)}" y="${y+rh/2}" text-anchor="middle">h</text></svg>`;
  }
  function svgEllipse(a,b) {
    const max=Math.max(a,b),rx=55*a/max,ry=55*b/max;
    return `<svg class="shape-sketch" viewBox="0 0 220 145" role="img" aria-label="Схема эллипса"><line class="axis" x1="20" y1="72" x2="200" y2="72"/><line class="axis" x1="110" y1="10" x2="110" y2="134"/><ellipse class="shape" cx="110" cy="72" rx="${rx}" ry="${ry}"/><path class="dim" d="M110 72 H${110+rx} M${110+rx-5} 67 L${110+rx} 72 L${110+rx-5} 77 M110 72 V${72-ry}"/><text x="${110+rx/2}" y="64">a</text><text x="116" y="${72-ry/2}">b</text></svg>`;
  }
  function svgSlot(L,W) {
    const scale=92/Math.max(L,W), len=L*scale, wid=W*scale, x=110-len/2, y=72-wid/2, r=wid/2;
    return `<svg class="shape-sketch" viewBox="0 0 220 145" role="img" aria-label="Схема паза"><line class="axis" x1="15" y1="72" x2="205" y2="72"/><rect class="shape" x="${x+r}" y="${y}" width="${Math.max(0,len-wid)}" height="${wid}"/><circle class="shape" cx="${x+r}" cy="72" r="${r}"/><circle class="shape" cx="${x+len-r}" cy="72" r="${r}"/><path class="dim" d="M${x} ${y-8} V${y-13} H${x+len} V${y-8}"/><text x="110" y="${y-18}" text-anchor="middle">L = ${esc(fmt(L,2))}</text><text x="${x+len+4}" y="76">W</text></svg>`;
  }
  function svgPolygon(points) {
    const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]),minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys),sx=135/(maxX-minX||1),sy=100/(maxY-minY||1),s=Math.min(sx,sy);
    const pts=points.map(([x,y])=>`${110+(x-(minX+maxX)/2)*s},${72-(y-(minY+maxY)/2)*s}`).join(' ');
    return `<svg class="shape-sketch" viewBox="0 0 220 145" role="img" aria-label="Схема многоугольного контура"><line class="axis" x1="15" y1="72" x2="205" y2="72"/><line class="axis" x1="110" y1="10" x2="110" y2="134"/><polygon class="shape" points="${pts}"/>${points.map(([x,y])=>`<circle cx="${110+(x-(minX+maxX)/2)*s}" cy="${72-(y-(minY+maxY)/2)*s}" r="2" fill="#72d9d3"/>`).join('')}</svg>`;
  }

  const editableProfileSpecs = {
    circle: [{index:0,label:'Радиус',unit:'мм'}],
    rect: [{index:0,label:'Ширина',unit:'мм'},{index:1,label:'Высота',unit:'мм'}],
    ellipse: [{index:0,label:'Полуось X',unit:'мм'},{index:1,label:'Полуось Y',unit:'мм'}],
    slot2D: [{index:0,label:'Полная длина паза',unit:'мм'},{index:1,label:'Ширина паза',unit:'мм'}],
    hole: [{index:0,label:'Диаметр отверстия',unit:'мм'},{index:1,label:'Глубина отверстия',unit:'мм'}],
    cboreHole: [{index:0,label:'Диаметр отверстия',unit:'мм'},{index:1,label:'Диаметр цековки',unit:'мм'},{index:2,label:'Глубина цековки',unit:'мм'},{index:3,label:'Глубина отверстия',unit:'мм'}],
    cskHole: [{index:0,label:'Диаметр отверстия',unit:'мм'},{index:1,label:'Диаметр зенковки',unit:'мм'},{index:2,label:'Угол зенковки',unit:'°'},{index:3,label:'Глубина отверстия',unit:'мм'}]
  };
  function isNumericLiteral(text) {
    return typeof text==='string' && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(text.trim());
  }
  function editableFields(node) {
    if(!node || !node.recognized_profile) return [];
    const spec=editableProfileSpecs[node.operation]||[];
    return spec.filter(item=>item.index<(node.arguments||[]).length && isNumericLiteral(String(node.arguments[item.index]).trim()))
      .map(item=>({...item,value:Number(String(node.arguments[item.index]).trim())}));
  }
  function renderFeatureEditor(node, origin='tree') {
    const fields=editableFields(node);
    if(!fields.length) return '';
    return `<section class="feature-editor" data-edit-node="${esc(node.id)}" data-edit-origin="${esc(origin)}">
      <div class="feature-editor-head"><span class="feature-editor-icon">↗</span><div><strong>Изменить параметр профиля</strong><small>Редактируется исходная параметризация, затем модель нужно перестроить</small></div></div>
      <div class="feature-edit-fields">${fields.map(field=>`<label>${esc(field.label)}<span><input type="number" step="any" min="0.001" max="100000" value="${esc(field.value)}" data-feature-param-index="${field.index}"><i>${esc(field.unit)}</i></span></label>`).join('')}</div>
      <button type="button" class="button button-edit-feature" data-apply-feature-edit="${esc(node.id)}">Применить изменения к модели</button>
      <p class="math-note">Это меняет исходный профиль и перестраивает всю деталь. Отдельная грань B-Rep не деформируется изолированно.</p>
    </section>`;
  }
  function profilesMatchingFace(face) {
    if(!face || !graph) return [];
    const surface=face.surface_parameters||{};
    const surfaceType=String(surface.analytic_type||face.surface_type||'').toLowerCase();
    // Only cylindrical surfaces are compared with circle / drilled-hole radii.
    // A sphere, torus or unrelated analytic surface must never look editable
    // merely because its radius happens to have the same number.
    if(!surfaceType.includes('cylinder')) return [];
    const radius=surface.radius_mm ?? face.radius_mm;
    if(radius==null || !Number.isFinite(Number(radius))) return [];
    const candidates=[];
    for(const node of graph.nodes) {
      if(node.kind!=='operation' || !node.recognized_profile) continue;
      const args=node.arguments||[];
      let possibleRadii=[];
      if(node.operation==='circle') {
        const value=numericExpression(args[0]); if(value!=null) possibleRadii.push(value);
      } else if(node.operation==='hole') {
        const value=numericExpression(args[0]); if(value!=null) possibleRadii.push(value/2);
      } else if(node.operation==='cboreHole' || node.operation==='cskHole') {
        for(const argumentIndex of [0,1]) {
          const value=numericExpression(args[argumentIndex]);
          if(value!=null) possibleRadii.push(value/2);
        }
      }
      if(possibleRadii.some(value=>Math.abs(value-Number(radius))<=Math.max(1e-3,Number(radius)*1e-4))) candidates.push(node);
    }
    return candidates;
  }
  function disposeFaceMiniPreview() {
    if(!faceMiniState) return;
    faceMiniState.observer?.disconnect();
    if(faceMiniState.mesh){
      faceMiniState.scene.remove(faceMiniState.mesh);
      faceMiniState.mesh.geometry?.dispose?.();
      faceMiniState.mesh.material?.dispose?.();
    }
    faceMiniState.renderer?.dispose?.();
    faceMiniState.renderer?.forceContextLoss?.();
    faceMiniState.renderer?.domElement?.remove?.();
    faceMiniState=null;
  }
  function suspendFaceMiniPreview() {
    if(!faceMiniState) return;
    faceMiniState.observer?.disconnect();
    faceMiniState.observer=null;
    faceMiniState.renderer?.domElement?.remove?.();
  }
  function renderFaceMiniPreview(index) {
    const container=$('selectedFacePreview');
    const source=faceMeshObjects.find(mesh=>mesh.userData.faceIndex===index);
    if(!container || !source || !threeState?.THREE){
      if(container) container.innerHTML='<span class="mini-preview-empty">Изолированный B-Rep-просмотр недоступен для этой грани.</span>';
      return;
    }
    const THREE=threeState.THREE;
    if(!faceMiniState){
      const scene=new THREE.Scene();scene.background=new THREE.Color(0x0b1722);
      const camera=new THREE.PerspectiveCamera(36,1,.001,1e7);camera.up.set(0,0,1);
      const renderer=new THREE.WebGLRenderer({antialias:true,alpha:false});
      renderer.setPixelRatio(Math.min(window.devicePixelRatio||1,1.5));
      renderer.outputColorSpace=THREE.SRGBColorSpace;
      renderer.toneMapping=THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure=1.1;
      scene.add(new THREE.HemisphereLight(0xd8efff,0x263645,2.1));
      const key=new THREE.DirectionalLight(0xffffff,2.6);key.position.set(3,-4,5);scene.add(key);
      const fill=new THREE.DirectionalLight(0x6bbbc7,1.0);fill.position.set(-3,2,-1);scene.add(fill);
      faceMiniState={THREE,scene,camera,renderer,mesh:null,observer:null};
    }
    container.innerHTML='';
    container.appendChild(faceMiniState.renderer.domElement);
    if(faceMiniState.mesh){
      faceMiniState.scene.remove(faceMiniState.mesh);
      faceMiniState.mesh.geometry.dispose();faceMiniState.mesh.material.dispose();
    }
    const geometry=source.geometry.clone();
    geometry.computeBoundingBox();geometry.computeBoundingSphere();geometry.computeVertexNormals();
    const center=geometry.boundingBox.getCenter(new THREE.Vector3());
    geometry.translate(-center.x,-center.y,-center.z);
    geometry.computeBoundingSphere();
    const material=new THREE.MeshStandardMaterial({color:0xf0bd69,metalness:.18,roughness:.48,side:THREE.DoubleSide});
    const mesh=new THREE.Mesh(geometry,material);
    faceMiniState.mesh=mesh;faceMiniState.scene.add(mesh);
    const radius=Math.max(geometry.boundingSphere?.radius||1,.01);
    const face=(topologyData?.faces||[]).find(item=>item.index===index);
    const normal=face?.normal_at_center||[1,1,1];
    const direction=new THREE.Vector3(Number(normal[0])||0,Number(normal[1])||0,Number(normal[2])||0);
    if(direction.lengthSq()<1e-8) direction.set(1,1,1);
    direction.normalize();
    faceMiniState.camera.up.set(0,0,1);
    if(Math.abs(direction.dot(faceMiniState.camera.up))>.96) faceMiniState.camera.up.set(0,1,0);
    faceMiniState.camera.position.copy(direction.multiplyScalar(radius*3.2));
    faceMiniState.camera.lookAt(0,0,0);
    faceMiniState.camera.near=Math.max(radius/10000,.001);faceMiniState.camera.far=radius*30;
    faceMiniState.camera.updateProjectionMatrix();
    const resize=()=>{
      if(!faceMiniState) return;
      const width=Math.max(container.clientWidth,1),height=Math.max(container.clientHeight,1);
      faceMiniState.camera.aspect=width/height;faceMiniState.camera.updateProjectionMatrix();
      faceMiniState.renderer.setSize(width,height,false);faceMiniState.renderer.render(faceMiniState.scene,faceMiniState.camera);
    };
    faceMiniState.observer?.disconnect();
    faceMiniState.observer=new ResizeObserver(resize);faceMiniState.observer.observe(container);
    resize();
  }

  function selectFaceForInspector(index, pin=false) {
    const face=(topologyData?.faces||[]).find(item=>item.index===index);
    if(!face) return;
    if(pin) {
      pinnedFaceIndex=index;
      selectedId=null;
      previewNodeId=null;
      setTreeSelection(null);
    }
    const sp=face.surface_parameters||{};
    const radius=sp.radius_mm??face.radius_mm;
    const surfaceType=String(sp.analytic_type||face.surface_type||'').toLowerCase();
    const metrics=[
      metric('Тип поверхности',null,'',sp.analytic_type||face.surface_type),
      metric('Площадь',face.area_mm2,'мм²'),
      metric('Радиус',radius,'мм'),
      metric('Большой радиус',sp.major_radius_mm,'мм'),
      metric('Малый радиус',sp.minor_radius_mm,'мм'),
      metric('Опорный радиус конуса',sp.reference_radius_mm,'мм'),
      metric('Угол полураствора конуса',sp.semi_angle_rad,'рад'),
      metric('Центр поверхности',null,'',vectorText(face.center_mm)),
      metric('Нормаль в центре',null,'',vectorText(face.normal_at_center,'')),
      metric('Ось: начало',null,'',vectorText(sp.axis?.origin_mm)),
      metric('Ось: направление',null,'',vectorText(sp.axis?.direction,'')),
      metric('Габариты X × Y × Z',null,'',face.bounds_mm?`${fmt(face.bounds_mm.x)} × ${fmt(face.bounds_mm.y)} × ${fmt(face.bounds_mm.z)} мм`:'—')
    ];
    if(radius>0 && surfaceType.includes('cylinder')){
      metrics.push(metric('Главная кривизна κ₁',1/radius,'мм⁻¹'));
      metrics.push(metric('Главная кривизна κ₂',0,'мм⁻¹'));
      metrics.push(metric('Гауссова кривизна K',0,'мм⁻²'));
      metrics.push(metric('Средняя кривизна |H|',1/(2*radius),'мм⁻¹'));
    } else if(radius>0 && surfaceType.includes('sphere')){
      metrics.push(metric('Главная кривизна κ₁',1/radius,'мм⁻¹'));
      metrics.push(metric('Главная кривизна κ₂',1/radius,'мм⁻¹'));
      metrics.push(metric('Гауссова кривизна K',1/(radius*radius),'мм⁻²'));
      metrics.push(metric('Средняя кривизна |H|',1/radius,'мм⁻¹'));
    } else if(surfaceType.includes('plane')){
      metrics.push(metric('Главные кривизны κ₁ / κ₂',0,'мм⁻¹'));
      metrics.push(metric('Гауссова кривизна K',0,'мм⁻²'));
      metrics.push(metric('Средняя кривизна H',0,'мм⁻¹'));
    }
    const candidates=profilesMatchingFace(face);
    const linked=candidates.length===1?candidates[0]:null;
    const linkPanel=linked
      ? `<div class="face-link-card"><div class="face-link-state">ВЕРОЯТНАЯ СВЯЗЬ С ПРОФИЛЕМ</div><strong>${esc(treeNodeLabel(linked))}</strong><small>Совпадение по радиусу поверхности и параметра профиля. Это кандидат на связь, а не доказанная история построения B-Rep.</small><button type="button" class="dep-link" data-node-id="${esc(linked.id)}">Открыть операцию в дереве ↗</button>${renderFeatureEditor(linked,'face')}</div>`
      : `<div class="face-link-card face-link-muted"><strong>Параметрическая связь не установлена</strong><small>${candidates.length>1?'Найдено несколько профилей с таким радиусом. Выбери точную операцию в дереве.':'Для этой поверхности не найден однозначный распознанный профиль.'} Измерения ниже относятся к реальной грани OpenCascade.</small></div>`;
    const formulaHtml=/cylinder/i.test(face.surface_type||'')
      ? formula('dist(P, ℓ) = R','Цилиндрическая поверхность с фактическим радиусом и осью OpenCascade.')
      : /plane/i.test(face.surface_type||'')
        ? formula('n · (P − P₀) = 0','Плоскость задаётся точкой P₀ и нормалью n.')
        : formula('A = ∫∫ dA','Площадь поверхности вычислена по B-Rep.')
    $('selectedId').textContent=`Face #${index} · ${face.surface_type||'Surface'}${pin?' · закреплено':' · наведение'}`;
    $('details').className='details';
    $('details').innerHTML=`<div class="detail-block face-selection-head"><div><span class="pill">OpenCascade B-Rep</span><span class="pill">FACE ${index}</span><strong>${esc(face.surface_type||'Surface')}</strong><p class="math-note">Выбрана реальная грань итоговой геометрии, а не узел AST.</p></div><button type="button" class="face-clear-button" id="clearFaceSelection">Снять выбор</button></div>
      <div class="detail-block face-mini-block"><div class="face-mini-head"><h3>Выбранная грань отдельно</h3><span>ISOLATED B-REP</span></div><div id="selectedFacePreview" class="selected-face-preview"><span class="mini-preview-empty">Подготавливаю изолированный вид поверхности…</span></div><p class="math-note">Показана только выбранная B-Rep-грань. Это геометрическая поверхность без объёма материала.</p></div>
      <div class="detail-block"><h3>Геометрические параметры грани</h3>${cardGrid(metrics)}</div>
      <div class="detail-block"><h3>Геометрическое описание</h3>${formulaHtml}</div>${linkPanel}
      <div class="detail-block"><h3>Достоверность</h3><p class="math-note">Индекс соответствует текущему B-Rep. После перестроения топология может перенумероваться. Радиус, площадь, центр и нормаль прочитаны из OpenCascade.</p></div>`;
    renderFaceMiniPreview(index);
    refreshFaceAppearance();
  }
  function refreshFaceAppearance() {
    for(const mesh of faceMeshObjects) {
      const index=mesh.userData.faceIndex;
      const selected=index===pinnedFaceIndex;
      const hovered=index===hoverFaceIndex;
      mesh.material.color.setHex(selected?0xf0bd69:hovered?0x67d9d0:0x8dbbd1);
      mesh.material.emissive.setHex(selected?0x654017:hovered?0x123f3d:0x000000);
      mesh.material.emissiveIntensity=selected?0.48:hovered?0.35:0;
    }
  }
  function faceAtPointer(event) {
    if(!threeState?.faceMeshes?.length) return null;
    const rect=threeState.renderer.domElement.getBoundingClientRect();
    const pointer=new threeState.THREE.Vector2(
      ((event.clientX-rect.left)/rect.width)*2-1,
      -((event.clientY-rect.top)/rect.height)*2+1
    );
    threeState.group.updateMatrixWorld(true);
    threeState.raycaster.setFromCamera(pointer,threeState.camera);
    const hits=threeState.raycaster.intersectObjects(threeState.faceMeshes,false);
    return hits.length?hits[0].object.userData.faceIndex:null;
  }
  function showFaceTooltip(event,index) {
    const face=(topologyData?.faces||[]).find(item=>item.index===index);
    const tip=$('faceHoverInfo');
    if(!face || !tip) return;
    const stage=$('viewportStage')||$('viewport').parentElement;
    const rect=stage.getBoundingClientRect();
    tip.style.left=`${Math.max(12,Math.min(event.clientX-rect.left+14,rect.width-220))}px`;
    tip.style.top=`${Math.max(12,Math.min(event.clientY-rect.top+14,rect.height-70))}px`;
    tip.innerHTML=`<b>FACE #${index}</b><span>${esc(face.surface_type||'Surface')} · ${fmt(face.area_mm2)} мм²</span>${face.radius_mm!=null?`<small>R ${fmt(face.radius_mm)} мм</small>`:''}`;
    tip.classList.remove('hidden');
  }
  function hideFaceTooltip(){ $('faceHoverInfo')?.classList.add('hidden'); }

  function renderMath(node) {
    const math=profileMath(node);
    const pills=`<span class="pill ${node.category==='profile'?'profile':''}">${esc(node.category)}</span><span class="pill">${esc(node.kind)}</span>${node.recognized_cut_feature?'<span class="pill operation">cut feature</span>':''}`;
    const identity=`<div class="detail-block"><div class="detail-main"><strong>${esc(node.label||node.operation||node.kind)}</strong><span class="pill">L${Number(node.line)||1}</span></div><div class="detail-sub">${esc(math.kind)} · ${esc(node.description||node.call_path||node.operation||'')}</div><div style="margin-top:7px">${pills}</div></div>`;
    const sketch=math.svg?`<div class="detail-block"><h3>Геометрическая схема</h3>${math.svg}<p class="math-note">Схема профиля по распознанным параметрам. Она не подменяет точную подсветку грани/ребра OpenCascade.</p></div>`:'';
    const metrics=math.metrics.length?`<div class="detail-block"><h3>Расчётные параметры</h3>${cardGrid(math.metrics)}</div>`:'';
    const formulas=math.formulas.length?`<div class="detail-block"><h3>Математическая модель</h3>${math.formulas.join('')}</div>`:'';
    const params=(node.arguments?.length||node.keywords?.length)?`<div class="detail-block"><h3>Исходные параметры вызова</h3><div class="raw-params">${esc([...(node.arguments||[]),...(node.keywords||[])].join('\n'))}</div></div>`:'';
    const notes=math.notes.length?`<div class="detail-block"><h3>Интерпретация и ограничения</h3>${math.notes.map(x=>`<p class="math-note">${esc(x)}</p>`).join('')}</div>`:'';
    const feature=node.cut_feature?`<div class="detail-block"><h3>Распознанная операция выреза</h3><div class="raw-params">${esc(`${node.cut_feature.operation} · плоскость ${node.cut_feature.plane} · сечение ${node.cut_feature.section_axis}\nТипы профилей: ${(node.cut_feature.profile_types||[]).join(', ')}\nЦепочка: ${(node.cut_feature.variable_chain||[]).join(' → ')}`)}</div></div>`:'';
    const code=`<div class="detail-block"><h3>Фрагмент исходного кода</h3><pre class="source-fragment">${esc(node.snippet||'Нет фрагмента кода')}</pre></div>`;
    const deps=`<div class="detail-block"><h3>Входящие связи</h3>${renderDependencies(node.id,'in')}</div><div class="detail-block"><h3>Зависимые элементы</h3>${renderDependencies(node.id,'out')}</div>`;
    const editor=renderFeatureEditor(node,'tree');
    return {html:identity+sketch+metrics+formulas+params+notes+feature+editor+code+deps,math};
  }

  function showDetails(nodeId, pin=false) {
    const node=nodeById.get(nodeId); if(!node) return;
    suspendFaceMiniPreview();
    previewNodeId=nodeId;
    if(pin) { selectedId=nodeId; pinnedFaceIndex=null; }
    $('selectedId').textContent=`${treeNodeLabel(node)} · строка ${node.line}${pin?' · закреплено':' · предварительный просмотр'}`;
    $('details').className='details';
    $('details').innerHTML=renderMath(node).html;
    setTreeSelection(selectedId);
    $('tree').querySelectorAll('.tree-node').forEach(button=>button.classList.toggle('previewing',button.dataset.nodeId===previewNodeId));
  }
  function restorePinnedDetails() {
    if(pinnedFaceIndex!=null) selectFaceForInspector(pinnedFaceIndex,true);
    else if(selectedId) showDetails(selectedId,true);
    else {
      previewNodeId=null;
      $('selectedId').textContent='Выбери элемент дерева';
      $('details').className='details empty';
      $('details').innerHTML='<div class="inspector-welcome-icon">∑</div><strong>Выбери элемент конструкции</strong><p>Здесь появятся исходные параметры, уравнения, моменты инерции, чувствительность к размерам и связи выбранной операции.</p><div class="welcome-hint">НАВЕДИ НА УЗЕЛ СЛЕВА</div>';
      setTreeSelection(null);
    }
  }

  function renderCoverage(data) {
    const c=data.coverage||{},s=data.summary||{};
    const rows=[
      ['Метод','Python AST'],['Исходный код запускался','нет'],
      ['Вызовы AST в графе',`${s.represented_call_count??0} / ${s.ast_call_count??0}`],
      ['Циклы раскрыты','нет — шаблоны'],['История B-Rep восстановлена','нет'],
    ];
    $('coverage').innerHTML=`<div class="coverage-grid">${rows.map(([a,b])=>`<div class="coverage-item"><small>${esc(a)}</small><strong>${esc(b)}</strong></div>`).join('')}</div>`;
    const warnings=[...(data.warnings||[])];
    warnings.push('Математика профилей вычисляется только из числовых литералов и простых арифметических выражений. Переменные и сложные функции показаны как исходные выражения, а не угадываются.');
    warnings.push('После построения B-Rep отдельные грани можно выбирать прямо в 3D-сцене. При этом OpenCascade не хранит гарантированную историю соответствия каждой итоговой грани исходному AST-узлу: связь с профилем показывается только как проверяемая гипотеза по геометрическим параметрам.');
    $('warnings').innerHTML=warnings.map(w=>`<li>${esc(w)}</li>`).join('');
  }

  function render(data) {
    graph=data;
    nodeById=new Map((data.nodes||[]).map(node=>[node.id,node]));
    selectedId=null;
    previewNodeId=null;
    pinnedFaceIndex=null;
    hoverFaceIndex=null;
    collapsedTreeGroups.clear();
    const firstUseful=(data.nodes||[]).find(node=>node.kind==='operation' && (node.recognized_cut_feature || node.category==='profile'))
      || (data.nodes||[]).find(node=>node.kind==='operation')
      || null;
    renderStats(data.summary||{});
    $('graphMeta').textContent=`${data.source?.lines||0} строк · SHA-256 ${String(data.source?.sha256||'').slice(0,12)}… · AST only`;
    $('tree').innerHTML=renderTreeNode();
    renderCoverage(data);
    $('graphSection').classList.remove('hidden');
    if(firstUseful) showDetails(firstUseful.id,true);
    else restorePinnedDetails();
  }

  async function buildGraph() {
    const code=codeBox.value;
    if(!code.trim()){setStatus('Сначала вставь CadQuery-код или загрузи пример.','error');return;}
    $('buildGraph').disabled=true;
    setStatus('Анализирую AST, профили, операции и зависимости. Python-код не исполняется…');
    try {
      const data=await api('/api/cadio/construction-graph',{method:'POST',body:JSON.stringify({code})});
      render(data);
      const s=data.summary||{};
      setStatus(`Граф построен: ${s.cadquery_operation_count||0} CadQuery-операций, ${s.edge_count||0} связей. Статический режим — безопасен от запуска кода, но не является песочницей.`, 'success');
    } catch(error){setStatus(error.message,'error');}
    finally{$('buildGraph').disabled=false;}
  }

  function vectorText(value,unit='мм') {
    if(!Array.isArray(value)) return 'не вычислено';
    return `(${value.map(v=>fmt(v,4)).join('; ')}) ${unit}`;
  }
  function topologyItemLabel(item,kind) {
    if(kind==='faces') return `Face #${item.index} · ${item.surface_type||'surface'}`;
    if(kind==='edges') return `Edge #${item.index} · ${item.curve_type||'curve'}`;
    return `Vertex #${item.index}`;
  }
  function renderTopologyList() {
    if(!topologyData) return;
    const items=topologyData[topologyType]||[];
    const sorted=items.slice();
    if(topologyType==='faces') sorted.sort((a,b)=>(b.area_mm2||0)-(a.area_mm2||0));
    if(topologyType==='edges') sorted.sort((a,b)=>(b.length_mm||0)-(a.length_mm||0));
    $('topologyList').innerHTML=sorted.map(item=>{
      const secondary=topologyType==='faces'?`${fmt(item.area_mm2)} мм²`:topologyType==='edges'?`${fmt(item.length_mm)} мм`:`${vectorText(item.point_mm)}`;
      const selected=pinnedTopology && pinnedTopology.kind===topologyType && pinnedTopology.index===item.index?' selected':'';
      const mark=topologyType==='faces'?'F':topologyType==='edges'?'E':'V';
      return `<button type="button" class="topology-item${selected}" data-topology-kind="${topologyType}" data-topology-index="${item.index}"><span class="topology-mark">${mark}</span><span><strong>${esc(topologyItemLabel(item,topologyType))}</strong><small>${esc(secondary)}</small></span></button>`;
    }).join('') || '<span class="math-note">Элементы этого типа не найдены.</span>';
  }
  function renderTopologyDetails(item,kind,pin=false) {
    if(!item) return;
    const title=topologyItemLabel(item,kind);
    let metrics=[], formulas=[], note='';
    if(kind==='faces') {
      const sp=item.surface_parameters||{}, axis=sp.axis||null, faceRadius=item.radius_mm??sp.radius_mm;
      metrics=[metric('Тип поверхности',null,'',sp.analytic_type||item.surface_type),metric('Площадь',item.area_mm2,'мм²'),metric('Центр масс поверхности',null,'',vectorText(item.center_mm)),metric('Нормаль в центре',null,'',vectorText(item.normal_at_center,'')),metric('Радиус',faceRadius,'мм'),metric('Ось: начало',null,'',vectorText(axis?.origin_mm)),metric('Ось: направление',null,'',vectorText(axis?.direction,''))];
      if(sp.major_radius_mm!=null) metrics.push(metric('Большой радиус',sp.major_radius_mm,'мм'));
      if(sp.minor_radius_mm!=null) metrics.push(metric('Малый радиус',sp.minor_radius_mm,'мм'));
      if(sp.reference_radius_mm!=null) metrics.push(metric('Опорный радиус',sp.reference_radius_mm,'мм'));
      if(sp.semi_angle_rad!=null) metrics.push(metric('Полуугол конуса',sp.semi_angle_rad*180/Math.PI,'°'));
      if(item.bounds_mm) metrics.push(metric('Габарит X',item.bounds_mm.x,'мм'),metric('Габарит Y',item.bounds_mm.y,'мм'),metric('Габарит Z',item.bounds_mm.z,'мм'));
      if(/plane/i.test(item.surface_type||'')) formulas.push(formula('n · (P − P₀) = 0','Уравнение плоскости; n — нормаль, P₀ — точка на поверхности.'));
      else if(/cylinder/i.test(item.surface_type||'')) formulas.push(formula('dist(P, ℓ) = R','Радиус берётся из OpenCascade; ось цилиндра в текущем дескрипторе не сериализована.'));
      else if(/sphere/i.test(item.surface_type||'')) formulas.push(formula('||P − C|| = R','Сферическая поверхность; центр сферы здесь отдельно не определён.'));
      else if(/cone/i.test(item.surface_type||'')) formulas.push(formula('r(z) = z · tan(α)','Коническая поверхность; угол и ось требуют дополнительных параметров поверхности.'));
      else formulas.push(formula('Aповерхности = ∫∫ dA','Площадь поверхности вычислена непосредственно по B-Rep.'));
      note='Area, центр, локальная нормаль, тип поверхности и габариты получены из реальной топологии OpenCascade. Нормаль задана в центре поверхности, не является глобальной осью цилиндра.';
    } else if(kind==='edges') {
      const cp=item.curve_parameters||{}, edgeRadius=item.radius_mm??cp.radius_mm;
      metrics=[metric('Тип кривой',null,'',cp.analytic_type||item.curve_type),metric('Длина дуги / кривой',item.length_mm,'мм'),metric('Радиус',edgeRadius,'мм'),metric('Центр',null,'',vectorText(item.center_mm)),metric('Начальная точка',null,'',vectorText(item.start_mm)),metric('Конечная точка',null,'',vectorText(item.end_mm)),metric('Ось: начало',null,'',vectorText(cp.axis?.origin_mm)),metric('Ось: направление',null,'',vectorText(cp.axis?.direction,''))];
      if(cp.major_radius_mm!=null) metrics.push(metric('Большой радиус',cp.major_radius_mm,'мм'));
      if(cp.minor_radius_mm!=null) metrics.push(metric('Малый радиус',cp.minor_radius_mm,'мм'));
      if(edgeRadius) formulas.push(formula('κ = 1 / R','Кривизна кругового ребра.'));
      formulas.push(formula('L = ∫ₐᵇ ||r′(t)|| dt','Длина кривой по параметризации B-Rep.'));
      note='Длина, геометрический тип и концевые точки извлечены из Edge OpenCascade. Радиус показывается только для тех типов кривых, где ядро его предоставляет.';
    } else {
      metrics=[metric('Координата вершины',null,'',vectorText(item.point_mm)),metric('Индекс B-Rep',item.index,'')];
      formulas.push(formula('P = (x, y, z)','Точка в глобальной системе координат модели.'));
      note='Координаты взяты из реального Vertex OpenCascade.';
    }
    $('topologyDetails').innerHTML=`<div class="topology-detail-head"><div><strong>${esc(title)}</strong><small>${esc(pin?'закреплённый B-Rep элемент':'наведение · фактическая топология')}</small></div><span class="pill">OpenCascade</span></div><div class="topology-metrics">${metrics.join('')}</div>${formulas.join('')}<p class="math-note">${esc(note)}</p>`;
  }
  function renderTopology(topology) {
    topologyData=topology||null;
    pinnedTopology=null;
    if(!topologyData || !Array.isArray(topologyData.faces)) { $('topologyExplorer').classList.add('hidden'); return; }
    $('topologyExplorer').classList.remove('hidden');
    $('faceCount').textContent=topologyData.faces_total??topologyData.faces.length;
    $('edgeCount').textContent=topologyData.edges_total??(topologyData.edges||[]).length;
    $('vertexCount').textContent=topologyData.vertices_total??(topologyData.vertices||[]).length;
    topologyType='faces';
    $('topologyExplorer').querySelectorAll('[data-topology-tab]').forEach(button=>button.classList.toggle('active',button.dataset.topologyTab===topologyType));
    $('topologyNote').textContent=topologyData.truncated?`Показаны первые ${topologyData.items_per_type_limit||600} элемента каждого типа. Всего: ${topologyData.faces_total} поверхностей, ${topologyData.edges_total} рёбер, ${topologyData.vertices_total} вершин; списки ограничены для производительности.`:'Список содержит фактические элементы B-Rep итогового тела. Номера — локальные индексы текущей топологии; после изменения модели порядок может измениться.';
    renderTopologyList();
    $('topologyDetails').innerHTML='<div class="topology-empty">Наведи на элемент списка или нажми на него, чтобы открыть его математический паспорт.</div>';
  }

  function renderBrepMetrics(metrics) {
    modelMetrics=metrics||{};
    const items=[
      ['Объём',metrics.volume_mm3,'мм³'],['Площадь поверхности',metrics.surface_area_mm2,'мм²'],
      ['Грани',metrics.faces,'шт'],['Рёбра',metrics.edges,'шт'],['Вершины',metrics.vertices,'шт'],['Твёрдые тела',metrics.solids,'шт'],
      ['X × Y × Z',`${fmt(metrics.bounds_mm?.x)} × ${fmt(metrics.bounds_mm?.y)} × ${fmt(metrics.bounds_mm?.z)}`,'мм'],['B-Rep valid',metrics.valid?'да':'нет',''],['STL',metrics.stl_bytes?`${fmt(metrics.stl_bytes/1024,1)} KB`:'—',''],
    ];
    let html=`<div class="brep-overview">${items.map(([a,b,u])=>`<div class="brep-item"><small>${esc(a)}</small><strong>${esc(b==null?'—':`${b}${u?' '+u:''}`)}</strong></div>`).join('')}</div>`;
    const mp=metrics.mass_properties;
    if(mp?.tensor_mm5?.length===3){
      const m=mp.tensor_mm5,c=mp.center_of_mass_mm||[],p=mp.principal_moments_mm5||[],axes=mp.principal_axes||[];
      const tensor=[['Ixx',m[0][0]],['Iyy',m[1][1]],['Izz',m[2][2]],['Ixy',m[0][1]],['Ixz',m[0][2]],['Iyz',m[1][2]]];
      const center=[['x̄',c[0]],['ȳ',c[1]],['z̄',c[2]]];
      const axisText=axes.map((v,i)=>`e${i+1}=(${(v||[]).map(x=>fmt(x,4)).join('; ')})`).join('   ');
      html+=`<div class="brep-inertia"><div class="brep-math-head"><strong>Объёмный тензор инерции</strong><span>OpenCascade · единичная плотность · мм⁵</span></div><div class="brep-subtitle">Центр масс r̄ = (${center.map(([k,v])=>`${k} ${fmt(v,4)} мм`).join(' · ')})</div><div class="brep-overview inertia-grid">${tensor.map(([a,b])=>`<div class="brep-item"><small>${a}</small><strong>${esc(fmt(b,3))} мм⁵</strong></div>`).join('')}${p.map((v,i)=>`<div class="brep-item principal"><small>Главный момент I${i+1}</small><strong>${esc(fmt(v,3))} мм⁵</strong></div>`).join('')}</div><div class="brep-subtitle">Главные направления (столбцы собственных векторов): ${esc(axisText||'не вычислено')}</div><p class="math-note">Это геометрический объёмный тензор относительно центра масс, рассчитанный по реальному B-Rep. Для физического массового момента инерции умножь его на плотность материала с согласованными единицами. Он не заменяет площадные Ix/Iy сечения, которые использует текущая целевая функция оптимизатора.</p></div>`;
    } else {
      html+=`<div class="brep-inertia"><div class="brep-math-head"><strong>Объёмный тензор инерции</strong><span>не вычислен</span></div><p class="math-note">Ядро не вернуло матрицу объёмных моментов для этой геометрии.</p></div>`;
    }
    $('brepMetrics').className='brep-metrics rich';
    $('brepMetrics').innerHTML=html;
    renderTopology(metrics.topology);
  }

  async function loadThreeMesh(meshUrl, faceMeshUrl=null) {
    const placeholder=$('viewportPlaceholder');
    try {
      const THREE=await import('three');
      const {STLLoader}=await import('https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/loaders/STLLoader.js');
      const viewport=$('viewport');
      if(threeState?.renderer){
        threeState.renderer.setAnimationLoop(null);
        threeState.observer?.disconnect();
        threeState.group?.traverse(object=>{
          object.geometry?.dispose?.();
          if(Array.isArray(object.material)) object.material.forEach(material=>material.dispose?.());
          else object.material?.dispose?.();
        });
        threeState.renderer.dispose();
        viewport.querySelector('canvas')?.remove();
      }
      disposeFaceMiniPreview();
      faceMeshObjects=[];
      pinnedFaceIndex=null;
      hoverFaceIndex=null;
      const scene=new THREE.Scene(); scene.background=new THREE.Color(0x0a1722);
      const camera=new THREE.PerspectiveCamera(42,Math.max(viewport.clientWidth,1)/Math.max(viewport.clientHeight,1),.01,1e7);
      camera.up.set(0,0,1);
      const renderer=new THREE.WebGLRenderer({antialias:true,alpha:false});
      renderer.setPixelRatio(Math.min(window.devicePixelRatio||1,2));
      renderer.setSize(viewport.clientWidth,viewport.clientHeight,false);
      renderer.outputColorSpace=THREE.SRGBColorSpace;
      renderer.toneMapping=THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure=1.15;
      viewport.appendChild(renderer.domElement);
      scene.add(new THREE.HemisphereLight(0xc9e7ff,0x263340,2.0));
      const key=new THREE.DirectionalLight(0xffffff,3.0); key.position.set(3,-4,6); scene.add(key);
      const fill=new THREE.DirectionalLight(0x77c8df,1.1); fill.position.set(-4,2,1); scene.add(fill);
      const grid=new THREE.GridHelper(10,20,0x355468,0x203847); grid.rotation.x=Math.PI/2; grid.position.z=-.52; grid.material.transparent=true; grid.material.opacity=.35; scene.add(grid);
      const axes=new THREE.AxesHelper(1.2); scene.add(axes);
      const group=new THREE.Group(); scene.add(group);
      let pickAvailable=false;
      if(faceMeshUrl){
        const faceResponse=await fetch(faceMeshUrl,{cache:'no-store'});
        if(!faceResponse.ok) throw new Error(`Не удалось загрузить B-Rep face mesh: HTTP ${faceResponse.status}`);
        const faceData=await faceResponse.json();
        const center=faceData.center_mm||[0,0,0];
        for(const row of (faceData.faces||[])){
          if(!Array.isArray(row.vertices)||!Array.isArray(row.triangles)||!row.vertices.length||!row.triangles.length) continue;
          const positions=new Float32Array(row.vertices.length);
          for(let i=0;i<row.vertices.length;i+=3){
            positions[i]=row.vertices[i]-(center[0]||0);
            positions[i+1]=row.vertices[i+1]-(center[1]||0);
            positions[i+2]=row.vertices[i+2]-(center[2]||0);
          }
          const geometry=new THREE.BufferGeometry();
          geometry.setAttribute('position',new THREE.BufferAttribute(positions,3));
          geometry.setIndex(row.triangles);
          geometry.computeVertexNormals();geometry.computeBoundingBox();geometry.computeBoundingSphere();
          const material=new THREE.MeshStandardMaterial({color:0x8dbbd1,metalness:.28,roughness:.36,side:THREE.DoubleSide});
          const mesh=new THREE.Mesh(geometry,material);
          mesh.userData.faceIndex=row.face_index;
          group.add(mesh);faceMeshObjects.push(mesh);
        }
        pickAvailable=faceMeshObjects.length>0;
        if(!pickAvailable) throw new Error('В sidecar нет доступных триангулированных B-Rep-граней.');
        $('viewportHint').textContent='ЛКМ по поверхности — выбрать грань · перетаскивание — вращение · колесо — масштаб';
        if(faceData.truncated) $('viewportHint').textContent+=' · mesh ограничен по числу треугольников';
      } else {
        const response=await fetch(meshUrl,{cache:'no-store'});
        if(!response.ok) throw new Error(`Не удалось загрузить STL: HTTP ${response.status}`);
        const buffer=await response.arrayBuffer();
        const geometry=new STLLoader().parse(buffer);
        geometry.computeVertexNormals();geometry.computeBoundingBox();geometry.computeBoundingSphere();
        const center=geometry.boundingBox.getCenter(new THREE.Vector3());
        geometry.translate(-center.x,-center.y,-center.z);
        const material=new THREE.MeshStandardMaterial({color:0x8dbbd1,metalness:.28,roughness:.36,side:THREE.DoubleSide});
        group.add(new THREE.Mesh(geometry,material));
        $('viewportHint').textContent='STL-предпросмотр · выбор отдельной грани недоступен без B-Rep face mesh';
      }
      const worldBounds=new THREE.Box3().setFromObject(group);
      const sphere=worldBounds.getBoundingSphere(new THREE.Sphere());
      const radius=Math.max(sphere.radius||1,.01);
      grid.scale.setScalar(Math.max(radius*1.3,1));grid.position.z=-radius*.56;
      axes.scale.setScalar(Math.max(radius*.5,1));
      camera.near=Math.max(radius/10000,.001);camera.far=radius*100;camera.updateProjectionMatrix();
      function fit(){camera.position.set(radius*2.15,-radius*2.45,radius*1.75);camera.lookAt(0,0,0);}
      fit();
      const raycaster=new THREE.Raycaster();
      let drag=null;
      const canvas=renderer.domElement;
      canvas.style.cursor=pickAvailable?'crosshair':'grab';
      canvas.addEventListener('pointerdown',event=>{
        drag={x:event.clientX,y:event.clientY,lastX:event.clientX,lastY:event.clientY,moved:false,pointerId:event.pointerId};
        try{canvas.setPointerCapture(event.pointerId);}catch(_){}
      });
      canvas.addEventListener('pointermove',event=>{
        if(drag){
          const dx=event.clientX-drag.lastX,dy=event.clientY-drag.lastY;
          if(Math.hypot(event.clientX-drag.x,event.clientY-drag.y)>3) drag.moved=true;
          if(drag.moved){group.rotation.z+=dx*.008;group.rotation.x+=dy*.008;canvas.style.cursor='grabbing';}
          drag.lastX=event.clientX;drag.lastY=event.clientY;
          return;
        }
        if(!pickAvailable) return;
        const index=faceAtPointer(event);
        if(index!==hoverFaceIndex){
          hoverFaceIndex=index;
          refreshFaceAppearance();
          if(index==null){hideFaceTooltip();restorePinnedDetails();}
          else {showFaceTooltip(event,index);if(pinnedFaceIndex==null)selectFaceForInspector(index,false);}
        } else if(index!=null) showFaceTooltip(event,index);
        canvas.style.cursor=index==null?'grab':'pointer';
      });
      canvas.addEventListener('pointerup',event=>{
        const wasDrag=drag?.moved;
        drag=null;
        canvas.style.cursor=hoverFaceIndex==null?'grab':'pointer';
        if(!wasDrag && pickAvailable){
          const index=faceAtPointer(event);
          if(index!=null){
            pinnedTopology={kind:'faces',index};
            renderTopologyList();
            const face=(topologyData?.faces||[]).find(item=>item.index===index);
            if(face)renderTopologyDetails(face,'faces',true);
            selectFaceForInspector(index,true);
            showFaceTooltip(event,index);
          }
        }
      });
      canvas.addEventListener('pointercancel',()=>{drag=null;});
      canvas.addEventListener('pointerleave',()=>{
        if(!drag){hoverFaceIndex=null;hideFaceTooltip();refreshFaceAppearance();restorePinnedDetails();canvas.style.cursor='grab';}
      });
      canvas.addEventListener('wheel',event=>{
        event.preventDefault();camera.position.multiplyScalar(event.deltaY>0?1.09:.92);
        const distance=camera.position.length();
        if(distance<radius*1.05)camera.position.setLength(radius*1.05);
        if(distance>radius*18)camera.position.setLength(radius*18);
      },{passive:false});
      const resize=()=>{const w=Math.max(viewport.clientWidth,1),h=Math.max(viewport.clientHeight,1);camera.aspect=w/h;camera.updateProjectionMatrix();renderer.setSize(w,h,false);};
      const observer=new ResizeObserver(resize);observer.observe(viewport);
      renderer.setAnimationLoop(()=>renderer.render(scene,camera));
      threeState={THREE,scene,camera,renderer,group,fit,observer,raycaster,faceMeshes:faceMeshObjects,pickAvailable};
      $('viewFit').disabled=false;$('viewReset').disabled=false;
      $('viewportState').textContent=pickAvailable?'REAL B-REP · FACE PICKING':'REAL B-REP · STL';
      $('viewportState').classList.add('ready');
      $('viewportOverlay').textContent=pickAvailable?'REAL MODEL · НАЖМИ НА ГРАНЬ ДЛЯ ИССЛЕДОВАНИЯ':'REAL MODEL · CadQuery / OpenCascade';
      $('viewportOverlay').classList.remove('hidden');
      if(placeholder)placeholder.classList.add('hidden');
    } catch(error) {
      $('viewportState').textContent='3D ENGINE UNAVAILABLE';
      throw new Error(`B-Rep построен, но 3D-рендер или выбор граней не загрузился: ${error.message}. Проверь CDN Three.js и face-mesh sidecar.`);
    }
  }

  async function build3D() {
    if(!$('trustCode').checked){setStatus('Для построения 3D нужно явно подтвердить доверие к исходному Python-коду.','error');return;}
    const code=codeBox.value;
    if(!code.trim()){setStatus('Нет исходного кода для построения модели.','error');return;}
    $('build3d').disabled=true;$('build3d').textContent='Выполняю CadQuery…';
    $('viewportState').textContent='BUILDING B-REP';$('viewportOverlay').textContent='CadQuery выполняет исходный код…';$('viewportOverlay').classList.remove('hidden');
    setStatus('Локально исполняю подтверждённый код, строю OpenCascade B-Rep и экспортирую STL…');
    try {
      const data=await api('/api/preview',{method:'POST',body:JSON.stringify({code,confirm_execution:true})});
      renderBrepMetrics(data.metrics||{});
      await loadThreeMesh(data.mesh_url,data.face_mesh_url||null);
      setStatus(`Реальная геометрия построена. Объём ${fmt(data.metrics?.volume_mm3)} мм³; ${data.metrics?.faces??'—'} граней, ${data.metrics?.edges??'—'} рёбер.`, 'success');
    } catch(error) {
      $('viewportOverlay').textContent='Построение не завершено';
      setStatus(error.message,'error');
    } finally {
      $('build3d').disabled=!$('trustCode').checked;
      $('build3d').innerHTML='Построить 3D-модель <span>↗</span>';
    }
  }

  async function applyFeatureEdits(nodeId, button) {
    const node=nodeById.get(nodeId);
    if(!node) return;
    const editor=$('details').querySelector(`.feature-editor[data-edit-node="${CSS.escape(nodeId)}"]`);
    if(!editor) return;
    const inputs=[...editor.querySelectorAll('[data-feature-param-index]')];
    const edits=inputs.map(input=>({
      line:node.line,method:node.operation,snippet:node.snippet,
      argument_index:Number(input.dataset.featureParamIndex),value:Number(input.value)
    }));
    if(!edits.length || edits.some(item=>!Number.isFinite(item.value)||item.value<=0)){
      setStatus('Проверь новые значения параметров: они должны быть положительными конечными числами.','error');return;
    }
    button.disabled=true;button.textContent='Обновляю исходную параметризацию…';
    try{
      const response=await api('/api/cadio/feature-parameter',{method:'POST',body:JSON.stringify({code:codeBox.value,edits})});
      codeBox.value=response.code;
      lastOptimizationResult=null;
      $('trustCode').checked=false;$('build3d').disabled=true;
      invalidateGeometry('Параметры профиля изменены. Подтверди исходный код и перестрой всю деталь.');
      await buildGraph();
      setStatus(`${response.edit_count} параметр(а) профиля изменены. Исходная геометрия обновлена; подтверди код и перестрой 3D-модель.`,'success');
      $('sourceDrawer').open=true;
    }catch(error){
      setStatus(`Не удалось безопасно изменить параметр: ${error.message}`,'error');
      button.disabled=false;button.textContent='Применить изменения к модели';
    }
  }

  function missionPayload(){
    const prompt=$('missionPrompt').value.trim();
    if(!prompt) throw new Error('Введи инженерное задание.');
    const body={
      code:codeBox.value,prompt,
      bending_axis:$('missionAxis').value,
      section_axis:$('missionSectionAxis').value||null,
      steps:Number($('missionSteps').value),
      restarts:Number($('missionRestarts').value),
      max_axis_scale:2.0,
      objective_stations:Number($('missionObjectiveStations').value),
      clearance_stations:21,
      optimize_sizes:$('missionOptimizeSizes').checked,
      max_size_scale:Number($('missionMaxSize').value),
      max_volume_change_percent:Number($('missionMaxVolume').value),
      optimize_positions:$('missionOptimizePositions').checked,
      require_single_solid:true
    };
    if($('missionOverrideWall').checked) body.min_wall=Number($('missionMinWall').value);
    const positive=[body.steps,body.restarts,body.objective_stations,body.max_size_scale,body.max_volume_change_percent];
    if(positive.some(value=>!Number.isFinite(value)||value<=0)) throw new Error('Проверь числовые настройки оптимизации.');
    return body;
  }
  function missionSetStatus(message,kind='idle'){
    const status=$('missionStatus');status.className=`mission-status ${kind}`;status.textContent=message;
  }
  function renderMissionAnalysis(data){
    lastMissionAnalysis=data;
    const task=data.task||{};
    const warnings=[...(task.warnings||[])];
    const limitations=[...(data.limitations||[]),...(task.unsupported_requirements||[])];
    const supported=Boolean(data.optimization_supported);
    const volumeMode=$('missionOptimizeSizes').checked
      ? `допуск ≤ ${fmt(Number($('missionMaxVolume').value),2)} %`
      : 'масштабирование профилей сохраняет площадь';
    $('missionResult').classList.remove('hidden');
    $('missionResult').innerHTML=`<div class="mission-analysis-head"><span class="mission-state ${supported?'supported':'blocked'}">${supported?'ЗАДАНИЕ ПОДДЕРЖИВАЕТСЯ':'НУЖНО УТОЧНИТЬ ЗАДАНИЕ'}</span><strong>${esc(task.objective||'Целевая функция не определена')}</strong></div>
      <div class="mission-analysis-grid"><div><small>Ось изгиба</small><b>${esc(task.bending_axis||'—')}</b></div><div><small>Ось сечения</small><b>${esc(task.section_axis||'авто')}</b></div><div><small>Минимальная стенка</small><b>${fmt(task.min_wall_mm,2)} мм</b></div><div><small>Режим объёма</small><b>${esc(volumeMode)}</b></div></div>
      ${warnings.length?`<div class="mission-message warning"><b>Замечания</b><ul>${warnings.map(x=>`<li>${esc(x)}</li>`).join('')}</ul></div>`:''}
      ${limitations.length?`<div class="mission-message blocked"><b>Ограничения</b><ul>${limitations.map(x=>`<li>${esc(x)}</li>`).join('')}</ul></div>`:''}
      <p class="math-note">${esc(task.objective_note||'Проверка выполнена по текущему контракту CADio Universal.')}</p>`;
    missionSetStatus(supported?'Статический анализ принят. Можно запускать оптимизацию после подтверждения доверия к коду.':'Оптимизацию запускать нельзя: сначала уточни требования с учётом ограничений ядра.',supported?'success':'error');
  }
  async function analyzeMission(){
    $('missionAnalyze').disabled=true;missionSetStatus('Интерпретирую промт и проверяю поддержку задачи…');
    try{
      const body=missionPayload();
      const data=await api('/api/cadio/universal/analyze',{method:'POST',body:JSON.stringify({code:body.code,prompt:body.prompt,bending_axis:body.bending_axis,section_axis:body.section_axis})});
      renderMissionAnalysis(data);return data;
    }catch(error){missionSetStatus(error.message,'error');throw error;}
    finally{$('missionAnalyze').disabled=false;}
  }
  function renderOptimizationResult(result){
    const report=result.report||{};
    const before=report.initial||{},after=report.optimized||{};
    const improve=report.relative_improvement_percent;
    $('missionResult').classList.remove('hidden');
    $('missionResult').innerHTML=`<div class="mission-analysis-head"><span class="mission-state supported">ОПТИМИЗАЦИЯ ЗАВЕРШЕНА</span><strong>${esc(report.settings?.bending_axis?`Цель: максимизация I${report.settings.bending_axis}`:'Готовый результат')}</strong></div>
      <div class="mission-result-grid">
        <div class="mission-result-card accent"><small>Изменение среднего момента инерции</small><b>${improve==null?'—':`${Number(improve)>=0?'+':''}${fmt(improve,3)} %`}</b></div>
        <div class="mission-result-card"><small>До оптимизации</small><b>${fmt(before.mean_section_inertia_mm4)} мм⁴</b></div>
        <div class="mission-result-card"><small>После оптимизации</small><b>${fmt(after.mean_section_inertia_mm4)} мм⁴</b></div>
        <div class="mission-result-card"><small>Изменение объёма</small><b>${fmt(report.volume_change_percent,4)} %</b></div>
        <div class="mission-result-card"><small>Минимальный проверенный зазор</small><b>${fmt(after.minimum_sampled_clearance_mm)} мм</b></div>
        <div class="mission-result-card"><small>Валидность B-Rep / тел</small><b>${report.valid_brep?'Valid':'—'} / ${report.solid_count??'—'}</b></div>
      </div>
      <div class="mission-result-actions"><button id="missionApplyBest" class="button button-primary" type="button">Применить best.py как текущую модель</button>${result.files?.['best.py']?`<a href="${esc(result.files['best.py'])}" download>Скачать best.py ↗</a>`:''}${result.files?.['best.step']?`<a href="${esc(result.files['best.step'])}" download>Скачать best.step ↗</a>`:''}${result.files?.['history.csv']?`<a href="${esc(result.files['history.csv'])}" download>История CSV ↗</a>`:''}</div>
      <p class="math-note">${esc(report.engineering_note||'Оптимизатор проверил B-Rep, объём, габариты, минимальный зазор и число твёрдых тел. Геометрическая цель не заменяет FEA.')}</p>`;
    $('missionApplyBest')?.addEventListener('click',applyOptimizedSource);
  }
  async function applyOptimizedSource(){
    const url=lastOptimizationResult?.files?.['best.py'];
    if(!url){missionSetStatus('Ссылка на best.py отсутствует в отчёте.','error');return;}
    try{
      const response=await fetch(url,{cache:'no-store'});if(!response.ok)throw new Error(`HTTP ${response.status}`);
      codeBox.value=await response.text();
      $('trustCode').checked=false;$('build3d').disabled=true;
      invalidateGeometry('Загружен оптимизированный best.py. Подтверди этот код и перестрой геометрию.');
      $('viewportState').textContent='OPTIMIZED SOURCE LOADED';
      await buildGraph();$('sourceDrawer').open=true;
      missionSetStatus('Оптимизированный best.py загружен в редактор. Для построения новой геометрии подтверди доверие к изменённому коду.','success');
    }catch(error){missionSetStatus(`Не удалось загрузить best.py: ${error.message}`,'error');}
  }
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function runMissionOptimization(){
    if(!$('trustCode').checked){missionSetStatus('Сначала поставь отметку доверия к исходному Python-коду в панели построения 3D.','error');return;}
    $('missionOptimize').disabled=true;$('missionAnalyze').disabled=true;
    $('missionResult').classList.add('hidden');lastOptimizationResult=null;
    try{
      const analysis=await analyzeMission();
      if(!analysis.optimization_supported) return;
      const body=missionPayload();body.confirm_execution=true;
      missionSetStatus('Отправляю задачу в очередь CADio…');
      const started=await api('/api/cadio/universal/optimize',{method:'POST',body:JSON.stringify(body)});
      missionSetStatus(`Задача ${started.job_id} поставлена в очередь. Ожидаю завершения геометрической оптимизации…`,'running');
      let completed=null;
      for(let attempt=0;attempt<1200;attempt++){
        await wait(1000);
        const job=await api(started.poll_url);
        if(job.status==='success'){completed=job.result;break;}
        if(job.status==='failed') throw new Error(job.error||job.progress||'Оптимизация завершилась ошибкой.');
        missionSetStatus(`${job.progress||'Оптимизация выполняется…'} · ${job.status}`,'running');
      }
      if(!completed) throw new Error('Истёк лимит ожидания статуса. Проверь состояние задачи в журнале сервера.');
      lastOptimizationResult=completed;
      renderOptimizationResult(completed);
      const metrics=completed.after_metrics;
      if(metrics) renderBrepMetrics(metrics);
      if(completed.after_mesh_url){
        await loadThreeMesh(completed.after_mesh_url,completed.after_face_mesh_url||null);
        $('viewportState').textContent='OPTIMIZED B-REP · FACE PICKING';
        $('viewportOverlay').textContent='OPTIMIZED RESULT · НАЖМИ НА ГРАНЬ ДЛЯ ИССЛЕДОВАНИЯ';
      }
      missionSetStatus('Оптимизация завершена. Оптимизированная B-Rep загружена в сцену; можно выбирать грани. Редактор пока содержит исходный код — нажми «Применить best.py как текущую модель», чтобы синхронизировать код и сцену.','success');
    }catch(error){missionSetStatus(error.message,'error');}
    finally{$('missionOptimize').disabled=false;$('missionAnalyze').disabled=false;}
  }

  codeBox.addEventListener('input',()=>{
    lastOptimizationResult=null;
    if(threeState || topologyData){
      invalidateGeometry('Исходный код изменён вручную. Подтверди его и перестрой 3D-модель перед исследованием.');
      $('trustCode').checked=false;$('build3d').disabled=true;
    }
  });
  $('buildGraph').addEventListener('click',buildGraph);
  $('loadExample').addEventListener('click',()=>{loadExample().then(buildGraph).catch(e=>setStatus(e.message,'error'));});
  $('filter').addEventListener('input',()=>{if(graph){$('tree').innerHTML=renderTreeNode();}});
  function changeTreeMode(mode){treeMode=mode;$('treeModeCad').classList.toggle('active',mode==='engineering');$('treeModeAll').classList.toggle('active',mode==='all');$('tree').innerHTML=renderTreeNode();}
  $('treeModeCad').addEventListener('click',()=>changeTreeMode('engineering'));
  $('treeModeAll').addEventListener('click',()=>changeTreeMode('all'));
  $('expandTree').addEventListener('click',()=>{collapsedTreeGroups.clear();$('tree').innerHTML=renderTreeNode();});
  $('collapseTree').addEventListener('click',()=>{for(const group of treeGroups)collapsedTreeGroups.add(group.key);$('tree').innerHTML=renderTreeNode();});
  $('trustCode').addEventListener('change',()=>{$('build3d').disabled=!$('trustCode').checked;});
  $('build3d').addEventListener('click',build3D);
  $('viewFit').addEventListener('click',()=>{if(threeState)threeState.fit();});
  $('viewReset').addEventListener('click',()=>{if(threeState){threeState.group.rotation.set(0,0,0);threeState.fit();}});

  $('tree').addEventListener('pointerover',event=>{
    const button=event.target.closest('.tree-node[data-node-id]');
    if(button && graph && !button.contains(event.relatedTarget)) showDetails(button.dataset.nodeId,false);
  });
  $('tree').addEventListener('focusin',event=>{
    const button=event.target.closest('.tree-node[data-node-id]');
    if(button && graph) showDetails(button.dataset.nodeId,false);
  });
  $('tree').addEventListener('click',event=>{
    const groupButton=event.target.closest('[data-tree-group-toggle]');
    if(groupButton){
      const key=groupButton.dataset.treeGroupToggle;
      if(collapsedTreeGroups.has(key)) collapsedTreeGroups.delete(key); else collapsedTreeGroups.add(key);
      $('tree').innerHTML=renderTreeNode();
      return;
    }
    const button=event.target.closest('.tree-node[data-node-id]');
    if(button && graph) showDetails(button.dataset.nodeId,true);
  });
  $('tree').addEventListener('pointerleave',restorePinnedDetails);
  $('tree').addEventListener('focusout',event=>{if(!event.relatedTarget?.closest('.tree-node'))restorePinnedDetails();});
  $('details').addEventListener('click',event=>{
    const button=event.target.closest('.dep-link[data-node-id]');
    if(button){selectedId=button.dataset.nodeId;showDetails(selectedId,true);$('tree').querySelectorAll('.tree-node').forEach(el=>{el.classList.toggle('selected',el.dataset.nodeId===selectedId);el.setAttribute('aria-selected',el.dataset.nodeId===selectedId?'true':'false');});}
  });

  $('details').addEventListener('click',event=>{
    const apply=event.target.closest('[data-apply-feature-edit]');
    if(apply){applyFeatureEdits(apply.dataset.applyFeatureEdit,apply);return;}
    if(event.target.id==='clearFaceSelection'){pinnedFaceIndex=null;hoverFaceIndex=null;refreshFaceAppearance();restorePinnedDetails();}
  });
  $('missionAnalyze').addEventListener('click',()=>analyzeMission().catch(()=>{}));
  $('missionOptimize').addEventListener('click',runMissionOptimization);

  $('topologyExplorer').addEventListener('click',event=>{
    const tab=event.target.closest('[data-topology-tab]');
    if(tab){topologyType=tab.dataset.topologyTab;pinnedTopology=null;$('topologyExplorer').querySelectorAll('[data-topology-tab]').forEach(button=>button.classList.toggle('active',button===tab));renderTopologyList();$('topologyDetails').innerHTML='<div class="topology-empty">Наведи на элемент списка или нажми на него, чтобы открыть его математический паспорт.</div>';return;}
    const itemButton=event.target.closest('[data-topology-kind][data-topology-index]');
    if(itemButton && topologyData){const kind=itemButton.dataset.topologyKind,index=Number(itemButton.dataset.topologyIndex);const item=(topologyData[kind]||[]).find(x=>x.index===index);if(item){pinnedTopology={kind,index};renderTopologyList();renderTopologyDetails(item,kind,true);if(kind==='faces')selectFaceForInspector(index,true);}}
  });
  $('topologyExplorer').addEventListener('pointerover',event=>{
    const button=event.target.closest('[data-topology-kind][data-topology-index]');
    if(button && topologyData && !button.contains(event.relatedTarget) && !pinnedTopology){const item=(topologyData[button.dataset.topologyKind]||[]).find(x=>x.index===Number(button.dataset.topologyIndex));renderTopologyDetails(item,button.dataset.topologyKind,false);}
  });
  $('topologyExplorer').addEventListener('pointerleave',()=>{
    if(!pinnedTopology){$('topologyDetails').innerHTML='<div class="topology-empty">Наведи на элемент списка или нажми на него, чтобы открыть его математический паспорт.</div>';}
  });

  const returnUniversal=$('returnUniversal');
  if(returnUniversal) returnUniversal.addEventListener('click',()=>{try{sessionStorage.setItem('cadioUniversalCode',codeBox.value);}catch(_) {}});

  // Same-tab handoff from Universal Engine. Static AST only; no model execution.
  try {
    const transferred=sessionStorage.getItem('cadioConstructionGraphCode');
    if(transferred){if(threeState || topologyData)invalidateGeometry('Передан новый исходный код из Universal Optimizer. Построй обновлённую геометрию.');codeBox.value=transferred;sessionStorage.removeItem('cadioConstructionGraphCode');$('trustCode').checked=false;$('build3d').disabled=true;buildGraph();}
    else loadExample().then(buildGraph).catch(e=>setStatus(`Не удалось загрузить пример: ${e.message}`,'error'));
  } catch (_) {
    loadExample().then(buildGraph).catch(e=>setStatus(`Не удалось загрузить пример: ${e.message}`,'error'));
  }
})();
