(function(){
"use strict";
const $=id=>document.getElementById(id);
const COLORS={"Law enforcement":"#2563eb","Fire/EMS":"#dc2626","Traffic":"#d97706"},CPD="#0e7490";
const colorOf=c=>c.source==="cpd"?CPD:(COLORS[c.category]||"#475467");
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const safeUrl=u=>/^https:\/\//.test(u)?u:"#";
let data={calls:[],sources:{}},sk="ts",sd=-1,lastOk=0,timer=null,markers={};

const map=L.map("map").setView([27.88,-82.75],10);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{maxZoom:18,attribution:"&copy; OpenStreetMap contributors"}).addTo(map);
const lay=L.layerGroup().addTo(map);
const lg=L.control({position:"bottomleft"});
lg.onAdd=()=>{const d=L.DomUtil.create("div","legend");
 d.innerHTML=[["#2563eb","Law enforcement (Sheriff etc.)"],[CPD,"Clearwater PD"],["#dc2626","Fire/EMS"],["#d97706","FHP traffic"]].map(([c,l])=>'<i style="background:'+c+'"></i>'+l).join("<br>")+"<br><em>Dashed = approximate</em>";return d};
lg.addTo(map);

function ago(ts){if(!ts)return"";const m=Math.max(0,Math.round((Date.now()/1000-ts)/60));if(m<1)return"just now";if(m<60)return m+" min ago";const h=Math.floor(m/60);return h+" h "+(m%60)+" min ago"}
function clock(ts){return ts?new Date(ts*1000).toLocaleTimeString("en-US",{timeZone:"America/New_York",hour:"numeric",minute:"2-digit"}):"?"}
function setOpts(sel,vals,extra){const cur=sel.value,first=sel.options[0].outerHTML;
 sel.innerHTML=first+[...new Set([...(extra||[]),...vals.filter(Boolean)])].sort().map(v=>"<option>"+esc(v)+"</option>").join("");sel.value=cur}

function render(){
 const a=$("fa").value,t=$("ft").value,q=$("q").value.trim().toLowerCase();
 const r=data.calls.filter(c=>(!a||c.agency===a)&&(!t||c.type===t)&&(!q||(c.type+" "+c.address+" "+c.status+" "+c.agency).toLowerCase().includes(q)));
 r.sort((x,y)=>{const A=x[sk],B=y[sk];if(sk==="ts")return((A||0)-(B||0))*sd;return String(A||"").localeCompare(String(B||""),undefined,{numeric:true})*sd});
 $("cnt").textContent=r.length+" of "+data.calls.length+" calls shown";
 document.querySelectorAll("th").forEach(th=>{const on=th.dataset.k===sk;th.className=on?"sorted "+(sd>0?"asc":"desc"):""});
 const fresh=Date.now()/1000-600;
 $("tb").innerHTML=r.map((c,i)=>{const pin=c.lat&&c.lon;
  return '<tr data-i="'+esc(c.source+"|"+c.id+"|"+c.address)+'"'+(pin?' class="has-pin" title="Click to show on map"':"")+">"+
  '<td><span class="tag" style="background:'+colorOf(c)+'">'+esc(c.agency)+"</span></td>"+
  '<td data-l="Type">'+esc(c.type)+(c.ts&&c.ts>fresh?' <span class="new">NEW</span>':"")+"</td>"+
  '<td data-l="Where">'+esc(c.address)+(c.precision==="grid"?' <span class="mut">(grid area)</span>':"")+"</td>"+
  '<td data-l="When">'+esc(clock(c.ts))+' <span class="mut">'+esc(ago(c.ts))+"</span></td>"+
  '<td class="mut" data-l="Status">'+esc(c.status)+"</td></tr>"}).join("")||'<tr><td colspan="5" class="mut">No matching calls</td></tr>';
 lay.clearLayers();markers={};
 r.filter(c=>c.lat&&c.lon).forEach(c=>{
  const approx=c.precision&&c.precision!=="exact";
  const m=L.circleMarker([c.lat,c.lon],{radius:8,color:colorOf(c),weight:2,fillOpacity:.7,dashArray:approx?"3":null})
   .bindPopup("<b>"+esc(c.type)+"</b><br>"+esc(c.agency)+"<br>"+esc(c.address)+"<br>"+esc(clock(c.ts))+" ("+esc(ago(c.ts))+")<br><small>"+esc(c.status)+"</small>"+(approx?"<br><i>Approximate location</i>":"")).addTo(lay);
  markers[c.source+"|"+c.id+"|"+c.address]=m});
}

function renderSources(){
 $("srcs").innerHTML=Object.values(data.sources).map(s=>{
  let line;
  if(s.hidden)line='<span class="bad">&#9679; Feed down &mdash; calls hidden</span>';
  else if(!s.updated)line='<span class="warnc">&#9679; Waiting for first update&hellip;</span>';
  else if(s.stale||!s.ok)line='<span class="warnc">&#9679; Delayed &mdash; showing last good data ('+s.count+")</span>";
  else line='<span class="ok">&#9679; '+s.count+" active</span>";
  const err=(!s.ok&&s.error)?'<br><span class="mut">'+esc(s.error)+"</span>":"";
  const upd=s.age!=null?"Updated "+(s.age<90?s.age+" s":Math.round(s.age/60)+" min")+" ago":"Never updated";
  return '<div class="src"><a href="'+esc(safeUrl(s.link))+'" target="_blank" rel="noopener noreferrer">'+esc(s.name)+"</a><br>"+line+err+'<br><span class="mut">'+upd+"</span></div>"}).join("");
}

function banner(msg){const b=$("alert");if(msg){b.textContent=msg;b.hidden=false}else b.hidden=true}

async function load(){
 try{
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),15000);
  const res=await fetch("api/calls",{cache:"no-store",signal:ctl.signal});clearTimeout(to);
  if(!res.ok)throw new Error("HTTP "+res.status);
  data=await res.json();lastOk=Date.now();
  $("gen").textContent="updated "+new Date(data.generated_ts*1000).toLocaleTimeString("en-US",{timeZone:"America/New_York"})+" ET \u00b7 refreshes every "+data.refresh+"s";
  $("ver").textContent="v"+data.version;
  const down=Object.values(data.sources).filter(s=>s.hidden||!s.ok||s.stale);
  banner(down.length?"Some sources are delayed or unavailable ("+down.map(s=>s.name.split(" (")[0]).join("; ")+"). Missing calls here does not mean there are none.":"");
  renderSources();
  setOpts($("fa"),data.calls.map(c=>c.agency),["Clearwater PD"]);setOpts($("ft"),data.calls.map(c=>c.type));
  render();
 }catch(e){
  const mins=lastOk?Math.round((Date.now()-lastOk)/60000):null;
  $("gen").textContent="can't reach server";
  banner("Can't reach the dashboard server right now"+(mins!=null?" - the list below is "+mins+" min old.":". If this site was asleep, wait a minute and it will reload by itself."));
 }
}
function schedule(){clearInterval(timer);timer=setInterval(()=>{if(!document.hidden)load()},45000)}
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&Date.now()-lastOk>30000)load()});
document.querySelectorAll("th").forEach(th=>th.onclick=()=>{const k=th.dataset.k;sd=sk===k?-sd:(k==="ts"?-1:1);sk=k;render()});
["fa","ft","q"].forEach(i=>$(i).addEventListener("input",render));
$("tb").addEventListener("click",e=>{const tr=e.target.closest("tr[data-i]");if(!tr)return;const m=markers[tr.dataset.i];if(m){map.setView(m.getLatLng(),Math.max(map.getZoom(),14));m.openPopup();$("map").scrollIntoView({block:"nearest",behavior:"smooth"})}});
load();schedule();
})();
