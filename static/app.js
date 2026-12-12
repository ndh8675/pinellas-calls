(function(){
"use strict";
const $=id=>document.getElementById(id);
const COLORS={"Law enforcement":"#2563eb","Fire/EMS":"#dc2626","Traffic":"#d97706"},CPD="#0e7490";
const colorOf=c=>c.source==="cpd"?CPD:(COLORS[c.category]||"#475467");
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const safeUrl=u=>/^https:\/\//.test(u)?u:"#";
let data={calls:[],sources:{}},sk="ts",sd=-1,lastOk=0,timer=null,markers={};
const groups={};          // group key -> {marker, calls:[callKey,...], center}
const groupOf={};         // call key -> group key
const keyOf=c=>c.source+"|"+c.id+"|"+c.address;
const HIT=36;             // marker touch target in px (visible dot is 16 px)

const map=L.map("map",{zoomControl:false}).setView([27.88,-82.75],10);
L.control.zoom({position:"bottomright"}).addTo(map);   // bottom-right keeps the top corners clear for popup close buttons on narrow screens
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{maxZoom:18,attribution:"&copy; OpenStreetMap contributors"}).addTo(map);
const lay=L.layerGroup().addTo(map);
const lg=L.control({position:"bottomleft"});
lg.onAdd=()=>{const d=L.DomUtil.create("div","legend");
 d.innerHTML=[["#2563eb","Law enforcement (Sheriff etc.)"],[CPD,"Clearwater PD"],["#dc2626","Fire/EMS"],["#d97706","FHP traffic"]].map(([c,l])=>'<i style="background:'+c+'"></i>'+l).join("<br>")+"<br><em>Dashed = approximate</em><br><em>Number = several calls here; tap to list them</em>";return d};
lg.addTo(map);
$("map").insertAdjacentElement("afterend",lg.getContainer());   // legend sits below the map so it never covers dots or popups

function ago(ts){if(!ts)return"";const m=Math.max(0,Math.round((Date.now()/1000-ts)/60));if(m<1)return"just now";if(m<60)return m+" min ago";const h=Math.floor(m/60);return h+" h "+(m%60)+" min ago"}
function clock(ts){return ts?new Date(ts*1000).toLocaleTimeString("en-US",{timeZone:"America/New_York",hour:"numeric",minute:"2-digit"}):"?"}
function dayOf(ts){return ts?new Date(ts*1000).toLocaleDateString("en-US",{timeZone:"America/New_York"}):""}
function when(ts){
 if(!ts)return"Time unknown";
 const today=dayOf(Date.now()/1000)===dayOf(ts);
 return (today?"":new Date(ts*1000).toLocaleDateString("en-US",{timeZone:"America/New_York",month:"short",day:"numeric"})+", ")+clock(ts)+" ET ("+ago(ts)+")";
}
function setOpts(sel,vals,extra){const cur=sel.value,first=sel.options[0].outerHTML;
 sel.innerHTML=first+[...new Set([...(extra||[]),...vals.filter(Boolean)])].sort().map(v=>"<option>"+esc(v)+"</option>").join("");sel.value=cur}

// ---------- popup content (every feed value is escaped) ----------
function callHtml(c,byKey){
 const approx=c.precision&&c.precision!=="exact";
 const st=String(c.status||"").trim();
 const stLabel=/^units:/i.test(st)?"Units":"Status / units";
 const stVal=st.replace(/^units:\s*/i,"");
 return '<div class="pop-call">'+
  '<div class="pop-type">'+esc(c.type||"Unknown call type")+"</div>"+
  '<div><span class="tag" style="background:'+colorOf(c)+'">'+esc(c.agency)+"</span></div>"+
  '<div class="pop-row"><b>Location:</b> '+esc(c.address||"Not given")+(approx?' <span class="mut">'+(c.precision==="grid"?"(grid area, approximate)":"(approximate)")+"</span>":"")+"</div>"+
  '<div class="pop-row"><b>Received:</b> <span data-ts="'+esc(c.ts||"")+'">'+esc(when(c.ts))+"</span></div>"+
  (stVal?'<div class="pop-row"><b>'+stLabel+':</b> '+esc(stVal)+"</div>":"")+
  (c.id?'<div class="pop-row"><b>Incident #:</b> '+esc(c.id)+"</div>":"")+
  "</div>";
}
function popupHtml(keys,byKey){
 const cs=keys.map(k=>byKey[k]).filter(Boolean);
 const head=cs.length>1?'<div class="pop-head">'+cs.length+" calls at this spot</div>":"";
 return '<div class="pop">'+head+cs.map(c=>callHtml(c,byKey)).join("")+"</div>";
}

// ---------- markers: kept between refreshes so an open popup stays open ----------
function icon(cs){
 const approx=cs.some(c=>c.precision&&c.precision!=="exact");
 const colors=[...new Set(cs.map(colorOf))];
 const bg=colors.length===1?colors[0]:"conic-gradient("+colors.map((c,i)=>c+" "+(i*100/colors.length)+"% "+((i+1)*100/colors.length)+"%").join(",")+")";
 const n=cs.length>1?'<b class="pin-n">'+cs.length+"</b>":"";
 return L.divIcon({className:"pin-wrap",iconSize:[HIT,HIT],iconAnchor:[HIT/2,HIT/2],popupAnchor:[0,-10],
  html:'<span class="pin'+(approx?" approx":"")+'" style="--c:'+bg+'"></span>'+n});
}

// Group calls whose dots overlap on screen at the current zoom, so stacked calls share one marker/popup listing all of them.
function cluster(list){
 const pts=list.map(c=>({c,k:keyOf(c),p:map.latLngToLayerPoint([c.lat,c.lon])}));
 const parent=pts.map((_,i)=>i);
 const find=i=>{while(parent[i]!==i){parent[i]=parent[parent[i]];i=parent[i]}return i};
 const R=20;
 for(let i=0;i<pts.length;i++)for(let j=i+1;j<pts.length;j++)
  if(Math.abs(pts[i].p.x-pts[j].p.x)<R&&Math.abs(pts[i].p.y-pts[j].p.y)<R&&pts[i].p.distanceTo(pts[j].p)<R)parent[find(i)]=find(j);
 const by={};
 pts.forEach((p,i)=>{const r=find(i);(by[r]=by[r]||[]).push(p)});
 return Object.values(by).map(g=>{
  g.sort((a,b)=>(b.c.ts||0)-(a.c.ts||0));
  const lat=g.reduce((s,p)=>s+p.c.lat,0)/g.length,lon=g.reduce((s,p)=>s+p.c.lon,0)/g.length;
  return {keys:g.map(p=>p.k).sort(),calls:g.map(p=>p.c),center:[lat,lon]};
 });
}

let visible=[];           // currently shown, located calls
function syncMarkers(){
 const byKey={};data.calls.forEach(c=>byKey[keyOf(c)]=c);
 // remember what the open popup was showing, so it can follow its calls into a new group
 const open=map._popup&&map.hasLayer(map._popup)?map._popup:null;
 let openKeys=null;
 if(open)for(const gk in groups)if(groups[gk].marker.getPopup()===open)openKeys=groups[gk].keys;
 const cs=cluster(visible);
 const seen={};
 for(const k in groupOf)delete groupOf[k];
 cs.forEach(g=>{
  const gk=g.keys.join("\n");seen[gk]=1;
  g.keys.forEach(k=>{groupOf[k]=gk});
  let G=groups[gk];
  if(G){
   G.center=g.center;G.marker.setLatLng(g.center);
   const html=popupHtml(g.keys,byKey);
   if(G.html!==html){G.html=html;G.marker.setPopupContent(html)}
   const sig=JSON.stringify(g.calls.map(c=>[colorOf(c),c.precision]));
   if(G.sig!==sig){G.sig=sig;G.marker.setIcon(icon(g.calls))}
  }else{
   const m=L.marker(g.center,{icon:icon(g.calls),keyboard:true,title:g.calls.length>1?g.calls.length+" calls here - tap for details":(g.calls[0].type||"Call")+" - tap for details",
     alt:g.calls.length>1?g.calls.length+" calls at this location":"Call: "+(g.calls[0].type||"")});
   const html=popupHtml(g.keys,byKey);
   m.bindPopup(html,{maxWidth:300,minWidth:200,autoPanPadding:[12,12]});
   m.addTo(lay);
   G=groups[gk]={marker:m,keys:g.keys,center:g.center,html,sig:JSON.stringify(g.calls.map(c=>[colorOf(c),c.precision]))};
  }
  g.keys.forEach(k=>markers[k]=G.marker);
 });
 for(const gk in groups)if(!seen[gk]){
  const G=groups[gk];
  // if this group held the open popup, hand it to whichever new group contains those calls
  if(openKeys&&G.keys.some(k=>openKeys.includes(k))){
   const nk=openKeys.concat(G.keys).map(k=>groupOf[k]).find(Boolean);
   if(nk&&groups[nk])groups[nk].marker.openPopup();
  }
  lay.removeLayer(G.marker);delete groups[gk];
 }
}
map.on("zoomend",()=>{syncMarkers();if(pendingOpen){const k=pendingOpen;pendingOpen=null;openFor(k)}});

function render(){
 const a=$("fa").value,t=$("ft").value,q=$("q").value.trim().toLowerCase();
 const r=data.calls.filter(c=>(!a||c.agency===a)&&(!t||c.type===t)&&(!q||(c.type+" "+c.address+" "+c.status+" "+c.agency).toLowerCase().includes(q)));
 r.sort((x,y)=>{const A=x[sk],B=y[sk];if(sk==="ts")return((A||0)-(B||0))*sd;return String(A||"").localeCompare(String(B||""),undefined,{numeric:true})*sd});
 $("cnt").textContent=r.length+" of "+data.calls.length+" calls shown";
 document.querySelectorAll("th").forEach(th=>{const on=th.dataset.k===sk;th.className=on?"sorted "+(sd>0?"asc":"desc"):""});
 const fresh=Date.now()/1000-600;
 $("tb").innerHTML=r.map((c,i)=>{const pin=c.lat&&c.lon;
  return '<tr data-i="'+esc(keyOf(c))+'"'+(pin?' class="has-pin" title="Click to show on map"':"")+">"+
  '<td><span class="tag" style="background:'+colorOf(c)+'">'+esc(c.agency)+"</span></td>"+
  '<td data-l="Type">'+esc(c.type)+(c.ts&&c.ts>fresh?' <span class="new">NEW</span>':"")+"</td>"+
  '<td data-l="Where">'+esc(c.address)+(c.precision==="grid"?' <span class="mut">(grid area)</span>':"")+"</td>"+
  '<td data-l="When">'+esc(clock(c.ts))+' <span class="mut">'+esc(ago(c.ts))+"</span></td>"+
  '<td class="mut" data-l="Status">'+esc(c.status)+"</td></tr>"}).join("")||'<tr><td colspan="5" class="mut">No matching calls</td></tr>';
 markers={};
 visible=r.filter(c=>c.lat&&c.lon);
 syncMarkers();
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
let pendingOpen=null;   // call key whose popup should open once a list-click zoom finishes regrouping
function openFor(k){const m=markers[k];if(m&&m._map)m.openPopup()}
$("tb").addEventListener("click",e=>{const tr=e.target.closest("tr[data-i]");if(!tr)return;const k=tr.dataset.i,m=markers[k];if(!m)return;
 const z=Math.max(map.getZoom(),15),zooming=z!==map.getZoom();
 if(zooming)pendingOpen=k;
 map.setView(m.getLatLng(),z);
 if(!zooming)openFor(k);
 $("map").scrollIntoView({block:"nearest",behavior:"smooth"})});
// keep "x min ago" in an open popup current between refreshes
setInterval(()=>{document.querySelectorAll(".leaflet-popup [data-ts]").forEach(el=>{const ts=Number(el.dataset.ts);if(ts)el.textContent=when(ts)})},30000);
load();schedule();
})();
