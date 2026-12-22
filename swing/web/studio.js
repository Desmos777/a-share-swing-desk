'use strict'

const select = selector => document.querySelector(selector)
const session = select('meta[name=session]').content
const modal = select('#modal')
const icons = {
  grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  flag:'M5 22V4c5-5 10 5 15 0v10c-5 5-10-5-15 0',
  history:'M3 12a9 9 0 1 0 2-6L3 8 M3 3v5h5 M12 7v5l3 2',
  wave:'M2 13h4l4-10 4 18 4-11 2 3h2',
  chart:'M3 3v17h18 M6 14l5-5 4 3 6-7 M17 5h4v4',
  layers:'M12 3 2 8l10 5 10-5z M2 12l10 5 10-5 M2 16l10 5 10-5',
  shield:'M12 2c3 2 6 3 9 3v6c0 5-4 9-9 11-5-2-9-6-9-11V5c3 0 6-1 9-3z M8 12l3 3 5-6',
  sliders:'M3 6h5 M12 6h9 M3 18h10 M17 18h4 M10 4a2 2 0 1 1 0 4 2 2 0 1 1 0-4 M15 16a2 2 0 1 1 0 4 2 2 0 1 1 0-4',
  calendar:'M3 5h18v16H3z M7 3v4 M17 3v4 M3 10h18 M8 14h2 M14 14h2 M8 17h2',
  refresh:'M3 10a9 9 0 0 1 15-5l3 3 M21 3v5h-5 M21 14a9 9 0 0 1-15 5l-3-3 M3 21v-5h5',
  save:'M12 3v12 M7 10l5 5 5-5 M4 15v5h16v-5',
  data:'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0V18a8 3 0 1 0 16 0V6 M4 12a8 3 0 1 0 16 0',
  wallet:'M3 7V6a2 2 0 0 1 2-2h13v3 M3 7h17v13H5a2 2 0 0 1-2-2z M20 11h-6v5h6',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6',
  menu:'M3 6h18 M3 12h18 M3 18h18', close:'M6 6l12 12 M6 18 18 6', right:'M9 5l7 7-7 7',
  info:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 11v5 M12 7v.1', arrow:'M5 12h14 M13 6l6 6-6 6',
  folder:'M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10H3z M4 10h16',
  focus:'M3 9V4h5 M16 4h5v5 M21 15v5h-5 M8 20H3v-5 M16 12a4 4 0 1 0-8 0 4 4 0 1 0 8 0'
}
const icon = key => `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[key] || icons.grid}"/></svg>`
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]))
const number = (value, digits=2) => value == null ? '—' : Number(value).toLocaleString('zh-CN',{minimumFractionDigits:digits, maximumFractionDigits:digits})
const yuan = value => value == null ? '—' : number(value/100)
const money = value => value == null ? '—' : `¥${yuan(value)}`
const pct = (value, sign=false) => value == null ? '—' : `${sign && value>0 ? '+' : ''}${number(value*100)}%`
const trend = value => value>0 ? 'positive' : value<0 ? 'negative' : ''
const change = value => `<span class="${trend(value)}">${pct(value,true)}</span>`
const timestamp = value => value ? esc(value.slice(0,19).replace('T',' ')) : '—'
const badge = (text, style='') => `<span class="tag ${style}">${esc(text)}</span>`
const swatch = color => `<i class="swatch" style="background:${color}"></i>`
const button = (action,text,symbol='',style='secondary',extra='') => `<button type="button" class="${style}" data-action="${action}" ${extra}>${symbol?icon(symbol):''}${esc(text)}</button>`
const go = (where,text,style='link') => button('go',text,'right',style,`data-value="${where}"`)
const blank = (title,desc='',action='') => `<div class="empty">${icon('layers')}<strong>${esc(title)}</strong><p>${esc(desc)}</p>${action}</div>`
const note = (text,style='',action='') => `<div class="notice ${style}">${icon('info')}<span>${esc(text)}</span>${action}</div>`
const metric = (title,symbol,value,sub='') => `<div class="metric"><div class="inline">${icon(symbol)}${title}</div><div class="amount">${value}</div><div class="muted">${sub}</div></div>`
const track = (value,color='var(--plot)') => `<span class="track"><span style="width:${Math.max(0,Math.min(100,value*100))}%;background:${color}"></span></span>`
const section = (title,actions='',extra='') => `<div class="section-head"><div class="inline"><h2>${title}</h2>${extra}</div><div class="actions">${actions}</div></div>`
const head = (title,sub,actions='',extra='') => `<div class="heading"><div><div class="inline"><h1>${esc(title)}</h1>${extra}</div><p>${esc(sub)}</p></div><div class="actions">${actions}</div></div>`
const tabular = (headers,rows,extra='') => `<div class="scroll ${extra}"><table><thead><tr>${headers.map(label=>`<th>${label}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`
const field = (label,name,value,type='number',attrs='') => `<label>${esc(label)}<input name="${esc(name)}" type="${type}" value="${esc(value)}" ${attrs}></label>`
const stat = (label,value,hint='') => `<div class="stat"><small>${esc(label)}</small><strong>${value}</strong>${hint?`<small>${esc(hint)}</small>`:''}</div>`
const unit = (value,suffix) => value == null ? '—' : `${number(value)}${suffix}`
const exportButton = id => button('export','导出 Excel','save','secondary',`data-value="${id}"`)
const stages = {entry:'计划买入',add:'浮盈加仓',take:'分批止盈',trim:'高抛减仓',restore:'低吸接回',exit:'退出',hold:'继续持有',wait:'等待确认',adjust:'权益调整'}
const pages = {home:['grid','决策总览'], sectors:['layers','板块轮动'], target:['focus','自选组合'], options:['sliders','资金与规则'], test:['chart','策略回测'], history:['history','历史复盘'], tools:['wave','工具组合'], feed:['data','行情数据']}
const kinds = {study:'回测', daily:'收盘决策', replay:'历史回放', settings:'策略变更', pin:'锁定', release:'复盘', basket:'组合变更'}
const picking=new Set()
const members=()=>state?.state.basket?.members||[]
const inBasket=code=>members().some(item=>item.code===code)
const codesText=value=>value.trim().split(/[\s,，、;；]+/).filter(Boolean).sort().join(',')
const memberCodes=()=>members().map(item=>item.code).sort().join(',')
let state, page='home', busy=false, toastTimer, selected='', details=null, feedData, historyData, archive=null, studyResult=null, job=null, jobTimer, historyKind='', historyStack=[], sectorFilter='all', quote=null, quoteBusy=false
let sectorResults=null
let quoteTimer
let basketQuotes=null
let studyDraft=null

async function api(action,args={}) {
  const response=await fetch(`/api/${action}`,{method:'POST',headers:{'Content-Type':'application/json','X-Swing-Session':session},body:JSON.stringify(args),signal:action==='watch'&&AbortSignal.timeout?AbortSignal.timeout(14000):undefined})
  if(response.status===403)throw Error('本地服务已重启，请刷新页面')
  const data=await response.json()
  if(!response.ok)throw Error(data.error || '操作未完成')
  return data
}
function toast(message,error=false) {
  const area=select('#toast')
  clearTimeout(toastTimer)
  area.textContent=message
  area.className=error?'visible error':'visible'
  toastTimer=setTimeout(()=>area.className='',error?7200:3600)
}
function clearQuoteAlert() {
  const area=select('#toast')
  if(state?.pinned&&area.textContent.startsWith(`${state.pinned.name} · `)){
    clearTimeout(toastTimer)
    area.className=''
    area.textContent=''
  }
}
async function perform(label,task) {
  if(busy)return
  busy=true
  select('#workText').textContent=label
  select('#working').hidden=false
  try { await task() }
  catch(error) {
    if(modal.open)select('#modalError').textContent=error.message
    else toast(error.message,true)
  } finally {busy=false;select('#working').hidden=true}
}
function dialog(title,body,buttons='',wide=false) {
  modal.className=wide?'wide':''
  modal.innerHTML=`<div class="modal-head"><h2>${esc(title)}</h2>${button('dismiss','关闭','close','plain')}</div>
    <div class="modal-body">${body}<div id="modalError" class="form-error" role="alert"></div></div>
    ${buttons?`<div class="modal-foot">${buttons}</div>`:''}`
  if(!modal.open)modal.showModal()
  modal.scrollTop=0
}
function setView(value) {
  const changed = state?.id !== value.id || state?.snapshot?.day !== value.snapshot?.day || state?.state?.revision !== value.state?.revision || state?.window?.stage!==value.window?.stage || state?.pinned?.code!==value.pinned?.code
  if(state?.state.revision!==value.state.revision){studyResult=null;studyDraft=null}
  if(changed){picking.clear();clearQuoteAlert();clearTimeout(quoteTimer);selected='';quote=null;basketQuotes=null;details=null;sectorResults=null;document.title='波段助手 · 策略决策台'}
  state={...value,overview:{day:value.snapshot?.day}}
  if(value.snapshot&&!value.window&&!value.warning)state.warning='当前服务尚未加载交易日历功能，请关闭助手窗口，待本地服务退出后重新启动。'
  if(!selected || !state.snapshot?.candidates.some(item=>item.code===selected))selected=state.snapshot?.candidates[0]?.code || ''
  archive=null
}
function nav() {
  const strategyName=['target','test','options'].includes(page)&&!state?.pinned&&state?.model?state.model.name:state?.state.config.name
  select('#nav').innerHTML=Object.entries(pages).map(([key,[symbol,label]])=>`${key==='home'?'<div class="nav-label">每日决策</div>':key==='options'?'<div class="nav-label">策略与研究</div>':key==='feed'?'<div class="nav-label">数据中心</div>':''}
    <button title="${label}" aria-label="${label}" ${page===key?'aria-current="page"':''} class="${page===key?'active':''}" data-action="go" data-value="${key}">${icon(symbol)}<span>${label}</span>${key==='target' && (state?.state.pinned||members().length)?`<b class="badge">${members().length||1}</b>`:''}</button>`).join('')
  select('#railEnd').innerHTML=`${button('manual','使用与维修','info','plain','title="使用与维修" aria-label="使用与维修"')}${button('folder','导出目录','folder','plain desktop-only','title="导出目录"')}<div class="local"><div class="avatar">${icon('shield')}</div><div><strong>本地决策</strong><small>手动执行 · A 股</small></div></div>`
  select('#top').innerHTML=`${button('menu','菜单','menu','plain mobile')}<div class="crumb">${icon(pages[page][0])}<strong>${pages[page][1]}</strong></div>
    <button class="strategy-chip" data-action="go" data-value="options">${icon('sliders')}${esc(strategyName||'策略选项')}</button><span class="spacer"></span>
    <button class="stamp" data-action="go" data-value="feed" title="${timestamp(state?.sync?.completed)}">${icon('calendar')}${state?.sync?.day?`${esc(state.sync.day)} 收盘`:'待同步'}</button>
    ${button('refresh','刷新','refresh','plain desktop-only')}${button('update',feedData?.busy?'同步中':'多源更新','data','primary',feedData?.busy?'disabled':'')}`
}
function chart(series, labels, formatter, key, fills=[]) {
  const valid=series.flatMap(line=>line.data.filter(Number.isFinite)).concat(fills.map(fill=>fill.price))
  if(valid.length<2)return blank('暂无连续观测')
  const top=Math.max(...valid), bottom=Math.min(...valid)
  const span=top-bottom || 1
  const left=67, right=616, height=136
  const coord=index=>left+(right-left)*index/Math.max(1,labels.length-1)
  const level=value=>12+(top-value)/span*height
  const grid=[0,.5,1].map(fraction=>`<path d="M${left} ${12+height*fraction}H${right}" stroke="var(--grid)" stroke-dasharray="4 4"/><text x="${left-8}" text-anchor="end" y="${16+height*fraction}">${esc(formatter(top-span*fraction))}</text>`).join('')
  const dates=(labels.length>2?[0,.5,1]:[0,1]).map(fraction=>{const index=Math.round(fraction*(labels.length-1));return `<text x="${coord(index)}" y="170" text-anchor="${fraction===0?'start':fraction===1?'end':'middle'}">${esc(labels[index])}</text>`}).join('')
  const paths=series.map((line,order)=>{
    const path=line.data.map((value,index)=>Number.isFinite(value)?`${index && Number.isFinite(line.data[index-1])?'L':'M'}${coord(index)} ${level(value)}`:'').join(' ')
    const dots=line.data.map((value,index)=>Number.isFinite(value)?`<circle cx="${coord(index)}" cy="${level(value)}" r="${index===labels.length-1?3.5:2.8}" fill="${line.color}" opacity="${index===labels.length-1?1:0}"><title>${esc(labels[index]+' · '+line.label+' '+formatter(value))}</title></circle>`:'').join('')
    return `${order===0 && line.data.every(Number.isFinite)?`<path d="${path} L${right} 148H${left}Z" fill="url(#grad-${key})"/>`:''}<path d="${path}" stroke="${line.color}" fill="none" stroke-width="${order?1.7:2.4}" stroke-linejoin="round"/>${dots}`
  }).join('')
  const markers=fills.map(fill=>`<g class="fill-marker ${esc(fill.kind)}" transform="translate(${coord(fill.index)} ${level(fill.price)})" ${fill.action?`role="button" tabindex="0" ${fill.action}`:''} aria-label="${esc(fill.title)}">
      <title>${esc(fill.title)}</title><circle r="7" fill="transparent"/><path d="${fill.shape}" fill="currentColor" stroke="var(--inset)" stroke-width="1.2"/></g>`).join('')
  return `<div class="studio-chart"><svg viewBox="0 0 630 178" role="${fills.length?'group':'img'}" aria-label="${esc(series.map(line=>line.label).join(' · '))}"><defs><linearGradient id="grad-${key}" x2="0" y2="1"><stop stop-color="${series[0].color}" stop-opacity=".18"/><stop offset="1" stop-color="${series[0].color}" stop-opacity=".01"/></linearGradient></defs>${grid}${dates}${paths}${markers}</svg></div>`
}
function marketCard(data) {
  const market=data.market, regime=data.regime
  const above=market.width??0
  const up=market.up??0,down=market.down??0,total=market.comparable||1
  return `<section class="panel market-card">
    ${section('沪深 300',badge('近 40 交易日','gray'),`<strong>${number(market.index_close)}</strong>${change(market.index_day)}`)}
    <div class="market-inside"><div>${chart([{label:'沪深 300',data:data.index.map(point=>point[1]),color:'var(--plot)'}],data.index.map(point=>point[0]),value=>number(value,0),'idx')}</div>
    <div class="breadth"><div class="row"><b class="positive">${number(market.up,0)} 涨</b><b class="negative">${number(market.down,0)} 跌</b></div><div class="tape"><i style="width:${100*up/total}%"></i><i style="width:${100*down/total}%"></i></div>
    <div class="row"><small>站上 MA20</small><b>${pct(market.width)}</b></div>${track(above)}
    <div class="row"><small>涨停 / 跌停</small><b>${market.upper??'—'} / ${market.lower??'—'}</b></div><div class="row"><small>20 日新高 / 新低</small><b>${market.high??'—'} / ${market.low??'—'}</b></div></div></div>
    <div class="footnote">${esc(regime.reason)} · 指数 20 日 ${change(market.index20)}${market.index_ma20!=null?` · MA20 ${number(market.index_ma20,3)}`:''}${market.index_ma60!=null?` · MA60 ${number(market.index_ma60,3)}`:''} · 行情有效 ${number(market.total,0)} 只</div>
  </section>`
}
function sectorCard(data,archived=false) {
  const strong=data.groups.filter(item=>item.strong)
  return `<section class="panel sector-card">${section('强势行业',archived?'':go('sectors','全部行业'),badge(`${strong.length} 个`,'teal'))}
    <div class="leader-list">${strong.slice(0,5).map(item=>`<div><span class="rank">${String(item.rank).padStart(2,'0')}</span>${industryLink(item,archived)}${track(item.score/100)}<strong>${number(item.score,1)}</strong><span>${change(item.excess5)}</span></div>`).join('')||blank('未筛出强势行业','请查看行情覆盖与行业条件')}</div>
    <div class="footnote">${archived?'按行业分排序':'点击行业看候选'} · 右列为近 5 日相对沪深 300 超额</div></section>`
}
function industryLink(item,archived=false) {
  return archived || state.pinned || !item.strong ? `<b>${esc(item.industry)}</b>` : button('sector',item.industry,'','industry-link',`data-value="${esc(item.industry)}"`)
}
function splitText(plan){
  return plan.split ? `若后续发出减仓信号，可减 ${plan.split} 股、留 ${plan.quantity-plan.split} 股。` : '不足以拆分整手时保留底仓。'
}
function showSector() {
  const data=sectorResults
  const list=data.candidates.map(item=>`<tr><td>${button('sector-item',`${item.name} ${item.code}`,'','link',`data-value="${item.code}"`)}</td><td>${planBadge(item.plan,planInactive(item.plan,false,false))}</td><td>${number(item.signal.score)}</td><td>${interval(item.plan)}</td><td>${item.plan.quantity||'—'}</td><td>${item.plan.split||'—'}</td><td>${item.plan.quantity?money(item.plan.stop):'—'}</td></tr>`)
  dialog(`${data.industry} · ${data.day}`,`<p>只显示当前策略范围，未通过风险检查的不新增。点击名称查看计划与依据。</p>${list.length?tabular(['名称 / 代码','动作','得分','开盘区间','股数','可减','保护价'],list):blank('未筛出候选',data.why)}`,button('dismiss','关闭'),true)
}
function addAction(code) {
  if(state.pinned||!state.model)return ''
  return inBasket(code)?go('target','已加入 · 查看','secondary'):button('basket-add','加入自选','focus','primary',`data-value="${code}"`)
}
function inspectDialog(item,sector=false) {
  const plan=item.plan
  const line=plan.quantity?`开盘 ${interval(plan)} 元 · ${plan.quantity} 股 · 含费上限 ${money(plan.total)} · 止损 ${money(plan.stop)} · 风险 ${money(plan.risk)}。${splitText(plan)}`:plan.blocked||plan.reason
  const warning=state.warning||state.window?.notice
  dialog(`${item.name} · ${item.code}`,(warning?note(warning):'')+note(line,plan.quantity?'bluebox':'')+evidence(item,!!warning),
    (sector?button('sector-back','同行候选'):button('dismiss','关闭'))+testStock(item.code)+addAction(item.code),true)
}
function planBadge(plan,readOnly=false) {
  if(!plan)return badge('无有效计划','gray')
  if(readOnly&&plan.quantity)return badge('试算 · 只读','gray')
  if(plan.blocked)return badge(plan.blocked.includes('沪深 300')?'指数未达标':plan.side==='买'?'暂停买入':'暂停卖出','gold')
  return plan.side?`<span class="${plan.side==='买'?'buy':'sell'}">${esc(stages[plan.kind])}</span>`:badge(stages[plan.kind]||'观察','gray')
}
function interval(plan) {
  if(!plan || plan.blocked || !plan.quantity)return '—'
  return plan.kind==='exit'?'优先核对可卖量':`${yuan(plan.low)} – ${yuan(plan.high)}`
}
function entryChecklist(item) {
  const adding=item?.plan?.kind==='add'
  const checks=adding?(item.opening_checks||[]).map(check=>({...check,path:'浮盈加仓'})):[...(item?.opening_checks||[]),...(item?.entry_checks||[])]
  if(!checks.length)return ''
  const rows=checks.map(check=>`<tr><td>${esc(check.path)}</td><td>${esc(check.label)}</td><td>${esc(check.observed)}</td><td>${esc(check.required)}</td><td>${check.passed?badge('通过','teal'):badge('未通过','gold')}</td></tr>`)
  return `<div class="entry-checks">${tabular(['路径','条件','当前读数','要求','该项'],rows)}<div class="footnote">${adding?'加仓检查浮盈、行业强度与保护价，不要求再次出现首买形态。':'首次开仓须通过市场条件和一条完整的技术路径。'}${esc(riskText(item.plan))}读数按收盘计算，仍须核对资金和实际持仓。</div></div>`
}
function riskText(plan){
  if(plan?.gap_buffer)return `加仓压力价 ${money(plan.stop-plan.gap_buffer)}（保护价再低 1 ATR，预留 ${money(plan.gap_buffer)}），不下调止损。`
  if(plan?.blocked)return ''
  if(plan?.defensive)return '防守期：首仓上限 10%，含费止损预算 0.5%，不加仓。'
  return ''
}
function testStock(code,label='回测这只') {
  return button('test-target',label,'chart','secondary',`data-value="${code}"`)
}
function waitReason(item) {
  if(item.plan.blocked||item.risks.length||!item.signal.qualified)return item.plan.blocked||item.risks.join('；')||item.plan.reason
  const gate=item.opening_checks?.find(row=>!row.passed)
  if(gate)return `${gate.label} ${gate.observed}，需${gate.required}`
  const checks=item.entry_checks||[]
  const reasons=[...new Set(checks.map(row=>row.path))].map(path=>{
    const pending=checks.filter(row=>row.path===path&&!row.passed)
    if(!pending.length)return ''
    const first=pending[0]
    return `${path}：${first.label} ${first.observed}，需 ${first.required}${pending.length>1?`（共 ${pending.length} 项未过）`:''}`
  })
  return reasons.filter(Boolean).join('；')||item.plan.reason
}
function planInactive(plan,active,archived) {
  if(archived||state?.warning||!active&&state?.pinned)return true
  if(state?.window?.stage==='ready')return false
  return !active||state?.window?.stage==='risk_only'&&plan.kind!=='exit'
}
function actionCard(item, options={}) {
  const {plan,signal,values}=item
  const pending=plan.side && plan.quantity>0 && !plan.blocked
  const inactive=planInactive(plan,options.active,options.archived)
  const waiting=plan.kind==='wait'
  const confirms=signal.confirmations.join(' · ')
  const title=options.active?'锁定目标':options.archived?'历史计划':'候选试算'
  const imbalance=plan.kind==='entry'&&plan.risk>0&&plan.upside!=null&&plan.upside<plan.risk
  const clue=waiting?waitReason(item):plan.blocked || item.risks.join('；') || plan.reason
  return `<section class="panel action-card" id="actionCard">
    ${section(esc(title),inactive&&pending?badge('原计划 · 只读','gray'):planBadge(plan))}
    <div class="plan-inner">
      <div class="row"><div><strong class="stock-title">${esc(item.name)}</strong> <small>${item.code}</small></div><b class="spot">${money(item.price)} ${change(values.daily)}</b></div>
      <p class="plan-clue">${esc(item.industry)} · ${esc(clue)}${pending && plan.side==='买' && confirms?` · ${esc(confirms)}`:''}${pending&&riskText(plan)?`<br>${esc(riskText(plan))}`:''}</p>
      ${waiting?`<div class="plan-stats">
        ${stat('当前计划','0 股')}${stat('新增金额',money(0))}${stat('收盘得分',number(signal.score))}
        ${stat('行业排名',item.direction?`第 ${item.direction.rank} 名`:'—')}${stat('辅助确认',`${signal.confirmations.length} 项`)}${stat('下一步','收盘复核')}
      </div>`:`<div class="plan-stats">
        ${stat(plan.side==='卖'?'减仓区间 / 退出':'买入区间（元）',interval(plan))}
        ${stat('试算股数',pending?`${number(plan.quantity,0)} 股`:'—')}
        ${stat(plan.side==='卖'?'参考净回款':'上限含费金额',pending?money(plan.total):'—')}
        ${stat('跟踪止损',plan.kind==='entry'&&!pending?'—':money(plan.stop))}
        ${stat('目标观察位',plan.kind==='entry'&&!pending||!plan.target?'—':money(plan.target))}
        ${stat('止损试算含费',plan.risk?money(plan.risk):'—')}
      </div>`}
      <p class="instructions">${inactive?'仅回看原方案，不是当前下单提示。':!pending?'未发出新计划，等待下一次收盘复核。':plan.kind==='entry'?`${esc(state.window.session)} 09:30–09:35 核对开盘，越界放弃。${splitText(plan)}`:plan.side==='卖'?'按实际可卖量手动处理。跌破保护价优先退出，不接回。':plan.kind==='add'?'只加一次，开盘越界不追。保护价按全仓核算，不能保证止损成交。':'先减后接，不能超过原减仓股数，越界不追。'}${imbalance?`<br><b class="caution">上沿到观察位净差 ${money(plan.upside)}，小于止损试算。</b>`:''}</p>
      <div class="actions">${button(options.active?'active-detail':'detail','看依据','chart','secondary',`data-value="${item.code}"`)}${!options.active&&!options.archived?addAction(item.code):''}</div>
    </div></section>`
}
function candidatesCard(data,current,archived) {
  const controls=archived?badge('只读','gray'):button('search','查单股','search','link')+(picking.size?button('basket-picked',`加入 ${picking.size} 只`,'','primary'):go('target','自选 '+members().length+' 只'))
  return `<section class="panel candidates-card">
    ${section('重点候选',controls,`<small>买点 ${data.counts.signals||0} · 通过 ${data.counts.executable??'—'}</small>`)}
    ${data.candidates.length?tabular(['股票 / 代码','行业','形态','得分','收盘','日涨跌','试算股数'],data.candidates.map(item=>`<tr data-code="${item.code}" class="${current===item.code?'chosen':''}" data-action="choose" data-value="${item.code}">
       <td><div class="pick-name">${archived?'':`<button type="button" class="pick-toggle" aria-label="选择 ${esc(item.name)}" data-action="basket-pick" data-value="${item.code}" aria-pressed="${picking.has(item.code)||inBasket(item.code)}" ${inBasket(item.code)?'disabled title="已加入自选"':''}>${picking.has(item.code)||inBasket(item.code)?'✓':''}</button>`}<button class="stockname" data-action="choose" data-value="${item.code}"><span><strong>${esc(item.name)}</strong><small>${item.code} · ${esc(item.board)}</small></span></button></div></td>
       <td>${esc(item.industry)}</td><td>${badge(item.signal.entry||'观察',item.plan.blocked?'gold':item.signal.entry?'teal':'gray')}</td>
       <td><b>${number(item.signal.score,1)}</b></td><td>${yuan(item.price)}</td><td>${change(item.values.daily)}</td><td>${item.plan.quantity||'—'}</td></tr>`),'picks-table'):blank('没有合格标的',data.why)}
    <div class="footnote">${archived?'历史筛选 · 只读回放':`勾选可批量加入自选。此处为独立试算，不可累加；分仓以自选组合为准。${data.why?'<br>'+esc(data.why):''}`}</div></section>`
}
function funnel(data) {
  const counts=data.counts
  const steps=[['有效日线','total'],['板块范围','scoped'],['连续 60 日','ready'],['交易检查','safe'],['硬条件合格','qualified'],['技术买点','signals']]
  return `<details class="panel block details"><summary>从 ${number(counts.total,0)} 只到 ${counts.signals||0} 个买点 · 查看未入选原因</summary>
    <div class="funnel">${steps.map(([label,key])=>stat(label,number(counts[key]||0,0))).join('')}</div>
    <div class="footnote">${Object.entries(data.excluded).map(([key,value])=>`${esc(key)} ${value}`).join('　·　') || '无排除记录'}<br>硬条件及技术条件仅计首个排除原因。全部候选试算拦截：${Object.entries(data.sizing).map(([key,value])=>`${esc(key)} ${value}`).join(' · ')||'无'}</div></details>`
}
function dashboard(view,archived=false) {
  const data=view.snapshot
  if(!data)return blank('等待收盘核验',view.warning,go('feed','检查行情','primary'))
  const market=data.market, regime=data.regime, pinned=view.pinned
  const item=data.candidates.find(item=>item.code===selected)||data.candidates[0]
  const pick=data.candidates.find(candidate=>candidate.plan.quantity>0)
  const action=pinned&&!archived ? (pinned.item?actionCard(pinned.item,{active:true}):`<section class="panel">${blank(pinned.name,pinned.closed?'本轮已结束，先复盘再选下一只。':pinned.reason||'目标行情待核对',go('target','查看本轮','primary'))}</section>`) : item?actionCard(item,{archived}):`<section class="panel">${blank('今天不新增',data.why,archived?'':go('options','查看资金与规则'))}</section>`
  const deadline=!pinned&&!view.warning&&view.window?.stage==='ready'?` · ${view.window.session} 09:00 前留存模拟计划`:''
  const warning=view.warning||view.window?.notice
  const gate=data.opening_checks?.filter(check=>!check.passed).map(check=>`${check.label} ${check.observed}，需${check.required}`).join('；')
  const header=archived?head(`${data.day} · 历史回放`,`${data.config.name} v${data.config.version} · 只读 · 试算净值 ${money(data.config.nav)}`,button('back-history','返回历史')+exportButton(view.id)):
    head(pinned?'先看已锁定目标':'今日决策',`${data.config.name} v${data.config.version} · 试算净值 ${money(view.basket?.nav??data.config.nav)} · 可用 ${money(view.basket?.cash??data.config.cash)}${deadline}`,(pinned?'':go('target',`自选组合 · ${members().length}`,'secondary'))+exportButton(view.id))
  const frozen=pinned&&(pinned.config.key!==data.config.key||pinned.config.version!==data.config.version)
  return header + (warning?note(warning):'') + (pinned?note(`${pinned.name} ${pinned.code} · ${pinned.closed?'本轮已结束，请复盘':pinned.plan?.kind==='wait'?'尚无买点，0 股':pinned.reason||'跟踪中'}。${frozen?'本轮沿用 '+pinned.config.name+' v'+pinned.config.version+'，新规则只用于新目标。':'不替换锁定目标。'}`,'bluebox',archived?'':go('target','查看本轮')):'') +
    (pinned&&!pinned.closed&&!archived?`<div id="watchLine">${quoteLine()}</div>`:'')+
    `<div class="metrics main-metrics">
      ${metric('市场状态','wave',esc(regime.label),`${esc(regime.route)} · ${number(regime.score,1)} 分`)}
      ${metric('上涨覆盖率','chart',pct(market.rise),`跌超 3% 的比例 ${pct(market.down3)}`)}
      ${metric('全 A 成交额','layers',market.amount==null?'—':`${number(market.amount/1e8,0)}<sub>亿</sub>`,`较昨日 ${change(market.amount_change)} · ${market.estimated||0} 只估算`)}
      ${metric(pinned?'锁定目标':'首选信号','focus',esc(pinned?.name||pick?.name||'暂无'),pinned?esc(pinned.closed?'已结束':pinned.plan?.blocked?'暂停执行':stages[pinned.plan?.kind]||'等待数据'):esc(pick?.signal.entry||'暂无可执行买点'))}
    </div>
    <div class="duo">${marketCard(data)}${pinned&&!archived?action:sectorCard(data,archived)}</div>` +
    (pinned?'':`${gate?note(`${gate}。${data.config.key==='trend_ladder'?'暂停建仓和加仓，仍可加入自选、减仓或退出。这是市场条件，与是否撤销目标无关。':'暂停首次开仓。'}`):pick?.plan.defensive?note(riskText(pick.plan)+(!archived&&state.model?.version==='1.1'?'自选组合仅接受放量突破，首页候选只是单票筛选。':'')):''}
    ${view.basket&&!archived?basketStrip(view.basket):''}
    <div class="duo block" id="picker">${candidatesCard(data,item?.code,archived)}${action}</div>
    ${funnel(data)}`)
}
function sectorPage() {
  const data=state.snapshot
  const groups=data.groups.filter(item=>sectorFilter==='all'||item.strong)
  const indices=data.market.indices.filter(item=>item.close!==null)
  return head('板块轮动',`截至 ${data.day} · 按公告可用日归属行业，每日等权重建 · 相对沪深 300`,
    `<div class="seg">${[['all','全部行业'],['strong','只看强势']].map(([key,label])=>button('filter',label,'',sectorFilter===key?'on':'',`data-value="${key}"`)).join('')}</div>`)+
    `<div class="panel">${section('行业强度排行',badge(`${groups.length} 个行业`))}
    ${groups.length?tabular(['排名 / 变化','行业','阶段','得分','样本','5日超额','10日超额','20日超额','站上 MA20','近5日额占比','占比变化','持续性'],groups.map(item=>`<tr><td>${item.rank} <span class="${trend(item.move)}">${item.move?`${item.move>0?'↑':'↓'}${Math.abs(item.move)}`:'—'}</span></td><td>${industryLink(item)}</td><td>${badge(item.phase,item.strong?'teal':'gray')}</td><td>${number(item.score,1)}</td><td>${item.count}</td><td>${change(item.excess5)}</td><td>${change(item.excess10)}</td><td>${change(item.excess20)}</td><td>${pct(item.above)}</td><td>${pct(item.share)}</td><td>${change(item.flow)}</td><td>${pct(item.persistence)}</td></tr>`),'sector-table'):blank('暂无行业满足范围')}
      <div class="footnote">排名变化相对前一交易日。占比变化＝近 5 日平均成交额占比减前 5 日平均，反映活跃度，并非资金净流入。持续性为近 10 个滚动 5 日窗口跑赢比例。</div></div>
    <section class="panel">${section('概念快照',badge(data.themes.length?'同日可见':'当日未覆盖',data.themes.length?'teal':'gray'))}
      ${data.themes.length?tabular(['主题','覆盖样本','当日等权涨跌','上涨覆盖率'],data.themes.map(row=>`<tr><td>${esc(row.topic)}</td><td>${row.count}</td><td>${change(row.daily)}</td><td>${pct(row.breadth)}</td></tr>`)):'<p class="footnote">本日没有通过核验的 iFinD 概念成分，按行业筛选，不沿用其他日期的名单。</p>'}</section>
    <section class="panel">${section('市场广度与风险偏好',badge('同日有效样本'))}<div class="funnel">${stat('涨停率',pct(data.market.upper_rate))}${stat('跌停率',pct(data.market.lower_rate))}${stat('炸板率',pct(data.market.burst_rate))}${stat('指数日波动',pct(data.market.volatility))}${stat('高波减低波',change(data.market.high_vol_spread))}${stat('限价有效',number(data.market.limit_count,0))}</div><div class="footnote">炸板率为触及涨停后收盘未封板的占比。高波减低波为按历史波动率分组后，最高与最低四分位股票当日平均收益之差。</div></section>
    <section class="panel">${section('同日辅助指数',badge(`${indices.length} / ${data.market.indices.length} 只`))}${indices.length?tabular(['指数','收盘','当日','20日','来源'],indices.map(row=>`<tr><td>${esc(row.name)}</td><td>${number(row.close)}</td><td>${change(row.daily)}</td><td>${change(row.ret20)}</td><td>${row.dual?'腾讯 / 新浪':'本地历史'}</td></tr>`)):blank('缺少同日辅助指数','只看沪深 300 和全 A 宽度，不用过期数据替代。')}</section>`
}

function evidence(item,readOnly=false) {
  const {values,signal,fundamentals,plan,direction}=item
  const hints=[...item.risks,...(plan.kind==='entry'||plan.kind==='wait'?signal.unmet:[]),...(plan.blocked?[plan.blocked]:[])]
  const profit=fundamentals.eps<0?'最近报告期每股收益为负，趋势信号不代表盈利改善。':''
  const score=signal.components.map(([key,value])=>`<div><span>${esc(key)}</span>${track(value)}<b>${number(value*100,0)}</b></div>`).join('')
  return `<div class="evidence">
    <div class="row wrap"><strong>${esc(item.industry)} · ${esc(item.board)} ${direction?`· 行业第 ${direction.rank} · ${esc(direction.phase)}`:''}</strong><div>${badge(`评分 ${number(signal.score,1)} / 100`)} ${planBadge(plan,readOnly)}</div></div>
    <p>${esc(item.day)} 收盘 ${money(item.price)} · 当日 ${change(values.daily)} · 20 日 ${change(values.ret20)} · 超行业 ${change(item.relative_sector)} · 超大盘 ${change(item.relative_index)}</p>
    ${chart([{label:'复权收盘',data:item.prices,color:'var(--plot)'}],item.dates,yuan,'stock')}
    ${hints.length?note(hints.join('；')):note(`${plan.reason}。辅助确认：${signal.confirmations.join(' / ')||'独立形态触发，无需辅助指标共振'}。`,'bluebox')}
    ${item.entry_checks?.length||item.opening_checks?.length?`<h3>买点核对 <small>逐条查看通过与未通过的条件</small></h3>${entryChecklist(item)}`:''}
    <h3>技术读数</h3>
    <div class="plan-stats technical">
      ${stat('MA10 / MA20',`${yuan(values.ma10)} / ${yuan(values.ma20)}`)}${stat('MA40 / ATR14',`${yuan(values.ma40)} / ${yuan(values.atr)}`)}${stat('前高 / 前低',`${yuan(values.peak)} / ${yuan(values.support)}`)}
      ${stat('MACD 柱（元）',number(values.hist/100,4),values.hist>values.hist_prev?'较昨日上扬':values.hist<values.hist_prev?'较昨日回落':'走平')}
      ${stat('CCI14',number(values.cci,1),`历史分位 ${pct(values.cci_rank)}`)}${stat('RSI14',number(values.rsi,1),`历史分位 ${pct(values.rsi_rank)}`)}
      ${stat('K / D / J',[values.fast,values.slow,values.kdj].map(value=>number(value,1)).join(' / '))}${stat('量比 / 回踩量比',`${number(values.volume_ratio)} / ${number(values.pull_volume)}`)}${stat('20 日均成交额',unit(values.turnover/1e8,' 亿'))}
    </div>
    <h3>评分分项 <small>标准化分值，不是胜率</small></h3><div class="parts">${score}</div>
    ${signal.attribution?.length?`<p>实际贡献：${signal.attribution.map(([key,value])=>`${esc(key)} ${number(value)} 分`).join(' ＋ ')}。</p>`:''}
    ${item.price_cases?.length?`<h3>买价试算 <small>固定 ${plan.quantity} 股，不是分批买入</small></h3>
      ${tabular(['假设买价','含费支出','保护价损失','到观察位净差','空间 / 风险'],item.price_cases.map(row=>`<tr><td>${yuan(row.price)}</td><td>${money(row.total)}</td><td>${money(row.risk)}</td><td>${money(row.upside)}</td><td class="${row.ratio<1?'caution':''}">${number(row.ratio)}</td></tr>`))}`:''}
    ${plan.upside!=null&&plan.risk?`<p>上沿买入，在观察位全部退出的净价差试算 ${money(plan.upside)}；止损试算 ${money(plan.risk)}；空间 / 风险 ${number(plan.upside/plan.risk)}。观察位不是止盈委托，跳空可能超预算。</p>`:''}
    <h3>公告与估值 <small>只供核对，不作为买入门槛</small></h3>
    <p>${fundamentals.notice?`${esc(fundamentals.period)} 报告 · ${esc(fundamentals.notice)} 公告 · ${esc(fundamentals.usable)} 起可用`:'没有当时可见的财报'}${item.topics.length?` · 同日概念：${esc(item.topics.join('、'))}`:''}</p>
    <div class="plan-stats technical">${stat('市盈率（快照）',number(fundamentals.pe))}${stat('市净率',number(fundamentals.pb))}${stat('每股收益（元）',number(fundamentals.eps))}${stat('ROE',unit(fundamentals.roe,'%'))}${stat('净利润同比',unit(fundamentals.growth,'%'))}${stat('营收同比',unit(fundamentals.revenue,'%'))}</div>
    ${profit?note(profit):''}<p>均线、ATR 与形态用最近 60 个连续有效交易日因果复权。缺失项显示「—」，不从未来日期补值。</p>
  </div>`
}
function quoteLine() {
  const hot=['买入区间','减仓区间','止损','退出'].includes(quote?.status)
  return `<div class="live-strip ${hot?'attention':''}" aria-live="polite">${icon('wave')}<strong>${esc(quote?.status||'价格监测')}</strong>
    ${quote?.stamp?`<b>现价 ${money(quote.price)}</b><small>昨收 ${money(quote.prev)} · 开盘 ${money(quote.opening)}<br>${timestamp(quote.stamp)} · ${esc(quote.source)} · ${esc(quote.valid_until.slice(11,19))} 到期</small>`:''}
    <span>${esc(quote?.message||'交易时段每 15 秒检查已锁定目标；无需连接券商。')}</span>${button('watch','复核','refresh','link')}</div>`
}
function eventsTable(events) {
  const rows=[...events].reverse().map(row=>`<tr><td>${esc(row.day)}<small>信号 ${esc(row.signal||'—')}</small></td>
    <td>${esc(row.name||row.code)}<small>${esc(row.code)}</small></td><td>${esc(stages[row.kind])}</td>
    <td>${badge(row.status,row.status==='未成交'?'gold':'teal')}</td><td>${row.low && row.high?`${yuan(row.low)}–${yuan(row.high)}`:'—'}</td>
    <td>${yuan(row.opening)}</td><td>${yuan(row.price)}</td><td>${number(row.quantity,0)}</td><td>${yuan(row.fee)}</td><td>${yuan(row.cash)}</td>
    <td class="text">${esc(row.reason)}${row.trigger?`<small>${esc(row.trigger)}</small>`:''}${row.trim_day?`<small>减仓 ${esc(row.trim_day)} · ${yuan(row.trim_price)} 元 · 配对净差 ${money(row.matched_pnl)}</small>`:''}</td></tr>`)
  return rows.length?tabular(['模拟日 / 信号日','股票','动作','结果','计划区间','开盘价','成交价','计划股数','费用','模拟余款','原因'],rows,'events-table'):blank('尚无模拟成交','计划从下一交易日开盘开始核对。')
}
function basketStrip(basket){
  const stocks=Object.values(basket.stocks)
  const notice=basket.paused||`模拟持有 ${stocks.filter(stock=>stock.quantity).length} 只 · ${stocks.filter(stock=>stock.plan?.quantity).length} 份次日计划 · 组合损益 ${money(basket.pnl)}`
  return note(`自选 ${basket.members.length} 只 · ${notice}`,basket.paused?'':'bluebox',go('target','查看分仓'))
}
function basketWatchLine(){
  const status=basketQuotes?.status||'价格复核'
  return `<div class="live-strip">${icon('wave')}<strong>${esc(status)}</strong><span>${esc(basketQuotes?.message||'交易时间按股票分别复核开盘区间与保护价。')}</span>${button('watch','复核','refresh','link')}</div>`
}
function liveStock(code){
  const item=basketQuotes?.stocks?.[code]
  if(!item)return ''
  if(item.stamp&&!(Date.parse(item.valid_until)>Date.now()))return '<small>报价已过期，等待复核</small>'
  const caution=['止损','退出复核','拦截'].includes(item.status)
  return `<p class="position-line ${caution?'caution':''}">${badge(item.status,caution?'gold':'gray')} ${item.stamp?` ${money(item.price)} · ${esc(item.stamp.slice(11,19))}　`:''}${esc(item.message)}</p>`
}
function levelsGrid(stock){
  const levels=stock.levels
  if(!levels)return note(stock.decision||'当前没有有效技术数据')
  const range=(lower,upper)=>lower<=upper?`${yuan(lower)} – ${yuan(upper)}`:'暂无区间'
  return `<div class="plan-stats technical">
    ${stat('支撑 / 前高',`${yuan(levels.support)} / ${yuan(levels.peak)}`)}${stat('MA20 / ATR14',`${yuan(levels.ma20)} / ${yuan(levels.atr)}`)}${stat('保护参考',money(levels.stop))}
    ${stat('买入参考带',range(levels.buy_low,levels.buy_high))}${stat('减仓参考带',range(levels.sell_low,levels.sell_high))}${stat('目标观察位',money(levels.target))}
    ${levels.first?stat('加仓门槛 · 1R',money(levels.first))+stat('二次止盈门槛 · 2R',money(levels.second)):''}
  </div>`
}
function basketPage(view, archived=false){
  const basket=view.basket
  const stocks=basket?.stocks||{}
  const list=basket?.members||[]
  const model=basket?.model||state.model
  if(!model)return blank('策略服务需要重启','请关闭全部波段助手窗口，待原服务退出后重新启动。')
  const available=!basket?.paused && basket
  const controls=archived?'':(list.length?testStock(memberCodes(),'整组回测')+button('basket-archive','归档组合','history')+exportButton(view.id):go('home','从候选多选','secondary'))
  const gate=view.snapshot?.opening_checks?.find(check=>!check.passed)
  const input=archived?'':`<section class="panel basket-input"><form class="filters" id="basketForm">
    ${field(`加入自选 · ${list.length}/${state.max_codes} 只`,'codes','','text','maxlength="120" required autocomplete="off" placeholder="六位代码，多个用逗号或空格分隔"')}
    <button type="submit" class="primary">${icon('focus')}加入组合</button>${go('home','从候选选择','secondary')}
    </form><div class="footnote">加入只代表观察，不等于买入。每只股票独立产生计划，共用现金、行业和换手额度。仅模拟，不连接券商。</div></section>`
  const cards=list.map(item=>{
    const stock=stocks[item.code]
    if(!stock)return `<section class="panel">${section(esc(item.name)+' · '+esc(item.code),badge('仅保留记录','gray'))}</section>`
    const plan=stock.plan
    const position=stock.opened
    const readonly=archived||view.warning||view.window?.stage==='risk_only'||view.window?.stage==='expired'
    const status=position?`模拟持有 ${number(stock.quantity,0)} 股`:readonly?'仅回看':plan?.quantity?'待开盘核验':'观察中'
    const message=plan?.quantity?`${readonly?'原收盘试算，仅供核对：':''}${stages[plan.kind]} ${plan.quantity} 股 · ${interval(plan)} · ${plan.side==='买'?'含费上限':'参考净回款'} ${money(plan.total)}。${stock.decision}`:stock.decision
    const buttons=archived?'':testStock(item.code,'单票回测')+(!position?button('basket-remove','移除','', 'link',`data-value="${item.code}"`):'')
    return `<section class="panel basket-member" data-stock="${esc(item.code)}">
      ${section(`${esc(item.name)} <small>${esc(item.code)}</small>`,planBadge(plan,readonly),badge(stock.phase,stock.phase==='趋势'?'teal':'gray'))}
      <div class="plan-inner"><div class="row wrap"><b>${status}</b><span>收盘 ${money(stock.mark)}${stock.stale?' · 暂沿用旧价':''} · ${esc(stock.industry)}</span></div>
      ${archived?'':`<div data-quote="${item.code}" aria-live="polite">${liveStock(item.code)}</div>`}
      <p class="plan-clue">${esc(message)} ${esc(riskText(plan))}</p>
      ${position?`<div class="position-line">市值 ${money(stock.value)} · 本轮 <b class="${trend(position.pnl)}">${money(position.pnl)}</b> · 已加 ${position.adds} 次 / 已止盈 ${position.takes} 次</div>`:''}
      ${levelsGrid(stock)}
      <div class="row wrap"><small>${esc(item.since)} 加入 · 累计 <span class="${trend(stock.pnl)}">${money(stock.pnl)}</span></small><div class="actions">${buttons}</div></div>
      ${stock.evidence&&['wait','entry','add'].includes(plan?.kind)?`<details class="details"><summary>当日信号依据</summary>${entryChecklist({plan,opening_checks:stock.opening_checks,entry_checks:plan?.kind==='add'?[]:stock.evidence.entry_checks})}</details>`:''}
      </div></section>`
  }).join('')
  return head(archived?'历史自选组合':'自选组合',`${model.name} v${model.version} · ${view.snapshot?.day||basket?.day||'—'} 收盘 · 逐票建仓、加仓、减仓与退出`,controls)+
    (basket?.paused?note('暂停推演：'+basket.paused):'')+(archived?note('历史记录，仅供复核。'):view.warning||view.window?.notice?note(view.warning||view.window.notice):'')+
    (gate?note(`${gate.label} ${gate.observed}，需${gate.required}。当前只观察和管理持仓，不新开或加仓。`):'')+
    (available?`<div class="metrics">${metric('模拟净值','chart',money(basket.nav),`组合损益 <span class="${trend(basket.pnl)}">${money(basket.pnl)}</span>`)}${metric('可用现金','layers',money(basket.cash),`次日买入预留 ${money(basket.reserved)}`)}${metric('模拟持仓','focus',`${Object.values(stocks).filter(stock=>stock.quantity).length} 只`,`市值 ${money(basket.value)}`)}${metric('当前回撤','shield',pct(basket.drawdown),`未参与模拟 ${money(basket.reserve)}`)}</div>`:'')+
    (available&&!archived?`<div id="basketWatch">${basketWatchLine()}</div>`:'')+
    input+(!list.length?blank('还没有自选股','直接输入一只或多只股票，也可以在决策总览勾选。回测不用先加入组合。',go('test','直接回测','primary')):`<div class="basket-grid block">${cards}</div>`)+
    (basket?.missed?.length?note(`有 ${basket.missed.length} 个交易日未及时留存计划，只核算持仓与风险，不补录成交。`):'')+
    (available?`<section class="panel block">${section('组合模拟记录',badge(`${basket.events.length} 条`,'gray'))}${eventsTable(basket.events)}</section>`:'')+
    `<details class="panel block details"><summary>模型规则和价位用法</summary><div class="rulebook"><ol>${model.rules.map(rule=>`<li>${esc(rule)}</li>`).join('')}</ol></div><div class="footnote">参考带并非委托。只有明确动作和正股数才是下一开盘的计划。09:00 前留存，开盘越界不成交。组合初始资金与交易板在加入第一只股票时确定，归档后可更改。</div></details>`
}
function targetView(view, archived=false) {
  const target=view.pinned
  if(!target)return basketPage(view,archived)
  const {cycle,plan,item,events,finished}=target
  const title=`${target.name} · ${target.code}`
  const inactive=plan&&planInactive(plan,true,archived)
  const waiting=!cycle&&!target.closed&&!target.stale&&(plan?.kind==='wait'||plan?.blocked)
  const status=target.closed?'本轮已结束':target.stale?'暂停推演':cycle?'模拟持有':plan?.blocked?'拦截新增':plan?.quantity?inactive?'原计划 · 只读':'待开盘验证':'等待买点'
  const last=finished[0]
  const changed=state && JSON.stringify(state.state.config)!==JSON.stringify(target.config)
  const nextClose=!archived&&view.window?.session&&!view.warning?`${esc(view.window.session)} 15:30 后`:'下一有效收盘后'
  const actions=testStock(target.code)+button('release','结束并复盘','history')+exportButton(view.id)
  return head(title,`锁定信号日 ${target.since} · ${target.config.name} v${target.config.version} · ${status}`,archived?'':actions,badge('模拟跟踪','teal'))+
    (changed && !archived?note('本轮沿用锁定时的策略参数；新增风险还要通过当前资金与交易板限制。'):'')+
    (view.warning||view.window?.notice?note(view.warning||view.window.notice):'')+
    (!archived&&!target.closed?`<div id="watchLine">${quoteLine()}</div>`:'')+
    `${cycle?`<div class="metrics">${metric('模拟股数','layers',number(cycle.quantity,0),`首次模拟买入 ${cycle.start}`)}${metric('本轮浮动盈亏','chart',`<span class="${trend(cycle.pnl)}">${money(cycle.pnl)}</span>`,'含已减仓损益与费用')}${metric('跟踪保护价','shield',money(cycle.stop),`收盘标记 ${money(cycle.mark)}`)}${target.config.key==='trend_ladder'?metric('加仓 / 止盈','history',`${cycle.adds||0} / ${cycle.takes||0} 次`,`累计买入 ${money(cycle.invested)}`):metric('已减待接','history',`${cycle.released} 股`,cycle.release_price?`减仓价 ${money(cycle.release_price)}`:'尚未减仓')}</div>`:''}
    ${target.closed?`<section class="panel padded"><h2>本轮已结束 · ${money(last.pnl)}（${pct(last.net,true)}）</h2><p class="copy">${esc(last.start)} 至 ${esc(last.end)} · ${last.duration} 个持有日 · ${esc(last.exit)}。先复盘，再重新筛选；不会切换到今日榜首。</p></section>`:
      `<div class="duo target-duo">${item?actionCard(item,{active:true,archived}):`<section class="panel">${blank('暂停更新目标区间',target.reason||'缺少连续行情，请手动核对')}</section>`}
      <section class="panel">${section('接下来怎么做')}<ol class="steps">
      ${waiting?`<li><b>继续观察，当前不买</b><p>${plan.blocked?esc(plan.blocked)+'。':'已锁定研究目标，不代表已持有。'}没有开盘委托区间，盘中价格变化不会补发买单。</p></li>
      <li><b>${nextClose}更新</b><p>在「行情数据」确认收盘核验成功，再看下方买点核对。任一路径满足，还须通过板块、趋势和资金限制。</p></li>
      <li><b>出现计划后再看金额</b><p>只有显示「计划买入」和非零股数，才在后一个交易日 09:30–09:35 核对开盘区间。未实际买入，不做后续加减仓。</p></li>`:`<li><b>当前动作</b><p>${esc(plan?.blocked||target.reason||'等待有效数据')}。${plan?.quantity&&!inactive?`按试算 ${plan.quantity} 股核对，${plan.side==='买'?'超出区间不追价。':'先核对 T+1 可卖量。'}`:'不新增计划。'}</p></li>
      <li><b>持有与减仓</b><p>${esc(target.holding||'按原策略管理，只在出现减仓信号且能保留底仓时高抛。')}不卖当天新买的股票。</p></li>
      <li><b>保护与复盘</b><p>${plan?`保护价 ${money(plan.stop)}${plan.target?'，目标观察位 '+money(plan.target):''}。`:''}触及止损优先核实退出。全部卖出后结束本轮，记录偏差并重新筛选。</p></li>`}
      </ol></section></div>`}
    ${!cycle&&item&&(item.entry_checks?.length||item.opening_checks?.length)?`<section class="panel block">${section('买点核对',badge(item.day+' 收盘','gray'))}${entryChecklist(item)}</section>`:''}
    <section class="panel block">${section('本轮推演',badge(`${events.length} 条`,'gray'))}${eventsTable(events)}<div class="footnote">只演算锁定后首个可执行波段；开盘价为模拟成交代理，不知道你是否在券商 App 成交。实际股数、成本、T+1 和现金需自行核对。若未实际买入，不要照模拟持有状态卖出或加仓。</div></section>
    <details class="panel block details"><summary>锁定时的原始参数与信号</summary><div class="padded">${configSummary(target.config)}${evidence(target.original,true)}</div></details>`
}
function configSummary(config) {
  const spec=state.strategies.find(item=>item.key===config.key && item.version===config.version)
  return `<div class="config-summary"><b>${esc(config.name)} v${esc(config.version)}</b><span>${esc(config.boards.join(' / '))}</span>
    <p>${Object.entries(config.params).map(([key,value])=>`${esc(spec?.options.find(item=>item.key===key)?.label||key)}：${esc(typeof value==='boolean'?(value?'开':'关'):value)}`).join(' · ')}</p></div>`
}
function optionsPage() {
  const config=state.state.config
  const spec=state.strategies[0]
  if(!spec||spec.options.length)return blank('策略服务需要重启','请关闭助手窗口，等待原服务退出，再启动波段助手。')
  return head('资金与规则','全市场用于找候选，自选组合与指定股票回测共用一套交易模型。')+
    (state.basket?note('当前组合沿用建组时的资金和权限。调整前请先归档组合；仅改回测本金无需归档。','',go('target','查看组合')):'')+
    `<form id="optionsForm"><div class="duo options-duo">
    <section class="panel">${section(esc(state.model?.name||spec.name),badge('v'+(state.model?.version||spec.version),'teal'))}
    ${state.model?`<div class="rulebook"><ol>${state.model.rules.map(rule=>`<li>${esc(rule)}</li>`).join('')}</ol></div><details class="details"><summary>全市场筛选 · ${esc(spec.name)} v${spec.version}</summary>`:''}
    <div class="strategy-meta"><p>${esc(spec.description)}</p></div>
    <div class="rulebook"><ol>${spec.rules.map(rule=>`<li>${esc(rule)}</li>`).join('')}</ol></div>${state.model?'</details>':''}</section>
    <section class="panel">${section('试算条件',badge('手动输入','gray'))}<div class="plan-inner form-stack">
      ${field('试算净值（元）','nav',(config.nav/100).toFixed(2),'number','min="0.01" step="0.01" required')}
      ${field('可用现金（元）','cash',(config.cash/100).toFixed(2),'number','min="0" step="0.01" required')}
      ${field('历史峰值（元）','peak',(config.peak/100).toFixed(2),'number','min="0.01" step="0.01" required')}
      <fieldset><legend>有权限的交易板</legend>${state.boards.map(board=>`<label class="check"><input type="checkbox" name="board" value="${esc(board)}" ${config.boards.includes(board)?'checked':''}>${esc(board)}</label>`).join('')}</fieldset>
      <div class="config-summary"><b>公共风险限制</b><p>常规单票 ≤ 20%，含费保护价风险 ≤ 1%；防守期分别降至 10%、0.5%。单行业 ≤ 40%，单日双边换手 ≤ 50%，回撤超过 15% 禁止新增。普通板 100 股起，科创板 200 股起，均按 100 股倍数试算。</p><p>组合按同一笔本金逐票分仓，净值减现金的差额按固定保留金额处理。候选卡为单票试算，不代表可以同时买入。实际仓位和当日其他交易须另核。跳空、跌停可能超过止损预算。</p></div>
      <button class="primary" type="submit" ${state.basket?'disabled':''}>${icon('save')}${state.pinned?'保存并复核锁定目标':'保存并刷新选股'}</button>${go('test','策略回测','secondary')}
    </div></section></div></form>`
}

function studyMatches(data){
  const config=state.state.config
  return data?.portfolio && data.model?.version===state.model?.version && data.selection?.key===config.key && data.selection.version===config.version &&
    JSON.stringify(data.boards)===JSON.stringify(config.boards)
}
function syncStudyNotice(remember=false){
  const form=select('#testForm')
  if(!form)return
  const inputs=form.elements
  if(remember)studyDraft=Object.fromEntries(new FormData(form))
  inputs.end.min=inputs.start.value||state.earliest
  const changed=studyResult && (inputs.start.value!==studyResult.requested[0] || inputs.end.value!==studyResult.requested[1] ||
    codesText(inputs.code.value)!==studyResult.focus || Math.round(inputs.initial.valueAsNumber*100)!==studyResult.scenarios[0].initial)
  const pending=select('#pendingInputs')
  pending.hidden=!changed || !!job?.running
  const report=select('#reportHost')
  if(report)report.hidden=!!changed||!!job?.running
  const capital=select('#capitalNotice')
  const different=Math.round(inputs.initial.valueAsNumber*100)!==state.state.config.nav
  capital.hidden=!different||!inputs.initial.validity.valid||!!job?.running
  select('#startStudy').disabled=!!job?.running||!inputs.code.value.trim()
  for(const input of form.querySelectorAll('input'))input.readOnly=!!job?.running
}
function cycleFills(data,round){
  return data.events.filter(event=>event.code===round.code && event.day>=round.start && event.day<=(round.end||data.end) && event.status==='模拟成交')
}
function roundsFor(data){
  return [...data.cycles,...(data.portfolio?data.portfolio.map(item=>item.opened).filter(Boolean):data.opened?[data.opened]:[])]
}
function roundDetails(key){
  const data=archive?.kind==='study'?archive.payload:studyResult
  const round=roundsFor(data).find(item=>`${item.code}:${item.start}`===key)
  if(!round)throw Error('找不到这一轮记录，请刷新回测')
  const events=data.events.filter(event=>event.code===round.code && event.day>=round.start && event.day<=(round.end||data.end))
  const total=events.reduce((sum,row)=>sum+(row.fee||0),0)
  const filled=events.filter(row=>row.status==='模拟成交')
  const rows=filled.map(row=>`<tr><td>${esc(row.day)}</td><td>${esc(row.kind==='entry'?'首买':stages[row.kind])}</td><td>${row.quantity}</td>
    <td>${yuan(row.price)}</td><td>${yuan(row.fee)}</td><td>${row.remaining}</td><td>${money(row.cash)}</td><td class="text">${esc(row.reason)}</td></tr>`)
  return dialog(`${round.name} · ${round.code} · ${round.start} 至 ${round.end||'期末未平'}`,
    `<div class="metrics">${metric(round.end?'本轮净损益':'未平波段损益','chart',money(round.pnl))}${metric('累计含费买入','layers',money(round.invested))}${metric('买卖费用','history',money(total))}${metric('期末余股','focus',number(round.quantity||0,0))}</div>
    ${tabular(['模拟成交日','动作','股数','价格','费用','余股','账户余款','依据'],rows)}
    ${round.add_pnl!=null?`<p class="add-credit">其中加仓股净损益 <b class="${trend(round.add_pnl)}">${money(round.add_pnl)}</b>。按后进先出配对，按股数分摊卖出费用，已含在本轮损益中。</p>`:''}
    ${events.some(row=>row.status!=='模拟成交')?`<details class="details"><summary>未成交与权益调整</summary>${eventsTable(events.filter(row=>row.status!=='模拟成交'))}</details>`:''}
    <p class="copy">${round.end?'从首买到清仓只算一轮，收益率按净损益除以累计含费买入额。':'期末按收盘价估值，不计入胜率。'}日线回放只在下一开盘尝试成交。</p>`,button('dismiss','返回回测'),true)
}
function tradeLedger(data){
  const rounds=roundsFor(data)
  if(!rounds.length)return blank('期间没有成交','展开未成交和空仓原因，查看拦截条件。')
  const rows=rounds.map(round=>{
    const fills=cycleFills(data,round)
    const legs=fills.map(row=>{
      const action={entry:'首买',add:'加仓',take:'止盈',exit:'退出'}[row.kind]||stages[row.kind]
      return `<span class="trade-leg ${row.kind==='add'||row.kind==='take'?row.kind:''}"><b>${esc(action)} ${row.quantity} 股</b><small>${esc(row.day.slice(5))} · ${yuan(row.price)}</small></span>`
    }).join('')
    return `<tr><td><strong>${esc(round.name)}</strong><small>${esc(round.code)} · ${esc(round.entry)}</small></td>
      <td><div class="trade-path">${legs}${!round.end?badge('余 '+round.quantity+' 股','gold'):''}</div></td>
      <td class="${trend(round.pnl)}"><b>${money(round.pnl)}</b><small>${round.end?pct(round.net,true):'未平仓'}</small>${round.add_pnl!=null?`<small class="added-net">其中加仓 ${money(round.add_pnl)}</small>`:''}</td>
      <td>${button('round-detail','明细','right','link',`data-value="${esc(round.code)}:${esc(round.start)}"`)}</td></tr>`
  })
  return tabular(['股票 / 买点','买卖顺序 · 月日 / 成交价（元）','本轮净损益',''],rows,'trade-ledger')
}
function signalDetails(key){
  const data=archive?.kind==='study'?archive.payload:studyResult
  const [day,code]=key.split(':')
  const row=data?.curve.find(item=>item.day===day)
  const point=code?row?.stocks?.[code]:row
  if(!point?.evidence)throw Error('这条历史记录未保存信号依据，不能用最新数据补算')
  const {plan,evidence:proof}=point
  const {indicators:values,sector}=proof
  const contributions=proof.attribution.map(([key,value])=>`<tr><td>${esc(key)}</td><td>${number(value)}</td><td>${track(value/100)}</td></tr>`)
  const next=data.events.find(event=>event.signal===day&&event.code===plan.code)
  const noEntry=plan.kind==='wait'||plan.kind==='entry'&&!plan.quantity
  return dialog(`${plan.name} · ${plan.code} · ${day} 收盘`,
    note(`${stages[plan.kind]} · ${plan.reason}。${plan.blocked||(noEntry?'0 股，未发首买计划':`试算 ${plan.quantity} 股；${interval(plan)}`)}。`,'bluebox')+
    `<div class="evidence"><p>${esc(proof.market)} ${number(proof.market_score)} 分 · ${esc(plan.industry)} ${sector?`第 ${sector.rank} · ${esc(sector.phase)} · ${number(sector.score)} 分`:'缺少同行排名'} · 策略分 ${number(proof.score)}</p>
    <p>20 日涨跌：个股 ${change(values.ret20)} · 行业 ${change(proof.sector20)} · 沪深 300 ${change(proof.index20)}。${proof.topics.length?'同日概念：'+esc(proof.topics.join('、')):''}</p>
    ${['entry','wait','add','restore'].includes(plan.kind)?entryChecklist({plan,opening_checks:point.opening_checks,entry_checks:plan.kind==='add'?null:proof.entry_checks}):''}
    ${point.levels?levelsGrid(point):''}
    <h3>当日技术依据</h3><div class="plan-stats technical">
      ${stat('收盘 / 保护价',`${yuan(plan.reference)} / ${noEntry?'—':yuan(plan.stop)}`)}${stat('MA10 / MA20',`${yuan(values.ma10)} / ${yuan(values.ma20)}`)}${stat('前高 / 前低',`${yuan(values.peak)} / ${yuan(values.support)}`)}
      ${stat('MACD 柱 / 前一柱',`${number(values.hist/100,4)} / ${number(values.hist_prev/100,4)}`)}${stat('CCI14 / RSI14',`${number(values.cci,1)} / ${number(values.rsi,1)}`)}${stat('K / D / J',[values.fast,values.slow,values.kdj].map(value=>number(value,1)).join(' / '))}
      ${stat('ATR14',yuan(values.atr))}${stat('量比 / 回踩量比',`${number(values.volume_ratio)} / ${number(values.pull_volume)}`)}${stat('突破量比',values.break_volume?number(values.break_volume):'—')}
    </div><p>辅助确认：${esc(proof.confirmations.join('、')||'无')}。按信号日保存，不读取后续行情重算。</p>
    ${contributions.length?tabular(['得分贡献','分值','占满分比例'],contributions):''}
    <h3>下一开盘结果</h3>${next?`<p>${next.day} · ${esc(next.status)} · ${esc(next.reason)}${next.opening?` · 开盘 ${money(next.opening)}`:''}${next.price?` · ${next.quantity} 股 × ${money(next.price)}，费用 ${money(next.fee)}`:''}</p>`:`<p>${plan.quantity?'区间内没有下一开盘，末日计划不判成败。':'当日没有发出可执行计划。'}</p>`}</div>`,button('dismiss','返回回测'),true)
}
function reasonRows(pairs,unit){
  const ordered=pairs.sort((left,right)=>right[1]-left[1]||left[0].localeCompare(right[0],'zh-CN'))
  const rows=ordered.map(([reason,total])=>`<p><span>${esc(reason)}</span><b>${total} ${unit}</b></p>`)
  if(rows.length<=6)return rows.join('')
  return `${rows.slice(0,6).join('')}<details><summary>其余 ${rows.length-6} 类原因</summary>${rows.slice(6).join('')}</details>`
}
function primaryReasons(items){
  const first=new Map()
  for(const [reason,count] of items){
    const primary=reason.split('；')[0]
    first.set(primary,(first.get(primary)||0)+count)
  }
  return [...first].sort((left,right)=>right[1]-left[1]||left[0].localeCompare(right[0],'zh-CN'))
}
function idleBreakdown(idle){
  const items=Object.entries(idle)
  if(!items.length)return '<p>无空仓等待信号日</p>'
  const first=primaryReasons(items)
  const reasons=reasonRows(first,'日')
  if(first.length===items.length)return reasonRows(items,'日')
  return `<small>按每个交易日的首个原因归类，每天只计一次。</small>${reasons}<details><summary>展开 ${items.length} 种原始原因组合</summary>${reasonRows(items,'日')}</details>`
}
function rollingReview(review){
  if(!review)return ''
  if(!review.count)return `<div class="footnote">不足 ${review.size} 个交易日，不能检查不同起点的表现。</div>`
  const last=review.rows.at(-1)
  const caution=review.median<=0||last.net<0||review.stress_median<=0||last.stress.net<0
  return `<div class="rolling-review">${section(`换个起点 · ${review.size} 个交易日`,badge(caution?'不同起点表现不稳':'样本内复核',caution?'gold':'gray'))}
    <div class="window-stats">${stat('盈利窗口',`${review.positive} / ${review.count}`,`总计 ${review.inactive} 个无成交窗口`)}${stat('收益中位数',change(review.median))}${stat('最差收益',change(review.worst))}${stat('最近窗口',change(last.net),`${last.start} 至 ${last.end}`)}</div>
    <div class="footnote">费用翻倍、买卖各滑点 0.1% 后，${review.positive} 个盈利窗口中仍有 ${review.resilient} 个盈利，全部窗口收益中位数 ${change(review.stress_median)}，最差 ${change(review.stress_worst)}。<br>每天以同一本金空仓起步，完整跑满 ${review.size} 日。窗口相互重叠，期末含浮动盈亏，盈利窗口占比不是交易胜率。${caution?'当前证据不足以支持放大仓位。':''}</div></div>`
}
function stockChart(data,code){
  const symbols={entry:['▲ 建仓','M0 -6L6 5H-6Z'],add:['✚ 加仓','M-2 -6H2V-2H6V2H2V6H-2V2H-6V-2H-2Z'],take:['◆ 止盈','M0 -6L6 0L0 6L-6 0Z'],exit:['▼ 退出','M0 6L6 -5H-6Z']}
  const dates=data.curve.map(row=>row.day)
  const points=data.curve.map(row=>row.stocks[code])
  const series=[
    {label:'收盘价',data:points.map(stock=>stock.stale?null:stock.mark),color:'var(--plot)'},
    {label:'MA20',data:points.map(stock=>stock.levels?.ma20),color:'var(--gold)'},
    {label:'持仓保护价',data:points.map(stock=>stock.quantity&&!stock.stale?stock.stop:null),color:'var(--green)'}
  ].filter(line=>line.data.some(Number.isFinite))
  if(!series.length)return ''
  const fills=data.events.filter(event=>event.code===code&&event.status==='模拟成交').map(event=>{
    const [label,shape]=symbols[event.kind]
    const title=`${event.signal} 收盘信号 → ${event.day} 开盘模拟${label.slice(2)} ${event.quantity} 股 × ${money(event.price)}`
    const action=points[dates.indexOf(event.signal)]?.evidence?`data-action="signal-detail" data-value="${esc(event.signal)}:${esc(code)}"`:''
    return {index:dates.indexOf(event.day),price:event.price,kind:event.kind,shape,label,title,action,day:event.day,quantity:event.quantity}
  })
  const buttons=fills.map(fill=>`<button type="button" class="fill-chip ${esc(fill.kind)}" ${fill.action||'disabled'} title="${esc(fill.title)}"><b>${fill.label} · ${esc(fill.day.slice(5))}</b><span>${fill.quantity} 股 × ${money(fill.price)}</span></button>`)
  return `<div class="stock-chart"><div class="legends"><strong>价格与买卖点</strong>${series.map(line=>`<span class="line-key">${swatch(line.color)}${line.label}</span>`).join('')}</div>
    ${chart(series,dates,yuan,'stock-'+code,fills)}
    ${fills.length?`<div class="fill-list">${buttons.join('')}</div><small>标记是次日开盘模拟成交价，不是收盘价。点标记或成交卡查看前一交易日的信号与价位。</small>`:'<small>区间内没有模拟成交，不把未通过的信号画成买卖点。</small>'}</div>`
}
function stockHistory(data,code,onlySignals){
  const rows=[]
  for(const row of [...data.curve].reverse()){
    const stock=row.stocks[code]
    const plan=stock.plan
    if(onlySignals&&!stock.evidence)continue
    const levels=stock.levels||{}
    const date=stock.evidence?button('signal-detail',row.day,'','link',`data-value="${row.day}:${code}"`):esc(row.day)
    rows.push(`<tr><td>${date}</td><td>${esc(stock.phase)}</td><td>${stock.stale?'缺价':yuan(stock.mark)}</td><td>${stock.quantity}</td><td>${planBadge(plan)}</td><td>${plan?.quantity||'—'}</td><td>${interval(plan)}</td><td>${yuan(levels.stop)}</td><td>${yuan(levels.first)} / ${yuan(levels.second)}</td><td>${yuan(levels.peak)}</td><td class="text">${esc(stock.decision)}</td></tr>`)
  }
  return rows.length?tabular(['信号日','状态','收盘','持股','次日动作','计划股数','执行区间','保护参考','1R / 2R','前高','依据或未通过原因'],rows,'events-table'):blank('未出现买卖形态','查看空仓原因或展开每日记录，不会强行成交。')
}
function stockReview(data,item){
  const review=item.review
  const counts=item.counts
  const rows=Object.entries(item.reasons).sort((left,right)=>right[1]-left[1])
  const mainReason=review.orders?'首买计划均未成交':rows[0]?`${rows[0][0]} · ${rows[0][1]} 天`:'—'
  const paused=managementBlocks(data,item.code)
  const blocked=new Map()
  for(const row of data.curve.slice(0,-1)){
    const plan=row.stocks[item.code].plan
    if(plan?.kind==='entry'&&plan.blocked)blocked.set(plan.blocked,(blocked.get(plan.blocked)||0)+1)
  }
  return `<details class="panel block details stock-review" data-code="${item.code}" ${data.portfolio.length===1?'open':''}>
    <summary>${esc(item.name)} ${item.code} · ${item.fills?`建仓 ${review.fills} 次，加仓 ${counts.add||0} 次，止盈 ${counts.take||0} 次，退出 ${counts.exit||0} 次`:'未建仓 · '+esc(mainReason)}</summary>
    <div class="window-stats">${stat('可跟进空仓日',review.flat,`其中 ${review.waiting} 日未出现形态`)}${stat('出现首买形态',review.orders+review.blocked,`${review.blocked} 次未通过风控`)}${stat('首买计划',review.orders,`${review.orders-review.fills} 次开盘未成`)}${stat('成功建仓',review.fills,review.pending?'末日另有待核验计划':`已平 ${item.cycles} 轮`)}</div>
    ${stockChart(data,item.code)}
    <div class="reason-grid"><div><h3>空仓无计划 · 每日首因</h3>${reasonRows(rows,'日')||'<p>无</p>'}</div><div><h3>其中：已出现首买形态，未通过风控</h3>${reasonRows([...blocked],'次')||'<p>无</p>'}
      <h3>首买已发计划，开盘未成交</h3>${reasonRows(Object.entries(review.missed),'次')||'<p>无</p>'}
      <h3>全部买卖开盘未成交</h3>${reasonRows(Object.entries(item.skipped),'次')||'<p>无</p>'}${item.opened?`<p>期末 ${item.opened.quantity} 股 · 标记 ${money(item.opened.mark)} · 未平 ${money(item.opened.pnl)}</p>`:''}</div></div>
    ${paused.length?`<div class="footnote">${esc(paused.join('；'))}</div>`:''}
    ${stockHistory(data,item.code,true)}<details class="details"><summary>展开 ${item.code} 全部 ${data.curve.length} 个交易日</summary>${stockHistory(data,item.code,false)}</details>
    <div class="footnote">点信号日期查看指标、参考价位和下一开盘结果。末日计划没有下一开盘，不计入首买统计。</div></details>`
}
function managementBlocks(data,code){
  const reasons=new Map()
  for(const row of data.curve.slice(0,-1)){
    for(const [symbol,stock] of Object.entries(row.stocks)){
      const plan=stock.plan
      if((code&&symbol!==code)||!plan?.blocked||!['add','take','exit'].includes(plan.kind))continue
      const key=`${stages[plan.kind]}未发计划：${plan.blocked}`
      reasons.set(key,(reasons.get(key)||0)+1)
    }
  }
  return [...reasons].sort((left,right)=>right[1]-left[1]).map(([reason,total])=>`${reason}（${total} 次）`)
}
function portfolioSummary(data){
  const rows=data.portfolio.map(item=>{
    const status=item.opened?`持有 ${item.opened.quantity} 股`:item.fills?'已平仓':'未建仓'
    return `<tr><td>${button('stock-review',item.name||item.code,'','link',`data-value="${item.code}"`)}<small>${item.code} · ${esc(item.industry)}</small></td>
      <td>${badge(status,item.opened?'teal':'gray')}</td><td class="${trend(item.pnl)}"><strong>${money(item.pnl)}</strong><small>贡献 ${pct(item.contribution,true)}</small></td>
      <td>${money(item.realized)} / ${money(item.floating)}</td><td>${item.review.fills} / ${item.counts.add||0} / ${item.counts.take||0} / ${item.counts.exit||0}</td>
      <td>${item.wins} / ${item.cycles}<small>${item.cycles?pct(item.rate):'胜率未定义'}</small></td><td>${money(item.fees)}</td></tr>`
  })
  const blocked=managementBlocks(data)
  return `<section class="panel">${section('分仓损益',badge(`最多同时持有 ${data.scenarios[0].max_held} 只`,'gray'))}
    ${tabular(['股票 / 代码','期末','扣费损益','已平 / 未平','建 / 加 / 减 / 退','胜 / 完整轮','费用'],rows,'stock-summary')}
    <div class="footnote">${blocked.length?`<p class="caution">${esc(blocked.slice(0,3).join('；'))}</p>`:''}点击股票查看逐日信号。每票贡献 = 该票净损益 ÷ 账户总本金。未平波段按收盘估值，不计胜率。</div></section>`
}
function portfolioDaily(data){
  const rows=[...data.curve].reverse().map(row=>`<tr><td>${row.day}</td><td>${esc(row.market)}</td><td>${esc(row.code||'空仓')}</td><td>${money(row.cash)}</td><td>${money(row.value)}</td><td>${money(row.nav)}</td><td>${pct(row.exposure)}</td><td>${pct(row.drawdown)}</td><td>${money(row.reserved)}</td></tr>`)
  return `<details class="panel block details" id="studyDaily"><summary>每日总账 · 持仓、现金与净值</summary>${tabular(['交易日','市场','模拟持有','现金','持仓市值','净值','仓位','回撤','次日预留'],rows,'events-table')}</details>`
}
function quarterlyReview(data){
  if(!data.portfolio||!data.quarters||data.quarters.length<2)return ''
  const inactive=data.quarters.filter(quarter=>!quarter.held&&!quarter.cycles)
  const rows=data.quarters.map(quarter=>`<tr><td>${esc(quarter.label)}<small>${esc(quarter.start)} 至 ${esc(quarter.end)}</small></td><td>${quarter.held} / ${quarter.days}</td>
    <td>${quarter.wins} / ${quarter.cycles}<small>${quarter.cycles?pct(quarter.rate):'胜率未定义'}</small></td>
    <td class="${trend(quarter.pnl)}">${money(quarter.pnl)}</td><td>${change(quarter.net)}</td><td>${money(quarter.nav)}</td></tr>`)
  const positive=data.quarters.filter(quarter=>quarter.pnl>0).length
  return `<details class="panel block details quarter-review"><summary>季度盈亏 · ${positive} / ${rows.length} 个季度盈利，最近一季 ${money(data.quarters.at(-1).pnl)}${inactive.length?` · ${inactive.length} 个季度未持仓`:''}</summary>
    ${tabular(['季度 / 实际区间','持有日 / 交易日','盈利 / 已平','净损益','净收益','期末净值'],rows,'events-table')}
    <div class="footnote">季初不重置本金和持仓。净损益包含持仓市值变动，胜率仅按本季度退出的完整波段统计，首尾季度可能不完整。</div></details>`
}
function studyReport(data) {
  const row=data.scenarios[0],counts=row.counts
  const best=data.cycles.find(item=>item.pnl===row.best && item.pnl>0)
  const stress=data.scenarios.find(item=>item.key==='both')
  const estimated=data.estimated+data.measured
  const recent=data.cycles.slice(-5)
  const recentProfit=recent.reduce((total,item)=>total+item.pnl,0)
  const title=data.portfolio?`${data.model.name} v${data.model.version} · ${data.portfolio.length===1?data.portfolio[0].name+' '+data.focus:data.portfolio.length+' 只股票'}`:`历史 · ${data.selection.name} v${data.selection.version} · ${data.focus||'全市场选一'}`
  const summary=`${title} · ${data.start} 至 ${data.end}`
  const series=[{label:'账户净值',data:data.curve.map(item=>item.nav),color:'var(--plot)'}]
  const activity=`加仓 ${counts.add||0} 次 · 分批止盈 ${counts.take||0} 次`
  return `<div class="study-report block">
    <section class="panel">${section(esc(summary),exportButton(data.id),badge('#'+data.id+' · 模拟','gray'))}
      ${!row.fills?note('未建仓：样本内没有买入成交，资金保持现金。收益为零，胜率未定义。请查看下方首买信号和开盘结果。'):!row.cycles?note('有模拟持仓但没有完整平仓，暂不计算胜率。'):''}
      <div class="metrics">${metric('扣费净损益','chart',`<span class="${trend(row.pnl)}">${money(row.pnl)}</span>`,`本金 ${money(row.initial)}`)}
      ${metric('区间净收益','wave',change(row.net),`期末 ${money(row.nav)}`)}
      ${metric('波段胜率','focus',row.cycles?pct(row.rate):'—',row.cycles?`盈利 ${row.wins} / 已平 ${row.cycles} 轮`:'无已平波段')}
      ${metric('最大回撤','shield',pct(row.drawdown),`交易费用 ${money(row.fees)}`)}</div>
      <div class="wealth-line">${chart(series,data.curve.map(point=>point.day),value=>number(value/100,0),'equity')}
      <div class="study-risk"><h3>收益来源</h3>
        <p>持有 ${row.held} 天，空仓 ${row.flat} 天。${row.reliability?`最长连亏 ${row.reliability.longest_loss} 轮。`:''}</p>
        ${recent.length===5?`<p>最近 5 轮 ${recent.filter(item=>item.pnl>0).length} 胜，合计 <b class="${trend(recentProfit)}">${money(recentProfit)}</b>。</p>`:''}
        ${data.portfolio?`<p>建仓 ${counts.entry||0} 次 · 加仓 ${counts.add||0} 次 · 止盈 ${counts.take||0} 次 · 退出 ${counts.exit||0} 次。</p><p>已平 ${money(row.realized)} · 未平 ${money(row.floating)}。平均仓位 ${pct(row.usage)}。</p>`:''}
        ${best&&data.cycles.length>1?`<p>扣除最大盈利一轮后，其余已平损益 <b class="${trend(row.without_best)}">${money(row.without_best)}</b>。</p>`:''}
        ${data.opened?`<p>期末仍持 ${esc(data.opened.name)} ${data.opened.quantity} 股，未平损益 ${money(row.floating)}，不计胜率。</p>`:''}
        ${stress?`<p>费用翻倍、买卖各滑点 0.1% 后，净收益 ${change(stress.net)}。</p>`:''}
        <small>${row.reliability?.wilson95?`胜率 95% Wilson 区间 ${row.reliability.wilson95.map(value=>pct(value)).join('–')}。`:''}样本内模拟，不能据此推断未来胜率。</small>
      </div></div>
      ${rollingReview(data.rolling)}
    </section>
    ${data.portfolio?portfolioSummary(data):''}
    ${quarterlyReview(data)}
    <section class="panel">${section('逐轮买卖',badge(activity,'teal'),badge(`${row.fills} 笔成交`,'gray'))}${tradeLedger(data)}</section>
    ${data.portfolio?data.portfolio.map(item=>stockReview(data,item)).join(''):''}
    <details class="panel block details"><summary>全部尝试 · ${row.attempts-row.fills} 笔未成交及空仓原因</summary>${eventsTable(data.events)}
      <div class="reason-grid"><div><h3>未成交</h3>${reasonRows(Object.entries(row.skipped),'次')||'<p>无</p>'}</div><div><h3>空仓且无可执行计划</h3>${data.portfolio?'见各股的逐日记录和空仓首因。':idleBreakdown(row.idle)}</div></div></details>
    ${data.portfolio?portfolioDaily(data):`
    <details class="panel block details" id="studyDaily"><summary>每日决策、现金与净值 · 点击信号日期看依据</summary>${tabular(['日期','市场','模拟持有','模拟现金','股票市值','净值','回撤','保护价','次日计划','分数','计划股数','收盘判断'],[...data.curve].reverse().map(point=>`<tr><td>${point.evidence?button('signal-detail',point.day,'','link',`data-value="${esc(point.day)}"`):point.day}</td><td>${esc(point.market)}</td><td>${point.code||'—'}</td><td>${money(point.cash)}</td><td>${money(point.value)}</td><td>${money(point.nav)}</td><td>${pct(point.drawdown)}</td><td>${point.stop?yuan(point.stop):'—'}</td><td>${point.plan?esc(point.plan.code)+' '+planBadge(point.plan):'—'}</td><td>${number(point.score)}</td><td>${point.plan?.quantity||'—'}</td><td class="text">${esc(point.decision||'区间结束')}</td></tr>`),'events-table')}</details>
    `}
    <details class="panel block details"><summary>数据与模拟边界 · 逐股双源留痕 ${data.dual_days??'—'} / ${row.days} 日 · 成交额估算 ${estimated?pct(data.estimated/estimated):'—'}</summary><div class="plan-inner">${configSummary({...data.selection,boards:data.boards})}
      ${data.portfolio?`<div class="rulebook"><ol>${data.model.rules.map(rule=>`<li>${esc(rule)}</li>`).join('')}</ol></div><p class="copy">按指定清单全期推演。若清单来自期末候选或事后挑选，存在选样偏差，不能当作历史上可提前选出的组合。</p>`:''}
      <p class="copy">收盘决策，只在次日开盘价模拟，区间买卖开盘越界放弃。盘中触及原保护价，收盘记为退出，下一开盘尝试，不倒填触发价。按税前除权日模拟权益。佣金万 2.5、单笔最低 5 元，过户费十万分之一，卖出印花税万 5。</p>
      <p class="copy">${row.days} 日中，${data.verified} 日有收盘记录、${data.dual_days??'—'} 日有逐股双源留痕、${data.topic_days} 日有同日概念；成交额 ${number(data.measured,0)} 条实测、${number(data.estimated,0)} 条估算。${row.estimated_limits} 次尝试按板别估算历史涨跌停，${row.stale} 个持有日缺价沿用上次估值。历史名单、ST 和退市记录不完整，有幸存者偏差。</p>
    </div></details></div>`
}
function progressBox() {
  if(job?.error)return note(job.error)
  if(!job?.running)return ''
  return `<section class="panel padded"><div class="row"><strong>${esc(job.message)}</strong><small>可切到其他页面</small></div>${track(job.total?job.done/job.total:0)}</section>`
}
function testPage() {
  const config=state.state.config
  if(!state.model)return blank('请重启波段助手','原服务尚未加载自选模型。关闭全部助手窗口，等待原服务退出后重新打开。')
  if(!state.strategies.some(item=>item.key===config.key && item.version===config.version))return blank('旧版策略已停用','请确认资金与交易板后启用当前规则。',go('options','资金与规则','primary'))
  const latest=state.sync.day
  const saved=studyMatches(studyResult)?studyResult:null
  const start=state.earliest>`${latest.slice(0,4)}-01-01`?state.earliest:`${latest.slice(0,4)}-01-01`
  return head('策略回测',`${state.model.name} v${state.model.version} · 只交易填入的股票，按收盘信号在下一开盘模拟。`,go('options','资金与规则','secondary'))+
    `<section class="panel"><form id="testForm" class="filters">
      ${field('开始日期','start',studyDraft?.start??saved?.requested[0]??start,'date',`required min="${state.earliest}" max="${latest}"`)}
      ${field('截止日期','end',studyDraft?.end??saved?.requested[1]??latest,'date',`required min="${state.earliest}" max="${latest}"`)}
      ${field('模拟本金（元）','initial',studyDraft?.initial??(saved?.scenarios[0].initial||config.nav)/100,'number','min="0.01" step="0.01" required')}
      ${field(`股票代码（1–${state.max_codes} 只）`,'code',studyDraft?.code??saved?.focus??memberCodes(),'text','placeholder="多个代码用逗号或空格分隔" maxlength="120" required autocomplete="off"')}
      <button class="primary" id="startStudy" type="submit" ${job?.running?'disabled':''}>${icon('chart')}运行回测</button>
    </form><div class="footnote">多票共用一份本金，逐票计算买卖和盈亏。${members().length?testStock(memberCodes(),'填入我的组合'):go('target','管理自选组合')}　${button('study-history','查看历史回测','history','link')}</div>
    <div id="capitalNotice" class="footnote caution" hidden>模拟本金不同于当前试算净值 ${money(config.nav)}。整手和分仓额度会改变交易路径。${button('use-nav','用当前净值','refresh','link')}</div><div id="pendingInputs" class="footnote caution" hidden>代码或条件已变，已隐藏上次结果。请点击「运行回测」。</div></section>
    <div id="jobProgress">${progressBox()}</div><div id="reportHost">${saved&&!job?.running?studyReport(saved):job?.running?'':blank('等待运行','使用本地历史行情，包含估算数据。结果自动保存到历史复盘。')}</div>`
}
function historyPage() {
  if(archive){
    const data=archive.payload
    const back=button('back-history','返回历史','history')
    if(archive.kind==='study')return back+studyReport({...data,id:archive.id})
    if(['daily','replay'].includes(archive.kind))return dashboard({...data,id:archive.id},true)+(data.pinned||data.basket?`<div class="block">${targetView(data,true)}</div>`:'')
    if(archive.kind==='basket')return back+note(archive.label,'bluebox')+(data.archive?basketPage({basket:data.archive},true):`<section class="panel padded">${(data.after.members||[]).map(item=>`<p>${esc(item.code)} · ${esc(item.name)}　${esc(item.since)} 加入</p>`).join('')}</section>`)
    if(archive.kind==='release')return back+note(`人工复盘 · ${data.review.category||'未归类'}　笔记：${data.review.note||'未填写'}`,'bluebox')+targetView({pinned:data.review.target},true)
    if(archive.kind==='pin')return back+`<section class="panel padded block">${configSummary(data.config)}${evidence(data.original,true)}</section>`
    return back+`<section class="panel padded block">${configSummary(data)}<p>试算净值 ${money(data.nav)} · 可用现金 ${money(data.cash)} · 峰值 ${money(data.peak)}</p></section>`
  }
  const rows=historyData?.rows||[]
  const categories=Object.entries(historyData?.categories||{}).filter(([,count])=>count)
  return head('历史复盘','打开记录查看当时的参数与原始结果。按日期重算使用当前策略，不会更换已锁定目标。')+
    `<section class="panel"><form class="filters" id="replayForm">${field('重算日期','day',state.sync?.day||'','date',`required max="${state.sync?.day||''}" min="${state.earliest||''}"`)}<button type="submit" class="primary">${icon('history')}按当前策略重算</button></form></section>
    <section class="panel">${section('本地记录',`<select aria-label="记录类型" id="kindFilter"><option value="">日常记录</option>${Object.entries(kinds).map(([key,label])=>`<option value="${key}" ${key===historyKind?'selected':''}>${label}</option>`).join('')}</select>`)}
    ${categories.length?`<div class="footnote" id="reviewReasons">全部已结束跟踪 · ${categories.map(([label,count])=>`${esc(label)} ${count} 次`).join('　')}。人工标注，不计入策略胜率。</div>`:''}
    ${rows.length?tabular(['编号','类型','日期','记录内容','操作','保存时间','校验摘要'],rows.map(row=>`<tr><td>#${row.id}</td><td>${badge(kinds[row.kind]||row.kind,'gray')}</td><td>${esc(row.day)}</td><td class="text">${esc(row.label)}</td><td><div class="actions">${button('open-record','查看','right','link',`data-value="${row.id}"`)}</div></td><td>${timestamp(row.created)}</td><td><code>${esc(row.digest.slice(0,10))}</code></td></tr>`),'records-table'):blank('暂无对应记录')}
    <div class="actions padded">${historyStack.length?button('prev-records','上一页'):''}${historyData?.more?button('next-records','下一页'):''}</div></section>`
}
function feedTable(headers,rows){
  return tabular(headers,rows.map(row=>`<tr>${row.map((cell,index)=>{
    const style=headers[index]==='状态'?'status':index===row.length-1?'text':''
    return `<td class="${style}" data-label="${esc(headers[index])}">${cell}</td>`
  }).join('')}</tr>`),'feed-table')
}
function feedPage() {
  if(!feedData)return blank('行情状态未载入','请刷新状态',button('reload-feed','刷新'))
  const data=feedData
  const labels={partial:'部分可用',ok:'正常',denied:'权限不足',error:'失败',running:'进行中',skipped:'跳过'}
  const period=data.window
  const calendar=period?.session?`深交所日历 · ${data.close} 后首个交易日 ${period.session}`:period?.warning||'日历未核验'
  return head('行情数据',`北京时间 ${timestamp(data.checked)} · ${calendar}`,button('manual','使用与维修','info')+button('calendar','核验日历','calendar')+button('reload-feed','刷新状态','refresh'))+
    note(data.manual.message,data.manual.kind?'bluebox':'')+`<div class="metrics">
      ${metric('已核验收盘','calendar',esc(data.close||'—'),timestamp(data.completed))}
      ${metric('全 A 覆盖','layers',`${data.synced} / ${data.close_total}`,`当日日线 ${data.bars} 条`)}
      ${metric('快照有效','wave',data.open?number(data.fresh,0):'非交易时段',`最近报价 ${timestamp(data.newest)}`)}
      ${metric('可用公告截至','data',esc(data.notice||'—'),`公告覆盖 ${data.reported} 只`)}
    </div><section class="panel">${section('多源同步',badge(data.busy?'正在运行':'本地数据','gray'))}
      ${feedTable(['来源','用途','状态','数据日期','接收时间','条数','说明'],data.providers.map(row=>[`<strong>${esc(row.provider)}</strong>`,row.kind==='full'?'收盘':'盘中',badge(labels[row.status]||row.status,row.status==='ok'?'teal':'gold'),esc(row.day),timestamp(row.received),number(row.rows,0),esc(row.detail)]))}
      <div class="footnote">网页运行期间盘中按约 ${data.interval} 秒同步全市场，自选组合页可见时每 ${data.watch_interval} 秒复核留存股票；超过 ${data.max_age} 秒的报价不作交易提示。15:30 后核验收盘。源权限不足时保留真实状态，不用估算冒充三源核验。</div></section>
    <section class="panel">${section('同步记录',badge(data.checks?.day?`${data.checks.day} · 核验 ${data.checks.verified} / ${data.checks.examined} · 三源 ${data.checks.triple}`:'尚无核验','gray'))}${feedTable(['任务','日期','更新时间','状态','详情'],Object.values(data.jobs).map(row=>[row.kind==='full'?'收盘核验':'全 A 快照',esc(row.day),timestamp(row.updated),badge(labels[row.status]||row.status,row.status==='ok'?'teal':'gold'),esc(row.detail)]))}${data.sync_message?`<div class="footnote">${esc(data.sync_message)}</div>`:''}</section>
    <section class="panel">${section('隔离与缺口',badge('最多列出 20 项','gray'))}${data.issues.length?feedTable(['代码','日期','原因'],data.issues.map(row=>[esc(row.code),esc(row.day),esc(row.detail)])):blank('当日没有登记异常')}
      <div class="footnote">历史日线由本地存量重建，不等同于历史全市场名单。缺行不补价、冲突不交易。若停牌或行情不齐，锁定目标仍保留。</div></section>`
}

function manualBody(source) {
  const inline=text=>esc(text).replace(/`([^`]+)`/g,'<code>$1</code>').replace(/\*\*(.+?)\*\*/g,'<strong>$1</strong>').replace(/\[([^\]]+)\]\(([^)]+)\)/g,(_,label,path)=>
    /^output\/(?:[\p{L}\d_-]+\/)*[\p{L}\d_-]+\.(xlsx|json|txt)$/u.test(path)?button('manual-report',label,'','link',`data-value="${esc(path)}" title="在资源管理器中定位 ${esc(path)}"`):label)
  return source.trim().split(/```[^\n]*\n([\s\S]*?)```/g).map((part,index)=>{
    if(index%2)return `<pre>${esc(part.trim())}</pre>`
    return part.trim().split(/\r?\n\s*\n/).map(block=>{
      const lines=block.split(/\r?\n/)
      if(block.startsWith('### '))return `<h3>${inline(block.slice(4))}</h3>`
      if(block.startsWith('|')&&lines.length>=2){
        const cells=line=>line.slice(1,-1).split('|').map(text=>inline(text.trim()))
        return tabular(cells(lines[0]),lines.slice(2).map(line=>`<tr>${cells(line).map(cell=>`<td>${cell}</td>`).join('')}</tr>`),'manual-table')
      }
      return lines.map(line=>`<p>${inline(line)}</p>`).join('')
    }).join('')
  }).join('')
}
async function showManual() {
  const data=await api('manual')
  const chapters=data.manual.split(/^## /m).slice(1).map(chapter=>{
    const end=chapter.indexOf('\n')
    return [chapter.slice(0,end).trim(),manualBody(chapter.slice(end+1))]
  })
  chapters.push(['最近自检',`<p>上次运行「一键自检.cmd」的结果，不是当前联网状态。请先核对生成时间。</p><pre>${esc(data.report||'尚未生成自检报告。')}</pre>`])
  select('#rail').classList.remove('open')
  dialog('使用说明与维修手册',`<div class="manual"><label>跳转章节<select id="manualChapter">${chapters.map(([title],index)=>`<option value="${index}">${esc(title)}</option>`).join('')}</select></label><p id="manualLocation" role="status">点击蓝色报告名，在资源管理器中定位原件。</p><div id="manualText">${chapters[0][1]}</div></div>`,button('dismiss','返回策略台'),true)
  select('#manualChapter').onchange=event=>{
    select('#manualText').innerHTML=chapters[event.target.selectedIndex][1]
    modal.scrollTop=0
  }
}

