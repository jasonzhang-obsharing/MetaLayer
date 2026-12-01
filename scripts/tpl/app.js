"use strict";
const D = JSON.parse(document.getElementById("DATA").textContent);
const NM = D.names, ND = D.nd, ED = D.ed, CM = D.comms, S = D.stats;
const N = NM.length;
const idxOf = new Map(NM.map((n, i) => [n, i]));
const DF = i => ND[i][0], CO = i => ND[i][1], PR = i => ND[i][2];
const fmt = n => n.toLocaleString("en-US");
const esc = s => String(s).replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));

/* ---------- 簇配色：沿用纸张调性的低饱和色环 ---------- */
const PAL = ["#2e6c55","#315d86","#a63825","#6b527e","#8a6d1f","#3f6f6f","#7a4b2a","#4a5d2a",
             "#8d4a6b","#2f5f8a","#6d6a2f","#874a3c","#42706b","#5d4a80","#7d5a2a","#3c6a4a"];
const ccol = c => PAL[c % PAL.length];

/* ---------- 页面切换：canvas 只在可见时绘制，否则宽度为 0 会糊 ---------- */
const PAGES = [["audit","审计"],["overview","概览"],["company","公司"],["evolution","演变"],["rank","排行"],["bridges","桥接"],["concept","概念"],["graph","图谱"],["semantic","语义地图"],["cross","对照"]];
const onShow = {};
let cur = "overview";
function go(id) {
  if (id !== "graph" && document.body.classList.contains("graph-expanded")) {
    document.body.classList.remove("graph-expanded");
    document.getElementById("gexpand").setAttribute("aria-pressed","false");
    document.getElementById("gexpand").textContent="展开图谱";
  }
  cur = id;
  document.querySelectorAll("main section").forEach(s => s.classList.toggle("on", s.id === "pg-" + id));
  document.querySelectorAll("#nav button[data-p]").forEach(b => b.classList.toggle("on", b.dataset.p === id));
  if (onShow[id]) requestAnimationFrame(() => onShow[id]());
}
document.getElementById("nav").innerHTML = PAGES.map(([k, t]) => `<button data-p="${k}">${t}</button>`).join("") +
  `<span class="grain" id="grain" title="公司页、演变页、排行页、语义维度走势、语义地图簇面板与地形视图按季或按月统计；审计与桥接页仍按季"><span class="gl">时间粒度</span><button data-g="quarter">季</button><button data-g="month">月</button></span>`;
document.querySelectorAll("#nav button[data-p]").forEach(b => b.onclick = () => go(b.dataset.p));

/* ---------- 时间粒度：季 / 月，全页共用，记在本浏览器。材料日期只有年月（YYYYMM），所以最细到月 ---------- */
const GRAIN = (() => {
  let v = localStorage.getItem("metalayer.grain") === "month" ? "month" : "quarter";
  const subs = [], el = document.getElementById("grain");
  const sync = () => el.querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.g === v));
  const api = {
    get: () => v, month: () => v === "month",
    key: ym => { if (!ym) return ""; const y = Math.floor(ym / 100), m = ym % 100; if (y < 2000 || y > 2100 || m < 1 || m > 12) return ""; return v === "month" ? `${y}-${String(m).padStart(2, "0")}` : `${y}Q${Math.floor((m - 1) / 3) + 1}`; },
    span: cn => v === "month" ? cn + "个月" : cn + "季",           // span("两") → 两季 / 两个月
    per: () => v === "month" ? "每月" : "每季", unit: () => v === "month" ? "月" : "季", max: () => v === "month" ? 24 : 12,
    on: f => subs.push(f),
    set(nv) { nv = nv === "month" ? "month" : "quarter"; if (nv === v) return; v = nv; localStorage.setItem("metalayer.grain", v); sync(); subs.forEach(f => { try { f(); } catch (e) { console.error(e); } }); },
  };
  el.onclick = e => { const b = e.target.closest("button[data-g]"); if (b) api.set(b.dataset.g); };
  sync();
  return api;
})();
document.getElementById("hud").innerHTML =
  `<span class="dot"></span><span>笔记 <b>${fmt(S.notes)}</b> · 概念 <b>${fmt(S.nodes)}</b> · 主题簇 <b>${S.comms}</b> · ${D.built}</span>`;

/* ---------- 概览 ---------- */
function tile(l, v, cls) { return `<div class="tile ${cls||""}"><span class="l">${l}</span><span class="v">${v}</span></div>`; }
function bars(rows, color) {
  const mx = Math.max(1, ...rows.map(r => r[1]));
  return `<div class="bars">` + rows.map(r =>
    `<div class="row"><div class="k" title="${r[0]}">${r[0]}</div><div><div class="b" style="width:${Math.max(2, r[1]/mx*100)}%;--c:${color||"var(--green)"}"></div></div><div class="n">${fmt(r[1])}</div></div>`).join("") + `</div>`;
}
onShow.overview = () => {
  const big = CM.filter(c => c.size >= 15);
  document.getElementById("ov").innerHTML =
    `<div class="grid g4" style="margin-bottom:1.2rem">
      ${tile("笔记", fmt(S.notes))}${tile("入图概念", fmt(S.nodes), "cy")}
      ${tile("概念间连接", fmt(S.edges), "yl")}${tile("主题簇", S.comms, "pk")}
      ${tile("跨簇桥接概念", S.bridges, "or")}${tile("带情绪标签的笔记", fmt(S.sent_notes))}
      ${tile("带视角标签的笔记", fmt(S.lens_notes), "cy")}${tile("可查演变的概念", fmt(Object.keys(D.evo).length), "yl")}</div>
    <div class="grid g2">
      <div class="box"><h2>主题簇规模</h2>${bars(big.slice(0, 22).map(c => [esc(clusterName(c.id)), c.size]))}</div>
      <div class="box"><h2>笔记的目录分布</h2>${bars(D.folders.slice(0, 22), "var(--blue)")}</div>
    </div>
    <div class="box"><h2>主题簇一览</h2><div class="scroll"><table><thead><tr><th>#</th><th>规模</th><th>主题方向</th><th>代表概念</th></tr></thead><tbody>
      ${big.map(c => `<tr class="click" data-c="${c.id}"><td><span class="chip" style="background:${ccol(c.id)};border-color:${ccol(c.id)}">${c.id}</span></td><td>${c.size}</td><td>${esc(clusterName(c.id))}</td><td>${rootRepresentativeIndices(c.id).map(i => `<a data-go="${i}">${esc(NM[i])}</a>`).join(" · ")}</td></tr>`).join("")}
    </tbody></table></div></div>`;
  document.querySelectorAll("#ov a[data-go]").forEach(a => a.onclick = () => showConcept(+a.dataset.go));
};

/* ---------- 图谱 ---------- */
const cv = document.getElementById("gcv"), cx2 = cv.getContext("2d");
let view = { k: 1, x: 0, y: 0 }, k0 = 1, hidden = new Set(), sel = -1, selectedCluster = -1;
const H = D.hierarchy;
const hasHierarchy = H?.version === "cluster-hierarchy-1.0" && typeof H.structure_revision === "string" && Array.isArray(H.nodes) && Array.isArray(H.node_paths) && H.node_paths.length === N;
const hierarchyById = new Map(hasHierarchy ? H.nodes.map(n => [n.id,n]) : []);
const hierarchyRoots = new Map(hasHierarchy ? H.nodes.filter(n=>n.level===1).map(n=>[n.root_id,n]) : []);
const rootRepresentativeIndices = c => hierarchyRoots.get(c)?.representatives || CM[c]?.top || [];
const nodeHierarchyPaths = hasHierarchy ? H.node_paths.map(path=>(path || []).map(id=>hierarchyById.get(id)).filter(Boolean)) : [];
const hierarchyPaths = i => nodeHierarchyPaths[i] || [];
const hierarchyRepresentatives = n => (n.representatives || []).slice(0,3).map(i=>NM[i]).filter(Boolean).join(" · ");
// The stored label is shared with MCP. Older graphs retain representative-based titles.
const hierarchyName = n => n.is_residual ? "未细分成员" : typeof n.display_name === "string" && n.display_name.trim() ? n.display_name : H?.labeling_version ? "待识别主题" : hierarchyRepresentatives(n) || `主题 ${n.id}`;
const hierarchyTooltip = n => `${hierarchyName(n)} · 代表概念：${hierarchyRepresentatives(n) || "暂无"}${n.is_residual ? " · 尚未形成稳定子簇" : ""}`;
const hierarchyKind = n => n.is_residual ? "未细分成员" : n.level===1 ? "大簇" : "子簇";
const hierarchyUnsplitReason = n => ({below_size_threshold:"概念较少，暂未细分",no_internal_edges:"内部连接不足，暂未细分",fewer_than_two_substantive_children:"尚未形成可区分的子簇",weak_modularity:"内部群组之间的区别不够清楚",unstable_across_seeds:"不同分群结果未形成稳定子簇"}[n?.stop_reason] || "暂未形成可确认的子簇");
function hierarchyChildrenSummary(root) {
  const children=(root.children || []).map(id=>hierarchyById.get(id)).filter(Boolean);
  const count=children.filter(n=>!n.is_residual).length,residual=children.filter(n=>n.is_residual).reduce((sum,n)=>sum+n.concept_count,0);
  return `${count} 个子簇${residual?` · 未细分 ${fmt(residual)} 个概念`:""}`;
}
const hierarchyRef = id => `${H.structure_revision}:${id}`;
const expandedRoots = new Set();
let hierarchyMode = "auto", selectedHierarchy = null;
const childColors = new Map();
for (const root of hierarchyRoots.values()) (root.children || []).forEach((id,index)=>{
  const base=ccol(root.root_id), amount=[.04,.24,-.16,.14,-.08,.30][index%6];
  const rgb=[1,3,5].map(p=>parseInt(base.slice(p,p+2),16));
  childColors.set(id,"#"+rgb.map(v=>Math.round(amount>=0?v+(255-v)*amount:v*(1+amount)).toString(16).padStart(2,"0")).join(""));
});
const hierarchyColor = n => childColors.get(n.id) || ccol(n.root_id);
const nodeColors=ND.map((_,i)=>{const path=hierarchyPaths(i);return path.length>1 ? hierarchyColor(path[path.length-1]) : ccol(CO(i));});
const nodeColor = i => nodeColors[i];
const glay = document.getElementById("glay");
const graphHeight = () => cv.clientHeight;
let showEdges = true, labelMode = 0;   // 0 自动 1 全部 2 关闭
const EDS = ED.map((e, i) => i).sort((a, b) => ED[b][2] - ED[a][2]);
const nodePositions = new Map();
const X = i => nodePositions.get(i)?.[0] ?? ND[i][3], Y = i => nodePositions.get(i)?.[1] ?? ND[i][4];
const sx = wx => (wx - view.x) * view.k + cv.clientWidth / 2;
const sy = wy => (wy - view.y) * view.k + graphHeight() / 2;
const wx = px => (px - cv.clientWidth / 2) / view.k + view.x;
const wy = py => (py - graphHeight() / 2) / view.k + view.y;

// Rank neighbors by total cross-cluster weight; density is a separate metric.
const clusterLinks = (() => {
  if (D.layout && Array.isArray(D.layout.edges)) return D.layout.edges;
  const weights = new Map();
  for (const [a,b,w] of ED) {
    const ca = CO(a), cb = CO(b); if (ca === cb) continue;
    const key = [Math.min(ca,cb),Math.max(ca,cb)].join(":");
    weights.set(key,(weights.get(key)||0)+w);
  }
  return [...weights].map(([key,weight]) => {
    const [source,target] = key.split(":").map(Number);
    return {source,target,weight,affinity:weight/Math.sqrt(Math.max(1,CM[source].size)*Math.max(1,CM[target].size))};
  });
})();
function clusterNeighbors(c) {
  return clusterLinks.filter(e => e.weight>0 && (e.source === c || e.target === c))
    .map(e => ({id:e.source === c ? e.target:e.source,weight:e.weight}))
    .sort((a,b) => b.weight-a.weight || a.id-b.id).slice(0,3);
}
function hierarchyNeighbors(id) {
  return (H?.edges || []).filter(e=>e.level===2 && e.weight>0 && (e.source===id || e.target===id))
    .map(e=>({id:e.source===id?e.target:e.source,weight:e.weight}))
    .filter(e=>hierarchyById.has(e.id)).sort((a,b)=>b.weight-a.weight || a.id.localeCompare(b.id)).slice(0,3);
}
const clusterRepresentatives = (c,limit=3) => rootRepresentativeIndices(c).slice(0,limit).map(i=>NM[i]).filter(Boolean).join(" · ");
const clusterName = (c,limit=3) => hierarchyRoots.has(c) ? hierarchyName(hierarchyRoots.get(c)) : clusterRepresentatives(c,limit) || `主题 ${c}`;
function clusterCenter(c) {
  let x=0,y=0,n=0; for(let i=0;i<N;i++) if(CO(i)===c){x+=X(i);y+=Y(i);n++;}
  return [x/Math.max(1,n),y/Math.max(1,n)];
}
function clearSelection() {
  sel=-1;selectedCluster=-1;selectedHierarchy=null;glay.classList.remove("details-open");
  document.getElementById("gside").replaceChildren();
  document.getElementById("grelations").replaceChildren();renderCommList();
}
function selectCluster(c) {
  sel=-1;selectedCluster=c;selectedHierarchy=null;expandedRoots.add(c);glay.classList.remove("details-open");hidden.delete(c);
  const nb=clusterNeighbors(c);nb.forEach(e=>hidden.delete(e.id));
  const root=hierarchyRoots.get(c),children=root?.children || [];
  document.getElementById("grelations").innerHTML = `<div class="graph-path"><button class="text-button" data-reset>全图</button><span>›</span><b>${esc(clusterName(c))}</b><button class="ui" data-focus-root="${c}">聚焦此簇</button></div>`+
    `<div class="cluster-representatives">代表概念：${esc(clusterRepresentatives(c))}</div>`+
    (root?`<div class="mut"${children.length?"":` title="${esc(hierarchyUnsplitReason(root))}"`}>${fmt(root.concept_count)} 个概念 · ${children.length ? hierarchyChildrenSummary(root) : "暂未细分"}</div>`:"")+
    `<div class="relation-neighbors">最强关联（按共现边权总和排序）： `+
    (nb.map((e,i)=>`<button class="ui" data-neighbor="${e.id}" title="代表概念：${esc(clusterRepresentatives(e.id))}">${i+1}. ${esc(clusterName(e.id))} · ${e.weight.toFixed(2)}</button>`).join(" ") || "没有跨簇连接")+"</div>";
  document.querySelectorAll("#grelations button[data-neighbor]").forEach(b=>b.onclick=()=>selectCluster(+b.dataset.neighbor));
  document.querySelector("#grelations [data-reset]").onclick=()=>{clearSelection();draw();};
  document.querySelector("#grelations [data-focus-root]").onclick=()=>focusMembers(root?.members || ND.map((_,i)=>i).filter(i=>CO(i)===c));
  renderCommList();resize();draw();
}
function selectHierarchy(id, focus=false) {
  const group=hierarchyById.get(id);if(!group)return;
  if(group.level===1){selectCluster(group.root_id);if(focus)focusMembers(group.members);return;}
  sel=-1;selectedHierarchy=id;selectedCluster=group.root_id;expandedRoots.add(group.root_id);
  glay.classList.remove("details-open");hidden.delete(group.root_id);
  const parent=hierarchyById.get(group.parent_id),nb=hierarchyNeighbors(id);
  nb.forEach(e=>hidden.delete(hierarchyById.get(e.id).root_id));
  document.getElementById("grelations").innerHTML=`<div class="graph-path"><button class="text-button" data-reset>全图</button><span>›</span><button class="text-button" data-h="${esc(parent.id)}" title="${esc(hierarchyTooltip(parent))}">${esc(hierarchyName(parent))}</button><span>›</span><b>${esc(hierarchyName(group))}</b><button class="ui" data-focus>${group.is_residual?"聚焦这些成员":"聚焦子簇"}</button></div><div class="cluster-representatives">代表概念：${esc(hierarchyRepresentatives(group))}</div><div class="mut">${hierarchyKind(group)} · ${fmt(group.concept_count)} 个概念</div><div class="relation-neighbors">最强关联（按共现边权总和排序）： ${nb.map((e,i)=>{const n=hierarchyById.get(e.id);return `<button class="ui" data-h="${esc(n.id)}" title="${esc(hierarchyTooltip(n))}">${i+1}. ${esc(hierarchyName(n))} · ${e.weight.toFixed(2)}${n.level===1?" · 大簇":""}</button>`;}).join(" ") || "没有跨子簇连接"}</div>`;
  document.querySelectorAll("#grelations [data-h]").forEach(b=>b.onclick=()=>selectHierarchy(b.dataset.h,true));
  document.querySelector("#grelations [data-reset]").onclick=()=>{clearSelection();draw();};
  document.querySelector("#grelations [data-focus]").onclick=()=>focusMembers(group.members);
  renderCommList();resize();if(focus)focusMembers(group.members);else draw();
}
function focusMembers(members) {
  if(!members?.length)return;
  let a=Infinity,b=Infinity,c=-Infinity,d=-Infinity;
  for(const i of members){a=Math.min(a,X(i));b=Math.min(b,Y(i));c=Math.max(c,X(i));d=Math.max(d,Y(i));}
  view.x=(a+c)/2;view.y=(b+d)/2;
  view.k=Math.min(k0*140,Math.min(Math.max(1,cv.clientWidth-100)/(c-a+.03),Math.max(1,graphHeight()-100)/(d-b+.03))*.9);draw();
}
function hierarchyPathHTML(i) {
  const path=hierarchyPaths(i);if(!path.length)return "";
  return `<div class="hierarchy-path"><span class="k">主题路径</span>${path.map(n=>`<button class="text-button" data-h="${esc(n.id)}" title="${esc(hierarchyTooltip(n))}">${esc(hierarchyName(n))}</button>`).join(" <span aria-hidden=\"true\">›</span> ")}${path.length===1?`<span class="mut" title="${esc(hierarchyUnsplitReason(path[0]))}"> · 未细分</span>`:""}</div><details class="hierarchy-reference"><summary>MCP 引用</summary><div class="mut">结构版本</div><code>${esc(H.structure_revision)}</code>${H.labeling_revision?`<div class="mut">命名版本</div><code>${esc(H.labeling_revision)}</code>`:""}${path.map(n=>`<div class="mut">${hierarchyKind(n)} · ${esc(hierarchyName(n))}</div><code>${esc(hierarchyRef(n.id))}</code>`).join("")}</details>`;
}
function bindHierarchyLinks(container) {
  container.querySelectorAll("[data-h]").forEach(b=>b.onclick=()=>{go("graph");onShow.graph();selectHierarchy(b.dataset.h,true);});
}
let positionRevision=0;
const hullCache=new Map();
function hierarchyGeometry(group) {
  const cached=hullCache.get(group.id);if(cached?.revision===positionRevision)return cached;
  const points=(group.members || []).map(i=>[X(i),Y(i)]).sort((a,b)=>a[0]-b[0] || a[1]-b[1]);
  if(!points.length)return null;
  const cross=(a,b,c)=>(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
  const lower=[],upper=[];
  for(const p of points){while(lower.length>1&&cross(lower[lower.length-2],lower[lower.length-1],p)<=0)lower.pop();lower.push(p);}
  for(let i=points.length-1;i>=0;i--){const p=points[i];while(upper.length>1&&cross(upper[upper.length-2],upper[upper.length-1],p)<=0)upper.pop();upper.push(p);}
  const hull=points.length<3?points:lower.slice(0,-1).concat(upper.slice(0,-1));
  let minY=Infinity,maxY=-Infinity,cx=0,cy=0;for(const p of points){minY=Math.min(minY,p[1]);maxY=Math.max(maxY,p[1]);cx+=p[0];cy+=p[1];}
  const result={revision:positionRevision,hull,x:cx/points.length,y:cy/points.length,minX:points[0][0],maxX:points[points.length-1][0],minY,maxY};
  hullCache.set(group.id,result);return result;
}
function hierarchyDisplayGroups() {
  if(!hasHierarchy)return [];
  const groups=[];
  for(const root of hierarchyRoots.values()) {
    if(hidden.has(root.root_id))continue;
    const children=(root.children || []).map(id=>hierarchyById.get(id)).filter(Boolean);
    const childrenOn=children.length && (hierarchyMode==="children" || (hierarchyMode==="auto" && (zoom()>=1.65 || selectedCluster===root.root_id)));
    groups.push({group:root,label:!childrenOn,subtle:!!childrenOn});
    if(childrenOn)children.forEach(group=>groups.push({group,label:true,subtle:false}));
  }
  return groups;
}
function drawHierarchyBounds(groups,relatedIds) {
  for(const {group,subtle} of groups) {
    const geom=hierarchyGeometry(group);if(!geom || geom.hull.length<3)continue;
    const left=sx(geom.minX),right=sx(geom.maxX),top=sy(geom.minY),bottom=sy(geom.maxY);
    if(right<0||left>cv.clientWidth||bottom<0||top>graphHeight())continue;
    const chosen=selectedHierarchy===group.id || (!selectedHierarchy&&selectedCluster===group.root_id);
    const dim=selectedHierarchy?!relatedIds.has(group.id)&&group.level===2:selectedCluster>=0&&selectedCluster!==group.root_id;
    cx2.save();cx2.strokeStyle=hierarchyColor(group);cx2.lineWidth=chosen?1.8:(group.level===1?1.1:.8);
    cx2.globalAlpha=dim?.08:chosen?.62:subtle?.10:group.level===1?.18:.30;
    cx2.setLineDash(group.level===2?[4,4]:[]);cx2.beginPath();
    geom.hull.forEach(([x,y],i)=>i?cx2.lineTo(sx(x),sy(y)):cx2.moveTo(sx(x),sy(y)));cx2.closePath();cx2.stroke();
    if(group.level===2&&!dim){cx2.globalAlpha=chosen?.045:.018;cx2.fillStyle=hierarchyColor(group);cx2.fill();}
    cx2.restore();
  }
}
function drawHierarchyLabels(groups,relatedIds) {
  const boxes=[];if(labelMode===2)return boxes;
  const ordered=groups.filter(e=>e.label).sort((a,b)=>(b.group.id===selectedHierarchy)-(a.group.id===selectedHierarchy)||b.group.concept_count-a.group.concept_count);
  cx2.save();cx2.font='700 11px "SFMono-Regular",Menlo,Consolas,monospace';cx2.textBaseline="middle";
  for(const {group} of ordered) {
    if(selectedHierarchy&&group.level===2&&!relatedIds.has(group.id))continue;
    if(selectedCluster>=0&&!selectedHierarchy&&group.root_id!==selectedCluster)continue;
    const g=hierarchyGeometry(group);if(!g)continue;
    if((g.maxX-g.minX)*view.k<42 && group.id!==selectedHierarchy)continue;
    let name=hierarchyName(group),text=name;
    while(cx2.measureText(text).width>230&&name.length>4){name=name.slice(0,-2);text=`${name}…`;}
    const tw=cx2.measureText(text).width,bx=sx((g.minX+g.maxX)/2)-tw/2,by=sy(g.minY)-13;
    const box=[bx-5,by-9,tw+10,19];
    if(box[0]<0||box[0]+box[2]>cv.clientWidth||by<10||by>graphHeight()-10)continue;
    if(boxes.some(b=>box[0]<b[0]+b[2]&&box[0]+box[2]>b[0]&&box[1]<b[1]+b[3]&&box[1]+box[3]>b[1]))continue;
    boxes.push(box);cx2.fillStyle="rgba(255,250,240,.94)";cx2.fillRect(...box);
    cx2.fillStyle=hierarchyColor(group);cx2.fillText(text,bx,by);
  }
  cx2.restore();return boxes;
}

function fitView(all = false) {
  // 用分位数而不是极值：少数孤立小簇被推得很远，按极值缩放会把主体压成一小团
  const xs = [], ys = [];
  for (let i = 0; i < N; i++) { xs.push(X(i)); ys.push(Y(i)); }
  xs.sort((p, q) => p - q); ys.sort((p, q) => p - q);
  const q = (arr, f) => arr[Math.max(0, Math.min(arr.length - 1, Math.round(arr.length * f)))];
  if (!xs.length) return;
  const a = q(xs, all?0:.015), c = q(xs, all?1:.985), b = q(ys, all?0:.015), d = q(ys, all?1:.985);
  view.x = (a + c) / 2; view.y = (b + d) / 2;
  view.k = Math.min(Math.max(1,cv.clientWidth-48) / (c - a + .1), Math.max(1,graphHeight()-48) / (d - b + .1)) * 0.92;
  if (k0 === 1) k0 = view.k;   // 记下铺满一屏时的缩放，后续一切 LOD 都按相对倍数判断
}
function sizeOf(i) { return Math.max(1.2, Math.min(9, 1.0 + Math.sqrt(DF(i)) * 0.28)); }
const zoom = () => view.k / k0;                       // 1 = 铺满一屏
const rscale = () => Math.max(.32, Math.min(2.1, .3 + zoom() * .48));
function resize() {
  const viewport=document.getElementById("gviewport"),page=document.getElementById("pg-graph");
  if(document.body.classList.contains("graph-expanded")) {
    const top=viewport.getBoundingClientRect().top+page.scrollTop;
    viewport.style.height=Math.max(240,window.innerHeight-top-62)+"px";
  } else viewport.style.removeProperty("height");
  const w = cv.clientWidth; if (!w) return false;
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.round(w * dpr); cv.height = Math.round(graphHeight() * dpr);
  cx2.setTransform(dpr, 0, 0, dpr, 0, 0);
  return true;
}
function draw() {
  const w = cv.clientWidth; if (!w) return;
  const h = graphHeight();
  cx2.clearRect(0, 0, w, h);
  cx2.fillStyle = "#fffaf0"; cx2.fillRect(0, 0, w, h);
  const k = view.k, visible = i => !hidden.has(CO(i));
  const related = new Set(selectedCluster<0?[]:[selectedCluster,...clusterNeighbors(selectedCluster).map(e=>e.id)]);
  const relatedIds=new Set(selectedHierarchy?[selectedHierarchy,...hierarchyNeighbors(selectedHierarchy).map(e=>e.id)]:[]);
  const selectedMember=i=>selectedHierarchy ? (H.node_paths[i] || []).includes(selectedHierarchy) : CO(i)===selectedCluster;
  const relatedMember=i=>selectedHierarchy ? (H.node_paths[i] || []).some(id=>relatedIds.has(id)) : related.has(CO(i));
  const displayGroups=hierarchyDisplayGroups();
  drawHierarchyBounds(displayGroups,relatedIds);

  if (showEdges) {
    const z = zoom();
    const budget = Math.round(Math.min(60000, 3500 + z * 11000));
    cx2.lineWidth = Math.min(1.2, .45 + z * .05);
    let drawn = 0;
    for (const ei of EDS) {
      if (drawn++ > budget) break;
      const e = ED[ei], a = e[0], b = e[1];
      const va = visible(a), vb = visible(b);
      if (!va && !vb) continue;
      const x1 = sx(X(a)), y1 = sy(Y(a)), x2 = sx(X(b)), y2 = sy(Y(b));
      if ((x1 < -60 && x2 < -60) || (x1 > w + 60 && x2 > w + 60) || (y1 < -60 && y2 < -60) || (y1 > h+60 && y2 > h+60)) continue;
      const dim = (!va || !vb) || (sel >= 0 && a !== sel && b !== sel) || (selectedCluster>=0 && !(selectedHierarchy&&(selectedMember(a)||selectedMember(b))));
      cx2.strokeStyle = dim ? "rgba(32,33,31,.05)" : (CO(a) === CO(b) ? nodeColor(a) + "7a" : "rgba(32,33,31,.42)");
      cx2.beginPath(); cx2.moveTo(x1, y1); cx2.lineTo(x2, y2); cx2.stroke();
    }
  }
  if(showEdges && selectedHierarchy) {
    const from=hierarchyGeometry(hierarchyById.get(selectedHierarchy));
    hierarchyNeighbors(selectedHierarchy).forEach((e,rank)=>{
      const group=hierarchyById.get(e.id),to=hierarchyGeometry(group);if(!from||!to||hidden.has(group.root_id))return;
      const x1=sx(from.x),y1=sy(from.y),x2=sx(to.x),y2=sy(to.y);
      cx2.strokeStyle=hierarchyColor(group);cx2.lineWidth=3.2-rank*.6;cx2.setLineDash([7,5]);
      cx2.beginPath();cx2.moveTo(x1,y1);cx2.lineTo(x2,y2);cx2.stroke();cx2.setLineDash([]);
    });
  } else if(showEdges && selectedCluster>=0) {
    const [a,b]=clusterCenter(selectedCluster);
    clusterNeighbors(selectedCluster).forEach((e,rank)=>{
      if(hidden.has(selectedCluster)||hidden.has(e.id))return;
      const [c,d]=clusterCenter(e.id),x1=sx(a),y1=sy(b),x2=sx(c),y2=sy(d);
      cx2.strokeStyle=ccol(e.id);cx2.lineWidth=4-rank*.7;cx2.setLineDash([9,5]);
      cx2.beginPath();cx2.moveTo(x1,y1);cx2.lineTo(x2,y2);cx2.stroke();cx2.setLineDash([]);
      const mx=(x1+x2)/2,my=(y1+y2)/2;
      cx2.fillStyle="#fffaf0";cx2.beginPath();cx2.arc(mx,my,11,0,Math.PI*2);cx2.fill();
      cx2.fillStyle=ccol(e.id);cx2.font="bold 12px monospace";cx2.textAlign="center";cx2.textBaseline="middle";cx2.fillText(String(rank+1),mx,my);cx2.textAlign="left";
    });
  }
  const order = [];
  for (let i = 0; i < N; i++) {
    const px = sx(X(i)), py = sy(Y(i));
    if (px < -20 || px > w + 20 || py < -20 || py > h+20) continue;
    order.push([i, px, py]);
  }
  order.sort((p, q) => DF(p[0]) - DF(q[0]));
  for (const [i, px, py] of order) {
    const r = sizeOf(i) * rscale();
    const on = visible(i);
    cx2.globalAlpha = on ? (selectedCluster>=0&&!relatedMember(i)?.16:1) : .12;
    cx2.beginPath(); cx2.arc(px, py, r, 0, 6.2832);
    cx2.fillStyle = i === sel ? "#e85d3f" : nodeColor(i);
    cx2.fill();
    if (r > 2.4) { cx2.lineWidth = 1; cx2.strokeStyle = "#20211f"; cx2.stroke(); }
    cx2.globalAlpha = 1;
  }
  if (labelMode !== 2) {
    const boxes = drawHierarchyLabels(displayGroups,relatedIds);
    // 每个簇先轮流出一个代表，再按中心性补位，标签才会散开而不是挤在图心
    const byC = new Map();
    for (const o of order) {
      if (!visible(o[0]) || (selectedCluster>=0&&!relatedMember(o[0]))) continue;
      const path=hierarchyPaths(o[0]);
      const c = path.length>1&&(hierarchyMode==="children"||(hierarchyMode==="auto"&&(zoom()>=1.65||selectedCluster===CO(o[0])))) ? path[path.length-1].id : CO(o[0]);
      if (!byC.has(c)) byC.set(c, []);
      byC.get(c).push(o);
    }
    for (const arr of byC.values()) arr.sort((p, q) => PR(q[0]) - PR(p[0]));
    const groupSize=c=>typeof c==="number"?CM[c].size:hierarchyById.get(c).concept_count;
    const cs = [...byC.keys()].sort((p, q) => groupSize(q)-groupSize(p));
    const cand = [];
    for (let round = 0; round < 40; round++) {
      let any = false;
      for (const c of cs) {
        if (round > 0 && groupSize(c) < 8) continue;   // 零星小簇只露一个名字
        const arr = byC.get(c);
        if (arr[round]) { cand.push(arr[round]); any = true; }
      }
      if (!any) break;
    }
    const limit = labelMode === 1 ? 900 : Math.round(Math.min(240, 14 + zoom() * 46));
    cx2.font = '700 11px "SFMono-Regular",Menlo,Consolas,monospace';
    cx2.textBaseline = "middle";
    let placed = 0;
    for (const [i, px, py] of cand) {
      if (placed >= limit) break;
      const t = NM[i]; if (t.length > 26) continue;
      const tw = cx2.measureText(t).width, r = sizeOf(i) * rscale();
      const bx = px + r + 3, by = py, bw = tw + 4, bh = 13;
      let hit = false;
      for (const o of boxes) { if (bx < o[0] + o[2] && bx + bw > o[0] && by - 6 < o[1] + o[3] && by + 7 > o[1]) { hit = true; break; } }
      if (hit) continue;
      boxes.push([bx, by - 6, bw, bh]); placed++;
      cx2.fillStyle = "rgba(255,250,240,.82)"; cx2.fillRect(bx - 2, by - 6, bw, bh);
      cx2.fillStyle = i === sel ? "#a63825" : "#20211f"; cx2.fillText(t, bx, by);
    }
  }
  document.getElementById("gstat").textContent =
    `缩放 ${zoom().toFixed(2)}× · 视野内 ${fmt(order.length)} 个节点` + (hasHierarchy?` · ${hierarchyMode==="auto"?"自动层级":hierarchyMode==="roots"?"大簇边界":"子簇边界"}`:"") + (hidden.size ? ` · 已淡出 ${hidden.size} 个簇` : "");
}
function pick(px, py) {
  let best = -1, bd = 18 * 18;
  for (let i = 0; i < N; i++) {
    if (hidden.has(CO(i))) continue;
    const dx = sx(X(i)) - px, dy = sy(Y(i)) - py, d = dx * dx + dy * dy;
    const rr = Math.max(8, sizeOf(i) * rscale() * 1.6);
    if (d < Math.min(bd, rr * rr)) { bd = d; best = i; }
  }
  return best;
}
let drag = null;
cv.addEventListener("mousedown", e => {
  const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
  const i = pick(px, py);
  drag = i >= 0 ? { node: i, px, py } : { pan: true, px, py, vx: view.x, vy: view.y };
  if (i >= 0) { sel = i; draw(); }
});
window.addEventListener("mousemove", e => {
  if (!drag) return;
  const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
  if(Math.hypot(px-drag.px,py-drag.py)>3)drag.moved=true;
  if (drag.pan) { view.x = drag.vx - (px - drag.px) / view.k; view.y = drag.vy - (py - drag.py) / view.k; }
  else { nodePositions.set(drag.node,[wx(px),wy(py)]);positionRevision++; }
  draw();
});
window.addEventListener("mouseup", () => {if(drag && !drag.pan && !drag.moved){sideOf(drag.node);draw();}drag = null;});
cv.addEventListener("wheel", e => {
  e.preventDefault();
  const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
  const bx = wx(px), by = wy(py);
  view.k *= Math.exp(-e.deltaY * 0.0016);
  view.k = Math.max(k0 * .35, Math.min(k0 * 140, view.k));
  view.x = bx - (px - cv.clientWidth / 2) / view.k;
  view.y = by - (py - graphHeight() / 2) / view.k;
  draw();
}, { passive: false });

function neighbors(i, cap) {
  const out = [];
  for (const e of ED) { if (e[0] === i) out.push([e[1], e[2], e[3]]); else if (e[1] === i) out.push([e[0], e[2], e[3]]); }
  out.sort((a, b) => b[1] - a[1]);
  return out.slice(0, cap || 22);
}
function sideOf(i) {
  selectedCluster=-1;selectedHierarchy=null;document.getElementById("grelations").replaceChildren();renderCommList();
  glay.classList.add("details-open");
  const nb = neighbors(i, 20), c = CO(i);
  const cross = nb.filter(x => CO(x[0]) !== c);
  document.getElementById("gside").innerHTML =
    `<h2>${esc(NM[i])}</h2>
     <div><span class="k">出现笔记</span><b>${fmt(DF(i))}</b></div>
     <div><span class="k">所属主题簇</span><span class="chip" style="background:${ccol(c)};border-color:${ccol(c)}">${c}</span> <span title="代表概念：${esc(clusterRepresentatives(c))}">${esc(clusterName(c,4))}</span></div>
     ${hierarchyPathHTML(i)}
     <h3>最强同现</h3>${nb.map(x => `<div style="margin:.18rem 0"><a data-go="${x[0]}">${esc(NM[x[0]])}</a> <span class="mut">${x[2]} 篇 · J=${x[1]}</span></div>`).join("") || '<div class="empty">无</div>'}
     ${cross.length ? `<h3>跨簇连接</h3>` + cross.map(x => `<div style="margin:.18rem 0"><a data-go="${x[0]}">${esc(NM[x[0]])}</a> <span class="chip soft" title="代表概念：${esc(clusterRepresentatives(CO(x[0])))}">${esc(clusterName(CO(x[0])))}</span></div>`).join("") : ""}
     <div style="margin-top:.7rem"><button class="ui" data-evo="${i}">看它的时间演变</button>${window.crossOpen ? ` <button class="ui" data-cross="${i}">在对照页看它的笔记分布</button>` : ""}</div>`;
  document.querySelectorAll("#gside a[data-go]").forEach(a => a.onclick = () => { sel = +a.dataset.go; sideOf(sel); centerOn(sel); });
  const be = document.querySelector("#gside button[data-evo]");
  if (be) be.onclick = () => { go("evolution"); loadEvo(NM[i]); };
  bindHierarchyLinks(document.getElementById("gside"));
  if (resize()) draw();
}
function centerOn(i) { view.x = X(i); view.y = Y(i); view.k = Math.max(view.k, k0 * 7); draw(); }
function renderCommList() {
  document.getElementById("gcomms").innerHTML = CM.filter(c => c.size >= 6).map(c => {
    const root=hierarchyRoots.get(c.id),children=(root?.children || []).map(id=>hierarchyById.get(id)).filter(Boolean),expanded=expandedRoots.has(c.id);
    const unsplit=root ? root.concept_count-children.reduce((sum,n)=>sum+n.concept_count,0) : 0;
    return `<div class="comm-group"><div class="comm-row"><button class="comm-select" data-c="${c.id}" aria-pressed="${selectedCluster===c.id&&!selectedHierarchy}" title="突出此簇和最强的三个邻簇；代表概念：${esc(clusterRepresentatives(c.id))}"><span class="chip ${hidden.has(c.id) ? "off" : ""}" style="background:${ccol(c.id)};border-color:${ccol(c.id)}">${c.id}</span>
     <span class="mut" style="font-size:.78rem">${fmt(c.size)} 个概念</span><br><b class="cluster-title">${esc(clusterName(c.id,5))}</b><span class="cluster-representatives">${esc(clusterRepresentatives(c.id))}</span></button>
     <label title="勾选显示，取消勾选淡出此簇"><input type="checkbox" data-visible="${c.id}" aria-label="显示主题簇 ${esc(clusterName(c.id))}" ${hidden.has(c.id)?"":"checked"}></label></div>`+
     (children.length?`<button class="child-toggle text-button" data-expand="${c.id}" aria-expanded="${expanded}" aria-controls="children-${c.id}">${expanded?"▾":"▸"} ${hierarchyChildrenSummary(root)}</button><div class="comm-children" id="children-${c.id}" ${expanded?"":"hidden"}>${children.map(n=>`<button class="comm-select child-select" data-child="${esc(n.id)}" aria-pressed="${selectedHierarchy===n.id}" title="${esc(hierarchyTooltip(n))}"><span class="child-dot" style="background:${hierarchyColor(n)}"></span><b>${esc(hierarchyName(n))}</b><span class="cluster-representatives">${esc(hierarchyRepresentatives(n))}</span><span class="child-count">${n.is_residual?"未细分 ":""}${fmt(n.concept_count)} 个概念</span></button>`).join("")}${unsplit>0?`<div class="mut child-count">另有 ${fmt(unsplit)} 个概念未细分</div>`:""}</div>`:root?`<div class="mut child-count" title="${esc(hierarchyUnsplitReason(root))}">暂未细分</div>`:"")+"</div>";
  }).join("");
  document.querySelectorAll("#gcomms button[data-c]").forEach(ch=>ch.onclick=()=>selectCluster(+ch.dataset.c));
  document.querySelectorAll("#gcomms button[data-child]").forEach(ch=>ch.onclick=()=>selectHierarchy(ch.dataset.child,true));
  document.querySelectorAll("#gcomms button[data-expand]").forEach(ch=>ch.onclick=()=>{
    const id=+ch.dataset.expand;expandedRoots.has(id)?expandedRoots.delete(id):expandedRoots.add(id);renderCommList();
  });
  document.querySelectorAll("#gcomms input[data-visible]").forEach(ch => ch.onchange = () => {
    const id = +ch.dataset.visible;
    ch.checked ? hidden.delete(id) : hidden.add(id);
    renderCommList(); draw();
  });
}
function resetFit(all) { clearSelection();resize();fitView(all);draw(); }
document.getElementById("gfit").onclick = () => resetFit(false);
document.getElementById("gall").onclick = () => resetFit(true);
document.getElementById("gclose").onclick = () => {sel=-1;glay.classList.remove("details-open");draw();};
document.getElementById("gclusters").onclick = e => {
  const closed=glay.classList.toggle("clusters-closed");
  e.currentTarget.setAttribute("aria-pressed",String(!closed));e.currentTarget.textContent=closed?"展开主题簇":"收起主题簇";
};
function setExpanded(expanded) {
  document.body.classList.toggle("graph-expanded",expanded);
  const b=document.getElementById("gexpand");b.setAttribute("aria-pressed",String(expanded));b.textContent=expanded?"退出展开":"展开图谱";
  requestAnimationFrame(()=>{if(resize()){fitView();draw();}});
}
document.getElementById("gexpand").onclick=()=>setExpanded(!document.body.classList.contains("graph-expanded"));
document.addEventListener("keydown",e=>{if(e.key==="Escape" && document.body.classList.contains("graph-expanded")){setExpanded(false);document.getElementById("gexpand").focus();}});
document.getElementById("gedges").onchange = e => { showEdges = e.target.checked; draw(); };
const hierarchyControl=document.getElementById("glevel");
hierarchyControl.disabled=!hasHierarchy;
document.getElementById("ghierarchy-hint").textContent=hasHierarchy?"同色系表示同一大簇；放大可看子簇边界与名称。未细分成员尚未形成稳定子簇，仍完整保留在图中。":"当前图尚无子簇数据，显示完整概念图。";
hierarchyControl.title=hasHierarchy?"只调整边界和标签的层级，概念节点始终保留":"此图尚无层级数据";
hierarchyControl.onchange=e=>{hierarchyMode=e.target.value;draw();};
document.getElementById("glabels").onclick = e => {
  labelMode = (labelMode + 1) % 3;
  e.target.textContent = "标签：" + ["自动", "全部", "关闭"][labelMode];
  draw();
};
document.getElementById("gq").addEventListener("keydown", e => {
  if (e.key !== "Enter") return;
  const q = e.target.value.trim().toLowerCase();
  if(!q)return;
  let i = idxOf.has(e.target.value.trim()) ? idxOf.get(e.target.value.trim()) : -1;
  if (i < 0) { for (let j = 0; j < N; j++) if (NM[j].toLowerCase().includes(q)) { i = j; break; } }
  if (i >= 0) { sel = i; hidden.delete(CO(i)); renderCommList(); centerOn(i); sideOf(i); }
});
let inited = false;
onShow.graph = () => { if (!resize()) return; if (!inited) { fitView(); renderCommList(); inited = true;
  document.getElementById("glegend").innerHTML = `<span><i style="background:${ccol(0)}"></i>点 = 概念，颜色 = 所属主题簇（左侧列表的色块；同一大簇的子簇用深浅区分）</span><span>点的大小 = 提到它的笔记篇数</span><span>线 = 两个概念出现在同一篇笔记里</span><span>“语义地图”页按“链接簇”着色时用的是同一套颜色</span>`; } draw(); };
window.addEventListener("resize", () => { if (cur === "graph" && resize()) draw(); });
let resizeFrame=0;
new ResizeObserver(()=>{
  cancelAnimationFrame(resizeFrame);
  resizeFrame=requestAnimationFrame(()=>{if(cur==="graph"&&resize())draw();});
}).observe(document.getElementById("gviewport"));

/* ---------- 笔记 ↔ 概念的对照索引：演变页与对照页共用，第一次用到时才解码 ---------- */
const XIDX = (() => {
  const SM = D.semantic, ok = !!(SM && Array.isArray(SM.members) && Array.isArray(SM.nodes) && SM.members.length === SM.nodes.length);
  let mem = null, c2n = null;
  function build() {
    if (mem || !ok) return;
    mem = SM.members.map(d => { const out = new Array(d.length); let v = 0; for (let j = 0; j < d.length; j++) { v = j ? v + d[j] : d[0]; out[j] = v; } return out; });
    c2n = Array.from({ length: N }, () => []); mem.forEach((cs, i) => cs.forEach(k => { if (k < N) c2n[k].push(i); }));
  }
  return { ok, members: () => (build(), mem || []), byConcept: () => (build(), c2n || []), notesOf: k => (build(), c2n ? c2n[k] || [] : []) };
})();

/* ---------- 语义维度随时间：一批笔记每期（季或月，随时间粒度）在各条轴上的平均位置、95% 区间、相对自身历史的偏离。演变页、语义地图的簇面板、对照页、时间地层共用 ---------- */
function dimensionTrend(noteIdx) {
  const axes = window.semanticAxes, YM = window.semanticYM;
  if (!axes || !axes.size || !YM || !noteIdx || noteIdx.length < 15) return "";
  const byQ = new Map();
  for (const i of noteIdx) { const q = GRAIN.key(YM[i]); if (!q) continue; (byQ.get(q) || byQ.set(q, []).get(q)).push(i); }
  const qs = [...byQ.keys()].sort().filter(q => byQ.get(q).length >= 5).slice(-GRAIN.max());
  if (qs.length < 3) return "";
  const sig = v => (v >= 0 ? "+" : "") + v.toFixed(1) + "σ", W = 320, H = 124, L = 34, RR = 10, T = 10, B = 30, mid = T + (H - T - B) / 2;
  const X = k => L + k * ((W - L - RR) / Math.max(1, qs.length - 1)), nmax = Math.max(...qs.map(q => byQ.get(q).length));
  let cards = "";
  for (const a of axes.values()) {
    const st = qs.map(q => { const v = byQ.get(q).map(i => a.z[i]).filter(x => !Number.isNaN(x)); if (v.length < 5) return null; const m = v.reduce((x, y) => x + y, 0) / v.length; const sd = Math.sqrt(v.reduce((x, y) => x + (y - m) * (y - m), 0) / (v.length - 1)); return { m, n: v.length, ci: 1.96 * sd / Math.sqrt(v.length), zown: null }; });
    if (st.filter(Boolean).length < 3) continue;
    const hist = [];                                  // 相对自身历史：此前至少 3 个有效期才给，与 MCP evolve 的算法一致
    st.forEach(s => { if (!s) return; if (hist.length >= 3) { const mu = hist.reduce((x, y) => x + y, 0) / hist.length, sd = Math.sqrt(hist.reduce((x, y) => x + (y - mu) * (y - mu), 0) / hist.length); if (sd > 1e-9) s.zown = (s.m - mu) / sd; } hist.push(s.m); });
    const mx = Math.max(.4, ...st.filter(Boolean).map(s => Math.abs(s.m) + s.ci)), Y = v => mid - v / mx * ((H - T - B) / 2 - 2);
    const idx = st.map((s, k) => s ? k : -1).filter(k => k >= 0), last = st[idx[idx.length - 1]];
    const band = idx.map(k => `${X(k).toFixed(1)},${Y(st[k].m + st[k].ci).toFixed(1)}`).concat(idx.slice().reverse().map(k => `${X(k).toFixed(1)},${Y(st[k].m - st[k].ci).toFixed(1)}`)).join(" ");
    const line = idx.map((k, j) => `${j ? "L" : "M"}${X(k).toFixed(1)},${Y(st[k].m).toFixed(1)}`).join("");
    const color = last.m >= 0 ? "#a63825" : "#315d86";
    const dots = idx.map(k => { const s = st[k], far = s.zown != null && Math.abs(s.zown) >= 2; return `<circle cx="${X(k).toFixed(1)}" cy="${Y(s.m).toFixed(1)}" r="${far ? 4.2 : 2.4}" fill="${far ? (s.zown > 0 ? "#a63825" : "#315d86") : "#20211f"}" ${far ? 'stroke="#20211f" stroke-width="1.2"' : ""}><title>${qs[k]}：${sig(s.m)}（±${s.ci.toFixed(2)}，${s.n} 篇）${s.zown == null ? "" : "；相对自身此前各季 z=" + (s.zown >= 0 ? "+" : "") + s.zown.toFixed(1)}</title></circle>`; }).join("");
    const bars = qs.map((q, k) => { const h = byQ.get(q).length / nmax * 12; return `<rect x="${(X(k) - 3).toFixed(1)}" y="${(H - 14 - h).toFixed(1)}" width="6" height="${h.toFixed(1)}" fill="#c7c0b0"/>`; }).join("");
    const ticks = [0, Math.floor((qs.length - 1) / 2), qs.length - 1].filter((k, j, arr) => arr.indexOf(k) === j).map(k => `<text x="${X(k).toFixed(1)}" y="${H - 2}" font-size="9" text-anchor="${k === 0 ? "start" : k === qs.length - 1 ? "end" : "middle"}" fill="#7b756a">${qs[k].slice(2)}</text>`).join("");
    cards += `<div class="dtrend"><div class="srow"><span><b>${esc(a.meta.pos_label)}</b> ↔ ${esc(a.meta.neg_label)}</span><span class="cnt">最近一${GRAIN.month() ? "个月" : "季"} ${sig(last.m)}${last.zown == null ? "" : `，相对自身历史 z ${(last.zown >= 0 ? "+" : "") + last.zown.toFixed(1)}`}</span></div>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(a.meta.name || a.meta.pos_label)} 随时间"><text x="2" y="${(Y(mx) + 8).toFixed(1)}" font-size="9" fill="#7b756a">+${mx.toFixed(1)}σ</text><text x="2" y="${(Y(-mx)).toFixed(1)}" font-size="9" fill="#7b756a">−${mx.toFixed(1)}σ</text>
      <line x1="${L}" y1="${mid}" x2="${W - RR}" y2="${mid}" stroke="#c7c0b0" stroke-dasharray="3 3"/>${bars}<polygon points="${band}" fill="${color}" opacity=".13"/><path d="${line}" fill="none" stroke="${color}" stroke-width="1.8"/>${dots}${ticks}</svg></div>`;
  }
  if (!cards) return "";
  return `<div class="dtrends">${cards}</div><div class="mut" style="font-size:.72rem">${GRAIN.per()}这批笔记在该方向上的平均位置：已扣来源基准，单位是全库标准差；浅色带是 95% 区间，底部灰条是当期篇数；放大的圆点 = 相对自身此前各期偏离超过 2 个标准差（此前至少 3 个有效期才判断）；每期不少于 5 篇才画，${qs[0]} → ${qs[qs.length - 1]}。绝对值没有含义，只看同一对象前后的变化；走势只说明材料的措辞往哪边移动，回读转折那一期的笔记再下结论。</div>`;
}

/* ---------- 时间演变 ---------- */
const EVO = D.evo;
const evoKeys = Object.keys(EVO).map(Number).sort((a, b) => DF(b) - DF(a));
document.getElementById("epick").innerHTML =
  `<option value="">从高频概念里选</option>` + evoKeys.slice(0, 400).map(i => `<option value="${i}">${NM[i]} (${DF(i)})</option>`).join("");
const EVO_M = D.evo_m || null;
function evoMonths(i) {   // 按月：[{p: "2025-07", n, s: [正, 中, 负], co: [[概念, 共现篇数]]}]；同现只数有向量的笔记
  const src = EVO_M && EVO_M[i]; if (!src || !src.length) return null;
  const YM = window.semanticYM, mem = XIDX.ok ? XIDX.members() : null, co = new Map();
  if (YM && mem) for (const j of XIDX.notesOf(i)) { const v = YM[j]; if (!v) continue; let c = co.get(v); if (!c) co.set(v, c = new Map()); for (const k of mem[j]) if (k !== i && k < N) c.set(k, (c.get(k) || 0) + 1); }
  return src.slice(-36).map(r => { const c = co.get(r[0]); return { p: `${Math.floor(r[0] / 100)}-${String(r[0] % 100).padStart(2, "0")}`, n: r[1], s: [r[2] || 0, r[3] || 0, r[4] || 0], co: c ? [...c].sort((a, b) => b[1] - a[1]).slice(0, 10) : [] }; });
}
function loadEvo(name) {
  const i = idxOf.get(name);
  const box = document.getElementById("evo");
  const monthly = GRAIN.month() && i !== undefined ? evoMonths(i) : null;
  if (GRAIN.month() && i !== undefined && EVO[i] && !monthly) {
    box.innerHTML = `<div class="box"><div class="empty">本代结构还没有按月的统计：等下一次结构构建，或把导航栏右侧的时间粒度切回“季”。</div></div>`;
    return;
  }
  if (i === undefined || !EVO[i]) {
    box.innerHTML = `<div class="box"><div class="empty">「${name}」没有预计算的演变数据（只为出现 ≥30 篇的概念预计算）。</div></div>`;
    return;
  }
  document.getElementById("eq").value = name;
  const P = monthly ? monthly.map(r => ({ p: r.p, d: [r.n, ...r.s, r.co] })) : Object.keys(EVO[i]).sort().map(q => ({ p: q, d: EVO[i][q] }));   // 每期：[篇数, 正, 中, 负, 同现]
  const qs = P.map(x => x.p), unit = monthly ? "月" : "季";
  const mx = Math.max(...P.map(x => x.d[0]));
  const rows = P.map(({ p: q, d }) => {
    const n = d[0], tot = d[1] + d[2] + d[3];
    const co = d[4].map(([j, v]) => `<a data-go="${j}">${NM[j]}</a><span class="mut">(${v})</span>`).join(" · ");
    const sent = tot ? `<div class="sent" title="正面 ${d[1]} / 中性 ${d[2]} / 负面 ${d[3]}">
        <i class="p" style="width:${d[1]/tot*100}%"></i><i class="u" style="width:${d[2]/tot*100}%"></i><i class="n" style="width:${d[3]/tot*100}%"></i></div>` : `<span class="mut">—</span>`;
    return `<tr><td><b>${q}</b></td><td style="width:120px"><div class="b" style="height:13px;width:${Math.max(3,n/mx*100)}%;background:var(--blue);border:2px solid var(--ink)"></div></td>
            <td style="width:44px">${n}</td><td style="width:110px">${sent}</td><td>${co}</td></tr>`;
  }).join("");
  const topCo = list => { const m = new Map(); list.forEach(x => x.d[4].forEach(([j, v]) => m.set(j, (m.get(j) || 0) + v))); return [...m].sort((a, b) => b[1] - a[1]).slice(0, 10).map(x => NM[x[0]]); };
  const head = monthly ? P.slice(0, 3) : P.slice(0, 1), tail = monthly ? P.slice(-3) : P.slice(-1);      // 按月时首尾各合并三个月，单月同现太稀
  const first = topCo(head), last = topCo(tail);
  const headLabel = head.length > 1 ? `${head[0].p}–${head[head.length - 1].p}` : qs[0], tailLabel = tail.length > 1 ? `${tail[0].p}–${tail[tail.length - 1].p}` : qs[qs.length - 1];
  const gone = first.filter(x => !last.includes(x)), came = last.filter(x => !first.includes(x));
  const trend = XIDX.ok ? dimensionTrend(XIDX.notesOf(i)) : "";
  const trendBox = trend ? `<div class="box"><h2>语义维度随时间</h2><div class="mut" style="font-size:.8rem;margin-bottom:.3rem">提到「${esc(NM[i])}」的笔记，${GRAIN.per()}在三个方向上的平均位置。与下面按标签统计的情绪不同，这里覆盖全部有向量的笔记。</div>${trend}${window.crossOpen ? `<div style="margin-top:.5rem"><button class="ui" data-cross="${i}">在对照页看这些笔记落在哪</button></div>` : ""}</div>` : "";
  box.innerHTML =
    `<div class="box"><h2>${NM[i]}</h2>
      <div><span class="k">出现笔记</span><b>${fmt(DF(i))}</b> <span class="k">所属簇</span><span class="chip" style="background:${ccol(CO(i))};border-color:${ccol(CO(i))}">${CO(i)}</span><span title="代表概念：${esc(clusterRepresentatives(CO(i)))}">${esc(clusterName(CO(i)))}</span>
      <span class="k">时间跨度</span>${qs[0]} → ${qs[qs.length-1]}</div></div>
     ${trendBox}
     <div class="grid g2">
      <div class="box"><h2>话语换血</h2>
        <h3>${headLabel} 有、${tailLabel} 已不在前列</h3><div>${gone.map(x=>`<span class="chip soft">${x}</span>`).join("") || '<span class="mut">无</span>'}</div>
        <h3>${tailLabel} 新进入前列</h3><div>${came.map(x=>`<span class="chip" style="background:var(--accent);border-color:var(--accent)">${x}</span>`).join("") || '<span class="mut">无</span>'}</div></div>
      <div class="box"><h2>情绪分布</h2><div class="legend"><span><i style="background:var(--green)"></i>正面</span><span><i style="background:var(--soft)"></i>中性</span><span><i style="background:var(--accent)"></i>负面</span></div>
        <div class="mut" style="font-size:.8rem">情绪来自笔记里的 #positive / #neutral / #negative 标签，只覆盖打了标签的笔记。</div></div>
     </div>
     <div class="box"><h2>逐${monthly ? "月" : "季度"}同现概念</h2>${monthly ? `<div class="mut" style="font-size:.8rem">篇数与情绪统计全部有日期的笔记；按月的同现只统计有向量的笔记，列最近 ${qs.length} 个有材料的月份。</div>` : ""}<div class="scroll"><table><thead><tr><th>${monthly ? "月份" : "季度"}</th><th>提及量</th><th>篇</th><th>情绪</th><th>同现概念（括号内为共现篇数）</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
  box.querySelectorAll("a[data-go]").forEach(a => a.onclick = () => loadEvo(NM[+a.dataset.go]));
  document.getElementById("estat").textContent = `${qs.length} 个${monthly ? "月" : "季度"}`;
}
document.getElementById("eq").addEventListener("keydown", e => { if (e.key === "Enter") loadEvo(e.target.value.trim()); });
document.getElementById("epick").onchange = e => { if (e.target.value) loadEvo(NM[+e.target.value]); };
onShow.evolution = () => { if (!document.getElementById("evo").innerHTML.trim()) loadEvo(NM[evoKeys[0]]); };
GRAIN.on(() => { const v = document.getElementById("eq").value.trim(); if (v && document.getElementById("evo").innerHTML.trim()) loadEvo(v); });

/* ---------- 桥接 ---------- */
onShow.bridges = () => {
  if (document.getElementById("br").innerHTML.trim()) return;
  const lab = c => CM[c] ? esc(clusterName(c,4)) : c;
  document.getElementById("br").innerHTML =
    `<div class="box"><h2>连接两个主题簇的概念</h2>
      <div class="mut" style="font-size:.85rem;margin-bottom:.6rem">这些概念的连接重心恰好落在两个簇之间，而不是均匀散向所有主题。它们是两个领域实际接触的地方。卖方机构名、财务术语与纯数字已排除。</div>
      <div class="scroll"><table><thead><tr><th>概念</th><th>笔记</th><th>主簇</th><th>次簇</th><th>权重分配</th></tr></thead><tbody>
      ${D.bridges.map(b => `<tr class="click"><td><a data-go="${b.i}">${NM[b.i]}</a></td><td>${b.df}</td>
        <td><span class="chip" style="background:${ccol(b.c1)};border-color:${ccol(b.c1)}">${b.c1}</span> <span style="font-size:.78rem">${lab(b.c1)}</span><span class="cluster-representatives">${esc(clusterRepresentatives(b.c1))}</span></td>
        <td><span class="chip" style="background:${ccol(b.c2)};border-color:${ccol(b.c2)}">${b.c2}</span> <span style="font-size:.78rem">${lab(b.c2)}</span><span class="cluster-representatives">${esc(clusterRepresentatives(b.c2))}</span></td>
        <td class="mut">${Math.round(b.p1*100)}% / ${Math.round(b.p2*100)}%</td></tr>`).join("")}
      </tbody></table></div></div>` + pairSummaries();
  document.querySelectorAll("#br a[data-go]").forEach(a => a.onclick = () => showConcept(+a.dataset.go));
  const ft = document.getElementById("ps-type");
  if (ft) ft.onchange = () => { const v = ft.value; document.querySelectorAll("#ps-body tr").forEach(tr => tr.style.display = !v || tr.dataset.t === v ? "" : "none"); };
};
/* 簇对关系的一句话概括：夜间构建时由模型根据簇名、概念与桥接笔记标题写成，定量列是确定性计算 */
function pairSummaries() {
  const P = D.pair_summaries;
  if (!P || !P.items || !P.items.some(r => r.summary)) return "";
  const rows = P.items.filter(r => r.summary), types = [...new Set(rows.map(r => r.relation_type))];
  const vault = () => localStorage.getItem("metalayer.vault") || "";
  const link = e => e.path ? `<a href="obsidian://open?vault=${encodeURIComponent(vault())}&file=${encodeURIComponent(e.path.replace(/\.md$/, ""))}">${esc(e.title.slice(0, 60))}</a>` : esc(e.title.slice(0, 60));
  return `<div class="box"><h2>簇与簇之间的关系（模型概括）</h2>
    <div class="mut" style="font-size:.85rem;margin-bottom:.6rem">取全库关系最强的 ${P.requested} 对主题簇（同时涉及两簇的笔记数 × 相对随机预期的倍数）。每对的一句话由 ${esc(P.model || "")} 只看簇名、概念和桥接笔记标题写成，关系类型来自固定词表，依据是它引用的笔记标题；没有看正文，不是事实核验。构建于 ${esc(P.built || "")}，${rows.length} 对有概括。</div>
    <div class="toolbar" style="margin-bottom:.5rem"><label>关系类型 <select id="ps-type"><option value="">全部</option>${types.map(t => `<option>${esc(t)}</option>`).join("")}</select></label></div>
    <div class="scroll"><table><thead><tr><th>主题簇 A</th><th>主题簇 B</th><th>桥接笔记</th><th>倍数</th><th>近 4 季 / 前 4 季</th><th>类型</th><th>模型概括</th><th>依据</th></tr></thead><tbody id="ps-body">
    ${rows.map(r => `<tr data-t="${esc(r.relation_type)}"><td>${esc(r.a.name)}</td><td>${esc(r.b.name)}</td><td>${r.bridge_notes}</td><td>${r.lift}</td><td class="mut">${r.recent_4} / ${r.previous_4}</td>
      <td style="white-space:nowrap"><span class="chip soft">${esc(r.relation_type)}</span><div class="mut" style="font-size:.7rem">${esc({ high: "把握高", medium: "把握中", low: "把握低" }[r.confidence] || "")}</div></td>
      <td>${esc(r.summary)}</td><td style="font-size:.76rem">${(r.evidence || []).map(link).join("<br>") || "—"}</td></tr>`).join("")}
    </tbody></table></div></div>`;
}

/* ---------- 概念详情 ---------- */
function showConcept(i) {
  go("concept");
  document.getElementById("cq").value = NM[i];
  const nb = neighbors(i, 30), c = CO(i);
  const hasEvo = !!EVO[i];
  document.getElementById("cc").innerHTML =
    `<div class="box"><h2>${NM[i]}</h2>
      <div><span class="k">出现笔记</span><b>${fmt(DF(i))}</b>
      <span class="k">主题簇</span><span class="chip" style="background:${ccol(c)};border-color:${ccol(c)}">${c}</span> <span title="代表概念：${esc(clusterRepresentatives(c))}">${esc(clusterName(c,6))}</span></div>
      ${hierarchyPathHTML(i)}
      <div style="margin-top:.6rem">${hasEvo ? `<button class="ui" id="cev">看时间演变</button> ` : ""}<button class="ui" id="cgr">在图谱中定位</button></div></div>
     <div class="box"><h2>最强同现概念</h2><div class="scroll"><table><thead><tr><th>概念</th><th>共现篇数</th><th>Jaccard</th><th>簇</th></tr></thead><tbody>
      ${nb.map(x => `<tr class="click"><td><a data-go="${x[0]}">${NM[x[0]]}</a></td><td>${x[2]}</td><td>${x[1]}</td>
        <td><span class="chip" style="background:${ccol(CO(x[0]))};border-color:${ccol(CO(x[0]))}">${CO(x[0])}</span><span title="代表概念：${esc(clusterRepresentatives(CO(x[0])))}">${esc(clusterName(CO(x[0])))}</span></td></tr>`).join("")}
     </tbody></table></div></div>`;
  document.querySelectorAll("#cc a[data-go]").forEach(a => a.onclick = () => showConcept(+a.dataset.go));
  bindHierarchyLinks(document.getElementById("cc"));
  const ce = document.getElementById("cev"); if (ce) ce.onclick = () => { go("evolution"); loadEvo(NM[i]); };
  document.getElementById("cgr").onclick = () => {
    go("graph");onShow.graph(); // Finish initial fit before centering on the requested concept.
    sel = i;hidden.delete(CO(i));renderCommList();if(resize()){centerOn(i);sideOf(i);}
  };
}
document.getElementById("cq").addEventListener("keydown", e => {
  if (e.key !== "Enter") return;
  const v = e.target.value.trim(), q = v.toLowerCase();
  let i = idxOf.has(v) ? idxOf.get(v) : -1;
  if (i < 0) for (let j = 0; j < N; j++) if (NM[j].toLowerCase().includes(q)) { i = j; break; }
  if (i >= 0) showConcept(i); else document.getElementById("cstat").textContent = "没有这个概念";
});
onShow.concept = () => { if (!document.getElementById("cc").innerHTML.trim()) showConcept(evoKeys[0]); };

/* ---------- 审计 ---------- */
const A = D.audit;
function link(t) { const i = idxOf.get(t); return i === undefined ? t : `<a data-go="${i}">${t}</a>`; }
function tbl(head, rows) {
  // 数字与季度列不换行，只让最后一列（长文本）自由折行
  const td = (c, i, n) => `<td${i < n - 1 ? ' style="white-space:nowrap"' : ''}>${c}</td>`;
  return `<div class="scroll" style="max-height:420px"><table><thead><tr>${head.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.map(r => `<tr>${r.map((c, i) => td(c, i, r.length)).join("")}</tr>`).join("")}</tbody></table></div>`;
}
onShow.audit = () => {
  const el = document.getElementById("au");
  if (el.innerHTML.trim() || !A) { if (!A) el.innerHTML = '<div class="empty">还没有审计数据，先跑 ml.py build</div>'; return; }
  const src = { sellside: "卖方", indep: "独立媒体", primary: "官方", expert: "专家", arxiv: "论文", internal: "自产", diary: "日记", unknown: "未标" };
  const dist = Object.entries(A.new_last_src).map(([k, v]) => `<span class="chip soft">${src[k] || k} ${v}</span>`).join(" ");
  const deps = Object.keys(A.folder_deps);
  el.innerHTML = `
  <div class="grid g2">
    <div class="box"><h2>注意力退潮</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">曾在某个季度密集出现（≥10 篇）、最近三个季度一篇都没有。</div>
      ${tbl(["概念","峰值季度","峰值篇数","总篇数","最后出现"], A.stale.map(r => [link(r.term), r.peak_q, r.peak, r.total, r.last_q]))}</div>
    <div class="box"><h2>${A.last} 进入视野的新概念</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">本季度累计达到 3 篇、且来自 ≥2 种来源。右列是最早把它带进库的那篇笔记。入口来源分布：${dist}</div>
      ${tbl(["概念","篇","入口","最早出现于"], A.new_last.map(r => [link(r.term), r.df, `<span class="chip soft">${src[r.src] || r.src}</span>`, `<span class="mut" style="font-size:.78rem">${r.first.slice(0, 70)}</span>`]))}</div>
  </div>
  <div class="grid g2">
    <div class="box"><h2>老概念的新关联</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">双方都在库里待了一年以上，却在 ${A.prev}/${A.last} 才第一次出现在同一篇笔记里、且已同现 ≥6 次。</div>
      ${tbl(["概念 A","概念 B","同现","首次","A 入库","B 入库"], A.new_links.map(r => [link(r.a), link(r.b), r.n, r.first, r.a_since, r.b_since]))}</div>
    <div class="box"><h2>卖方依赖</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">≥30 篇、≥75% 来自卖方研报、官方/专家/论文来源为零的实体。</div>
      ${tbl(["实体","篇","卖方占比","独立媒体"], A.sellside_only.map(r => [link(r.term), r.df, Math.round(r.share * 100) + "%", r.indep]))}</div>
  </div>
  <div class="grid g2">
    <div class="box"><h2>研究空洞</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">反复出现（≥80 篇）却没有一篇以它命名的笔记。有些是别名未合并（Google / Alphabet），其余是真的没有专题。</div>
      <div>${A.holes.map(r => `${link(r.term)}<span class="mut">(${r.df})</span>`).join(" · ")}</div></div>
    <div class="box"><h2>一手基础</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">官方材料、专家访谈、论文合计占 ≥40% 的概念。</div>
      ${tbl(["概念","篇","一手占比","官方","专家","论文"], A.primary_heavy.slice(0, 50).map(r => [link(r.term), r.df, Math.round(r.share * 100) + "%", r.primary, r.expert, r.arxiv]))}</div>
  </div>
  <div class="box"><h2>公司文件夹的对外依赖</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">研究这家公司时用到、但 85% 以上笔记住在别的文件夹里的概念。</div>
    <div class="toolbar"><select id="dep-pick">${deps.map(c => `<option value="${c}">${c}（${A.folder_deps[c].notes} 篇）</option>`).join("")}</select></div><div id="dep-body"></div></div>`;
  const renderDep = c => {
    const v = A.folder_deps[c];
    document.getElementById("dep-body").innerHTML = tbl(["概念","文件夹内","全库","占比","主要住在"], v.rows.map(r => [link(r.term), r.inside, r.total, Math.round(r.share * 100) + "%", `<span class="mut" style="font-size:.78rem">${r.home}</span>`]));
    document.querySelectorAll("#dep-body a[data-go]").forEach(a => a.onclick = () => showConcept(+a.dataset.go));
  };
  document.getElementById("dep-pick").onchange = e => renderDep(e.target.value);
  renderDep(deps[0]);
  document.querySelectorAll("#au a[data-go]").forEach(a => a.onclick = () => showConcept(+a.dataset.go));
};

/* ---------- 语义地图：每个点是一篇笔记，位置由向量相似度决定，簇由近邻网分出 ---------- */
(() => {
  const SM = D.semantic;
  if (!SM || SM.version !== "semantic-clusters-1.0") {
    onShow.semantic = () => { document.getElementById("sside").innerHTML = '<div class="empty">本代结构没有语义层：等下一次夜间构建，或该代构建时语义层被关闭。</div>'; };
    return;
  }
  const NN = SM.nodes, R = SM.roots, S = SM.subs, PATHS = SM.paths, TITLES = SM.titles, KNN = SM.knn, C = SM.contrast || {};
  const cv = document.getElementById("scv"), ctx = cv.getContext("2d"), tip = document.getElementById("stip"), wrap = document.getElementById("sviewport");
  const tone = (hex, amount) => "#" + [1, 3, 5].map(k => { const v = parseInt(hex.slice(k, k + 2), 16); return Math.round(amount >= 0 ? v + (255 - v) * amount : v * (1 + amount)).toString(16).padStart(2, "0"); }).join("");
  /* 调色板只有 16 色：第 17–32 个用浅一档，第 33–48 个用深一档，之后循环；同色的两类靠图例点选区分 */
  const col = i => { const k = ((i % PAL.length) + PAL.length) % PAL.length, tier = Math.floor(Math.max(i, 0) / PAL.length) % 3; return tier === 0 ? PAL[k] : tone(PAL[k], tier === 1 ? .42 : -.32); };
  /* 链接簇的颜色与“图谱”页一致：同一个簇在两页是同一种颜色 */
  const linkNode = k => (k >= 0 && hasHierarchy) ? hierarchyById.get(SM.link_ids[k]) : null;
  const linkCol = k => { const n = linkNode(k); return n ? hierarchyColor(n) : (k < 0 ? "#c9c4b4" : col(k)); };
  const yearCol = y => { if (!y) return "#b8b3a3"; const t = Math.max(0, Math.min(1, (y - 2022) / 4)); return `hsl(${210 - 170 * t},70%,${58 - 10 * t}%)`; };
  const concepts = (c, n) => (c.concept_counts || []).slice(0, n).map(x => x[0]);
  const cname = c => c.display_name || concepts(c, 2).join(" / ") || c.id;
  const cfull = c => (c.display_name ? `${c.display_name}（${concepts(c, 3).join(" · ")}）` : concepts(c, 3).join(" · ")) || c.id;
  const vaultInput = document.getElementById("svault");
  vaultInput.value = localStorage.getItem("metalayer.vault") || "";
  vaultInput.onchange = () => localStorage.setItem("metalayer.vault", vaultInput.value.trim());
  const obs = p => `obsidian://open?vault=${encodeURIComponent(vaultInput.value.trim())}&file=${encodeURIComponent(p.replace(/\.md$/, ""))}`;
  let mode = "root", showHulls = true, showLabels = true, sel = -1, selCluster = null, hl = new Set(), matches = new Set(), focus = null, focusKey = null;
  let view = { k: 1, x: 0, y: 0 }, W = 0, H = 0, k0 = 1, inited = false, grid = null, cell = 12;
  const sx = x => x * view.k + view.x, sy = y => y * view.k + view.y, zoom = () => view.k / k0;
  function resize() {
    const dpr = window.devicePixelRatio || 1; W = wrap.clientWidth; H = wrap.clientHeight;
    if (!W || !H) return false;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); grid = null; return true;
  }
  function fitAll() {
    let minx = Infinity, maxx = -Infinity, miny = Infinity, maxy = -Infinity;
    for (const n of NN) { if (n[0] < minx) minx = n[0]; if (n[0] > maxx) maxx = n[0]; if (n[1] < miny) miny = n[1]; if (n[1] > maxy) maxy = n[1]; }
    k0 = Math.min(W / (maxx - minx + 40), H / (maxy - miny + 40)); view = { k: k0, x: W / 2 - (minx + maxx) / 2 * k0, y: H / 2 - (miny + maxy) / 2 * k0 };
  }
  function fitTo(pts) {
    if (!pts.length) return;
    let minx = Infinity, maxx = -Infinity, miny = Infinity, maxy = -Infinity;
    for (const p of pts) { if (p[0] < minx) minx = p[0]; if (p[0] > maxx) maxx = p[0]; if (p[1] < miny) miny = p[1]; if (p[1] > maxy) maxy = p[1]; }
    const k = Math.min(W / (maxx - minx + 60), H / (maxy - miny + 60), k0 * 12); view = { k, x: W / 2 - (minx + maxx) / 2 * k, y: H / 2 - (miny + maxy) / 2 * k };
  }
  /* 语义维度轴：分数先扣来源基准，再除以全库标准差；颜色在 ±2.5 个标准差之间从蓝（负极）过渡到红（正极） */
  const AX = SM.axes && SM.axes.status === "ok" ? SM.axes : null, axes = new Map();
  function addAxis(id, meta, raw, passage) {
    const z = new Float32Array(NN.length), sd = meta.std || 1;
    for (let i = 0; i < NN.length; i++) {
      const v = raw[i]; if (v == null) { z[i] = NaN; continue; }
      const b = meta.baseline && meta.baseline[SM.src_names[NN[i][4]]];
      z[i] = (v / 10000 - (b == null ? (meta.mean || 0) : b)) / sd;
    }
    axes.set(id, { meta, z, raw, passage: passage || null });          // passage：公司页提及句在这条维度上的分数，自定义维度才有
  }
  if (AX) for (const a of AX.axes) addAxis(a.id, a, AX.scores[a.id]);
  const YM = AX && AX.ym ? AX.ym : null;
  window.semanticAxes = axes; window.semanticYM = YM;          // 自定义维度算出来后也进这张表，走势图随之多一条
  const axisColor = v => { if (Number.isNaN(v)) return "#e4dfd0"; const t = Math.max(-1, Math.min(1, v / 2.5)), a = t < 0 ? [49, 93, 134] : [166, 56, 37], m = [217, 212, 196], k = Math.abs(t); return `rgb(${Math.round(m[0] + (a[0] - m[0]) * k)},${Math.round(m[1] + (a[1] - m[1]) * k)},${Math.round(m[2] + (a[2] - m[2]) * k)})`; };
  const curAxis = () => mode.startsWith("axis:") ? axes.get(mode.slice(5)) : null;
  const sig = v => Number.isNaN(v) ? "—" : (v >= 0 ? "+" : "") + v.toFixed(1) + "σ";
  function color(i) { const n = NN[i]; const ax = curAxis(); if (ax) return axisColor(ax.z[i]); if (mode === "root") return col(n[2]); if (mode === "sub") return n[3] < 0 ? "#c9c4b4" : col(n[3]); if (mode === "link") return linkCol(n[6]); if (mode === "src") return col(n[4]); return yearCol(n[5]); }
  function drawHull(c, fill, stroke, lw) {
    if (!c.hull || c.hull.length < 3) return;
    ctx.beginPath(); c.hull.forEach((p, i) => i ? ctx.lineTo(sx(p[0]), sy(p[1])) : ctx.moveTo(sx(p[0]), sy(p[1]))); ctx.closePath();
    if (fill) { ctx.fillStyle = fill; ctx.fill(); } if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
  }
  function label(text, x, y, size, boxes, strong) {
    ctx.font = `${strong ? "700" : "500"} ${size}px ${getComputedStyle(document.body).fontFamily}`;
    const w = ctx.measureText(text).width + 10, h = size + 8, bx = x - w / 2, by = y - h / 2;
    for (const b of boxes) if (!(bx > b.x + b.w || bx + w < b.x || by > b.y + b.h || by + h < b.y)) return false;
    boxes.push({ x: bx, y: by, w, h });
    ctx.fillStyle = "rgba(255,250,240,.9)"; ctx.strokeStyle = "#20211f"; ctx.lineWidth = strong ? 1.2 : .7; ctx.fillRect(bx, by, w, h); ctx.strokeRect(bx, by, w, h);
    ctx.fillStyle = "#20211f"; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillText(text, x, y); return true;
  }
  function draw() {
    if (!W) return;
    ctx.fillStyle = "#fffaf0"; ctx.fillRect(0, 0, W, H); const z = zoom();
    if (showHulls) {
      for (const r of R) { const on = selCluster && selCluster.level === 1 && selCluster.id === r.id; drawHull(r, on ? "rgba(232,93,63,.10)" : "rgba(32,33,31,.035)", on ? "#e85d3f" : "rgba(32,33,31,.25)", on ? 1.6 : .8); }
      if (z > 1.5) for (const s of S) { const on = selCluster && selCluster.level === 2 && selCluster.id === s.id; drawHull(s, on ? "rgba(232,93,63,.12)" : null, on ? "#e85d3f" : "rgba(32,33,31,.35)", on ? 1.6 : .6); }
    }
    const r = Math.max(1.1, Math.min(6, 1.2 + z * .6));
    for (let i = 0; i < NN.length; i++) {
      const n = NN[i], x = sx(n[0]), y = sy(n[1]); if (x < -10 || y < -10 || x > W + 10 || y > H + 10) continue;
      const dim = (sel >= 0 && !(i === sel || hl.has(i))) || (matches.size && !matches.has(i)) || (focus && !focus.has(i));
      ctx.globalAlpha = dim ? .16 : .85; ctx.fillStyle = color(i); ctx.beginPath(); ctx.arc(x, y, r, 0, 6.283); ctx.fill();
    }
    ctx.globalAlpha = 1;
    if (matches.size) { ctx.strokeStyle = "#20211f"; ctx.lineWidth = 1.2; for (const i of matches) { ctx.beginPath(); ctx.arc(sx(NN[i][0]), sy(NN[i][1]), r + 3, 0, 6.283); ctx.stroke(); } }
    if (sel >= 0) {
      ctx.strokeStyle = "#e85d3f"; ctx.lineWidth = 1.3;
      for (const j of hl) { ctx.beginPath(); ctx.moveTo(sx(NN[sel][0]), sy(NN[sel][1])); ctx.lineTo(sx(NN[j][0]), sy(NN[j][1])); ctx.stroke(); ctx.beginPath(); ctx.arc(sx(NN[j][0]), sy(NN[j][1]), r + 2, 0, 6.283); ctx.stroke(); }
      ctx.fillStyle = "#e85d3f"; ctx.beginPath(); ctx.arc(sx(NN[sel][0]), sy(NN[sel][1]), r + 3, 0, 6.283); ctx.fill();
    }
    if (showLabels) {
      const boxes = [];
      for (const c of [...R].sort((a, b) => b.size - a.size)) { if (c.size < 40) continue; label(cname(c), sx(c.cx), sy(c.cy), z > 1.5 ? 12 : 11, boxes, true); }
      if (z > 1.8) for (const c of [...S].sort((a, b) => b.size - a.size)) label(cname(c), sx(c.cx), sy(c.cy), 10, boxes, false);
    }
  }
  function buildGrid() { grid = new Map(); for (let i = 0; i < NN.length; i++) { const k = Math.floor(sx(NN[i][0]) / cell) + "," + Math.floor(sy(NN[i][1]) / cell); (grid.get(k) || grid.set(k, []).get(k)).push(i); } }
  function pick(px, py) {
    if (!grid) buildGrid(); const gx = Math.floor(px / cell), gy = Math.floor(py / cell); let best = -1, bd = 64;
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) { const arr = grid.get((gx + dx) + "," + (gy + dy)); if (!arr) continue; for (const i of arr) { const d = (sx(NN[i][0]) - px) ** 2 + (sy(NN[i][1]) - py) ** 2; if (d < bd) { bd = d; best = i; } } }
    return best;
  }
  let drag = null;
  cv.addEventListener("pointerdown", e => { drag = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y, moved: false }; cv.setPointerCapture(e.pointerId); cv.style.cursor = "grabbing"; });
  cv.addEventListener("pointermove", e => {
    const rect = cv.getBoundingClientRect();
    if (drag) { const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true; view.x = drag.vx + dx; view.y = drag.vy + dy; grid = null; draw(); return; }
    const i = pick(e.clientX - rect.left, e.clientY - rect.top);
    if (i < 0) { tip.style.display = "none"; return; }
    const n = NN[i]; tip.style.display = "block"; tip.style.left = (e.clientX - rect.left + 14) + "px"; tip.style.top = (e.clientY - rect.top + 14) + "px";
    tip.innerHTML = `<span class="sw" style="background:${color(i)}"></span> <b>${esc(TITLES[i])}</b><br><span class="mut">${esc(PATHS[i].split("/").slice(0, 5).join("/"))}</span><br>大簇：${esc(cname(R[n[2]]))}${n[3] >= 0 ? "<br>子簇：" + esc(cname(S[n[3]])) : ""}<br>${n[5] || ""} · ${esc(SM.src_names[n[4]])}${n[6] >= 0 ? " · 链接簇：" + esc(SM.link_names[n[6]]) : ""}${axes.size ? "<br>" + [...axes.values()].map(a => `${esc(a.meta.name)} ${sig(a.z[i])}`).join(" · ") : ""}`;
  });
  cv.addEventListener("pointerup", e => { if (!drag) return; const moved = drag.moved; drag = null; cv.style.cursor = "grab"; if (!moved) { const rect = cv.getBoundingClientRect(); const i = pick(e.clientX - rect.left, e.clientY - rect.top); if (i >= 0) selectNote(i); } });
  cv.addEventListener("pointerleave", () => { tip.style.display = "none"; });
  cv.addEventListener("wheel", e => { e.preventDefault(); const rect = cv.getBoundingClientRect(), mx = e.clientX - rect.left, my = e.clientY - rect.top; const f = Math.exp(-e.deltaY * .0015); const nk = Math.max(k0 * .5, Math.min(k0 * 60, view.k * f)); const s = nk / view.k; view.x = mx - (mx - view.x) * s; view.y = my - (my - view.y) * s; view.k = nk; grid = null; draw(); }, { passive: false });
  const bars = (pairs, total) => { const mx = Math.max(...pairs.map(p => p[1]), 1); return pairs.map(p => `<div class="sbar"><i style="width:${Math.round(90 * p[1] / mx)}px"></i><span title="${esc(p[0])}">${esc(p[0])}</span><span class="cnt">${p[1]}${total ? " · " + Math.round(100 * p[1] / total) + "%" : ""}</span></div>`).join(""); };
  const linkName = g => { const k = SM.link_ids.indexOf(g); return k >= 0 ? SM.link_names[k] : g; };
  function selectNote(i) {
    sel = i; hl = new Set(KNN[i]); const n = NN[i];
    const sw = c => `<span class="sw" style="background:${c}"></span> `;
    let h = `<h3>笔记</h3><div><a href="${obs(PATHS[i])}">${esc(TITLES[i])}</a></div><div class="mut" style="font-size:.74rem">${esc(PATHS[i])}</div>`;
    h += `<div class="srow"><span>${sw(col(n[4]))}来源：${esc(SM.src_names[n[4]])}</span><span>${sw(yearCol(n[5]))}材料年份：${n[5] || "无日期"}</span></div>`;
    h += `<h3>所在簇</h3><div>${sw(col(n[2]))}语义大簇：<a data-c="${R[n[2]].id}" class="chip soft">${esc(cname(R[n[2]]))}</a></div>${n[3] >= 0 ? `<div>${sw(col(n[3]))}语义子簇：<a data-c="${S[n[3]].id}" class="chip soft">${esc(cname(S[n[3]]))}</a></div>` : ""}<div>${sw(linkCol(n[6]))}链接簇：<span class="chip soft">${n[6] >= 0 ? esc(SM.link_names[n[6]]) : "无（概念少于 3 个）"}</span></div><div class="mut" style="font-size:.72rem">色块 = 这篇笔记在对应着色方式下的颜色。</div>${window.crossOpen ? `<div style="margin-top:.4rem"><button class="ui" data-cross-note="${i}">在对照页看它提到的概念</button></div>` : ""}`;
    if (axes.size) h += `<h3>语义维度</h3>` + [...axes.values()].map(a => `<div class="srow"><span>${esc(a.meta.pos_label)} ↔ ${esc(a.meta.neg_label)}</span><span class="cnt">${sig(a.z[i])}</span></div>`).join("") + `<div class="mut" style="font-size:.72rem">已扣来源基准，单位是全库标准差；正值偏向前一极。</div>`;
    h += `<h3>最相似的笔记</h3>` + KNN[i].map(j => { const m = NN[j]; return `<div class="snb" data-i="${j}"><b>${m[5] || ""}</b>${esc(TITLES[j])}<div class="mut" style="font-size:.72rem">${m[2] === n[2] ? "同一大簇" : "大簇：" + esc(cname(R[m[2]]))}${m[3] >= 0 && m[3] !== n[3] ? " · 子簇：" + esc(cname(S[m[3]])) : ""}</div></div>`; }).join("");
    const side = document.getElementById("sside"); side.innerHTML = h;
    side.querySelectorAll(".snb").forEach(el => el.onclick = () => { const j = +el.dataset.i; view.x += W / 2 - sx(NN[j][0]); view.y += H / 2 - sy(NN[j][1]); grid = null; selectNote(j); });
    side.querySelectorAll("a[data-c]").forEach(el => el.onclick = () => showCluster(byId.get(el.dataset.c)));
    draw();
  }
  const byId = new Map([...R, ...S].map(c => [c.id, c]));
  const membersOf = c => { const k = c.level === 1 ? 2 : 3, pos = (c.level === 1 ? R : S).indexOf(c), out = []; for (let i = 0; i < NN.length; i++) if (NN[i][k] === pos) out.push(i); return out; };
  function axisTrend(c) { const t = dimensionTrend(membersOf(c)); return t ? `<h3>语义维度随时间</h3>` + t : ""; }
  function showAxis(id) {
    const a = axes.get(id); if (!a) return; const m = a.meta; sel = -1; hl = new Set(); selCluster = null;
    const rank = R.map(r => { const v = membersOf(r).map(i => a.z[i]).filter(x => !Number.isNaN(x)); return v.length >= 20 ? [r, v.reduce((x, y) => x + y, 0) / v.length, v.length] : null; }).filter(Boolean).sort((x, y) => y[1] - x[1]);
    const noteRow = t => { const i = t.i != null ? t.i : t[0]; return `<div class="snb srow" data-i="${i}"><span>${esc(TITLES[i])}</span><span class="cnt">${sig(a.z[i])}</span></div>`; };
    let h = `<h3>语义维度</h3><div style="font-weight:700">${esc(m.pos_label)} ↔ ${esc(m.neg_label)}</div><div class="mut" style="font-size:.76rem">锚句 ${m.anchors[0]} + ${m.anchors[1]} 句；有分数的笔记 ${fmt(m.covered)} 篇${m.validation ? `；对${esc(m.validation.against)}的区分度 ${m.validation.auc}` : ""}。绝对值没有含义，看同一对象前后的变化、以及簇与簇的相对位置。</div>`;
    h += `<h3>最偏「${esc(m.pos_label)}」的笔记</h3>${(m.top || []).slice(0, 10).map(noteRow).join("")}<h3>最偏「${esc(m.neg_label)}」的笔记</h3>${(m.bottom || []).slice(0, 10).map(noteRow).join("")}`;
    if (rank.length) h += `<h3>各语义大簇的平均位置</h3>` + rank.map(([r, v, n]) => `<div class="snb srow" data-c="${r.id}"><span><span class="sw" style="background:${axisColor(v * 2.5)}"></span> ${esc(cname(r))}</span><span class="cnt">${sig(v)} · ${n} 篇</span></div>`).join("") + `<div class="mut" style="font-size:.72rem">色块按簇均值放大 2.5 倍着色，便于比较。</div>`;
    const side = document.getElementById("sside"); side.innerHTML = h;
    side.querySelectorAll(".snb[data-i]").forEach(el => el.onclick = () => { const j = +el.dataset.i; view.x += W / 2 - sx(NN[j][0]); view.y += H / 2 - sy(NN[j][1]); grid = null; selectNote(j); });
    side.querySelectorAll("[data-c]").forEach(el => el.onclick = () => { const t = byId.get(el.dataset.c); if (t) showCluster(t); });
    draw();
  }
  /* 图例：每种着色方式都说明“颜色 = 什么”，带篇数；点一项只突出这一类，再点一次取消 */
  const MODE_NAME = { root: "语义大簇", sub: "语义子簇", link: "链接簇（与“图谱”页同色）", src: "来源类型", year: "材料年份" };
  function legendGroups() {
    const count = (k) => { const c = new Map(); for (const n of NN) c.set(n[k], (c.get(n[k]) || 0) + 1); return c; };
    if (mode === "src") { const c = count(4); return [{ items: SM.src_names.map((name, k) => ({ key: "src:" + k, label: name, color: col(k), n: c.get(k) || 0, test: n => n[4] === k })).filter(x => x.n).sort((a, b) => b.n - a.n) }]; }
    if (mode === "year") { const c = count(5); return [{ items: [...c.keys()].sort((a, b) => b - a).map(y => ({ key: "year:" + y, label: y ? y + " 年" : "无日期", color: yearCol(y), n: c.get(y), test: n => n[5] === y })) }]; }
    if (mode === "link") {
      const c = count(6), byRoot = new Map();
      SM.link_ids.forEach((id, k) => { const node = linkNode(k), root = node ? node.root_id : -1; (byRoot.get(root) || byRoot.set(root, []).get(root)).push({ key: "link:" + k, label: SM.link_names[k], color: linkCol(k), n: c.get(k) || 0, test: n => n[6] === k }); });
      const groups = [...byRoot.entries()].map(([root, items]) => ({ title: root >= 0 ? clusterName(root) : "其他", color: root >= 0 ? ccol(root) : "#c9c4b4", n: items.reduce((a, x) => a + x.n, 0), key: "linkroot:" + root, test: n => n[6] >= 0 && (linkNode(n[6]) || {}).root_id === root, items: items.filter(x => x.n).sort((a, b) => b.n - a.n) })).sort((a, b) => b.n - a.n);
      groups.forEach(g => { if (g.items.length === 1 && g.items[0].label === g.title) g.items = []; });      // 没有子簇的大簇只列一行
      groups.push({ items: [{ key: "link:none", label: "没有链接簇（概念少于 3 个）", color: "#c9c4b4", n: c.get(-1) || 0, test: n => n[6] < 0 }] });
      return groups;
    }
    return null;
  }
  function buildLegend() {
    const box = document.getElementById("slegend"), ax = curAxis(), groups = legendGroups();
    let h = `<div class="mut" style="font-size:.74rem;margin-bottom:.35rem">颜色 = ${esc(ax ? ax.meta.name : MODE_NAME[mode])}</div>`;
    if (ax) h += `<div class="mut" style="font-size:.74rem">蓝 = 偏「${esc(ax.meta.neg_label)}」，红 = 偏「${esc(ax.meta.pos_label)}」，灰白 = 没有向量。</div>`;
    else if (!groups) h += `<div class="mut" style="font-size:.74rem">每个${mode === "root" ? "大簇" : "子簇"}一种颜色，色块见下方“语义簇”列表${mode === "root" ? "（子簇行沿用所属大簇的颜色）" : "（大簇行不填色）"}；点簇名定位。${mode === "sub" ? "灰色 = 所在大簇没有再细分。" : ""}簇多于 16 个时颜色会按明暗重复使用。</div>`;
    else {
      const row = (x, cls) => `<div class="slg ${cls || ""} ${focusKey === x.key ? "on" : ""}" data-k="${esc(x.key)}"><span class="sw" style="background:${x.color}"></span><span title="${esc(x.label || x.title)}">${esc(x.label || x.title)}</span><span class="cnt">${fmt(x.n)}</span></div>`;
      h += groups.map(g => (g.title ? row(g, "hd") : "") + g.items.map(x => row(x, g.title ? "sub" : "")).join("")).join("") + `<div class="mut" style="font-size:.72rem;margin-top:.35rem">数字是笔记篇数。点一项只突出这一类，再点一次取消。</div>`;
    }
    box.innerHTML = h;
    const all = new Map(); (groups || []).forEach(g => { if (g.key) all.set(g.key, g); g.items.forEach(x => all.set(x.key, x)); });
    box.querySelectorAll(".slg").forEach(el => el.onclick = () => {
      const x = all.get(el.dataset.k); if (!x) return;
      if (focusKey === x.key) { focus = null; focusKey = null; } else { focus = new Set(); for (let i = 0; i < NN.length; i++) if (x.test(NN[i])) focus.add(i); focusKey = x.key; }
      document.getElementById("sstat").textContent = focus ? `突出「${x.label || x.title}」${fmt(focus.size)} 篇` : `${fmt(SM.stats.notes)} 篇 · ${R.length} 大簇 · ${S.length} 子簇`;
      buildLegend(); draw();
    });
  }
  function syncAxisUi() {
    const a = curAxis(), box = document.getElementById("saxis"); box.style.display = a ? "block" : "none"; if (!a) return;
    document.getElementById("saxis-neg").textContent = "◀ " + a.meta.neg_label; document.getElementById("saxis-pos").textContent = a.meta.pos_label + " ▶";
    document.getElementById("saxis-note").textContent = "已扣来源基准；颜色在 ±2.5 个全库标准差处封顶；灰白 = 没有向量";
  }
  function addAxisOption(id, name) { const selEl = document.getElementById("smode"); if ([...selEl.options].some(o => o.value === "axis:" + id)) return; const o = document.createElement("option"); o.value = "axis:" + id; o.textContent = "维度：" + name; selEl.appendChild(o); }
  for (const a of axes.values()) addAxisOption(a.meta.id, a.meta.name);
  document.getElementById("saxis-info").onclick = () => { if (mode.startsWith("axis:")) showAxis(mode.slice(5)); };
  /* 自定义维度：锚句发给服务取向量并现算全库分数；锚句保存在本浏览器 */
  (() => {
    const $ = id => document.getElementById(id), KEY = "metalayer.axes", stat = $("sc-stat");
    const load = () => { try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch (e) { return []; } };
    const save = list => localStorage.setItem(KEY, JSON.stringify(list));
    const lines = t => t.split(/\n/).map(x => x.trim()).filter(Boolean);
    function refresh(pick) { const list = load(); $("sc-saved").innerHTML = `<option value="">（新建）</option>` + list.map((a, k) => `<option value="${k}">${esc(a.name)}</option>`).join(""); if (pick != null) $("sc-saved").value = String(pick); }
    $("sc-saved").onchange = e => { const a = load()[+e.target.value]; if (!a) return; $("sc-name").value = a.name; $("sc-posl").value = a.pos_label || ""; $("sc-negl").value = a.neg_label || ""; $("sc-pos").value = a.pos.join("\n"); $("sc-neg").value = (a.neg || []).join("\n"); };
    $("sc-del").onclick = () => { const k = $("sc-saved").value; if (k === "") return; const list = load(); list.splice(+k, 1); save(list); refresh(); stat.textContent = "已删除。"; };
    $("sc-run").onclick = async () => {
      const spec = { name: $("sc-name").value.trim() || "自定义维度", pos_label: $("sc-posl").value.trim() || "正极", neg_label: $("sc-negl").value.trim() || "负极", pos: lines($("sc-pos").value), neg: lines($("sc-neg").value) };
      if (!spec.pos.length) { stat.textContent = "正极至少要一句锚句。"; return; }
      if (!spec.neg.length) spec.neg_label = "无";
      if (location.protocol === "file:") { stat.textContent = "自定义维度需要通过服务地址打开 Dashboard（/dashboard），本地文件无法请求服务。"; return; }
      stat.textContent = "计算中：取锚句向量并给全库打分…"; $("sc-run").disabled = true;
      try {
        const tok = new URLSearchParams(location.search).get("token");
        const res = await fetch("/dashboard/axis" + (tok ? "?token=" + encodeURIComponent(tok) : ""), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec) });
        const out = await res.json();
        if (!res.ok || out.status !== "ok") throw new Error(out.detail || out.error || ("HTTP " + res.status));
        if (out.built !== SM.built || out.notes !== NN.length) throw new Error("页面不是最新一代结构，请先刷新页面再算");
        const id = "custom:" + spec.name; out.axis.id = id; addAxis(id, out.axis, out.scores, out.passage); addAxisOption(id, spec.name);
        const list = load().filter(a => a.name !== spec.name); list.push(spec); save(list); refresh(list.length - 1);
        $("smode").value = "axis:" + id; mode = "axis:" + id; focus = null; focusKey = null; syncAxisUi(); buildLegend(); buildTree(); showAxis(id);
        stat.textContent = `完成：${fmt(out.axis.covered)} 篇有分数，两极余弦 ${out.axis.pole_cosine == null ? "—" : out.axis.pole_cosine}（越接近 1 说明两组锚句越像，轴越不可靠）。`;
      } catch (err) { stat.textContent = "没算成：" + err.message; }
      $("sc-run").disabled = false;
    };
    refresh();
  })();
  GRAIN.on(() => { if (selCluster) showCluster(selCluster); });
  function showCluster(c) {
    selCluster = c; sel = -1; hl = new Set();
    const q = GRAIN.month() && YM ? (() => { const m = new Map(); membersOf(c).forEach(i => { const k = GRAIN.key(YM[i]); if (k) m.set(k, (m.get(k) || 0) + 1); }); return [...m].sort((a, b) => a[0] < b[0] ? -1 : 1).slice(-24); })() : Object.entries(c.quarters || {});
    let h = `<h3>${c.level === 1 ? "语义大簇" : "语义子簇"} · ${c.size} 篇</h3><div style="font-weight:700">${esc(cfull(c))}</div>${c.label_status ? `<div class="mut" style="font-size:.74rem">名称由模型概括（${esc(c.label_status)}），依据：${esc((c.label_evidence || []).join("、"))}</div>` : ""}`;
    h += `<div style="margin-top:.3rem">${concepts(c, 8).map(x => `<span class="chip soft">${esc(x)}</span>`).join("")}</div>`;
    if (c.level === 2) h += `<div class="mut">所属大簇：<a data-c="${c.root}">${esc(cname(byId.get(c.root)))}</a></div>`;
    h += `<h3>代表笔记</h3>${(c.reps || []).map(r => `<div class="snb"><a href="${obs(r.path)}">${esc(r.title)}</a></div>`).join("")}`;
    h += `<h3>在链接簇里的分布</h3>${bars((c.link_groups || []).map(([g, v]) => [linkName(g), v]), c.size)}<div class="mut" style="font-size:.74rem">最大一块占 ${c.link_purity == null ? "—" : Math.round(c.link_purity * 100) + "%"}；比例越低，这个主题在概念图谱里被拆得越散。</div>`;
    h += `<h3>目录</h3>${bars(c.folders || [], c.size)}<h3>来源</h3>${bars(Object.entries(c.sources || {}), c.size)}`;
    if (q.length) { const mx = Math.max(...q.map(x => x[1])); h += `<h3>按${GRAIN.month() ? "月（最近 24 个有材料的月份）" : "季度"}</h3><div style="display:flex;align-items:flex-end;gap:2px;height:48px">${q.map(x => `<div title="${x[0]}: ${x[1]}" style="flex:1;background:#20211f;height:${Math.max(2, 46 * x[1] / mx)}px"></div>`).join("")}</div><div class="mut" style="display:flex;justify-content:space-between;font-size:.72rem"><span>${q[0][0]}</span><span>${q[q.length - 1][0]}</span></div>`; }
    if (axes.size && YM) h += axisTrend(c);
    if (c.level === 1 && c.subs && c.subs.length) h += `<h3>子簇</h3>` + c.subs.map(id => { const s = byId.get(id); return `<div class="ssub" data-c="${id}"><span class="sw" style="background:${col(S.indexOf(s))}"></span>${esc(cname(s))}<span class="cnt">${s.size}</span></div>`; }).join("") + (c.residual ? `<div class="mut" style="font-size:.74rem">另有 ${c.residual} 篇未细分</div>` : "");
    const rel = (SM.relations[c.level === 1 ? "roots" : "subs"] || []).filter(r => r.a === c.id || r.b === c.id).slice(0, 6);
    if (rel.length) h += `<h3>相邻语义簇</h3>` + rel.map(r => { const o = byId.get(r.a === c.id ? r.b : r.a); return o ? `<div class="snb" data-c="${o.id}">${esc(cname(o))}<span class="cnt">跨簇边 ${r.cross_edges} · lift ${r.lift}</span></div>` : ""; }).join("");
    const side = document.getElementById("sside"); side.innerHTML = h;
    side.querySelectorAll("[data-c]").forEach(el => el.onclick = () => { const t = byId.get(el.dataset.c); if (t) { fitTo(t.hull); showCluster(t); } });
    fitTo(c.hull); grid = null; draw();
  }
  function buildTree() {
    const el = document.getElementById("sclusters"), hollow = "transparent";
    const rootSw = r => mode === "root" ? col(R.indexOf(r)) : hollow, subSw = (s, r) => mode === "sub" ? col(S.indexOf(s)) : mode === "root" ? col(R.indexOf(r)) : hollow;
    el.innerHTML = `<div class="mut" style="font-size:.74rem;margin-bottom:.4rem">大簇按规模排序，括号内是笔记数；点簇名定位并看对照。</div>` + [...R].sort((a, b) => b.size - a.size).map(r => `<div class="sroot"><div class="hd" data-c="${r.id}"><span class="sw" style="background:${rootSw(r)}"></span><span title="${esc(cfull(r))}">${esc(cname(r))}</span><span class="cnt">${r.size}</span></div>${(r.subs || []).map(id => { const s = byId.get(id); return `<div class="ssub" data-c="${id}"><span class="sw" style="background:${subSw(s, r)}"></span><span title="${esc(cfull(s))}">${esc(cname(s))}</span><span class="cnt">${s.size}</span></div>`; }).join("")}</div>`).join("");
    el.querySelectorAll("[data-c]").forEach(x => x.onclick = () => showCluster(byId.get(x.dataset.c)));
  }
  function buildContrast() {
    const ami = C.ami || {}, st = SM.stability, pct = v => v == null ? "—" : Math.round(v * 100) + "%";
    const ttl = p => `<a href="${obs(p)}">${esc(p.split("/").pop().replace(/\.md$/, "").slice(0, 60))}</a>`;
    document.getElementById("scontrast").innerHTML = `
      <div class="grid g4" style="margin-top:1rem">${tile("语义大簇 / 子簇", `${R.length} / ${S.length}`, "pk")}${tile("大簇 vs 链接簇一致度", ami.root_vs_link_leaf ?? "—", "cy")}${tile("大簇 vs 目录一致度", ami.root_vs_folder ?? "—", "yl")}${tile("与上一代同簇", st ? pct(st.same_root_share) : "首代", "or")}</div>
      <div class="mut" style="font-size:.82rem;margin:.4rem 0 1rem">一致度是 AMI：0 = 无关，1 = 完全一致。链接簇 vs 目录 ${ami.link_leaf_vs_folder ?? "—"}。布局 ${esc(SM.layout_mode || "")}，算法 ${esc(SM.algorithm || "")}，构建 ${esc(SM.built || "")}${st ? `；与上一代共有 ${fmt(st.common_notes)} 篇，新增 ${fmt(st.new_notes)} 篇` : ""}。</div>
      <div class="grid g2">
        <div class="box"><h2>跨目录主题</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">语义子簇在链接簇和目录里都很分散：同一件事的材料散在多处，链接视角看不出它们是一个主题。</div>
          ${tbl(["子簇", "篇", "链接簇最大一块", "主要目录"], (C.cross_cutting_subs || []).map(s => [`<a data-c="${s.id}">${esc(cname(byId.get(s.id) || { id: s.id, concept_counts: s.concepts.map(x => [x, 0]) }))}</a>`, s.size, pct(s.link_purity), `<span class="mut" style="font-size:.76rem">${esc((s.folders || []).slice(0, 2).map(f => f[0] + " " + f[1]).join(" / "))}</span>`]))}</div>
        <div class="box"><h2>被拆开的链接簇</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">概念图谱里的一个簇，在语义视角下分成多个子主题；最大一块占比越低越散。</div>
          ${tbl(["链接簇", "篇", "≥10 篇的子簇", "最大一块"], (C.split_link_groups || []).map(g => [esc(g.name), g.notes, g.subclusters_10plus, pct(g.largest_share)]))}</div>
      </div>
      <div class="grid g2">
        <div class="box"><h2>疑似错放</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">前 10 个近邻里至少 8 篇住在另一个目录（共 ${fmt(C.misfiled_count || 0)}）。只是线索，是否移动由你判断。</div>
          ${tbl(["笔记", "现在在", "近邻在", "近邻数"], (C.misfiled || []).slice(0, 40).map(m => [ttl(m.path), `<span class="mut" style="font-size:.76rem">${esc(m.now)}</span>`, `<span class="mut" style="font-size:.76rem">${esc(m.neighbors_in)}</span>`, m.count + "/10"]))}</div>
        <div class="box"><h2>枢纽笔记</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">被最多其他笔记视为近邻。日记和长综述常在此，扩散网里它们会把很多主题连在一起。</div>
          ${tbl(["笔记", "来源", "入度"], (C.hubs || []).slice(0, 20).map(h => [ttl(h.path), h.source, h.in_degree]))}</div>
      </div>
      <div class="box"><h2>近重复</h2><div class="mut" style="font-size:.84rem;margin-bottom:.5rem">向量相似度 ≥ 0.93 的笔记对（共 ${fmt(C.near_duplicate_count || 0)}）：同一材料的两个版本、复制的纪要或总结与原文。</div>
        ${tbl(["笔记 A", "笔记 B", "相似度"], (C.near_duplicates || []).slice(0, 40).map(d => [ttl(d.a), ttl(d.b), d.score]))}</div>`;
    document.querySelectorAll("#scontrast a[data-c]").forEach(a => a.onclick = () => { const c = byId.get(a.dataset.c); if (c) { showCluster(c); wrap.scrollIntoView({ behavior: "smooth" }); } });
  }
  document.getElementById("smode").onchange = e => { mode = e.target.value; focus = null; focusKey = null; syncAxisUi(); buildLegend(); buildTree(); draw(); };
  document.getElementById("shulls").onchange = e => { showHulls = e.target.checked; draw(); };
  document.getElementById("slabels").onchange = e => { showLabels = e.target.checked; draw(); };
  document.getElementById("sreset").onclick = () => { sel = -1; hl = new Set(); selCluster = null; matches = new Set(); focus = null; focusKey = null; buildLegend(); document.getElementById("sq").value = ""; fitAll(); grid = null; draw(); };
  document.getElementById("sq").addEventListener("keydown", e => {
    if (e.key !== "Enter") return; const q = e.target.value.trim().toLowerCase(); matches = new Set();
    if (q) for (let i = 0; i < NN.length; i++) if (TITLES[i].toLowerCase().includes(q) || PATHS[i].toLowerCase().includes(q)) matches.add(i);
    document.getElementById("sstat").textContent = q ? `匹配 ${matches.size} 篇` : "";
    if (matches.size) fitTo([...matches].map(i => NN[i])); grid = null; draw();
  });
  window.addEventListener("resize", () => { if (cur === "semantic" && resize()) draw(); });
  /* 供公司页登记现算出来的自定义维度：语义地图的着色选项和各页的走势图随之多一条 */
  window.semanticAddAxis = (id, meta, raw, passage) => { addAxis(id, meta, raw, passage); addAxisOption(id, meta.name); };
  /* 供公司页跳过来：回到平面视图并打开一个语义簇 */
  window.semanticOpen = id => { const c = byId.get(id); if (!c) return false; go("semantic"); requestAnimationFrame(() => { const flat = document.querySelector('#sview button[data-v="flat"]'); if (flat && !flat.classList.contains("on")) flat.click(); requestAnimationFrame(() => { if (!resize()) return; if (!inited) { fitAll(); buildLegend(); buildTree(); buildContrast(); inited = true; } showCluster(c); }); }); return true; };
  onShow.semantic = () => { if (!resize()) return; if (!inited) { fitAll(); buildLegend(); buildTree(); buildContrast(); inited = true; document.getElementById("sstat").textContent = `${fmt(SM.stats.notes)} 篇 · ${R.length} 大簇 · ${S.length} 子簇`; } draw(); };
})();

/* ---------- 地形视图：二维布局上叠一层高度。高度 = 一个数值，颜色 = 分组，拱线 = 已归纳的簇间关系；斜俯视，俯角限 24°–80° ----------
   图谱页“地形”（概念山脉）、语义地图页“地形”（内容地形）与“时间地层”、对照页双层视图的“地形”共用这一套。
   每个簇只在自己占多数的格子里起山（边界羽化），一圈等高线只属于一个簇；底盘是圆盘，被推得很远的小簇按对数收进边缘一圈。 */
const TERRAIN = (() => {
  const SM = D.semantic, SEM_OK = !!(SM && SM.version === "semantic-clusters-1.0" && Array.isArray(SM.nodes) && SM.nodes.length && Array.isArray(SM.roots));
  const tone = (hex, a) => "#" + [1, 3, 5].map(k => { const v = parseInt(hex.slice(k, k + 2), 16); return Math.round(a >= 0 ? v + (255 - v) * a : v * (1 + a)).toString(16).padStart(2, "0"); }).join("");
  const GREYHEX = "#b9b4a6", lcolT = r => r < 0 ? GREYHEX : ccol(r);
  const scolT = i => { const k = ((i % PAL.length) + PAL.length) % PAL.length, tier = Math.floor(Math.max(i, 0) / PAL.length) % 3; return tier === 0 ? PAL[k] : tone(PAL[k], tier === 1 ? .42 : -.32); };   // 与语义地图页同一套簇色
  const rgb = h => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
  const css = (c, a = 1) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;
  const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  const mul = (a, k) => [Math.min(255, a[0] * k), Math.min(255, a[1] * k), Math.min(255, a[2] * k)];
  const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
  const short = (s, n) => s && s.length > n ? s.slice(0, n) + "…" : (s || "");
  const lg = Math.log1p, FONT = 'system-ui,"PingFang SC","Hiragino Sans GB",sans-serif';
  const THEMES = {
    paper: { name: "纸面", bg: "#fffaf0", ground: [251, 247, 238], plane: "rgba(255,252,244,", grid: "rgba(32,33,31,.07)", edge: "rgba(32,33,31,.55)", text: "#20211f", sub: "#6f7069", halo: "rgba(250,247,238,.94)", lo: .10, hi: .92, line: .26, lineCol: [32, 33, 31], dark: false },
    night: { name: "夜间", bg: "#07080b", ground: [15, 16, 21], plane: "rgba(20,21,27,", grid: "rgba(200,206,216,.06)", edge: "rgba(201,167,74,.65)", text: "#e6e8ee", sub: "#9aa0ab", halo: "rgba(7,8,11,.88)", lo: .06, hi: .62, line: .42, lineCol: [214, 219, 228], dark: true },
  };
  let TH = THEMES[localStorage.getItem("metalayer.terrain.theme")] || THEMES.paper;
  const views = [];
  function setTheme(k) { TH = THEMES[k] || THEMES.paper; localStorage.setItem("metalayer.terrain.theme", k); views.forEach(v => v.refresh()); }

  /* ---- 取景：主体（分位数框内）线性放进半径 B 的圆，框外的点沿原方向按对数收进圆盘边缘一圈 ---- */
  function quant(arr, f) { const s = Float64Array.from(arr).sort(); return s[clamp(Math.round((s.length - 1) * f), 0, s.length - 1)]; }
  function rimSide(vals, half, B = .84) {
    let m = 1; for (const v of vals) { const q = v / half; if (q > m) m = q; }
    if (m <= 1 + (1 - B) / B) return v => v / half / m;
    const R = B * (m - 1) / (1 - B); let lo = 1e-6, hi = 1e6;                 // 解 k/ln(1+k) = R，框内外接缝处斜率相同
    for (let it = 0; it < 80; it++) { const k = Math.sqrt(lo * hi); if (k / Math.log1p(k) < R) lo = k; else hi = k; }
    const k = Math.sqrt(lo * hi), den = Math.log1p(k);
    return v => { const a = v / half; return a <= 1 ? a * B : B + (1 - B) * Math.log1p(k * (a - 1) / (m - 1)) / den; };
  }
  function frameRim(xs, ys, t = .015) {
    const lx = quant(xs, t), hx = quant(xs, 1 - t), ly = quant(ys, t), hy = quant(ys, 1 - t), mx = (lx + hx) / 2, my = (ly + hy) / 2, half = Math.hypot(hx - lx, hy - ly) / 2 || 1;
    const rs = xs.map((x, i) => Math.hypot(x - mx, ys[i] - my)), f = rimSide(rs, half), X = new Float32Array(xs.length), Y = new Float32Array(xs.length);
    for (let i = 0; i < xs.length; i++) { const r = rs[i] || 1e-9, k = f(r) / r; X[i] = (xs[i] - mx) * k; Y[i] = (ys[i] - my) * k; }
    return [X, Y];
  }
  function frameLinear(xs, ys) {
    let a = Infinity, b = -Infinity, c = Infinity, d = -Infinity; for (let i = 0; i < xs.length; i++) { a = Math.min(a, xs[i]); b = Math.max(b, xs[i]); c = Math.min(c, ys[i]); d = Math.max(d, ys[i]); }
    const mx = (a + b) / 2, my = (c + d) / 2; let R = 0; for (let i = 0; i < xs.length; i++) R = Math.max(R, Math.hypot(xs[i] - mx, ys[i] - my)); R = (R || 1) * 1.02;
    return [Float32Array.from(xs, v => (v - mx) / R), Float32Array.from(ys, v => (v - my) / R)];
  }

  /* ---- 高度场：每个点一个高斯。env = 上包络（每座峰是一个点，峰高 = 这个点的量）；dens = 累加密度（山体 = 材料多的区域）----
     P: {n, x, y, w, cat?, cat2?, vals?}；o: {G, K, K2, env, sig, sigGrow, sigD, densMix, densPow, densWeight, densMax, relief} */
  const LO = -1.12, SPAN = 2.24, RB = 1.1;
  function buildField(P, o) {
    const G = o.G, cell = SPAN / (G - 1), NG = G * G, env = o.env ? new Float32Array(NG) : null, dens = new Float32Array(NG);
    const K = o.K || 0, cs = K && NG * K > 2.5e6 ? 2 : 1, Gc = cs > 1 ? Math.ceil((G - 1) / cs) + 1 : G, cellc = cell * cs;   // 类别多（子簇起山）时主簇在粗一倍的网格上统计
    const cw = K ? new Float32Array(Gc * Gc * K) : null, K2 = o.K2 || 0, cw2 = K2 ? new Float32Array(NG * K2) : null;
    const nv = P.vals ? P.vals.length : 0, vS = Array.from({ length: nv }, () => new Float32Array(NG)), vW = Array.from({ length: nv }, () => new Float32Array(NG));
    const sd = o.sigD, invD = 1 / (2 * sd * sd), rD = Math.ceil(3 * sd / cell);
    for (let p = 0; p < P.n; p++) {
      const w = P.w[p]; if (!(w > 0)) continue;
      const px = P.x[p], py = P.y[p], ci = Math.round((px - LO) / cell), cj = Math.round((py - LO) / cell);
      if (env) {
        const s = o.sig * (1 + o.sigGrow * w), inv = 1 / (2 * s * s), r = Math.ceil(3 * s / cell);
        for (let j = Math.max(0, cj - r); j <= Math.min(G - 1, cj + r); j++) { const dy = LO + j * cell - py; for (let i = Math.max(0, ci - r); i <= Math.min(G - 1, ci + r); i++) { const dx = LO + i * cell - px, v = w * Math.exp(-(dx * dx + dy * dy) * inv), k = j * G + i; if (v > env[k]) env[k] = v; } }
      }
      const c = P.cat ? P.cat[p] : -1, c2 = P.cat2 ? P.cat2[p] : -1, wd = o.densWeight ? w : 1;
      for (let j = Math.max(0, cj - rD); j <= Math.min(G - 1, cj + rD); j++) {
        const dy = LO + j * cell - py;
        for (let i = Math.max(0, ci - rD); i <= Math.min(G - 1, ci + rD); i++) {
          const dx = LO + i * cell - px, g = Math.exp(-(dx * dx + dy * dy) * invD), k = j * G + i;
          dens[k] += wd * g; if (cs === 1 && cw && c >= 0) cw[k * K + c] += w * g; if (cw2 && c2 >= 0) cw2[k * K2 + c2] += g;
          for (let v = 0; v < nv; v++) { const val = P.vals[v][p]; if (val === val) { vS[v][k] += g * val; vW[v][k] += g; } }
        }
      }
      if (cs > 1 && cw && c >= 0) {
        const ic = Math.round((px - LO) / cellc), jc = Math.round((py - LO) / cellc), rc = Math.ceil(3 * sd / cellc);
        for (let j = Math.max(0, jc - rc); j <= Math.min(Gc - 1, jc + rc); j++) { const dy = LO + j * cellc - py; for (let i = Math.max(0, ic - rc); i <= Math.min(Gc - 1, ic + rc); i++) { const dx = LO + i * cellc - px; cw[(j * Gc + i) * K + c] += w * Math.exp(-(dx * dx + dy * dy) * invD); } }
      }
    }
    let dmax = 0; for (let k = 0; k < NG; k++) if (dens[k] > dmax) dmax = dens[k];
    let emax = 0; if (env) for (let k = 0; k < NG; k++) if (env[k] > emax) emax = env[k];
    const dnorm = o.densMax || dmax || 1; emax = emax || 1;
    let H = new Float32Array(NG);
    for (let k = 0; k < NG; k++) { const d = Math.pow(dens[k] / dnorm, o.densPow); H[k] = env ? Math.max(env[k] / emax, o.densMix * d) : d; }
    { const S = new Float32Array(NG); for (let j = 1; j < G - 1; j++) for (let i = 1; i < G - 1; i++) { const k = j * G + i; S[k] = (H[k - G - 1] + H[k - G] + H[k - G + 1] + H[k - 1] + 4 * H[k] + H[k + 1] + H[k + G - 1] + H[k + G] + H[k + G + 1]) / 12; } H = S; }
    for (let j = 0; j < G; j++) for (let i = 0; i < G; i++) { const r = Math.hypot(LO + i * cell, LO + j * cell); if (r > 1.04) H[j * G + i] *= clamp((1.1 - r) / .06, 0, 1); }   // 圆盘外清零
    for (let i = 0; i < G; i++) { H[i] = H[(G - 1) * G + i] = H[i * G] = H[i * G + G - 1] = 0; }                                                      // 边界归零，等高线一定闭合
    const cat = new Int16Array(NG).fill(-1), pur = new Float32Array(NG), cat2 = new Int16Array(NG).fill(-1);
    if (cw) {
      const cc = new Int16Array(Gc * Gc).fill(-1), pc = new Float32Array(Gc * Gc);
      for (let k = 0; k < Gc * Gc; k++) { let b = -1, bv = 0, s = 0; for (let c = 0; c < K; c++) { const v = cw[k * K + c]; s += v; if (v > bv) { bv = v; b = c; } } cc[k] = b; pc[k] = s ? bv / s : 0; }
      for (let j = 0; j < G; j++) for (let i = 0; i < G; i++) { const kc = Math.min(Gc - 1, Math.round(j / cs)) * Gc + Math.min(Gc - 1, Math.round(i / cs)); cat[j * G + i] = cc[kc]; pur[j * G + i] = pc[kc]; }
    }
    if (cw2) for (let k = 0; k < NG; k++) { let b = -1, bv = 0; for (let c = 0; c < K2; c++) { const v = cw2[k * K2 + c]; if (v > bv) { bv = v; b = c; } } cat2[k] = b; }
    const vals = vS.map((s, v) => { const out = new Float32Array(NG); for (let k = 0; k < NG; k++) out[k] = vW[v][k] > .05 ? s[k] / vW[v][k] : NaN; return out; });
    const shade = new Float32Array(NG), L = [-.5, -.62, .6], ln = Math.hypot(...L), rel = o.relief || .4;
    for (let j = 1; j < G - 1; j++) for (let i = 1; i < G - 1; i++) {
      const k = j * G + i, gx = (H[k + 1] - H[k - 1]) * rel / (2 * cell), gy = (H[k + G] - H[k - G]) * rel / (2 * cell), nl = Math.hypot(gx, gy, 1);
      shade[k] = clamp((-gx * L[0] - gy * L[1] + L[2]) / (nl * ln), 0, 1);
    }
    return { G, K, cell, H, cat, pur, cat2, vals, shade, dmax };
  }
  const fieldAt = (F, x, y) => {
    const fx = clamp((x - LO) / F.cell, 0, F.G - 1.001), fy = clamp((y - LO) / F.cell, 0, F.G - 1.001), i = fx | 0, j = fy | 0, dx = fx - i, dy = fy - j, G = F.G, H = F.H;
    return (H[j * G + i] * (1 - dx) + H[j * G + i + 1] * dx) * (1 - dy) + (H[(j + 1) * G + i] * (1 - dx) + H[(j + 1) * G + i + 1] * dx) * dy;
  };

  /* ---- 等高线：Marching Squares，按格边编号串成闭合环；子网格左上角世界坐标 x0,y0 ---- */
  function simplify(pts, tol) {
    if (pts.length < 6) return pts; const keep = new Uint8Array(pts.length); keep[0] = keep[pts.length - 1] = 1; const st = [[0, pts.length - 1]], t2 = tol * tol;
    while (st.length) { const [a, b] = st.pop(); let md = -1, mi = -1; const [ax, ay] = pts[a], [bx, by] = pts[b], dx = bx - ax, dy = by - ay, L2 = dx * dx + dy * dy || 1e-12;
      for (let i = a + 1; i < b; i++) { const [x, y] = pts[i], u = clamp(((x - ax) * dx + (y - ay) * dy) / L2, 0, 1), ex = ax + u * dx - x, ey = ay + u * dy - y, d = ex * ex + ey * ey; if (d > md) { md = d; mi = i; } }
      if (md > t2) { keep[mi] = 1; st.push([a, mi], [mi, b]); } }
    return pts.filter((_, i) => keep[i]);
  }
  function contourGrid(H, cols, rows, x0, y0, cell, levels, opt = {}) {
    const out = [], eid = new Int32Array(2 * cols * rows);
    levels.forEach((t, lv) => {
      const segA = [], segB = [], px = [], py = []; eid.fill(-1); let np = 0;
      const pt = id => { if (eid[id] >= 0) return eid[id]; const base = id >> 1, i = base % cols, j = (base / cols) | 0; let x, y;
        if ((id & 1) === 0) { const v0 = H[j * cols + i], v1 = H[j * cols + i + 1], f = (t - v0) / (v1 - v0); x = x0 + (i + f) * cell; y = y0 + j * cell; }
        else { const v0 = H[j * cols + i], v1 = H[(j + 1) * cols + i], f = (t - v0) / (v1 - v0); x = x0 + i * cell; y = y0 + (j + f) * cell; }
        px.push(x); py.push(y); return (eid[id] = np++); };
      const hid = (i, j) => (j * cols + i) * 2, vid = (i, j) => (j * cols + i) * 2 + 1, seg = (e1, e2) => { segA.push(pt(e1)); segB.push(pt(e2)); };
      for (let j = 0; j < rows - 1; j++) for (let i = 0; i < cols - 1; i++) {
        const a = H[j * cols + i], b = H[j * cols + i + 1], c = H[(j + 1) * cols + i + 1], d = H[(j + 1) * cols + i];
        const code = (a > t ? 8 : 0) | (b > t ? 4 : 0) | (c > t ? 2 : 0) | (d > t ? 1 : 0); if (code === 0 || code === 15) continue;
        const T = hid(i, j), R = vid(i + 1, j), B = hid(i, j + 1), Lf = vid(i, j), ctr = (a + b + c + d) / 4 > t;
        switch (code) {
          case 1: case 14: seg(Lf, B); break; case 2: case 13: seg(B, R); break; case 3: case 12: seg(Lf, R); break;
          case 4: case 11: seg(T, R); break; case 6: case 9: seg(T, B); break; case 7: case 8: seg(T, Lf); break;
          case 5: if (ctr) { seg(T, Lf); seg(B, R); } else { seg(T, R); seg(Lf, B); } break;
          case 10: if (ctr) { seg(T, R); seg(Lf, B); } else { seg(T, Lf); seg(B, R); } break;
        }
      }
      const nS = segA.length, l1 = new Int32Array(np).fill(-1), l2 = new Int32Array(np).fill(-1), used = new Uint8Array(nS);
      for (let s = 0; s < nS; s++) for (const p of [segA[s], segB[s]]) { if (l1[p] < 0) l1[p] = s; else l2[p] = s; }
      for (let s0 = 0; s0 < nS; s0++) {
        if (used[s0]) continue; used[s0] = 1; const ring = [segA[s0], segB[s0]]; let cur = segB[s0];
        for (let guard = 0; guard < 200000; guard++) { const s = l1[cur] >= 0 && !used[l1[cur]] ? l1[cur] : (l2[cur] >= 0 && !used[l2[cur]] ? l2[cur] : -1); if (s < 0) break; used[s] = 1; cur = segA[s] === cur ? segB[s] : segA[s]; ring.push(cur); }
        if (ring.length < 5) continue;
        let pts = simplify(ring.map(p => [px[p], py[p]]), cell * (opt.tol ?? .45)); if (pts.length < 4) continue;
        let area = 0; for (let k = 0; k < pts.length; k++) { const p = pts[k], q = pts[(k + 1) % pts.length]; area += p[0] * q[1] - q[0] * p[1]; } if (Math.abs(area) / 2 < cell * cell * (opt.minArea ?? 2.5)) continue;
        out.push({ lv, t, pts });
      }
    });
    return out;
  }
  function ringAttrs(F, R, fixedCat) {   // 沿环取样：主簇、第二分类、光照与各数值通道的均值
    const G = F.G, cnt = new Map(), cnt2 = new Map(), nv = F.vals.length, vs = new Array(nv).fill(0), vn = new Array(nv).fill(0); let sh = 0;
    for (const [x, y] of R.pts) {
      const k = clamp(Math.round((y - LO) / F.cell), 0, G - 1) * G + clamp(Math.round((x - LO) / F.cell), 0, G - 1);
      const c = F.cat[k]; if (c >= 0) cnt.set(c, (cnt.get(c) || 0) + 1); const c2 = F.cat2[k]; if (c2 >= 0) cnt2.set(c2, (cnt2.get(c2) || 0) + 1);
      sh += F.shade[k]; for (let v = 0; v < nv; v++) { const val = F.vals[v][k]; if (val === val) { vs[v] += val; vn[v]++; } }
    }
    const top = m => { let b = -1, bv = 0; m.forEach((v, k) => { if (v > bv) { bv = v; b = k; } }); return b; };
    return Object.assign(R, { cat: fixedCat ?? top(cnt), cat2: top(cnt2), shade: sh / R.pts.length, vals: vs.map((s, v) => vn[v] ? s / vn[v] : NaN) });
  }
  const contourRings = (F, levels, opt) => contourGrid(F.H, F.G, F.G, LO, LO, F.cell, levels, opt).map(R => ringAttrs(F, R));
  function territoryRings(F, levels, opt = {}) {   // 按簇分领地：簇与簇之间自然形成山谷，每个环只属于一个簇，颜色不会串
    const G = F.G, K = F.K, out = [], pad = 4, box = Array.from({ length: K }, () => [G, G, -1, -1]);
    for (let j = 0; j < G; j++) for (let i = 0; i < G; i++) { const c = F.cat[j * G + i]; if (c < 0 || F.H[j * G + i] < levels[0] * .6) continue; const b = box[c]; if (i < b[0]) b[0] = i; if (j < b[1]) b[1] = j; if (i > b[2]) b[2] = i; if (j > b[3]) b[3] = j; }
    for (let c = 0; c < K; c++) {
      const b = box[c]; if (b[2] < 0) continue;
      const i0 = Math.max(0, b[0] - pad), j0 = Math.max(0, b[1] - pad), i1 = Math.min(G - 1, b[2] + pad), j1 = Math.min(G - 1, b[3] + pad), cols = i1 - i0 + 1, rows = j1 - j0 + 1;
      let M = new Float32Array(cols * rows);
      for (let j = 0; j < rows; j++) for (let i = 0; i < cols; i++) M[j * cols + i] = F.cat[(j + j0) * G + i + i0] === c ? 1 : 0;
      for (let pass = 0; pass < 2; pass++) { const S = new Float32Array(cols * rows); for (let j = 1; j < rows - 1; j++) for (let i = 1; i < cols - 1; i++) { const k = j * cols + i; S[k] = (M[k - cols - 1] + M[k - cols] + M[k - cols + 1] + M[k - 1] + M[k] + M[k + 1] + M[k + cols - 1] + M[k + cols] + M[k + cols + 1]) / 9; } M = S; }
      const Hc = new Float32Array(cols * rows);
      for (let j = 1; j < rows - 1; j++) for (let i = 1; i < cols - 1; i++) Hc[j * cols + i] = F.H[(j + j0) * G + i + i0] * M[j * cols + i];
      contourGrid(Hc, cols, rows, LO + i0 * F.cell, LO + j0 * F.cell, F.cell, levels, opt).forEach(R => out.push(ringAttrs(F, R, c)));
    }
    return out;
  }
  const levelsOf = (n, a = .03, b = .95) => Array.from({ length: n }, (_, i) => a + (b - a) * i / (n - 1));
  function inPoly(P, x, y) { let c = false; for (let i = 0, j = P.length - 1; i < P.length; j = i++) { const a = P[i], b = P[j]; if ((a[1] > y) !== (b[1] > y) && x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]) c = !c; } return c; }
  function bucketPoints(rings, xs, ys, n) {   // 每个点所在的最高一圈（同一处有多圈时取最高的）；不在任何一圈里的点贴在底盘上
    const HS = 48, hc = SPAN / HS, grid = Array.from({ length: HS * HS }, () => []), cellOf = v => clamp(Math.floor((v - LO) / hc), 0, HS - 1);
    rings.forEach((R, ri) => { let a = Infinity, b = -Infinity, c = Infinity, d = -Infinity; for (const [x, y] of R.pts) { if (x < a) a = x; if (x > b) b = x; if (y < c) c = y; if (y > d) d = y; } R.bb = [a, c, b, d];
      for (let j = cellOf(c); j <= cellOf(d); j++) for (let i = cellOf(a); i <= cellOf(b); i++) grid[j * HS + i].push(ri); });
    grid.forEach(L => L.sort((p, q) => rings[q].t - rings[p].t));
    const out = new Int32Array(n).fill(-1);
    for (let k = 0; k < n; k++) { const x = xs[k], y = ys[k]; for (const ri of grid[cellOf(y) * HS + cellOf(x)]) { const bb = rings[ri].bb; if (x < bb[0] || x > bb[2] || y < bb[1] || y > bb[3]) continue; if (inPoly(rings[ri].pts, x, y)) { out[k] = ri; break; } } }
    return out;
  }
  /* ---- 一组点（概念或笔记）：全部画出、全部可悬停可点；画的时候记下屏幕位置与先后，点选取最近且画在最上面的那个 ---- */
  const SEQ = { v: 0 };
  class PtSet {
    constructor(kind, n, x, y, tip) { Object.assign(this, { kind, n, x, y, tip, sx: new Float32Array(n), sy: new Float32Array(n), ord: new Int32Array(n), fr: new Int32Array(n).fill(-1), f: 0 }); }
    place(rings, z0, relief) {
      this.ring = bucketPoints(rings, this.x, this.y, this.n); this.byRing = Array.from({ length: rings.length }, () => []); this.free = []; this.z = new Float32Array(this.n);
      for (let k = 0; k < this.n; k++) { const r = this.ring[k]; if (r >= 0) { this.byRing[r].push(k); this.z[k] = z0 + rings[r].t * relief + .004; } else { this.free.push(k); this.z[k] = z0 + .002; } }
      return this;
    }
    begin() { this.f++; }
    draw(cam, list, colorOf, sizeOf) {
      const g = cam.g, W = cam.W, H = cam.H;
      for (const k of list) {
        const c = colorOf(k); if (!c) continue; const p = cam.p(this.x[k], this.y[k], this.z[k]); if (!p || p[0] < -4 || p[1] < -4 || p[0] > W + 4 || p[1] > H + 4) continue;
        const s = sizeOf(k); g.fillStyle = c; if (s > 3.4) { g.beginPath(); g.arc(p[0], p[1], s / 2, 0, 6.2832); g.fill(); } else g.fillRect(p[0] - s / 2, p[1] - s / 2, s, s);
        this.sx[k] = p[0]; this.sy[k] = p[1]; this.fr[k] = this.f; this.ord[k] = SEQ.v++;
      }
    }
    at(k) { return this.fr[k] === this.f ? [this.sx[k], this.sy[k]] : null; }
    nearest(mx, my, r) {
      let dmin = r * r, any = -1;
      for (let k = 0; k < this.n; k++) { if (this.fr[k] !== this.f) continue; const d = (this.sx[k] - mx) ** 2 + (this.sy[k] - my) ** 2; if (d < dmin) { dmin = d; any = k; } }
      if (any < 0) return null; const lim = (Math.sqrt(dmin) + 3) ** 2; let best = any;
      for (let k = 0; k < this.n; k++) { if (this.fr[k] !== this.f) continue; const d = (this.sx[k] - mx) ** 2 + (this.sy[k] - my) ** 2; if (d <= lim && this.ord[k] > this.ord[best]) best = k; }
      return { set: this, k: best, d: dmin, ord: this.ord[best] };
    }
  }

  /* ---- 相机：绕中心转（左右拖），俯角 24°–80°（上下拖），滚轮缩放，Shift 拖动平移，双击复位 ---- */
  const EL_MIN = 24 * Math.PI / 180, EL_MAX = 80 * Math.PI / 180;
  class Cam {
    constructor(cv) { this.cv = cv; this.g = cv.getContext("2d"); this.reset(); }
    reset(p = {}) { Object.assign(this, { az: p.az ?? -.35, el: p.el ?? .66, dist: 5.2, fov: 30, k: 1, tx: 0, ty: 0 }); }
    size() { const r = this.cv.getBoundingClientRect(), dpr = window.devicePixelRatio || 1; this.W = r.width; this.H = r.height; if (!r.width || !r.height) return false; const w = Math.round(r.width * dpr), h = Math.round(r.height * dpr); if (this.cv.width !== w || this.cv.height !== h) { this.cv.width = w; this.cv.height = h; } this.g.setTransform(dpr, 0, 0, dpr, 0, 0); return true; }
    basis(zT, frames) {
      const ce = Math.cos(this.el), T = [0, 0, zT], P = [T[0] + this.dist * Math.sin(this.az) * ce, T[1] + this.dist * Math.cos(this.az) * ce, T[2] + this.dist * Math.sin(this.el)];
      let f = [T[0] - P[0], T[1] - P[1], T[2] - P[2]]; const fl = Math.hypot(...f); f = f.map(v => v / fl);
      let r = [-f[1], f[0], 0]; const rl = Math.hypot(...r); r = r.map(v => v / rl);
      const u = [f[1] * r[2] - f[2] * r[1], f[2] * r[0] - f[0] * r[2], f[0] * r[1] - f[1] * r[0]];
      Object.assign(this, { P, f, r, u, focal: (this.H / 2) / Math.tan(this.fov * Math.PI / 360), s: 1, ox: 0, oy: 0 });
      let a = Infinity, b = -Infinity, c = Infinity, d = -Infinity;       // 取景只随俯角变化：frames 是 [高度, 半径] 的圆，旋转不变
      for (const [z, Rc] of frames) for (let q = 0; q < 48; q++) { const p = this.raw(Rc * Math.cos(q * Math.PI / 24), Rc * Math.sin(q * Math.PI / 24), z); if (!p) continue; a = Math.min(a, p[0]); b = Math.max(b, p[0]); c = Math.min(c, p[1]); d = Math.max(d, p[1]); }
      const s = Math.min(this.W * .94 / (b - a), this.H * .92 / (d - c));
      this.s = s * this.k; this.ox = this.W / 2 - (a + b) / 2 * this.s + this.tx; this.oy = this.H / 2 - (c + d) / 2 * this.s + this.ty;
    }
    raw(x, y, z) { const dx = x - this.P[0], dy = y - this.P[1], dz = z - this.P[2], zc = dx * this.f[0] + dy * this.f[1] + dz * this.f[2]; if (zc < .05) return null; return [(dx * this.r[0] + dy * this.r[1] + dz * this.r[2]) * this.focal / zc, -(dx * this.u[0] + dy * this.u[1] + dz * this.u[2]) * this.focal / zc, zc]; }
    p(x, y, z) { const q = this.raw(x, y, z); return q ? [q[0] * this.s + this.ox, q[1] * this.s + this.oy, q[2]] : null; }
  }

  /* ---- 画面元素 ---- */
  function drawPlane(cam, z, alpha, text) {
    const g = cam.g, n = 120, pts = []; for (let q = 0; q < n; q++) { const p = cam.p(RB * Math.cos(q * 2 * Math.PI / n), RB * Math.sin(q * 2 * Math.PI / n), z); if (!p) return; pts.push(p); }
    g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])); g.closePath(); g.fillStyle = TH.plane + alpha + ")"; g.fill(); g.strokeStyle = TH.edge; g.lineWidth = 1.2; g.stroke();
    g.strokeStyle = TH.grid; g.lineWidth = 1; for (const r of [.37, .73]) { g.beginPath(); for (let q = 0; q <= n; q++) { const p = cam.p(r * Math.cos(q * 2 * Math.PI / n), r * Math.sin(q * 2 * Math.PI / n), z); if (p) q ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]); } g.stroke(); }
    if (text) { const lf = pts.reduce((m, p) => p[0] < m[0] ? p : m, pts[0]); g.font = "12px " + FONT; g.fillStyle = TH.sub; g.textAlign = "right"; g.fillText(text, lf[0] - 10, lf[1] + 4); }
  }
  function drawRings(cam, rings, z0, relief, styleOf, after) {
    const g = cam.g, items = [];
    rings.forEach((R, ri) => { const z = z0 + R.t * relief, pts = new Array(R.pts.length); let ds = 0, ok = true; for (let k = 0; k < R.pts.length; k++) { const p = cam.p(R.pts[k][0], R.pts[k][1], z); if (!p) { ok = false; break; } pts[k] = p; ds += p[2]; } if (ok) items.push({ R, ri, pts, depth: ds / pts.length }); });
    items.sort((a, b) => b.depth - a.depth);
    for (const it of items) { const st = styleOf(it.R); if (st) { g.beginPath(); it.pts.forEach((p, i) => i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])); g.closePath(); if (st.fill) { g.fillStyle = st.fill; g.fill(); } if (st.line) { g.strokeStyle = st.line; g.lineWidth = st.lw || .7; g.stroke(); } } if (after) after(it.ri); }
  }
  function ringStyle(R, baseHex, nL, dim = 0) {   // 低处贴近底色、高处饱和，迎光面亮；dim=1 时压成灰
    const lvT = R.lv / Math.max(1, nL - 1), base = rgb(baseHex || GREYHEX);
    let c = mix(TH.ground, base, TH.lo + (TH.hi - TH.lo) * Math.pow(lvT, .8)); c = mul(c, TH.dark ? (.55 + .6 * R.shade) : (.74 + .42 * R.shade));
    if (dim) c = mix(c, TH.dark ? [40, 42, 50] : [226, 222, 212], dim);
    const lc = TH.dark ? mix(base, [235, 238, 245], .45) : mix(base, TH.lineCol, .45);
    return { fill: css(c), line: css(dim ? mix(lc, TH.ground, dim * .8) : lc, (TH.line + .28 * lvT) * (1 - dim * .6)), lw: R.lv % 4 === 0 ? 1.1 : .65 };
  }
  const divColor = v => { const t = clamp(v, -1, 1), neg = rgb("#2f5f8a"), pos = rgb("#b5452a"), mid = TH.dark ? [70, 72, 80] : [232, 226, 212]; return t < 0 ? mix(mid, neg, -t) : mix(mid, pos, t); };
  const seqColor = t => { t = clamp(t, 0, 1); const a = rgb("#5c7d9a"), b = rgb("#d9b44a"), c = rgb("#c4462a"); return t < .5 ? mix(a, b, t * 2) : mix(b, c, (t - .5) * 2); };
  function valueStyle(R, color, nL, dim = 0) {
    const lvT = R.lv / Math.max(1, nL - 1); let c = mix(TH.ground, color, .35 + .6 * Math.pow(lvT, .6)); c = mul(c, TH.dark ? (.6 + .55 * R.shade) : (.8 + .3 * R.shade)); if (dim) c = mix(c, TH.ground, dim);
    return { fill: css(c), line: css(TH.dark ? [235, 238, 245] : TH.lineCol, (.12 + .2 * lvT) * (1 - dim * .6)), lw: R.lv % 4 === 0 ? 1 : .6 };
  }
  function arcPts(cam, a, b, lift, n = 28) {
    const out = [], m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, Math.max(a[2], b[2]) + lift];
    for (let i = 0; i <= n; i++) { const t = i / n, u = 1 - t, p = cam.p(u * u * a[0] + 2 * u * t * m[0] + t * t * b[0], u * u * a[1] + 2 * u * t * m[1] + t * t * b[1], u * u * a[2] + 2 * u * t * m[2] + t * t * b[2]); if (p) out.push(p); }
    return out;
  }
  function strokePts(g, pts, color, width, dash) { if (pts.length < 2) return; g.strokeStyle = color; g.lineWidth = width; g.setLineDash(dash || []); g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])); g.stroke(); g.setLineDash([]); }
  const placed = [];
  function label(g, s, x, y, size, color, bold) {
    g.font = `${bold ? "700 " : ""}${size}px ${FONT}`; const w = g.measureText(s).width + 8, box = [x - w / 2, y - size, x + w / 2, y + 4];
    if (placed.some(b => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])) return false; placed.push(box);
    g.textAlign = "center"; g.lineWidth = 3.2; g.strokeStyle = TH.halo; g.strokeText(s, x, y); g.fillStyle = color; g.fillText(s, x, y); return true;
  }
  const labelAny = (g, s, x, y, size, color, bold) => label(g, s, x, y, size, color, bold) || label(g, s, x, y - size - 3, size, color, bold) || label(g, s, x, y + size + 3, size, color, bold);
  function lab(pick, item, g, s, x, y, size, color, bold, any) { if (!(any ? labelAny : label)(g, s, x, y, size, color, bold)) return false; if (item) pick.push({ ...item, box: placed[placed.length - 1] }); return true; }
  function dot(g, p, r, fill, stroke) { g.beginPath(); g.arc(p[0], p[1], r, 0, 6.2832); g.fillStyle = fill; g.fill(); if (stroke) { g.strokeStyle = stroke; g.lineWidth = 1.2; g.stroke(); } }
  function overlay(cam, rings, zAt) {   // 选中对象的分布：金色等高线贴在地形表面
    const g = cam.g; rings.forEach(R => { const pts = R.pts.map(([x, y]) => cam.p(x, y, zAt(x, y) + .006)).filter(Boolean); if (pts.length < 3) return; g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])); g.closePath(); g.fillStyle = `rgba(214,160,40,${.08 + .1 * R.lv})`; g.fill(); g.strokeStyle = `rgba(176,122,16,${.55 + .1 * R.lv})`; g.lineWidth = 1.2 + .3 * R.lv; g.stroke(); });
  }
  const pctAbs = (arr, p) => { const v = arr.filter(x => x === x).map(Math.abs).sort((a, b) => a - b); return v.length ? v[Math.min(v.length - 1, Math.floor(v.length * p))] : 1; };
  const tbars = rows => { const max = Math.max(1, ...rows.map(r => r[1])); return rows.map(([name, n, extra, c]) => `<div class="t-bar"><div class="t"><i style="width:${(n / max * 100).toFixed(1)}%;background:${c || "var(--soft)"}"></i><span>${esc(name)}</span></div><b>${extra ?? fmt(Math.round(n))}</b></div>`).join(""); };
  const legendRow = (c, t) => `<span class="t-lg"><span class="sw" style="background:${c}"></span>${esc(t)}</span>`;
  const grad = (cols, labels) => `<div class="t-grad" style="background:linear-gradient(90deg,${cols.map(c => css(c)).join(",")})"></div><div class="t-gl">${labels.map(l => `<span>${esc(l)}</span>`).join("")}</div>`;

  /* ================= 数据：直接取页面里已有的结构（概念、层级、簇对概括、语义层、语义维度、笔记→概念） ================= */
  let CDATA = null, NDATA = null;
  const SHADES = [0, .38, -.3, .6, -.5, .2, -.15];                   // 同一大簇下的子簇：大簇颜色按兄弟顺序调深浅
  const rootName = r => r < 0 ? "没有链接簇" : clusterName(r);
  const ymText = v => v ? `${Math.floor(v / 100)}-${String(v % 100).padStart(2, "0")}` : "日期不详";
  const obsURL = p => `obsidian://open?vault=${encodeURIComponent((document.getElementById("svault") || {}).value || localStorage.getItem("metalayer.vault") || "")}&file=${encodeURIComponent(p.replace(/\.md$/, ""))}`;
  function cdata() {
    if (CDATA && CDATA.rev === positionRevision && CDATA.grain === GRAIN.get()) return CDATA;
    const xs = Array.from({ length: N }, (_, k) => X(k)), ys = Array.from({ length: N }, (_, k) => Y(k)), [cx, cy] = frameRim(xs, ys);
    const co = Int16Array.from({ length: N }, (_, k) => CO(k)), KC = Math.max(0, ...co) + 1, maxdf = Math.max(1, ...Array.from({ length: N }, (_, k) => DF(k)));
    const wdf = Float32Array.from({ length: N }, (_, k) => lg(DF(k)) / lg(maxdf));
    // 最近两期与之前四期：按季取审计的季度与 evo；按月取 evo_m 的月份（不晚于当月），算法与 audit(section="hot") 相同
    const monthly = GRAIN.month(), rec = new Float32Array(N), prv = new Float32Array(N);
    let recentQ = [], prevQ = [], recentKeys = [];
    if (monthly) {
      const now = new Date(), cap = now.getFullYear() * 100 + now.getMonth() + 1;
      const MS = [...new Set(Object.values(D.evo_m || {}).flatMap(rows => rows.map(r => r[0])))].filter(m => m <= cap).sort((a, b) => a - b), li = MS.length - 1;
      const rk = li >= 1 ? MS.slice(li - 1, li + 1) : [], pk = li >= 5 ? MS.slice(li - 5, li - 1) : [];
      Object.entries(D.evo_m || {}).forEach(([k, rows]) => { const i = +k; if (i < 0 || i >= N) return; for (const r of rows) { if (rk.includes(r[0])) rec[i] += r[1]; else if (pk.includes(r[0])) prv[i] += r[1]; } });
      recentQ = rk.map(ymText); prevQ = pk.map(ymText); recentKeys = rk;
    } else {
      const A = D.audit || {}, QS = A.quarters || [], li = QS.indexOf(A.last);
      recentQ = li >= 1 ? QS.slice(li - 1, li + 1) : []; prevQ = li >= 5 ? QS.slice(li - 5, li - 1) : [];
      Object.entries(D.evo || {}).forEach(([k, v]) => { const i = +k; if (i >= 0 && i < N) { recentQ.forEach(q => rec[i] += v[q] ? v[q][0] : 0); prevQ.forEach(q => prv[i] += v[q] ? v[q][0] : 0); } });
      recentKeys = recentQ.map(q => +q.slice(0, 4) * 10 + +q.slice(5));
    }
    const maxrec = Math.max(1, ...rec), two = GRAIN.span("两"), four = GRAIN.span("四"), avg = monthly ? "月均" : "季均";
    const metric = {
      df: { name: "材料量", desc: "峰高 = 这个概念出现在多少篇笔记里（对数）", w: wdf },
      recent: recentQ.length ? { name: "最近" + two, desc: `峰高 = 这个概念在 ${recentQ.join("、")} 被提到的篇数`, w: Float32Array.from(rec, v => lg(v) / lg(maxrec)) } : null,
      rise: recentQ.length && prevQ.length ? { name: "升温", desc: `峰高 = 最近${two}的${avg}提及比之前${four}（${prevQ[0]}–${prevQ[prevQ.length - 1]}）高出多少；只算最近${two}至少 6 篇的概念`, w: Float32Array.from({ length: N }, (_, k) => { if (rec[k] < 6) return 0; const r = (rec[k] / 2 + .5) / (prv[k] / 4 + .5); return clamp(Math.log2(r) / 2.2, 0, 1) * clamp(lg(rec[k]) / lg(80), .25, 1); }) } : null,
    };
    const H = D.hierarchy, leafOf = hasHierarchy ? H.node_paths.map(p => p && p.length ? p[p.length - 1] : null) : [];
    const rootOfId = id => { const n = hasHierarchy ? hierarchyById.get(id) : null; if (n) return n.root_id; const m = /^r(\d+)/.exec(String(id)); return m ? +m[1] : -1; };
    const cen = test => { let sx = 0, sy = 0, sw = 0; for (let k = 0; k < N; k++) if (test(k)) { const w = wdf[k] + .02; sx += cx[k] * w; sy += cy[k] * w; sw += w; } return sw ? [sx / sw, sy / sw] : null; };
    const rootPos = Array.from({ length: KC }, (_, r) => cen(k => co[k] === r)), posCache = new Map();
    const clusterPos = id => { if (posCache.has(id)) return posCache.get(id); let p = leafOf.length ? cen(k => leafOf[k] === id) : null; if (!p) { const m = /^r(\d+)$/.exec(String(id).split("/")[0]); p = m ? rootPos[+m[1]] || null : null; } posCache.set(id, p); return p; };
    // 子簇 = 层级里每个概念的最末一级；没有子簇的大簇自己就是叶子
    const leafIndex = new Map(), LF = [];
    const leaf = Int16Array.from({ length: N }, (_, k) => { const id = leafOf[k]; if (id == null) return -1; if (!leafIndex.has(id)) { const n = hierarchyById.get(id), r = n ? n.root_id : rootOfId(id); leafIndex.set(id, LF.length); LF.push({ id, r, sub: !!(n && n.level === 2), name: n && n.level === 2 ? (n.is_residual ? rootName(r) + " · 未细分" : hierarchyName(n)) : rootName(r), size: 0 }); } return leafIndex.get(id); });
    leaf.forEach(li => { if (li >= 0) LF[li].size++; });
    const sib = new Map(); LF.map((_, i) => i).sort((a, b) => LF[b].size - LF[a].size).forEach(i => { const j = sib.get(LF[i].r) || 0; sib.set(LF[i].r, j + 1); LF[i].col = tone(lcolT(LF[i].r), SHADES[j % SHADES.length]); });
    return (CDATA = { rev: positionRevision, grain: GRAIN.get(), cx, cy, co, KC, wdf, rec, prv, recentQ, prevQ, recentKeys, metric, rootPos, clusterPos, rootOfId, leaf, LF });
  }
  function ndata() {
    if (NDATA || !SEM_OK) return NDATA;
    const NN = SM.nodes, n = NN.length, [nx, ny] = frameLinear(NN.map(r => r[0]), NN.map(r => r[1])), R = SM.roots, KS = R.length, SUBS = SM.subs || [], KSUB = SUBS.length, KC2 = KSUB + KS;
    const lroot = Int16Array.from(NN, r => { const k = r[6]; if (k < 0 || !hasHierarchy) return -1; const h = hierarchyById.get(SM.link_ids[k]); return h ? h.root_id : -1; });
    const AXS = SM.axes && SM.axes.status === "ok" && SM.axes.scores ? SM.axes : null, ym = Int32Array.from((AXS && AXS.ym) || NN.map(() => 0), v => v || 0);
    const axes = AXS ? AXS.axes.filter(a => Array.isArray(AXS.scores[a.id])).map(a => ({ id: a.id, name: a.name, pos: a.pos_label, neg: a.neg_label, v: Float32Array.from(AXS.scores[a.id], s => s == null ? NaN : (s / 10000 - a.mean) / (a.std || 1)) })) : [];
    const year = Float32Array.from(ym, v => v ? Math.floor(v / 100) + ((v % 100) - .5) / 12 : NaN);
    const qkey = Int32Array.from(ym, v => v ? Math.floor(v / 100) * 10 + Math.ceil((v % 100) / 3) : 0);
    const semName = i => { const c = R[i]; return (c && (c.display_name || (c.concept_counts || []).slice(0, 2).map(x => x[0]).join(" / ") || c.id)) || "语义簇 " + i; };
    const sidx = new Map(R.map((r, i) => [r.id, i]));                  // 语义簇 id（s0、s4…）与列表下标不同序，笔记里存的是下标
    const subCat = Int16Array.from(NN, r => r[3] >= 0 && r[3] < KSUB ? r[3] : KSUB + r[2]);      // 子簇下标；没细分的笔记按所在大簇另成一类
    const subRoot = Int16Array.from({ length: KC2 }, (_, c) => c < KSUB ? (sidx.has(SUBS[c].root) ? sidx.get(SUBS[c].root) : -1) : c - KSUB);
    const subName = c => c < KSUB ? (SUBS[c].display_name || (SUBS[c].concept_counts || []).slice(0, 2).map(x => x[0]).join(" / ") || SUBS[c].id) : semName(c - KSUB) + " · 未细分";
    const subSize = new Int32Array(KC2); subCat.forEach(c => subSize[c]++);
    const subCol = new Array(KC2), sib = new Map();
    [...Array(KC2).keys()].sort((a, b) => subSize[b] - subSize[a]).forEach(c => { const r = subRoot[c]; if (c >= KSUB) { subCol[c] = tone(scolT(r), .62); return; } const j = sib.get(r) || 0; sib.set(r, j + 1); subCol[c] = tone(scolT(r), SHADES[j % SHADES.length]); });
    const anchorsOf = (K, catOf) => {                                  // 每类离质心最近的一篇笔记的位置：簇名贴在真实的地面上
      const sx = new Float64Array(K), sy = new Float64Array(K), m = new Int32Array(K), best = new Int32Array(K).fill(-1), bd = new Float64Array(K).fill(1e18);
      for (let i = 0; i < n; i++) { const c = catOf(i); if (c < 0 || c >= K) continue; sx[c] += nx[i]; sy[c] += ny[i]; m[c]++; }
      for (let i = 0; i < n; i++) { const c = catOf(i); if (c < 0 || c >= K) continue; const d = (nx[i] - sx[c] / m[c]) ** 2 + (ny[i] - sy[c] / m[c]) ** 2; if (d < bd[c]) { bd[c] = d; best[c] = i; } }
      return Array.from({ length: K }, (_, c) => m[c] ? [nx[best[c]], ny[best[c]], m[c]] : null);
    };
    const anchor = anchorsOf(KS, i => NN[i][2]), subAnchor = anchorsOf(KC2, i => subCat[i]);
    const srel = ((SM.relations || {}).roots || []).map(r => ({ a: sidx.get(r.a), b: sidx.get(r.b), x: r.cross_edges, lift: r.lift, sa: r.share_of_a, sb: r.share_of_b, ev: (r.bridge_notes || []).slice(0, 2).map(e => e.title) })).filter(r => r.a !== undefined && r.b !== undefined);
    const quarters = [...new Set(Array.from(qkey).filter(Boolean))].sort((a, b) => a - b);
    const capM = (d => d.getFullYear() * 100 + d.getMonth() + 1)(new Date()), months = [...new Set(Array.from(ym).filter(v => v && v <= capM))].sort((a, b) => a - b);
    const undated = qkey.reduce((a, q) => a + (q ? 0 : 1), 0);
    return (NDATA = { n, NN, nx, ny, KS, KSUB, KC2, lroot, axes, ym, year, qkey, quarters, months, undated, semName, subCat, subRoot, subName, subSize, subCol, anchor, subAnchor, srel, src: SM.src_names || [] });
  }
  const members = (() => {                                           // 语义大簇、子簇 → 笔记下标；第一次用到时才建
    let byRoot = null, bySub = null;
    const build = () => { const Q = ndata(); byRoot = Array.from({ length: Q.KS }, () => []); bySub = Array.from({ length: Q.KC2 }, () => []); for (let i = 0; i < Q.n; i++) { if (byRoot[Q.NN[i][2]]) byRoot[Q.NN[i][2]].push(i); bySub[Q.subCat[i]].push(i); } };
    return { root: s => (byRoot || build(), byRoot[s] || []), sub: c => (bySub || build(), bySub[c] || []) };
  })();
  const qname = q => `${Math.floor(q / 10)}Q${q % 10}`;
  const RECENT = () => new Set(cdata().recentKeys || []);                        // 最近两期，与 per().key 同一编码
  const per = () => { const Q = ndata(); return GRAIN.month() ? { key: Q.ym, list: Q.months, name: ymText, month: true } : { key: Q.qkey, list: Q.quarters, name: qname, month: false }; };
  const REL_COL = { "共同驱动因素": "#a63825", "分析框架共用": "#6b527e", "技术或产品依赖": "#315d86", "同一事件的不同侧面": "#8a6d1f", "竞争或替代": "#e0662f", "材料来源重合": "#8a877c", "监管与政策影响": "#2e6c55", "资本开支传导": "#874a3c", "客户与供应商": "#3f8f8f" };
  const relCol = t => REL_COL[t] || "#8a877c";
  const SRC_COL = ["#6b527e", "#8a877c", "#8a6d1f", "#3f6f6f", "#4a5d2a", "#a63825", "#315d86", "#c9c4b4", "#b98a2e"];
  const GOLD = "rgba(176,122,16,.95)", GOLD_L = "rgba(214,160,40,.95)";

  /* ---- 一批笔记的新旧：材料日期（文件名或 frontmatter）的中位数与近四季占比 ---- */
  function medianYM(idx) { const Q = ndata(), v = []; for (const i of idx) if (Q.ym[i]) v.push(Q.ym[i]); v.sort((a, b) => a - b); return v.length ? v[(v.length - 1) >> 1] : 0; }
  function recentShare(idx) { const Q = ndata(), L4 = new Set(Q.quarters.slice(-4)); let d = 0, r = 0; for (const i of idx) if (Q.qkey[i]) { d++; if (L4.has(Q.qkey[i])) r++; } return d ? r / d : null; }

  /* ---- “找”：语义大簇、语义子簇、概念、目录，统一成一批笔记 ---- */
  let OBJ = null, DIRS = null;
  function dirsList() { if (DIRS) return DIRS; DIRS = new Map(); SM.paths.forEach((p, i) => { const seg = p.split("/"); for (let d = 1; d < seg.length; d++) { const key = seg.slice(0, d).join("/"); (DIRS.get(key) || DIRS.set(key, []).get(key)).push(i); } }); return DIRS; }
  function objects() {
    if (OBJ) return OBJ; const Q = ndata(), byLabel = new Map(), add = (l, o) => { if (!byLabel.has(l)) byLabel.set(l, o); };
    for (let s = 0; s < Q.KS; s++) add("大簇｜" + Q.semName(s), { kind: "sem", s });
    for (let c = 0; c < Q.KSUB; c++) add("子簇｜" + Q.subName(c), { kind: "sub", c });
    ensureList(); BYDF.slice(0, 4000).forEach(k => { if (XIDX.notesOf(k).length) add("概念｜" + NM[k], { kind: "concept", k }); });
    [...dirsList()].filter(([, v]) => v.length >= 5).sort((a, b) => b[1].length - a[1].length).slice(0, 2000).forEach(([p]) => add("目录｜" + p, { kind: "folder", path: p }));
    const dl = document.createElement("datalist"); dl.id = "t-olist"; dl.innerHTML = [...byLabel.keys()].map(l => `<option value="${esc(l)}">`).join(""); document.body.appendChild(dl);
    return (OBJ = { byLabel });
  }
  function resolveObject(v) {
    const O = objects(), t = String(v || "").trim(); if (!t) return null; if (O.byLabel.has(t)) return O.byLabel.get(t);
    const q = t.replace(/^(大簇|子簇|概念|目录)｜/, "").toLowerCase(), Q = ndata(), k = findConcept(q);
    if (k >= 0 && XIDX.notesOf(k).length) return { kind: "concept", k };
    for (let s = 0; s < Q.KS; s++) if (Q.semName(s).toLowerCase().includes(q)) return { kind: "sem", s };
    for (let c = 0; c < Q.KSUB; c++) if (Q.subName(c).toLowerCase().includes(q)) return { kind: "sub", c };
    for (const [p, v] of dirsList()) if (v.length >= 5 && p.toLowerCase().endsWith(q)) return { kind: "folder", path: p };
    return null;
  }
  function objSel(o) {
    const Q = ndata();
    if (o.kind === "sem") return { ...o, label: Q.semName(o.s), notes: members.root(o.s) };
    if (o.kind === "sub") return { ...o, label: Q.subName(o.c), notes: members.sub(o.c) };
    if (o.kind === "concept") return { ...o, label: NM[o.k], notes: XIDX.notesOf(o.k) };
    if (o.kind === "folder") return { ...o, label: "目录 " + o.path.split("/").pop(), notes: dirsList().get(o.path) || [] };
    if (o.kind === "note") return { ...o, label: SM.titles[o.i], notes: [o.i] };
    return null;
  }
  const KIND_CN = { sem: "语义大簇", sub: "语义子簇", concept: "概念", folder: "目录", note: "笔记" };
  function maskOf(sel) { if (!sel || !sel.notes) return null; if (sel._mask) return sel._mask; const m = new Uint8Array(ndata().n); sel.notes.forEach(i => m[i] = 1); return (sel._mask = m); }

  /* ---- 悬停与右栏里的笔记、概念、一批笔记 ---- */
  function noteTip(i) { const Q = ndata(); return `<b>${esc(SM.titles[i])}</b><br>${ymText(Q.ym[i])} · ${esc(Q.src[Q.NN[i][4]] || "未识别来源")}<br>语义簇：${esc(Q.subName(Q.subCat[i]))}<br>链接大簇：${esc(rootName(Q.lroot[i]))}`; }
  function conceptTip(k) { const C = cdata(), li = C.leaf[k]; return `<b>${esc(NM[k])}</b><br>${esc(rootName(CO(k)))}${li >= 0 && C.LF[li].sub ? " · " + esc(C.LF[li].name) : ""}<br>出现在 ${fmt(DF(k))} 篇笔记${C.recentQ.length ? ` · 最近${GRAIN.span("两")} ${fmt(C.rec[k])} 篇 · 之前${GRAIN.span("四")} ${fmt(C.prv[k])} 篇` : ""}`; }
  function noteSide(i) {
    const Q = ndata(), cs = XIDX.ok ? (XIDX.members()[i] || []).filter(k => k < N).sort((a, b) => DF(b) - DF(a)) : [], ax = Q.axes.map(a => [a, a.v[i]]).filter(([, v]) => v === v);
    return `<h2>${esc(SM.titles[i])}</h2><div class="mut">笔记 · ${ymText(Q.ym[i])} · ${esc(Q.src[Q.NN[i][4]] || "未识别来源")} · <a href="${obsURL(SM.paths[i])}">在 Obsidian 打开</a> · <a data-cross-note="${i}">在对照页看</a></div><div class="mut" style="font-size:.72rem;word-break:break-all">${esc(SM.paths[i])}</div>`
      + `<h3>所在的簇</h3><div class="mut">语义大簇 <b>${esc(Q.semName(Q.NN[i][2]))}</b><br>语义子簇 <b>${esc(Q.subName(Q.subCat[i]))}</b><br>链接大簇 <b>${esc(rootName(Q.lroot[i]))}</b></div>`
      + (ax.length ? `<h3>这篇在语义维度上的位置（相对全库，σ）</h3>` + tbars(ax.map(([a, v]) => [a.name, Math.abs(v), `${v >= 0 ? "+" : ""}${v.toFixed(2)}σ（偏${v >= 0 ? a.pos : a.neg}）`])) : "")
      + (cs.length ? `<h3>提到的概念（${fmt(cs.length)}，点击在本图标出它的笔记）</h3><div class="t-cl">${cs.slice(0, 30).map(k => `<a data-obj-c="${k}">${esc(NM[k])}</a>`).join(" · ")}</div>` : "");
  }
  function notesSummary(idx) {
    const Q = ndata(), R = RECENT(), P = per(), rec = idx.filter(i => R.has(P.key[i])).length, med = medianYM(idx), rs = recentShare(idx), und = idx.filter(i => !Q.ym[i]).length, src = new Map();
    idx.forEach(i => src.set(Q.NN[i][4], (src.get(Q.NN[i][4]) || 0) + 1));
    const m = v => { let a = 0, n = 0; idx.forEach(i => { const x = Q.axes[v].v[i]; if (x === x) { a += x; n++; } }); return n ? a / n : 0; };
    return `<div class="mut">${fmt(idx.length)} 篇 · 最近${GRAIN.span("两")} ${fmt(rec)} 篇 · 材料日期中位 ${med ? ymText(med) : "—"}${rs == null ? "" : ` · 近四季占 ${Math.round(rs * 100)}%`}${und ? ` · 日期不详 ${fmt(und)} 篇` : ""}</div>`
      + (Q.axes.length && idx.length ? `<h3>语义维度（相对全库，σ）</h3>` + tbars(Q.axes.map((a, v) => { const x = m(v); return [a.name, Math.abs(x), `${x >= 0 ? "+" : ""}${x.toFixed(2)}σ（偏${x >= 0 ? a.pos : a.neg}）`]; })) : "")
      + (idx.length ? `<h3>来源</h3>` + tbars([...src].sort((a, b) => b[1] - a[1]).slice(0, 6).map(([k, n]) => [Q.src[k] || "未识别", n, null, SRC_COL[k % SRC_COL.length]])) : "");
  }
  function subsByRecency(s) {                                         // 大簇里的子簇按材料日期中位数由新到旧：看出哪一块内容更新
    const Q = ndata(), rows = []; for (let c = 0; c < Q.KC2; c++) if (Q.subRoot[c] === s && Q.subSize[c]) { const idx = members.sub(c); rows.push({ c, n: idx.length, med: medianYM(idx), rs: recentShare(idx) }); }
    if (rows.length < 2) return ""; rows.sort((a, b) => (b.med - a.med) || ((b.rs || 0) - (a.rs || 0)));
    return `<h3>子簇新旧（材料日期中位数由新到旧，点击选中）</h3><div class="t-subs">` + rows.map(r => `<div class="t-sub" data-sub="${r.c}"><span class="sw" style="background:${Q.subCol[r.c]}"></span><span class="nm">${esc(short(Q.subName(r.c), 22))}</span><span class="v">${r.med ? ymText(r.med) : "—"}${r.rs == null ? "" : ` · 近四季 ${Math.round(r.rs * 100)}%`} · ${fmt(r.n)} 篇</span></div>`).join("") + `</div>`;
  }
  const dcolor = (hex, on) => on ? css(TH.dark ? mix(rgb(hex), [255, 255, 255], .5) : mul(rgb(hex), .52), .9) : css(TH.dark ? [110, 114, 124] : [150, 146, 136], .4);
  const zoomSize = cam => Math.min(2.4, Math.max(1, Math.sqrt(cam.k)));
  const onScreen = (cam, q) => q && q[0] >= 0 && q[1] >= 12 && q[0] <= cam.W && q[1] <= cam.H;
  function labelNear(cam, pick, set, cand, text, itemOf, budget) {   // 放大后在画面中心附近给点加名字，数量随缩放增加
    const g = cam.g, cx = cam.W / 2, cy = cam.H / 2, L = []; for (const k of cand) { const q = set.at(k); if (onScreen(cam, q)) L.push([k, (q[0] - cx) ** 2 + (q[1] - cy) ** 2, q]); }
    L.sort((a, b) => a[1] - b[1]); let n = 0, tries = 0;
    for (const [k, , q] of L) { if (n >= budget || tries++ > budget * 8) break; if (lab(pick, itemOf(k), g, short(text(k), 18), q[0], q[1] - 6, 10.5, TH.text)) n++; }
  }

  /* ================= 概念山脉（图谱页） ================= */
  const Mountains = {
    id: "mountains", st: { metric: "df", arcs: "pairs", unit: "root" }, sel: null, cam: { az: -.35, el: .7 }, search: "concept",
    opts() { const C = cdata(); return [{ key: "metric", label: "高度", choices: [["df", "材料量"], ...(C.metric.recent ? [["recent", "最近" + GRAIN.span("两")]] : []), ...(C.metric.rise ? [["rise", "升温"]] : [])] }, ...(C.LF.some(L => L.sub) ? [{ key: "unit", label: "起山", choices: [["root", "大簇"], ["leaf", "子簇"]] }] : []), { key: "arcs", label: "连线", choices: [...((D.pair_summaries || {}).items || []).length ? [["pairs", "簇对关系"]] : [], ["edges", "共现强度"], ["none", "不画"]] }]; },
    cheap: k => k === "arcs",
    build() {
      const C = cdata(), w = (C.metric[this.st.metric] || C.metric.df).w, leaf = this.st.unit === "leaf" && C.LF.some(L => L.sub);
      Object.assign(this, { levels: levelsOf(18), relief: .42, rev: C.rev, w, leaf, cat: leaf ? C.leaf : C.co, K: leaf ? C.LF.length : C.KC });
      this.col = leaf ? (c => c >= 0 && C.LF[c] ? C.LF[c].col : GREYHEX) : lcolT;
      if (!((D.pair_summaries || {}).items || []).length && this.st.arcs === "pairs") this.st.arcs = "edges";
      this.F = buildField({ n: N, x: C.cx, y: C.cy, w, cat: this.cat }, { G: 230, K: this.K, env: true, sig: .011, sigGrow: 2.1, sigD: .045, densMix: .42, densPow: .6, densWeight: true, relief: .42 });
      this.rings = territoryRings(this.F, this.levels);
      this.P = new PtSet("concept", N, C.cx, C.cy, conceptTip).place(this.rings, 0, this.relief); this.sets = [this.P];
      this.order = [...Array(N).keys()].sort((a, b) => (w[b] - w[a]) || (DF(b) - DF(a)));
      const cen = (K, catOf) => { const a = Array.from({ length: K }, (_, r) => ({ r, sx: 0, sy: 0, sw: 0, n: 0 })); for (let k = 0; k < N; k++) { const c = catOf(k); if (c < 0 || c >= K) continue; const e = a[c], ww = w[k] + .02; e.sx += C.cx[k] * ww; e.sy += C.cy[k] * ww; e.sw += ww; e.n++; } return a.filter(e => e.n).map(e => ({ r: e.r, x: e.sx / e.sw, y: e.sy / e.sw, sw: e.sw, n: e.n })).sort((p, q) => q.sw - p.sw); };
      this.cl = cen(C.KC, k => C.co[k]); this.lf = C.LF.length ? cen(C.LF.length, k => C.leaf[k]).filter(e => C.LF[e.r].sub) : [];
    },
    stale() { return this.rev !== cdata().rev; },
    frames() { return [[0, RB], [this.relief + .08, .5]]; },
    inSel(k) { const s = this.sel, C = cdata(); return !s || (s.kind === "cluster" ? C.co[k] === s.r : s.kind === "leaf" ? C.leaf[k] === s.l : true); },
    draw(cam, pick) {
      const C = cdata(), g = cam.g, rel = this.relief, F = this.F, K = this.levels.length, s = this.sel, w = this.w, P = this.P, zAt = (x, y) => fieldAt(F, x, y) * rel;
      const selR = s && s.kind === "cluster" ? s.r : -1, selL = s && s.kind === "leaf" ? s.l : -1, rootOfCat = c => this.leaf ? (C.LF[c] ? C.LF[c].r : -1) : c;
      const dim = R => selL >= 0 ? (this.leaf ? R.cat !== selL : R.cat !== C.LF[selL].r) : selR >= 0 ? rootOfCat(R.cat) !== selR : false;
      drawPlane(cam, 0, .95); P.begin();
      const cache = new Map(), colorOf = k => { const on = this.inSel(k), key = (on ? "a" : "b") + this.cat[k]; let v = cache.get(key); if (!v) cache.set(key, v = dcolor(this.col(this.cat[k]), on)); return v; };
      const zs = zoomSize(cam), sizeOf = k => (1.3 + 2.4 * Math.pow(w[k], .7)) * zs;
      P.draw(cam, P.free, colorOf, sizeOf);
      drawRings(cam, this.rings, 0, rel, R => ringStyle(R, this.col(R.cat), K, dim(R) ? .72 : 0), ri => P.draw(cam, P.byRing[ri], colorOf, sizeOf));
      if (this.st.arcs === "pairs") {
        const items = (D.pair_summaries || {}).items || [], mx = Math.max(1, ...items.map(p => p.bridge_notes || 1)), focus = selR >= 0 ? selR : selL >= 0 ? C.LF[selL].r : -1;
        items.map(p => { const [a, b] = String(p.key || "").split("|"); return { p, ra: C.rootOfId(a), rb: C.rootOfId(b), A: C.clusterPos(a), B: C.clusterPos(b) }; })
          .filter(x => x.A && x.B && (focus >= 0 ? (x.ra === focus || x.rb === focus) : x.ra !== x.rb)).sort((x, y) => (x.p.bridge_notes || 0) - (y.p.bridge_notes || 0))
          .forEach(({ p, A, B }) => {           // 默认只画跨大簇的簇对；选中一座山时画碰到它的所有簇对（含山内子簇之间）
            const pts = arcPts(cam, [A[0], A[1], zAt(A[0], A[1])], [B[0], B[1], zAt(B[0], B[1])], .1 + .38 * Math.hypot(A[0] - B[0], A[1] - B[1]));
            const on = s && s.kind === "pair" && s.p === p, wdt = .8 + 2.8 * lg(p.bridge_notes || 1) / lg(mx), tr = p.trend_ratio || 1;
            strokePts(g, pts, css(rgb(relCol(p.relation_type)), on ? 1 : (tr > 1.15 ? .9 : .62)), on ? wdt + 2 : wdt, tr < .9 ? [5, 4] : null);
            pick.push({ arc: pts, kind: "pair", p, tip: `<b>${esc(p.a.name)}</b> ↔ <b>${esc(p.b.name)}</b><br>关系：${esc(p.relation_type || "未概括")} · 桥接笔记 ${fmt(p.bridge_notes || 0)} 篇 · 近四季 ${p.recent_4 ?? "–"} / 前四季 ${p.previous_4 ?? "–"}<br><span class="mut">${esc(p.summary || "")}</span>` });
          });
      } else if (this.st.arcs === "edges") {
        ((D.layout || {}).edges || []).slice().sort((a, b) => b.weight - a.weight).slice(0, 40).reverse().forEach(e => {
          const a = C.rootPos[e.source], b = C.rootPos[e.target]; if (!a || !b) return;
          const pts = arcPts(cam, [a[0], a[1], zAt(a[0], a[1])], [b[0], b[1], zAt(b[0], b[1])], .12 + .35 * Math.hypot(a[0] - b[0], a[1] - b[1])); if (pts.length < 2) return;
          const gr = g.createLinearGradient(pts[0][0], pts[0][1], pts[pts.length - 1][0], pts[pts.length - 1][1]); gr.addColorStop(0, lcolT(e.source)); gr.addColorStop(1, lcolT(e.target));
          g.globalAlpha = .35 + .55 * (e.affinity || 0); strokePts(g, pts, gr, .8 + 4 * (e.affinity || 0)); g.globalAlpha = 1;
          pick.push({ arc: pts, kind: "edge", tip: `<b>${esc(rootName(e.source))}</b> ↔ <b>${esc(rootName(e.target))}</b><br>共现强度 ${Math.round(e.weight)}（最强一对的 ${Math.round((e.affinity || 0) * 100)}%）` });
        });
      }
      // 标签按优先级放：选中的概念 → 大簇名 → 子簇名（子簇起山或放大后）→ 概念名（数量随缩放增加，选中一座山时只标这座山）
      const selK = s && s.kind === "concept" ? s.k : -1;
      if (selK >= 0) { const q = P.at(selK) || cam.p(C.cx[selK], C.cy[selK], P.z[selK]); if (q) { dot(g, q, 5, "#e85d3f", TH.dark ? "#fff" : "#20211f"); lab(pick, { kind: "concept", k: selK, tip: () => conceptTip(selK) }, g, NM[selK], q[0], q[1] - 9, 12.5, TH.text, true, true); } }
      const lcolR = r => TH.dark ? tone(lcolT(r), .45) : lcolT(r);
      this.cl.forEach(c => { const p = cam.p(c.x, c.y, zAt(c.x, c.y) + .02); if (p) lab(pick, { kind: "cluster", r: c.r, tip: `<b>${esc(rootName(c.r))}</b><br>${fmt(c.n)} 个概念 · 点击看这座山` }, g, short(rootName(c.r), 18), p[0], p[1] + 16, 12, lcolR(c.r), true, true); });
      if (this.leaf || cam.k >= 1.6 || selR >= 0) this.lf.forEach(e => { const L = C.LF[e.r]; if (selR >= 0 && L.r !== selR) return; const p = cam.p(e.x, e.y, zAt(e.x, e.y) + .02); if (p) lab(pick, { kind: "leaf", l: e.r, tip: `<b>${esc(L.name)}</b><br>${esc(rootName(L.r))} 的子簇 · ${fmt(e.n)} 个概念 · 点击看这个子簇` }, g, short(L.name, 16), p[0], p[1] + 14, 10.5, TH.dark ? tone(L.col, .5) : tone(L.col, -.3), true, true); });
      const budget = Math.min(420, Math.round((s && s.kind !== "concept" ? 40 : 26) * cam.k * cam.k)); let placedN = 0, tries = 0;
      for (const k of this.order) { if (placedN >= budget || tries > budget * 8) break; if (k === selK || !this.inSel(k)) continue; const q = P.at(k); if (!onScreen(cam, q)) continue; tries++; if (lab(pick, { kind: "concept", k, tip: () => conceptTip(k) }, g, short(NM[k], 16), q[0], q[1] - 6, 10.5, TH.text)) placedN++; }
    },
    side() {
      const C = cdata(), m = C.metric[this.st.metric] || C.metric.df;
      let h = `<h3>怎么看</h3><p class="mut">每座山是一个链接${this.leaf ? "子簇（颜色是所在大簇的深浅变化）" : "大簇"}，颜色与平面图谱相同。<b>每个点是一个概念</b>，全部画出，悬停看名字，点击看详情；${esc(m.desc)}。山与山之间有山谷，表示簇的边界。<b>滚轮放大后，名字会越标越多</b>，子簇名也会出现。</p>`;
      if (this.st.arcs === "pairs") h += `<p class="mut">拱线是“桥接”页已归纳的簇对关系：颜色 = 关系类型，粗细 = 桥接笔记篇数，<b>虚线 = 近四季比前四季少</b>。默认只画跨大簇的簇对；点一座山，改画碰到它的所有簇对。悬停看一句话概括。</p><div class="t-lgs">${Object.keys(REL_COL).map(t => legendRow(REL_COL[t], t)).join("")}</div>`;
      else if (this.st.arcs === "edges") h += `<p class="mut">拱线是链接大簇之间共现最强的 40 对，粗细 = 相对最强一对的强度。</p>`;
      h += `<p class="mut" style="font-size:.74rem">离主体很远的小簇收在圆盘边缘一圈，边缘上的远近不按比例。拖动旋转与改俯角，滚轮缩放，Shift 加拖动平移，双击复位，Esc 清除选中。</p>`;
      const s = this.sel; if (!s) return h + `<p class="mut">点一个概念、一个簇名或一条拱线看详情。</p>`;
      const w = m.w, rising = ks => C.metric.rise ? ks.filter(k => C.metric.rise.w[k] > 0).sort((a, b) => C.metric.rise.w[b] - C.metric.rise.w[a]).slice(0, 8) : [];
      const tops = (ks, col) => `<h3>最高的峰（按当前高度）</h3>` + tbars(ks.slice(0, 10).map(k => [NM[k], DF(k), fmt(DF(k)) + " 篇", col])), rise = ks => { const r = rising(ks); return r.length ? `<h3>正在升温</h3>` + tbars(r.map(k => [NM[k], C.rec[k], `${fmt(C.rec[k])} / ${fmt(C.prv[k])}`])) + `<div class="mut" style="font-size:.74rem">右侧数字：最近${GRAIN.span("两")} / 之前${GRAIN.span("四")}篇数</div>` : ""; };
      if (s.kind === "concept") { const k = s.k, li = C.leaf[k]; return h + `<h2>${esc(NM[k])}</h2><div class="mut">${esc(rootName(CO(k)))}${li >= 0 && C.LF[li].sub ? " · " + esc(C.LF[li].name) : ""} · <a data-concept="${k}">概念详情</a> · <a data-cross="${k}">在对照页看</a></div>` + tbars([["全部篇数", DF(k)], ...(C.recentQ.length ? [["最近" + GRAIN.span("两"), C.rec[k]], ["之前" + GRAIN.span("四"), C.prv[k]]] : [])]); }
      if (s.kind === "cluster") { const ks = [...Array(N).keys()].filter(k => C.co[k] === s.r).sort((a, b) => w[b] - w[a]), subs = this.lf.filter(e => C.LF[e.r].r === s.r);
        return h + `<h2>${esc(rootName(s.r))}</h2><div class="mut">${fmt(ks.length)} 个概念${subs.length ? ` · ${subs.length} 个子簇` : ""}</div>` + tops(ks, lcolT(s.r)) + rise(ks) + (subs.length ? `<h3>子簇（点击选中）</h3><div class="t-subs">` + subs.map(e => `<div class="t-sub" data-leaf="${e.r}"><span class="sw" style="background:${C.LF[e.r].col}"></span><span class="nm">${esc(short(C.LF[e.r].name, 24))}</span><span class="v">${fmt(e.n)} 个概念</span></div>`).join("") + `</div>` : ""); }
      if (s.kind === "leaf") { const L = C.LF[s.l], ks = [...Array(N).keys()].filter(k => C.leaf[k] === s.l).sort((a, b) => w[b] - w[a]);
        return h + `<h2>${esc(L.name)}</h2><div class="mut">${esc(rootName(L.r))} 的子簇 · ${fmt(ks.length)} 个概念</div>` + tops(ks, L.col) + rise(ks); }
      if (s.kind === "pair") { const p = s.p; return h + `<h2>${esc(p.a.name)} ↔ ${esc(p.b.name)}</h2><div class="mut">关系：<b>${esc(p.relation_type || "未概括")}</b> · 桥接笔记 ${fmt(p.bridge_notes || 0)} 篇 · 提升度 ${p.lift ?? "–"}</div><p>${esc(p.summary || "")}</p>` + tbars([["近四季", p.recent_4 || 0], ["前四季", p.previous_4 || 0]]) + ((p.evidence || []).length ? `<h3>证据标题</h3><ul>${p.evidence.slice(0, 3).map(e => `<li>${esc(e.title)}</li>`).join("")}</ul>` : ""); }
      return h;
    },
    bindSide(el, view) { el.querySelectorAll(".t-sub[data-leaf]").forEach(d => d.onclick = () => { this.sel = { kind: "leaf", l: +d.dataset.leaf }; view.refresh(); }); },
    onPick(it) { this.sel = it ? (it.kind === "concept" ? { kind: "concept", k: it.k } : it.kind === "cluster" ? { kind: "cluster", r: it.r } : it.kind === "leaf" ? { kind: "leaf", l: it.l } : it.kind === "pair" ? { kind: "pair", p: it.p } : null) : null; },
    selectConcept(k) { this.sel = { kind: "concept", k }; },
  };

  /* ================= 内容地形（语义地图页） ================= */
  const Landscape = {
    id: "landscape", st: { h: "all", color: "sem", arcs: "rel", unit: "root" }, sel: null, cam: { az: -.25, el: .72 }, search: "any",
    opts() { const Q = ndata(); return [{ key: "h", label: "高度", choices: [["all", "全部笔记"], ["year", "最近一年"], ["recent", "最近" + GRAIN.span("两")]] }, ...(Q.KSUB ? [{ key: "unit", label: "起山", choices: [["root", "大簇"], ["sub", "子簇"]] }] : []), { key: "color", label: "地表颜色", choices: [["sem", "语义簇"], ...Q.axes.map((a, v) => ["v" + v, a.name]), ["time", "材料新旧"], ["src", "来源类型"]] }, { key: "arcs", label: "连线", choices: [["rel", "簇间近邻"], ["none", "不画"]] }]; },
    cheap: k => k === "color" || k === "arcs",
    build() {
      const Q = ndata(), R = RECENT(), P = per(), ymax = Math.max(0, ...Array.from(Q.qkey)), w = Float32Array.from({ length: Q.n }, (_, i) => this.st.h === "all" ? 1 : this.st.h === "recent" ? (R.has(P.key[i]) ? 1 : 0) : (Q.qkey[i] && Q.qkey[i] > ymax - 10 ? 1 : 0));
      const sub = this.st.unit === "sub" && Q.KSUB > 0;
      Object.assign(this, { levels: levelsOf(15, .04, .95), relief: .3, count: w.reduce((a, b) => a + b, 0), w, sub, cat: sub ? Q.subCat : Int16Array.from(Q.NN, r => r[2]), K: sub ? Q.KC2 : Q.KS, ov: null, ovFor: null });
      this.col = sub ? (c => Q.subCol[c] || GREYHEX) : scolT;
      this.F = buildField({ n: Q.n, x: Q.nx, y: Q.ny, w, cat: this.cat, cat2: Int16Array.from(Q.NN, r => r[4]), vals: [...Q.axes.map(a => a.v), Q.year] }, { G: 220, K: this.K, K2: Math.max(1, Q.src.length), env: false, sigD: .027, densPow: .6, relief: .3 });
      this.rings = territoryRings(this.F, this.levels);
      this.scale = Q.axes.map((_, v) => pctAbs(this.rings.filter(R => R.lv >= 1).map(R => R.vals[v]), .95) || 1);
      const yi = Q.axes.length, ys = this.rings.map(R => R.vals[yi]).filter(v => v === v).sort((a, b) => a - b); this.yr = [ys[Math.floor(ys.length * .05)] || 2024, ys[Math.floor(ys.length * .95)] || 2026];
      this.P = new PtSet("note", Q.n, Q.nx, Q.ny, noteTip).place(this.rings, 0, this.relief); this.sets = [this.P];
    },
    frames() { return [[0, RB], [this.relief, .9]]; },
    dimOf(R) {
      const s = this.sel, Q = ndata(); if (!s) return 0;
      if (s.kind === "sem") return (this.sub ? Q.subRoot[R.cat] : R.cat) !== s.s ? .72 : 0;
      if (s.kind === "sub") return (this.sub ? R.cat !== s.c : R.cat !== Q.subRoot[s.c]) ? .72 : 0;
      return s.kind === "note" ? 0 : .35;
    },
    style(R) {
      const Q = ndata(), c = this.st.color, K = this.levels.length, dim = this.dimOf(R);
      if (c === "sem") return ringStyle(R, this.col(R.cat), K, dim);
      if (c === "src") return ringStyle(R, R.cat2 >= 0 ? SRC_COL[R.cat2 % SRC_COL.length] : GREYHEX, K, dim);
      if (c === "time") return valueStyle(R, seqColor((R.vals[Q.axes.length] - this.yr[0]) / (this.yr[1] - this.yr[0] || 1)), K, dim);
      const v = +c.slice(1); return valueStyle(R, divColor(R.vals[v] / this.scale[v]), K, dim);
    },
    draw(cam, pick) {
      const Q = ndata(), g = cam.g, rel = this.relief, zAt = (x, y) => fieldAt(this.F, x, y) * rel, s = this.sel, P = this.P, mask = s && s.kind !== "note" ? maskOf(s) : null, zs = zoomSize(cam);
      drawPlane(cam, 0, .95); P.begin();
      const cache = new Map(), neutral = this.st.color !== "sem" && this.st.color !== "src";
      const colorOf = i => { if (mask) { if (mask[i]) return GOLD; return cache.get("off") || (cache.set("off", dcolor(GREYHEX, false)), cache.get("off")); } const key = (this.w[i] ? "a" : "b") + (neutral ? -1 : this.cat[i]); let v = cache.get(key); if (!v) cache.set(key, v = this.w[i] ? dcolor(neutral ? "#6f7069" : this.col(this.cat[i]), true) : dcolor(GREYHEX, false)); return v; };
      const sizeOf = i => (mask && mask[i] ? 2.3 : this.w[i] ? 1.5 : 1.1) * zs;
      P.draw(cam, P.free, colorOf, sizeOf);
      drawRings(cam, this.rings, 0, rel, R => this.style(R), ri => P.draw(cam, P.byRing[ri], colorOf, sizeOf));
      if (mask && !(s.kind === "sem" || (s.kind === "sub" && this.sub))) {    // 概念、目录，或按大簇起山时选中的子簇：金色等高线标出这批笔记的分布
        if (this.ovFor !== s) { this.ovFor = s; const w = Float32Array.from(mask); this.ov = s.notes.length ? contourRings(buildField({ n: Q.n, x: Q.nx, y: Q.ny, w }, { G: 150, env: false, sigD: .03, densPow: .6 }), s.notes.length <= 3 ? [.2, .5] : [.12, .3, .5, .72], { minArea: s.notes.length <= 3 ? 1 : 4 }) : []; }
        overlay(cam, this.ov, zAt);
      }
      if (this.st.arcs === "rel") {
        const E = Q.srel.filter(r => Q.anchor[r.a] && Q.anchor[r.b]).sort((a, b) => b.x - a.x).slice(0, 24), mx = Math.max(1, ...E.map(r => r.x));
        E.reverse().forEach(r => { const a = Q.anchor[r.a], b = Q.anchor[r.b], pts = arcPts(cam, [a[0], a[1], zAt(a[0], a[1])], [b[0], b[1], zAt(b[0], b[1])], .1 + .35 * Math.hypot(a[0] - b[0], a[1] - b[1])); if (pts.length < 2) return;
          const gr = g.createLinearGradient(pts[0][0], pts[0][1], pts[pts.length - 1][0], pts[pts.length - 1][1]); gr.addColorStop(0, scolT(r.a)); gr.addColorStop(1, scolT(r.b));
          const on = s && s.kind === "rel" && s.r === r; g.globalAlpha = on ? 1 : (s ? .3 : .75); strokePts(g, pts, gr, (on ? 2 : 0) + .8 + 3.2 * Math.sqrt(r.x / mx)); g.globalAlpha = 1;
          pick.push({ arc: pts, kind: "rel", r, tip: `<b>${esc(Q.semName(r.a))}</b> ↔ <b>${esc(Q.semName(r.b))}</b><br>跨簇近邻 ${fmt(r.x)} 对<br><span class="mut">${esc(r.ev.join(" / "))}</span>` }); });
      }
      if (s && s.kind === "note") { const q = P.at(s.i) || cam.p(Q.nx[s.i], Q.ny[s.i], P.z[s.i]); if (q) { dot(g, q, 5, GOLD_L, TH.dark ? "#fff" : "#20211f"); lab(pick, null, g, short(SM.titles[s.i], 26), q[0], q[1] - 9, 12, TH.text, true, true); } }
      // 标签：全部语义大簇名 → 子簇名（子簇起山或放大后）→ 放大到 2 倍以上时画面中心附近的笔记标题
      SM.roots.map((x, i) => [i, x.size]).sort((a, b) => b[1] - a[1]).forEach(([i]) => { const a = Q.anchor[i]; if (!a) return; const p = cam.p(a[0], a[1], zAt(a[0], a[1]) + .02); if (!p) return;
        lab(pick, { kind: "sem", s: i, tip: `<b>${esc(Q.semName(i))}</b><br>${fmt(SM.roots[i].size)} 篇 · 点击看详情` }, g, short(Q.semName(i), 16), p[0], p[1], 11.5, TH.dark ? tone(scolT(i), .5) : tone(scolT(i), -.25), true, true); });
      if (this.sub || cam.k >= 1.6) for (let c = 0; c < Q.KSUB; c++) { const a = Q.subAnchor[c]; if (!a || a[2] < 8) continue; if (s && s.kind === "sem" && Q.subRoot[c] !== s.s) continue; const p = cam.p(a[0], a[1], zAt(a[0], a[1]) + .02); if (!p) continue;
        lab(pick, { kind: "sub", c, tip: `<b>${esc(Q.subName(c))}</b><br>${esc(Q.semName(Q.subRoot[c]))} 的子簇 · ${fmt(a[2])} 篇 · 点击看详情` }, g, short(Q.subName(c), 14), p[0], p[1] + 13, 10, TH.dark ? tone(Q.subCol[c], .5) : tone(Q.subCol[c], -.35), true, true); }
      if (cam.k >= 2) labelNear(cam, pick, P, mask ? s.notes : Array.from({ length: Q.n }, (_, i) => i), i => SM.titles[i], i => ({ kind: "note", k: i, i, tip: () => noteTip(i) }), Math.min(160, Math.round(8 * cam.k * cam.k)));
    },
    side() {
      const Q = ndata(), c = this.st.color;
      let h = `<h3>怎么看</h3><p class="mut">位置与平面语义地图相同，<b>山高 = 这一片的笔记有多密</b>（当前 ${fmt(this.count)} 篇）。每座山是一个语义${this.sub ? "子簇（颜色是所在大簇的深浅变化）" : "大簇"}，簇与簇之间有山谷。<b>每个点是一篇笔记</b>，悬停看标题，点击看详情；放大后会出现子簇名与笔记标题。</p><p class="mut"><b>地表颜色可以换成别的维度</b>：语义维度用蓝到红表示这一片笔记相对全库平均的位置，是沿一圈等高线求的平均，只能看倾向。拱线连接正文上互为近邻最多的 24 对语义大簇，粗细 = 跨簇近邻的对数。在“找”框里输入概念、语义簇或目录，它的笔记会用金色标出。</p>`;
      if (this.st.h !== "all") h += `<p class="mut" style="font-size:.74rem">按季度、月份或年份筛选时只算文件名或 frontmatter 带日期的笔记${Q.undated ? `；日期不详的 ${fmt(Q.undated)} 篇不计入` : ""}。</p>`;
      if (c === "src") h += `<h3>来源类型</h3><div class="t-lgs">${Q.src.map((n, i) => legendRow(SRC_COL[i % SRC_COL.length], n)).join("")}</div>`;
      else if (c === "time") h += `<h3>材料新旧</h3>` + grad([seqColor(0), seqColor(.5), seqColor(1)], [this.yr[0].toFixed(1), this.yr[1].toFixed(1)]);
      else if (c !== "sem") { const v = +c.slice(1), a = Q.axes[v]; h += `<h3>${esc(a.name)}</h3>` + grad([divColor(-1), divColor(0), divColor(1)], ["偏" + a.neg, "全库平均", "偏" + a.pos]) + `<p class="mut" style="font-size:.74rem">满格 = ±${this.scale[v].toFixed(2)}σ（按全库标准差计）。</p>`; }
      const s = this.sel; if (!s) return h + `<p class="mut">点一篇笔记、一个簇名或一条拱线看详情。</p>`;
      if (s.kind === "note") return h + noteSide(s.i);
      if (s.kind === "rel") { const r = s.r; return h + `<h2>${esc(Q.semName(r.a))} ↔ ${esc(Q.semName(r.b))}</h2><div class="mut">跨簇近邻 ${fmt(r.x)} 对 · 占前者 ${(r.sa * 100).toFixed(1)}% / 后者 ${(r.sb * 100).toFixed(1)}%</div>` + (r.ev.length ? `<h3>桥接笔记</h3><ul>${r.ev.map(t => `<li>${esc(t)}</li>`).join("")}</ul>` : ""); }
      let out = h + `<h2>${esc(s.label)}</h2><div class="mut">${KIND_CN[s.kind]}${s.kind === "sub" ? " · " + esc(Q.semName(Q.subRoot[s.c])) : ""}${s.kind === "concept" ? ` · <a data-concept="${s.k}">概念详情</a> · <a data-cross="${s.k}">在对照页看</a>` : ""}</div>` + notesSummary(s.notes);
      if (s.kind === "sem") out += subsByRecency(s.s);
      const t = dimensionTrend(s.notes); if (t) out += `<h3>语义维度随时间</h3>` + t;
      return out;
    },
    bindSide(el, view) { el.querySelectorAll(".t-sub[data-sub]").forEach(d => d.onclick = () => { this.sel = objSel({ kind: "sub", c: +d.dataset.sub }); view.refresh(); }); },
    onPick(it) { this.sel = !it ? null : it.kind === "note" ? objSel({ kind: "note", i: it.k }) : it.kind === "sem" ? objSel({ kind: "sem", s: it.s }) : it.kind === "sub" ? objSel({ kind: "sub", c: it.c }) : it.kind === "rel" ? { kind: "rel", r: it.r } : null; },
    selectObject(o) { this.sel = objSel(o); },
    selectConcept(k) { this.sel = objSel({ kind: "concept", k }); },
  };

  /* ================= 时间地层（语义地图页）：每一层是一季或一个月（随时间粒度）的内容地形，同一把尺子；可选任意语义簇、概念、目录或笔记 ================= */
  const Strata = {
    id: "strata", st: { color: "sem", nq: "8" }, sel: null, cam: { az: -.3, el: .52 }, search: "any",
    opts() { const Q = ndata(); return [{ key: "color", label: "每层颜色", choices: [["sem", "语义大簇"], ...Q.axes.map((a, v) => ["v" + v, a.name])] }, { key: "nq", label: "层数", choices: GRAIN.month() ? [["6", "6 个月"], ["12", "12 个月"]] : [["6", "6 季"], ["8", "8 季"]] }]; },
    cheap: k => k === "color",
    build() {
      const Q = ndata(), P = per(), okN = P.month ? ["6", "12"] : ["6", "8"]; if (!okN.includes(this.st.nq)) this.st.nq = P.month ? "12" : "8";
      const qs = P.list.slice(-(+this.st.nq)); this.qs = qs; this.P = P; this.gap = 2.1 / Math.max(1, qs.length); this.relief = Math.min(.22, this.gap * .8); this.levels = levelsOf(7, .06, .9);
      const cat = Int16Array.from(Q.NN, r => r[2]), mk = (q, dmax) => buildField({ n: Q.n, x: Q.nx, y: Q.ny, w: Float32Array.from(P.key, v => v === q ? 1 : 0), cat, vals: Q.axes.map(a => a.v) }, { G: 150, K: Q.KS, env: false, sigD: .03, densPow: .6, densMax: dmax, relief: this.relief });
      const dm = Math.max(1e-9, ...qs.map(q => mk(q).dmax));
      this.layers = qs.map(q => { const F = mk(q, dm); return { q, F, R: territoryRings(F, this.levels, { minArea: 3 }), n: P.key.reduce((a, v) => a + (v === q ? 1 : 0), 0) }; });
      const all = this.layers.flatMap(L => L.R.filter(R => R.lv >= 1)); this.scale = Q.axes.map((_, v) => pctAbs(all.map(R => R.vals[v]), .95) || 1);
      this.li = new Map(qs.map((q, j) => [q, j])); this.rootCnt = Array.from({ length: Q.KS }, () => new Int32Array(qs.length)); this.subCnt = Array.from({ length: Q.KC2 }, () => new Int32Array(qs.length));
      for (let i = 0; i < Q.n; i++) { const j = this.li.get(P.key[i]); if (j === undefined) continue; if (this.rootCnt[Q.NN[i][2]]) this.rootCnt[Q.NN[i][2]][j]++; this.subCnt[Q.subCat[i]][j]++; }
      this.SP = new PtSet("note", Q.n, Q.nx, Q.ny, noteTip); this.sets = [this.SP]; this.ovFor = null;
    },
    frames() { const top = this.gap * Math.max(0, this.qs.length - 1); return [[0, RB], [top, RB], [top + this.relief, .5]]; },
    layerCounts(s) {
      if (s.kind === "sem") return this.rootCnt[s.s]; if (s.kind === "sub") return this.subCnt[s.c];
      const c = new Int32Array(this.layers.length); s.notes.forEach(i => { const j = this.li.get(this.P.key[i]); if (j !== undefined) c[j]++; }); return c;
    },
    prepSel(s) {                  // 选中对象的每层分布：金色等高线、金点与位置轨迹
      if (this.ovFor === s) return; this.ovFor = s; const Q = ndata(), rel = this.relief, per = this.layers.map(() => []);
      s.notes.forEach(i => { const j = this.li.get(this.P.key[i]); if (j !== undefined) per[j].push(i); });
      this.per = per; this.SP.z = new Float32Array(Q.n);
      this.ov = this.layers.map((L, j) => { const ns = per[j]; ns.forEach(i => this.SP.z[i] = j * this.gap + fieldAt(L.F, Q.nx[i], Q.ny[i]) * rel + .01); if (!ns.length || s.kind === "sem") return []; const w = new Float32Array(Q.n); ns.forEach(i => w[i] = 1);
        return contourRings(buildField({ n: Q.n, x: Q.nx, y: Q.ny, w }, { G: 110, env: false, sigD: .032, densPow: .6 }), ns.length <= 3 ? [.25, .55] : [.15, .4, .7], { minArea: ns.length <= 3 ? 1 : 3 }); });
      this.traj = this.layers.map((L, j) => { const ns = per[j]; if (!ns.length) return null; let sx = 0, sy = 0; ns.forEach(i => { sx += Q.nx[i]; sy += Q.ny[i]; }); sx /= ns.length; sy /= ns.length; return { x: sx, y: sy, n: ns.length, z: j * this.gap + fieldAt(L.F, sx, sy) * rel + .012 }; });
    },
    draw(cam, pick) {
      const Q = ndata(), g = cam.g, K = this.levels.length, s = this.sel, rel = this.relief, zs = zoomSize(cam);
      if (s) this.prepSel(s); this.SP.begin();
      const selRoot = s ? (s.kind === "sem" ? s.s : s.kind === "sub" ? Q.subRoot[s.c] : -1) : -1, total = s ? s.notes.length : 0;
      this.layers.forEach((L, li) => {
        const z0 = li * this.gap; drawPlane(cam, z0, TH.dark ? .16 : .2, `${this.P.name(L.q)} · ${fmt(L.n)} 篇`);
        drawRings(cam, L.R, z0, rel, R => {    // 半透明叠层：下面的层透过上面的看得见；选中一簇时其余只留细线
          const off = s && (selRoot >= 0 ? R.cat !== selRoot : true), lvT = R.lv / (K - 1), base = this.st.color === "sem" ? rgb(scolT(R.cat)) : divColor(R.vals[+this.st.color.slice(1)] / this.scale[+this.st.color.slice(1)]);
          if (off) return selRoot >= 0 || s.kind === "note" ? { line: css(TH.dark ? [120, 124, 134] : [150, 146, 136], .18), lw: .5 } : { fill: css(mix(TH.ground, base, .3 + .3 * lvT), .22), line: css(TH.dark ? [120, 124, 134] : [150, 146, 136], .25), lw: .5 };
          if (!s && lvT < .3) return { line: css(TH.dark ? mix(base, [240, 240, 245], .3) : base, .35), lw: .6 };
          return { fill: css(mix(TH.ground, base, .45 + .5 * lvT), s ? .8 : .5 + .3 * lvT), line: css(TH.dark ? mix(base, [240, 240, 245], .4) : mix(base, TH.lineCol, .35), .55), lw: .7 };
        });
        if (s) { overlay(cam, this.ov[li], (x, y) => z0 + fieldAt(L.F, x, y) * rel); if (total <= 6000) this.SP.draw(cam, this.per[li], () => GOLD, () => (s.kind === "note" ? 5 : 2) * zs); }
      });
      if (s) {   // 位置轨迹：每层选中笔记的质心，点大小 = 当期篇数
        const P = this.traj, col = s.kind === "sem" ? (TH.dark ? tone(scolT(s.s), .4) : tone(scolT(s.s), -.2)) : "#b07a10", mx = Math.max(1, ...P.filter(Boolean).map(p => p.n));
        strokePts(g, P.filter(Boolean).map(p => cam.p(p.x, p.y, p.z)).filter(Boolean), col, 2.4);
        P.forEach((p, j) => { if (!p) return; const q = cam.p(p.x, p.y, p.z); if (q) { dot(g, q, 2.5 + 7 * Math.sqrt(p.n / mx), col, TH.dark ? "#fff" : "#20211f"); label(g, fmt(p.n), q[0] + 16, q[1] + 4, 10.5, TH.text); } });
      }
      const top = this.layers[this.layers.length - 1]; if (!top) return; const zt = (this.layers.length - 1) * this.gap, zTop = (x, y) => zt + fieldAt(top.F, x, y) * rel + .02;
      if (s && s.kind !== "sem") { const last = [...this.traj].reverse().find(Boolean); if (last) { const q = cam.p(last.x, last.y, last.z); if (q) lab(pick, null, g, short(s.label, 22), q[0], q[1] - 14, 12, TH.text, true, true); } }
      SM.roots.map((x, i) => [i, x.size]).sort((a, b) => b[1] - a[1]).forEach(([i]) => { const b = Q.anchor[i]; if (!b) return; const on = s && s.kind === "sem" && s.s === i; if (s && !on) return; const p = cam.p(b[0], b[1], zTop(b[0], b[1])); if (!p) return;
        lab(pick, { kind: "sem", s: i, tip: `<b>${esc(Q.semName(i))}</b><br>点击：各层只亮这一簇，并画出它的位置轨迹` }, g, short(Q.semName(i), 14), p[0], p[1], on ? 12 : 10.5, on ? TH.text : TH.sub, on, true); });
      if (cam.k >= 1.6 && (!s || s.kind === "sem")) for (let c = 0; c < Q.KSUB; c++) { const a = Q.subAnchor[c]; if (!a || a[2] < 8 || (s && Q.subRoot[c] !== s.s)) continue; const p = cam.p(a[0], a[1], zTop(a[0], a[1])); if (!p) continue;
        lab(pick, { kind: "sub", c, tip: `<b>${esc(Q.subName(c))}</b><br>${esc(Q.semName(Q.subRoot[c]))} 的子簇 · 点击：看它每层的位置与篇数` }, g, short(Q.subName(c), 12), p[0], p[1] + 12, 9.5, TH.sub, false, true); }
    },
    side() {
      const Q = ndata(), s = this.sel, spark = (attr, id, name, col, c, on) => { const mx = Math.max(1, ...c); return `<div class="t-sp${on ? " on" : ""}" ${attr}="${id}" title="${esc(this.layers.map((L, j) => `${this.P.name(L.q)} ${c[j]}`).join(" · "))}"><span class="sw" style="background:${col}"></span><span class="nm">${esc(short(name, 15))}</span><span class="t-bs">${Array.from(c).map(v => `<i style="height:${(v / mx * 100).toFixed(0)}%"></i>`).join("")}</span></div>`; };
      let h = `<h3>怎么看</h3><p class="mut"><b>每一层是${this.P.month ? "一个月" : "一个季度"}的内容地形</b>，最下面最早，最上面是 ${esc(this.qs.length ? this.P.name(this.qs[this.qs.length - 1]) : "–")}。位置与平面语义地图相同，<b>山高用同一把尺子</b>，层与层之间能直接比出哪类内容在长、哪类在缩。<b>点一个簇名、下面任一行，或在“找”框输入概念、语义簇或目录</b>：各层用金色标出它的笔记，并画出每层的位置轨迹，点的大小 = 当期篇数。</p>`;
      h += `<p class="mut" style="font-size:.74rem">分层按材料日期：文件名里的日期优先，其次 frontmatter；不用文件修改时间，库内整理会批量改动它。${Q.undated ? `两者都没有的 ${fmt(Q.undated)} 篇日期不详，不进任何一层。` : ""}</p>`;
      if (this.st.color !== "sem") { const a = Q.axes[+this.st.color.slice(1)]; h += grad([divColor(-1), divColor(0), divColor(1)], ["偏" + a.neg, "全库平均", "偏" + a.pos]); }
      if (s && s.kind === "note") h += noteSide(s.i);
      else if (s) {
        const c = this.layerCounts(s), inLayers = c.reduce((a, b) => a + b, 0);
        h += `<h2>${esc(s.label)}</h2><div class="mut">${KIND_CN[s.kind]}${s.kind === "concept" ? ` · <a data-concept="${s.k}">概念详情</a> · <a data-cross="${s.k}">在对照页看</a>` : ""} · 共 ${fmt(s.notes.length)} 篇，其中 ${fmt(inLayers)} 篇落在这 ${this.layers.length} ${this.P.month ? "个月" : "季"}</div>` + tbars(this.layers.map((L, j) => [this.P.name(L.q), c[j]]));
        const t = dimensionTrend(s.notes); if (t) h += `<h3>语义维度随时间</h3>` + t;
        if (s.kind === "sem") { const subs = []; for (let k = 0; k < Q.KC2; k++) if (Q.subRoot[k] === s.s && Q.subSize[k]) subs.push(k); if (subs.length > 1) h += `<h3>它的子簇（每层篇数，点击选中）</h3><div class="t-spk">` + subs.sort((a, b) => Q.subSize[b] - Q.subSize[a]).map(k => spark("data-c", k, Q.subName(k), Q.subCol[k], this.subCnt[k], false)).join("") + `</div>`; }
      }
      const roots = SM.roots.map((x, i) => i).sort((a, b) => SM.roots[b].size - SM.roots[a].size);
      h += `<h3>全部语义大簇（${roots.length} 个，每层篇数，点击选中）</h3><div class="t-spk">` + roots.map(i => spark("data-s", i, Q.semName(i), scolT(i), this.rootCnt[i], s && s.kind === "sem" && s.s === i)).join("") + `</div>`;
      return h;
    },
    bindSide(el, view) {
      el.querySelectorAll(".t-sp[data-s]").forEach(d => d.onclick = () => { const i = +d.dataset.s; this.sel = this.sel && this.sel.kind === "sem" && this.sel.s === i ? null : objSel({ kind: "sem", s: i }); view.refresh(); });
      el.querySelectorAll(".t-sp[data-c]").forEach(d => d.onclick = () => { this.sel = objSel({ kind: "sub", c: +d.dataset.c }); view.refresh(); });
    },
    onPick(it) {
      if (!it) { this.sel = null; return; }
      if (it.kind === "sem") this.sel = this.sel && this.sel.kind === "sem" && this.sel.s === it.s ? null : objSel({ kind: "sem", s: it.s });
      else if (it.kind === "sub") this.sel = objSel({ kind: "sub", c: it.c });
      else if (it.kind === "note") this.sel = objSel({ kind: "note", i: it.k });
    },
    selectObject(o) { this.sel = objSel(o); },
    selectConcept(k) { this.sel = objSel({ kind: "concept", k }); },
  };

  /* ================= 视图宿主：一块画布 + 选项栏 + 右栏；拖动旋转与改俯角，滚轮缩放，Shift 拖动平移，双击复位，点选 ================= */
  let tipEl = null, hovEl = null;
  function tip(html, x, y) { if (!tipEl) { tipEl = document.createElement("div"); tipEl.className = "t-tip"; document.body.appendChild(tipEl); } if (!html) { tipEl.style.display = "none"; return; } tipEl.innerHTML = html; tipEl.style.display = "block"; tipEl.style.left = Math.min(x + 14, innerWidth - 380) + "px"; tipEl.style.top = (y + 14) + "px"; }
  function hov(x, y) { if (!hovEl) { hovEl = document.createElement("div"); hovEl.className = "t-hov"; document.body.appendChild(hovEl); } if (x == null) { hovEl.style.display = "none"; return; } hovEl.style.display = "block"; hovEl.style.left = x + "px"; hovEl.style.top = y + "px"; }
  const segD2 = (p, q, x, y) => { const dx = q[0] - p[0], dy = q[1] - p[1], L = dx * dx + dy * dy || 1e-9, u = clamp(((x - p[0]) * dx + (y - p[1]) * dy) / L, 0, 1), ex = p[0] + u * dx - x, ey = p[1] + u * dy - y; return ex * ex + ey * ey; };
  class View {
    constructor({ cv, optsEl, sideEl, visible }) { Object.assign(this, { cv, optsEl, sideEl, visible, cam: new Cam(cv), scene: null, built: new Set(), pick: [], raf: 0 }); this.bind(); views.push(this); if (window.ResizeObserver) new ResizeObserver(() => this.schedule()).observe(cv); }
    use(scene) { this.scene = scene; this.cam.reset(scene.cam); this.ensure(); this.refresh(); }
    ensure() { const sc = this.scene; if (!this.built.has(sc.id) || (sc.stale && sc.stale())) { sc.build(); this.built.add(sc.id); } }
    refresh() { if (!this.scene || !this.visible()) return; this.ensure(); this.renderOpts(); this.renderSide(); this.schedule(); }   // 先按当前设置重算场景，再画选项栏与右栏
    schedule() { if (!this.raf && this.scene && this.visible()) this.raf = requestAnimationFrame(() => { this.raf = 0; this.draw(); }); }
    draw() {
      const cam = this.cam, sc = this.scene; if (!cam.size()) return; this.ensure(); const g = cam.g; g.fillStyle = TH.bg; g.fillRect(0, 0, cam.W, cam.H);
      if (TH.dark) { const h = g.createRadialGradient(cam.W / 2, cam.H * .55, 40, cam.W / 2, cam.H * .55, Math.max(cam.W, cam.H) * .55); h.addColorStop(0, "rgba(40,42,52,.55)"); h.addColorStop(1, "rgba(0,0,0,0)"); g.fillStyle = h; g.fillRect(0, 0, cam.W, cam.H); }
      const fr = sc.frames(), zs = fr.map(f => f[0]); cam.basis((Math.min(...zs) + Math.max(...zs)) * .45, fr); placed.length = 0; SEQ.v = 0; this.pick = []; sc.draw(cam, this.pick);
    }
    renderOpts() {
      const sc = this.scene; if (!this.optsEl) return; const any = sc.search === "any";
      this.optsEl.innerHTML = sc.opts().map(o => `<span class="t-og"><span class="t-ol">${o.label}</span>${o.choices.map(([v, t]) => `<button class="ui${sc.st[o.key] === v ? " on" : ""}" data-k="${o.key}" data-v="${v}">${esc(t)}</button>`).join("")}</span>`).join("") +
        `<span class="t-og"><span class="t-ol">底色</span>${Object.entries(THEMES).map(([k, t]) => `<button class="ui${TH === t ? " on" : ""}" data-theme="${k}">${t.name}</button>`).join("")}</span>` + (sc.search ? `<span class="t-og"><span class="t-ol">${any ? "找" : "找概念"}</span><input class="t-q" list="${any ? "t-olist" : "t-clist"}" placeholder="${any ? "概念、语义簇或目录，如 HBM" : "输入概念名后回车，如 HBM"}"></span>` : "");
      this.optsEl.querySelectorAll("button[data-k]").forEach(b => b.onclick = () => { sc.st[b.dataset.k] = b.dataset.v; if (!(sc.cheap && sc.cheap(b.dataset.k))) this.built.delete(sc.id); this.refresh(); });
      this.optsEl.querySelectorAll("button[data-theme]").forEach(b => b.onclick = () => setTheme(b.dataset.theme));
      const q = this.optsEl.querySelector(".t-q"); if (!q) return;
      let last = null; const apply = () => { if (q.value === last) return; last = q.value; if (any) { const o = resolveObject(q.value); if (o) sc.selectObject(o); else return; } else { const k = findConcept(q.value); if (k >= 0) sc.selectConcept(k); else return; } this.renderSide(); this.schedule(); };
      if (any) q.onfocus = () => objects(); else ensureList();
      q.onchange = apply; q.onkeydown = e => { if (e.key === "Enter") apply(); };             // 回车或从下拉里选中都生效
    }
    renderSide() {
      if (!this.sideEl) return; const el = this.sideEl; el.innerHTML = this.scene.side();
      el.querySelectorAll("a[data-concept]").forEach(a => a.onclick = () => showConcept(+a.dataset.concept));
      el.querySelectorAll("a[data-obj-c]").forEach(a => a.onclick = () => { if (this.scene.selectObject) { this.scene.selectObject({ kind: "concept", k: +a.dataset.objC }); this.renderSide(); this.schedule(); } });
      if (this.scene.bindSide) this.scene.bindSide(el, this);
    }
    hit(mx, my) {   // 先看标签框，其次是大圆点与拱线，再是最近的点（相近时取画在最上面的），最后放宽拱线
      for (let i = this.pick.length - 1; i >= 0; i--) { const b = this.pick[i].box; if (b && mx >= b[0] && mx <= b[2] && my >= b[1] - 2 && my <= b[3] + 1) return this.pick[i]; }
      let bxy = null, dxy = 100; for (const it of this.pick) if (!it.box && !it.arc && it.x != null) { const d = (it.x - mx) ** 2 + (it.y - my) ** 2; if (d < dxy) { dxy = d; bxy = it; } } if (bxy) return bxy;
      const arcHit = lim => { let b = null, bd = lim; for (const it of this.pick) if (it.arc) for (let j = 1; j < it.arc.length; j++) { const d = segD2(it.arc[j - 1], it.arc[j], mx, my); if (d < bd) { bd = d; b = it; } } return b; };
      const tight = arcHit(10); if (tight) return tight;
      let best = null; for (const S of this.scene.sets || []) { const h = S.nearest(mx, my, 8); if (h && (!best || h.d < best.d - 9 || (h.d <= best.d + 9 && h.ord > best.ord))) best = h; }
      if (best) { const S = best.set, k = best.k; return { kind: S.kind, k, i: k, x: S.sx[k], y: S.sy[k], point: true, tip: () => S.tip(k) }; }
      return arcHit(144);
    }
    bind() {
      const cv = this.cv, cam = this.cam; let drag = null;
      cv.addEventListener("pointerdown", e => { drag = { x: e.clientX, y: e.clientY, az: cam.az, el: cam.el, tx: cam.tx, ty: cam.ty, pan: e.shiftKey, moved: false }; cv.setPointerCapture(e.pointerId); });
      cv.addEventListener("pointermove", e => {
        const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
        if (drag) { const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true; if (drag.pan) { cam.tx = drag.tx + dx; cam.ty = drag.ty + dy; } else { cam.az = drag.az - dx * .0075; cam.el = clamp(drag.el + dy * .006, EL_MIN, EL_MAX); } tip(); hov(); this.schedule(); return; }
        const h = this.hit(mx, my); cv.style.cursor = h ? "pointer" : "grab"; tip(h ? (typeof h.tip === "function" ? h.tip() : h.tip) : null, e.clientX, e.clientY); if (h && h.point) hov(r.left + h.x, r.top + h.y); else hov();
      });
      cv.addEventListener("pointerleave", () => { tip(); hov(); });
      cv.addEventListener("pointerup", e => { const d = drag; drag = null; if (!d || d.moved) return; const r = cv.getBoundingClientRect(); this.scene.onPick(this.hit(e.clientX - r.left, e.clientY - r.top)); hov(); this.renderSide(); this.schedule(); });
      cv.addEventListener("dblclick", () => { cam.reset(this.scene.cam); this.schedule(); });
      cv.addEventListener("wheel", e => { e.preventDefault(); tip(); hov(); const r = cv.getBoundingClientRect(), mx = e.clientX - r.left - cam.W / 2, my = e.clientY - r.top - cam.H / 2, nk = clamp(cam.k * Math.exp(-e.deltaY * .0015), .5, 8), q = nk / cam.k; cam.tx = (cam.tx - mx) * q + mx; cam.ty = (cam.ty - my) * q + my; cam.k = nk; this.schedule(); }, { passive: false });
      addEventListener("keydown", e => { if (e.key === "Escape" && this.scene && this.visible()) { this.scene.onPick(null); this.renderSide(); this.schedule(); } });
      addEventListener("resize", () => this.schedule());
    }
  }
  let listReady = false, BYDF = null;
  function ensureList() { if (listReady) return; listReady = true; BYDF = [...Array(N).keys()].sort((a, b) => DF(b) - DF(a)); const dl = document.createElement("datalist"); dl.id = "t-clist"; dl.innerHTML = BYDF.slice(0, 3000).map(k => `<option value="${esc(NM[k])}">`).join(""); document.body.appendChild(dl); }
  function findConcept(v) { const q = String(v || "").trim().toLowerCase(); if (!q) return -1; if (idxOf.has(v.trim())) return idxOf.get(v.trim()); ensureList(); let k = BYDF.find(i => NM[i].toLowerCase() === q); if (k === undefined) k = BYDF.find(i => NM[i].toLowerCase().startsWith(q)); if (k === undefined) k = BYDF.find(i => NM[i].toLowerCase().includes(q)); return k === undefined ? -1 : k; }

  /* ---- 页面上的“平面 / 地形 / 时间地层”切换：记在本浏览器；平面部分的显隐由 CSS 按 .tmode 控制，只在页面可见时才计算 ---- */
  function mountSwitch({ page, key, sw, scenes, optsEl, sideEl, cv }) {
    const pid = page.replace("pg-", ""), pg = document.getElementById(page); let mode = localStorage.getItem(key) || "flat"; if (mode !== "flat" && !scenes[mode]) mode = "flat";
    const view = new View({ cv, optsEl, sideEl, visible: () => cur === pid && mode !== "flat" });
    const show = () => { if (mode === "flat" || cur !== pid) return; if (view.scene !== scenes[mode]) view.use(scenes[mode]); else view.refresh(); };
    const apply = () => { pg.classList.toggle("tmode", mode !== "flat"); pg.dataset.tview = mode; sw.querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.v === mode)); tip(); hov(); requestAnimationFrame(show); };
    sw.onclick = e => { const b = e.target.closest("button[data-v]"); if (!b || b.dataset.v === mode) return; mode = b.dataset.v; localStorage.setItem(key, mode); apply(); if (mode === "flat" && onShow[pid]) requestAnimationFrame(() => onShow[pid]()); };
    apply(); return { view, isFlat: () => mode === "flat", onShow: show };
  }

  /* ================= 对照页双层视图的“地形”：选中状态、右栏与图例都沿用对照页，本块只负责画与点选 ================= */
  function makeDeck(api) {   // api: { cv, state(), pairs(), lowerBy(), scol(s), pickConcept(k), pickNote(i), pickSroot(s), visible() }
    let FU = null, FL = null, RU = null, RL = null, ovKey = null, ovRings = null, rev = -1, cmKey = null, cmask = null, nmKey = null, nmask = null;   // 对照页的选中状态是原地修改的，按数组本身判断是否换了选中
    const levels = levelsOf(12, .04, .94), rel = .3, GAP = 1.45;
    const sc = {
      id: "deck", st: {}, cam: { az: -.3, el: .46 },
      build() {
        const C = cdata(), Q = ndata(); rev = C.rev;
        FU = buildField({ n: N, x: C.cx, y: C.cy, w: C.wdf, cat: C.co }, { G: 190, K: C.KC, env: true, sig: .0095, sigGrow: 1.6, sigD: .045, densMix: .42, densPow: .6, densWeight: true, relief: rel }); RU = territoryRings(FU, levels);
        FL = buildField({ n: Q.n, x: Q.nx, y: Q.ny, w: new Float32Array(Q.n).fill(1), cat: Int16Array.from(Q.NN, r => r[2]), cat2: Int16Array.from(Q.lroot, r => r >= 0 ? r : C.KC) }, { G: 190, K: Q.KS, K2: C.KC + 1, env: false, sigD: .026, densPow: .55, relief: rel }); RL = territoryRings(FL, levels);
        this.PU = new PtSet("concept", N, C.cx, C.cy, k => conceptTip(k) + "<br><span class=\"mut\">点击：下层亮出提到它的笔记</span>").place(RU, GAP, rel);
        this.PL = new PtSet("note", Q.n, Q.nx, Q.ny, i => noteTip(i) + "<br><span class=\"mut\">点击：上层亮出它提到的概念</span>").place(RL, 0, rel);
        this.sets = [this.PL, this.PU]; this.order = [...Array(N).keys()].sort((a, b) => DF(b) - DF(a));
      },
      stale: () => rev !== cdata().rev,
      frames: () => [[0, RB], [GAP, RB], [GAP + rel, .5]],
      draw(cam, pick) {
        const C = cdata(), Q = ndata(), g = cam.g, K = levels.length, s = api.state(), any = s.kind !== null, zL = (x, y) => fieldAt(FL, x, y) * rel, zU = (x, y) => GAP + fieldAt(FU, x, y) * rel;
        const byLink = api.lowerBy() === "l", dim = any ? .55 : 0, PU = this.PU, PL = this.PL, zs = zoomSize(cam), notes = s.notes || [];
        if (nmKey !== s.notes) { nmKey = s.notes; nmask = null; if (s.notes) { nmask = new Uint8Array(Q.n); s.notes.forEach(i => nmask[i] = 1); } } if (cmKey !== s.concepts) { cmKey = s.concepts; cmask = null; if (s.concepts) { cmask = new Uint8Array(N); s.concepts.forEach(k => cmask[k] = 1); } }
        const cache = new Map(), lowerCat = i => byLink ? (Q.lroot[i] >= 0 ? Q.lroot[i] : -1) : Q.NN[i][2], lowerHex = c => byLink ? (c >= 0 ? ccol(c) : GREYHEX) : api.scol(c);
        const colL = i => { if (nmask) return nmask[i] ? GOLD : (cache.get("lo") || (cache.set("lo", dcolor(GREYHEX, false)), cache.get("lo"))); const c = lowerCat(i), key = "l" + c; let v = cache.get(key); if (!v) cache.set(key, v = dcolor(lowerHex(c), true)); return v; };
        const colU = k => { if (any) return cmask && cmask[k] ? GOLD : (cache.get("uo") || (cache.set("uo", dcolor(GREYHEX, false)), cache.get("uo"))); const key = "u" + C.co[k]; let v = cache.get(key); if (!v) cache.set(key, v = dcolor(lcolT(C.co[k]), true)); return v; };
        const sizeL = i => (nmask && nmask[i] ? 2.2 : 1.3) * zs, sizeU = k => ((cmask && cmask[k] ? 1.2 : 0) + 1.2 + 2 * Math.pow(C.wdf[k], .8)) * zs;
        drawPlane(cam, 0, .95, "下层 · 内容地形（笔记）"); PL.begin(); PL.draw(cam, PL.free, colL, sizeL);
        drawRings(cam, RL, 0, rel, R => ringStyle(R, byLink ? (R.cat2 >= 0 && R.cat2 < C.KC ? ccol(R.cat2) : GREYHEX) : api.scol(R.cat), K, dim), ri => PL.draw(cam, PL.byRing[ri], colL, sizeL));
        if (any && notes.length && notes.length < Q.n) {        // 选中对象的笔记分布：金色等高线贴在下层地形上
          if (ovKey !== notes) { ovKey = notes; const w = new Float32Array(Q.n); notes.forEach(i => w[i] = 1); ovRings = contourRings(buildField({ n: Q.n, x: Q.nx, y: Q.ny, w }, { G: 150, env: false, sigD: .03, densPow: .6 }), notes.length <= 3 ? [.2, .5] : [.12, .3, .5, .72], { minArea: notes.length <= 3 ? 1 : 4 }); }
          overlay(cam, ovRings, zL);
        }
        const bySem = new Map(); if (any) notes.forEach(i => bySem.set(Q.NN[i][2], (bySem.get(Q.NN[i][2]) || 0) + 1)); const topSem = [...bySem].sort((a, b) => b[1] - a[1]).slice(0, 6);
        const gold = (a, b, w) => { if (a && b) strokePts(g, [a, b], "rgba(214,160,40,.85)", w); };
        if (!any) api.pairs().forEach(p => { const a = C.rootPos[p.l], b = Q.anchor[p.s]; if (!a || !b) return; const A = cam.p(a[0], a[1], zU(a[0], a[1])), B = cam.p(b[0], b[1], zL(b[0], b[1])); if (A && B) strokePts(g, [A, B], css(rgb(ccol(p.l)), .5), Math.max(1, Math.sqrt(p.n) / 5)); });
        else if (s.focusC >= 0) { const A = cam.p(C.cx[s.focusC], C.cy[s.focusC], zU(C.cx[s.focusC], C.cy[s.focusC])); topSem.forEach(([si, n]) => { const b = Q.anchor[si]; if (b) gold(A, cam.p(b[0], b[1], zL(b[0], b[1])), Math.max(1.2, Math.sqrt(n) / 3)); }); }
        else if (s.focusN >= 0) { const B = cam.p(Q.nx[s.focusN], Q.ny[s.focusN], zL(Q.nx[s.focusN], Q.ny[s.focusN])); (s.concepts || []).slice().sort((a, b) => DF(b) - DF(a)).slice(0, 16).forEach(k => gold(cam.p(C.cx[k], C.cy[k], zU(C.cx[k], C.cy[k])), B, 1)); }
        else if ((s.concepts || []).length) { let ax = 0, ay = 0; s.concepts.forEach(k => { ax += C.cx[k]; ay += C.cy[k]; }); ax /= s.concepts.length; ay /= s.concepts.length; const A = cam.p(ax, ay, zU(ax, ay)); topSem.forEach(([si, n]) => { const b = Q.anchor[si]; if (b) gold(A, cam.p(b[0], b[1], zL(b[0], b[1])), Math.max(1, Math.sqrt(n) / 3)); }); }
        drawPlane(cam, GAP, TH.dark ? .6 : .62, "上层 · 概念山脉（概念）"); PU.begin(); PU.draw(cam, PU.free, colU, sizeU);
        drawRings(cam, RU, GAP, rel, R => ringStyle(R, lcolT(R.cat), K, dim), ri => PU.draw(cam, PU.byRing[ri], colU, sizeU));
        if (s.focusC >= 0) { const k = s.focusC, p = PU.at(k) || cam.p(C.cx[k], C.cy[k], PU.z[k]); if (p) { dot(g, p, 5, GOLD_L, TH.dark ? "#fff" : "#20211f"); lab(pick, { kind: "concept", k, tip: () => conceptTip(k) }, g, NM[k], p[0], p[1] - 9, 12.5, TH.text, true, true); } }
        else if (s.focusN >= 0) { const i = s.focusN, p = PL.at(i) || cam.p(Q.nx[i], Q.ny[i], PL.z[i]); if (p) { dot(g, p, 5, GOLD_L, TH.dark ? "#fff" : "#20211f"); lab(pick, null, g, short(SM.titles[i], 26), p[0], p[1] - 9, 12, TH.text, true, true); } }
        // 标签：语义大簇名（全部）→ 上层概念名（数量随缩放增加；选中时只标选中的概念）→ 放大后下层笔记标题
        SM.roots.map((x, i) => [i, x.size]).sort((a, b) => b[1] - a[1]).forEach(([i]) => { const b = Q.anchor[i]; if (!b) return; const p = cam.p(b[0], b[1], zL(b[0], b[1]) + .01); if (!p) return; const hot = bySem.has(i) && topSem.some(t => t[0] === i);
          lab(pick, { kind: "sem", s: i, tip: `<b>${esc(Q.semName(i))}</b><br>${fmt(SM.roots[i].size)} 篇 · 点击：上层亮出这类内容特有的概念` }, g, short(Q.semName(i), 14), p[0], p[1], hot ? 12 : 10.5, hot ? "#b07a10" : TH.sub, hot, true); });
        const budget = Math.min(360, Math.round(18 * cam.k * cam.k)); let n = 0, tries = 0;
        for (const k of (any ? (s.concepts || []).slice().sort((a, b) => DF(b) - DF(a)) : this.order)) { if (n >= budget || tries > budget * 8) break; if (k === s.focusC) continue; const q = PU.at(k); if (!onScreen(cam, q)) continue; tries++; if (lab(pick, { kind: "concept", k, tip: () => conceptTip(k) }, g, short(NM[k], 16), q[0], q[1] - 6, 10.5, TH.text)) n++; }
        if (cam.k >= 2) labelNear(cam, pick, PL, any ? notes : Array.from({ length: Q.n }, (_, i) => i), i => SM.titles[i], i => ({ kind: "note", k: i, i, tip: () => noteTip(i) }), Math.min(120, Math.round(6 * cam.k * cam.k)));
      },
      onPick(it) { if (!it) return; if (it.kind === "concept") api.pickConcept(it.k); else if (it.kind === "note") api.pickNote(it.k); else if (it.kind === "sem") api.pickSroot(it.s); },
    };
    const view = new View({ cv: api.cv, optsEl: null, sideEl: null, visible: api.visible });
    view.scene = sc; view.cam.reset(sc.cam);
    view.renderSide = () => {}; view.renderOpts = () => {};
    return { draw: () => { view.schedule(); }, reset: () => { view.cam.reset(sc.cam); view.schedule(); }, view };
  }

  /* ---- 供浏览器检查脚本读取可点对象的屏幕位置：标签、拱线、点（含四周 minGap 像素内没有别的点、也不在标签下面的“孤立点”） ---- */
  const probe = () => views.map(v => ({ scene: v.scene && v.scene.id, visible: v.visible(), k: v.cam.k, picks: v.pick.map(p => p.arc ? { kind: p.kind, arc: true, x: p.arc[p.arc.length >> 1][0], y: p.arc[p.arc.length >> 1][1] } : p.box ? { kind: p.kind, label: true, x: (p.box[0] + p.box[2]) / 2, y: (p.box[1] + p.box[3]) / 2 - 2 } : { kind: p.kind, x: p.x, y: p.y }),
    points: ((v.scene && v.scene.sets) || []).map(S => { let drawn = 0; for (let k = 0; k < S.n; k++) if (S.fr[k] === S.f) drawn++; return { kind: S.kind, n: S.n, drawn }; }) }));
  function isolated(vi, kind, minGap = 10, limit = 20) {
    const v = views[vi], S = ((v && v.scene && v.scene.sets) || []).find(S => S.kind === kind); if (!S) return [];
    const boxes = v.pick.filter(p => p.box).map(p => p.box), all = [...((v.scene && v.scene.sets) || [])], out = [], W = v.cam.W, H = v.cam.H;
    for (let k = 0; k < S.n && out.length < limit; k++) {
      if (S.fr[k] !== S.f) continue; const x = S.sx[k], y = S.sy[k]; if (x < 30 || y < 30 || x > W - 30 || y > H - 30) continue;
      if (boxes.some(b => x >= b[0] - 4 && x <= b[2] + 4 && y >= b[1] - 6 && y <= b[3] + 5)) continue;
      if (v.pick.some(p => p.arc && p.arc.some((q, j) => j && segD2(p.arc[j - 1], q, x, y) < 196))) continue;
      let ok = true; for (const T of all) { for (let j = 0; j < T.n && ok; j++) { if ((T === S && j === k) || T.fr[j] !== T.f) continue; if ((T.sx[j] - x) ** 2 + (T.sy[j] - y) ** 2 < minGap * minGap) ok = false; } if (!ok) break; }
      if (ok) out.push({ k, x, y, name: kind === "concept" ? NM[k] : SM.titles[k] });
    }
    return out;
  }
  GRAIN.on(() => { CDATA = null; views.forEach(v => { v.built.clear(); v.refresh(); }); });   // 时间粒度一变，“最近两期 / 升温”、内容地形的“最近两期”与时间地层都要重算
  const bench = () => views.filter(v => v.visible() && v.scene).map(v => { const t0 = performance.now(); v.built.delete(v.scene.id); v.ensure(); const t1 = performance.now(); v.draw(); const t2 = performance.now(); v.draw(); return { scene: v.scene.id, build_ms: Math.round(t1 - t0), first_draw_ms: Math.round(t2 - t1), draw_ms: Math.round(performance.now() - t2) }; });   // 供浏览器检查脚本量构建与每帧耗时
  return { SEM_OK, probe, isolated, bench, mountSwitch, makeDeck, scenes: { mountains: Mountains, landscape: Landscape, strata: Strata }, setTheme, themes: THEMES, theme: () => TH, legendHtml: () => `<span class="t-og"><span class="t-ol">底色</span>${Object.entries(THEMES).map(([k, t]) => `<button class="ui${TH === t ? " on" : ""}" data-theme="${k}">${t.name}</button>`).join("")}</span>` };
})();

/* ---------- 对照：概念图谱（点 = 概念）与语义地图（点 = 笔记）放在一起看。并排联动、对应矩阵、双层视图共用一个选中状态 ---------- */
(() => {
  const SM = D.semantic, side = () => document.getElementById("xside");
  if (!SM || SM.version !== "semantic-clusters-1.0" || !Array.isArray(SM.members) || SM.members.length !== SM.nodes.length) {
    onShow.cross = () => { side().innerHTML = '<div class="empty">本代结构还没有“笔记提到哪些概念”的对照数据：等下一次结构构建。</div>'; };
    return;
  }
  const NN = SM.nodes, TITLES = SM.titles, PATHS = SM.paths, R = SM.roots, NNOTE = NN.length, GREY = "#c9c4b4", $ = id => document.getElementById(id);
  const SPAL = ["#1f77b4","#ff7f0e","#2ca02c","#d62728","#9467bd","#8c564b","#e377c2","#7f7f7f","#bcbd22","#17becf","#aec7e8","#ffbb78","#98df8a","#ff9896","#c5b0d5","#c49c94","#f7b6d2","#c7c7c7","#dbdb8d","#9edae5"];
  const linkRootOf = k => { if (k < 0 || !hasHierarchy) return -1; const n = hierarchyById.get(SM.link_ids[k]); return n ? n.root_id : -1; };
  const LROOT = NN.map(n => linkRootOf(n[6])), lcol = r => r < 0 ? GREY : ccol(r), scol = s => SPAL[s % SPAL.length];
  const lname = r => r < 0 ? "没有链接簇" : clusterName(r), sname = s => R[s] ? (R[s].display_name || (R[s].concept_counts || []).slice(0, 2).map(x => x[0]).join(" / ") || R[s].id) : "语义簇 " + s;
  const short = (s, n) => s.length > n ? s.slice(0, n) + "…" : s;
  const obs = p => `obsidian://open?vault=${encodeURIComponent((document.getElementById("svault") || {}).value || localStorage.getItem("metalayer.vault") || "")}&file=${encodeURIComponent(p.replace(/\.md$/, ""))}`;
  /* 笔记 → 概念（差分解码），概念 → 笔记（反向索引）；第一次打开本页时才建 */
  let MEM = null, C2N = null;
  function prepare() { if (MEM) return; MEM = XIDX.members(); C2N = XIDX.byConcept(); }
  /* ---- 选中状态 ---- */
  const St = { kind: null, label: "", concepts: null, notes: null, focusC: -1, focusN: -1, root: -1, need: 1 };
  const hlC = new Uint8Array(N), hlN = new Uint8Array(NNOTE);
  let noteColor = "l", pane = "side", inited = false, dragMode = "brush";          // 拖动 = 框选（默认）或平移；按住 Shift 临时反向
  function setSel(kind, label, concepts, notes, focusC = -1, focusN = -1, extra = {}) {
    Object.assign(St, { kind, label, concepts, notes, focusC, focusN, root: -1, need: 1 }, extra); hlC.fill(0); hlN.fill(0);
    (concepts || []).forEach(k => hlC[k] = 1); (notes || []).forEach(i => hlN[i] = 1); renderSide(); redraw(); syncLegend();
  }
  const clearSel = () => setSel(null, "", null, null);
  const count = (arr, f) => { const m = new Map(); arr.forEach(x => { const k = f(x); m.set(k, (m.get(k) || 0) + 1); }); return [...m].sort((a, b) => b[1] - a[1]); };
  function lifted(ns, top = 40) {                     // 一批笔记里比全库平均多出最多的概念
    const m = new Map(); ns.forEach(i => MEM[i].forEach(k => m.set(k, (m.get(k) || 0) + 1)));
    const floor = Math.max(3, Math.ceil(ns.length * .02)), out = [];
    m.forEach((v, k) => { if (v >= floor && C2N[k].length) out.push({ k, n: v, lift: (v / ns.length) / (C2N[k].length / NNOTE) }); });
    return out.sort((a, b) => b.lift * Math.log(1 + b.n) - a.lift * Math.log(1 + a.n)).slice(0, top);
  }
  const notesWhere = test => { const out = []; for (let i = 0; i < NNOTE; i++) if (test(i)) out.push(i); return out; };
  function selectConcept(k) { prepare(); setSel("concept", NM[k], [k], C2N[k], k, -1); }
  function selectNote(i) { prepare(); setSel("note", TITLES[i], MEM[i].filter(k => k < N), [i], -1, i); }
  function selectLroot(r) { prepare(); const cs = []; for (let k = 0; k < N; k++) if (CO(k) === r) cs.push(k); setSel("lroot", lname(r), cs, notesWhere(i => LROOT[i] === r), -1, -1, { root: r }); }
  function selectSroot(s) { prepare(); const ns = notesWhere(i => NN[i][2] === s); setSel("sroot", sname(s), lifted(ns).map(x => x.k), ns); }
  function selectCell(r, s) { prepare(); const ns = notesWhere(i => LROOT[i] === r && NN[i][2] === s); setSel("cell", lname(r) + " × " + sname(s), lifted(ns).map(x => x.k), ns); }
  function brushNotes(ns) { if (ns.length) { prepare(); setSel("brushN", `框选的 ${fmt(ns.length)} 篇笔记`, lifted(ns).map(x => x.k), ns); } }
  function brushConcepts(cs) {
    if (!cs.length) return; prepare(); const hit = new Map(); cs.forEach(k => C2N[k].forEach(i => hit.set(i, (hit.get(i) || 0) + 1)));
    const need = cs.length >= 5 ? 2 : 1, ns = []; hit.forEach((v, i) => { if (v >= need) ns.push(i); }); setSel("brushC", `框选的 ${fmt(cs.length)} 个概念`, cs, ns, -1, -1, { need });
  }
  /* ---- 平面视图：取景用分位数，少数被推得很远的小簇不把主体压成一团 ---- */
  const placed = [];
  function label(g, s, x, y, size, color, bold) {
    g.font = `${bold ? "700 " : ""}${size}px system-ui,"PingFang SC",sans-serif`; const w = g.measureText(s).width + 8, box = [x - w / 2, y - size, x + w / 2, y + 4]; if (placed.some(b => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])) return false; placed.push(box);
    g.textAlign = "center"; g.lineWidth = 3; g.strokeStyle = "rgba(250,247,238,.92)"; g.strokeText(s, x, y); g.fillStyle = color; g.fillText(s, x, y); return true;
  }
  class Flat {
    constructor(cv, n, xf, yf, opt) {
      Object.assign(this, { cv, n, xf, yf, opt, k: 1, tx: 0, ty: 0 }); this.g = cv.getContext("2d");
      const xs = [], ys = []; for (let i = 0; i < n; i++) { xs.push(xf(i)); ys.push(yf(i)); } xs.sort((a, b) => a - b); ys.sort((a, b) => a - b);
      const at = (arr, f) => arr[Math.max(0, Math.min(arr.length - 1, Math.round(arr.length * f)))], t = opt.trim;
      Object.assign(this, { minx: at(xs, t), maxx: at(xs, 1 - t), miny: at(ys, t), maxy: at(ys, 1 - t) }); this.bind();
    }
    size() {
      const r = this.cv.getBoundingClientRect(), dpr = window.devicePixelRatio || 1; if (!r.width || !r.height) return false; this.W = r.width; this.H = r.height;
      const w = Math.round(r.width * dpr), h = Math.round(r.height * dpr); if (this.cv.width !== w || this.cv.height !== h) { this.cv.width = w; this.cv.height = h; } this.g.setTransform(dpr, 0, 0, dpr, 0, 0);
      const pad = 26; this.s0 = Math.min((this.W - 2 * pad) / (this.maxx - this.minx || 1), (this.H - 2 * pad) / (this.maxy - this.miny || 1));
      this.ox = (this.W - (this.maxx - this.minx) * this.s0) / 2; this.oy = (this.H - (this.maxy - this.miny) * this.s0) / 2; return true;
    }
    px(x) { return ((x - this.minx) * this.s0 + this.ox) * this.k + this.tx; } py(y) { return ((y - this.miny) * this.s0 + this.oy) * this.k + this.ty; }
    sx(i) { return this.px(this.xf(i)); } sy(i) { return this.py(this.yf(i)); }
    draw() {
      if (!this.size()) return; const g = this.g, o = this.opt, any = St.kind !== null, hl = o.hl, few = o.selected() <= 300; placed.length = 0; g.clearRect(0, 0, this.W, this.H);
      for (let pass = 0; pass < 2; pass++) for (let i = 0; i < this.n; i++) {
        const on = any && hl[i]; if ((pass === 1) !== !!on) continue; const x = this.sx(i), y = this.sy(i); if (x < -8 || y < -8 || x > this.W + 8 || y > this.H + 8) continue;
        const r = o.radius(i) * (on && few ? 1.5 : 1) * Math.min(2.2, Math.sqrt(this.k)); g.globalAlpha = any ? (on ? .95 : .15) : o.alpha; g.fillStyle = any && !on ? GREY : o.color(i);
        if (r < 1.3) g.fillRect(x - r, y - r, 2 * r, 2 * r); else { g.beginPath(); g.arc(x, y, r, 0, 6.2832); g.fill(); }
      }
      g.globalAlpha = 1; const f = o.focus(); if (f >= 0) { g.strokeStyle = "#111"; g.lineWidth = 2; g.beginPath(); g.arc(this.sx(f), this.sy(f), 8, 0, 6.2832); g.stroke(); }
      o.labels(this, g); if (this.brush) { const b = this.brush; g.strokeStyle = "#111"; g.setLineDash([4, 3]); g.strokeRect(b.x0, b.y0, b.x1 - b.x0, b.y1 - b.y0); g.setLineDash([]); }
    }
    pick(mx, my) { let best = -1, bd = 64; const any = St.kind !== null; for (let i = 0; i < this.n; i++) { const dx = this.sx(i) - mx, dy = this.sy(i) - my, d = dx * dx + dy * dy - (any && this.opt.hl[i] ? 30 : 0); if (d < bd) { bd = d; best = i; } } return best; }
    bind() {
      const cv = this.cv; let drag = null;
      cv.addEventListener("wheel", e => { e.preventDefault(); const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top, nk = Math.max(.6, Math.min(40, this.k * Math.exp(-e.deltaY * .0015))), q = nk / this.k; this.tx = mx - (mx - this.tx) * q; this.ty = my - (my - this.ty) * q; this.k = nk; this.draw(); }, { passive: false });
      cv.addEventListener("pointerdown", e => { const r = cv.getBoundingClientRect(); drag = { x: e.clientX, y: e.clientY, tx: this.tx, ty: this.ty, moved: false, brush: (dragMode === "brush") !== e.shiftKey, l: r.left, t: r.top }; cv.setPointerCapture(e.pointerId); });
      cv.addEventListener("pointermove", e => {
        const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
        if (drag) { const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true; if (drag.brush) this.brush = { x0: drag.x - drag.l, y0: drag.y - drag.t, x1: mx, y1: my }; else { this.tx = drag.tx + dx; this.ty = drag.ty + dy; } this.draw(); tip(); return; }
        const i = this.pick(mx, my); tip(i >= 0 ? this.opt.tip(i) : null, e.clientX, e.clientY);
      });
      cv.addEventListener("pointerleave", () => tip());
      cv.addEventListener("pointerup", e => {
        const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top, d = drag; drag = null; if (!d) return;
        if (d.brush && this.brush) { const b = this.brush, x0 = Math.min(b.x0, b.x1), x1 = Math.max(b.x0, b.x1), y0 = Math.min(b.y0, b.y1), y1 = Math.max(b.y0, b.y1), out = []; this.brush = null; for (let i = 0; i < this.n; i++) { const x = this.sx(i), y = this.sy(i); if (x >= x0 && x <= x1 && y >= y0 && y <= y1) out.push(i); } this.opt.onBrush(out); if (!out.length) this.draw(); return; }
        if (!d.moved) { const i = this.pick(mx, my); if (i >= 0) this.opt.onPick(i); }
      });
    }
  }
  function tip(html, x, y) { const t = $("xtip"); if (!html) { t.style.display = "none"; return; } t.innerHTML = html; t.style.display = "block"; t.style.left = Math.min(x + 12, innerWidth - 400) + "px"; t.style.top = (y + 14) + "px"; }
  function centroids(n, key, xf, yf) { const m = new Map(); for (let i = 0; i < n; i++) { const k = key(i); if (k < 0) continue; const a = m.get(k) || [0, 0, 0]; a[0] += xf(i); a[1] += yf(i); a[2]++; m.set(k, a); } return [...m].map(([k, a]) => ({ k, x: a[0] / a[2], y: a[1] / a[2], n: a[2] })).sort((p, q) => q.n - p.n); }
  const cenL = centroids(N, CO, X, Y), cenS = centroids(NNOTE, i => NN[i][2], i => NN[i][0], i => NN[i][1]);
  const noteCol = i => noteColor === "l" ? lcol(LROOT[i]) : scol(NN[i][2]);
  const vC = new Flat($("xcvC"), N, X, Y, { hl: hlC, selected: () => (St.concepts || []).length, trim: .015, alpha: .8, radius: k => Math.max(1.1, Math.min(8, .9 + Math.sqrt(DF(k)) * .26)), color: k => lcol(CO(k)), focus: () => St.focusC,
    tip: k => `<b>${esc(NM[k])}</b><br>${esc(lname(CO(k)))} · 出现在 ${fmt(DF(k))} 篇笔记`, onPick: selectConcept, onBrush: brushConcepts,
    labels(v, g) { if (St.kind === null) cenL.slice(0, 16).forEach(c => label(g, short(lname(c.k), 12), v.px(c.x), v.py(c.y), 12, lcol(c.k), true)); else (St.concepts || []).slice().sort((a, b) => DF(b) - DF(a)).slice(0, St.kind === "note" ? 24 : 14).forEach(k => label(g, short(NM[k], 18), v.sx(k), v.sy(k) - 7, 11, "#111")); } });
  const vN = new Flat($("xcvN"), NNOTE, i => NN[i][0], i => NN[i][1], { hl: hlN, selected: () => (St.notes || []).length, trim: .002, alpha: .55, radius: () => 1.25, color: noteCol, focus: () => St.focusN,
    tip: i => `<b>${esc(TITLES[i])}</b><br>语义大簇：${esc(sname(NN[i][2]))}<br>链接大簇：${esc(lname(LROOT[i]))}${NN[i][5] ? " · " + NN[i][5] : ""}`, onPick: selectNote, onBrush: brushNotes,
    labels(v, g) { cenS.slice(0, 18).forEach(c => label(g, short(sname(c.k), 12), v.px(c.x), v.py(c.y), 11, St.kind === null ? "#333" : "#8a8478")); } });
  /* ---- 双层视图：上层概念图谱、下层语义地图，斜向俯视；直接拖动画面旋转（左右）和改俯角（上下），点一下选中 ---- */
  const deck = { cv: $("xcvD"), yaw: -18, tilt: 40, pts: null, rimC: null, rimN: null };
  /* 双层视图没有缩放平移，取景必须装下所有点：分位数框内的主体线性放到 ±B，框外的点（图谱里被推得很远的小簇）按对数收进平面边缘一圈，斜率在接缝处连续 */
  function rimAxis(vals, lo, hi) {
    const B = .82, mid = (lo + hi) / 2, half = (hi - lo) / 2 || 1; let mp = 1, mn = 1;
    vals.forEach(v => { const q = (v - mid) / half; if (q > mp) mp = q; if (-q > mn) mn = -q; });
    const side = m => {
      if (m <= 1 + (1 - B) / B) return a => a / m;                       // 框外没多少东西：整体线性缩一点就装得下
      const R = B * (m - 1) / (1 - B); let lo2 = 1e-6, hi2 = 1e6;          // 解 k/ln(1+k) = R，让框内外接缝处斜率相同
      for (let it = 0; it < 80; it++) { const k = Math.sqrt(lo2 * hi2); if (k / Math.log1p(k) < R) lo2 = k; else hi2 = k; }
      const k = Math.sqrt(lo2 * hi2), den = Math.log1p(k);
      return a => a <= 1 ? a * B : B + (1 - B) * Math.log1p(k * (a - 1) / (m - 1)) / den;
    };
    const fp = side(mp), fn = side(mn); return v => { const q = (v - mid) / half; return q >= 0 ? fp(q) : -fn(-q); };
  }
  function rimFrame(v) { const xs = [], ys = []; for (let i = 0; i < v.n; i++) { xs.push(v.xf(i)); ys.push(v.yf(i)); } const fx = rimAxis(xs, v.minx, v.maxx), fy = rimAxis(ys, v.miny, v.maxy); return (x, y) => [fx(x), fy(y)]; }
  function drawDeck() {
    const cv = deck.cv, r = cv.getBoundingClientRect(); if (!r.width || !r.height) return; vC.size(); vN.size();
    const dpr = window.devicePixelRatio || 1; cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr); const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0);
    const W = r.width, H = r.height, yaw = deck.yaw * Math.PI / 180, tilt = Math.sin(deck.tilt * Math.PI / 180), cs = Math.cos(yaw), sn = Math.sin(yaw), span = (Math.abs(sn) + Math.abs(cs)) * 1.06, gap = H * .235,
      Rr = Math.min((W / 2 - 24) / span, (H / 2 - gap - 16) / (span * tilt * .62)), any = St.kind !== null; g.clearRect(0, 0, W, H); placed.length = 0;
    const norm = (v, x, y) => (v === vC ? deck.rimC || (deck.rimC = rimFrame(vC)) : deck.rimN || (deck.rimN = rimFrame(vN)))(x, y);
    const proj = (nx, ny, top) => [W / 2 + (nx * cs - ny * sn) * Rr, H / 2 + (top ? -gap : gap) + (nx * sn + ny * cs) * Rr * tilt * .62];
    const P = (v, i, top) => { const q = norm(v, v.xf(i), v.yf(i)); return proj(q[0], q[1], top); };
    const plane = (top, text) => { const p = [[-1.06, -1.06], [1.06, -1.06], [1.06, 1.06], [-1.06, 1.06]].map(q => proj(q[0], q[1], top)); g.beginPath(); p.forEach((q, i) => i ? g.lineTo(q[0], q[1]) : g.moveTo(q[0], q[1])); g.closePath(); g.fillStyle = top ? "rgba(255,253,248,.80)" : "rgba(255,253,248,.95)"; g.fill(); g.strokeStyle = "#cfc8b8"; g.lineWidth = 1; g.stroke(); g.fillStyle = "#7b756a"; g.font = "12px system-ui,sans-serif"; g.textAlign = "left"; g.fillText(text, p[3][0] + 6, p[3][1] - 6); };
    const store = [];
    const pts = (v, n, top, hl, color, rad, alpha) => { for (let pass = 0; pass < 2; pass++) for (let i = 0; i < n; i++) { const on = any && hl[i]; if ((pass === 1) !== !!on) continue; const q = norm(v, v.xf(i), v.yf(i)), p = proj(q[0], q[1], top); if (pass === 0 || on) store.push([p[0], p[1], top ? 1 : 0, i, on ? 1 : 0]); g.globalAlpha = any ? (on ? .95 : .07) : alpha; g.fillStyle = any && !on ? GREY : color(i); const rr = rad(i) * (on ? 1.6 : 1); g.fillRect(p[0] - rr, p[1] - rr, 2 * rr, 2 * rr); } g.globalAlpha = 1; };
    const line = (p, q, color, alpha, width) => { g.strokeStyle = color; g.globalAlpha = alpha; g.lineWidth = width; g.beginPath(); g.moveTo(p[0], p[1]); g.lineTo(q[0], q[1]); g.stroke(); g.globalAlpha = 1; };
    plane(false, "下层 · 语义地图（点 = 笔记）"); pts(vN, NNOTE, false, hlN, noteCol, () => 1, .5);
    if (!any) matrix().pairs.forEach(x => { const a = cenL.find(c => c.k === x.l), b = cenS.find(c => c.k === x.s); if (a && b) line(proj(...norm(vC, a.x, a.y), true), proj(...norm(vN, b.x, b.y), false), lcol(x.l), .38, Math.max(1, Math.sqrt(x.n) / 4)); });
    else if (St.focusC >= 0) { const p = P(vC, St.focusC, true), ns = St.notes.length > 500 ? St.notes.filter((_, j) => j % Math.ceil(St.notes.length / 500) === 0) : St.notes; ns.forEach(i => line(p, P(vN, i, false), lcol(CO(St.focusC)), .22, .7)); }
    else if (St.focusN >= 0) { const q = P(vN, St.focusN, false); St.concepts.forEach(k => line(P(vC, k, true), q, lcol(CO(k)), .55, 1)); }
    else if ((St.concepts || []).length) { let ax = 0, ay = 0; St.concepts.forEach(k => { const q = norm(vC, X(k), Y(k)); ax += q[0]; ay += q[1]; }); const p = proj(ax / St.concepts.length, ay / St.concepts.length, true); count(St.notes, i => NN[i][2]).slice(0, 6).forEach(([s, n]) => { const c2 = cenS.find(c => c.k === s); if (c2) line(p, proj(...norm(vN, c2.x, c2.y), false), "#111", .35, Math.max(1, Math.sqrt(n) / 3)); }); }
    plane(true, "上层 · 概念图谱（点 = 概念）"); pts(vC, N, true, hlC, k => lcol(CO(k)), k => Math.max(.8, Math.min(5, .6 + Math.sqrt(DF(k)) * .16)), .75);
    const ring = (v, i, top) => { const p = P(v, i, top); g.strokeStyle = "#111"; g.lineWidth = 2; g.beginPath(); g.arc(p[0], p[1], 7, 0, 6.2832); g.stroke(); }; if (St.focusC >= 0) ring(vC, St.focusC, true); if (St.focusN >= 0) ring(vN, St.focusN, false);
    const lab = (s, p, c, b) => label(g, s, p[0], p[1], 11, c, b) || label(g, s, p[0], p[1] - 14, 11, c, b) || label(g, s, p[0], p[1] + 14, 11, c, b);   // 与更大的簇名重叠时先试上方、再试下方
    if (!any) { cenL.slice(0, 16).forEach(c => lab(short(lname(c.k), 18), proj(...norm(vC, c.x, c.y), true), lcol(c.k), true)); cenS.forEach(c => lab(short(sname(c.k), 18), proj(...norm(vN, c.x, c.y), false), "#333")); }
    else { (St.concepts || []).slice().sort((a, b) => DF(b) - DF(a)).slice(0, 12).forEach(k => { const p = P(vC, k, true); label(g, short(NM[k], 16), p[0], p[1] - 6, 11, "#111"); }); count(St.notes || [], i => NN[i][2]).slice(0, 5).forEach(([s]) => { const c2 = cenS.find(c => c.k === s); if (c2) { const p = proj(...norm(vN, c2.x, c2.y), false); label(g, short(sname(s), 18), p[0], p[1], 11, "#111", true); } }); }
    deck.pts = store;
  }
  (() => {
    const cv = deck.cv; let drag = null;
    cv.addEventListener("pointerdown", e => { drag = { x: e.clientX, y: e.clientY, yaw: deck.yaw, tilt: deck.tilt, moved: false }; cv.setPointerCapture(e.pointerId); cv.style.cursor = "grabbing"; });
    cv.addEventListener("pointermove", e => {
      if (drag) { const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true; deck.yaw = Math.max(-80, Math.min(80, drag.yaw + dx * .35)); deck.tilt = Math.max(15, Math.min(80, drag.tilt + dy * .3)); drawDeck(); tip(); return; }
      const hit = pickDeck(e); tip(hit ? (hit[2] ? vC.opt.tip(hit[3]) : vN.opt.tip(hit[3])) : null, e.clientX, e.clientY);
    });
    cv.addEventListener("pointerleave", () => tip());
    cv.addEventListener("pointerup", e => { const d = drag; drag = null; cv.style.cursor = "grab"; if (d && !d.moved) { const hit = pickDeck(e); if (hit) (hit[2] ? selectConcept : selectNote)(hit[3]); } });
    cv.addEventListener("dblclick", () => { deck.yaw = -18; deck.tilt = 40; drawDeck(); });
  })();
  /* 双层视图的“地形”：选中状态、右栏和图例沿用本页，地形块只负责画与点选 */
  let deckMode = localStorage.getItem("metalayer.deckmode") === "terrain" ? "terrain" : "flat";
  const tdeck = TERRAIN.makeDeck({ cv: $("xcvDT"), state: () => St, pairs: () => matrix().pairs, lowerBy: () => noteColor, scol,
    pickConcept: k => selectConcept(k), pickNote: i => selectNote(i), pickSroot: s => selectSroot(s), visible: () => cur === "cross" && pane === "deck" && deckMode === "terrain" });
  function setDeckMode(m) {
    deckMode = m; localStorage.setItem("metalayer.deckmode", m);
    document.querySelectorAll("#xdmode button").forEach(b => b.classList.toggle("on", b.dataset.d === m));
    $("x-deck").dataset.mode = m; $("xdtheme").innerHTML = m === "terrain" ? TERRAIN.legendHtml() : ""; requestAnimationFrame(redraw);
  }
  $("xdmode").onclick = e => { const b = e.target.closest("button[data-d]"); if (b && b.dataset.d !== deckMode) setDeckMode(b.dataset.d); };
  $("xdtheme").onclick = e => { const b = e.target.closest("button[data-theme]"); if (b) { TERRAIN.setTheme(b.dataset.theme); $("xdtheme").innerHTML = TERRAIN.legendHtml(); redraw(); } };
  function pickDeck(e) { if (!deck.pts) return null; const r = deck.cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top; let best = null, bd = 64; for (const p of deck.pts) { const dx = p[0] - mx, dy = p[1] - my, d = dx * dx + dy * dy - (p[4] ? 30 : 0) - (p[2] ? 6 : 0); if (d < bd) { bd = d; best = p; } } return best; }
  function redraw() { if (pane === "side") { vC.draw(); vN.draw(); } else if (pane === "deck") { if (deckMode === "terrain") tdeck.draw(); else drawDeck(); } }
  /* ---- 对应矩阵：链接大簇 × 语义大簇 ---- */
  let MX = null;
  function matrix() {
    if (MX) return MX; const cnt = new Map(), ls = new Map(), ss = new Map(); let total = 0;
    for (let i = 0; i < NNOTE; i++) { const l = LROOT[i]; if (l < 0) continue; const s = NN[i][2], key = l * 4096 + s; cnt.set(key, (cnt.get(key) || 0) + 1); ls.set(l, (ls.get(l) || 0) + 1); ss.set(s, (ss.get(s) || 0) + 1); total++; }
    const rows = [...ls].sort((a, b) => b[1] - a[1]).slice(0, 16).map(x => x[0]), cols = [...ss].sort((a, b) => b[1] - a[1]).slice(0, 18).map(x => x[0]);
    const cell = (l, s) => { const n = cnt.get(l * 4096 + s) || 0; return { n, lift: n ? n * total / (ls.get(l) * ss.get(s)) : 0 }; };
    const pairs = []; rows.forEach(l => cols.forEach(s => { const c = cell(l, s); if (c.n >= 40 && c.lift >= 2) pairs.push({ l, s, n: c.n }); }));
    return (MX = { rows, cols, cell, pairs, total });
  }
  function renderMatrix() {
    const M = matrix(), heat = lift => lift <= 1 ? "transparent" : `rgba(166,56,37,${(.08 + Math.min(1, Math.log(lift) / Math.log(12)) * .62).toFixed(2)})`;
    $("xmatrix").innerHTML = `<table class="xmx"><tr><th></th>${M.cols.map(s => `<th class="colh" data-s="${s}">${esc(short(sname(s), 12))}</th>`).join("")}</tr>` +
      M.rows.map(l => `<tr><th class="rowh" data-l="${l}"><span class="sw" style="background:${lcol(l)}"></span> ${esc(short(lname(l), 16))}</th>` + M.cols.map(s => { const c = M.cell(l, s); return `<td data-l="${l}" data-s="${s}" style="background:${heat(c.lift)}" title="${esc(lname(l))} × ${esc(sname(s))}：${c.n} 篇，是两种分法互不相关时的 ${c.lift.toFixed(1)} 倍">${c.n || ""}</td>`; }).join("") + `</tr>`).join("") + `</table>`;
    $("xmatrix").onclick = e => { const t = e.target.closest("[data-l],[data-s]"); if (!t) return; const l = t.dataset.l, s = t.dataset.s; if (l !== undefined && s !== undefined) selectCell(+l, +s); else if (l !== undefined) selectLroot(+l); else selectSroot(+s); show("side"); };
  }
  /* ---- 右侧说明栏 ---- */
  const barRows = rows => { const max = Math.max(1, ...rows.map(r => r.n)); return rows.map((r, j) => `<div class="xbar" data-j="${j}"><div class="t"><i style="width:${(r.n / max * 100).toFixed(1)}%"></i><span>${r.sw ? `<span class="sw" style="background:${r.sw}"></span> ` : ""}${esc(r.name)}</span></div><div class="cnt">${r.v}</div></div>`).join(""); };
  function renderSide() {
    const el = side(); if (St.kind === null) {
      el.innerHTML = `<h3>怎么用</h3><p class="mut">左图的点是概念，右图的点是笔记。两张图同色：一篇笔记的颜色 = 它的概念主要落在哪个链接大簇；灰色 = 没有链接簇。</p><ul class="xhelp"><li>点左图一个概念：右图亮出所有提到它的笔记，也就是这个概念在内容上的分布。</li><li>点右图一篇笔记：左图亮出它提到的概念。</li><li>直接拖动就是框选。在右图框一片，看这片内容特有的概念；在左图框一片，看这些概念的笔记落在哪。放大后要移动画面，切到工具栏的“拖动 = 平移”，或按住 Shift 拖动。</li><li>选中任何对象后，右栏会给出这批笔记的“语义维度随时间”：乐观—悲观、供需、确定性三个方向每期（按导航栏右侧的时间粒度，季或月）的位置。</li><li>点底部图例里的簇名，同时亮出这个簇的概念和笔记。</li><li>「对应矩阵」看两种分法的全貌；「双层视图」里直接拖动画面旋转、改俯角，双击复位。</li></ul><div class="mut" style="font-size:.74rem">${fmt(NNOTE)} 篇笔记 · ${fmt(N)} 个概念 · ${fmt(SM.members.reduce((a, d) => a + d.length, 0))} 条「笔记提到概念」的关系</div>`; return;
    }
    const ns = St.notes || [], cs = St.concepts || [], bySem = count(ns, i => NN[i][2]), byLink = count(ns, i => LROOT[i]); let h = `<h2 style="margin-top:0">${esc(St.label)}</h2>`;
    if (St.kind === "concept") { const k = St.focusC; let e = 0; bySem.forEach(([, n]) => { const p = n / ns.length; e -= p * Math.log(p); }); e = Math.exp(e);
      h += `<div class="mut">概念 · ${esc(lname(CO(k)))} · 出现在 <b>${fmt(ns.length)}</b> 篇有向量的笔记里 · <a data-concept="${k}">概念详情</a></div>` + (ns.length ? `<div class="mut">内容分布：最大的语义大簇占 <b>${(bySem[0][1] / ns.length * 100).toFixed(0)}%</b>，相当于均匀分布在 <b>${e.toFixed(1)}</b> 个语义大簇里。${e >= 4 ? "这个概念横跨几类不同的内容。" : e <= 1.6 ? "这个概念几乎只出现在一类内容里。" : ""}</div>` : ""); }
    else if (St.kind === "note") { const i = St.focusN, roots = count(cs, k => CO(k)); h += `<div class="mut">笔记 · 语义大簇：<b>${esc(sname(NN[i][2]))}</b> · 链接大簇：<b>${esc(lname(LROOT[i]))}</b>${NN[i][5] ? " · " + NN[i][5] : ""} · <a href="${obs(PATHS[i])}">在 Obsidian 打开</a></div>` +
      (cs.length ? `<div class="mut">提到 <b>${cs.length}</b> 个入图概念，分布在 <b>${roots.length}</b> 个链接大簇。</div><h3>概念落在哪些链接大簇</h3>` + barRows(roots.slice(0, 8).map(([r, n]) => ({ name: lname(r), n, v: n, sw: lcol(r) }))) : `<div class="mut">这篇笔记没有入图的概念，所以在概念图谱里没有位置。语义地图按正文定位，不依赖链接，仍然能把它放到相近内容旁边。</div>`); }
    else h += `<div class="mut"><b>${fmt(ns.length)}</b> 篇笔记 · <b>${fmt(cs.length)}</b> 个概念${St.kind === "brushC" ? `（笔记须提到其中至少 ${St.need} 个）` : ""}${["sroot", "cell", "brushN", "folder"].includes(St.kind) ? "（概念 = 这批笔记里比全库平均多出最多的那些）" : ""}</div>` + (St.kind === "folder" ? `<div class="mut" style="font-size:.74rem">${esc(St.path)}</div>` : "");
    if (St.kind !== "note") { const t = dimensionTrend(ns); if (t) h += `<h3>语义维度随时间</h3>` + t; }
    if (St.kind !== "note" && ns.length) { h += `<h3>这些笔记落在哪些语义大簇</h3><div id="xbsem">` + barRows(bySem.slice(0, 8).map(([s, n]) => ({ name: sname(s), n, v: `${fmt(n)} · ${(n / ns.length * 100).toFixed(0)}%`, sw: noteColor === "s" ? scol(s) : null }))) + `</div>`;
      if (St.kind !== "lroot") h += `<h3>这些笔记属于哪些链接大簇</h3><div id="xblink">` + barRows(byLink.slice(0, 6).map(([r, n]) => ({ name: lname(r), n, v: `${fmt(n)} · ${(n / ns.length * 100).toFixed(0)}%`, sw: lcol(r) }))) + `</div>`; }
    if (["sroot", "cell", "brushN", "lroot", "folder"].includes(St.kind) && ns.length) h += `<h3>这批笔记特有的概念（篇数 · 相对全库的倍数）</h3><div id="xlc">` + lifted(ns, 14).map(x => `<div class="snb" data-k="${x.k}"><span class="sw" style="background:${lcol(CO(x.k))}"></span> ${esc(NM[x.k])} <span class="mut">${x.n} · ${x.lift.toFixed(1)}×</span></div>`).join("") + `</div>`;
    if (St.kind === "note") h += cs.length ? `<h3>提到的概念</h3><div id="xlc">` + cs.slice().sort((a, b) => DF(b) - DF(a)).slice(0, 30).map(k => `<div class="snb" data-k="${k}"><span class="sw" style="background:${lcol(CO(k))}"></span> ${esc(NM[k])} <span class="mut">${fmt(DF(k))} 篇</span></div>`).join("") + `</div>` : "";
    else if (ns.length) { const years = count(ns.filter(i => NN[i][5]), i => NN[i][5]).sort((a, b) => a[0] - b[0]); if (years.length) h += `<h3>材料年份</h3><div class="mut">` + years.map(([y, n]) => `${y}: <b>${fmt(n)}</b>`).join(" · ") + `</div>`;
      const dated = t => /^[\d\-_. ]+$/.test(t); h += `<h3>笔记（前 ${Math.min(25, ns.length)} 篇）</h3><div id="xln">` + ns.slice().sort((a, b) => (dated(TITLES[a]) - dated(TITLES[b])) || (NN[b][5] - NN[a][5])).slice(0, 25).map(i => `<div class="snb" data-i="${i}">${esc(TITLES[i])} <span class="mut">${NN[i][5] || ""}</span></div>`).join("") + `</div>`; }
    el.innerHTML = h; const on = (id, f) => { const x = $(id); if (x) x.onclick = e => { const t = e.target.closest("[data-k],[data-i],[data-j]"); if (t) f(t.dataset); }; };
    on("xlc", d => selectConcept(+d.k)); on("xln", d => selectNote(+d.i)); on("xbsem", d => selectSroot(bySem[+d.j][0])); on("xblink", d => { const r = byLink[+d.j][0]; if (r >= 0) selectLroot(r); });
    el.querySelectorAll("a[data-concept]").forEach(a => a.onclick = () => showConcept(+a.dataset.concept));
  }
  /* ---- 图例、搜索、切换 ---- */
  function syncLegend() {
    const byLink = noteColor === "l" || pane !== "side", rows = byLink ? cenL.slice(0, 24).map(c => `<span class="xchip${St.kind === "lroot" && St.root === c.k ? " on" : ""}" data-l="${c.k}"><span class="sw" style="background:${lcol(c.k)}"></span>${esc(short(lname(c.k), 16))}</span>`) : cenS.slice(0, 24).map(c => `<span class="xchip" data-s="${c.k}"><span class="sw" style="background:${scol(c.k)}"></span>${esc(short(sname(c.k), 16))}</span>`);
    $("xlegend").innerHTML = `<span class="mut">${byLink ? "颜色 = 链接大簇（两张图同色，与“图谱”页一致；灰 = 笔记没有链接簇）" : "颜色 = 语义大簇（只用于右图）"}：</span>` + rows.join("");
  }
  $("xlegend").onclick = e => { const c = e.target.closest(".xchip"); if (!c) return; if (c.dataset.l !== undefined) { const r = +c.dataset.l; if (St.kind === "lroot" && St.root === r) clearSel(); else selectLroot(r); } else selectSroot(+c.dataset.s); };
  const HINT = { side: "点一下选中；拖动框选一片；滚轮缩放；要平移就切到“拖动 = 平移”，或按住 Shift 拖动", matrix: "点格子、行名或列名，回到并排联动看对应的笔记", deck: "在画面上拖动：左右旋转，上下改俯角；双击复位；点一下选中；地形里每个点都能悬停和点选，滚轮放大后名字会越标越多" };
  function show(p) { pane = p; document.querySelectorAll("#xtabs button").forEach(b => b.classList.toggle("on", b.dataset.v === p)); document.querySelectorAll("#pg-cross .xpane").forEach(x => x.classList.toggle("on", x.id === "x-" + p)); $("xlegend").style.display = p === "matrix" ? "none" : ""; $("xstat").textContent = HINT[p]; syncLegend(); requestAnimationFrame(redraw); }
  const setDrag = m => { dragMode = m; document.querySelectorAll("#xdrag button").forEach(b => b.classList.toggle("on", b.dataset.m === m)); [vC.cv, vN.cv].forEach(c => c.style.cursor = m === "brush" ? "crosshair" : "grab"); };
  $("xdrag").onclick = e => { const b = e.target.closest("button"); if (b) setDrag(b.dataset.m); };
  $("xtabs").onclick = e => { const b = e.target.closest("button"); if (b) show(b.dataset.v); };
  $("xcolor").onchange = e => { noteColor = e.target.value; syncLegend(); renderSide(); redraw(); }; $("xclear").onclick = clearSel;
  const q = $("xq"), hits = $("xhits"); let found = [];
  q.oninput = () => { const s = q.value.trim().toLowerCase(); if (s.length < 2) { hits.style.display = "none"; return; } found = [];
    for (let k = 0; k < N; k++) if (NM[k].toLowerCase().includes(s)) found.push(["c", k, DF(k)]); found.sort((a, b) => b[2] - a[2]); found = found.slice(0, 12);
    const ds = []; dirs().forEach((v, k) => { if (v.length >= 5 && k.split("/").pop().toLowerCase().includes(s)) ds.push(["d", k, v.length]); }); ds.sort((a, b) => b[2] - a[2]); found = found.concat(ds.slice(0, 6));
    for (let i = 0, n = 0; i < NNOTE && n < 12; i++) if (TITLES[i].toLowerCase().includes(s)) { found.push(["n", i]); n++; }
    hits.innerHTML = found.map((f, j) => `<div data-j="${j}">${f[0] === "d" ? `<small>目录</small> ${esc(f[1].split("/").slice(-2).join("/"))} <small>${fmt(f[2])} 篇</small>` : f[0] === "c" ? `<small>概念</small> ${esc(NM[f[1]])} <small>${fmt(f[2])} 篇</small>` : `<small>笔记</small> ${esc(TITLES[f[1]])}`}</div>`).join(""); hits.style.display = found.length ? "block" : "none"; };
  let DIRS = null;                                     // 目录 → 笔记下标；第一次搜索时才建
  function dirs() { if (DIRS) return DIRS; DIRS = new Map(); PATHS.forEach((p, i) => { const seg = p.split("/"); for (let d = 1; d < seg.length; d++) { const key = seg.slice(0, d).join("/"); (DIRS.get(key) || DIRS.set(key, []).get(key)).push(i); } }); return DIRS; }
  function selectFolder(path) { prepare(); const ns = dirs().get(path) || []; setSel("folder", "目录 " + path.split("/").pop(), lifted(ns).map(x => x.k), ns, -1, -1, { path }); }
  const choose = f => { hits.style.display = "none"; if (!f) return; if (f[0] === "d") selectFolder(f[1]); else (f[0] === "c" ? selectConcept : selectNote)(f[1]); if (pane === "matrix") show("side"); };
  hits.onclick = e => { const d = e.target.closest("[data-j]"); if (d) choose(found[+d.dataset.j]); }; q.onkeydown = e => { if (e.key === "Enter") choose(found[0]); if (e.key === "Escape") hits.style.display = "none"; };
  window.addEventListener("resize", () => { if (cur === "cross") redraw(); });
  if (window.ResizeObserver) { const ro = new ResizeObserver(() => { if (cur === "cross") redraw(); }); document.querySelectorAll("#pg-cross .xvp").forEach(el => ro.observe(el)); }      // 版面稳定后画布尺寸会变，跟着重画
  onShow.cross = () => { if (!inited) { prepare(); renderMatrix(); renderSide(); inited = true; $("xstat").textContent = HINT[pane]; } syncLegend(); redraw(); };
  /* 供图谱页、语义地图页跳过来：crossOpen("concept", 概念下标) / crossOpen("note", 笔记下标) */
  document.addEventListener("click", e => { const b = e.target.closest("[data-cross],[data-cross-note]"); if (!b) return; if (b.dataset.cross !== undefined) window.crossOpen("concept", +b.dataset.cross); else window.crossOpen("note", +b.dataset.crossNote); });
  setDeckMode(deckMode);
  GRAIN.on(() => { if (inited && St.kind !== null) renderSide(); });   // 右栏的语义维度走势随时间粒度重画
  window.crossOpen = (kind, index) => { go("cross"); requestAnimationFrame(() => { if (!inited) onShow.cross(); (kind === "concept" ? selectConcept : selectNote)(index); if (pane === "matrix") show("side"); }); };
})();

/* ---------- 图谱页“平面 / 地形”、语义地图页“平面 / 地形 / 时间地层”：选择记在本浏览器，平面视图照旧 ---------- */
(() => {
  const $ = id => document.getElementById(id);
  const hook = (pid, cfg) => { const T = TERRAIN.mountSwitch(cfg), flat = onShow[pid]; onShow[pid] = () => { if (T.isFlat()) { if (flat) flat(); } else T.onShow(); }; };
  hook("graph", { page: "pg-graph", key: "metalayer.gview", sw: $("gview"), scenes: { terrain: TERRAIN.scenes.mountains }, optsEl: $("gt-opts"), sideEl: $("gt-side"), cv: $("gt-cv") });
  if (TERRAIN.SEM_OK) hook("semantic", { page: "pg-semantic", key: "metalayer.sview", sw: $("sview"), scenes: { terrain: TERRAIN.scenes.landscape, strata: TERRAIN.scenes.strata }, optsEl: $("st-opts"), sideEl: $("st-side"), cv: $("st-cv") });
  else $("sview").style.display = "none";
})();

/* ---------- 公司：名册清单，以及一家公司的新材料、主页链接、常备材料、语义维度与关注度、概念与主题、语义近邻。与 MCP 的 company 工具用同一份数据、同一套算式 ---------- */
/* company-math:start 与 scripts/company_layer.py 里同名的函数逐式相同（rnd、aggregate、axis_z、passage_z、scope_units、axis_sparse、period_notes、axis_series、tone_shift、attention、cross_section、correlate、level、by_chance 等），两边读数逐位相等 */
const CoMath = (() => {
  const period = (ym, grain) => grain === "quarter" ? `${Math.floor(ym / 100)}Q${Math.floor((ym % 100 - 1) / 3) + 1}` : `${Math.floor(ym / 100)}-${String(ym % 100).padStart(2, "0")}`;
  const rnd = (v, d) => { const k = 10 ** d; return Math.floor(v * k + 0.5) / k; };
  const total = xs => { let t = 0; for (const x of xs) t += x; return t; };
  const decode = deltas => { const out = new Array(deltas.length); let v = 0; for (let j = 0; j < deltas.length; j++) { v = j ? v + deltas[j] : deltas[0]; out[j] = v; } return out; };
  function scopeIndices(sets, scope) { let out = []; for (let t = 0; t <= ["folder", "core", "all"].indexOf(scope); t++) out = out.concat(decode(sets[t])); return out.sort((a, b) => a - b); }
  /* 一条语义维度轴上每篇笔记的读数：笔记正文向量在这条轴方向上的投影（服务端算好的分数），扣来源基准，再除以全库标准差 */
  function axisZ(meta, raw, nodes, srcNames) {
    const base = meta.baseline || {}, mean = meta.mean != null ? meta.mean : 0, sd = meta.std || 1, out = new Array(raw.length);
    for (let i = 0; i < raw.length; i++) {
      const v = raw[i];
      if (v == null) { out[i] = null; continue; }
      const k = nodes[i][4], b = k >= 0 && k < srcNames.length ? base[srcNames[k]] : undefined;
      out[i] = (v / 10000 - (b == null ? mean : b)) / sd;
    }
    return out;
  }
  const passageOffsets = passage => { const out = []; let at = 0; for (const row of passage.rows) { out.push(at); at += row.w.length; } return out; };
  /* 提及窗口（别处提到公司的句子）的读数：分数扣来源基准（取自全部提及窗口），再除以全部提及窗口的标准差 */
  function passageZ(meta, raw, indices, nodes, srcNames, scale) {
    const base = meta.baseline || {}, mean = meta.mean != null ? meta.mean : 0, sd = meta.std || 1, out = new Array(indices.length);
    for (let j = 0; j < indices.length; j++) {
      const v = raw[j];
      if (v == null) { out[j] = null; continue; }
      const k = nodes[indices[j]][4], b = k >= 0 && k < srcNames.length ? base[srcNames[k]] : undefined;
      out[j] = (v / scale - (b == null ? mean : b)) / sd;
    }
    return out;
  }
  /* 一家公司在某个范围里参与读数的单位：[语义层下标, 读数, 1 = 提及窗口 / 0 = 整篇]；先整篇后窗口，各自按下标升序 */
  function scopeUnits(sets, passageRow, scope, zNote, zWindow) {
    if (scope === "folder" || scope === "core") return scopeIndices(sets, scope).map(i => [i, zNote[i], 0]);
    const windows = passageRow && zWindow ? decode(passageRow.i).map((i, j) => [i, zWindow[j], 1]) : [];
    if (scope === "mention") return windows;
    return scopeIndices(sets, "core").map(i => [i, zNote[i], 0]).concat(windows);
  }
  function axisSparse(units, ym, months) {
    const index = new Map(months.map((m, i) => [m, i])), acc = new Map();
    for (const [i, v] of units) { const m = ym[i]; if (v == null || !index.has(m)) continue; let c = acc.get(m); if (!c) acc.set(m, c = [0, 0, 0]); c[0] += 1; c[1] += v; c[2] += v * v; }
    const ms = [...acc.keys()].sort((a, b) => a - b);
    return { m: ms.map(m => index.get(m)), n: ms.map(m => acc.get(m)[0]), s: ms.map(m => acc.get(m)[1]), q: ms.map(m => acc.get(m)[2]) };
  }
  function periodNotes(units, ym, months, grain, p) {
    const inside = new Set(months), rows = [];
    for (const u of units) if (u[1] != null && inside.has(ym[u[0]]) && period(ym[u[0]], grain) === p) rows.push(u);
    return rows.sort((a, b) => b[1] - a[1] || a[0] - b[0] || a[2] - b[2]);
  }
  function quantile(ordered, q) {
    const n = ordered.length;
    if (n === 1) return ordered[0];
    const pos = q * (n - 1), lo = Math.floor(pos), hi = Math.min(n - 1, lo + 1);
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo);
  }
  /* 同一期里各家公司的读数放在一起：Map(期 → {n, median, p25, p75, ranked: [[公司行号, 读数]] 从高到低}) */
  function crossSection(series) {
    const by = new Map();
    series.forEach((rows, k) => rows.forEach(r => { if (r.value !== null) { let a = by.get(r.period); if (!a) by.set(r.period, a = []); a.push([k, r.value]); } }));
    const out = new Map();
    for (const [p, items] of by) {
      items.sort((a, b) => b[1] - a[1] || a[0] - b[0]);
      const cell = { n: items.length, median: null, p25: null, p75: null, ranked: items };
      if (items.length >= 5) { const o = items.map(x => x[1]).sort((a, b) => a - b); cell.median = rnd(quantile(o, .5), 3); cell.p25 = rnd(quantile(o, .25), 3); cell.p75 = rnd(quantile(o, .75), 3); }
      out.set(p, cell);
    }
    return out;
  }
  const rankIn = (cell, k) => { const j = cell.ranked.findIndex(x => x[0] === k); return j < 0 ? null : j + 1; };
  function pearson(xs, ys) {
    const n = xs.length;
    if (n < 3) return null;
    const mx = total(xs) / n, my = total(ys) / n;
    const sxx = total(xs.map(x => (x - mx) * (x - mx))), syy = total(ys.map(y => (y - my) * (y - my))), sxy = total(xs.map((x, i) => (x - mx) * (ys[i] - my)));
    if (sxx <= 1e-12 || syy <= 1e-12) return null;
    return rnd(sxy / Math.sqrt(sxx * syy), 2);
  }
  function correlate(mine, other, minPeriods = 8) {
    const theirs = new Map(); other.forEach(r => { if (r.value !== null) theirs.set(r.period, r.value); });
    const xs = [], ys = [];
    mine.forEach(r => { if (r.value !== null && theirs.has(r.period)) { xs.push(r.value); ys.push(theirs.get(r.period)); } });
    if (xs.length < minPeriods) return [null, xs.length];
    return [pearson(xs, ys), xs.length];
  }
  /* 一家公司各期读数的长期水平，对照同期全部公司的中位数。cells：[[读数, 当期中位数]] */
  function level(cells) {
    const n = cells.length;
    if (n < 3) return null;
    const own = total(cells.map(c => c[0])) / n, ref = total(cells.map(c => c[1])) / n;
    return { periods: n, own: rnd(own, 3), median: rnd(ref, 3), gap: rnd(own - ref, 3), above: cells.filter(c => c[0] > c[1]).length };
  }
  /* 两条其实无关的序列，在 n 个共同的期上碰巧相关到 |r| 以上的概率（单侧）：Fisher 变换的正态近似，尾部用 Abramowitz–Stegun 7.1.26 */
  function chance(r, n) {
    if (r == null || n < 4) return null;
    const a = Math.min(Math.abs(r), 0.999999), x = 0.5 * Math.log((1 + a) / (1 - a)) * Math.sqrt(n - 3) / Math.sqrt(2), t = 1 / (1 + 0.3275911 * x);
    const poly = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))));
    return 0.5 * poly * Math.exp(-x * x);
  }
  const byChance = (r, counts) => rnd(total(counts.map(n => chance(r, n) || 0)), 1);
  const standing = (position, expected) => { const share = expected / position; return share <= .2 ? "solid" : share <= .5 ? "doubt" : "chance"; };
  const sharedPeriods = (own, floor = 12) => Math.max(floor, Math.floor((own + 1) / 2));
  /* 若干条读数序列在每一期的中位数；每期读数减去当期的参照值（大家共同的起伏先扣掉） */
  function medians(series, minimum = 5) {
    const by = new Map();
    for (const rows of series) for (const r of rows) if (r.value !== null) { let a = by.get(r.period); if (!a) by.set(r.period, a = []); a.push(r.value); }
    const out = new Map();
    for (const [p, v] of by) if (v.length >= minimum) out.set(p, rnd(quantile(v.slice().sort((a, b) => a - b), .5), 3));
    return out;
  }
  const relative = (rows, reference) => rows.map(r => { const ref = reference.get(r.period); return { ...r, value: r.value === null || ref == null ? null : r.value - ref }; });
  function conceptMembers(members, size) {
    const out = Array.from({ length: size }, () => []);
    members.forEach((deltas, i) => { let v = 0; deltas.forEach((d, j) => { v = j ? v + d : d; if (v < size) out[v].push(i); }); });
    return out;
  }
  function aggregate(sparse, months, grain, keys) {
    const acc = new Map();
    (sparse.m || []).forEach((mi, j) => { const p = period(months[mi], grain); let c = acc.get(p); if (!c) { c = {}; keys.forEach(k => c[k] = 0); acc.set(p, c); } keys.forEach(k => c[k] += sparse[k][j]); });
    return acc;
  }
  function axisSeries(sparse, months, grain, minN = 5, minHistory = 3) {
    const rows = [], hist = [];
    for (const [p, c] of aggregate(sparse, months, grain, ["n", "s", "q"])) {
      const n = c.n, row = { period: p, n, value: null, lo: null, hi: null, z_history: null };
      if (n >= minN) {
        const m = c.s / n, v = n > 1 ? Math.max(0, (c.q - n * m * m) / (n - 1)) : 0, se = Math.sqrt(v / n);
        row.value = rnd(m, 3); row.lo = rnd(m - 1.96 * se, 3); row.hi = rnd(m + 1.96 * se, 3);
        if (hist.length >= minHistory) {
          const mu = total(hist) / hist.length, sd = Math.sqrt(total(hist.map(x => (x - mu) * (x - mu))) / hist.length), spread = sd > se ? sd : se;
          row.z_history = spread > 1e-9 ? rnd((m - mu) / spread, 2) : null;          // 分母取历史标准差与当期标准误中较大的一个
        }
        hist.push(m);
      }
      rows.push(row);
    }
    return rows;
  }
  function toneShift(rows, lookback = 4, minHistory = 2) {
    const valid = rows.filter(r => r.value !== null);
    if (!valid.length) return null;
    const last = valid[valid.length - 1], before = valid.slice(0, -1).slice(-lookback);
    const out = { period: last.period, value: last.value, n: last.n, base: null, shift: null };
    if (before.length >= minHistory) { const base = total(before.map(r => r.value)) / before.length; out.base = rnd(base, 3); out.shift = rnd(last.value - base, 3); }
    return out;
  }
  function periods(months, grain) { const out = []; months.forEach(ym => { const p = period(ym, grain); if (out[out.length - 1] !== p) out.push(p); }); return out; }
  function attention(countSparse, months, scope, grain) {
    const by = aggregate(countSparse, months, grain, [scope]), ps = periods(months, grain);
    if (ps.length < 6) return null;
    const get = p => (by.get(p) || {})[scope] || 0;
    const rec = total(ps.slice(-2).map(get)), prv = total(ps.slice(-6, -2).map(get));
    return { recent: rec, previous: prv, ratio: rnd((rec / 2 + .5) / (prv / 4 + .5), 2) };
  }
  /* 语义相近却没有提到这家公司的笔记：有几篇以它为主题的笔记把这篇列在自己最相近的笔记里 */
  function nearby(core, known, knn, ym, minVotes = 2) {
    const inside = new Set(known), votes = new Map(), first = new Map();
    for (const i of core) for (const j of (knn[i] || [])) if (!inside.has(j)) { votes.set(j, (votes.get(j) || 0) + 1); if (!first.has(j)) first.set(j, i); }
    return [...votes].filter(x => x[1] >= minVotes).sort((a, b) => b[1] - a[1] || (ym[b[0]] || 0) - (ym[a[0]] || 0) || a[0] - b[0]).map(([j, v]) => [j, v, first.get(j)]);
  }
  return { period, rnd, total, decode, scopeIndices, axisZ, passageOffsets, passageZ, scopeUnits, axisSparse, periodNotes, aggregate, axisSeries, toneShift, periods, attention, nearby,
           quantile, crossSection, rankIn, pearson, correlate, conceptMembers, level, chance, byChance, standing, sharedPeriods, medians, relative };
})();
/* company-math:end */
(() => {
  const C = D.companies, $ = id => document.getElementById(id);
  if (!C || C.version !== "companies-1.2" || !Array.isArray(C.rows) || !C.rows.length) {
    onShow.company = () => { $("co-listview").innerHTML = '<div class="box"><div class="empty">本代结构没有公司数据：等下一次结构构建。</div></div>'; };
    return;
  }
  const ROWS = C.rows, SER = C.series, MONTHS = C.months, SM = D.semantic || {}, PATHS = SM.paths || [], TITLES = SM.titles || [], NODES = SM.nodes || [], KNN = SM.knn || [];
  const AX = SM.axes && SM.axes.status === "ok" ? SM.axes : null, YM = AX && AX.ym ? AX.ym : [], BUILTIN = AX ? (C.axes || []).filter(a => AX.scores[a.id]) : [];
  const TIERS = ["focus", "watch", "other", "none"], TIER = { focus: "重点覆盖", watch: "观察池", other: "其他目录", none: "无文件夹" };
  const P = C.passage && Array.isArray(C.passage.rows) && C.passage.stats && C.passage.stats.scored > 0 ? C.passage : null, COUNTS = ["folder", "core", "all"];
  const SCOPES = P ? ["folder", "core", "mention", "all"] : ["folder", "core"], SCOPE = { folder: "目录内", core: "以它为主题", mention: "别处提到它的句子", all: "两者合并" }, PLACE = ["目录内", "别处以它为主题", "顺带提到"];
  const SCOPE_HOW = { folder: "公司目录内的笔记，用整篇的向量", core: "以它为主题的笔记（目录内，加上别处标题写着它的），用整篇的向量", mention: "别处顺带提到它的笔记，只取提到它的那几句，单独取向量", all: "以它为主题的笔记用整篇的向量；别处顺带提到的，只取提到它的那几句" };
  const KIND = { call: "电话会", review: "财报解读", annual: "年报", investor_day: "投资者日", expert: "专家访谈", own: "自产研究" };
  const SRC = { sellside: "卖方", primary: "一手", expert: "专家", indep: "独立媒体", internal: "内部", update: "日更", diary: "日记", arxiv: "论文", unknown: "未识别" };
  const BASIS = { folder: "目录", registry: "登记", model: "自动判断", manual: "手工名单", alias: "代码" };
  const TYPE = { company: "公司", product: "产品与技术", person: "人物", institution: "机构", place: "地区", source: "来源", "": "主题" };
  const RED = "#a63825", BLUE = "#315d86", GREY = "#c7c0b0", INK = "#20211f", MUTE = "#7b756a", AXES_KEY = "metalayer.axes";
  const vault = () => ($("svault") || {}).value || localStorage.getItem("metalayer.vault") || "";
  const obs = (p, heading) => `obsidian://open?vault=${encodeURIComponent(vault())}&file=${encodeURIComponent(p.replace(/\.md$/, "") + (heading ? "#" + heading : ""))}`;
  const base = p => (p || "").split("/").pop().replace(/\.md$/, "");
  const pathOf = ref => typeof ref === "number" ? PATHS[ref] : ref;
  const titleOf = ref => typeof ref === "number" ? (TITLES[ref] || base(PATHS[ref])) : base(ref);
  const day = d => { if (!d) return "—"; const s = String(d); return s.length === 8 && s.slice(6) !== "00" ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6)}` : `${s.slice(0, 4)}-${s.slice(4, 6)}`; };
  const sig = (v, d = 2) => { if (v == null) return "—"; const r = CoMath.rnd(v, d); return (r >= 0 ? "+" : "") + r.toFixed(d); };
  const tint = v => v == null ? "" : ` style="color:${v >= 0 ? RED : BLUE}"`;
  const noteLink = (ref, text, heading) => { const p = pathOf(ref); return p ? `<a href="${obs(p, heading)}" title="${esc(p)}">${esc(text)}</a>` : esc(text); };
  const st = { q: "", tier: "", sector: "", group: "", basis: "", all: false, sort: "att", dir: -1 };
  let openK = null, scope = "core", axisId = "tone", selPeriod = null, formOpen = false, typeFilter = "*", conceptCap = 10, hiddenConcepts = new Set(), inited = false;
  let showRef = true, compared = [], rk = { axis: "tone", scope: "core", period: null };

  /* 语义维度：内置的几条加上现算出来的自定义维度。读数一律用双精度从逐篇分数算，与 MCP 逐位相等 */
  const zCache = new Map();
  const axisList = () => { const out = BUILTIN.map(a => ({ ...a, custom: false })); if (window.semanticAxes) for (const [id, a] of window.semanticAxes) if (id.startsWith("custom:") && a.raw) out.push({ id, name: a.meta.name, pos_label: a.meta.pos_label, neg_label: a.meta.neg_label, custom: true }); return out; };
  function axisZ(id) {
    const src = id.startsWith("custom:") ? (window.semanticAxes && window.semanticAxes.get(id)) : (AX && AX.scores[id] ? { meta: AX.axes.find(a => a.id === id), raw: AX.scores[id] } : null);
    if (!src || !src.raw || !src.meta) return null;
    const hit = zCache.get(id);
    if (hit && hit.raw === src.raw) return hit.z;
    const z = CoMath.axisZ(src.meta, src.raw, NODES, SM.src_names || []);
    zCache.set(id, { raw: src.raw, z });
    return z;
  }
  const memberCache = new Map();
  const members = (k, s) => { const key = k + ":" + s; let v = memberCache.get(key); if (!v) memberCache.set(key, v = CoMath.scopeIndices(C.notes[k], s)); return v; };
  const tierOf = (k, i) => { let m = memberCache.get(k + ":tiers"); if (!m) { m = new Map(); C.notes[k].forEach((d, t) => CoMath.decode(d).forEach(j => m.set(j, t))); memberCache.set(k + ":tiers", m); } return m.get(i); };
  /* 提及窗口在一条维度上的读数：内置维度的分数在公司数据里；自定义维度的分数由服务随全库分数一起给 */
  const OFFSETS = P ? CoMath.passageOffsets(P) : [], winCache = new Map();
  const passageOf = id => { if (!P) return null; if (!id.startsWith("custom:")) return P.axes[id] ? { meta: P.axes[id], scale: P.scale, raw: k => P.rows[k][id] } : null; const a = window.semanticAxes && window.semanticAxes.get(id), x = a && a.passage; return x && x.scores ? { meta: x, scale: x.scale || P.scale, raw: k => x.scores.slice(OFFSETS[k], OFFSETS[k] + P.rows[k].w.length), src: x } : null; };
  function windowZ(k, id) {
    const src = passageOf(id); if (!src) return null;
    const key = k + ":" + id, hit = winCache.get(key);
    if (hit && hit.src === (src.src || P)) return hit.z;
    const z = CoMath.passageZ(src.meta, src.raw(k), CoMath.decode(P.rows[k].i), NODES, SM.src_names || [], src.scale);
    winCache.set(key, { src: src.src || P, z });
    return z;
  }
  const scopeOk = (s, id) => s === "folder" || s === "core" || !!passageOf(id);
  const unitsOf = (k, s, id) => { const z = axisZ(id); if (!z) return []; const w = s === "mention" || s === "all" ? windowZ(k, id) : null; return CoMath.scopeUnits(C.notes[k], w ? P.rows[k] : null, s, z, w); };
  const seriesCache = new Map(), crossCache = new Map();
  const stamp = id => id.startsWith("custom:") ? ((window.semanticAxes && window.semanticAxes.get(id) || {}).raw || id) : id;
  function seriesOf(k, s, id, g) {
    const key = [k, s, id, g].join("|"), hit = seriesCache.get(key);
    if (hit && hit.stamp === stamp(id)) return hit.rows;
    const rows = axisZ(id) ? CoMath.axisSeries(CoMath.axisSparse(unitsOf(k, s, id), YM, MONTHS), MONTHS, g) : [];
    seriesCache.set(key, { stamp: stamp(id), rows });
    return rows;
  }
  function crossOf(s, id, g) {
    const key = [s, id, g].join("|"), hit = crossCache.get(key);
    if (hit && hit.stamp === stamp(id)) return hit.map;
    const map = CoMath.crossSection(ROWS.map((_, k) => seriesOf(k, s, id, g)));
    crossCache.set(key, { stamp: stamp(id), map });
    return map;
  }
  const countOf = (c, s) => !c ? 0 : s === "mention" ? (c.all || 0) - (c.core || 0) : (c[s === "all" ? "all" : s] || 0);
  const totalOf = (r, s) => s === "mention" ? r.n[2] - r.n[1] : r.n[COUNTS.indexOf(s === "all" ? "all" : s)];
  const undatedOf = (k, s) => { const u = SER[k].undated; return s === "mention" ? u[2] - u[1] : u[COUNTS.indexOf(s === "all" ? "all" : s)]; };

  /* 每家公司的关注度与语气变化：随时间粒度重算，算一次记住 */
  const cache = new Map();
  function summary(k) {
    const g = GRAIN.get(), key = g + ":" + k; let s = cache.get(key);
    if (!s) {
      s = { att: CoMath.attention(SER[k].count, MONTHS, "all", g), tone: BUILTIN.some(a => a.id === "tone") ? CoMath.toneShift(seriesOf(k, "core", "tone", g)) : null };
      if (s.tone) { const cell = crossOf("core", "tone", g).get(s.tone.period); s.tone.rank = cell ? CoMath.rankIn(cell, k) : null; s.tone.of = cell ? cell.n : 0; }
      cache.set(key, s);
    }
    return s;
  }

  /* ---------- 清单 ---------- */
  const COLS = [["name", "公司"], ["tier", "层级"], ["sector", "行业"], ["folder", "目录内"], ["core", "以它为主题"], ["all", "全部提及"], ["last", "最近材料"], ["recent", "近 30 天"], ["att", "关注度"], ["tone", "语气"], ["rank", "语气排名"], ["shift", "语气变化"]];
  function val(k, col) {
    const r = ROWS[k], s = summary(k);
    switch (col) {
      case "name": return r.name.toLowerCase();
      case "tier": return TIERS.indexOf(r.tier);
      case "sector": return r.sector ? r.sector.toLowerCase() : null;
      case "folder": return r.n[0];
      case "core": return r.n[1];
      case "all": return r.n[2];
      case "last": { const d = r.last || 0; return d ? (d > 999999 ? d : d * 100) : null; }
      case "recent": return C.recent[k].n;
      case "att": return s.att && s.att.recent >= 6 ? s.att.ratio : null;
      case "tone": return s.tone ? s.tone.value : null;
      case "rank": return s.tone && s.tone.rank ? -s.tone.rank : null;
      default: return s.tone && s.tone.shift != null ? Math.abs(s.tone.shift) : null;
    }
  }
  function visible() {
    const q = st.q.trim().toLowerCase(), out = [];
    ROWS.forEach((r, k) => {
      if (!st.all && !r.default && !q) return;
      if (st.tier && r.tier !== st.tier) return;
      if (st.sector && r.sector !== st.sector) return;
      if (st.group && r.group !== st.group) return;
      if (st.basis && r.typed_by !== st.basis) return;
      if (q && ![r.name, r.ticker || "", ...(r.aliases || [])].some(a => a.toLowerCase().includes(q))) return;
      out.push(k);
    });
    out.sort((a, b) => { const x = val(a, st.sort), y = val(b, st.sort); if (x === null || y === null) return x === y ? ROWS[a].name.localeCompare(ROWS[b].name) : x === null ? 1 : -1; if (x === y) return ROWS[a].name.localeCompare(ROWS[b].name); return (x < y ? -1 : 1) * st.dir; });
    return out;
  }
  function renderList() {
    const rows = visible(), u = GRAIN.unit();
    $("co-table").innerHTML = `<table><thead><tr>${COLS.map(([k, t]) => `<th data-s="${k}">${t}${st.sort === k ? (st.dir < 0 ? " ▼" : " ▲") : ""}</th>`).join("")}</tr></thead><tbody>` +
      rows.map(k => { const r = ROWS[k], s = summary(k), t = s.tone;
        return `<tr class="click" data-k="${k}"><td><b>${esc(r.name)}</b>${r.ticker ? ` <span class="mut" style="font:.72rem var(--mono)">${esc(r.ticker)}</span>` : ""}${r.unlisted ? ' <span class="chip soft">未上市</span>' : ""}</td><td style="white-space:nowrap">${TIER[r.tier] || r.tier}</td><td class="mut" style="font-size:.8rem">${esc(r.sector || r.group || "")}</td><td>${fmt(r.n[0])}</td><td>${fmt(r.n[1])}</td><td>${fmt(r.n[2])}</td><td style="white-space:nowrap">${day(r.last)}</td><td>${C.recent[k].n || ""}</td><td>${s.att ? s.att.ratio + "×" : "—"}</td><td${tint(t && t.value)}>${t ? sig(t.value) : '<span class="mut">材料少</span>'}</td><td class="mut">${t && t.rank ? t.rank + " / " + t.of : "—"}</td><td${tint(t && t.shift)}>${t && t.shift != null ? sig(t.shift) : "—"}</td></tr>`; }).join("") +
      `</tbody></table>` + (rows.length ? "" : '<div class="empty">没有符合条件的公司。</div>');
    renderRank();
    $("co-stat").textContent = `${rows.length} 家 · 默认清单 ${C.stats.default} 家 · 名册 ${ROWS.length} 家`;
    $("co-note").textContent = `默认清单：公司目录内超过 ${C.params.folder_notes} 篇，或全库被 ${C.params.mentions} 篇以上提到。关注度 = 最近${GRAIN.span("两")}的${u}均篇数 ÷ 之前${GRAIN.span("四")}的${u}均篇数（按全部提及，最近${GRAIN.span("两")}不足 6 篇不排序）。语气由笔记向量算出：最近${GRAIN.span("一")}以它为主题的笔记，正文向量在乐观↔悲观方向上的平均位置，单位是全库标准差；语气排名 = 它在最近${GRAIN.span("一")}有读数的公司里排第几（1 = 最乐观）；语气变化 = 它减去此前最多${GRAIN.span("四")}的平均。`;
  }
  /* 横向排行：同一期里各家公司在一条维度上的读数，最高与最低的各十家 */
  function renderRank() {
    const box = $("co-rank"); if (!box) return;
    const list = axisList(), g = GRAIN.get(), u = GRAIN.unit();
    if (!list.length) { box.innerHTML = '<div class="empty">本代结构没有语义维度，排不了行。</div>'; return; }
    if (!list.some(a => a.id === rk.axis)) rk.axis = list[0].id;
    if (!scopeOk(rk.scope, rk.axis)) rk.scope = "core";
    const axis = list.find(a => a.id === rk.axis), ref = crossOf(rk.scope, rk.axis, g), ps = CoMath.periods(MONTHS, g).filter(p => ref.has(p) && ref.get(p).n >= 5);
    if (!ps.includes(rk.period)) rk.period = [...ps].reverse().find(p => ref.get(p).n >= 20) || ps[ps.length - 1] || null;
    const cell = rk.period ? ref.get(rk.period) : null, before = rk.period ? ps[ps.indexOf(rk.period) - 1] : null;
    const line = ([k, v, j]) => { const rows = new Map(seriesOf(k, rk.scope, rk.axis, g).map(r => [r.period, r])), now = rows.get(rk.period), prev = before && rows.get(before) ? rows.get(before).value : null;
      return `<tr class="click" data-k="${k}"><td>${j + 1}</td><td><b>${esc(ROWS[k].name)}</b> <span class="mut" style="font-size:.72rem">${TIER[ROWS[k].tier] || ""}</span></td><td${tint(v)}>${sig(v)}</td><td>${now.n}</td><td class="mut">${now.z_history == null ? "—" : sig(now.z_history, 1)}</td><td${tint(prev == null ? null : v - prev)}>${prev == null ? "—" : sig(CoMath.rnd(v - prev, 3))}</td></tr>`; };
    const tbl = (title, rows) => `<div><h3>${title}</h3><table><thead><tr><th>名次</th><th>公司</th><th>读数</th><th>当${u}篇数</th><th>相对自身历史 z</th><th>较上一${u}</th></tr></thead><tbody>${rows.map(x => line(x)).join("")}</tbody></table></div>`;
    const pass = j => (!st.tier || ROWS[j].tier === st.tier) && (!st.sector || ROWS[j].sector === st.sector) && (!st.group || ROWS[j].group === st.group), narrowed = !!(st.tier || st.sector || st.group);
    const ranked = cell ? cell.ranked.map((x, j) => [x[0], x[1], j]).filter(x => pass(x[0])) : [], top = ranked.slice(0, 10), low = ranked.slice(10).reverse().slice(0, 10);
    box.innerHTML = `<div class="co-ctl"><span class="mut" style="font-size:.8rem">维度</span><span class="tsw" id="co-rk-axes">${list.map(a => `<button class="ui${a.id === rk.axis ? " on" : ""}" data-a="${esc(a.id)}">${esc(a.pos_label)}↔${esc(a.neg_label)}${a.custom ? "（自定义）" : ""}</button>`).join("")}</span>
        <span class="tsw" id="co-rk-scope">${SCOPES.filter(s => scopeOk(s, rk.axis)).map(s => `<button class="ui${s === rk.scope ? " on" : ""}" data-s="${s}">${SCOPE[s]}</button>`).join("")}</span>
        <label for="co-rk-period">哪一${u} <select id="co-rk-period">${ps.slice().reverse().map(p => `<option${p === rk.period ? " selected" : ""}>${p}</option>`).join("")}</select></label>
        <span class="mut" id="co-rk-stat">${cell ? `当${u}有读数的公司 ${cell.n} 家${narrowed ? `，按上方的筛选留下 ${ranked.length} 家` : ""}${cell.median == null ? "" : `，中位数 ${sig(cell.median)}，中间一半在 ${sig(cell.p25)} ~ ${sig(cell.p75)}`}` : ""}</span></div>
      ${cell && ranked.length ? `<div class="grid g2">${tbl("最偏" + esc(axis.pos_label), top)}${low.length ? tbl("最偏" + esc(axis.neg_label), low) : `<div><h3>最偏${esc(axis.neg_label)}</h3><div class="empty">有读数的公司不超过 10 家，都列在左边。</div></div>`}</div>` : '<div class="empty">没有哪一期有 5 家以上公司有读数，或筛选后没有公司。</div>'}
      <div class="hint">读数由向量算出：${SCOPE_HOW[rk.scope]}。各家的读数都已扣来源基准，单位是标准差，当${u}不少于 5 条才有读数；名次是在全部有读数的公司里的名次。读数量的是措辞，行业不同的公司措辞习惯也不同，排行只作线索。点一行打开这家公司，并看这一${u}的读数由哪些材料算出。</div>`;
    box.querySelectorAll("#co-rk-axes button").forEach(b => b.onclick = () => { rk.axis = b.dataset.a; renderRank(); });
    box.querySelectorAll("#co-rk-scope button").forEach(b => b.onclick = () => { rk.scope = b.dataset.s; renderRank(); });
    $("co-rk-period").onchange = e => { rk.period = e.target.value; renderRank(); };
    box.querySelectorAll("tr[data-k]").forEach(tr => tr.onclick = () => { scope = rk.scope; axisId = rk.axis; openCompany(+tr.dataset.k, { keep: true, period: rk.period }); });
  }
  function fillFilters() {
    const uniq = key => [...new Set(ROWS.map(r => r[key]).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    $("co-tier").innerHTML = '<option value="">全部</option>' + TIERS.filter(t => ROWS.some(r => r.tier === t)).map(t => `<option value="${t}">${TIER[t]}</option>`).join("");
    $("co-sector").innerHTML = '<option value="">全部</option>' + uniq("sector").map(s => `<option>${esc(s)}</option>`).join("");
    const groups = uniq("group"); $("co-group").innerHTML = '<option value="">全部</option>' + groups.map(s => `<option>${esc(s)}</option>`).join(""); $("co-group").parentElement.style.display = groups.length ? "" : "none";
    $("co-basis").innerHTML = '<option value="">全部</option>' + Object.keys(BASIS).filter(b => ROWS.some(r => r.typed_by === b)).map(b => `<option value="${b}">${BASIS[b]}</option>`).join("");
  }

  /* ---------- 详情 ---------- */
  function headBox(k) {
    const r = ROWS[k], home = r.home != null ? pathOf(r.home) : null, names = [...(r.aliases || []).slice(0, 4)];
    if (r.ticker && !names.includes(r.ticker)) names.unshift(r.ticker);
    return `<div class="box"><div style="display:flex;flex-wrap:wrap;gap:.6rem;align-items:center;margin-bottom:.5rem"><button class="ui" id="co-back">← 公司清单</button><span style="font:900 1.5rem var(--mono);letter-spacing:-.04em">${esc(r.name)}</span><span class="mut">${names.map(esc).join(" · ")}</span></div>
      <div><span class="chip">${TIER[r.tier] || r.tier}</span>${r.sector ? `<span class="chip soft">${esc(r.sector)}</span>` : ""}${r.group ? `<span class="chip soft">${esc(r.group)}</span>` : ""}${r.unlisted ? '<span class="chip soft">未上市</span>' : ""}<span class="chip soft" title="这家公司是按什么认定进名册的">依据：${BASIS[r.typed_by] || "—"}</span></div>
      <div style="margin-top:.4rem">目录内 <b>${fmt(r.n[0])}</b> · 以它为主题 <b>${fmt(r.n[1])}</b> · 全部提及 <b>${fmt(r.n[2])}</b> <span class="mut">（三层逐层包含）</span> · 最近材料 <b>${day(r.last)}</b>${home ? ` · <a href="${obs(home)}">打开主页笔记</a>` : ""}</div>
      ${(r.dirs || []).length ? `<div class="mut" style="font-size:.78rem;margin-top:.25rem">${r.dirs.map(esc).join("<br>")}</div>` : ""}
      ${r.n[1] < 3 ? '<div class="hint">以它为主题的笔记不足 3 篇，材料主要是别处提到它的段落。</div>' : ""}</div>`;
  }
  function recentBox(k) {
    const rec = C.recent[k], lines = rec.items.filter(x => !x[2]).map(x => `#### [[${base(pathOf(x[0]))}]]`);
    const rows = rec.items.map(x => `<tr><td style="white-space:nowrap">${day(x[1])}</td><td style="white-space:nowrap">${SRC[x[3]] || x[3]}</td><td style="white-space:nowrap">${x[4] ? "目录内" : "别处"}</td><td style="white-space:nowrap">${x[2] ? "已收录" : '<b class="yl">未收录</b>'}</td><td>${noteLink(x[0], titleOf(x[0]))}</td></tr>`).join("");
    return `<div class="box" id="co-recent"><h2>最近 ${C.params.recent_days} 天</h2><div style="margin-bottom:.5rem">以它为主题的新材料 <b>${rec.n}</b> 条，主页未收录 <b>${rec.unlinked}</b> 条${rec.n > rec.items.length ? `<span class="mut">（列最近 ${rec.items.length} 条）</span>` : ""}${lines.length ? ` <button class="ui" id="co-copy" data-text="${esc(lines.join("\n"))}">复制为主页链接行</button>` : ""}</div>
      ${rows ? `<div class="scroll" style="max-height:340px"><table><thead><tr><th>日期</th><th>来源</th><th>位置</th><th>主页</th><th>笔记</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<div class="empty">最近没有以它为主题的新材料。</div>'}
      <div class="hint">截至 ${day(C.params.as_of)}。只数文件名带日期的笔记；“已收录”指主页笔记里已经有指向它的链接。</div></div>`;
  }
  function homeBox(k) {
    const h = C.homepage[k];
    if (!h || !h.links) return "";
    const byAspect = new Map();
    h.sections.forEach(s => { const key = s.aspect || ""; (byAspect.get(key) || byAspect.set(key, []).get(key)).push(s); });
    const section = s => `<div style="margin:.35rem 0 .5rem"><div><b>${esc(s.path.join(" › "))}</b> <span class="mut">${s.n} 条 · 最近 ${day(s.last)}</span></div>${s.links.map(l => `<div class="snb"><b>${day(l[2])}</b>${noteLink(l[0], l[1], l[3])}</div>`).join("")}</div>`;
    const groups = [...(C.aspect_groups || []), { id: "", name: "未归类" }].map(g => {
      const asp = g.id ? (C.aspects || []).filter(a => a.group === g.id && byAspect.has(a.id)) : (byAspect.has("") ? [{ id: "", name: "主页里对不上侧面的小节" }] : []);
      if (!asp.length) return "";
      return `<h3>${esc(g.name)}</h3>` + asp.map(a => `<details><summary><b>${esc(a.name)}</b> <span class="mut">${byAspect.get(a.id).reduce((t, s) => t + s.n, 0)} 条</span></summary>${byAspect.get(a.id).map(section).join("")}</details>`).join("");
    }).join("");
    return `<div class="box" id="co-home"><h2>主页已挂的链接</h2><div class="mut" style="font-size:.82rem">主页笔记里手工挂了 ${h.links} 条链接，按侧面归并；每个小节列最近 3 条，点开直达原文的那一节。</div>${groups}</div>`;
  }
  /* ---------- 先读什么：每个侧面的基础材料与近期进展，在这家公司的材料里问一句，各侧面各季度的材料量。由服务现算 ---------- */
  const WHERE = { folder: "目录内", core: "别处以它为主题", mention: "别处提到它的段落", news: "日报的公司新闻" };
  const readCache = new Map();
  let readMode = "aspect", readAspect = null, readQuestion = "", readTimer = null;
  const readKey = () => [openK, readMode, readMode === "aspect" ? readAspect : readMode === "question" ? readQuestion : ""].join("|");
  function readingRows(title, rows, empty, homepage) {
    if (!rows.length) return `<h3>${title}</h3><div class="empty">${empty}</div>`;
    const line = x => { const name = base(x.path), titled = x.title && x.title !== name, text = titled ? x.title : name + (x.section && x.section.slice(0, 14) !== String(x.title).slice(0, 14) ? " › " + x.section : "");
      return `<tr><td style="white-space:nowrap">${x.date ? day(x.date_exact === false ? Math.floor(x.date / 100) * 100 : x.date) : "日期不详"}</td><td style="white-space:nowrap">${SRC[x.source] || x.source}</td><td style="white-space:nowrap">${WHERE[x.where] || x.where}</td>${homepage ? `<td style="white-space:nowrap">${x.in_homepage ? "已挂" : '<b class="yl">未挂</b>'}</td>` : ""}<td>${x.relevance.toFixed(2)}</td><td><a href="${obs(x.path, x.anchor)}" title="${esc(x.path)}">${esc(text.slice(0, 110))}</a>${titled ? `<div class="mut" style="font-size:.72rem">${esc(name)}</div>` : ""}</td></tr>`; };
    return `<h3>${title}</h3><div class="scroll" style="max-height:360px"><table><thead><tr><th>日期</th><th>来源</th><th>位置</th>${homepage ? "<th>主页</th>" : ""}<th>相关度</th><th>材料</th></tr></thead><tbody>${rows.map(line).join("")}</tbody></table></div>`;
  }
  function coverageTable(r) {
    const max = Math.max(1, ...r.aspects.flatMap(a => a.counts));
    const cell = n => `<td style="text-align:right;background:rgba(49,93,134,${(n / max * .45).toFixed(2)})">${n || ""}</td>`;
    return `<div class="scroll"><table id="co-coverage"><thead><tr><th>侧面</th>${r.quarters.map(q => `<th>${q.slice(2)}</th>`).join("")}<th>合计</th><th>最近一条</th></tr></thead><tbody>${r.aspects.map(a => a.judged
      ? `<tr><td><a data-aspect="${esc(a.id)}">${esc(a.name)}</a></td>${a.counts.map(cell).join("")}<td style="text-align:right">${a.total}</td><td style="white-space:nowrap">${a.last ? day(a.last) : "—"}${a.stale ? ' <b class="yl">一年没有新材料</b>' : ""}</td></tr>`
      : `<tr><td><a data-aspect="${esc(a.id)}">${esc(a.name)}</a></td><td colspan="${r.quarters.length + 2}" class="mut">各公司主页上这个侧面挂的链接太少，无法归类</td></tr>`).join("")}</tbody></table></div>
      <div class="hint">以它为主题的笔记 ${fmt(r.scope.notes)} 篇，拆成 ${fmt(r.items)} 条（日更按文章）。每条归到最可能的一个侧面，财务表现按所在目录认定。侧面由向量相似度估计。可打开原文核对分类。点侧面名看这个侧面先读什么。</div>`;
  }
  function readingBody() {
    if (location.protocol === "file:") return '<div class="empty">通过服务地址打开 Dashboard 时，这里会列出每个侧面先读什么。</div>';
    if (readMode === "aspect" && !readAspect) return '<div class="empty">点一个侧面，看这个侧面先读什么；也可以在下面问一句。</div>';
    const r = readCache.get(readKey());
    if (!r) return '<div class="empty">正在取…</div>';
    if (r.error) return `<div class="empty">没有取到：${esc(r.error)}</div>`;
    if (r.status === "computing") return `<div class="empty">正在计算，已用 ${Math.round(r.seconds || 0)} 秒。首次生成清单时逐条计算相关性，完成后显示结果。</div>`;
    if (r.view === "coverage") return coverageTable(r);
    if (r.view !== "reading") return `<div class="empty">${r.reading_error ? "这次没有算出来：" + esc(r.reading_error) : r.view === "aspect_unknown" ? "没有这个侧面。" : "服务没有开启阅读清单。"}</div>`;
    const note = r.status === "budget" ? '<div class="hint"><b class="yl">今日的打分用量已到上限</b>，下面只含已打过分的材料，明天再看。</div>' : "";
    if (r.mode === "question") return note + readingRows("最该先读的段落", r.items, "没有相关度过门槛的材料。换一种问法，或到搜索里不限公司再找。", false) +
      `<div class="hint">在这家公司的材料里找：目录内、别处以它为主题的笔记、别处提到它的段落。相关度低于 0.50 的不列；先后顺序除了相关度，还看来源、新旧与篇幅。${r.status === "thin" ? "过门槛的材料不足 3 条。" : ""}相关度只说明贴不贴题，结论回到原文核对。</div>`;
    const lines = [...r.foundation, ...r.recent].filter(x => !x.in_homepage && x.link_line).map(x => x.link_line), home = r.homepage || {};
    return note + `<div class="grid g2"><div>${readingRows("基础材料", r.foundation, "没有相关度过门槛的材料。", true)}</div><div>${readingRows(`近期进展（近 ${r.recent_days} 天）`, r.recent, "近期没有相关度过门槛的新材料。", true)}</div></div>
      <div style="margin:.5rem 0">${(home.sections || []).map(s => `主页 <b>${esc(s.section)}</b> 已挂 ${s.links} 条，最近 ${day(s.last)}`).join("；") || "主页上这个侧面没有挂链接"}${home.not_linked ? `；上面有 <b>${home.not_linked}</b> 条主页还没挂` : ""}${lines.length ? ` <button class="ui" id="co-read-copy" data-text="${esc(lines.join("\n"))}">复制未挂的为主页链接行</button>` : ""}</div>
      ${r.status === "thin" ? `<div class="hint"><b class="yl">材料不足</b>：相关度过门槛的基础材料只有 ${r.foundation.length} 条，没有凑数。</div>` : ""}
      ${(r.named || []).length ? `<div class="hint">找材料的问句里点到的公司：${r.named.map(esc).join("、")}。这些名字取自你在主页这个小节已挂的材料；没挂过时，供给侧用最常一起被讨论的公司。</div>` : ""}
      ${(r.notes || []).map(n => `<div class="hint">${esc(n)}</div>`).join("")}
      <div class="hint">取材范围：公司目录内与别处以它为主题的笔记 ${fmt(r.scope.notes)} 篇（拆成 ${fmt(r.scope.units)} 条），加上别处提到它的段落和日报的公司新闻。相关度由材料与这个侧面的问句逐条比对得出，低于门槛的不列；排序另看来源、新旧与篇幅，同一系列只留最新，同一件事只留一手的一条，一年以前的最多一条。相关度只说明贴不贴题，结论回到原文核对。截至 ${esc(r.as_of)}${r.cached ? "" : `，这次新打分 ${fmt(r.stats.new_pairs)} 对`}。</div>`;
  }
  function readingBox(k) {
    const groups = (C.aspect_groups || []).map(g => { const asp = (C.aspects || []).filter(a => a.group === g.id); return asp.length ? `<div class="co-ctl"><span class="mut" style="font-size:.8rem;min-width:6em">${esc(g.name)}</span><span class="tsw">${asp.map(a => `<button class="ui${readMode === "aspect" && a.id === readAspect ? " on" : ""}" data-aspect="${esc(a.id)}">${esc(a.name)}</button>`).join("")}</span></div>` : ""; }).join("");
    return `<div class="box" id="co-reading"><h2>先读什么</h2><div class="mut" style="font-size:.82rem;margin-bottom:.4rem">每个侧面两份清单，各最多 5 条：基础材料用来建立或更新对这个侧面的理解，近期进展是近 90 天的新材料。需求侧收客户与下游的动向，供给侧收公司与对手推出的产品、技术、产能与合作。</div>
      <div id="co-read-aspects">${groups}</div>
      <div class="co-ctl"><input id="co-read-q" placeholder="在这家公司的材料里问一句，写完整的问句" value="${esc(readQuestion)}" style="flex:1;min-width:16em"><button class="ui${readMode === "question" ? " on" : ""}" id="co-read-ask">找最该先读的段落</button><button class="ui${readMode === "coverage" ? " on" : ""}" id="co-read-cov">各侧面各季度的材料量</button></div>
      <div id="co-read-body">${readingBody()}</div></div>`;
  }
  async function loadReading(force) {
    const k = openK, key = readKey();
    if (k === null || location.protocol === "file:" || (readMode === "aspect" && !readAspect) || (readMode === "question" && !readQuestion)) return;
    const hit = readCache.get(key);
    if (hit && hit.status !== "computing" && !hit.error && !force) return;
    const args = { name: ROWS[k].name, format: "json" };
    if (readMode === "aspect") args.aspect = readAspect; else if (readMode === "question") args.question = readQuestion; else args.view = "coverage";
    let r;
    try { r = await tool(args); } catch (err) { r = { error: err.message }; }
    readCache.set(key, r);
    if (openK !== k || key !== readKey()) return;
    rerender("co-reading", readingBox);
    clearTimeout(readTimer);
    if (r.status === "computing") readTimer = setTimeout(() => loadReading(true), 5000);
  }
  function bindReading() {
    const box = $("co-reading"); if (!box) return;
    const pick = id => { readMode = "aspect"; readAspect = id; rerender("co-reading", readingBox); loadReading(); };
    box.querySelectorAll("[data-aspect]").forEach(b => b.onclick = () => pick(b.dataset.aspect));
    const q = $("co-read-q"), ask = () => { const text = q.value.trim(); if (text.length < 6) { q.focus(); return; } readMode = "question"; readQuestion = text; rerender("co-reading", readingBox); loadReading(); };
    $("co-read-ask").onclick = ask;
    q.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); ask(); } };
    $("co-read-cov").onclick = () => { readMode = "coverage"; rerender("co-reading", readingBox); loadReading(); };
    const cp = $("co-read-copy"); if (cp) cp.onclick = () => copyText(cp.dataset.text, cp);
  }
  function standingBox(k) {
    const rows = C.standing[k] || [];
    if (!rows.length) return "";
    const by = new Map(); rows.forEach(x => (by.get(x[0]) || by.set(x[0], []).get(x[0])).push(x));
    return `<div class="box" id="co-standing"><h2>常备材料</h2>${[...by].map(([kind, xs]) => `<h3>${KIND[kind] || kind}</h3>` + xs.map(x => `<div class="snb"><b>${day(x[2])}</b>${noteLink(x[1], titleOf(x[1]))}</div>`).join("")).join("")}
      <div class="hint">最新一季的电话会与财报解读、最新年报、投资者日、专家访谈按公司目录的子目录取；自产研究按来源取。</div></div>`;
  }

  /* ---------- 语义维度与关注度 ---------- */
  function readings(k) {
    const g = GRAIN.get(), s = SER[k], ps = CoMath.periods(MONTHS, g), list = axisList();
    const counts = CoMath.aggregate(s.count, MONTHS, g, COUNTS), tags = CoMath.aggregate(s.sent, MONTHS, g, ["pos", "neu", "neg"]), news = CoMath.aggregate(s.news, MONTHS, g, ["pos", "neu", "neg"]);
    const totals = new Map(); MONTHS.forEach((ym, i) => { const p = CoMath.period(ym, g); totals.set(p, (totals.get(p) || 0) + C.totals[i]); });
    const usable = list.filter(a => scopeOk(scope, a.id));
    const axes = new Map(usable.map(a => [a.id, new Map(seriesOf(k, scope, a.id, g).map(r => [r.period, r]))])), refs = new Map(usable.map(a => [a.id, crossOf(scope, a.id, g)]));
    const first = ps.findIndex(p => countOf(counts.get(p), scope));
    if (first < 0) return [];
    return ps.slice(first).map(p => { const n = countOf(counts.get(p), scope), t = totals.get(p) || 0;
      const cell = a => axes.has(a.id) ? axes.get(a.id).get(p) || null : null, ref = a => refs.has(a.id) ? refs.get(a.id).get(p) || null : null;
      return { p, n, share: t ? CoMath.rnd(100 * n / t, 2) : null, all: (counts.get(p) || {}).all || 0, axes: new Map(list.map(a => [a.id, cell(a)])), refs: new Map(list.map(a => [a.id, ref(a)])),
        ranks: new Map(list.map(a => { const c = cell(a), r = ref(a); return [a.id, c && c.value !== null && r ? CoMath.rankIn(r, k) : null]; })), tags: tags.get(p) || null, news: news.get(p) || null }; });
  }
  const levelOf = (k, id) => { const ref = crossOf(scope, id, GRAIN.get()); return CoMath.level(seriesOf(k, scope, id, GRAIN.get()).filter(r => r.value !== null && ref.has(r.period) && ref.get(r.period).median !== null).map(r => [r.value, ref.get(r.period).median])); };
  const others = k => compared.filter(j => j !== k).slice(0, 5);
  const otherColor = c => PAL[(c + 3) % PAL.length];
  function mainChart(k, rows, axis) {
    const W = 880, L = 46, R = 14, top = 12, hA = 170, hB = 56, hC = 34, gap = 16, x0 = L, x1 = W - R, n = rows.length, g = GRAIN.get();
    const yA = top, yB = yA + hA + gap, yC = yB + hB + gap + 4, yD = yC + hC + gap, H = yD + hC + 24;
    const X = i => n === 1 ? (x0 + x1) / 2 : x0 + i * (x1 - x0) / (n - 1), bw = Math.max(3, Math.min(22, (x1 - x0) / Math.max(1, n) * .55));
    const pts = rows.map((r, i) => ({ i, a: r.axes.get(axis.id) })).filter(x => x.a && x.a.value !== null);
    const mids = showRef ? rows.map((r, i) => ({ i, c: r.refs.get(axis.id) })).filter(x => x.c && x.c.median !== null) : [];
    const at = new Map(rows.map((r, i) => [r.p, i]));
    const lines = others(k).map((j, c) => ({ j, color: otherColor(c), pts: seriesOf(j, scope, axis.id, g).filter(r => r.value !== null && at.has(r.period)).map(r => ({ i: at.get(r.period), r })) }));
    const mx = Math.max(.4, ...pts.map(x => Math.max(Math.abs(x.a.lo), Math.abs(x.a.hi))), ...mids.map(x => Math.max(Math.abs(x.c.p25), Math.abs(x.c.p75))), ...lines.flatMap(l => l.pts.map(x => Math.abs(x.r.value)))), midA = yA + hA / 2, Y = v => midA - v / mx * (hA / 2 - 4);
    const path = (xs, val) => xs.map((x, j) => `${j ? "L" : "M"}${X(x.i).toFixed(1)},${Y(val(x)).toFixed(1)}`).join("");
    const area = (xs, hi, lo) => `${xs.map(x => `${X(x.i).toFixed(1)},${Y(hi(x)).toFixed(1)}`).concat(xs.slice().reverse().map(x => `${X(x.i).toFixed(1)},${Y(lo(x)).toFixed(1)}`)).join(" ")}`;
    const last = pts.length ? pts[pts.length - 1].a : null, color = last && last.value < 0 ? BLUE : RED;
    const refBand = mids.length > 1 ? `<polygon id="co-ref-band" points="${area(mids, x => x.c.p75, x => x.c.p25)}" fill="${MUTE}" opacity=".16"/><path id="co-ref-line" d="${path(mids, x => x.c.median)}" fill="none" stroke="${MUTE}" stroke-width="1.6" stroke-dasharray="5 4"/>` + mids.map(x => `<circle cx="${X(x.i).toFixed(1)}" cy="${Y(x.c.median).toFixed(1)}" r="2" fill="${MUTE}"><title>${rows[x.i].p}：当${GRAIN.unit()}有读数的公司 ${x.c.n} 家，中位数 ${sig(x.c.median)}，中间一半在 ${sig(x.c.p25)} ~ ${sig(x.c.p75)}</title></circle>`).join("") : "";
    const band = pts.length > 1 ? `<polygon points="${area(pts, x => x.a.hi, x => x.a.lo)}" fill="${color}" opacity=".13"/>` : "";
    const line = pts.length > 1 ? `<path d="${path(pts, x => x.a.value)}" fill="none" stroke="${color}" stroke-width="2.2"/>` : "";
    const extra = lines.map(l => (l.pts.length > 1 ? `<path class="co-cmp-line" data-k="${l.j}" d="${path(l.pts, x => x.r.value)}" fill="none" stroke="${l.color}" stroke-width="1.5"/>` : "") + l.pts.map(x => `<circle cx="${X(x.i).toFixed(1)}" cy="${Y(x.r.value).toFixed(1)}" r="2.4" fill="${l.color}"><title>${esc(ROWS[l.j].name)} · ${x.r.period}：${sig(x.r.value)}（${x.r.n} 条）</title></circle>`).join("")).join("");
    const dots = pts.map(x => { const a = x.a, row = rows[x.i], p = row.p, far = a.z_history != null && Math.abs(a.z_history) >= 2, on = p === selPeriod, ref = row.refs.get(axis.id), rank = row.ranks.get(axis.id); return `<circle class="co-pt${on ? " on" : ""}" data-p="${p}" cx="${X(x.i).toFixed(1)}" cy="${Y(a.value).toFixed(1)}" r="${on ? 6.5 : far ? 5 : 3.6}" fill="${far ? (a.z_history > 0 ? RED : BLUE) : INK}" stroke="${on ? "#efc65a" : INK}" stroke-width="${on ? 3 : far ? 1.2 : 0}"><title>${p}：${sig(a.value)}（区间 ${sig(a.lo)} ~ ${sig(a.hi)}，${a.n} 条）${a.z_history == null ? "" : "；相对自身此前各期 z " + sig(a.z_history, 1)}${rank ? `；在当${GRAIN.unit()}有读数的 ${ref.n} 家公司里排第 ${rank}${ref.median === null ? "" : "，中位数 " + sig(ref.median)}` : ""}。点一下看这一期由哪些材料算出</title></circle>`; }).join("");
    const hits = pts.map(x => `<rect class="co-hit" data-p="${rows[x.i].p}" x="${(X(x.i) - Math.max(9, bw)).toFixed(1)}" y="${yA}" width="${(2 * Math.max(9, bw)).toFixed(1)}" height="${hA}" fill="transparent"/>`).join("");
    const nmax = Math.max(1, ...rows.map(r => r.n)), bars = rows.map((r, i) => { const h = r.n / nmax * (hB - 4); return `<rect x="${(X(i) - bw / 2).toFixed(1)}" y="${(yB + hB - h).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(r.n ? 1 : 0, h).toFixed(1)}" fill="${GREY}" stroke="${INK}" stroke-width=".6"><title>${r.p}：${r.n} 篇${r.share == null ? "" : "，占全库 " + r.share + "%"}；全部提及 ${r.all} 篇</title></rect>`; }).join("");
    const pn = (key, y, label) => { const m = Math.max(1, ...rows.map(r => r[key] ? Math.max(r[key].pos, r[key].neg) : 0)), mid = y + hC / 2, any = rows.some(r => r[key] && (r[key].pos || r[key].neg || r[key].neu));
      return `<text x="2" y="${(mid + 3).toFixed(1)}" font-size="10" fill="${MUTE}">${label}</text><line x1="${x0 - 4}" y1="${mid}" x2="${x1 + 4}" y2="${mid}" stroke="${GREY}"/>` + (any ? rows.map((r, i) => { const t = r[key]; if (!t || !(t.pos || t.neg || t.neu)) return ""; const hp = t.pos / m * (hC / 2 - 2), hn = t.neg / m * (hC / 2 - 2);
        return `<g><title>${r.p}：正面 ${t.pos} · 中性 ${t.neu} · 负面 ${t.neg}</title><rect x="${(X(i) - bw / 2).toFixed(1)}" y="${(mid - hp).toFixed(1)}" width="${bw.toFixed(1)}" height="${hp.toFixed(1)}" fill="#2e6c55"/><rect x="${(X(i) - bw / 2).toFixed(1)}" y="${mid.toFixed(1)}" width="${bw.toFixed(1)}" height="${hn.toFixed(1)}" fill="#e85d3f"/><rect x="${(X(i) - bw / 2).toFixed(1)}" y="${(y).toFixed(1)}" width="${bw.toFixed(1)}" height="${hC}" fill="transparent"/></g>`; }).join("") : `<text x="${x0 + 6}" y="${(mid - 4).toFixed(1)}" font-size="10" fill="${MUTE}">没有数据</text>`); };
    const step = Math.max(1, Math.ceil(n / 12)), ticks = rows.map((r, i) => (i % step === 0 || i === n - 1) && (i === n - 1 || n - 1 - i >= step * .6) ? `<text x="${X(i).toFixed(1)}" y="${H - 6}" font-size="10" text-anchor="middle" fill="${MUTE}">${r.p.slice(2)}</text>` : "").join("");
    return `<svg id="co-chart" viewBox="0 0 ${W} ${H}" style="display:block;width:100%;height:auto" role="img" aria-label="${esc(axis.name)} 与关注度随时间">
      <text x="2" y="${(Y(mx) + 4).toFixed(1)}" font-size="10" fill="${MUTE}">+${mx.toFixed(1)}σ</text><text x="2" y="${(Y(-mx) + 4).toFixed(1)}" font-size="10" fill="${MUTE}">−${mx.toFixed(1)}σ</text><text x="2" y="${(midA + 3).toFixed(1)}" font-size="10" fill="${MUTE}">0</text>
      <line x1="${x0 - 4}" y1="${midA}" x2="${x1 + 4}" y2="${midA}" stroke="${GREY}" stroke-dasharray="3 3"/>${refBand}${band}${extra}${line}${hits}${dots}
      <text x="2" y="${(yB + hB / 2 + 3).toFixed(1)}" font-size="10" fill="${MUTE}">篇数</text>${bars}${pn("tags", yC, "标签")}${pn("news", yD, "新闻")}${ticks}</svg>`;
  }
  function smallAxis(rows, axis) {
    const pts = rows.map((r, i) => ({ i, a: r.axes.get(axis.id) })).filter(x => x.a && x.a.value !== null), head = `<span><b>${esc(axis.pos_label)}</b> ↔ ${esc(axis.neg_label)}${axis.custom ? ' <span class="chip soft">自定义</span>' : ""}</span>`;
    if (pts.length < 2) return `<div class="dtrend co-pick" data-a="${esc(axis.id)}" title="点一下换成主图"><div class="srow">${head}<span class="cnt">${scopeOk(scope, axis.id) ? "材料少" : "这个范围没有读数"}</span></div></div>`;
    const W = 320, H = 110, L = 34, R = 10, T = 10, B = 22, n = rows.length, mid = T + (H - T - B) / 2, X = i => L + i * (W - L - R) / Math.max(1, n - 1);
    const mids = showRef ? rows.map((r, i) => ({ i, c: r.refs.get(axis.id) })).filter(x => x.c && x.c.median !== null) : [];
    const mx = Math.max(.4, ...pts.map(x => Math.max(Math.abs(x.a.lo), Math.abs(x.a.hi))), ...mids.map(x => Math.abs(x.c.median))), Y = v => mid - v / mx * ((H - T - B) / 2 - 2), last = pts[pts.length - 1].a, color = last.value < 0 ? BLUE : RED;
    return `<div class="dtrend co-pick" data-a="${esc(axis.id)}" title="点一下换成主图"><div class="srow">${head}<span class="cnt">${rows[pts[pts.length - 1].i].p} ${sig(last.value)}</span></div><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(axis.name)} 随时间"><text x="2" y="${(Y(mx) + 8).toFixed(1)}" font-size="9" fill="${MUTE}">+${mx.toFixed(1)}σ</text><text x="2" y="${Y(-mx).toFixed(1)}" font-size="9" fill="${MUTE}">−${mx.toFixed(1)}σ</text><line x1="${L}" y1="${mid}" x2="${W - R}" y2="${mid}" stroke="${GREY}" stroke-dasharray="3 3"/>
      ${mids.length > 1 ? `<path d="${mids.map((x, j) => `${j ? "L" : "M"}${X(x.i).toFixed(1)},${Y(x.c.median).toFixed(1)}`).join("")}" fill="none" stroke="${MUTE}" stroke-width="1.2" stroke-dasharray="4 3"/>` : ""}
      <polygon points="${pts.map(x => `${X(x.i).toFixed(1)},${Y(x.a.hi).toFixed(1)}`).concat(pts.slice().reverse().map(x => `${X(x.i).toFixed(1)},${Y(x.a.lo).toFixed(1)}`)).join(" ")}" fill="${color}" opacity=".13"/><path d="${pts.map((x, j) => `${j ? "L" : "M"}${X(x.i).toFixed(1)},${Y(x.a.value).toFixed(1)}`).join("")}" fill="none" stroke="${color}" stroke-width="1.8"/>
      ${pts.map(x => `<circle cx="${X(x.i).toFixed(1)}" cy="${Y(x.a.value).toFixed(1)}" r="2.4" fill="${INK}"><title>${rows[x.i].p}：${sig(x.a.value)}（${x.a.n} 条）</title></circle>`).join("")}
      <text x="${L}" y="${H - 4}" font-size="9" fill="${MUTE}">${rows[0].p.slice(2)}</text><text x="${W - R}" y="${H - 4}" font-size="9" text-anchor="end" fill="${MUTE}">${rows[n - 1].p.slice(2)}</text></svg></div>`;
  }
  /* 某一期的读数由哪些材料算出：读数最高与最低的各五条，两份名单不重复。提及句另向服务取原文 */
  const EVIDENCE = 5;
  const windowCounts = k => { let m = memberCache.get(k + ":windows"); if (!m) { m = new Map(); if (P) CoMath.decode(P.rows[k].i).forEach((i, j) => m.set(i, P.rows[k].w[j])); memberCache.set(k + ":windows", m); } return m; };
  function evidenceBox(k, axis, rows) {
    const row = rows.find(r => r.p === selPeriod), a = row && row.axes.get(axis.id);
    if (!row) return `<div id="co-evidence" class="co-ev"><div class="mut">点图上的一个点，看这一${GRAIN.unit()}的读数由哪些材料算出。</div></div>`;
    const list = CoMath.periodNotes(unitsOf(k, scope, axis.id), YM, MONTHS, GRAIN.get(), selPeriod), top = list.slice(0, EVIDENCE), low = list.slice(EVIDENCE).reverse().slice(0, EVIDENCE);
    const counts = windowCounts(k), windows = list.filter(x => x[2]).length, ref = row.refs.get(axis.id), rank = row.ranks.get(axis.id);
    const line = ([i, v, w]) => `<div class="snb" data-i="${i}" data-w="${w}"><b${tint(v)}>${sig(v)}</b>${noteLink(i, titleOf(i))} <span class="mut" style="font-size:.72rem">${esc((SM.src_names || [])[NODES[i][4]] || "")} · ${w ? `只取提到它的句子${counts.get(i) ? "（这篇里共 " + counts.get(i) + " 处）" : ""}` : "整篇 · " + (PLACE[tierOf(k, i)] || "")}</span>${w ? `<div class="co-sent" data-path="${esc(PATHS[i])}"></div>` : ""}</div>`;
    return `<div id="co-evidence" class="co-ev"><div><b>${selPeriod}</b> · ${esc(axis.pos_label)}↔${esc(axis.neg_label)} 读数 <b${tint(a && a.value)}>${a && a.value !== null ? sig(a.value) : "样本不足"}</b>${a && a.value !== null ? `（区间 ${sig(a.lo)} ~ ${sig(a.hi)}${a.z_history == null ? "" : "，相对自身历史 z " + sig(a.z_history, 1)}）` : ""} · 由 <b>${list.length}</b> 条材料算出${windows ? `（整篇 ${list.length - windows} 篇，提及句 ${windows} 篇）` : ""}${rank ? ` · 在当${GRAIN.unit()}有读数的 ${ref.n} 家公司里排第 <b>${rank}</b>${ref.median === null ? "" : "，全部公司中位数 " + sig(ref.median)}` : ""}</div>
      <div class="grid g2" style="margin-top:.4rem"><div><h3>最偏${esc(axis.pos_label)}</h3>${top.map(line).join("") || '<div class="empty">没有材料。</div>'}</div><div><h3>最偏${esc(axis.neg_label)}</h3>${low.map(line).join("") || `<div class="empty">这一期的材料不超过 ${EVIDENCE} 条，都列在左边。</div>`}</div></div>
      <div class="hint">整篇：读数 = 这篇笔记正文的向量在这条维度方向上的位置。只取提到它的句子：这篇笔记主要在写别的公司，只把提到这家公司的那几句单独取向量来算，整篇的读数不算给它。当${GRAIN.unit()}读数是这 ${list.length} 条的平均。<span class="co-sent-stat"></span></div></div>`;
  }
  async function tool(args) {
    const tok = new URLSearchParams(location.search).get("token");
    const res = await fetch("/mcp" + (tok ? "?token=" + encodeURIComponent(tok) : ""), { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "company", arguments: args } }) });
    const out = await res.json();
    if (!res.ok || out.error) throw new Error((out.error && out.error.message) || ("HTTP " + res.status));
    if (!out.result || out.result.isError || !out.result.structuredContent) throw new Error(((out.result && out.result.content && out.result.content[0] && out.result.content[0].text) || "服务没有返回数据").slice(0, 120));
    return out.result.structuredContent;
  }
  const sentCache = new Map();
  async function loadSentences() {
    const box = $("co-evidence"), k = openK; if (!box || k === null || !selPeriod) return;
    const slots = [...box.querySelectorAll(".co-sent")], stat = box.querySelector(".co-sent-stat"); if (!slots.length) return;
    if (location.protocol === "file:") { stat.textContent = "通过服务地址打开 Dashboard 时，这里会列出原文里提到它的句子。"; return; }
    const axis = axisList().find(a => a.id === axisId); if (!axis) return;
    const key = [k, scope, axisId, GRAIN.get(), selPeriod].join("|"), same = () => openK === k && key === [openK, scope, axisId, GRAIN.get(), selPeriod].join("|") && $("co-evidence");
    let ev = sentCache.get(key);
    if (!ev) {
      const args = { name: ROWS[k].name, view: "trend", scope, window: GRAIN.get(), period: selPeriod, axis: axis.custom ? "custom" : axis.id, limit: EVIDENCE, vector_signals: false, format: "json" };
      if (axis.custom) { const spec = savedAxes().find(a => "custom:" + a.name === axis.id); if (!spec) return; args.custom_axis = spec; }
      stat.textContent = "正在取原文里提到它的句子…";
      try { ev = (await tool(args)).evidence; } catch (err) { if (same()) $("co-evidence").querySelector(".co-sent-stat").textContent = "原文句子没取到：" + err.message; return; }
      if (!ev) return;
      sentCache.set(key, ev);
    }
    if (!same()) return;
    const by = new Map([...ev.highest, ...ev.lowest].filter(x => x.unit === "window").map(x => [x.path, x.sentences || []]));
    let filled = 0;
    $("co-evidence").querySelectorAll(".co-sent").forEach(el => { const ss = by.get(el.dataset.path); if (ss && ss.length) { el.innerHTML = ss.map(t => `<div class="co-quote">${esc(t)}</div>`).join(""); filled++; } });
    $("co-evidence").querySelector(".co-sent-stat").textContent = filled ? "引号里是原文中提到它的句子，每篇最多列 3 句。" : "";
  }
  const savedAxes = () => { try { return JSON.parse(localStorage.getItem(AXES_KEY) || "[]"); } catch (e) { return []; } };
  function axisForm() {
    const saved = savedAxes();
    return `<div id="co-axis-form" class="co-form"${formOpen ? "" : ' style="display:none"'}>
      <div class="mut" style="font-size:.82rem;margin-bottom:.4rem">给两组锚句，服务取它们的向量定出一个方向，再把全库每篇笔记的向量、每家公司的提及句的向量投影上去。算完这家公司的走势立刻画出，横向排行与语义地图等页面也多一条维度。锚句保存在本浏览器，与语义地图页共用。</div>
      <div class="scustom-grid"><label>名称 <input id="co-ax-name" placeholder="如 价格战—提价" style="width:100%"></label><label>已保存 <select id="co-ax-saved" style="width:100%"><option value="">（新建）</option>${saved.map((a, j) => `<option value="${j}">${esc(a.name)}</option>`).join("")}</select></label>
        <label>正极名称 <input id="co-ax-posl" placeholder="如 提价" style="width:100%"></label><label>负极名称 <input id="co-ax-negl" placeholder="如 价格战" style="width:100%"></label>
        <label>正极锚句（一行一句，1–24 句）<textarea id="co-ax-pos" rows="5" placeholder="用研究笔记里常见的说法，中英文都可以"></textarea></label><label>负极锚句（可留空：留空时就是“与正极这组句子有多像”）<textarea id="co-ax-neg" rows="5"></textarea></label></div>
      <div class="toolbar" style="margin:.4rem 0 0"><button class="ui" id="co-ax-run">计算并画出走势</button><span class="mut" id="co-ax-stat">锚句只发给 MetaLayer 服务取向量，结果不写入库。</span></div></div>`;
  }
  /* 对比：把别的公司在同一条维度上的读数叠在主图上，并排给长期水平与相关 */
  function compareBox(k, axis) {
    const g = GRAIN.get(), u = GRAIN.unit(), list = others(k), peers = (ROWS[k].peers || []).map(x => x[0]).filter(j => !list.includes(j)).slice(0, 3), ref = crossOf(scope, axis.id, g), middle = middleOf(scope, axis.id, g), mine = seriesOf(k, scope, axis.id, g);
    const chips = list.map((j, c) => `<span class="xchip co-cmp" data-k="${j}" title="点一下移除"><i style="background:${otherColor(c)}"></i>${esc(ROWS[j].name)} ×</span>`).join("");
    const row = (j, c) => { const rows = seriesOf(j, scope, axis.id, g), now = CoMath.toneShift(rows), lv = levelOf(j, axis.id), cell = now ? ref.get(now.period) : null, rank = cell ? CoMath.rankIn(cell, j) : null, cor = j === k ? null : CoMath.correlate(CoMath.relative(mine, middle), CoMath.relative(rows, middle), MIN_PERIODS);
      return `<tr data-k="${j}"><td>${c === null ? "" : `<i class="co-dot" style="background:${otherColor(c)}"></i>`}<b>${esc(ROWS[j].name)}</b></td><td${tint(now && now.value)}>${now ? `${sig(now.value)} <span class="mut">${now.period}</span>` : '<span class="mut">材料少</span>'}</td><td class="mut">${rank ? rank + " / " + cell.n : "—"}</td><td${tint(lv && lv.own)}>${lv ? sig(lv.own) : "—"}</td><td${tint(lv && lv.gap)}>${lv ? sig(lv.gap) : "—"}</td><td class="mut">${lv ? `${lv.above} / ${lv.periods}` : "—"}</td><td>${cor === null ? "—" : cor[0] === null ? `<span class="mut">共同的${u}只有 ${cor[1]} 个</span>` : `${sig(cor[0])} <span class="mut">${cor[1]} 个${u}</span>`}</td></tr>`; };
    return `<div id="co-compare"><div class="co-ctl"><span class="mut" style="font-size:.8rem">对比</span><label title="灰色虚线与灰带：当期有读数的全部公司的中位数，和中间一半公司所在的范围"><input type="checkbox" id="co-ref"${showRef ? " checked" : ""}> 全部公司的中位数</label>${chips}
        <input id="co-cmp-q" list="co-cmp-list" placeholder="加一家公司来对比，回车确认" style="min-width:230px" autocomplete="off"${list.length >= 5 ? " disabled" : ""}><datalist id="co-cmp-list">${ROWS.map((r, j) => j === k || list.includes(j) ? "" : `<option value="${esc(r.name)}">`).join("")}</datalist>
        ${peers.length && list.length < 5 ? `<button class="ui" id="co-cmp-peers" data-ks="${peers.join(",")}">加上常一起被讨论的 ${peers.length} 家</button>` : ""}${list.length ? '<button class="ui" id="co-cmp-clear">清空对比</button>' : ""}<span class="mut" id="co-cmp-stat"></span></div>
      <div class="scroll"><table id="co-cmp-table"><thead><tr><th>公司</th><th>最近一${u}读数</th><th>当${u}名次</th><th>长期水平</th><th>减去全部公司中位数</th><th>高于中位数的${u}数</th><th>与${esc(ROWS[k].name)}的相关</th></tr></thead><tbody>${row(k, null)}${list.map((j, c) => row(j, c)).join("")}</tbody></table></div>
      <div class="hint">长期水平 = 这家公司各个有读数的${u}的平均；减去全部公司中位数 = 同样这些${u}里，它比当${u}全部公司的中位数平均高多少。一家公司即使处在自己偏低的时候，只要这一栏仍是正数，它在全部公司里还是偏${esc(axis.pos_label)}的。相关 = 两家各自减去当${u}全部公司的中位数之后，在共同有读数的${u}上的相关系数，共同的${u}不少于 ${MIN_PERIODS} 个才算。</div></div>`;
  }
  /* 和谁同涨同跌：这家公司在一条维度上的读数序列，和各家公司、各个概念的读数序列的相关 */
  const MIN_PERIODS = 8, MIN_MONTHS = 12, MIN_CONCEPT_NOTES = 40, HUB_NOTES = 1500, STANDING = { solid: "较可靠", doubt: "存疑", chance: "接近偶然" };
  const middleOf = (s, id, g) => new Map([...crossOf(s, id, g)].map(([p, cell]) => [p, cell.median]));
  let conceptIndex = null, corrOpen = false;
  const conceptCache = new Map();
  function conceptSeries(id, g) {
    const key = id + "|" + g, hit = conceptCache.get(key);
    if (hit && hit.stamp === stamp(id)) return hit.map;
    const z = axisZ(id), inside = new Set(MONTHS), map = new Map();
    if (!conceptIndex) conceptIndex = CoMath.conceptMembers(SM.members || [], NM.length);
    conceptIndex.forEach((notes, c) => {
      if (notes.length >= HUB_NOTES) return;
      let n = 0; for (const i of notes) if (z[i] != null && inside.has(YM[i])) n++;
      if (n < MIN_CONCEPT_NOTES) return;
      map.set(c, CoMath.axisSeries(CoMath.axisSparse(notes.map(i => [i, z[i], 0]), YM, MONTHS), MONTHS, g));
    });
    conceptCache.set(key, { stamp: stamp(id), map });
    return map;
  }
  function bothEnds(found, limit) {
    const counts = found.map(x => x.periods), judged = xs => xs.map((x, j) => { const e = CoMath.byChance(x.r, counts); return { ...x, by_chance: e, standing: CoMath.standing(j + 1, e) }; });
    const up = found.filter(x => x.r > 0).sort((a, b) => b.r - a.r || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)), down = found.filter(x => x.r < 0).sort((a, b) => a.r - b.r || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    return { compared: found.length, together: judged(up.slice(0, limit)), opposite: judged(down.slice(0, Math.max(3, Math.floor(limit / 2)))) };
  }
  function correlates(k, id, g, limit = 8) {
    const middle = middleOf(scope, id, g), mine = CoMath.relative(seriesOf(k, scope, id, g), middle), valid = mine.filter(r => r.value !== null).length, needed = CoMath.sharedPeriods(valid, MIN_MONTHS), companies = [], concepts = [];
    if (valid >= MIN_MONTHS) {
      ROWS.forEach((r, j) => { if (j === k) return; const [v, n] = CoMath.correlate(mine, CoMath.relative(seriesOf(j, scope, id, g), middle), needed); if (v !== null) companies.push({ k: j, name: r.name, r: v, periods: n }); });
      const every = conceptSeries(id, g), usual = CoMath.medians([...every.values()]);
      for (const [c, rows] of every) { if (c === ROWS[k].concept) continue; const [v, n] = CoMath.correlate(mine, CoMath.relative(rows, usual), needed); if (v !== null) concepts.push({ c, name: NM[c], r: v, periods: n }); }
    }
    return { own_periods: valid, shared_periods: needed, companies: bothEnds(companies, limit), concepts: bothEnds(concepts, limit) };
  }
  function correlatesBox(k, axis) {
    const u = "月";
    if (!corrOpen) return `<details id="co-corr"><summary>和谁同涨同跌（按月，点开后计算）</summary></details>`;
    const out = correlates(k, axis.id, "month");
    const tbl = (rows, kind) => rows.length ? `<table><thead><tr><th>#</th><th>${kind === "k" ? "公司" : "概念"}</th><th>相关</th><th>共同的${u}</th><th title="假如候选都和这家公司无关，这么多候选里预计有几个会相关到这一行的程度">碰巧也会有</th><th>判断</th></tr></thead><tbody>${rows.map((x, j) => `<tr><td>${j + 1}</td><td>${kind === "k" ? `<a data-add="${x.k}" title="点一下叠到主图上对比">${esc(x.name)}</a>` : `<a data-concept="${x.c}" title="点一下看这个概念自己的走势">${esc(x.name)}</a>`}</td><td${tint(x.r)}>${sig(x.r)}</td><td>${x.periods}</td><td>${x.by_chance.toFixed(1)} 个</td><td class="co-st-${x.standing}">${STANDING[x.standing]}</td></tr>`).join("")}</tbody></table>` : '<div class="empty">没有。</div>';
    const part = (title, g2, kind) => `<div><h3>${title} <span class="mut" style="font-weight:400">比了 ${g2.compared} 个</span></h3><div class="mut" style="font-size:.78rem">同向</div>${tbl(g2.together, kind)}<div class="mut" style="font-size:.78rem;margin-top:.4rem">反向</div>${tbl(g2.opposite, kind)}</div>`;
    const body = out.own_periods < MIN_MONTHS ? `<div class="empty">它自己有读数的月只有 ${out.own_periods} 个，不足 ${MIN_MONTHS} 个，算不出相关。把范围换成“两者合并”再看。</div>` : `<div class="grid g2">${part("公司", out.companies, "k")}${part("概念", out.concepts, "c")}</div>`;
    return `<details id="co-corr" open><summary>和谁同涨同跌 · ${esc(axis.pos_label)}↔${esc(axis.neg_label)} · ${SCOPE[scope]} · 按月 · 它自己有读数的月 ${out.own_periods} 个</summary>${body}
      <div class="hint">这一块只按月算，按季的期数太少。算法：先扣掉大家共同的起伏（公司的读数减去当月全部公司的中位数，概念的读数减去当月全部概念的中位数），再算两条序列在共同有读数的月份上的相关系数；共同的月份不少于 ${out.shared_periods} 个才算（它自己有读数的月数的一半，且不少于 ${MIN_MONTHS} 个）。公司的读数按上面选的范围取；概念的读数取提到这个概念的笔记整篇的向量。候选很多时，总会有一些碰巧相关得很高：“碰巧也会有” = 假如候选都和这家公司无关，预计有几个会相关到这一行的程度。名单排到第几行就拿它和行号比，不到行号的两成标“较可靠”，不到一半标“存疑”，其余标“接近偶然”。同涨同跌不等于有业务关系，回正文核对。</div></details>`;
  }
  function trendBox(k) {
    const r = ROWS[k], u = GRAIN.unit(), g = GRAIN.get(), list = axisList();
    if (!list.some(a => a.id === axisId)) axisId = list.length ? list[0].id : "";
    if (!SCOPES.includes(scope) || (axisId && !scopeOk(scope, axisId))) scope = "core";
    const all = readings(k), rows = all.slice(-GRAIN.max()), axis = list.find(a => a.id === axisId) || null, units = axis ? unitsOf(k, scope, axis.id) : [], windows = units.filter(x => x[2]).length, withVec = units.filter(x => x[1] != null).length;
    if (selPeriod && !rows.some(x => x.p === selPeriod)) selPeriod = null;
    const sw = `<span class="tsw" id="co-scope" title="取哪些材料来算">${SCOPES.map(s => `<button class="ui${s === scope ? " on" : ""}" data-s="${s}"${axisId && !scopeOk(s, axisId) ? ' disabled title="这条自定义维度还没有提及句的分数，在下面的“自定义维度”里重新算一次"' : ` title="${SCOPE_HOW[s]}"`}>${SCOPE[s]} ${fmt(totalOf(r, s))}</button>`).join("")}</span>`;
    const gr = `<span class="tsw" id="co-grain" title="与页面右上角的时间粒度是同一个开关">${[["quarter", "按季"], ["month", "按月"]].map(([v, t]) => `<button class="ui${v === g ? " on" : ""}" data-g="${v}">${t}</button>`).join("")}</span>`;
    const chips = `<span class="tsw" id="co-axes">${list.map(a => `<button class="ui${a.id === axisId ? " on" : ""}" data-a="${esc(a.id)}" title="${esc(a.name)}">${esc(a.pos_label)}↔${esc(a.neg_label)}${a.custom ? "（自定义）" : ""}</button>`).join("")}</span><button class="ui" id="co-ax-open" aria-expanded="${formOpen}">${formOpen ? "收起自定义维度" : "＋ 自定义维度"}</button>`;
    const att = summary(k).att, pos = CoMath.total(all.map(x => x.tags ? x.tags.pos : 0)), neg = CoMath.total(all.map(x => x.tags ? x.tags.neg : 0));
    const cell = a => !a || a.value === null ? `<span class="mut">样本不足（${a ? a.n : 0}）</span>` : `${sig(a.value)} <span class="mut">z ${a.z_history == null ? "—" : sig(a.z_history, 1)} · ${a.n} 条</span>`;
    const trio = t => t ? `${t.pos}/${t.neu}/${t.neg}` : "—";
    const place = x => { const ref = axis && x.refs.get(axis.id), rank = axis && x.ranks.get(axis.id); return `<td data-ref="median">${ref && ref.median !== null ? sig(ref.median) : "—"}</td><td data-ref="rank" class="mut">${rank ? rank + " / " + ref.n : "—"}</td>`; };
    const table = `<div class="scroll" style="max-height:360px"><table id="co-readings"><thead><tr><th>期</th><th>篇数</th><th>占全库</th><th>全部提及</th>${list.map(a => `<th>${esc(a.pos_label)}↔${esc(a.neg_label)}</th>`).join("")}${axis ? `<th>全部公司中位数</th><th>名次</th>` : ""}<th>手打标签 正/中/负</th><th>日报新闻 正/中/负</th></tr></thead><tbody>${all.map(x => `<tr data-p="${x.p}"><td><b>${x.p}</b></td><td>${x.n}</td><td>${x.share == null ? "—" : x.share + "%"}</td><td>${x.all}</td>${list.map(a => `<td data-a="${esc(a.id)}" style="white-space:nowrap">${cell(x.axes.get(a.id))}</td>`).join("")}${axis ? place(x) : ""}<td>${trio(x.tags)}</td><td>${trio(x.news)}</td></tr>`).join("")}</tbody></table></div>`;
    const lv = axis ? levelOf(k, axis.id) : null;
    const level = lv ? `<div class="co-level" id="co-level">长期水平：它自己 ${lv.periods} 个有读数的${u}平均 <b${tint(lv.own)}>${sig(lv.own)}</b>，同期全部公司的中位数平均 <b>${sig(lv.median)}</b>，相差 <b${tint(lv.gap)}>${sig(lv.gap)}</b>；其中 ${lv.above} 个${u}高于中位数。</div>` : "";
    const names = others(k).map((j, c) => `<span><i style="background:${otherColor(c)}"></i>${esc(ROWS[j].name)}</span>`).join("");
    const body = !rows.length ? '<div class="empty">这个范围内没有带日期的材料。</div>' : !axis ? `<div class="empty">本代结构没有语义维度，只给篇数与标签。</div>${table}` :
      `${totalOf(r, scope) < 20 ? `<div class="hint">这个范围内的材料少于 20 篇，读数不稳，只看篇数。</div>` : ""}${mainChart(k, rows, axis)}
       <div class="legend"><span><i style="background:${RED}"></i>${esc(axis.pos_label)}（线在 0 以上）</span><span><i style="background:${BLUE}"></i>${esc(axis.neg_label)}（线在 0 以下）</span>${showRef ? `<span><i style="background:${MUTE}"></i>全部公司的中位数（虚线）与中间一半的范围（灰带）</span>` : ""}${names}<span><i style="background:${GREY}"></i>当${u}篇数</span><span><i style="background:#2e6c55"></i>正面条数</span><span><i style="background:#e85d3f"></i>负面条数</span></div>
       ${level}${evidenceBox(k, axis, rows)}${compareBox(k, axis)}${correlatesBox(k, axis)}
       <details id="co-readings-box"><summary>逐${u}读数</summary>${table}</details>`;
    const side = rows.length && axis ? `<div class="co-side"><h3>其他维度（点一下换成主图）</h3>${list.filter(a => a.id !== axis.id).map(a => smallAxis(rows, a)).join("") || '<div class="mut">没有其他维度。</div>'}</div>` : "";
    return `<div class="box" id="co-trend"><h2>语义维度与关注度</h2>
      <div class="co-how"><b>读数由向量算出。</b>一条语义维度由两组锚句的向量定出方向（例如“乐观”与“悲观”），把一段文字的向量投影到这个方向上，扣掉来源基准、除以标准差，就是这段文字的读数；每${u}的读数是当${u}这些材料的平均。语气是其中一条维度。<b>取哪段文字，看范围：</b>“目录内”“以它为主题”的笔记整篇都在写这家公司，用整篇的向量；别处顺带提到它的笔记，只取提到它的那几句单独取向量，整篇的读数不算给它。${P ? (P.stats.pending ? `这一代还有 ${fmt(P.stats.pending)} 篇笔记的提及句没取到向量，下一次结构构建后补齐，届时带提及句的读数会有小幅变化。` : "") : "这一代结构还没有算出提及句的读数，范围只有前两种。"}</div>
      <div class="co-ctl">${sw}${gr}<span>关注度 <b>${att ? att.ratio + "×" : "—"}</b> <span class="mut">最近${GRAIN.span("两")}比之前${GRAIN.span("四")}，按全部提及</span></span><span class="mut" id="co-scope-stat">这个范围 ${fmt(totalOf(r, scope))} 篇，有读数的 ${fmt(withVec)} 条${windows ? `（其中提及句 ${fmt(windows)} 篇）` : ""}，日期不详 ${undatedOf(k, scope)} 篇不进任何一期</span></div>
      <div class="co-ctl"><span class="mut" style="font-size:.8rem">维度</span>${chips}</div>${axisForm()}
      <div class="co-split"><div>${body}</div>${side}</div>
      <div class="hint">浅色带是 95% 区间；放大的圆点 = 相对自身此前各期偏离超过 2 个标准差（此前至少 3 个有效期，每期不少于 5 条；历史很平时改用当期的标准误作尺子）。${pos + neg ? `手打标签累计 正面 ${pos}、负面 ${neg}，正面占比 ${Math.round(pos / (pos + neg) * 100)}%；` : ""}手打标签只数 positive 与 negative，neutral 多为模板默认值。日报新闻分组是定时任务的判断。统计覆盖最近 ${MONTHS.length} 个月。读数量的是这段文字的措辞往哪边偏，不是对这家公司的利好利空判断：一句话写“对手受到它的冲击”，措辞偏悲观，对它却未必是坏事。回读原文再下结论。</div></div>`;
  }
  async function runAxis() {
    const lines = t => t.split(/\n/).map(x => x.trim()).filter(Boolean), stat = $("co-ax-stat"), btn = $("co-ax-run");
    const spec = { name: $("co-ax-name").value.trim() || "自定义维度", pos_label: $("co-ax-posl").value.trim() || "正极", neg_label: $("co-ax-negl").value.trim() || "负极", pos: lines($("co-ax-pos").value), neg: lines($("co-ax-neg").value) };
    if (!spec.pos.length) { stat.textContent = "正极至少要一句锚句。"; return; }
    if (!spec.neg.length) spec.neg_label = "无";
    if (location.protocol === "file:") { stat.textContent = "自定义维度需要通过服务地址打开 Dashboard（/dashboard），本地文件无法请求服务。"; return; }
    if (!window.semanticAddAxis) { stat.textContent = "本代结构没有语义层，不能计算自定义维度。"; return; }
    stat.textContent = "计算中：取锚句向量并给全库打分…"; btn.disabled = true;
    try {
      const tok = new URLSearchParams(location.search).get("token");
      const res = await fetch("/dashboard/axis" + (tok ? "?token=" + encodeURIComponent(tok) : ""), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec) });
      const out = await res.json();
      if (!res.ok || out.status !== "ok") throw new Error(out.detail || out.error || ("HTTP " + res.status));
      if (out.built !== SM.built || out.notes !== PATHS.length) throw new Error("页面不是最新一代结构，请先刷新页面再算");
      const usable = P && out.passage && Array.isArray(out.passage.scores) && out.passage.scores.length === P.rows.reduce((t, row) => t + row.w.length, 0) ? out.passage : null;
      const id = "custom:" + spec.name; out.axis.id = id; window.semanticAddAxis(id, out.axis, out.scores, usable);
      const list = savedAxes().filter(a => a.name !== spec.name); list.push(spec); localStorage.setItem(AXES_KEY, JSON.stringify(list));
      axisId = id; selPeriod = null; formOpen = false; window.companyLastAxis = { id, covered: out.axis.covered, pole_cosine: out.axis.pole_cosine, passage: usable ? usable.pairs : 0 };
      rerender("co-trend", trendBox);
      const note = document.querySelector("#co-trend .co-how");
      if (note) note.insertAdjacentHTML("afterend", `<div class="hint" id="co-ax-done">已算出「${esc(spec.name)}」：全库 ${fmt(out.axis.covered)} 篇有分数${usable ? `，提及句 ${fmt(usable.pairs)} 篇有分数` : "；这一代结构没有提及句的向量，范围只能选“目录内”或“以它为主题”"}；两组锚句的余弦 ${out.axis.pole_cosine == null ? "—" : out.axis.pole_cosine}（越接近 1 两组越像，这条维度越不可靠）。</div>`);
    } catch (err) { stat.textContent = "没算成：" + err.message; btn.disabled = false; }
  }

  /* 概念热度：每月篇数按半衰期一个月衰减后累加，相当于 Tag Trend 模板的 30 天半衰期；标签换成归一后的概念，范围是全库里这家公司的材料 */
  function conceptBox(k) {
    const c = C.concepts[k];
    if (!c || !c.ids.length) return "";
    const months = MONTHS.slice(c.first, c.first + c.counts[0].length), show = Math.min(12, months.length), lab = months.slice(-show).map(m => CoMath.period(m, "month"));
    const items = c.ids.map((id, i) => { const arr = c.counts[i], heat = []; let h = 0; arr.forEach(v => { h = h * .5 + v; heat.push(h); }); const rec = CoMath.total(arr.slice(-2)), prv = CoMath.total(arr.slice(-6, -2));
      return { id, name: NM[id], type: c.types[i] || "", now: c.heat[i], heat: heat.slice(-show), counts: arr.slice(-show), year: CoMath.total(arr.slice(-12)), rec, prv, ratio: CoMath.rnd((rec / 2 + .5) / (prv / 4 + .5), 2) }; }).sort((a, b) => b.now - a.now || a.name.localeCompare(b.name));
    const types = [...new Set(items.map(x => x.type))], list = items.filter(x => typeFilter === "*" || x.type === typeFilter), drawn = list.slice(0, conceptCap);
    const W = 880, H = 250, L = 34, R = 12, T = 10, B = 24, mx = Math.max(1, ...drawn.filter(x => !hiddenConcepts.has(x.id)).flatMap(x => x.heat)), X = i => L + i * (W - L - R) / Math.max(1, show - 1), Y = v => T + (H - T - B) * (1 - v / mx);
    const lines = drawn.map((x, j) => hiddenConcepts.has(x.id) ? "" : `<path d="${x.heat.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join("")}" fill="none" stroke="${PAL[j % PAL.length]}" stroke-width="2"><title>${esc(x.name)}：当前热度 ${x.now}</title></path>` + x.heat.map((v, i) => `<circle cx="${X(i).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="2.6" fill="${PAL[j % PAL.length]}"><title>${esc(x.name)} · ${lab[i]}：热度 ${v.toFixed(2)}，当月 ${x.counts[i]} 篇</title></circle>`).join("")).join("");
    const grid = [0, .5, 1].map(f => `<line x1="${L}" y1="${Y(mx * f).toFixed(1)}" x2="${W - R}" y2="${Y(mx * f).toFixed(1)}" stroke="${GREY}" stroke-dasharray="${f ? "3 3" : ""}"/><text x="2" y="${(Y(mx * f) + 3).toFixed(1)}" font-size="10" fill="${MUTE}">${(mx * f).toFixed(f ? 1 : 0)}</text>`).join("");
    const ticks = lab.map((p, i) => i % 2 === (show - 1) % 2 ? `<text x="${X(i).toFixed(1)}" y="${H - 6}" font-size="10" text-anchor="middle" fill="${MUTE}">${p.slice(2)}</text>` : "").join("");
    const spark = x => { const m = Math.max(1, ...x.counts); return `<span class="t-bs" style="width:96px;display:inline-flex">${x.counts.map(v => `<i style="height:${Math.max(4, v / m * 100)}%" title="${v}"></i>`).join("")}</span>`; };
    const arrow = x => x.ratio >= 1.3 && x.rec >= 3 ? `<b style="color:${RED}">升</b>` : x.ratio <= .7 && x.prv >= 4 ? `<b style="color:${BLUE}">降</b>` : '<span class="mut">平</span>';
    const go2 = x => `<a data-concept="${x.id}">${esc(x.name)}</a>`;
    const themes = (C.themes[k] || []).map(t => { const pool = t[0] === "s" ? SM.subs : SM.roots, node = pool && pool[t[1]]; if (!node) return null; return { id: node.id, name: node.display_name || (node.concept_counts || []).slice(0, 3).map(x => x[0]).join(" · ") || node.id, n: t[2], rec: t[3], prv: t[4] }; }).filter(Boolean), tmx = Math.max(1, ...themes.map(t => t.n));
    return `<div class="box" id="co-concepts"><h2>概念与主题</h2>
      <div class="co-ctl"><span class="mut" style="font-size:.8rem">类型</span><span class="tsw" id="co-types"><button class="ui${typeFilter === "*" ? " on" : ""}" data-t="*">全部</button>${types.map(t => `<button class="ui${typeFilter === t ? " on" : ""}" data-t="${esc(t)}">${TYPE[t] || t}</button>`).join("")}</span>
        ${list.length > 10 ? `<button class="ui" id="co-more">${conceptCap > 10 ? "只画前 10 个" : `画前 ${Math.min(20, list.length)} 个`}</button>` : ""}<span class="mut" style="font-size:.8rem">范围：${SCOPE[c.scope] || c.scope}</span></div>
      <div class="co-split"><div>${drawn.length ? `<svg id="co-heat" viewBox="0 0 ${W} ${H}" style="display:block;width:100%;height:auto" role="img" aria-label="概念热度曲线">${grid}${lines}${ticks}</svg>
      <div class="legend" id="co-legend">${drawn.map((x, j) => `<span class="xchip${hiddenConcepts.has(x.id) ? " co-off" : ""}" data-c="${x.id}" title="点一下隐藏或显示这条线"><i style="background:${PAL[j % PAL.length]}"></i>${esc(x.name)}</span>`).join("")}</div>` : '<div class="empty">这个类型下没有概念。</div>'}</div>
        <div class="co-side"><h3>当前热度</h3>${list.slice(0, 14).map(x => `<div class="xbar" style="cursor:default"><div class="t"><i style="width:${(x.now / Math.max(1, list[0].now) * 100).toFixed(1)}%"></i><span>${esc(x.name)}</span></div><span class="cnt">${x.now}</span></div>`).join("")}</div></div>
      <h3>材料落在哪些语义簇（按正文向量分的主题）</h3>${themes.length ? `<div class="co-themes">${themes.map(t => `<div class="xbar" data-theme="${esc(t.id)}" title="点一下到语义地图看这个簇"><div class="t"><i style="width:${(t.n / tmx * 100).toFixed(1)}%"></i><span>${esc(t.name)}</span></div><span class="cnt">${t.n} 篇 · 近四季 ${t.rec} / 之前四季 ${t.prv}</span></div>`).join("")}</div>` : '<div class="empty">这些笔记没有向量。</div>'}
      <h3>热度表</h3><div class="scroll" style="max-height:380px"><table id="co-heat-table"><thead><tr><th>概念</th><th>类型</th><th>当前热度</th><th>近 12 个月篇数</th><th>近两月 / 之前四月</th><th>变化</th><th>逐月（旧 → 新）</th></tr></thead><tbody>${list.map(x => `<tr><td>${go2(x)}</td><td class="mut">${TYPE[x.type] || x.type}</td><td>${x.now}</td><td>${x.year}</td><td>${x.rec} / ${x.prv}</td><td>${arrow(x)}</td><td>${spark(x)}</td></tr>`).join("")}</tbody></table></div>
      <div class="hint">热度 = 每月篇数按半衰期一个月衰减后累加，概念来自笔记里的链接与标签。已排除公司自己的名字、情绪与流程标签、全库通用词和卖方名称。一起出现不等于业务关系，回正文核对。</div></div>`;
  }
  /* 语义相近却没有提到这家公司的笔记：只看向量近邻，不看链接与标签 */
  function nearbyBox(k) {
    if (!KNN.length) return "";
    const core = members(k, "core"), rows = CoMath.nearby(core, members(k, "all"), KNN, YM);
    if (!core.length) return "";
    const body = rows.length ? `<div class="scroll" style="max-height:340px"><table id="co-nearby-table"><thead><tr><th>相近票数</th><th>材料年月</th><th>笔记</th><th>最接近的一篇</th></tr></thead><tbody>${rows.slice(0, 15).map(([j, v, f]) => `<tr><td>${v}</td><td style="white-space:nowrap">${YM[j] ? CoMath.period(YM[j], "month") : "日期不详"}</td><td>${noteLink(j, titleOf(j))}<div class="mut" style="font-size:.72rem">${esc((PATHS[j] || "").split("/").slice(0, -1).slice(-3).join(" / "))}</div></td><td class="mut" style="font-size:.8rem">${noteLink(f, titleOf(f))}</td></tr>`).join("")}</tbody></table></div>` : '<div class="empty">没有找到：以它为主题的笔记，最相近的笔记都已经提到了它。</div>';
    return `<div class="box" id="co-nearby"><h2>语义相近却没有提到它的笔记</h2><div class="mut" style="font-size:.82rem;margin-bottom:.4rem">以它为主题且有向量的笔记 ${fmt(core.length)} 篇。每篇笔记按正文向量有 10 篇最相近的笔记；下面这些笔记被其中至少 2 篇列为相近，却没有链接、标签或标题提到这家公司，共 ${rows.length} 篇。</div>${body}
      <div class="hint">相近票数 = 有几篇以它为主题的笔记，把这篇列在自己最相近的 10 篇里。只看向量，没有看链接与标签。相近不等于在谈这家公司，读原文判断是否补链接。</div></div>`;
  }
  function peersBox(k) {
    const peers = ROWS[k].peers || [];
    if (!peers.length) return "";
    return `<div class="box" id="co-peers"><h2>常一起被讨论的公司</h2><div class="scroll" style="max-height:300px"><table><thead><tr><th>公司</th><th>共同出现强度</th><th>全部提及</th><th>关注度</th><th>语气</th><th>语气变化</th></tr></thead><tbody>${peers.map(([j, w]) => { const r = ROWS[j], s = summary(j), t = s.tone; return `<tr class="click" data-k="${j}"><td><a>${esc(r.name)}</a></td><td>${w}</td><td>${fmt(r.n[2])}</td><td>${s.att ? s.att.ratio + "×" : "—"}</td><td${tint(t && t.value)}>${t ? sig(t.value) : '<span class="mut">材料少</span>'}</td><td${tint(t && t.shift)}>${t && t.shift != null ? sig(t.shift) : "—"}</td></tr>`; }).join("")}</tbody></table></div>
      <div class="hint">按两家公司在同一篇笔记里出现的强度排序，同一行业略加权。关注度各家只和自己的过去比。语气读数各家单位相同，可以并排看；行业不同的公司措辞习惯不同，差距只作线索。</div></div>`;
  }
  function copyText(text, btn) {
    const label = btn.textContent, done = ok => { btn.textContent = ok ? "已复制" : "复制失败，请手动选取"; setTimeout(() => { btn.textContent = label; }, 1600); };
    const fallback = () => { const ta = document.createElement("textarea"); ta.value = text; ta.style.cssText = "position:fixed;opacity:0"; document.body.appendChild(ta); ta.select(); let ok = false; try { ok = document.execCommand("copy"); } catch (e) { ok = false; } ta.remove(); done(ok); };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(() => done(true), fallback); else fallback();
  }
  function renderDetail() {
    const k = openK, box = $("co-detail"), enough = ROWS[k].n[2] >= 20;
    box.innerHTML = headBox(k) + `<div class="grid g2">${recentBox(k)}${standingBox(k) || '<div class="box"><h2>常备材料</h2><div class="empty">公司目录里没有电话会、年报这类材料，也没有自产研究。</div></div>'}</div>` + readingBox(k) + homeBox(k) +
      (enough ? trendBox(k) + conceptBox(k) : '<div class="box"><div class="empty">全部材料少于 20 篇，不画语义维度走势与概念热度。</div></div>') + nearbyBox(k) + peersBox(k);
    $("co-back").onclick = closeDetail;
    const cp = $("co-copy"); if (cp) cp.onclick = () => copyText(cp.dataset.text, cp);
    bindTrend(); bindConcepts(); bindReading();
    box.querySelectorAll("#co-peers tr[data-k]").forEach(tr => tr.onclick = () => openCompany(+tr.dataset.k));
  }
  function addCompared(j) {
    const stat = $("co-cmp-stat");
    if (!(j >= 0) || j === openK) { if (stat) stat.textContent = "名册里没有这家公司。"; return; }
    if (compared.includes(j)) return;
    if (others(openK).length >= 5) { if (stat) stat.textContent = "最多叠 5 家。"; return; }
    compared.push(j); rerender("co-trend", trendBox);
  }
  function bindTrend() {
    const box = $("co-trend"); if (!box) return;
    box.querySelectorAll("#co-scope button").forEach(b => b.onclick = () => { scope = b.dataset.s; rerender("co-trend", trendBox); });
    box.querySelectorAll("#co-grain button").forEach(b => b.onclick = () => GRAIN.set(b.dataset.g));
    box.querySelectorAll("#co-axes button, .co-pick").forEach(b => b.onclick = () => { axisId = b.dataset.a; rerender("co-trend", trendBox); });
    box.querySelectorAll(".co-pt, .co-hit").forEach(c => c.onclick = () => { selPeriod = selPeriod === c.dataset.p ? null : c.dataset.p; rerender("co-trend", trendBox); });
    const ref = $("co-ref"); if (ref) ref.onchange = e => { showRef = e.target.checked; rerender("co-trend", trendBox); };
    const q = $("co-cmp-q"); if (q) { q.onchange = () => { if (q.value.trim()) addCompared(find(q.value)); }; q.onkeydown = e => { if (e.key === "Enter" && q.value.trim()) { e.preventDefault(); addCompared(find(q.value)); } }; }
    box.querySelectorAll(".co-cmp").forEach(el => el.onclick = () => { compared = compared.filter(j => j !== +el.dataset.k); rerender("co-trend", trendBox); });
    const pe = $("co-cmp-peers"); if (pe) pe.onclick = () => { pe.dataset.ks.split(",").forEach(j => { if (!compared.includes(+j) && others(openK).length < 5) compared.push(+j); }); rerender("co-trend", trendBox); };
    const cl = $("co-cmp-clear"); if (cl) cl.onclick = () => { compared = []; rerender("co-trend", trendBox); };
    const co = $("co-corr"); if (co) co.ontoggle = () => { if (co.open === corrOpen) return; corrOpen = co.open; rerender("co-trend", trendBox); };
    box.querySelectorAll("#co-corr a[data-add]").forEach(a => a.onclick = () => addCompared(+a.dataset.add));
    box.querySelectorAll("#co-corr a[data-concept]").forEach(a => a.onclick = () => { const i = +a.dataset.concept; if (EVO[i]) { go("evolution"); loadEvo(NM[i]); } else showConcept(i); });
    $("co-ax-open").onclick = () => { formOpen = !formOpen; rerender("co-trend", trendBox); };
    $("co-ax-run").onclick = runAxis;
    $("co-ax-saved").onchange = e => { const a = savedAxes()[+e.target.value]; if (!a) return; $("co-ax-name").value = a.name; $("co-ax-posl").value = a.pos_label || ""; $("co-ax-negl").value = a.neg_label || ""; $("co-ax-pos").value = a.pos.join("\n"); $("co-ax-neg").value = (a.neg || []).join("\n"); };
  }
  function bindConcepts() {
    const box = $("co-concepts"); if (!box) return;
    box.querySelectorAll("#co-types button").forEach(b => b.onclick = () => { typeFilter = b.dataset.t; hiddenConcepts = new Set(); rerender("co-concepts", conceptBox); });
    const more = $("co-more"); if (more) more.onclick = () => { conceptCap = conceptCap > 10 ? 10 : 20; rerender("co-concepts", conceptBox); };
    box.querySelectorAll("#co-legend [data-c]").forEach(el => el.onclick = () => { const id = +el.dataset.c; if (hiddenConcepts.has(id)) hiddenConcepts.delete(id); else hiddenConcepts.add(id); rerender("co-concepts", conceptBox); });
    box.querySelectorAll("a[data-concept]").forEach(a => a.onclick = () => { const i = +a.dataset.concept; if (EVO[i]) { go("evolution"); loadEvo(NM[i]); } else showConcept(i); });
    box.querySelectorAll("[data-theme]").forEach(el => el.onclick = () => { if (window.semanticOpen) window.semanticOpen(el.dataset.theme); });
  }
  function rerender(id, fn) {
    const old = $(id); if (!old) return;
    const tmp = document.createElement("div"); tmp.innerHTML = fn(openK);
    if (!tmp.firstElementChild) { old.remove(); return; }
    old.replaceWith(tmp.firstElementChild);
    if (id === "co-trend") { bindTrend(); loadSentences(); }
    if (id === "co-concepts") bindConcepts();
    if (id === "co-reading") bindReading();
  }
  /* opts.keep：沿用当前的范围与维度（从横向排行点进来时）；opts.period：打开后直接看这一期的依据 */
  function openCompany(k, opts = {}) {
    if (!(k >= 0 && k < ROWS.length)) return;
    openK = k; if (!opts.keep) scope = "core"; selPeriod = opts.period || null; formOpen = false; typeFilter = "*"; conceptCap = 10; hiddenConcepts = new Set(); compared = []; corrOpen = false;
    readMode = "aspect"; readAspect = null; readQuestion = ""; clearTimeout(readTimer);
    $("co-listview").style.display = "none"; $("co-detail").style.display = "";
    renderDetail(); loadSentences();
    if (opts.period && $("co-evidence")) $("co-evidence").scrollIntoView({ block: "center" }); else window.scrollTo({ top: 0 });
  }
  function closeDetail() { openK = null; $("co-detail").style.display = "none"; $("co-detail").innerHTML = ""; $("co-listview").style.display = ""; renderList(); }
  function find(name) { const q = String(name || "").trim().toLowerCase(); if (!q) return -1; let k = ROWS.findIndex(r => [r.name, r.ticker || "", ...(r.aliases || [])].some(a => a.toLowerCase() === q)); if (k < 0) k = ROWS.findIndex(r => r.name.toLowerCase().includes(q)); return k; }

  $("co-q").addEventListener("input", e => { st.q = e.target.value; renderList(); });
  $("co-q").addEventListener("keydown", e => { if (e.key !== "Enter") return; const rows = visible(); if (rows.length) openCompany(rows[0]); });
  [["co-tier", "tier"], ["co-sector", "sector"], ["co-group", "group"], ["co-basis", "basis"]].forEach(([id, key]) => { $(id).onchange = e => { st[key] = e.target.value; renderList(); }; });
  $("co-all").onchange = e => { st.all = e.target.checked; renderList(); };
  $("co-table").addEventListener("click", e => {
    const th = e.target.closest("th[data-s]"); if (th) { const k = th.dataset.s; if (st.sort === k) st.dir = -st.dir; else { st.sort = k; st.dir = k === "name" || k === "tier" || k === "sector" ? 1 : -1; } renderList(); return; }
    const tr = e.target.closest("tr[data-k]"); if (tr) openCompany(+tr.dataset.k);
  });
  GRAIN.on(() => { if (!inited) return; rk.period = null; if (openK === null) renderList(); else { selPeriod = null; renderDetail(); } });
  onShow.company = () => { if (!inited) { fillFilters(); inited = true; } if (openK === null) renderList(); };
  /* 供其他页面与检查脚本使用：companyOpen("Acme") 打开一家公司；companyState() 返回当前状态 */
  window.companyOpen = name => { const k = typeof name === "number" ? name : find(name); if (k < 0) return false; go("company"); requestAnimationFrame(() => { onShow.company(); openCompany(k); }); return true; };
  window.companyState = () => ({ open: openK === null ? null : ROWS[openK].name, scope, axis: axisId, period: selPeriod, grain: GRAIN.get(), sort: st.sort, dir: st.dir, listed: openK === null ? visible().length : null,
    reference: showRef, compared: openK === null ? [] : others(openK).map(j => ROWS[j].name), correlates: corrOpen, rank: { ...rk }, scopes: SCOPES.slice(),
    reading: { mode: readMode, aspect: readAspect, question: readQuestion, loaded: readCache.has(readKey()) ? (readCache.get(readKey()).status || readCache.get(readKey()).view || "error") : null } });
  /* 供检查脚本使用：companyRead("demand") 打开当前公司的一个侧面 */
  window.companyRead = id => { if (openK === null) return false; readMode = "aspect"; readAspect = id; rerender("co-reading", readingBox); loadReading(); return true; };
})();

/* ---------- 排行：一条语义维度上，哪些概念、簇、目录、笔记或日期最靠两端。读数口径与 MCP 的 rank、company、evolve 相同 ----------
   每篇笔记的读数 = (分数 − 全库均值) ÷ 全库标准差，用双精度从逐篇分数算；对象的读数 = 当期成员笔记读数的均值。 */
const RANK = (() => {
  const SM = D.semantic, $ = id => document.getElementById(id);
  const AXD = SM && SM.axes && SM.axes.status === "ok" && Array.isArray(SM.axes.axes) && Array.isArray(SM.axes.ym) ? SM.axes : null;
  const ok = !!(AXD && Array.isArray(SM.nodes) && Array.isArray(SM.paths) && AXD.ym.length === SM.nodes.length);
  const NN = ok ? SM.nodes : [], PATHS = ok ? SM.paths : [], TITLES = ok ? (SM.titles || []) : [], SRC = ok ? (SM.src_names || []) : [], YM = ok ? AXD.ym : [];
  const KIND = { concept: "概念", semantic: "语义簇", cluster: "链接簇", folder: "目录", note: "单篇笔记", day: "日", week: "周", month: "月" };
  const TIME = { day: "日", week: "周", month: "月" };
  const MIN_N = { concept: 10, semantic: 5, cluster: 5, folder: 5, note: 1, day: 1, week: 2, month: 3 };
  const SORTS = ["value", "bound", "change", "z"];
  const pad = v => String(v).padStart(2, "0");
  const base = p => (p || "").split("/").pop().replace(/\.md$/, "");

  /* 概念里的期别记号、单字、图片残留与泛词不参与排行；规则与审计页、MCP 相同 */
  const RE_PERIOD = /^(fy)?\p{Nd}{2,4}[ea]?$|^[1-4]q\p{Nd}{0,2}$|^\p{Nd}[qh]\p{Nd}{2}$|^q[1-4]$|^h[12]$|^\p{Nd}{1,2}月$|^20\p{Nd}{2}年?$|^第[一二三四]季度$/iu;
  const GENERIC = /^(Technology|Investment|Financials|Healthcare|Semiconductors?|Analysis|Summary|Software|Hardware|Industry|Market|Company|Research|Strategy|Overview|Business|Product|Growth|Revenue|Data|Model|Models|System|Platform|Service|Services|Cloud|Energy|Media|Consumer|Retail|Finance|Fintech|Innovation|InvestmentStrategy|InvestmentAnalysis|InvestmentResearch|MachineLearning|DeepLearning|人工智能|美国|中国|科技|投资|分析|Expert|U\.S|USA|US)$/iu;
  const NOISE = /[\/\\]|synopsis|^images?[_ ]|^A\p{Nd}_|未解决|_state$|_plan$|conflicted copy/iu;
  const isNoise = w => { const lw = w.toLowerCase().trim(); return [...lw].length <= 1 || RE_PERIOD.test(lw) || GENERIC.test(w) || NOISE.test(w) || lw.startsWith("pasted image") || lw.includes("img-") || /\.(png|jpg|jpeg)$/.test(lw); };
  let NOISY = null;
  const noisy = () => NOISY || (NOISY = Uint8Array.from(NM, w => isNoise(String(w)) ? 1 : 0));

  /* 期：季或月取材料年月（文件名或 frontmatter）；日从文件名里第一个合法的八位日期解析，且年月要与材料年月一致；周从周一起算（ISO 周） */
  const now = new Date(), TODAY_YM = now.getFullYear() * 100 + now.getMonth() + 1, TODAY = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  const pkey = (ym, win) => { if (!ym) return ""; const y = Math.floor(ym / 100), m = ym % 100; if (y < 2000 || y > 2100 || m < 1 || m > 12) return ""; return CoMath.period(ym, win); };
  const prevPeriod = (k, win) => { if (win === "quarter") { const y = +k.slice(0, 4), q = +k.slice(5); return q > 1 ? `${y}Q${q - 1}` : `${y - 1}Q4`; } const y = +k.slice(0, 4), m = +k.slice(5, 7); return m > 1 ? `${y}-${pad(m - 1)}` : `${y - 1}-12`; };
  const winOf = k => /^\d{4}Q[1-4]$/.test(k) ? "quarter" : /^\d{4}-(0[1-9]|1[0-2])$/.test(k) ? "month" : null;
  const ymSpan = k => { const w = winOf(k); if (w === "quarter") { const y = +k.slice(0, 4), q = +k.slice(5); return [y * 100 + q * 3 - 2, y * 100 + q * 3]; } if (w === "month") { const v = +k.slice(0, 4) * 100 + +k.slice(5, 7); return [v, v]; } return null; };
  const PER = {};
  function periodsOf(win) {
    if (PER[win]) return PER[win];
    const set = new Set(); for (let i = 0; i < NN.length; i++) { const k = pkey(YM[i], win); if (k) set.add(k); }
    const keys = [...set].sort(), idx = new Map(keys.map((k, j) => [k, j])), pIdx = new Int32Array(NN.length);
    for (let i = 0; i < NN.length; i++) { const k = pkey(YM[i], win); pIdx[i] = k ? idx.get(k) : -1; }
    return (PER[win] = { keys, idx, pIdx });
  }
  const DAY_RE = /(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)/g;
  let DAYS = null;
  function days() {
    if (DAYS) return DAYS;
    DAYS = new Array(NN.length).fill("");
    for (let i = 0; i < NN.length; i++) {
      const name = (PATHS[i] || "").split("/").pop(); let m; DAY_RE.lastIndex = 0;
      while ((m = DAY_RE.exec(name))) {
        const y = +m[1], mo = +m[2], d = +m[3];
        if (new Date(Date.UTC(y, mo - 1, d)).getUTCDate() !== d) continue;          // 2026-02-30 之类不是合法日期，看下一个
        if (y * 100 + mo === YM[i]) DAYS[i] = `${m[1]}-${m[2]}-${m[3]}`;
        break;
      }
    }
    return DAYS;
  }
  const dayNum = s => Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10)) / 864e5;
  const dayStr = n => { const t = new Date(n * 864e5); return `${t.getUTCFullYear()}-${pad(t.getUTCMonth() + 1)}-${pad(t.getUTCDate())}`; };
  function weekOf(s) {
    const n = dayNum(s), mon = n - (new Date(n * 864e5).getUTCDay() + 6) % 7, thu = mon + 3, wy = new Date(thu * 864e5).getUTCFullYear();
    const w = Math.floor((thu - Date.UTC(wy, 0, 1) / 864e5) / 7) + 1;
    return { key: `${wy}-W${pad(w)}`, mon, label: `${wy}-W${pad(w)}（${dayStr(mon).slice(5)} ~ ${dayStr(mon + 6).slice(5)}）` };
  }

  /* 语义维度：内置的几条加上现算出来的自定义维度（语义地图页、公司页或本页算出后都登记在 window.semanticAxes） */
  function axisList() {
    if (!ok) return [];
    const out = AXD.axes.filter(a => AXD.scores && AXD.scores[a.id]).map(a => ({ id: a.id, name: a.name, pos_label: a.pos_label, neg_label: a.neg_label, custom: false }));
    if (window.semanticAxes) for (const [id, a] of window.semanticAxes) if (id.startsWith("custom:") && a.raw) out.push({ id, name: a.meta.name, pos_label: a.meta.pos_label, neg_label: a.meta.neg_label, custom: true });
    return out;
  }
  const zCache = new Map();
  function zOf(id) {
    if (!ok || !id) return null;
    let meta = null, raw = null;
    if (id.startsWith("custom:")) { const a = window.semanticAxes && window.semanticAxes.get(id); if (a) { meta = a.meta; raw = a.raw; } }
    else { meta = AXD.axes.find(a => a.id === id) || null; raw = AXD.scores ? AXD.scores[id] : null; }
    if (!meta || !raw) return null;
    const hit = zCache.get(id); if (hit && hit.raw === raw) return hit;
    const z = new Float64Array(NN.length), mean = meta.mean != null ? meta.mean : 0, sd = meta.std || 1;   // 排行用绝对位置：不扣来源基准，只减全库均值
    for (let i = 0; i < NN.length; i++) {
      const v = raw[i]; if (v == null) { z[i] = NaN; continue; }
      z[i] = (v / 10000 - mean) / sd;
    }
    const out = { raw, meta, z }; zCache.set(id, out); return out;
  }

  /* 簇的成员：语义大簇与子簇按每篇笔记的归属；链接簇按每篇笔记所属的主链接簇（叶子），大簇 = 其下各叶子的并集 */
  let G = null;
  function groups() {
    if (G) return G;
    const R = SM.roots || [], S = SM.subs || [], LI = SM.link_ids || [], LN = SM.link_names || [];
    const rootM = R.map(() => []), subM = S.map(() => []), leafM = LI.map(() => []);
    for (let i = 0; i < NN.length; i++) { const n = NN[i]; if (n[2] >= 0 && n[2] < R.length) rootM[n[2]].push(i); if (n[3] >= 0 && n[3] < S.length) subM[n[3]].push(i); if (n[6] >= 0 && n[6] < LI.length) leafM[n[6]].push(i); }
    const sname = c => c.display_name || (c.concept_counts || []).slice(0, 2).map(x => x[0]).join(" / ") || c.id;
    const sem = new Map(), link = new Map(), kids = new Map();
    R.forEach((c, k) => sem.set(c.id, { id: c.id, name: sname(c), level: 1, members: rootM[k] }));
    S.forEach((c, k) => sem.set(c.id, { id: c.id, name: sname(c), level: 2, members: subM[k] }));
    LI.forEach((id, k) => { const node = hierarchyById.get(id); link.set(id, { id, name: LN[k] || id, label: node ? hierarchyName(node) : "", level: id.includes("/") ? 2 : 1, members: leafM[k] });
      if (id.includes("/")) { const r = id.split("/")[0]; (kids.get(r) || kids.set(r, []).get(r)).push(k); } });
    for (const [r, ks] of kids) { if (link.has(r)) continue; const node = hierarchyById.get(r); link.set(r, { id: r, name: node ? hierarchyName(node) : r, label: "", level: 1, members: ks.flatMap(k => leafM[k]).sort((a, b) => a - b) }); }
    return (G = { sem, link });
  }

  /* 范围：目录前缀（多个取并集）与语义簇或链接簇（多个取并集）同时给时取交集；可排除来源；可限定起止期 */
  function scopeOf(spec) {
    const g = groups(), folders = [], clusters = [];
    const list = spec.within == null ? [] : Array.isArray(spec.within) ? spec.within : typeof spec.within === "object" ? [].concat(spec.within.folders || [], spec.within.cluster || []) : String(spec.within).split(/[;；\n]/);
    for (let w of list) { w = String(w).trim().replace(/\/+$/, ""); if (!w) continue; (g.sem.has(w) || g.link.has(w) ? clusters : folders).push(w); }
    const ex = new Set(spec.excludeSources || []), exK = new Set(SRC.map((s, k) => ex.has(s) ? k : -1).filter(k => k >= 0));
    let inCl = null;
    if (clusters.length) { inCl = new Uint8Array(NN.length); for (const c of clusters) for (const i of (g.sem.get(c) || g.link.get(c)).members) inCl[i] = 1; }
    const fs = spec.from ? ymSpan(String(spec.from)) : null, ts = spec.to ? ymSpan(String(spec.to)) : null, lo = fs ? fs[0] : 0, hi = ts ? ts[1] : 0;
    const mask = new Uint8Array(NN.length); let count = 0;
    for (let i = 0; i < NN.length; i++) {
      if (exK.has(NN[i][4]) || (inCl && !inCl[i])) continue;
      if (folders.length && !folders.some(f => PATHS[i].startsWith(f + "/"))) continue;
      if ((lo || hi) && (!YM[i] || (lo && YM[i] < lo) || (hi && YM[i] > hi))) continue;
      mask[i] = 1; count++;
    }
    return { mask, count, folders, clusters };
  }

  function objectsOf(kind, sc, depth) {
    const m = sc.mask, keep = arr => { const out = []; for (const i of arr) if (m[i]) out.push(i); return out; }, g = groups();
    if (kind === "concept") { const bad = noisy(), out = []; for (let k = 0; k < N; k++) { if (bad[k]) continue; const mem = keep(XIDX.notesOf(k)); if (mem.length) out.push({ ids: [k], name: NM[k], members: mem }); } return out; }
    if (kind === "semantic" || kind === "cluster") return [...(kind === "semantic" ? g.sem : g.link).values()].map(o => ({ ids: [o.id], name: o.name, label: o.label || "", level: o.level, members: keep(o.members) })).filter(o => o.members.length);
    if (kind === "note") { const out = []; for (let i = 0; i < NN.length; i++) if (m[i]) out.push({ ids: [i], name: TITLES[i] || base(PATHS[i]), path: PATHS[i], members: [i] }); return out; }
    if (kind === "folder") {
      const by = new Map();
      for (let i = 0; i < NN.length; i++) {
        if (!m[i]) continue;
        const p = PATHS[i]; let key;
        if (sc.folders.length) { const f = sc.folders.filter(f => p.startsWith(f + "/")).sort((a, b) => b.length - a.length)[0], dirs = p.slice(f.length + 1).split("/").slice(0, -1); key = dirs.length ? f + "/" + dirs.slice(0, depth).join("/") : f; }
        else { const dirs = p.split("/").slice(0, -1); key = dirs.length ? dirs.slice(0, depth).join("/") : "根目录"; }
        (by.get(key) || by.set(key, []).get(key)).push(i);
      }
      return [...by].map(([k, mem]) => ({ ids: [k], name: k, members: mem }));
    }
    return [];
  }
  const stat = x => { const n = x[0], m = x[1] / n; if (n < 2) return { m, se: 0, lo: null, hi: null }; const v = Math.max(0, (x[2] - n * m * m) / (n - 1)), se = Math.sqrt(v / n); return { m, se, lo: m - 1.96 * se, hi: m + 1.96 * se }; };
  function zHist(hist, m, se) {           // 相对自身历史：此前至少 3 个有读数的期；分母取此前各期的标准差与当期标准误中较大的一个
    if (hist.length < 3) return null;
    const mu = hist.reduce((a, b) => a + b, 0) / hist.length, sd = Math.sqrt(hist.reduce((a, b) => a + (b - mu) * (b - mu), 0) / hist.length), spread = sd > se ? sd : se;
    return spread > 1e-9 ? (m - mu) / spread : null;
  }
  const acc = (x, v) => { x[0]++; x[1] += v; x[2] += v * v; };

  /* 纯计算，可在控制台调用：rankObjects({kind:"concept", axisId:"certainty", period:"2026Q3", window:"quarter", minN:10, limit:10})
     kind：concept / semantic / cluster / folder / note / day / week / month；period：期标识、"all" 或不给（最近一个已结束、有读数的对象不少于 2×limit 的期）；
     within：目录前缀或簇引用（字符串、数组或 {folders, cluster}）；sort：value / bound / change / z；excludeSources：来源名数组；depth：目录层数；from / to：起止期；raw：true 时不取整 */
  function rankObjects(spec = {}) {
    if (!ok) return { error: "本代结构没有语义维度" };
    const kind = KIND[spec.kind] ? spec.kind : "concept", time = !!TIME[kind];
    const axisId = spec.axisId || "certainty", ax = zOf(axisId);
    if (!ax) return { error: `没有这条维度：${axisId}` };
    const sort = SORTS.includes(spec.sort) ? spec.sort : "value";
    const limit = Math.max(1, Math.min(50, Math.floor(+spec.limit) || 10)), minN = Math.max(1, Math.floor(+spec.minN) || MIN_N[kind]);
    const r3 = v => v == null ? null : spec.raw ? v : CoMath.rnd(v, 3), r2 = v => v == null ? null : spec.raw ? v : CoMath.rnd(v, 2);
    const per = spec.period == null || spec.period === "" ? null : String(spec.period);
    let win = spec.window === "month" || spec.window === "quarter" ? spec.window : null;
    if (!time && per && per !== "all") { const w = winOf(per); if (!w) return { error: `期的写法不对：${per}（季写 2026Q3，月写 2026-09）` }; if (win && win !== w) return { error: `期 ${per} 与时间粒度 ${win} 不一致` }; win = w; }
    win = win || GRAIN.get();
    const sc = scopeOf(spec), z = ax.z, items = [];
    let target = null, inProgress = false, previousPeriod = null, memberOf = null;
    if (!time) {
      const P = periodsOf(win), cur = pkey(TODAY_YM, win);
      const depth = Math.max(1, Math.floor(+spec.depth) || (sc.folders.length ? 1 : 2));
      const objs = objectsOf(kind, sc, depth).filter(o => o.members.length >= minN);
      for (const o of objs) { const c = new Map(), all = [0, 0, 0]; for (const i of o.members) { const v = z[i]; if (Number.isNaN(v)) continue; acc(all, v); const p = P.pIdx[i]; if (p < 0) continue; let x = c.get(p); if (!x) c.set(p, x = [0, 0, 0]); acc(x, v); } o.cells = c; o.all = all; }
      if (per === "all") target = "all";
      else if (per) target = per;
      else {
        const cnt = new Map(); for (const o of objs) for (const [p, x] of o.cells) if (x[0] >= minN) cnt.set(p, (cnt.get(p) || 0) + 1);
        let pick = null, latest = null;
        for (let p = P.keys.length - 1; p >= 0; p--) { const c = cnt.get(p) || 0; if (!c) continue; if (latest === null) latest = p; if (P.keys[p] < cur && c >= 2 * limit) { pick = p; break; } }
        target = pick !== null ? P.keys[pick] : latest !== null ? P.keys[latest] : null;
      }
      const ti = target && target !== "all" ? P.idx.get(target) : undefined;
      if (target && target !== "all") { inProgress = target === cur; previousPeriod = prevPeriod(target, win); }
      const pi = previousPeriod ? P.idx.get(previousPeriod) : undefined;
      if (target) for (const o of objs) {
        const x = target === "all" ? o.all : ti === undefined ? null : o.cells.get(ti);
        if (!x || x[0] < minN) continue;
        const s = stat(x); let previous = null, zh = null;
        if (target !== "all") {
          const px = pi === undefined ? null : o.cells.get(pi); if (px && px[0] >= minN) previous = px[1] / px[0];
          const hist = []; for (const [p, y] of [...o.cells].sort((a, b) => a[0] - b[0])) { if (p >= ti) break; if (y[0] >= minN) hist.push(y[1] / y[0]); }
          zh = zHist(hist, s.m, s.se);
        }
        items.push({ o, n: x[0], value: s.m, lo: s.lo, hi: s.hi, previous, change: previous == null ? null : s.m - previous, z_history: zh });
      }
      memberOf = it => target === "all" ? it.o.members : it.o.members.filter(i => P.pIdx[i] === ti);
    } else {
      const DY = kind === "month" ? null : days(), by = new Map(), info = new Map();
      for (let i = 0; i < NN.length; i++) {
        if (!sc.mask[i]) continue;
        let key;
        if (kind === "month") { key = pkey(YM[i], "month"); if (key && !info.has(key)) info.set(key, { label: key, prev: prevPeriod(key, "month"), now: key === pkey(TODAY_YM, "month") }); }
        else if (DY[i]) { if (kind === "day") { key = DY[i]; if (!info.has(key)) info.set(key, { label: key, prev: dayStr(dayNum(key) - 1), now: key === TODAY }); } else { const w = weekOf(DY[i]); key = w.key; if (!info.has(key)) info.set(key, { label: w.label, prev: weekOf(dayStr(w.mon - 7)).key, now: TODAY >= dayStr(w.mon) && TODAY <= dayStr(w.mon + 6) }); } }
        if (key) (by.get(key) || by.set(key, []).get(key)).push(i);
      }
      const vals = new Map(), hist = [];
      for (const key of [...by.keys()].sort()) {
        const mem = by.get(key), x = [0, 0, 0]; for (const i of mem) if (!Number.isNaN(z[i])) acc(x, z[i]);
        if (mem.length < minN || x[0] < minN) continue;
        const s = stat(x), f = info.get(key), pv = vals.has(f.prev) ? vals.get(f.prev) : null;
        items.push({ o: { ids: [key], name: f.label, members: mem }, n: x[0], value: s.m, lo: s.lo, hi: s.hi, previous: pv, change: pv == null ? null : s.m - pv, z_history: zHist(hist, s.m, s.se), now: f.now });
        vals.set(key, s.m); hist.push(s.m);
      }
      memberOf = it => it.o.members;
    }
    const keyOf = { value: it => it.value, bound: it => it.value, change: it => it.change, z: it => it.z_history }[sort];
    const merged = [], seen = new Map();          // 成员笔记完全相同的对象合成一行
    for (const it of items) {
      if (keyOf(it) == null) continue;
      const sig = it.o.members.join(","), j = seen.get(sig);
      if (j !== undefined) { merged[j].names.push(it.o.name); merged[j].ids.push(...it.o.ids); continue; }
      seen.set(sig, merged.length); merged.push({ ...it, names: [it.o.name], ids: it.o.ids.slice() });
    }
    let highest, lowest;
    if (sort === "bound") {
      const lo = it => it.lo == null ? it.value : it.lo, hi = it => it.hi == null ? it.value : it.hi;
      highest = merged.slice().sort((a, b) => lo(b) - lo(a)).slice(0, limit); lowest = merged.slice().sort((a, b) => hi(a) - hi(b)).slice(0, limit);
    } else { const s = merged.slice().sort((a, b) => keyOf(b) - keyOf(a)); highest = s.slice(0, limit); lowest = s.slice().reverse().slice(0, limit); }
    const ordered = merged.map(sort === "bound" ? (it => it.value) : keyOf).sort((a, b) => a - b), q = p => ordered.length ? r3(CoMath.quantile(ordered, p)) : null;
    const mix = it => { const c = new Map(); for (const i of memberOf(it)) { if (Number.isNaN(z[i])) continue; const s = SRC[NN[i][4]] || "未识别"; c.set(s, (c.get(s) || 0) + 1); } return [...c].sort((a, b) => b[1] - a[1]).slice(0, 2).map(([s, v]) => s + v).join("/"); };
    const row = (it, rank) => ({ rank, ids: it.ids, name: it.names.join("＝"), label: it.o.label || "", level: it.o.level || null, path: it.o.path || null, value: r3(it.value), lo: r3(it.lo), hi: r3(it.hi), n: it.n,
      sources: mix(it), previous: r3(it.previous), change: r3(it.change), z_history: r2(it.z_history), inProgress: time ? !!it.now : inProgress, members: it.o.members.length });
    const meta = ax.meta;
    return { kind, axis: { id: axisId, name: meta.name, pos_label: meta.pos_label, neg_label: meta.neg_label }, window: time ? kind : win, period: time ? null : target, inProgress: time ? false : inProgress,
      previousPeriod: time ? null : previousPeriod, sort, minN, limit, scopeNotes: sc.count, within: sc.folders.concat(sc.clusters), objects: merged.length, median: q(.5), p25: q(.25), p75: q(.75),
      highest: highest.map((it, j) => row(it, j + 1)), lowest: lowest.map((it, j) => row(it, merged.length - j)) };
  }

  /* ---------- 页面 ---------- */
  let inited = false, last = null;
  const sigf = (v, d = 2) => v == null ? "—" : (v >= 0 ? "+" : "") + v.toFixed(d);
  const tint = v => v == null ? "" : ` style="color:${v >= 0 ? "#a63825" : "#315d86"}"`;
  const vault = () => localStorage.getItem("metalayer.vault") || "";
  const obs = p => `obsidian://open?vault=${encodeURIComponent(vault())}&file=${encodeURIComponent(p.replace(/\.md$/, ""))}`;
  const saved = () => { try { return JSON.parse(localStorage.getItem("metalayer.axes") || "[]"); } catch (e) { return []; } };
  /* 对象、维度、排序是一排按钮（与公司页排行、时间粒度同一种开关），当前选中的那个带 on */
  const pickOf = id => { const b = $(id).querySelector("button.on[data-v]"); return b ? b.dataset.v : ""; };
  const setPick = (id, v) => $(id).querySelectorAll("button[data-v]").forEach(b => b.classList.toggle("on", b.dataset.v === v));
  function fillAxes(pick) {
    const el = $("rk-axis"), list = axisList(), have = pickOf("rk-axis"), want = pick || have || "certainty";
    const v = list.some(a => a.id === want) ? want : list.some(a => a.id === "certainty") ? "certainty" : (list[0] || {}).id || "";
    el.innerHTML = list.map(a => `<button class="ui${a.id === v ? " on" : ""}" data-v="${esc(a.id)}" title="${esc(a.name)}">${esc(a.pos_label)} ↔ ${esc(a.neg_label)}${a.custom ? "（自定义）" : ""}</button>`).join("");
  }
  function fillPeriods() {
    const win = GRAIN.get(), P = periodsOf(win), cur = pkey(TODAY_YM, win), u = GRAIN.unit(), el = $("rk-period"), keep = el.value;
    el.innerHTML = `<option value="">最近一个已结束的${u}</option><option value="all">全部时期</option>` + P.keys.slice().reverse().map(k => `<option value="${k}">${k}${k === cur ? "（进行中）" : ""}</option>`).join("");
    el.value = keep === "all" || P.idx.has(keep) ? keep : "";
    for (const id of ["rk-from", "rk-to"]) { const s = $(id), v = s.value; s.innerHTML = `<option value="">不限</option>` + P.keys.map(k => `<option value="${k}">${k}</option>`).join(""); s.value = P.idx.has(v) ? v : ""; }
  }
  function fillSaved() { const list = saved(); $("rk-cx-saved").innerHTML = list.length ? list.map((a, k) => `<option value="${k}">${esc(a.name)}</option>`).join("") : `<option value="">（还没有保存过的锚句）</option>`; }
  function syncKind() {
    const kind = pickOf("rk-kind"), time = !!TIME[kind];
    $("rk-minn").placeholder = String(MIN_N[kind]);
    $("rk-depth-l").style.display = kind === "folder" ? "" : "none";
    $("rk-depth").placeholder = $("rk-within").value.trim() ? "1" : "2";
    $("rk-period").disabled = time; $("rk-period").title = time ? `按${TIME[kind]}排行时，每一${TIME[kind]}就是一个对象，不再选期` : "";
  }
  function init() {
    inited = true;
    const g = groups(), R = SM.roots || [], S = SM.subs || [];
    $("rk-wcl").innerHTML = `<option value="">不限</option><optgroup label="语义大簇">${[...R].sort((a, b) => b.size - a.size).map(c => `<option value="${esc(c.id)}">${esc(g.sem.get(c.id).name)}（${c.size}）</option>`).join("")}</optgroup>`
      + `<optgroup label="语义子簇">${[...S].sort((a, b) => b.size - a.size).map(c => `<option value="${esc(c.id)}">${esc(g.sem.get(c.id).name)}（${c.size}）</option>`).join("")}</optgroup>`
      + `<optgroup label="链接簇">${[...g.link.values()].sort((a, b) => b.members.length - a.members.length).map(c => `<option value="${esc(c.id)}">${esc(c.label || c.name)}（${c.members.length}）</option>`).join("")}</optgroup>`;
    const dirs = new Map(); for (const p of PATHS) { const parts = p.split("/").slice(0, -1); for (let d = 1; d <= Math.min(4, parts.length); d++) { const k = parts.slice(0, d).join("/"); dirs.set(k, (dirs.get(k) || 0) + 1); } }
    $("rk-dirs").innerHTML = [...dirs].filter(x => x[1] >= 5).sort((a, b) => b[1] - a[1]).slice(0, 600).sort((a, b) => a[0] < b[0] ? -1 : 1).map(([k, v]) => `<option value="${esc(k)}">${v} 篇</option>`).join("");
    $("rk-src").innerHTML = `<span class="mut">排除来源</span>` + SRC.map(s => `<label><input type="checkbox" value="${esc(s)}"> ${esc(s)}</label>`).join("");
    fillAxes("certainty"); fillPeriods(); fillSaved(); syncKind();
    for (const id of ["rk-period", "rk-wcl", "rk-from", "rk-to", "rk-minn", "rk-limit", "rk-depth"]) $(id).onchange = run;
    for (const id of ["rk-kind", "rk-axis", "rk-sort"]) $(id).onclick = e => { const b = e.target.closest("button[data-v]"); if (!b) return; setPick(id, b.dataset.v); if (id === "rk-kind") syncKind(); run(); };
    $("rk-src").onchange = run;
    $("rk-run").onclick = run;
    for (const id of ["rk-within", "rk-minn", "rk-limit", "rk-depth"]) $(id).addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); syncKind(); run(); } });
    $("rk-cx-run").onclick = runCustom;
    $("rk-cx-new").onclick = () => { go("semantic"); requestAnimationFrame(() => { const flat = document.querySelector('#sview button[data-v="flat"]'); if (flat && !flat.classList.contains("on")) flat.click(); const d = $("scustom"); if (d) { d.open = true; d.scrollIntoView({ block: "start" }); } }); };
  }
  function readSpec() {
    const kind = pickOf("rk-kind"), within = $("rk-within").value.split(/[;；]/).map(s => s.trim()).filter(Boolean), cl = $("rk-wcl").value;
    if (cl) within.push(cl);
    return { kind, axisId: pickOf("rk-axis"), period: TIME[kind] ? null : ($("rk-period").value || null), window: GRAIN.get(), within, sort: pickOf("rk-sort"),
      minN: +$("rk-minn").value || null, limit: +$("rk-limit").value || 10, excludeSources: [...document.querySelectorAll("#rk-src input:checked")].map(x => x.value),
      depth: +$("rk-depth").value || null, from: $("rk-from").value || null, to: $("rk-to").value || null };
  }
  function run() {
    if (!ok) return;
    const spec = readSpec(), t0 = performance.now(), res = rankObjects({ ...spec, raw: true }), ms = Math.round(performance.now() - t0);      // 表格从不取整的读数直接保留两位，不经过三位小数再取一次
    last = { spec, res }; render(res);
    $("rk-stat").textContent = res.error ? "" : `范围内 ${fmt(res.scopeNotes)} 篇笔记，${fmt(res.objects)} 个对象有读数 · ${ms} ms`;
  }
  function render(res) {
    const out = $("rk-out");
    if (res.error) { out.innerHTML = `<div class="box"><div class="empty">${esc(res.error)}</div></div>`; return; }
    const time = !!TIME[res.kind], u = time ? TIME[res.kind] : res.window === "month" ? "月" : "季", a = res.axis, pos = esc(a.pos_label), neg = esc(a.neg_label);
    const title = { value: [`最偏「${pos}」`, `最偏「${neg}」`], bound: [`最偏「${pos}」（按区间下界）`, `最偏「${neg}」（按区间上界）`], change: [`较上一${u}升得最多`, `较上一${u}降得最多`], z: ["高于自身历史最多", "低于自身历史最多"] }[res.sort];
    const what = { value: "读数", bound: "读数", change: `较上一${u}的变化`, z: "相对自身历史的 z" }[res.sort];
    const name = r => {
      if (res.kind === "concept") return `<a data-go="${r.ids[0]}">${esc(r.name)}</a>`;
      if (res.kind === "semantic") return `<a data-sem="${esc(r.ids[0])}">${esc(r.name)}</a> <span class="chip soft">${r.level === 1 ? "大簇" : "子簇"}</span>`;
      if (res.kind === "cluster") return `<a data-link="${esc(r.ids[0])}">${esc(r.label || r.name)}</a> <span class="chip soft">${r.level === 1 ? "大簇" : "子簇"}</span>${r.label ? `<div class="mut" style="font-size:.72rem">${esc(r.name)}</div>` : ""}`;
      if (res.kind === "note") return `<a href="${obs(r.path)}" title="${esc(r.path)}">${esc(r.name)}</a><div class="mut" style="font-size:.72rem">${esc(r.path.split("/").slice(0, -1).join("/"))}</div>`;
      return `<b>${esc(r.name)}</b>${r.inProgress ? ' <span class="mut">进行中</span>' : ""}`;
    };
    const head = `<thead><tr><th>名次</th><th>${time ? TIME[res.kind] : KIND[res.kind]}</th><th>读数</th><th>95% 区间</th><th>篇数</th><th>来源构成</th><th>较上一${u}</th><th>相对自身历史 z</th></tr></thead>`;
    const line = r => `<tr${res.kind === "concept" || res.kind === "semantic" || res.kind === "cluster" ? ' class="click"' : ""}><td class="num">${r.rank}</td><td>${name(r)}</td><td class="num"${tint(r.value)}>${sigf(r.value)}</td><td class="num mut">${r.lo == null ? "—" : `${sigf(r.lo)} ~ ${sigf(r.hi)}`}</td><td class="num">${fmt(r.n)}</td><td class="mut" style="font-size:.76rem">${esc(r.sources)}</td><td class="num"${tint(r.change)} title="${r.previous == null ? "上一期没有读数" : "上一期 " + sigf(r.previous)}">${sigf(r.change)}</td><td class="num">${sigf(r.z_history, 1)}</td></tr>`;
    const tbl = (t, rows) => `<div><h3>${t}</h3>${rows.length ? `<div class="scroll"><table>${head}<tbody>${rows.map(line).join("")}</tbody></table></div>` : '<div class="empty">没有对象。</div>'}</div>`;
    const where = res.within.length ? `范围 ${res.within.map(esc).join("、")}` : "全库";
    const periodText = time ? "" : res.period === "all" ? " · 全部时期" : res.period ? ` · ${res.period}${res.inProgress ? "（进行中）" : ""}` : " · 没有可用的期";
    const overlap = res.objects < 2 * res.limit && res.objects > 0 ? `有读数的对象不到 ${2 * res.limit} 个，两边会有重复。` : "";
    const empty = !res.scopeNotes ? `<div class="empty">范围内没有笔记：目录前缀从库根写起，如 Journal 或 Companies；同时选了簇时取两者的交集。</div>` : !res.objects ? `<div class="empty">${res.sort === "change" || res.sort === "z" ? (res.period === "all" ? "全部时期没有上一期，也没有自身历史，换成按读数排。" : `这一期没有对象同时满足门槛和${res.sort === "change" ? "上一期也有读数" : "此前至少 3 个有读数的期"}。`) : "这个范围与期里没有对象达到门槛：调低每期篇数，或换一期。"}</div>` : "";
    out.innerHTML = `<div class="box"><h2>${pos} ↔ ${neg} · ${time ? "按" + TIME[res.kind] : KIND[res.kind]}${periodText}</h2>
      <div class="mut" style="font-size:.84rem">${where} · 每${time ? TIME[res.kind] : "期"}至少 ${res.minN} 篇有读数的笔记 · 有读数的对象 ${fmt(res.objects)} 个${res.median == null ? "" : ` · ${what}的中位数 ${sigf(res.median)}，中间一半在 ${sigf(res.p25)} ~ ${sigf(res.p75)}`}${!time && res.previousPeriod && res.period !== "all" ? ` · 上一${u}是 ${res.previousPeriod}` : ""}${overlap ? " · " + overlap : ""}</div>
      ${empty || `<div class="grid g2" style="margin-top:.6rem">${tbl(title[0], res.highest)}${tbl(title[1], res.lowest)}</div>`}
      <div class="hint">每篇笔记的读数：正文向量在这条维度上的分数，减去全库均值，再除以全库标准差；不扣来源基准，公告、财报、日更一类材料天然偏“确定”“乐观”，访谈、播客、论文一类偏另一端，所以来源构成是读数的一部分（演变页、公司页与语义地图的走势图扣了来源基准，数值不能与本页直接相减）。对象的读数是当期成员笔记读数的平均；区间是平均数的 95% 区间，至少 2 篇才有。成员笔记完全相同的对象合成一行，名字用“＝”连接。相对自身历史 z：此前至少 3 个有读数的期才给，分母取此前各期的标准差与当期标准误中较大的一个。概念已排除期别记号、单字、图片残留与泛词。链接簇按每篇笔记所属的主链接簇归属，MCP 的 rank 按篇分组，篇数可能略有出入。日与周按文件名里的日期归入，文件名里没有日期的笔记不进这两类；周从周一算起。</div>
      <div class="hint">读数量的是措辞偏向，不是立场；两端常是小样本与特定来源，回读原文再下结论。</div></div>`;
    out.querySelectorAll("a[data-go]").forEach(x => x.onclick = e => { e.stopPropagation(); showConcept(+x.dataset.go); });
    out.querySelectorAll("a[data-sem]").forEach(x => x.onclick = e => { e.stopPropagation(); if (window.semanticOpen) window.semanticOpen(x.dataset.sem); });
    out.querySelectorAll("a[data-link]").forEach(x => x.onclick = e => { e.stopPropagation(); go("graph"); onShow.graph(); selectHierarchy(x.dataset.link, true); });
    out.querySelectorAll("tr.click").forEach(tr => tr.onclick = () => { const x = tr.querySelector("a[data-go],a[data-sem],a[data-link]"); if (x) x.click(); });
  }
  async function runCustom() {
    const stat = $("rk-cx-stat"), spec = saved()[+$("rk-cx-saved").value];
    if (!spec) { stat.textContent = "还没有保存过的锚句：先到语义地图页写好两组锚句并计算一次。"; return; }
    if (location.protocol === "file:") { stat.textContent = "自定义维度需要通过服务地址打开 Dashboard（/dashboard），本地文件无法请求服务。"; return; }
    if (!window.semanticAddAxis) { stat.textContent = "本代结构没有语义层，不能计算自定义维度。"; return; }
    stat.textContent = "计算中：取锚句向量并给全库打分…"; $("rk-cx-run").disabled = true;
    try {
      const tok = new URLSearchParams(location.search).get("token");
      const res = await fetch("/dashboard/axis" + (tok ? "?token=" + encodeURIComponent(tok) : ""), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec) });
      const out = await res.json();
      if (!res.ok || out.status !== "ok") throw new Error(out.detail || out.error || ("HTTP " + res.status));
      if (out.built !== SM.built || out.notes !== NN.length) throw new Error("页面不是最新一代结构，请先刷新页面再算");
      const CP = D.companies && D.companies.passage, total = CP && Array.isArray(CP.rows) ? CP.rows.reduce((t, r) => t + (r.w || []).length, 0) : -1;
      const usable = out.passage && Array.isArray(out.passage.scores) && out.passage.scores.length === total ? out.passage : null;
      const id = "custom:" + spec.name; out.axis.id = id; window.semanticAddAxis(id, out.axis, out.scores, usable);
      fillAxes(id); run();
      stat.textContent = `完成：${fmt(out.axis.covered)} 篇有分数，两极余弦 ${out.axis.pole_cosine == null ? "—" : out.axis.pole_cosine}（越接近 1 说明两组锚句越像，轴越不可靠）。`;
    } catch (err) { stat.textContent = "没算成：" + err.message; }
    $("rk-cx-run").disabled = false;
  }
  onShow.rank = () => {
    if (!ok) { $("rk-out").innerHTML = '<div class="box"><div class="empty">本代结构没有语义维度：等下一次结构构建。</div></div>'; return; }
    if (!inited) init();
    fillAxes(); fillSaved();
    if (!last) run();
  };
  GRAIN.on(() => { if (!inited) return; fillPeriods(); if (last) run(); });
  window.rankObjects = rankObjects;
  return { ok, rankObjects, run, state: () => last ? { spec: last.spec, period: last.res.period, objects: last.res.objects } : null };
})();

go("audit");
