#!/usr/bin/env python3
"""Single self-contained HTML dashboard (no external scripts, fonts or CDNs).

    python unified_sim/report/make_dashboard.py --data <report>/data --out <report>/dashboard.html

Embeds the results table (one record per case and arm, plus per-case stage seconds and the
top-10 lists) as JSON and renders everything client-side with plain JS and inline SVG:
KPI tiles per algorithm, filters (set, fidelity, size, category group, scenario, topology,
scoring state), a breakdown table + chart by any dimension (click a row to drill down to the
cases, click a case to see its top-10 lists), the rank CDF, and runtime statistics.
Every number shown is computed from the embedded rows.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

CASE_COLS = ["seq", "case_id", "set", "topo", "n_sites", "size_bucket", "fidelity", "scen_id", "scen_name",
             "group", "score_state", "state", "target", "target_why", "root_names", "wall_s",
             "t_sim_s", "t_writer_s", "t_translator_s", "t_archive_s", "t_magneton_s", "t_magneton_insight_s",
             "win_symptoms", "n_affected_ne"]
ARM_COLS = ["status", "rank", "universe", "top1", "top3", "top10", "rr", "runtime_s", "top10_list",
            "rank_per_root", "notes"]


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float):
        if math.isnan(v):
            return None
        return round(v, 4)
    return v


def build_payload(data: Path) -> dict:
    cases = pd.read_csv(data / "cases_table.csv")
    res = pd.read_csv(data / "results.csv")
    if "protocol" not in res.columns:          # batches collected before the protocol dimension
        res["protocol"] = "window"
    res["series"] = res["arm"] + "|" + res["protocol"].fillna("window")
    # one series per (arm, protocol): the two protocols of an arm are shown side by side
    ser = [k for k in C.SERIES if k in set(res["series"])]
    meta = C.load_json(data / "collect_meta.json") or {}
    cols = [c for c in CASE_COLS if c in cases.columns]
    crec = []
    for r in cases[cols].itertuples(index=False):
        crec.append([_clean(x) for x in r])
    arm_idx = {a: i for i, a in enumerate(ser)}
    case_idx = {cid: i for i, cid in enumerate(cases["case_id"])}
    arec = []
    for r in res.to_dict("records"):
        top = json.loads(r["top10_list"]) if isinstance(r.get("top10_list"), str) else []
        top = [[t[3], round(t[4], 3) if isinstance(t[4], (int, float)) else None, t[5]] for t in top]
        arec.append([case_idx[r["case_id"]], arm_idx[r["series"]], r["status"],
                     _clean(r.get("rank")), _clean(r.get("universe")), _clean(r.get("top1")),
                     _clean(r.get("top3")), _clean(r.get("top10")), _clean(r.get("rr")),
                     _clean(r.get("runtime_s")), top,
                     r.get("rank_per_root") if isinstance(r.get("rank_per_root"), str) else "{}",
                     (r.get("notes") if isinstance(r.get("notes"), str) else "")[:160]])
    return {"case_cols": cols, "cases": crec,
            "arm_cols": ["case", "arm"] + ARM_COLS, "arms": arec,
            "arm_names": ser, "arm_labels": [C.label_of(a) for a in ser],
            "arm_short": [C.short_of(a) for a in ser], "arm_colors": [C.color_of(a) for a in ser],
            "protocols": sorted({C.ser_split(a)[1] for a in ser}, key=C.PROTOCOLS.index),
            "groups": list(C.GROUPS), "sets": list(C.SETS),
            "size_order": [b[2] for b in C.SIZE_BUCKETS],
            "scen_names": {k: v[0] for k, v in C.SCEN.items()},
            "meta": {"src": Path(meta.get("src", "")).name, "collected": meta.get("collected"),
                     "n_cases": meta.get("n_cases"), "final": meta.get("progress_final"),
                     "generated": time.strftime("%Y-%m-%d %H:%M")}}


HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>RCA Corpus Dashboard</title>
<style>
:root{color-scheme:light;--bg:#f6f6f4;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#8a8984;--line:#e3e2dd;
--s1:#2a78d6;--s2:#eb6834;--s3:#1baf7a;--hit:#d9f2e3;--miss:#fbe3e2;--root:#ffe9a8;--accent:#2a78d6}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){color-scheme:dark;--bg:#121211;--surface:#1a1a19;--ink:#f0efec;
--ink2:#c3c2b7;--muted:#8f8e86;--line:#33332f;--s1:#3987e5;--s2:#d95926;--s3:#199e70;--hit:#1d3b2a;--miss:#45201f;--root:#4a3e12;--accent:#3987e5}}
:root[data-theme="dark"]{color-scheme:dark;--bg:#121211;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--muted:#8f8e86;--line:#33332f;
--s1:#3987e5;--s2:#d95926;--s3:#199e70;--hit:#1d3b2a;--miss:#45201f;--root:#4a3e12;--accent:#3987e5}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{padding:20px 24px 8px;max-width:1400px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:0 0 10px} h3{font-size:14px;margin:12px 0 6px}
.sub{color:var(--ink2);font-size:13px}
main{max-width:1400px;margin:0 auto;padding:0 24px 40px}
.card{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:16px;margin:14px 0}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
.tile{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:14px}
.tile .nm{font-weight:600;display:flex;align-items:center;gap:8px}
.sw{width:12px;height:12px;border-radius:3px;display:inline-block}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-top:8px}
.kpi .v{font-size:22px;font-weight:650;font-variant-numeric:tabular-nums}
.kpi .l{font-size:11px;color:var(--ink2)}
.filters{display:flex;flex-wrap:wrap;gap:10px;align-items:end}
.filters label{font-size:11px;color:var(--ink2);display:flex;flex-direction:column;gap:3px}
select,input{font:inherit;font-size:13px;padding:5px 7px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:var(--ink);max-width:220px}
button{font:inherit;font-size:13px;padding:5px 10px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:var(--ink);cursor:pointer}
button:hover{border-color:var(--accent)}
table{border-collapse:collapse;width:100%;font-size:12.5px;font-variant-numeric:tabular-nums}
th,td{padding:5px 7px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{position:sticky;top:0;background:var(--surface);color:var(--ink2);font-weight:600;cursor:pointer}
td:first-child,th:first-child{text-align:left}
td.l,th.l{text-align:left}
tr.click:hover td{background:color-mix(in srgb,var(--accent) 10%,transparent);cursor:pointer}
tr.sel td{background:color-mix(in srgb,var(--accent) 16%,transparent)}
.scroll{max-height:460px;overflow:auto;border:1px solid var(--line);border-radius:8px}
.hit{background:var(--hit)} .miss{background:var(--miss)} .rootc{background:var(--root);font-weight:600}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media (max-width:900px){.grid2{grid-template-columns:1fr}.kpis{grid-template-columns:repeat(2,1fr)}header,main{padding-left:16px;padding-right:16px}}
.legend{display:flex;gap:14px;font-size:12px;color:var(--ink2);margin:4px 0 6px;flex-wrap:wrap}
.legend span{display:flex;align-items:center;gap:5px}
svg text{fill:var(--ink2);font-size:11px}
svg .ax{stroke:var(--line)}
#tip{position:fixed;pointer-events:none;background:var(--surface);color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px;box-shadow:0 2px 8px rgba(0,0,0,.15);display:none;z-index:10;max-width:320px}
.note{font-size:12px;color:var(--ink2)}
.pill{display:inline-block;padding:1px 7px;border-radius:9px;border:1px solid var(--line);font-size:11px}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.top10 td{white-space:normal}
</style></head><body>
<header>
 <div class="row" style="justify-content:space-between">
  <div><h1>Unified simulator corpus: RCA performance</h1>
  <div class="sub" id="subtitle"></div></div>
  <button id="theme" title="toggle light/dark">Theme</button>
 </div>
</header>
<main>
<div class="card"><div class="filters" id="filters"></div>
<div class="note" style="margin-top:8px">Scoring: rank = best 1-based rank of any true root site (truth roots mapped to translator sites); a non-answer
(degenerate / crashed / timeout / missing) or an unranked root counts as universe + 1. BASE and N-6 have no root and are not scored.
Top-k = share of scored cases with rank &le; k. Median rank includes misses.<br>
Protocols (each algorithm appears twice when the batch has both): <b>win</b> = all alarms of the 6-h window (blind);
<b>onset</b> = only the alarms of the 15 min after the injected fault start, KPIs of the window.
The onset protocol uses the known fault time, so it is an upper bound.
Group <b>silent (KPI-only)</b> = faults that raise no alarm (P-3/4/5/9/10/11, N-2, and P-15 when it raised none).</div></div>
<div class="tiles" id="tiles"></div>
<div class="card">
 <div class="row" style="justify-content:space-between"><h2 style="margin:0">Breakdown</h2>
 <div class="row"><label class="note">by <select id="dim"></select></label>
 <label class="note">chart metric <select id="metric"><option value="top1">top-1</option><option value="top3">top-3</option>
 <option value="top10" selected>top-10</option><option value="median">median rank</option><option value="mrr">MRR</option>
 <option value="answered">answered share</option></select></label></div></div>
 <div class="legend" id="legend1"></div>
 <div id="chart1"></div>
 <h3>Table (click a row to drill down to its cases)</h3>
 <div class="scroll" id="tbl1"></div>
</div>
<div class="card" id="drill" style="display:none"><h2 id="drillTitle">Cases</h2>
 <div class="row note" style="margin-bottom:6px"><input id="search" placeholder="filter case id / topology / target" style="max-width:320px"><span id="drillCount"></span></div>
 <div class="scroll" id="tbl2"></div>
 <div id="caseDetail"></div></div>
<div class="grid2">
 <div class="card"><h2>Rank of the true root (CDF)</h2><div class="legend" id="legend2"></div><div id="chart2"></div>
 <div class="note">Log x axis. Each step is one scored case; misses sit at universe + 1, so the curve ends at the right.</div></div>
 <div class="card"><h2>Category group x algorithm (top-10)</h2><div id="heat"></div></div>
</div>
<div class="card"><h2>Runtime</h2>
 <div class="note">Seconds per case from status.json (measured inside the loaded batch).</div>
 <h3>Stage seconds by set and fidelity</h3><div class="scroll" id="rt1"></div>
 <h3>Simulator seconds vs network size</h3><div class="legend" id="legend3"></div><div id="chart3"></div>
 <h3>Algorithm runtime per case</h3><div class="scroll" id="rt2"></div>
</div>
<div class="card"><h2>All cases</h2><div class="note">Every case in sequence (the same numbering as the per-case Word documents). Click a row for its top-10 lists.</div>
 <div class="row note" style="margin:6px 0"><input id="search2" placeholder="filter" style="max-width:320px"><span id="allCount"></span></div>
 <div class="scroll" id="tbl3"></div><div id="caseDetail2"></div></div>
<div class="note" id="foot"></div>
</main>
<div id="tip"></div>
<script id="data" type="application/json">__DATA__</script>
<script>
"use strict";
const P=JSON.parse(document.getElementById('data').textContent);
const CC=P.case_cols, AC=P.arm_cols, ARMS=P.arm_names, NARM=ARMS.length;
const COL=P.arm_colors;
const ci=Object.fromEntries(CC.map((c,i)=>[c,i])), ai=Object.fromEntries(AC.map((c,i)=>[c,i]));
const cases=P.cases.map(r=>Object.fromEntries(CC.map((c,i)=>[c,r[i]])));
cases.forEach(c=>{c.arms=new Array(NARM).fill(null)});
P.arms.forEach(r=>{const o=Object.fromEntries(AC.map((c,i)=>[c,r[i]]));cases[o.case].arms[o.arm]=o;});
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[ch]));
const tip=$('tip');
function showTip(e,html){tip.innerHTML=html;tip.style.display='block';const x=Math.min(e.clientX+12,innerWidth-330);tip.style.left=x+'px';tip.style.top=(e.clientY+12)+'px'}
function hideTip(){tip.style.display='none'}
document.addEventListener('mouseover',e=>{const t=e.target.closest('[data-tip]');if(t)showTip(e,t.getAttribute('data-tip'));else hideTip()});
document.addEventListener('mousemove',e=>{if(tip.style.display==='block'){const x=Math.min(e.clientX+12,innerWidth-330);tip.style.left=x+'px';tip.style.top=(e.clientY+12)+'px'}});
// theme
(function(){let t=null;try{t=localStorage.getItem('dash-theme')}catch(e){}if(t)document.documentElement.setAttribute('data-theme',t);
$('theme').onclick=()=>{const cur=document.documentElement.getAttribute('data-theme')||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');
const n=cur==='dark'?'light':'dark';document.documentElement.setAttribute('data-theme',n);try{localStorage.setItem('dash-theme',n)}catch(e){}}})();
// filters
const FDEF=[['set','Set'],['fidelity','Fidelity'],['size_bucket','Size (sites)'],['group','Category group'],['scen_id','Scenario'],['topo','Topology'],['score_state','Scoring state']];
const uniq=k=>{let v=[...new Set(cases.map(c=>c[k]))].filter(x=>x!==null);
 if(k==='size_bucket')v.sort((a,b)=>P.size_order.indexOf(a)-P.size_order.indexOf(b));
 else if(k==='scen_id')v.sort(scenCmp); else if(k==='group')v.sort((a,b)=>P.groups.indexOf(a)-P.groups.indexOf(b));
 else if(k==='set')v.sort((a,b)=>P.sets.indexOf(a)-P.sets.indexOf(b)); else v.sort();return v};
function scenCmp(a,b){const f=s=>s==='BASE'?[0,0]:[s[0]==='P'?1:2,parseInt(s.slice(2))];const x=f(a),y=f(b);return x[0]-y[0]||x[1]-y[1]}
const F={};
FDEF.forEach(([k,l])=>{const lab=document.createElement('label');lab.textContent=l;const s=document.createElement('select');s.id='f_'+k;
 s.innerHTML='<option value="">all</option>'+uniq(k).map(v=>`<option>${esc(v)}</option>`).join('');s.onchange=()=>{F[k]=s.value;render()};lab.appendChild(s);$('filters').appendChild(lab)});
{const b=document.createElement('button');b.textContent='Reset';b.onclick=()=>{FDEF.forEach(([k])=>{F[k]='';$('f_'+k).value=''});render()};$('filters').appendChild(b)}
const filtered=()=>cases.filter(c=>FDEF.every(([k])=>!F[k]||String(c[k])===F[k]));
// stats
function median(a){if(!a.length)return null;const s=[...a].sort((x,y)=>x-y),m=s.length>>1;return s.length%2?s[m]:(s[m-1]+s[m])/2}
function stats(cs,arm){const rs=cs.filter(c=>c.score_state==='scored'&&c.arms[arm]&&c.arms[arm].rank!==null).map(c=>c.arms[arm]);
 const n=rs.length;if(!n)return{n:0};const m=k=>rs.reduce((s,r)=>s+(r[k]||0),0)/n;
 return{n,top1:m('top1'),top3:m('top3'),top10:m('top10'),mrr:m('rr'),median:median(rs.map(r=>r.rank)),answered:rs.filter(r=>r.status==='ok').length/n,
 ranks:rs.map(r=>r.rank)}}
const pct=v=>v==null?'–':(100*v).toFixed(1)+'%', num=(v,d=1)=>v==null?'–':(Math.abs(v-Math.round(v))<1e-9?String(Math.round(v)):v.toFixed(d));
function legend(id){$(id).innerHTML=ARMS.map((a,i)=>`<span><i class="sw" style="background:${COL[i]}"></i>${esc(P.arm_labels[i])}</span>`).join('')}
// tiles
function tiles(cs){const sc=cs.filter(c=>c.score_state==='scored').length;
 $('tiles').innerHTML=ARMS.map((a,i)=>{const s=stats(cs,i);return `<div class="tile"><div class="nm"><i class="sw" style="background:${COL[i]}"></i>${esc(P.arm_labels[i])}</div>
 <div class="kpis"><div class="kpi"><div class="v">${pct(s.top1)}</div><div class="l">top-1</div></div><div class="kpi"><div class="v">${pct(s.top3)}</div><div class="l">top-3</div></div>
 <div class="kpi"><div class="v">${pct(s.top10)}</div><div class="l">top-10</div></div><div class="kpi"><div class="v">${num(s.median)}</div><div class="l">median rank</div></div></div>
 <div class="note">${s.n||0} scored cases · answered ${pct(s.answered)} · MRR ${s.mrr==null?'–':s.mrr.toFixed(3)}</div></div>`}).join('')}
// grouped bar chart (SVG)
function barChart(el,cats,vals,metric){const W=Math.max(560,el.clientWidth||900),H=260,ml=46,mr=10,mt=10,mb=cats.length>8?90:40;
 const isRank=metric==='median';let ymax=isRank?Math.max(1,...vals.flat().filter(v=>v!=null)):1;
 if(isRank){const p=Math.pow(10,Math.floor(Math.log10(ymax)));ymax=Math.ceil(ymax/p)*p}
 const iw=W-ml-mr,ih=H-mt-mb,bw=iw/Math.max(1,cats.length),gw=bw*0.8,w=gw/NARM;
 const y=v=>mt+ih-(v/ymax)*ih;let s=`<svg width="100%" viewBox="0 0 ${W} ${H}" role="img">`;
 for(let k=0;k<=4;k++){const v=ymax*k/4,yy=y(v);s+=`<line class="ax" x1="${ml}" x2="${W-mr}" y1="${yy}" y2="${yy}"/><text x="${ml-6}" y="${yy+4}" text-anchor="end">${isRank?num(v,0):Math.round(v*100)+'%'}</text>`}
 cats.forEach((c,j)=>{const x0=ml+j*bw+(bw-gw)/2;vals[j].forEach((v,i)=>{if(v==null)return;const yy=y(v),h=Math.max(0,mt+ih-yy);
  s+=`<rect x="${x0+i*w+1}" y="${yy}" width="${Math.max(1,w-2)}" height="${h}" rx="2" fill="${COL[i]}" data-tip="<b>${esc(c)}</b><br>${esc(P.arm_labels[i])}: ${isRank?num(v):metric==='mrr'?v.toFixed(3):pct(v)}"/>`});
  const lx=ml+j*bw+bw/2;s+=cats.length>8?`<text transform="translate(${lx},${mt+ih+10}) rotate(40)" text-anchor="start">${esc(c)}</text>`:`<text x="${lx}" y="${mt+ih+16}" text-anchor="middle">${esc(c)}</text>`});
 s+=`<line class="ax" x1="${ml}" x2="${W-mr}" y1="${mt+ih}" y2="${mt+ih}"/></svg>`;el.innerHTML=s}
// breakdown
const DIMS=[['set','Set'],['size_bucket','Size (sites)'],['group','Category group'],['scen_id','Scenario'],['fidelity','Fidelity'],['topo','Topology'],['set_fid','Set x fidelity']];
$('dim').innerHTML=DIMS.map(([k,l])=>`<option value="${k}">${l}</option>`).join('');$('dim').value='group';
$('dim').onchange=render;$('metric').onchange=render;
const keyOf=(c,d)=>d==='set_fid'?c.set+'/'+c.fidelity:c[d];
let drillKey=null;
function breakdown(cs){const d=$('dim').value,metric=$('metric').value;
 let cats=[...new Set(cs.filter(c=>c.score_state==='scored').map(c=>keyOf(c,d)))];
 if(d==='scen_id')cats.sort(scenCmp);else if(d==='size_bucket')cats.sort((a,b)=>P.size_order.indexOf(a)-P.size_order.indexOf(b));
 else if(d==='group')cats.sort((a,b)=>P.groups.indexOf(a)-P.groups.indexOf(b));else cats.sort();
 const S=cats.map(k=>ARMS.map((a,i)=>stats(cs.filter(c=>keyOf(c,d)===k),i)));
 barChart($('chart1'),cats.map(k=>d==='scen_id'?k+' '+(P.scen_names[k]||''):k).map(s=>s.length>26?s.slice(0,25)+'…':s),S.map(r=>r.map(s=>s.n?s[metric]:null)),metric);
 let h='<table><thead><tr><th class="l">'+esc(DIMS.find(x=>x[0]===d)[1])+'</th><th>cases</th>';
 ARMS.forEach((a,i)=>{h+=`<th>${esc(P.arm_short[i])} top-1</th><th>top-3</th><th>top-10</th><th>median</th><th>MRR</th><th>answered</th>`});h+='</tr></thead><tbody>';
 cats.forEach((k,j)=>{h+=`<tr class="click${drillKey===k?' sel':''}" data-k="${esc(k)}"><td>${esc(k)}${d==='scen_id'?' <span class="note">'+esc(P.scen_names[k]||'')+'</span>':''}</td><td>${S[j][0].n}</td>`;
  S[j].forEach(s=>{h+=`<td>${pct(s.top1)}</td><td>${pct(s.top3)}</td><td>${pct(s.top10)}</td><td>${num(s.median)}</td><td>${s.mrr==null?'–':s.mrr.toFixed(3)}</td><td>${pct(s.answered)}</td>`});h+='</tr>'});
 const T=ARMS.map((a,i)=>stats(cs,i));h+=`<tr><td><b>all</b></td><td><b>${T[0].n||0}</b></td>`;T.forEach(s=>{h+=`<td><b>${pct(s.top1)}</b></td><td><b>${pct(s.top3)}</b></td><td><b>${pct(s.top10)}</b></td><td><b>${num(s.median)}</b></td><td><b>${s.mrr==null?'–':s.mrr.toFixed(3)}</b></td><td><b>${pct(s.answered)}</b></td>`});
 h+='</tr></tbody></table>';$('tbl1').innerHTML=h;
 $('tbl1').querySelectorAll('tr.click').forEach(tr=>tr.onclick=()=>{drillKey=tr.dataset.k;drill(cs.filter(c=>String(keyOf(c,d))===drillKey),DIMS.find(x=>x[0]===d)[1]+' = '+drillKey);breakdown(cs)})}
function rankCell(a,c){if(!a)return '<td>–</td>';if(c.score_state!=='scored')return `<td class="note">${esc(a.status)}</td>`;
 const miss=a.rank>a.universe;return `<td class="${a.top10?'hit':'miss'}" data-tip="${esc(a.status)}; universe ${a.universe}">${a.rank}${miss?' (miss)':''}</td>`}
function caseTable(el,cs,limit){let h='<table><thead><tr><th class="l">#</th><th class="l">case</th><th class="l">scenario</th><th class="l">group</th><th>sites</th><th class="l">target</th>';
 ARMS.forEach((a,i)=>h+=`<th>${esc(P.arm_short[i])} rank</th>`);h+=`<th class="l">${esc(P.arm_short[0]||'')} top-1</th></tr></thead><tbody>`;
 cs.slice(0,limit).forEach(c=>{h+=`<tr class="click" data-i="${cases.indexOf(c)}"><td>${c.seq}</td><td class="l">${esc(c.case_id)}</td><td class="l">${esc(c.scen_id)} ${esc(c.scen_name)}</td><td class="l">${esc(c.group)}</td><td>${c.n_sites}</td><td class="l">${esc(c.target||'')}</td>`;
  c.arms.forEach(a=>h+=rankCell(a,c));const t=c.arms[0]&&c.arms[0].top10_list&&c.arms[0].top10_list[0];h+=`<td class="l">${t?esc(t[0]):'–'}</td></tr>`});
 h+='</tbody></table>'+(cs.length>limit?`<div class="note" style="padding:6px">showing ${limit} of ${cs.length}; narrow the filter</div>`:'');el.innerHTML=h;return el}
function caseDetail(el,c){let h=`<h3>#${c.seq} ${esc(c.case_id)} — ${esc(c.scen_id)} ${esc(c.scen_name)}</h3><div class="note">target ${esc(c.target||'-')} (${esc(c.target_why||'')}); true roots ${esc((JSON.parse(c.root_names||'[]')).join(', ')||'none')}; ${c.n_sites} sites; state ${esc(c.state)} / ${esc(c.score_state)}</div>`;
 h+='<table class="top10"><thead><tr><th class="l">#</th>'+ARMS.map((a,i)=>`<th class="l">${esc(P.arm_labels[i])} (${c.arms[i]?esc(c.arms[i].status):'–'}${c.arms[i]&&c.arms[i].rank!=null?', rank '+c.arms[i].rank:''})</th>`).join('')+'</tr></thead><tbody>';
 for(let k=0;k<10;k++){const any=c.arms.some(a=>a&&a.top10_list&&a.top10_list[k]);if(!any&&k>0)break;h+=`<tr><td>${k+1}</td>`;
  c.arms.forEach(a=>{const t=a&&a.top10_list&&a.top10_list[k];h+=t?`<td class="l${t[2]?' rootc':''}">${esc(t[0])} <span class="note">${t[1]==null?'':t[1]}</span>${t[2]?' ROOT':''}</td>`:'<td class="l note">–</td>'});h+='</tr>'}
 h+='</tbody></table><div class="note">'+c.arms.map((a,i)=>a?esc(P.arm_short[i])+': '+esc(a.notes||''):'').join(' | ')+'</div>';el.innerHTML=h}
let drillSet=[];
function drill(cs,title){drillSet=cs;$('drill').style.display='block';$('drillTitle').textContent='Cases: '+title;$('caseDetail').innerHTML='';drawDrill()}
function drawDrill(){const q=$('search').value.toLowerCase();const cs=drillSet.filter(c=>!q||(c.case_id+' '+(c.target||'')).toLowerCase().includes(q));
 $('drillCount').textContent=cs.length+' cases';caseTable($('tbl2'),cs,500).querySelectorAll('tr.click').forEach(tr=>tr.onclick=()=>caseDetail($('caseDetail'),cases[+tr.dataset.i]))}
$('search').oninput=drawDrill;
// CDF
function cdf(cs){const el=$('chart2'),W=Math.max(480,el.clientWidth||600),H=240,ml=44,mr=12,mt=10,mb=36,iw=W-ml-mr,ih=H-mt-mb;
 const S=ARMS.map((a,i)=>stats(cs,i));const mx=Math.max(10,...S.flatMap(s=>s.ranks||[]));const lx=v=>ml+Math.log10(v)/Math.log10(mx)*iw,y=v=>mt+ih-v*ih;
 let s=`<svg width="100%" viewBox="0 0 ${W} ${H}">`;[0,.25,.5,.75,1].forEach(v=>s+=`<line class="ax" x1="${ml}" x2="${W-mr}" y1="${y(v)}" y2="${y(v)}"/><text x="${ml-5}" y="${y(v)+4}" text-anchor="end">${v*100}%</text>`);
 [1,3,10,30,100,300,1000,3000].filter(v=>v<=mx).forEach(v=>s+=`<line class="ax" x1="${lx(v)}" x2="${lx(v)}" y1="${mt}" y2="${mt+ih}" stroke-dasharray="2,3"/><text x="${lx(v)}" y="${H-16}" text-anchor="middle">${v}</text>`);
 s+=`<text x="${ml+iw/2}" y="${H-2}" text-anchor="middle">rank (log)</text>`;
 S.forEach((st,i)=>{if(!st.n)return;const r=[...st.ranks].sort((a,b)=>a-b);let d=`M${lx(1)},${y(0)}`;r.forEach((v,k)=>{d+=`L${lx(v)},${y(k/r.length)}L${lx(v)},${y((k+1)/r.length)}`});
  s+=`<path d="${d}" fill="none" stroke="${COL[i]}" stroke-width="2"/>`;[1,3,10].forEach(k=>{const v=r.filter(x=>x<=k).length/r.length;s+=`<circle cx="${lx(k)}" cy="${y(v)}" r="6" fill="transparent" data-tip="${esc(P.arm_labels[i])}: rank ≤ ${k} in ${pct(v)}"/>`})});
 el.innerHTML=s+'</svg>'}
function heat(cs){const gs=P.groups.filter(g=>cs.some(c=>c.group===g&&c.score_state==='scored'));let h='<table><thead><tr><th class="l">group</th><th>cases</th>'+ARMS.map((a,i)=>`<th>${esc(P.arm_short[i])}</th>`).join('')+'</tr></thead><tbody>';
 gs.forEach(g=>{const sub=cs.filter(c=>c.group===g);const S=ARMS.map((a,i)=>stats(sub,i));h+=`<tr><td>${esc(g)}</td><td>${S[0].n}</td>`+S.map(s=>`<td style="background:color-mix(in srgb,var(--s1) ${Math.round((s.top10||0)*70)}%,transparent)">${pct(s.top10)}</td>`).join('')+'</tr>'});
 $('heat').innerHTML=h+'</tbody></table><div class="note">Cell shade = top-10 share (darker = higher).</div>'}
// runtime
function q(a,p){if(!a.length)return null;const s=[...a].sort((x,y)=>x-y);const i=(s.length-1)*p,lo=Math.floor(i),hi=Math.ceil(i);return s[lo]+(s[hi]-s[lo])*(i-lo)}
function runtime(cs){const st=[['t_sim_s','sim'],['t_writer_s','writer'],['t_translator_s','translator'],['t_magneton_s','magneton'],['t_magneton_insight_s','mag-insight'],['wall_s','case wall']];
 const keys=[...new Set(cs.filter(c=>c.state==='done').map(c=>c.set+'/'+c.fidelity))].sort();
 let h='<table><thead><tr><th class="l">set / fidelity</th><th>cases</th><th>sites (min–max)</th>'+st.map(s=>`<th>${s[1]} median</th><th>p90</th>`).join('')+'</tr></thead><tbody>';
 keys.forEach(k=>{const sub=cs.filter(c=>c.state==='done'&&c.set+'/'+c.fidelity===k);const ns=sub.map(c=>c.n_sites);h+=`<tr><td>${esc(k)}</td><td>${sub.length}</td><td>${Math.min(...ns)}–${Math.max(...ns)}</td>`;
  st.forEach(([f])=>{const v=sub.map(c=>c[f]).filter(x=>x!=null);h+=`<td>${num(q(v,.5))}</td><td>${num(q(v,.9))}</td>`});h+='</tr>'});
 $('rt1').innerHTML=h+'</tbody></table>';
 let h2='<table><thead><tr><th class="l">algorithm</th><th>runs</th><th>mean s</th><th>median s</th><th>p90 s</th><th>max s</th></tr></thead><tbody>';
 ARMS.forEach((a,i)=>{const v=cs.map(c=>c.arms[i]&&c.arms[i].runtime_s).filter(x=>x!=null);h2+=`<tr><td>${esc(P.arm_labels[i])} (inference)</td><td>${v.length}</td><td>${num(v.reduce((s,x)=>s+x,0)/(v.length||1),2)}</td><td>${num(q(v,.5),2)}</td><td>${num(q(v,.9),2)}</td><td>${num(v.length?Math.max(...v):null,2)}</td></tr>`});
 $('rt2').innerHTML=h2+'</tbody></table>';
 // scatter sim seconds vs sites, one series per fidelity
 const el=$('chart3'),W=Math.max(480,el.clientWidth||800),H=240,ml=50,mr=12,mt=10,mb=34,iw=W-ml-mr,ih=H-mt-mb;
 const pts=cs.filter(c=>c.t_sim_s>0);const fids=[...new Set(pts.map(c=>c.fidelity))].sort();
 const FC=['var(--muted)','#6250d6'];$('legend3').innerHTML=fids.map((f,i)=>`<span><i class="sw" style="background:${FC[i%2]}"></i>${esc(f)} fidelity</span>`).join('');
 if(!pts.length){el.innerHTML='<div class="note">no finished cases</div>';return}
 const xm=Math.max(...pts.map(c=>c.n_sites))*1.05,y0=Math.min(...pts.map(c=>c.t_sim_s)),y1=Math.max(...pts.map(c=>c.t_sim_s));
 const ly0=Math.floor(Math.log10(y0)),ly1=Math.ceil(Math.log10(y1))+(Math.log10(y1)%1===0?1:0);
 const X=v=>ml+v/xm*iw,Y=v=>mt+ih-(Math.log10(v)-ly0)/(ly1-ly0)*ih;let s=`<svg width="100%" viewBox="0 0 ${W} ${H}">`;
 for(let e=ly0;e<=ly1;e++)s+=`<line class="ax" x1="${ml}" x2="${W-mr}" y1="${Y(10**e)}" y2="${Y(10**e)}"/><text x="${ml-5}" y="${Y(10**e)+4}" text-anchor="end">${10**e>=1?10**e:(10**e).toFixed(Math.abs(e))} s</text>`;
 for(let k=0;k<=5;k++){const v=xm*k/5;s+=`<text x="${X(v)}" y="${H-16}" text-anchor="middle">${Math.round(v)}</text>`}
 s+=`<text x="${ml+iw/2}" y="${H-2}" text-anchor="middle">sites</text>`;
 pts.forEach(c=>{const i=fids.indexOf(c.fidelity);s+=`<circle cx="${X(c.n_sites)}" cy="${Y(c.t_sim_s)}" r="4.5" fill="${FC[i%2]}" fill-opacity=".8" stroke="var(--surface)" stroke-width="1" data-tip="${esc(c.case_id)}<br>${c.n_sites} sites, sim ${num(c.t_sim_s)} s"/>`});
 el.innerHTML=s+'</svg>'}
function allCases(cs){const q=$('search2').value.toLowerCase();const sub=cs.filter(c=>!q||(c.case_id+' '+c.scen_name+' '+(c.target||'')).toLowerCase().includes(q));
 $('allCount').textContent=sub.length+' cases';caseTable($('tbl3'),sub,1000).querySelectorAll('tr.click').forEach(tr=>tr.onclick=()=>caseDetail($('caseDetail2'),cases[+tr.dataset.i]))}
$('search2').oninput=()=>allCases(filtered());
function render(){const cs=filtered();tiles(cs);legend('legend1');legend('legend2');breakdown(cs);cdf(cs);heat(cs);runtime(cs);allCases(cs);
 if(drillKey!==null&&$('drill').style.display==='block'){const d=$('dim').value;drillSet=cs.filter(c=>String(keyOf(c,d))===drillKey);drawDrill()}}
const m=P.meta;$('subtitle').textContent=`${cases.length} cases, ${cases.filter(c=>c.state==='done').length} finished (${cases.filter(c=>c.score_state==='scored').length} scored) · source ${m.src} · collected ${m.collected}${m.final===false?' · batch still running (partial results)':''}`;
$('foot').textContent='Generated '+m.generated+' by unified_sim/report/make_dashboard.py. All numbers are computed in this page from the embedded results table.';
render();addEventListener('resize',()=>{const cs=filtered();breakdown(cs);cdf(cs);runtime(cs)});
</script></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    payload = build_payload(Path(a.data))
    js = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(HTML.replace("__DATA__", js), encoding="utf-8")
    print(f"[dashboard] {out} ({out.stat().st_size / 1e6:.2f} MB, {len(payload['cases'])} cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
