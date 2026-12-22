let toolsCatalog = null
let toolsResult = null
let toolsSelectedCode = ''
let toolsSelectedName = ''
let toolsBars = 260
let toolsComboTab = 'builtin'
let toolsHistory = []
let toolsHistoryTotal = 0
let toolsHistoryOnlyStock = false
let toolsCatalogKey = ''
let toolsLoadError = ''
let toolsSeq = 0
let toolsDraft = null
let toolsAsOf = ''
const toolsDay = () => toolsAsOf || state.overview.day

const toolsLookupStockName = code => (toolsCatalog?.stocks || []).find(item => item.code === code)?.name || (code === toolsSelectedCode ? toolsSelectedName : '') || ''
const toolsStockName = code => toolsLookupStockName(code) || `股票 ${code}`
const toolsModeLabel = id => (toolsCatalog?.modes || []).find(item => item.id === id)?.label || id || '—'
const toolsBaseLabel = id => (toolsCatalog?.base_strategies || []).find(item => item.id === (id || ''))?.label || (id || '不使用基础策略')
const toolsTime = value => value ? String(value).slice(0, 16).replace('T', ' ') : '—'
const toolsPrice = value => value == null ? '—' : `¥${number(value, 2)}`
const toolsScore = value => value == null ? '—' : number(value, 3)
const toolsPercentInput = value => Number((value * 100).toPrecision(14))

function toolsActionTag(side) {
  if (side === 'buy') return '<span class="buy">买入</span>'
  if (side === 'sell') return '<span class="sell">卖出</span>'
  if (side === 'hold') return '<span class="tag gold">持有</span>'
  return '<span class="tag gray">等待</span>'
}

function toolsRawValue(item) {
  if (item?.raw == null) return '—'
  if (item.value_type === 'percent') return pct(item.raw)
  if (item.value_type === 'ratio') return `${number(item.raw, 2)}x`
  return number(item.raw, 1)
}

function toolsLimits() {
  const limits = toolsCatalog?.limits || {}
  return {
    min: Number(limits.min_bars || 80),
    max: Number(limits.max_bars || 500),
    defaultBars: Number(limits.default_bars || 260),
  }
}

function toolsInitDraft() {
  if (!toolsCatalog) return
  const defaults = new Set(['factor.momentum_20', 'factor.volatility_20'])
  const previous = toolsDraft
  const factors = {}
  for (const info of toolsCatalog.factors || []) {
    const old = previous?.factors?.[info.name]
    factors[info.name] = old
      ? { ...old }
      : { picked: defaults.has(info.name), weight: 1, direction: info.default_direction }
  }
  toolsDraft = {
    name: previous?.name || '我的因子组合',
    mode: previous?.mode || 'all',
    base_strategy: previous?.base_strategy ?? 'strategy.swing_wave',
    confirm_threshold: previous?.confirm_threshold ?? 0.55,
    exit_threshold: previous?.exit_threshold ?? 0.35,
    stop_loss: previous?.stop_loss ?? 0.08,
    factors,
  }
}

function toolsStockSummary() {
  if (!toolsSelectedCode) {
    return '<span class="tag gray">待选择</span><span>请选择股票池，或输入 6 位代码后确认</span>'
  }
  const name = toolsSelectedName || toolsStockName(toolsSelectedCode)
  return `<span class="tag teal">已确认</span><strong>${esc(name)}</strong>${name.includes(toolsSelectedCode) ? '' : `<code>${esc(toolsSelectedCode)}</code>`}<small>下一步：选择组合</small>`
}

function toolsStockPanel() {
  const limits = toolsLimits()
  const stocks = toolsCatalog.stocks || []
  const inPool = stocks.some(item => item.code === toolsSelectedCode)
  const options = `<option value="" ${!toolsSelectedCode || !inPool ? 'selected' : ''}>请选择股票…</option>` +
    stocks.map(item => `<option value="${esc(item.code)}" data-name="${esc(item.name)}" ${item.code === toolsSelectedCode ? 'selected' : ''}>${esc(item.code)} · ${esc(item.name)}</option>`).join('')
  return `<section class="panel tools-stock-panel">
    ${section('1　选择股票', badge(`${stocks.length} 只可选`, 'gray'))}
    <form id="toolsStockForm" class="tools-stock-form">
      <label class="tools-stock-select">股票池
        <select id="toolsStockSelect" aria-label="股票池">${options}</select>
      </label>
      <label>或输入 6 位代码
        <input id="toolsCodeInput" type="text" inputmode="numeric" maxlength="8" value="${esc(toolsSelectedCode)}" placeholder="如 600519" autocomplete="off">
      </label>
      <label>回看日线
        <input id="toolsBarsInput" type="number" min="${limits.min}" max="${limits.max}" step="1" value="${toolsBars}">
      </label>
      <div class="tools-stock-line">
        <div id="toolsStockSummary" class="tools-stock-chosen">${toolsStockSummary()}</div>
        <button type="submit" class="primary">${icon('search')}确认股票</button>
      </div>
    </form>
    <div class="tools-panel-foot">支持沪深 300 选择，也支持直接输入池外 6 位 A 股代码。回看区间过短时，因子或策略可能仍处于预热期。</div>
  </section>`
}

function toolsCustomModeHint(mode) {
  if (mode === 'all') return '与关系：基础策略处于上升段，并且综合分不低于确认阈值。'
  if (mode === 'any') return '或关系：基础策略买入，或综合分上穿确认阈值，任一满足即可。'
  return '纯因子：不使用基础策略，只看综合分上穿确认阈值，跌破退出阈值或止损时离场。'
}

