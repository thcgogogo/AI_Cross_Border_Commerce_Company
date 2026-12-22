"use strict";
const $ = s=>document.querySelector(s);
let zh = localStorage.language==="zh", page="home", key="", index={}, data=null, seq=0, stale=true;
let filter={flow:"",state:"",company:"",search:""};
const tr=(en,cn)=>zh?cn:en;
const esc=x=>String(x??"").replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const code=x=>esc(String(x).slice(0,9));
const title=x=>String(x).replaceAll("_"," ").toLowerCase().replace(/^./,s=>s.toUpperCase());
const flowName=x=>({
 report:tr("Business report","经营报告"),settlement:tr("Settlement","结算核对"),ar:tr("Receivables","应收账款"),
 cash:tr("Cash position","现金位置"),market_intel:tr("Market intel","市场情报"),import:tr("Data import","历史导入"),
 threeflow:tr("Trade matching","三流合一"),rebate:tr("Export rebate","出口退税"),invoice:tr("Invoice audit","发票审核"),
 vatexempt:tr("VAT exemption","无票免税"),operator:tr("Daily operator month","每日事项（30 天）")
}[x]||x);
const issueLabel=(x)=>({
 "ar.future":tr("Aging date moved forward","账龄日期提前"),
 "market_intel.future":tr("Future article included","收录未来日期文章"),
 "vatexempt.blank":tr("Blank registration accepted","空白登记判为符合")
}[x.id]||flowName(x.flow)+" · "+title(x.name));
const tag=x=>zh?({pass:"通过",fail:"未通过",running:"运行中",completed:"已完成",queued:"排队中",inconclusive:"未确认",paused:"暂停",cancelled:"已取消",blocked:"已阻止",interrupted:"已中断",unmeasured:"未评估",standard:"标准",exception:"异常",recovery:"恢复",fusion:"Fusion",full:"完整",smoke:"快速",pilot:"试点",regression:"回退",no_measured_gain:"无明显改进",improved:"已改进"}[String(x).toLowerCase()]||title(x)):title(x);
const icons={
 home:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
 tests:"M9 5h11M9 12h11M9 19h11M3 5l1 1 2-2M3 12l1 1 2-2M3 19l1 1 2-2",
 companies:"M4 21V4l10-2v19M14 8h6v13M2 21h20M8 7h2M8 11h2M8 15h2M17 12h.01M17 16h.01",
 history:"M3 12a9 9 0 1 0 2-6L3 9m0-6v6h6m3-2v5l4 2",
 shield:"M12 2l8 3v6q0 7-8 11-8-4-8-11V5zM8.5 12l2.5 2.5L16 9",
 compare:"M5 4h5v16H5zM14 4h5v16h-5z", arrow:"M9 6l6 6-6 6",plus:"M12 5v14M5 12h14",
 close:"M6 6l12 12M18 6L6 18", replay:"M3 12a9 9 0 1 0 3-7L3 9m0-6v6h6",
 warn:"M12 8v5m0 3v1M12 2L1 21h22z",down:"M12 3v13M6 10l6 6 6-6M4 19v2h16v-2",
};
const icon=(id,n=17)=>`<svg width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[id]}"/></svg>`;
const status=(x,kind="")=>`<span class="pill ${kind||({pass:"good",fail:"bad",running:"info",REGRESSION:"bad",BLOCKED:"bad",INCONCLUSIVE:"caution",IMPROVED:"good"}[x]||"")}"><b class="dot"></b>${esc(tag(x))}</span>`;
const option=(v,label,current)=>`<option value="${esc(v)}" ${v===current?"selected":""}>${esc(label)}</option>`;
const when=t=>new Date(t).toLocaleString(zh?"zh-CN":"en-GB",{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit"});
const flows=()=>Object.keys(index.targets||{});
const grouped=flow=>data.rows.filter(r=>r.flow===flow);
const stateCount=(rows,s)=>rows.filter(r=>r.state===s).length;
const heading=(name,more="")=>`<div class="heading spread"><h2>${name}</h2>${more}</div>`;
const view=(x)=>Array.isArray(x)&&x.length&&x.every(v=>typeof v==="string")?x.map(esc).join("<br>"):esc(typeof x==="string"? x:JSON.stringify(x));
const api=async(path,post)=>{
 const response=await fetch("/api/runs"+path,post?{method:"POST",headers:{"Content-Type":"application/json","X-Lab":index.token},body:JSON.stringify(post)}:{signal:AbortSignal.timeout(8000)});
 if(!response.ok)throw Error((await response.json().catch(()=>({}))).error||"Unavailable · "+response.status);
 return response.json();
};
const isActive=x=>["queued","running","paused"].includes(x?.state);
const pages=()=>({home:tr("Overview","总览"),tests:tr("Scenarios","测试场景"),compare:tr("Comparison","版本对比"),companies:tr("Companies","虚拟公司"),history:tr("Run history","运行历史"),shield:tr("Integrity","完整性")});
function sidebar(){
 $("#sidebar").innerHTML=`<div class="brand"><svg viewBox="0 0 36 40" width="34" height="38" aria-hidden="true"><path fill="#5de0c1" d="M18 1L35 10 18 19 1 10Z"/><path fill="#fafcfd" d="M1 14l15 8v16L1 30z"/><path fill="#6ca5e9" d="M20 22l15-8v6l-15 8zm0 10 15-8v6l-15 8z"/></svg>
 <div>Company Lab<small>Tangent AI</small></div></div>
 <div class="navcap">${tr("Evaluation","评估")}</div><nav>${Object.entries(pages()).map(([id,label])=>`<button data-page="${id}" class="${id===page?"active":""}">${icon(id)}${label}</button>`).join("")}</nav>
 <div class="local"><span>${icon("shield")}${tr("Offline simulation","离线模拟")}</span><small>${tr("Synthetic sellers and simulated model responses","模拟卖家与模型回复")}</small></div>`;
}
function bar(){
 $("#bar").innerHTML=`<span class="eyebrow hideSmall">${tr("Run","运行")}</span>
 ${index.runs?.length?`<select aria-label="Run" id="pick">${index.runs.map(x=>option(x.key,when(x.started)+" · "+x.key.slice(0,5),key)).join("")}</select>`:""}
 <span class="hideSmall">${stale?status("Stale","bad"):`<span class="ok row"><i class="dot"></i>${tr("Synced","已同步")}</span>`}</span>
 <span class="spacer"></span><button data-action="language" class="btn">${tr("中文","EN")}</button>
 <button class="btn primary" data-action="new" ${stale||index.runs?.some(isActive)?"disabled":""}>${icon("plus")}${tr("New run","新建模拟")}</button>`;
}
function intro(){
 let r=data;
 const buttons=isActive(r)?`<button class="btn" data-action="${r.state==="paused"?"resume":"pause"}">${r.state==="paused"?tr("Resume","继续"):tr("Pause","暂停")}</button><button class="btn" data-action="cancel">${tr("Cancel","取消")}</button>`:
 `<button class="btn" data-action="replay" ${!r.manifest?.plan?"disabled":""}>${icon("replay")}${tr("Replay","重放")}</button><a class="btn" href="/api/runs/${r.key}/evidence" download="run-${r.key}.json">${icon("down")}${tr("Evidence","证据")}</a>`;
 return `<div class="spread"><div><div class="row"><h1>${page==="home"?tr("Evaluation overview","评估总览"):pages()[page]}</h1>${status(r.verdict||r.state)}</div>
 <p class="sub">${tag(r.config.scope)} · ${tag(r.config.mode)} · ${tr("Seed","种子")} ${r.config.seed} · ${r.manifest.companies?.length||0} ${tr("virtual companies","家虚拟公司")} · ${tag(r.state)}</p></div>
 <div class="row">${buttons}</div></div>
 ${r.state!=="completed"&&r.reasons.length?`<div class="note bad section">${esc(r.reasons.join(" · "))}</div>`:""}`;
}
function overview(){
 const r=data,c=r.counts,n=r.planned;
 const errors=r.rows.filter(x=>x.state==="fail"||x.state==="inconclusive"||x.baseline?.state==="inconclusive");
 const common=errors.filter(x=>x.state==="fail"&&x.baseline?.state==="fail").length;
 const times=r.rows.filter(x=>x.candidate).map(x=>x.candidate.ms).sort((a,b)=>a-b);
 const median=(times[Math.floor((times.length-1)/2)] + times[Math.floor(times.length/2)])/2;
 const stat=(label,amount,desc,cls="")=>`<div class="stat"><span class="eyebrow">${label}</span><span class="figure ${cls}">${amount}</span><small>${desc}</small></div>`;
 return `<div class="summary card section">
 ${stat(tr("Cases evaluated","已评估"),`${r.done} <i>/ ${n}</i>`,`<div class="track">${["pass","fail","inconclusive"].map(k=>`<i class="${k}" style="width:${100*c[k]/(n||1)}%"></i>`).join("")}</div>`)}
 ${stat(tr("Passed","通过"),c.pass,tr("Working copy","本地副本"),"ok")}
 ${stat(tr("Failed","失败"),c.fail,common+" "+tr("also on baseline","基准也失败"),c.fail?"weak":"")}
 ${stat(tr("Median time","中位用时"),times.length?Math.round(median)+" <i>ms</i>":"—",tr("Per candidate case","每个候选场景"))}
 </div>
 ${isActive(r)||c.inconclusive+c.unmeasured?`<div class="note">${esc(r.active||tag(r.state))} · ${c.queued} ${tr("queued","排队中")} · ${c.inconclusive+c.unmeasured} ${tr("unconfirmed","未确认")}</div>`:""}
 <div class="grid section"><section class="card">
 ${heading(tr("Workflow coverage","工作流覆盖"),`<div class="legend">${["pass","fail","queued"].map(k=>`<span><i class="cell ${k}"></i>${tag(k)}</span>`).join("")}</div>`)}
 <div class="matrix"><div class="lane head">${["",tag("standard"),tag("exception"),tag("recovery"),tr("Pass","通过")].map(w=>`<span class="eyebrow">${w}</span>`).join("")}</div>
 ${flows().map(f=>{
 const rows=grouped(f);if(!rows.length)return "";
 return `<div class="lane"><button data-filter="${f}">${flowName(f)}</button>
 ${["standard","exception","recovery"].map((k,i)=>`<div class="cells" style="--n:${[6,12,6][i]}">${rows.filter(x=>x.family===k).map(x=>`<button class="cell ${x.state}" data-case="${x.id}" title="${x.id} · ${tag(x.state)}" aria-label="${x.id} · ${tag(x.state)}"></button>`).join("")}</div>`).join("")}
 <span class="mono ${stateCount(rows,"fail")?"weak":""}">${stateCount(rows,"pass")}/${rows.length}</span></div>`}).join("")}
 </div><div class="note spread"><span>${tr("Each cell opens a scenario and its evidence.","点击方格查看场景和证据。")}</span><button class="link" data-page="tests">${tr("All cases","全部场景")} ${icon("arrow",14)}</button></div></section>
 <div class="stack"><section class="card">
 ${heading(tr("Needs review","需复核"),status(errors.length+" "+tr("cases","项"),errors.length?"bad":""))}
 ${errors.slice(0,5).map(x=>`<button class="line" data-case="${x.id}"><span class="tile bad">${icon("warn")}</span><span><strong>${esc(issueLabel(x))}</strong><small>${flowName(x.flow)} · ${tr("Day","天")} ${x.day}</small></span>${icon("arrow",15)}</button>`).join("")||`<p class="pad muted">${tr("No failed cases recorded.","暂无失败场景。")}</p>`}
 ${common?`<p class="note">${tr("Both versions failed these shared cases. Review them before approving any gain.","基准和候选版本均出现失败，需人工复核。")}</p>`:""}</section>
 <section class="card">${heading(tr("Version check","版本检查"),icon("compare"))}
 <div class="pad"><div class="spread"><span>${tr("Pinned baseline","固定基准")}</span><b class="mono">${code(r.manifest.baseline)}</b></div>
 <div class="spread section"><span>${tr("Working copy","本地副本")}</span><b class="mono">${code(r.manifest.sources?.candidate)}</b></div>
 <div class="spread section"><span>${tr("Evidence log","记录完整性")}</span>${status(tr("Verified","已核验"),"good")}</div>
 <button class="link section" data-page="compare">${tr("Compare results","查看对比")}${icon("arrow",14)}</button></div></section></div></div>`;
}

function table(labels,rows){
 return `<div class="card table"><table><thead><tr>${labels.map(x=>`<th>${x}</th>`).join("")}</tr></thead>
 <tbody>${rows.map(cells=>`<tr>${cells.map(x=>`<td>${x}</td>`).join("")}</tr>`).join("")}</tbody></table>${rows.length?"":`<p class="pad">${tr("No matching cases.","无匹配场景。")}</p>`}</div>`;
}
const pick=(name,all,choices)=>`<select data-field="${name}" aria-label="${name}">${option("",all,filter[name])}${choices.map(([k,v])=>option(k,v,filter[name])).join("")}</select>`;
function filtered(){
 let selected=data.rows.filter(r=>["company","flow","state"].every(k=>!filter[k]||filter[k]===r[k])&&
    (r.id+" "+flowName(r.flow)+" "+issueLabel(r)).toLowerCase().includes(filter.search.toLowerCase()));
 return table([tr("Scenario","场景"),tr("Day","日期"),tr("Company","公司"),tr("Group","分组"),tr("Baseline","基准"),tr("Candidate","候选"),"ms"],
 selected.map(r=>[`<button class="link" data-case="${r.id}">${flowName(r.flow)} · ${title(r.name)}</button>`,
 r.day,index.profiles[r.company][0],tag(r.family),r.baseline?status(r.baseline.state):"—",status(r.state),r.candidate?.ms??"—"]));
}
function tests(){
 return `<div class="filter"><input data-field="search" value="${esc(filter.search)}" placeholder="${tr("Find a scenario","搜索场景")}">
 ${pick("flow",tr("All workflows","全部工作流"),flows().map(x=>[x,flowName(x)]))}
 ${pick("company",tr("All companies","全部公司"),(data.manifest.companies||[]).map(x=>[x.code,x.name]))}
 ${pick("state",tr("All results","全部结果"),Object.keys(data.counts).map(x=>[x,tag(x)]))}
 </div><div id="results">${filtered()}</div>`;
}
function comparison(){
 return `<div class="section stack"><p class="muted">${tr("Matched scenarios. Counts show passed cases out of all planned cases. A gain cannot cancel a failure.","配对场景，显示通过数和计划数。改进不能抵消失败。")}</p>`+
 table([tr("Workflow","工作流"),tr("Baseline","基准"),tr("Candidate","候选"),tr("Gained","新增达标"),tr("Lost","丢失达标"),tr("Shared failures","共有失败")],
 flows().filter(f=>grouped(f).length).map(f=>{
 const all=grouped(f),rows=all.filter(x=>x.candidate);
 const count=s=>rows.filter(x=>x[s].state==="pass").length+"/"+all.length;
 const gain=rows.filter(x=>!x.baseline.objective&&x.candidate.objective),lost=rows.filter(x=>x.baseline.objective&&!x.candidate.objective);
 const button=cases=>cases.length?`<button class="link" data-case="${cases[0].id}">${cases.length} ${icon("arrow",12)}</button>`:"0";
 return [`<button class="link" data-filter="${f}">${flowName(f)}</button>`,count("baseline"),count("candidate"),button(gain),button(lost),button(rows.filter(x=>x.state==="fail"&&x.baseline.state==="fail"))];
 })) + `<p class="muted">${tr("Gained and lost refer to individual outcome checks. A workflow improves only when its full objective is met.","每一项达标变化都单独统计。工作流须满足全部目标。")}</p></div>`;
}
const amount=n=>"¥"+(n/100).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
function companies(){
 return `<div class="section stack"><p class="muted">${tr("Day 90 closing balances · synthetic CNY ledger","第 90 天期末余额 · 模拟人民币账簿")}</p>`+
 table([tr("Company","公司"),tr("Channel","渠道"),tr("Orders","订单"),tr("Stock","库存"),tr("Bank","银行余额"),tr("Clearing","结算中")],
 (data.manifest.companies||[]).map(c=>[`<button class="link" data-company="${c.code}">${c.name}</button><br><small>${c.city}</small>`,
 c.channel,c.total_orders,c.closing.units,amount(c.closing.bank),amount(c.closing.clearing)]))+"</div>";
}
function integrity(){
 const m=data.manifest;
 const fields={"Protected files":m.protected_count,Baseline:m.baseline,Source:m.sources?.candidate,Evaluator:m.evaluator,Plan:m.plan,Protected:m.protected,
    Environment:(m.system||"")+" "+(m.python||""),Sequence:data.seq,Head:data.head};
 return `<div class="section card">${heading(tr("Evidence integrity","证据完整性"),status(tr("Verified","已核验"),"good"))}
 <div class="pad"><p>${tr("The event chain has been verified. Protected source files are compared before execution. Simulation results never authorize a release.","事件链已核验。执行前检查保护文件。模拟结果不能批准发布。")}</p>
 <dl>${Object.entries(fields).map(([k,v])=>`<dt>${k}</dt><dd>${esc(v)||"—"}</dd>`).join("")}</dl></div></div>`;
}
function historyView(){
 return `<p class="sub section">${tr("Local execution history · most recent 100 runs","本地执行历史 · 最近 100 次")}</p><div class="section">`+table([tr("Started","开始"),"ID",tr("Suite","范围"),tr("Mode","模式"),tr("Seed","种子"),tr("Execution","执行")],index.runs.map(x=>[
 `<button class="link" data-run="${x.key}">${when(x.started)}</button>`,code(x.key),tag(x.config.scope),tag(x.config.mode),x.config.seed,status(x.state)]))+"</div>";
}
function paint(){
 sidebar();bar();
 let el=$("#main");
 if(!data){el.innerHTML=`<div class="card empty">${icon("companies",42)}<h1>${tr("Run a virtual company","运行虚拟公司")}</h1>
 <p class="sub">${tr("Compare the checkout with the pinned version on synthetic commerce documents.","通过模拟商业单据比较当前版本和固定基准版本。")}</p>
 <button class="btn primary" data-action="new">${tr("Start a simulation","开始模拟")}</button></div>`;return}
 el.innerHTML=intro()+({home:overview,tests,companies,history:historyView,compare:comparison,shield:integrity}[page])();
}
function show(name,html){
 const box=$("#panel");
 box.innerHTML=`<div class="heading spread"><h1 id="panel-title">${esc(name)}</h1><button class="btn" aria-label="Close" data-action="close">${icon("close")}</button></div><div class="pad stack">${html}</div>`;
 if(!box.open)box.showModal();
 box.scrollTop=0;
}
function form(){
 const choice=(name,label,choices,initial)=>`<label>${label}<select name="${name}">${choices.map(([v,t])=>option(v,t,initial)).join("")}</select></label>`;
 show(tr("New simulation","新建模拟"),`<p class="muted">${tr("The same documents run against both versions in disposable offline environments.","两个版本在隔离的离线环境中运行相同单据。")}</p>
 <form id="config">
 ${choice("scope",tr("Scenario suite","场景套件"),[["full",tr(`All ${index.suites.full} scenarios`,`全部 ${index.suites.full} 个场景`)],["smoke",tr(`${index.suites.smoke} workflow checks`,`${index.suites.smoke} 个工作流快速检查`)],["pilot",tr(`${index.suites.pilot} settlement cases`,`${index.suites.pilot} 个结算场景`)],...flows().filter(f=>f!=="settlement").map(x=>[x,flowName(x)])],"full")}
 ${choice("profile",tr("Company","公司"),[["all",tr("Rotate five profiles","轮换五家公司")],...Object.entries(index.profiles).map(([k,v])=>[k,v[0]])],"all")}
 ${choice("mode",tr("Workflow configuration","工作流配置"),[["fusion","Fusion"],["standard",tr("Standard","标准")]],"fusion")}
 <label>${tr("Reproduction seed","重现种子")}<input type="number" name="seed" min="0" max="2147483647" required value="42"></label>
 <button class="btn primary">${tr("Start simulation","开始模拟")}</button>
 </form>`)
}
const detail=(name,content)=>`<details><summary>${name}</summary><pre>${esc(JSON.stringify(content,null,2))}</pre></details>`;
async function inspect(id){
 const k=key,r=data.rows.find(x=>x.id===id);
 if(!r.candidate){show(id,tag(r.state));return}
 const pair=await api("/"+k+"/case/"+id);
 if(k!==key||stale)return;
 const a=pair.candidate,b=pair.baseline;
 const header=`<div class="spread"><div><h2>${esc(issueLabel(r))}</h2><p class="sub">${index.profiles[r.company][0]} · ${pair.documents.at} · ${r.id}</p></div>${status(r.state)}</div>`;
 const rows=a.grade.checks.map(c=>{
 const old=b.grade.checks.find(x=>x.key===c.key);
 return `<tr class="${c.ok?"":"bad"}"><td>${esc(c.key)}</td><td>${view(c.expected)}</td><td>${view(old?.actual)}</td><td>${view(c.actual)}</td></tr>`
 }).join("");
 show(flowName(r.flow),header+`<p class="note">${esc(index.targets[r.flow])}</p><div class="row">${status(a.grade.execution)}<small>${a.ms} ms · ${tr("Outcome met","目标达成")} ${a.grade.objective?"✓":"—"}</small></div>
 <table><thead><tr><th>${tr("Check","检查")}</th><th>${tr("Expected","预期")}</th><th>${tr("Baseline","基准")}</th><th>${tr("Candidate","候选")}</th></tr></thead><tbody>${rows}</tbody></table>
 ${detail(tr("Input documents","输入单据"),pair.documents)}${detail(tr("Workflow steps","工作流步骤"),a.observation.steps||[])}
 ${detail(tr("Candidate result","候选结果"),a.observation)}${detail(tr("Reference result","基准结果"),b.observation)}
 <small class="mono">${tr("Document digest","单据摘要")} · ${code(pair.document_sha256)}</small>`);
}
async function ledger(code){
 const k=key,w=await api("/"+key+"/company/"+code);
 if(k!==key||stale)return;
 const values=[],daily=Array(91).fill(0);
 for(const e of w.entries) daily[e.day]+=(Number(e.debit==="bank")-Number(e.credit==="bank"))*e.fen;
 let bank=0;
 for(let d=1;d<=90;d++){bank+=daily[d];values.push(bank)}
 const min=Math.min(...values),max=Math.max(...values);
 const points=values.map((v,i)=>[5+i*6,112-104*(v-min)/(max-min||1)]).join(" ");
 show(w.name,`<p class="muted">${w.city} · ${w.channel} · ${w.skus} SKUs · ${w.suppliers} ${tr("suppliers","供应商")}</p>
 <div class="card pad"><div class="spread"><h2>${tr("Bank balance","银行余额")}</h2><strong>${amount(bank)}</strong></div>
 <svg viewBox="0 0 545 120" width="100%" role="img" aria-label="90-day bank balance" class="section">
 <path d="M5 8H540M5 60H540M5 112H540" stroke="#dbe4ec" stroke-dasharray="4 4"/>
 <polyline points="${points}" stroke="#077766" stroke-linejoin="round" fill="none" stroke-width="2.5"/></svg>
 <div class="spread"><small>${tr("Day 1","第 1 天")}</small><small>${tr("Range","范围")} ${amount(min)} – ${amount(max)}</small><small>${tr("Day 90","第 90 天")}</small></div></div>
 <h2>${tr("90-day journal","90 天日记账")}</h2><table><thead><tr><th>${tr("Day","天")}</th><th>${tr("Entry","凭证")}</th><th>${tr("Account","账户")}</th><th>CNY</th></tr></thead>
 <tbody>${w.entries.map(e=>`<tr><td>${e.day}</td><td>${esc(e.id)}</td><td>${e.debit} ← ${e.credit}</td><td>${amount(e.fen)}</td></tr>`).join("")}</tbody></table>`);
}

let alertTimer;
function warn(error){
 const msg=String(error.message||error);
 if($("#panel").open){
   let line=$("#panel .problem");
   if(!line){line=document.createElement("p");line.className="pad bad problem";$("#panel").append(line)}
   line.textContent=msg;
 }else{
   clearTimeout(alertTimer);$("#notice").textContent=msg;
   alertTimer=setTimeout(()=>$("#notice").textContent="",6000);
 }
}
async function refresh(force=false){
 const ticket=++seq;
 try{
   const list=await api("");
   if(ticket!==seq)return;
   const current=key||list.runs[0]?.key||"";
   const next=current?await api("/"+current):null;
   if(ticket!==seq)return;
   const changed=force||stale||next?.head!==data?.head||next?.key!==data?.key||list.runs[0]?.key!==index.runs?.[0]?.key||list.runs[0]?.state!==index.runs?.[0]?.state;
   index=list;key=current;data=next;stale=false;$("#alert").hidden=true;
   if(changed){
     const typing=document.activeElement?.dataset.field;
     const pos=typing&&document.activeElement.selectionStart;
     paint();
     if(typing){
       const field=$('[data-field="'+typing+'"]');
       field?.focus({preventScroll:true});
       if(field&&pos!=null)field.setSelectionRange(pos,pos)
     }
   }
 }catch(err){
   if(ticket!==seq)return;
   stale=true;$("#alert").hidden=false;
   $("#alert").textContent=tr("Evidence unavailable. Results withheld. ","证据不可用。结果已隐藏。")+err.message;
   $("#panel").close();$("#main").replaceChildren();bar();
 }
}
function go(p){
 page=p;filter={flow:"",state:"",company:"",search:""};
 if(!stale)paint();window.scrollTo(0,0);
}
async function choose(id){
 ++seq;key=id;page="home";data=null;
 $("#panel").close();$("#main").replaceChildren();await refresh(true);
}
async function click(e){
 const btn=e.target.closest("button");if(!btn)return;
 const d=btn.dataset;
 if(d.page)return go(d.page);
 if(d.run)return choose(d.run);
 if(d.filter){go("tests");filter.flow=d.filter;paint();return}
 if(d.case)return inspect(d.case);
 if(d.company)return ledger(d.company);
 switch(d.action){
  case "close":$("#panel").close();break;
  case "language":zh=!zh;localStorage.language=zh?"zh":"en";document.documentElement.lang=zh?"zh-CN":"en";if(!stale)paint();break;
  case "new":form();break;
  case "replay":return choose((await api("",{replay:key})).key);
  case "pause":case "resume":case "cancel":
    await api("/"+key+"/"+d.action,{}); await refresh(true);break;
 }
}
document.addEventListener("click",e=>click(e).catch(warn));
document.addEventListener("change",e=>{
 if(e.target.id==="pick")choose(e.target.value)
});
document.addEventListener("input",e=>{
 const f=e.target.dataset.field;
 if(f){filter[f]=e.target.value;$("#results").innerHTML=filtered()}
});
document.addEventListener("submit",e=>{
 e.preventDefault();
 const fields=Object.fromEntries(new FormData(e.target));fields.seed=Number(fields.seed);
 api("",fields).then(r=>choose(r.key)).catch(warn)
});
document.documentElement.lang=zh?"zh-CN":"en";
async function poll(){await refresh();setTimeout(poll,isActive(data)?900:4500)}
poll();