function render() {
  nav()
  const body={home:()=>dashboard(state),sectors:sectorPage,target:()=>targetView(state),options:optionsPage,test:testPage,history:historyPage,tools:toolsPage,feed:feedPage}
  const needsData=!state.snapshot && !['options','history','feed'].includes(page)
  select('#main').innerHTML=needsData?blank('暂停计算',state.warning||'等待有效收盘',go('feed','检查行情','primary')):body[page]()
  if(page==='tools'&&!needsData)loadTools()
  if(page==='test'&&!needsData)syncStudyNotice()
}
async function showHistory() {
  historyData=await api('history',{kind:historyKind||null,before:historyStack.at(-1)||null,scope:'current'})
}
async function goTo(next) {
  if(!Object.hasOwn(pages,next))return
  if(modal.open)modal.close()
  if(next==='feed')await readFeed()
  if(next==='history'){historyStack=[];await showHistory()}
  if(next==='test'){
    job=await api('study-status')
    if(job.running)scheduleStudy()
    else if(!job.error&&!studyMatches(studyResult)&&(members().length||studyDraft)){
      const previous=(await api('history',{kind:'study',scope:'current'})).rows[0]
      const report=previous?{...(await api('record',{id:previous.id})).payload,id:previous.id}:null
      const requested=studyDraft?codesText(studyDraft.code):memberCodes()
      studyResult=studyMatches(report)&&requested===report.focus?report:null
    }
  }
  page=next
  archive=null
  select('#rail').classList.remove('open')
  render()
  window.scrollTo(0,0)
  if(next==='target'&&(state.pinned||state.basket))watch()
}
async function reload() {
  setView(await api('overview'))
  if(page==='feed')await readFeed()
  if(page==='history')await showHistory()
  render()
}
let feedTimer
async function readFeed() {
  feedData=await api('feed-status')
  if(feedData.busy){
    clearTimeout(feedTimer)
    feedTimer=setTimeout(pollFeed,5000)
  }
}
async function pollFeed() {
  if(busy){feedTimer=setTimeout(pollFeed,5000);return}
  try{
    const previous=feedData?.busy
    await readFeed()
    if(!feedData.busy && previous){
      if(['home','target','sectors','feed'].includes(page) && !modal.open)await reload()
      const task=Object.values(feedData.jobs).sort((first,second)=>second.updated.localeCompare(first.updated))[0]
      toast(task?.detail||'同步完成，请刷新决策',task?.status==='error')
    } else if(page==='feed')render()
    nav()
  }catch(error){toast(error.message,true)}
}
function expireQuote() {
  clearTimeout(quoteTimer)
  if(state?.basket){
    const line=select('#basketWatch')
    if(line)line.innerHTML=basketWatchLine()
    for(const element of document.querySelectorAll('[data-quote]'))element.innerHTML=liveStock(element.dataset.quote)
    const valid=Object.values(basketQuotes?.stocks||{}).map(item=>Date.parse(item.valid_until)).filter(time=>time>Date.now())
    if(valid.length)quoteTimer=setTimeout(expireQuote,Math.max(1,Math.min(...valid)-Date.now()))
    return
  }
  if(!quote?.stamp)return
  const remaining=Date.parse(quote.valid_until)-Date.now()
  if(remaining>0){quoteTimer=setTimeout(expireQuote,remaining);return}
  quote={status:'已过期',message:'报价或复核时段已过期，等待重新核验。若已持有，请核对实际风险。'}
  document.title='报价已过期 | 波段助手'
  if(select('#watchLine'))select('#watchLine').innerHTML=quoteLine()
  clearQuoteAlert()
}
async function watch() {
  if(!quoteBusy&&state?.basket&&!state.basket.paused&&page==='target'){
    const record=state.id
    quoteBusy=true
    try{
      const result=await api('watch')
      if(record!==state.id)return
      if(result.revision!==state.state.revision||result.token!==state.basket.token||result.signal_day&&result.signal_day!==state.basket.day)throw Error('自选组合或收盘日已变，请刷新页面')
      basketQuotes=result
    }catch(error){
      if(record===state.id)basketQuotes={status:'监测暂停',message:error.message}
    }finally{quoteBusy=false;expireQuote()}
    return
  }
  if(quoteBusy||!state?.pinned||state.pinned.closed)return
  const revision=state.state.revision,day=state.pinned.day,code=state.pinned.code,record=state.id
  const current=()=>state.id===record&&state.state.revision===revision&&state.pinned?.day===day&&state.pinned?.code===code&&!state.pinned.closed
  quoteBusy=true
  try{
    const result=await api('watch')
    if(!current())return
    if(result.revision!=null && result.revision!==revision)throw Error('另一窗口修改了目标或风控，请刷新页面再复核')
    if(!result.stamp&&(result.quantity||['买入区间','减仓区间','止损','退出'].includes(result.status)))throw Error('缺少报价时刻，不显示交易提示')
    if(result.stamp&&(result.signal_day!==day||result.code!==code))throw Error('收盘日或目标已变化，请刷新后重新核对计划')
    if(result.stamp&&(typeof result.valid_until!=='string'||!(Date.parse(result.valid_until)>Date.now())))throw Error('收到的报价已过期，请重新复核')
    if(result.status!==quote?.status)clearQuoteAlert()
    if(result.status!==quote?.status && ['买入区间','减仓区间','止损','退出','拦截'].includes(result.status)){
      toast(`${state.pinned.name} · ${result.status} · ${result.message}`)
      document.title=`${state.pinned.name} · ${result.status} | 波段助手`
    }else if(result.status!==quote?.status)document.title='波段助手 · 策略决策台'
    quote=result
    expireQuote()
  }catch(error){
    if(!current())return
    clearQuoteAlert()
    clearTimeout(quoteTimer)
    quote={status:'监测失败',message:error.message}
    document.title='监测失败 | 波段助手'
  }
  finally{
    quoteBusy=false
    if(select('#watchLine'))select('#watchLine').innerHTML=quoteLine()
  }
}
function scheduleStudy() {
  clearTimeout(jobTimer)
  jobTimer=setTimeout(checkStudy,1000)
}
async function checkStudy() {
  try{
    job=await api('study-status')
    if(page==='test' && select('#jobProgress')){
      select('#jobProgress').innerHTML=progressBox()
      select('#startStudy').disabled=job.running
      syncStudyNotice()
    }
    if(job.running)return scheduleStudy()
    if(job.error){
      if(page==='test'&&select('#reportHost'))select('#reportHost').innerHTML=note('本次回测没有完成：'+job.error)
      return toast(job.error,true)
    }
    if(!job.id)return
    const completed=job
    const record=await api('record',{id:completed.id})
    if(job.token!==completed.token)return
    if(!studyMatches(record.payload))throw Error('策略或交易板已变，原结果可在历史复盘查看')
    studyResult={...record.payload,id:record.id}
    if(page==='test' && select('#reportHost')){
      if(!studyDraft)render()
      else{
        select('#reportHost').innerHTML=studyReport(studyResult)
        syncStudyNotice()
      }
    }
    toast(`回测完成 · ${studyResult.scenarios[0].fills} 笔模拟成交，已保存 #${job.id}`)
  }catch(error){toast(error.message,true)}
}
function getItem(code,active=false) {
  const dataset=archive?.payload||state
  if(active)return dataset.pinned?.item||dataset.review?.target?.item
  if(!archive&&details?.code===code)return details
  return dataset.snapshot?.candidates.find(item=>item.code===code)
}
async function changeBasket(action,values){
  setView(await api('basket',{action,revision:state.state.revision,day:state.snapshot.day,...values}))
  await goTo('target')
  toast(action==='add'?'已加入自选，仅模拟，不代表买入':action==='remove'?'已移除该股票，原记录保留':'已归档到历史复盘，未操作真实持仓')
}
async function act(action,value) {
  if(action.startsWith('tools-'))return toolsClick(action,value)
  if(action==='basket-pick'){
    if(picking.has(value))picking.delete(value)
    else picking.add(value)
    select('.candidates-card').outerHTML=candidatesCard(state.snapshot,selected,false)
    return
  }
  if(action==='basket-picked'||action==='basket-add')return changeBasket('add',{codes:action==='basket-picked'?[...picking]:[value]})
  if(action==='basket-remove'||action==='basket-archive'){
    const single=action==='basket-remove'
    const title=single?`移除 ${value}`:'归档整个组合'
    return dialog(title,note(single?'停止该票后续模拟，未到封存时间的计划会撤销，其他股票的分仓会重新核算。':'停止全部模拟并保留当前持仓、盈亏和记录。归档不是卖出，也不会改变真实持仓。'),button('dismiss','取消')+button(single?'confirm-remove':'confirm-archive','确认'+title,'','primary',`data-value="${esc(value||'')}"`))
  }
  if(action==='confirm-remove'||action==='confirm-archive')return changeBasket(action==='confirm-remove'?'remove':'archive',{code:value,confirm:true})
  if(action==='stock-review'){
    const panel=select(`.stock-review[data-code="${value}"]`)
    panel.open=true
    panel.scrollIntoView({block:'start',behavior:'smooth'})
    return
  }
  if(action==='use-nav'){
    select('#testForm').elements.initial.value=(state.state.config.nav/100).toFixed(2)
    syncStudyNotice(true)
    return
  }
  if(action==='manual')return showManual()
  if(action==='manual-report'){
    const feedback=select('#manualLocation')
    try{
      const result=await api('folder',{report:value})
      feedback.textContent='报告路径：'+result.file
    }catch(error){
      feedback.textContent=error.message
      feedback.scrollIntoView({block:'center'})
    }
    return
  }
  if(action==='round-detail')return roundDetails(value)
  if(action==='study-history'){
    historyKind='study'
    return goTo('history')
  }
  if(action==='go')return goTo(value)
  if(action==='test-target'){
    if(page!=='test')await goTo('test')
    if(job?.running)throw Error('已有回测在运行，请等待完成后再切换股票')
    const code=select('#testForm input[name=code]')
    if(!code)throw Error('请先核对资金与规则或最近收盘记录')
    code.value=value
    syncStudyNotice(true)
    code.focus()
    if(!job?.running)toast('已填入 '+value+'，点击运行回测后生效')
    return
  }
  if(action==='refresh')return reload()
  if(action==='folder')return api('folder')
  if(action==='update'){
    const result=await api('update')
    toast(result.message)
    await readFeed()
    nav()
    if(page==='feed')render()
    if(result.started&&!feedData.busy)await reload()
    return
  }
  if(action==='reload-feed'){await readFeed();return render()}
  if(action==='calendar'){
    const result=await api('calendar')
    await reload();toast(result.message);return
  }
  if(action==='watch')return watch()
  if(action==='signal-detail')return signalDetails(value)
  if(action==='sector'){
    sectorResults=await api('sector',{industry:value,day:state.snapshot.day,revision:state.state.revision})
    return showSector()
  }
  if(action==='sector-back')return showSector()
  if(action==='sector-item'){
    details=sectorResults.candidates.find(item=>item.code===value)
    return inspectDialog(details,true)
  }
  if(action==='filter'){sectorFilter=value;return render()}
  if(action==='choose'){
    selected=value;details=null
    const dataset=archive?.payload||state
    const item=getItem(selected)
    select('#picker').innerHTML=candidatesCard(dataset.snapshot,selected,!!archive)+actionCard(item,{archived:!!archive})
    if(innerWidth<980)select('#actionCard').scrollIntoView({behavior:'smooth',block:'center'})
    return
  }
  if(action==='search')return dialog('按当前策略查单股',`<form id="searchForm" class="form-stack">${field('沪深京 A 股代码','code','','text','required maxlength="6" pattern="[0-9]{6}" placeholder="输入 6 位股票代码" autofocus')}<button type="submit" class="primary">${icon('search')}分析信号</button></form>`)
  if(action==='detail'||action==='active-detail'){
    const item=getItem(value,action==='active-detail')
    if(!item)throw Error('找不到当前快照，请重新选择')
    return dialog(`${item.name} · ${item.code}`,evidence(item,planInactive(item.plan,action==='active-detail',!!archive)),button('dismiss','返回')+(archive?'':testStock(item.code)),true)
  }
  if(action==='release')return dialog('结束本轮跟踪',`<form class="form-stack" id="releaseForm"><p>${esc(state.pinned.name)} ${state.pinned.code} · 结束后停止本轮推演，保存当前结果与笔记。不会替你卖出。</p>
      <label>本轮主要情况（人工归类）<select name="category">${state.categories.map(label=>`<option>${esc(label)}</option>`).join('')}</select></label>
      <small>先核对券商的实际持股和未成交委托。按计划亏损不等于模型错误；无法判断可选未归类。</small>
      <label>复盘笔记（选填）<textarea rows="4" maxlength="500" name="note" placeholder="例如：开盘超区间未买，或执行与模拟有差异"></textarea></label>
      <button class="primary" type="submit">确认结束并保存</button></form>`)
  if(action==='open-record'){
    if(modal.open){
      modal.close()
      if(page!=='history')await goTo('history')
    }
    archive=await api('record',{id:Number(value)})
    selected=archive.payload.snapshot?.candidates[0]?.code||''
    render();window.scrollTo(0,0);return
  }
  if(action==='back-history'||action==='next-records'||action==='prev-records'){
    if(action==='next-records')historyStack.push(historyData.rows.at(-1).id)
    if(action==='prev-records')historyStack.pop()
    archive=null;await showHistory();render();window.scrollTo(0,0);return
  }
  if(action==='export'){
    const saved=await api(action,{id:Number(value)})
    return dialog('Excel 已保存',`<p class="path">${esc(saved.file)}</p>`,button('dismiss','关闭')+button('folder','查看导出目录','folder','primary'))
  }
}
document.addEventListener('click',event=>{
  const control=event.target.closest('[data-action]')
  const rail=select('#rail')
  if(!control || control.disabled){if(!event.target.closest('#rail'))rail.classList.remove('open');return}
  const {action,value}=control.dataset
  if(action==='menu'){rail.classList.toggle('open');return}
  if(action==='dismiss'){modal.close();return}
  const label={refresh:'正在刷新收盘信号…',pin:'正在保存目标快照…',export:'正在生成 Excel…',update:'正在核对行情更新时间…'}[action]
  perform(label||'正在读取本地数据…',()=>act(action,value))
})
document.addEventListener('keydown',event=>{
  if(!event.target.matches('.fill-marker[data-action]')||!['Enter',' '].includes(event.key))return
  event.preventDefault()
  perform('正在读取信号依据…',()=>signalDetails(event.target.dataset.value))
})
document.addEventListener('input',event=>{
  if(event.target.form?.id==='testForm')syncStudyNotice(true)
})
document.addEventListener('change',event=>{
  if(event.target.form?.id==='testForm')syncStudyNotice(true)
  if(event.target.id==='kindFilter'){
    historyKind=event.target.value
    historyStack=[]
    perform('正在查找历史记录…',async()=>{await showHistory();render()})
  }
})
document.addEventListener('submit',event=>{
  const form=event.target
  if(!['optionsForm','searchForm','testForm','basketForm','releaseForm','replayForm'].includes(form.id))return
  event.preventDefault()
  const formData=new FormData(form)
  const values=Object.fromEntries(formData)
  const revision=state.state.revision
  perform('正在核对输入并计算…',async()=>{
    if(form.id==='optionsForm'){
      const spec=state.strategies[0]
      setView(await api('configure',{revision,key:spec.key,params:{},version:spec.version,boards:formData.getAll('board'),nav:values.nav,cash:values.cash,peak:values.peak}))
      studyResult=null
      await goTo('home');toast('资金与交易板已保存')
    } else if(form.id==='basketForm'){
      await changeBasket('add',{codes:values.codes})
    } else if(form.id==='testForm'){
      const {code,...conditions}=values
      job=await api('study',{...conditions,codes:code,revision})
      studyDraft=values
      studyResult=null
      select('#jobProgress').innerHTML=progressBox()
      select('#startStudy').disabled=true
      syncStudyNotice()
      select('#reportHost').innerHTML=''
      scheduleStudy()
    } else if(form.id==='searchForm'){
      details=await api('inspect',{...values,selected:true})
      inspectDialog(details)
    } else if(form.id==='releaseForm'){
      setView(await api('release',{revision,confirm:true,code:state.pinned.code,note:values.note,category:values.category}))
      modal.close();document.title='波段助手 · 策略决策台';await goTo('home');toast('本轮已存入历史复盘，可重新选择目标')
    } else if(form.id==='replayForm'){
      const result=await api('replay',values)
      archive=await api('record',{id:result.id})
      selected=archive.payload.snapshot.candidates[0]?.code||''
      render();window.scrollTo(0,0)
    }
  })
})
async function boot() {
  try{
    const [view,data]=await Promise.all([api('overview'),api('feed-status')])
    feedData=data
    setView(view)
    render()
    if(feedData.busy)feedTimer=setTimeout(pollFeed,5000)
    if(state.pinned)watch()
  }catch(error){
    try{
      const options=await api('options')
      setView({...options,sync:null,snapshot:null,warning:error.message})
      render()
    }catch(failure){select('#main').innerHTML=blank('启动失败',error.message+' · '+failure.message,button('refresh','重试','refresh','primary')+button('manual','使用与维修','info'))}
  }
}
setInterval(()=>{if(state?.pinned&&!state.pinned.closed||state?.basket&&page==='target'&&!document.hidden)watch()},15000)
document.addEventListener('visibilitychange',()=>{if(!document.hidden){expireQuote();watch()}})
setInterval(async()=>{
  try{
    await api('ping')
    if(busy||modal.open||!state||document.hidden)return
    const data=await api('feed-status')
    if(data.busy&&!feedData?.busy){feedData=data;nav();feedTimer=setTimeout(pollFeed,5000)}
    else if(data.completed && (data.completed!==state.sync?.completed || data.window?.stage!==state.window?.stage) && ['home','target','feed','sectors'].includes(page))await reload()
  }catch(error){toast('本地服务连接中断，请刷新或重新打开助手',true)}
},45000)
boot()