function toolsShortModeLabel(id) {
  if (id === 'all') return '与 · 策略 + 因子确认'
  if (id === 'any') return '或 · 任一条件触发'
  return '纯因子评分'
}

function toolsCustomDirectionOptions(selected) {
  const directions = toolsCatalog?.directions || [
    { id: 'higher', label: '数值越高越好' },
    { id: 'lower', label: '数值越低越好' },
  ]
  return directions.map(item => `<option value="${esc(item.id)}" ${item.id === selected ? 'selected' : ''}>${item.id === 'higher' ? '越高越好' : '越低越好'}</option>`).join('')
}

function toolsCustomForm() {
  if (!toolsDraft) return ''
  const draft = toolsDraft
  const modes = (toolsCatalog.modes || []).map(item => {
    const disabled = draft.base_strategy ? item.id === 'score' : item.id !== 'score'
    return `<option value="${esc(item.id)}" ${item.id === draft.mode ? 'selected' : ''} ${disabled ? 'disabled' : ''}>${esc(toolsShortModeLabel(item.id))}</option>`
  }).join('')
  const bases = (toolsCatalog.base_strategies || []).map(item => `<option value="${esc(item.id)}" ${(item.id || '') === (draft.base_strategy || '') ? 'selected' : ''}>${esc(item.label)}</option>`).join('')
  const pickedCount = Object.values(draft.factors).filter(item => item.picked).length
  const factorItems = (toolsCatalog.factors || []).map(info => {
    const item = draft.factors[info.name] || { picked: false, weight: 1, direction: info.default_direction }
    return `<div class="tools-factor-item ${item.picked ? 'picked' : ''}" data-factor="${esc(info.name)}">
      <label class="check tools-factor-main">
        <input type="checkbox" class="tools-factor-pick" aria-label="${esc(info.label)}" ${item.picked ? 'checked' : ''}>
        <span><strong>${esc(info.label)}</strong><small>${esc(info.description)}</small></span>
      </label>
      <label class="tools-mini">权重
        <input class="tools-factor-weight" type="number" min="0" step="any" required value="${esc(item.weight)}" aria-label="${esc(info.label)}权重" ${item.picked ? '' : 'disabled'}>
      </label>
      <label class="tools-mini">方向
        <select class="tools-factor-dir" aria-label="${esc(info.label)}方向" ${item.picked ? '' : 'disabled'}>${toolsCustomDirectionOptions(item.direction)}</select>
      </label>
    </div>`
  }).join('')
  const disabled = !toolsSelectedCode || !pickedCount
  return `<form id="toolsCustomForm" class="tools-custom-form">
    <div class="tools-form-grid">
      <label class="tools-field-wide">组合名称
        <input id="toolsCustomName" name="name" maxlength="40" required value="${esc(draft.name)}">
      </label>
      <label>组合方式
        <select id="toolsModeInput" name="mode">${modes}</select>
      </label>
      <label>基础策略
        <select id="toolsBaseInput" name="base_strategy">${bases}</select>
      </label>
      <label>确认阈值（%）
        <input id="toolsConfirmInput" name="confirm_threshold" type="number" min="0" max="100" step="any" required value="${toolsPercentInput(draft.confirm_threshold)}">
      </label>
      <label>退出阈值（%）
        <input id="toolsExitInput" name="exit_threshold" type="number" min="0" max="100" step="any" required value="${toolsPercentInput(draft.exit_threshold)}">
      </label>
      <label>固定止损（%）
        <input id="toolsStopInput" name="stop_loss" type="number" min="0" max="50" step="any" required value="${toolsPercentInput(draft.stop_loss)}">
      </label>
      <div class="tools-form-hint" id="toolsModeHint">${esc(toolsCustomModeHint(draft.mode))}</div>
    </div>
    <div class="tools-subhead tools-picker-head">
      <div><h3>选择因子</h3><span>因子先在自身过去 120 日做因果分位，再按权重合成；权重会自动归一化。</span></div>
      <span class="small">至少选择 1 个</span>
    </div>
    <div class="tools-factor-picker">${factorItems}</div>
    <div class="tools-custom-actions">
      <span id="toolsCustomSummary">${pickedCount ? `已选 ${pickedCount} 个因子 · 权重由后端自动归一化` : '请至少选择 1 个因子'}</span>
      <button type="submit" class="primary" ${disabled ? 'disabled' : ''}>${icon('sliders')}运行自定义组合</button>
    </div>
  </form>`
}

function toolsComboCard(combo) {
  const active = toolsResult?.combo?.id === combo.id
  const factors = (combo.factors || []).map(item =>
    `<span class="tools-pill" title="${esc(item.description || '')}">${esc(item.label)} <b>${number(item.weight * 100, 0)}%</b><em>${item.direction === 'lower' ? '低' : '高'}</em></span>`
  ).join('')
  return `<article class="tools-combo-card ${active ? 'active' : ''}">
    <div class="tools-combo-head">
      <div><h3>${esc(combo.name)}</h3><small>${esc(combo.id)}</small></div>
      ${badge(combo.mode_label || toolsModeLabel(combo.mode), 'gray')}
    </div>
    <p>${esc(combo.description || '')}</p>
    <div class="tools-pills">${factors}</div>
    <div class="tools-combo-foot">
      <span>确认 ≥ ${number(combo.confirm_threshold, 2)} · 退出 ≤ ${number(combo.exit_threshold, 2)} · 止损 ${number(combo.stop_loss * 100, 0)}%</span>
      <button type="button" class="primary" data-action="tools-run-combo" data-value="${esc(combo.id)}" ${toolsSelectedCode ? '' : 'disabled'}>${icon('arrow')}运行</button>
    </div>
  </article>`
}

