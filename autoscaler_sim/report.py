"""把仿真结果渲染成单文件 HTML 报告（无外部依赖，直接浏览器打开）。"""
from __future__ import annotations

import json

TEMPLATE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>节点缩容仿真诊断报告</title>
<style>
:root{--bg:#0f1419;--card:#1a2230;--line:#2a3546;--fg:#dbe2ec;--dim:#8b98ab;
--accent:#4aa3ff;--good:#34d399;--bad:#f87171;--warn:#fbbf24}
*{box-sizing:border-box}
body{margin:0 auto;padding:24px;max-width:1280px;background:var(--bg);color:var(--fg);
font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
h1{font-size:22px;margin:0 0 4px}
h2{font-size:17px;margin:30px 0 12px;border-left:3px solid var(--accent);padding-left:10px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:16px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.card .v{font-size:24px;font-weight:700}
.card .k{color:var(--dim);font-size:12px;margin-top:2px}
table{width:100%;border-collapse:collapse;background:var(--card);border-radius:10px;overflow:hidden}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;font-size:13px;vertical-align:top}
th{color:var(--dim);font-weight:600;background:#151c28;white-space:nowrap}
tr:hover td{background:#1f2a3c}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;margin:1px 2px;white-space:nowrap}
details summary{cursor:pointer;color:var(--accent)}
.bar{height:14px;border-radius:3px;display:inline-block;vertical-align:middle;background:var(--accent)}
.ok{color:var(--good)} .bad{color:var(--bad)} .warn{color:var(--warn)} .muted{color:var(--dim)}
.legend span{margin-right:18px;font-size:13px}
.dot{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:middle}
.pod{font-family:ui-monospace,Menlo,monospace;font-size:12px}
</style>
</head>
<body>
<h1>节点缩容仿真诊断报告</h1>
<div class="muted" id="meta"></div>
<div class="cards" id="cards"></div>
<h2>节点数随时间变化</h2>
<svg id="chart" width="100%" viewBox="0 0 1000 340"></svg>
<div class="legend" id="legend"></div>
<h2>夜间缩不掉的节点（02:00 快照）</h2>
<div id="blocked"></div>
<h2>验收：仿真检测原因 vs 造数据设定（逐台对照）</h2>
<div id="verify"></div>
<h2>优化建议与逐条推演</h2>
<div id="recos"></div>
<h2>每晚多花成本汇总</h2>
<div id="costs"></div>
<script>
const DATA = __DATA__;
const RL = DATA.reason_labels;
const RC = {local_storage:"#f87171",no_controller:"#fb923c",pdb:"#fbbf24",
            affinity_pinned:"#a78bfa",churn:"#38bdf8",no_place_to_move:"#f472b6"};
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const money = x => "$" + x.toFixed(2);
const hhmm = m => String(Math.floor(m/60)).padStart(2,"0")+":"+String(m%60).padStart(2,"0");
const reasonTags = rs => rs.map(r=>`<span class="tag" style="background:${RC[r]}33;color:${RC[r]}">${RL[r]||r}</span>`).join("");

// ---- 总览卡片 ----
$("meta").textContent = `种子 ${DATA.seed} ｜ 缩容参数：利用率阈值 50%、连续空闲 10 分钟、扩容冷却 10 分钟 ｜ 夜间窗口 22:00-06:00`;
const B = DATA.baseline_summary, C = DATA.combined_summary;
$("cards").innerHTML = [
  [B.night_total+" 台","夜间 02:00 实际节点数"],
  [B.naive_night+" 台","朴素判据（利用率<50% 即缩）认为应剩"],
  [`+${B.night_total-B.naive_night} 台`,"朴素判据的误差（缩不掉的节点）"],
  [money(B.cost_total),"每晚因缩不掉多花"],
  [C.night_total+" 台","采纳组合建议后夜间节点数"],
  [money(B.cost_total-C.cost_total)+" /晚","组合建议可省"],
].map(([v,k])=>`<div class="card"><div class="v">${v}</div><div class="k">${k}</div></div>`).join("");

// ---- 曲线图 ----
(function(){
  const W=1000,H=340,P={l:46,r:14,t:14,b:30};
  const xs=DATA.times, ymax=Math.max(...DATA.baseline_nodes)*1.08;
  const X=m=>P.l+(m/1440)*(W-P.l-P.r), Y=v=>H-P.b-(v/ymax)*(H-P.t-P.b);
  let s="";
  // 夜间窗口阴影
  for(const [a,b] of [[0,360],[1320,1440]])
    s+=`<rect x="${X(a)}" y="${P.t}" width="${X(b)-X(a)}" height="${H-P.t-P.b}" fill="#4aa3ff11"/>`;
  // 坐标轴
  for(let h=0;h<=24;h+=2){
    s+=`<line x1="${X(h*60)}" y1="${H-P.b}" x2="${X(h*60)}" y2="${H-P.b+4}" stroke="#2a3546"/>
        <text x="${X(h*60)}" y="${H-P.b+18}" fill="#8b98ab" font-size="11" text-anchor="middle">${h}:00</text>`;
  }
  for(let v=0;v<=ymax;v+=Math.ceil(ymax/5/10)*10){
    s+=`<line x1="${P.l}" y1="${Y(v)}" x2="${W-P.r}" y2="${Y(v)}" stroke="#2a3546" stroke-dasharray="3 4"/>
        <text x="${P.l-6}" y="${Y(v)+4}" fill="#8b98ab" font-size="11" text-anchor="end">${v}</text>`;
  }
  const line=(arr,c)=>`<polyline fill="none" stroke="${c}" stroke-width="2" points="`+
    xs.map((m,i)=>`${X(m).toFixed(1)},${Y(arr[i]).toFixed(1)}`).join(" ")+`"/>`;
  s+=line(DATA.baseline_nodes,"#4aa3ff")+line(DATA.naive_nodes,"#9aa0a6")+line(DATA.combined_nodes,"#34d399");
  // 快照时刻标记
  s+=`<line x1="${X(120)}" y1="${P.t}" x2="${X(120)}" y2="${H-P.b}" stroke="#fbbf24" stroke-dasharray="4 3"/>
      <text x="${X(120)+4}" y="${P.t+12}" fill="#fbbf24" font-size="11">02:00 快照</text>`;
  $("chart").innerHTML=s;
  $("legend").innerHTML=[["#4aa3ff","实际节点数"],["#9aa0a6","朴素判据预期剩余"],["#34d399","采纳组合建议后"]]
    .map(([c,t])=>`<span><span class="dot" style="background:${c}"></span>${t}</span>`).join("");
})();

// ---- 缩不掉的节点 ----
(function(){
  const rows=DATA.snapshot.blocked.map(b=>{
    const reasons=[...new Set(b.entries.map(e=>e.reason))];
    const pods=b.pods.filter(p=>!p.daemon).map(p=>
      `<div class="pod">• ${esc(p.name)} <span class="muted">[${esc(p.team)}] ${p.cpu}C/${p.mem}G 控制器:${esc(p.controller)}${p.local_storage?" 本机磁盘":""}${p.safe_to_evict?" 可驱逐":""}</span></div>`).join("");
    const details=b.entries.map(e=>`<div>└ <b style="color:${RC[e.reason]}">${RL[e.reason]}</b>：${esc(e.detail)}（容器 ${esc(e.pod)}）</div>`).join("");
    return `<tr><td class="pod">${esc(b.name)}</td><td>${esc(b.type)}</td>
      <td>${(b.util*100).toFixed(0)}%</td><td>${reasonTags(reasons)}</td>
      <td>${[...new Set(b.entries.map(e=>e.team))].join("、")}</td>
      <td>${money(b.night_cost)}</td>
      <td><details><summary>容器与原因明细</summary>${pods}<div style="margin-top:6px">${details}</div></details></td></tr>`;
  }).join("");
  $("blocked").innerHTML=`<div class="muted" style="margin-bottom:8px">共 ${DATA.snapshot.blocked.length} 台缩不掉（集群共 ${DATA.snapshot.total} 台，其中 ${DATA.snapshot.needed} 台利用率达标属于正常需要）</div>
  <table><tr><th>节点</th><th>机型</th><th>利用率</th><th>挡住缩容的原因</th><th>团队</th><th>每晚费用</th><th>明细</th></tr>${rows}</table>`;
})();

// ---- 验收对照 ----
(function(){
  const v=DATA.verification;
  const rows=v.rows.map(r=>`<tr><td class="pod">${esc(r.node)}</td>
    <td>${reasonTags(r.expected)}</td><td>${reasonTags(r.detected)}</td>
    <td class="${r.match?"ok":"bad"}">${r.match?"✓ 一致":"✗ 不一致"}</td></tr>`).join("");
  const unexp=v.unexpected.length?`<div class="bad">意外出现的缩不掉节点：${v.unexpected.join("、")}</div>`
    :`<div class="ok">无意外出现的缩不掉节点 ✓</div>`;
  const matched=v.rows.filter(r=>r.match).length;
  $("verify").innerHTML=`<p class="${v.ok?"ok":"bad"}" style="font-size:15px;font-weight:600">
    ${matched}/${v.rows.length} 台原因逐台对上 ${v.ok?"，验收通过 ✓":"，验收未通过 ✗"}</p>${unexp}
    <table><tr><th>节点</th><th>造数据设定的原因</th><th>仿真检测到的原因</th><th>结果</th></tr>${rows}</table>`;
})();

// ---- 优化建议 ----
(function(){
  const rows=DATA.recos.map(r=>`<tr><td><b>${r.id}</b></td><td><b>${esc(r.title)}</b><div class="muted">${esc(r.desc)}</div></td>
    <td>${r.nodes_saved>0?`<span class="ok">-${r.nodes_saved} 台</span>`:"-"}</td>
    <td>${r.cost_saved>0?`<span class="ok">${money(r.cost_saved)}</span>`:"-"}</td>
    <td class="warn">${esc(r.risk)}</td></tr>`).join("");
  const c=DATA.combined_summary;
  $("recos").innerHTML=`<table><tr><th></th><th>建议</th><th>多缩节点</th><th>每晚省</th><th>可用性风险</th></tr>${rows}
    <tr style="background:#16301f"><td><b>组合</b></td><td><b>R1-R5 全部采纳</b>（R6 风险过高不纳入）</td>
    <td><span class="ok">-${c.nodes_saved} 台</span></td><td><span class="ok">${money(c.cost_saved)}</span></td>
    <td class="warn">综合上述各项风险</td></tr></table>`;
})();

// ---- 成本汇总 ----
(function(){
  const mk=(pairs,colors)=>{const max=Math.max(...pairs.map(p=>p[1]),1e-9);
    return pairs.map(([k,v],i)=>{const c=colors?RC[k]:"#4aa3ff";
      return `<div style="margin:6px 0"><span style="display:inline-block;width:170px">${esc(k)}</span>
      <span class="bar" style="width:${(v/max*380).toFixed(0)}px;background:${c}"></span> <b>${money(v)}</b></div>`;}).join("");};
  $("costs").innerHTML=`<p>每晚因缩不掉多花 <b class="bad">${money(DATA.cost.total)}</b>（夜间 8 小时 × 节点单价）</p>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:24px">
    <div><h3 style="font-size:14px">按挡住的原因</h3>${mk(DATA.cost.by_reason,true)}</div>
    <div><h3 style="font-size:14px">按所属团队</h3>${mk(DATA.cost.by_team,false)}</div></div>`;
})();
</script>
</body>
</html>
"""


def render(data: dict, path: str):
    js = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    with open(path, "w", encoding="utf-8") as f:
        f.write(TEMPLATE.replace("__DATA__", js))
