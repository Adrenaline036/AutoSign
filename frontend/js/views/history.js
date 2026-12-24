import {api} from '../api.js'
import {badge, esc, options, panel, results, time, toast} from '../ui.js'

document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !document.querySelector('dialog[open]')) {
    document.querySelector('#detail:not([hidden]) .close')?.click()
  }
})

function retention(current, refresh) {
  panel('自动清理设置', `<label>保留天数<input type="number" name="days" min="1" max="3650" required value="${current.days}"></label>
    <label>每个账号最多保留（条）<input type="number" name="limit" min="1" max="10000" required value="${current.limit}"></label>
    <p class="hint">超出任一限制的旧记录将在下次自动清理时移除。</p>`,async v => {
    await api.settings('history-retention',v)
    Object.assign(current, v)
    toast('保留策略已更新')
    await refresh()
  })
}
function detail(run) {
  const attempts = run.attempts.map((step,i) =>
    `<li><strong>第 ${i+1} 次</strong> ${esc(step.summary)}
      <div class="timings">${step.stages.map(s => `<span>${esc(s.name)} · ${Number(s.ms)} 毫秒</span>`).join('')}</div>
    </li>`).join('')
  const forums = run.forums || []
  const success = forums.filter(f => f.result === '成功' || f.result === '已签').length
  const failed = forums.filter(f => f.result === '失败').length
  return `<div><h3>${esc(run.label)}</h3>
    <p class="hint">${esc(run.site)} · ${time(run.at)} · ${esc(run.trigger)}</p></div>
    <div>${badge(run.status,run.at)} ${esc(run.summary)}</div>
    <div><h3>尝试轨迹</h3><ol class="attempts">${attempts}</ol></div>
    ${success + failed ? `<div>成功 ${success} 个，失败 ${failed} 个</div>` : ''}
    <div><h3>推送回执</h3><p>${esc(run.receipt)}</p></div>`
}
function listRow(r) {
  return `<button class="record" data-key="${esc(r.id)}">
    <span class="who"><b>${esc(r.label)}</b><small>${esc(r.site)}</small></span>
    <span>${badge(r.status,r.at)}</span>
    <span class="summary">${esc(r.summary)}</span>
    <span class="duration">共尝试 ${Number(r.count)} 次<small>${(r.ms/1000).toFixed(1)} 秒</small></span>
    <time>${time(r.at)}</time><span class="detail-link">详情</span>
  </button>`
}
function historyView(el,data) {
  if (el.querySelector('#filters')) return
  el.innerHTML = `<div class="row title"><h1>签到记录</h1>
    <button id="retention">自动清理设置</button></div>
    <div class="history-layout"><div class="box journal">
      <form id="filters">
        <label>站点<select name="plugin_id">${options([['','全部站点'],...data.plugins.map(p => [p.id,p.name])],'')}</select></label>
        <label>账号<select name="account_id"></select></label>
        <label>最终状态<select name="status">${options([['','全部状态'],...Object.entries(results).map(([k,v]) => [k,v[0]])],'')}</select></label>
        <button type="button" id="reload">刷新</button>
      </form>
      <div class="list-head"><span>账号 / 站点</span><span>最终结果</span><span>结果摘要</span>
        <span>尝试与耗时</span><span>完成时间</span></div>
      <div id="records"></div><footer class="pager row"></footer>
    </div>
    <aside id="detail" class="box" aria-label="任务详情" hidden>
      <header class="row"><h2>任务详情</h2><button class="close">关闭</button></header>
      <div class="panel-main" aria-live="polite"></div>
    </aside></div>`
  const form = el.querySelector('#filters')
  const records = el.querySelector('#records')
  const pager = el.querySelector('.pager')
  const site = form.elements.plugin_id
  const aside = el.querySelector('#detail')
  const body = aside.querySelector('.panel-main')
  let selected
  let revision = 0
  function close(restore = false) {
    revision++
    aside.hidden = true
    body.replaceChildren()
    selected?.removeAttribute('aria-current')
    if (restore) selected?.focus({preventScroll: true})
    selected = null
  }
  aside.querySelector('button').onclick = () => close(true)
  let page = 1
  let stamp = 0
  function accounts() {
    const rows = data.accounts.filter(a => !site.value || a.plugin_id === site.value)
    form.elements.account_id.innerHTML = options([['','全部账号'],...rows.map(a => [a.id,a.label])],'')
  }
  async function load() {
    close()
    const current = ++stamp
    const query = {...Object.fromEntries(new FormData(form)), page, page_size: 8}
    pager.replaceChildren()
    records.innerHTML = '<p role="status">正在读取记录…</p>'
    try {
      const result = await api.history(query)
      if (current !== stamp) return
      const max = Math.max(1, Math.ceil(result.total/query.page_size))
      if (page > max) { page = max; return load() }
      records.innerHTML = result.items.map(listRow).join('') || '<div class="empty">没有符合条件的签到记录</div>'
      pager.innerHTML = `<span>共 ${result.total} 条</span><div>
        <button data-page="-1" aria-label="上一页" ${page <= 1 ? 'disabled' : ''}>上一页</button>
        <span>第 ${page} / ${max} 页</span>
        <button data-page="1" aria-label="下一页" ${page >= max ? 'disabled' : ''}>下一页</button></div>`
    } catch (err) { if (current === stamp) records.textContent = err.message }
  }
  form.onchange = e => {
    if (e.target === site) accounts()
    page = 1
    load()
  }
  el.querySelector('#retention').onclick = () => retention(data.settings.history,load)
  el.querySelector('#reload').onclick = load
  records.onclick = async e => {
    const button = e.target.closest('button')
    if (!button) return
    const ticket = ++revision
    selected?.removeAttribute('aria-current')
    selected = button
    button.setAttribute('aria-current','true')
    body.textContent = '正在读取详情…'
    aside.hidden = false
    body.scrollTop = 0
    try {
      const run = await api.detail(button.dataset.key)
      if (ticket === revision && button.isConnected) body.innerHTML = detail(run)
    } catch (err) {
      if (ticket === revision && button.isConnected) body.textContent = err.message
    }
  }
  pager.onclick = e => {
    const b = e.target.closest('button')
    if (b && !b.disabled) {page += Number(b.dataset.page); load()}
  }
  accounts()
  load()
}
export {historyView}