function toolsComboBody() {
  const locked = !toolsSelectedCode
    ? note('请先完成左侧第 1 步确认股票；确认后即可运行内置组合或自定义组合。', 'bluebox')
    : ''
  if (toolsComboTab === 'custom') return locked + toolsCustomForm()
  return locked + `<div class="tools-combo-grid">${(toolsCatalog.combos || []).map(toolsComboCard).join('')}</div>`
}

function toolsComboPanel() {
  const tabs = `<div class="seg">
    <button type="button" class="${toolsComboTab === 'builtin' ? 'on' : ''}" data-action="tools-tab" data-value="builtin">内置组合</button>
    <button type="button" class="${toolsComboTab === 'custom' ? 'on' : ''}" data-action="tools-tab" data-value="custom">自定义组合</button>
  </div>`
  const name = toolsSelectedName || toolsLookupStockName(toolsSelectedCode)
  const selected = toolsSelectedCode
    ? badge(name && !name.includes(toolsSelectedCode) ? `${toolsSelectedCode} · ${name}` : toolsSelectedCode, 'teal')
    : badge('先选股票', 'gold')
  return `<section class="panel tools-combo-panel">
    ${section('2　选择或组合因子规则', tabs, selected)}
    <div id="toolsComboBody">${toolsComboBody()}</div>
  </section>`
}

function toolsEmptyResult() {
  return `<section class="panel block tools-result-empty">
    ${section('3　组合评估结果', badge('等待运行', 'gray'))}
    ${blank('尚未运行组合', '先确认股票，再选择内置组合或自定义因子组合。单股实验不改变全局策略。')}
  </section>`
}

function toolsChartPath(series, getter, mapY, mapX) {
  let path = ''
  let open = false
  series.forEach((point, index) => {
    const value = getter(point)
    if (Number.isFinite(value)) {
      path += `${open ? 'L' : 'M'}${mapX(index).toFixed(1)},${mapY(value).toFixed(1)} `
      open = true
    } else {
      open = false
    }
  })
  return path.trim()
}

function toolsChart(result) {
  const series = (result.series || []).filter(point => point && point.day)
  const prices = series.map(point => point.close).filter(Number.isFinite)
  if (series.length < 2 || prices.length < 2) return ''
  const width = 780
  const height = 218
  const left = 44
  const right = 62
  const priceTop = 20
  const priceBottom = 88
  const scoreTop = 126
  const scoreBottom = 194
  const mapX = index => left + index * (width - left - right) / (series.length - 1)
  const priceMin = Math.min(...prices)
  const priceMax = Math.max(...prices)
  const priceSpan = priceMax - priceMin || 1
  const mapPrice = value => priceTop + (priceMax - value) / priceSpan * (priceBottom - priceTop)
  const confirm = Number(result.action?.confirm_threshold ?? result.combo?.confirm_threshold ?? 0.55)
  const exit = Number(result.action?.exit_threshold ?? result.combo?.exit_threshold ?? 0.35)
  const mapScore = value => scoreBottom - Math.max(0, Math.min(1, value)) * (scoreBottom - scoreTop)
  const pricePath = toolsChartPath(series, point => point.close, mapPrice, mapX)
  const scorePath = toolsChartPath(series, point => point.score, mapScore, mapX)
  const lastPrice = [...series].reverse().find(point => Number.isFinite(point.close))
  const lastScore = [...series].reverse().find(point => Number.isFinite(point.score))
  const dateAt = index => series[index].day.slice(5).replace('-', '/')
  const middle = Math.floor((series.length - 1) / 2)
  let svg = `<line x1="${left}" x2="${width - right}" y1="${priceTop}" y2="${priceTop}" stroke="var(--grid)"/>
    <line x1="${left}" x2="${width - right}" y1="${priceBottom}" y2="${priceBottom}" stroke="var(--grid)"/>
    <line x1="${left}" x2="${width - right}" y1="${scoreTop}" y2="${scoreTop}" stroke="var(--grid)"/>
    <line x1="${left}" x2="${width - right}" y1="${scoreBottom}" y2="${scoreBottom}" stroke="var(--grid)"/>
    <line x1="${left}" x2="${width - right}" y1="${mapScore(confirm)}" y2="${mapScore(confirm)}" stroke="var(--info)" stroke-dasharray="4 4"/>
    <line x1="${left}" x2="${width - right}" y1="${mapScore(exit)}" y2="${mapScore(exit)}" stroke="var(--gold)" stroke-dasharray="4 4"/>
    <text x="4" y="${priceTop + 4}">${number(priceMax, 2)}</text>
    <text x="4" y="${priceBottom + 4}">${number(priceMin, 2)}</text>
    <text x="4" y="${scoreTop + 4}">1.0</text>
    <text x="4" y="${scoreBottom + 4}">0.0</text>
    <text x="${width - right + 6}" y="${mapScore(confirm) + 4}">确认 ${number(confirm, 2)}</text>
    <text x="${width - right + 6}" y="${mapScore(exit) + 4}">退出 ${number(exit, 2)}</text>
    <text x="${left}" y="213" text-anchor="start">${esc(dateAt(0))}</text>
    <text x="${mapX(middle)}" y="213" text-anchor="middle">${esc(dateAt(middle))}</text>
    <text x="${width - right}" y="213" text-anchor="end">${esc(dateAt(series.length - 1))}</text>`
  if (pricePath) svg += `<path d="${pricePath}" fill="none" stroke="var(--plot)" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>`
  if (scorePath) svg += `<path d="${scorePath}" fill="none" stroke="var(--score)" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>`
  if (lastPrice) svg += `<circle cx="${mapX(series.lastIndexOf(lastPrice))}" cy="${mapPrice(lastPrice.close)}" r="4" fill="var(--plot)" stroke="var(--panel)" stroke-width="1.6"/>`
  if (lastScore) svg += `<circle cx="${mapX(series.lastIndexOf(lastScore))}" cy="${mapScore(lastScore.score)}" r="4" fill="var(--score)" stroke="var(--panel)" stroke-width="1.6"/>`
  return `<div class="tools-chart">
    <div class="tools-chart-head">
      <strong>价格与综合分</strong>
      <div class="tools-chart-legend">
        <span>${swatch('var(--plot)')}价格</span>
        <span>${swatch('var(--score)')}综合分</span>
        <span>${swatch('var(--info)')}确认线</span>
        <span>${swatch('var(--gold)')}退出线</span>
      </div>
    </div>
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="价格与综合分走势">${svg}</svg>
  </div>`
}

function toolsResultView(result) {
  const action = result.action || {}
  const market = result.market || {}
  const combo = result.combo || {}
  const metrics = result.metrics || {}
  const thresholdConfirm = Number(action.confirm_threshold ?? combo.confirm_threshold ?? 0.55)
  const thresholdExit = Number(action.exit_threshold ?? combo.exit_threshold ?? 0.35)
  const stopLoss = Number(action.stop_loss ?? combo.stop_loss ?? 0.08)
  const closed = Number(metrics.closed_trades || 0)
  const winning = metrics.win_rate == null ? '—' : pct(metrics.win_rate)
  const totalReturn = metrics.total_net_return
  const avgReturn = metrics.avg_net_return
  const drawdown = metrics.max_drawdown
  const sourceTag = result.source === 'history'
    ? badge(`历史记录 #${result.id}`, 'gold')
    : badge(result.id ? `运行 #${result.id}` : '本次结果', 'gray')
  const openTrade = result.open_trade
  const openNotice = openTrade
    ? note(`模拟持仓：${openTrade.buy_day} 以 ${toolsPrice(openTrade.buy_price)} 买入，截至 ${openTrade.mark_day} 浮动 ${pct(openTrade.unrealized_return, true)}，持有 ${number(openTrade.days, 0)} 个交易日。`, openTrade.unrealized_return >= 0 ? 'bluebox' : '')
    : ''
  const factorRows = (result.factors || []).map(item => {
    const score = item.score
    return `<tr>
      <td class="left"><strong>${esc(item.label)}</strong><small>${esc(item.name)}</small></td>
      <td>${item.direction === 'lower' ? '<span class="tag teal">越低越好</span>' : '<span class="tag">越高越好</span>'}</td>
      <td>${toolsRawValue(item)}</td>
      <td>${score == null ? '<span class="muted">预热中</span>' : `<span class="tools-score-cell"><b>${number(score, 3)}</b>${track(score, 'var(--green)')}</span>`}</td>
      <td>${number(item.weight * 100, 1)}%</td>
      <td>${item.contribution == null ? '—' : number(item.contribution, 3)}</td>
    </tr>`
  })
  const unavailable = (result.factors || []).filter(item => !item.available).map(item => item.label)
  const orders = [...(result.orders || [])].reverse()
  const orderRows = orders.map(order => `<tr>
    <td>${esc(order.day || '—')}</td>
    <td>${toolsActionTag(order.side)}</td>
    <td>${toolsPrice(order.price)}</td>
    <td>${toolsScore(order.score)}</td>
    <td class="text">${esc(order.reason || '')}</td>
  </tr>`)
  const trades = [...(result.trades || [])].reverse()
  const tradeRows = trades.map(trade => `<tr>
    <td>${esc(trade.buy_day || '—')}</td>
    <td>${toolsPrice(trade.buy_price)}</td>
    <td>${esc(trade.sell_day || '—')}</td>
    <td>${toolsPrice(trade.sell_price)}</td>
    <td>${number(trade.days, 0)} 日</td>
    <td><span class="${trend(trade.net_return)}">${pct(trade.net_return, true)}</span></td>
    <td class="text">${esc(trade.buy_reason || '')}${trade.sell_reason ? `<br>${esc(trade.sell_reason)}` : ''}</td>
  </tr>`)
  const assumptions = result.assumptions || {}
  return `<section class="panel block tools-result" id="toolsResultPanel">
    <div class="tools-result-hero">
      <div class="tools-result-main">
        <div class="tools-result-kicker">
          ${sourceTag}
          <span class="muted">数据截至 ${esc(result.as_of)} · 回看 ${number(result.bars, 0)} 根日线${result.created ? ` · 记录于 ${esc(toolsTime(result.created))}` : ''}</span>
        </div>
        <div class="tools-result-stock">
          <h2>${esc(result.name || result.code)}</h2>
          ${result.name && result.name !== result.code ? `<code>${esc(result.code)}</code>` : ''}
        </div>
        <p class="tools-result-quote">收盘 <b>${toolsPrice(market.close)}</b> · 前收 ${toolsPrice(market.previous_close)} · 当日 ${market.change == null ? '—' : change(market.change)}</p>
        <div class="tools-action-line">
          ${toolsActionTag(action.side)}
          <strong>${esc(action.label || '等待')}</strong>
          <span class="muted">综合分 <b class="blue">${toolsScore(action.score)}</b></span>
          <span class="muted">确认 ≥ ${pct(thresholdConfirm)} · 退出 ≤ ${pct(thresholdExit)} · 止损 ${pct(stopLoss)}</span>
        </div>
        <p class="tools-reason">${esc(action.reason || combo.description || '')}</p>
      </div>
      <div class="tools-result-side">
        <small>评估组合</small>
        <strong>${esc(combo.name || '组合')}</strong>
        <span>${esc(combo.mode_label || toolsModeLabel(combo.mode))} · ${esc(toolsBaseLabel(combo.base_strategy))}</span>
        <p>${esc(combo.description || '')}</p>
        <div class="tools-tags">${button('tools-copy', '复制为自定义组合', 'sliders', 'link', 'title="将该次股票、截止日、回看长度、因子和规则带回编辑器"')}</div>
      </div>
    </div>
    <div class="tools-result-body">
      <div class="metrics tools-metrics">
        ${metric('综合分', 'sliders', toolsScore(action.score), `确认 ≥ ${number(thresholdConfirm, 2)} · 退出 ≤ ${number(thresholdExit, 2)}`)}
        ${metric('已平仓交易', 'chart', number(closed, 0), metrics.open_position ? '当前模拟持有中' : '当前模拟空仓')}
        ${metric('胜率', 'shield', winning, `平均单笔 ${avgReturn == null ? '—' : pct(avgReturn, true)}`)}
        ${metric('已平仓累计', 'wallet', totalReturn == null ? '—' : `<span class="${trend(totalReturn)}">${pct(totalReturn, true)}</span>`, `最大回撤 ${drawdown == null ? '—' : pct(drawdown)}`)}
      </div>
      ${openNotice}
      ${toolsChart(result)}
      <div class="tools-subhead">
        <div><h3>因子贡献</h3><span>因果分位窗口 120 日，至少 20 个有效观测；缺失不补造，分位越高代表在该因子方向下越有利。</span></div>
        ${unavailable.length ? badge(`${unavailable.length} 个因子预热中`, 'gold') : badge('因子已就绪', 'teal')}
      </div>
      ${tabular(['因子', '方向', '最新原值', '因果分位', '权重', '贡献'], factorRows, 'tools-table')}
      ${unavailable.length ? `<div class="tools-inline-note">仍处于预热期：${esc(unavailable.join('、'))}。可用权重 ${pct(action.available_weight == null ? 1 : action.available_weight)}。</div>` : ''}
      <div class="tools-subhead">
        <div><h3>近期组合信号</h3><span>信号日收盘形成，下一可交易交易日开盘价模拟成交；此处只作人工参考。</span></div>
        ${badge(`${orders.length} 条`, 'gray')}
      </div>
      ${orders.length ? tabular(['日期', '方向', '参考价', '综合分', '触发理由'], orderRows, 'tools-table') : '<div class="tools-none">该回看窗口内暂无组合信号。</div>'}
      <details class="lab-fold tools-fold" ${trades.length ? '' : 'open'}>
        <summary>已平仓交易明细（${trades.length} 笔）</summary>
        ${trades.length ? tabular(['买入日', '买入价', '卖出日', '卖出价', '持有', '净收益', '买入 / 卖出理由'], tradeRows, 'tools-table') : '<div class="tools-none">当前回看窗口内没有完整平仓交易。与模式或确认阈值较严格时，样本期内可能只观察不交易。</div>'}
      </details>
      <div class="tools-result-foot">
        <strong>口径与边界</strong>
        <p>${esc(assumptions.execution || '信号日收盘形成，下一可交易开盘价成交')}；T+1；${esc(assumptions.fees_note || '')}。</p>
        <p>${esc((result.notes || []).join(' '))}</p>
      </div>
    </div>
  </section>`
}

function toolsHistoryPanel() {
  const rows = (toolsHistory || []).map(run => `<tr>
    <td><button type="button" class="link" data-action="tools-open-history" data-value="${run.id}">#${run.id}</button></td>
    <td>${esc(toolsTime(run.created))}<small>截至 ${esc(run.as_of)}</small></td>
    <td class="left"><strong>${esc(run.name || run.code)}</strong>${run.name && run.name !== run.code ? `<small>${esc(run.code)}</small>` : ''}</td>
    <td class="left">${esc(run.combo_name || '组合')}<small>${esc(run.combo_id || 'custom')} · ${esc(run.mode || '')}</small></td>
    <td>${toolsActionTag(run.action)} ${esc(run.action_label || '')}</td>
    <td>${toolsScore(run.score)}</td>
    <td class="text">${esc(run.summary || '')}</td>
  </tr>`)
  const filter = toolsSelectedCode
    ? button('tools-history-filter', toolsHistoryOnlyStock ? '查看全部' : '只看当前股票', 'search', toolsHistoryOnlyStock ? 'primary' : 'secondary')
    : ''
  const scope = toolsHistoryOnlyStock && toolsSelectedCode
    ? `当前仅显示 ${toolsSelectedCode} 的运行记录。`
    : '显示最近 30 条运行记录。'
  return `<section class="panel block tools-history">
    ${section('运行历史', filter + button('tools-history-refresh', '刷新', 'refresh'), badge(`累计 ${toolsHistoryTotal} 条`, 'gray'))}
    <div class="tools-history-note">${esc(scope)} 每次运行都会保存股票、组合参数、因子分位和结果到独立库 <code>data/tool_lab.sqlite3</code>。</div>
    ${rows.length ? tabular(['编号', '运行时间', '股票', '组合', '动作', '综合分', '摘要'], rows, 'tools-history-scroll') : blank('暂无运行历史', '选择股票并运行一个组合后，这里会出现可回看的记录。')}
  </section>`
}

function toolsPage() {
  if (!toolsCatalog || toolsCatalog.as_of !== toolsDay()) {
    const body = toolsLoadError
      ? `<div class="empty">${icon('sliders')}<strong>工具目录加载失败</strong><p>${esc(toolsLoadError)}</p>${button('tools-retry', '重新加载', 'refresh', 'primary')}</div>`
      : '<div class="loading"><i></i>正在读取因子、组合与股票池…</div>'
    return head('工具组合', '选择股票和组合，查看历史评估') +
      `<section class="panel block"><div id="toolsRoot">${body}</div></section>`
  }
  const actions = (toolsAsOf && toolsAsOf !== state.sync.day ? button('tools-latest', '回到最新收盘', 'calendar') : '') + button('tools-refresh', '刷新目录', 'refresh')
  return head(
    '工具组合',
    `数据截至 ${toolsCatalog.as_of} · 单股实验独立保存，不替换策略选项`,
    actions,
    badge(`${(toolsCatalog.factors || []).length} 个因子 · ${(toolsCatalog.combos || []).length} 个内置组合`, 'gray')
  ) +
    note((toolsDay() !== state.sync.day ? `历史研究 · 仅使用 ${toolsDay()} 及之前的数据。` : '') + '选择股票和组合，按信号后的可交易开盘价模拟。结果保存在运行历史，不会更换当前跟踪股票。', 'bluebox') +
    `<div class="tools-layout">
      <div id="toolsStockHost">${toolsStockPanel()}</div>
      <div id="toolsComboHost">${toolsComboPanel()}</div>
    </div>
    <div id="toolsResultHost">${toolsResult ? toolsResultView(toolsResult) : toolsEmptyResult()}</div>
    <div id="toolsHistoryHost">${toolsHistoryPanel()}</div>`
}

async function toolsFetchCatalog() {
  const seq = ++toolsSeq
  const data = await api('tools-catalog', { as_of: toolsDay() })
  if (seq !== toolsSeq || page !== 'tools') return
  const previousAsOf = toolsCatalog?.as_of
  toolsCatalog = data
  toolsCatalogKey = data.as_of
  if (toolsSelectedCode) toolsSelectedName = data.stocks.find(item => item.code === toolsSelectedCode)?.name || ''
  toolsLoadError = ''
  toolsHistoryOnlyStock = false
  toolsInitDraft()
  toolsHistory = data.history || []
  toolsHistoryTotal = data.history_total || 0
  if (previousAsOf && previousAsOf !== data.as_of && toolsResult?.source === 'live') {
    toolsResult = null
  }
  render()
}

async function loadTools(force = false) {
  if (page !== 'tools') return
  const key = toolsDay()
  if (toolsCatalog && !force && toolsCatalogKey === key) return
  try {
    await toolsFetchCatalog()
  } catch (error) {
    toolsLoadError = error.message || '加载失败'
    const root = select('#toolsRoot')
    if (root) {
      root.innerHTML = `<div class="empty">${icon('sliders')}<strong>工具目录加载失败</strong><p>${esc(toolsLoadError)}</p>${button('tools-retry', '重新加载', 'refresh', 'primary')}</div>`
    }
    if (force) throw error
  }
}

async function toolsLoadHistory() {
  const args = { limit: 30 }
  if (toolsHistoryOnlyStock && toolsSelectedCode) args.code = toolsSelectedCode
  const data = await api('tools-history', args)
  toolsHistory = data.runs || []
  toolsHistoryTotal = data.total || 0
  const host = select('#toolsHistoryHost')
  if (host) host.innerHTML = toolsHistoryPanel()
}

function toolsChooseStock(code, name, bars = toolsBars) {
  let clean = String(code || '').trim().toUpperCase()
  if (['SH', 'SZ', 'BJ'].includes(clean.slice(0, 2))) clean = clean.slice(2)
  if (!/^\d{6}$/.test(clean)) throw Error('股票代码必须是 6 位数字，可带 sh/sz/bj 前缀')
  const limits = toolsLimits()
  const size = Number(bars)
  if (!Number.isInteger(size) || size < limits.min || size > limits.max) {
    throw Error(`回看日线必须是 ${limits.min}–${limits.max} 的整数`)
  }
  const changed = clean !== toolsSelectedCode || size !== toolsBars
  if (changed) toolsSelectedName = ''
  toolsSelectedCode = clean
  toolsSelectedName = name || toolsStockName(clean)
  toolsBars = size
  const wasFiltered = toolsHistoryOnlyStock
  if (changed) {
    toolsResult = null
    toolsHistoryOnlyStock = false
  }
  render()
  if (changed && wasFiltered) toolsLoadHistory().catch(() => {})
}

function toolsApplyRunResult(result) {
  toolsResult = result
  toolsSelectedCode = result.code || toolsSelectedCode
  toolsSelectedName = result.name || toolsSelectedName
  toolsHistory = result.history_recent || toolsHistory
  toolsHistoryTotal = result.history_total ?? toolsHistoryTotal + 1
  toolsHistoryOnlyStock = false
  render()
  requestAnimationFrame(() => select('#toolsResultPanel')?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
}

function toolsApplyHistoryResult(result) {
  const previousCode = toolsSelectedCode
  const wasFiltered = toolsHistoryOnlyStock
  toolsResult = result
  toolsSelectedCode = result.code || toolsSelectedCode
  toolsSelectedName = toolsCatalog?.stocks.find(item => item.code === toolsSelectedCode)?.name || ''
  if (wasFiltered && toolsSelectedCode !== previousCode) {
    toolsHistoryOnlyStock = false
    toolsHistory = []
  }
  render()
  if (wasFiltered && toolsSelectedCode !== previousCode) toolsLoadHistory().catch(() => {})
  requestAnimationFrame(() => select('#toolsResultPanel')?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
}

function toolsCaptureDraft() {
  const form = select('#toolsCustomForm')
  if (!form || !toolsDraft) return
  const name = form.querySelector('#toolsCustomName')
  const mode = form.querySelector('#toolsModeInput')
  const base = form.querySelector('#toolsBaseInput')
  const confirm = form.querySelector('#toolsConfirmInput')
  const exit = form.querySelector('#toolsExitInput')
  const stop = form.querySelector('#toolsStopInput')
  if (name) toolsDraft.name = name.value
  if (mode) toolsDraft.mode = mode.value
  if (base) toolsDraft.base_strategy = base.value
  if (confirm && confirm.value.trim() !== '' && Number.isFinite(Number(confirm.value))) toolsDraft.confirm_threshold = Number(confirm.value) / 100
  if (exit && exit.value.trim() !== '' && Number.isFinite(Number(exit.value))) toolsDraft.exit_threshold = Number(exit.value) / 100
  if (stop && stop.value.trim() !== '' && Number.isFinite(Number(stop.value))) toolsDraft.stop_loss = Number(stop.value) / 100
  for (const row of form.querySelectorAll('.tools-factor-item')) {
    const key = row.dataset.factor
    const target = toolsDraft.factors[key]
    if (!target) continue
    const pick = row.querySelector('.tools-factor-pick')
    const weight = row.querySelector('.tools-factor-weight')
    const dir = row.querySelector('.tools-factor-dir')
    if (pick) target.picked = pick.checked
    if (weight && weight.value.trim() !== '' && Number.isFinite(Number(weight.value))) target.weight = Number(weight.value)
    if (dir) target.direction = dir.value
  }
}

function toolsUpdateCustomSummary() {
  const form = select('#toolsCustomForm')
  if (!form) return
  const picked = [...form.querySelectorAll('.tools-factor-pick')].filter(item => item.checked).length
  const summary = select('#toolsCustomSummary')
  if (summary) summary.textContent = picked ? `已选 ${picked} 个因子 · 权重由后端自动归一化` : '请至少选择 1 个因子'
  const submit = form.querySelector('button[type=submit]')
  if (submit) submit.disabled = !toolsSelectedCode || picked === 0
}

function toolsSyncCustomMode() {
  const form = select('#toolsCustomForm')
  if (!form) return
  const mode = form.querySelector('#toolsModeInput')
  const base = form.querySelector('#toolsBaseInput')
  if (!mode || !base) return
  if (!base.value) mode.value = 'score'
  else if (mode.value === 'score') mode.value = 'all'
  if (mode.value === 'score') base.value = ''
  for (const option of mode.options) {
    option.disabled = base.value ? option.value === 'score' : option.value !== 'score'
  }
  const hint = select('#toolsModeHint')
  if (hint) hint.textContent = toolsCustomModeHint(mode.value)
}

function toolsReadCustomPayload() {
  toolsCaptureDraft()
  const draft = toolsDraft
  if (!draft) throw Error('自定义组合尚未初始化')
  const factors = Object.entries(draft.factors)
    .filter(([, item]) => item.picked)
    .map(([name, item]) => ({ name, weight: Number(item.weight), direction: item.direction }))
  if (!factors.length) throw Error('请至少选择 1 个因子')
  if (!factors.every(item => Number.isFinite(item.weight) && item.weight > 0)) {
    throw Error('因子权重必须是大于 0 的有限数值')
  }
  const confirm = Number(draft.confirm_threshold)
  const exit = Number(draft.exit_threshold)
  const stop = Number(draft.stop_loss)
  if (!(exit >= 0 && exit < confirm && confirm <= 1)) {
    throw Error('阈值必须满足 0 ≤ 退出阈值 < 确认阈值 ≤ 100%')
  }
  if (!(stop >= 0 && stop < 0.5)) throw Error('固定止损必须大于等于 0 且小于 50%')
  const base = draft.base_strategy || null
  const mode = base ? (draft.mode === 'score' ? 'all' : draft.mode) : 'score'
  return {
    name: String(draft.name || '').trim() || '我的因子组合',
    description: '用户自定义因子组合，参数随本次运行快照保存',
    mode,
    base_strategy: base,
    confirm_threshold: confirm,
    exit_threshold: exit,
    stop_loss: stop,
    factors,
  }
}

async function toolsClick(action, value) {
  if (action === 'tools-copy') {
    const result = toolsResult
    const combo = result?.combo
    if (!combo?.factors?.length || !result.as_of) throw Error('这份历史记录缺少完整参数，不能复制')
    const selected = new Map(combo.factors.map(item => [item.name, item]))
    if (combo.factors.some(item => !toolsDraft?.factors[item.name])) throw Error('历史组合含有已移除的因子，保留原记录')
    if (result.as_of !== toolsCatalog.as_of) {
      const previous = toolsAsOf
      toolsAsOf = result.as_of
      try { await loadTools(true) } catch (error) { toolsAsOf = previous; throw error }
    }
    const factors = {}
    for (const info of toolsCatalog.factors) {
      const item = selected.get(info.name)
      factors[info.name] = { picked: !!item, weight: item?.weight ?? 1, direction: item?.direction || info.default_direction }
    }
    toolsDraft = {
      name: combo.name, mode: combo.mode, base_strategy: combo.base_strategy || '', factors,
      confirm_threshold: combo.confirm_threshold, exit_threshold: combo.exit_threshold, stop_loss: combo.stop_loss,
    }
    toolsComboTab = 'custom'
    toolsResult = null
    toolsChooseStock(result.code, result.name, result.bars)
    select('#toolsComboHost').scrollIntoView({ block: 'start' })
    toast(`已复制 ${result.code} · ${result.as_of} 的参数，运行后另存新记录`)
    return
  }
  if (action === 'tools-latest') {
    toolsAsOf = state.sync.day
    toolsResult = null
    return loadTools(true)
  }
  if (action === 'tools-retry') {
    toolsLoadError = ''
    const root = select('#toolsRoot')
    if (root) root.innerHTML = '<div class="loading"><i></i>正在重新读取因子、组合与股票池…</div>'
    await loadTools(true)
    return
  }
  if (action === 'tools-refresh') {
    await loadTools(true)
    toast('因子、组合与股票池已刷新')
    return
  }
  if (action === 'tools-tab') {
    toolsCaptureDraft()
    toolsComboTab = value === 'custom' ? 'custom' : 'builtin'
    const host = select('#toolsComboHost')
    if (host) host.innerHTML = toolsComboPanel()
    return
  }
  if (action === 'tools-run-combo') {
    if (!toolsSelectedCode) throw Error('请先选择并确认股票')
    const data = await api('tools-run', { code: toolsSelectedCode, combo_id: value, bars: toolsBars, as_of: toolsDay() })
    toolsApplyRunResult(data)
    toast(`组合评估完成，已保存历史 #${data.id}`)
    return
  }
  if (action === 'tools-open-history') {
    const data = await api('tools-history-get', { id: Number(value) })
    toolsApplyHistoryResult(data)
    toast(`已载入历史结果 #${data.id}`)
    return
  }
  if (action === 'tools-history-refresh') {
    await toolsLoadHistory()
    toast('运行历史已刷新')
    return
  }
  if (action === 'tools-history-filter') {
    toolsHistoryOnlyStock = !toolsHistoryOnlyStock
    await toolsLoadHistory()
    return
  }
  throw Error(`未知工具组合操作：${action}`)
}

document.addEventListener('submit', event => {
  const form = event.target
  if (form.id === 'toolsStockForm') {
    event.preventDefault()
    const selectInput = select('#toolsStockSelect')
    const codeInput = select('#toolsCodeInput')
    const barsInput = select('#toolsBarsInput')
    const raw = (codeInput?.value || selectInput?.value || '').trim()
    const bars = Number(barsInput?.value || toolsBars)
    const option = selectInput?.options?.[selectInput.selectedIndex]
    const clean = raw.toUpperCase().replace(/^(SH|SZ|BJ)/, '')
    const name = toolsLookupStockName(clean) || (option?.value === clean ? option.dataset.name || '' : '')
    perform('正在确认股票…', async () => toolsChooseStock(raw, name, bars))
    return
  }
  if (form.id === 'toolsCustomForm') {
    event.preventDefault()
    if (!toolsSelectedCode) {
      toast('请先选择并确认股票', true)
      return
    }
    let combo
    try {
      combo = toolsReadCustomPayload()
    } catch (error) {
      toast(error.message, true)
      return
    }
    perform('正在计算自定义因子组合…', async () => {
      const data = await api('tools-run', { code: toolsSelectedCode, combo, bars: toolsBars, as_of: toolsDay() })
      toolsApplyRunResult(data)
      toast(`自定义组合评估完成，已保存历史 #${data.id}`)
    })
  }
})

document.addEventListener('change', event => {
  const target = event.target
  if (target.closest('#toolsCustomForm')) {
    if (target.classList.contains('tools-factor-pick')) {
      const row = target.closest('.tools-factor-item')
      row?.classList.toggle('picked', target.checked)
      const weight = row?.querySelector('.tools-factor-weight')
      const dir = row?.querySelector('.tools-factor-dir')
      if (weight) weight.disabled = !target.checked
      if (dir) dir.disabled = !target.checked
    }
    if (target.id === 'toolsModeInput' || target.id === 'toolsBaseInput') toolsSyncCustomMode()
    toolsCaptureDraft()
    toolsUpdateCustomSummary()
    return
  }
  if (target.id === 'toolsStockSelect') {
    const code = target.value
    if (!code) return
    const input = select('#toolsCodeInput')
    if (input) input.value = code
    const name = target.options[target.selectedIndex]?.dataset?.name || toolsStockName(code)
    perform('正在切换股票…', async () => toolsChooseStock(code, name, toolsBars))
    return
  }
  if (target.id === 'toolsCodeInput') {
    const raw = target.value.trim()
    const clean = raw.toUpperCase().replace(/^(SH|SZ|BJ)/, '')
    if (/^\d{6}$/.test(clean)) {
      perform('正在确认股票…', async () => toolsChooseStock(clean, toolsStockName(clean), toolsBars))
    }
    return
  }
  if (target.id === 'toolsBarsInput') {
    const bars = Number(target.value)
    if (toolsSelectedCode) {
      perform('正在更新回看窗口…', async () => toolsChooseStock(toolsSelectedCode, toolsSelectedName, bars))
    } else {
      const limits = toolsLimits()
      if (Number.isInteger(bars) && bars >= limits.min && bars <= limits.max) toolsBars = bars
    }
  }
})

document.addEventListener('input', event => {
  if (!event.target.closest('#toolsCustomForm')) return
  toolsCaptureDraft()
})
