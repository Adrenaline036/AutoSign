import {api} from '../api.js'
import {esc, badge, options, timezone, toggle, panel, toast, leaveEditor} from '../ui.js'

const states = {empty:'未保存', pending:'已保存（待验证）', verified:'已验证', expired:'已失效'}

function banner(accounts) {
  const all = accounts.filter(a => a.enabled)
  const done = all.filter(a => ['success','already_signed'].includes(a.today_status)).length
  const issues = all.filter(a => ['failed','needs_action','uncertain'].includes(a.today_status)).length
  const left = all.length - done - issues
  const date = new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'})
  const percent = all.length ? done / all.length * 100 : 0
  return `<header class="daily box">
    <h1>今日签到 <strong>${done}</strong> / ${all.length}</h1>
    <time>${esc(date)}</time>
    <div class="progress" role="progressbar" aria-label="今日完成率" aria-valuenow="${Math.round(percent)}">
      <span style="width:${percent}%"></span>
    </div>
    <div class="metrics"><span>已完成 <b>${done}</b></span><span>待完成 <b>${left}</b></span>
      <span>需关注 <b>${issues}</b></span></div>
  </header>`
}

function runtime(a) {
  const s = a.runtime_state
  if (s.state === 'retry') return `等待第 ${Number(s.retry)}/${Number(s.max_retries)} 次重试 · 预计 ${localTime(a,s.next_retry_at)}`
  if (s.state === 'running') return '正在执行'
  return ''
}
function localTime(a, at, date = false) {
  const format = {timeZone:a.schedule.timezone, hour:'2-digit', minute:'2-digit', hourCycle:'h23'}
  if (date) Object.assign(format, {month:'long',day:'numeric'})
  return esc(new Date(at).toLocaleString('zh-CN',format))
}
function situation(a) {
  const status = a.today_status
  if (!status) return '<span class="badge quiet">今日未签</span>'
  if (status === 'needs_action') return badge(status)
  const text = ['success','already_signed'].includes(status) ? badge('already_signed') : badge(status)
  return text + (a.last_result ? `<time>${localTime(a,a.last_result.at)}</time>` : '')
}
function card(a, domain) {
  const task = runtime(a)
  const used = !!a.runtime_state.run_id
  const needsLogin = ['empty','expired'].includes(a.login_state)
  const plan = !a.enabled ? '账号已停用' : !a.schedule.enabled ? '未开启定时' : localTime(a,a.schedule.next_run_at,true)
  return `<article class="account box" data-id="${esc(a.id)}">
    <div class="account-head">
      <div class="identity">
        <div><h3>${esc(a.label)}</h3><span class="login-label ${esc(a.login_state)}">${esc(states[a.login_state])}</span></div>
        <small>${esc(domain)}</small>
      </div>
    </div>
    <div class="facts">
      <div><small>签到情况</small><div>${situation(a)}</div></div>
      <div><small>${task ? '当前任务' : '下次签到时间'}</small>
        <div class="${task ? 'working' : 'plan'}">${task || plan}</div></div>
    </div>
    <footer class="account-actions">
      <div class="account-tools">
        ${toggle('启用 '+a.label,a.enabled)}
        <button class="plain" data-act="edit" title="编辑账号" aria-label="编辑账号">编辑</button>
        <button class="plain remove" data-act="remove" title="删除账号" aria-label="删除账号">删除</button>
      </div>
      <button class="${needsLogin ? 'primary' : ''}" data-act="login" ${used ? 'disabled' : ''}>去登录</button>
      <button class="${needsLogin ? '' : 'primary'}" data-act="sign" ${!a.enabled || needsLogin || used ? 'disabled' : ''}>
        立即签到</button>
    </footer></article>`
}

function accountForm(a, data, refresh) {
  const sites = data.plugins.map(site => {
    const full = site.limit && data.accounts.filter(x => x.plugin_id === site.id).length >= site.limit
    return [site.id, site.name + (full ? '（已达账号上限）' : ''), full]
  })
  const content = `${a ? '' : `<label>站点<select name="plugin_id" required>${options(sites, sites.find(x => !x[2])?.[0])}</select></label>`}
    <label>账号名称<input name="label" required maxlength="60" placeholder="为账号起一个易记的名字" value="${esc(a?.label)}"></label>
    <div class="row">启用账号 ${toggle('启用账号',a?.enabled ?? true)}</div>
    ${a ? scheduleFields(a.schedule) : ''}`
  panel(a ? '编辑账号' : '添加账号', content, async values => {
    values.label = values.label.trim()
    if (!values.label) throw new Error('请输入账号名称。')
    if (a) {
      const {label, enabled, scheduled, ...fields} = values
      await api.change(a.id, {label, enabled, schedule: {...fields, enabled:scheduled}})
    } else await api.add(values)
    toast(a ? '账号已更新' : '账号已添加，请点击「去登录」。')
    await refresh()
  }, a ? '保存' : '添加', false, a?.id)
}
function scheduleFields(s) {
  return `<div class="row">启用定时 ${toggle('启用定时',s.enabled,'scheduled')}</div>
    <label>每日签到时间<input name="daily_time" type="time" required value="${esc(s.daily_time)}"></label>
    ${timezone(s.timezone)}
    <label>随机延迟上限（分钟）<input name="jitter_minutes" type="number" min="0" max="180" required value="${s.jitter_minutes}"></label>
    <label>最多重试次数<input name="max_retries" type="number" min="0" max="5" required value="${s.max_retries}"></label>
    <label>重试间隔（分钟）<input name="retry_delay_minutes" type="number" min="1" max="120" required value="${s.retry_delay_minutes}"></label>
    <p class="hint">只有确认签到请求尚未发出时才会自动重试。</p>`
}
function remove(a, refresh) {
  const form = panel('删除账号', `<p>此操作会移除该账号及关联记录。请输入完整名称 <b>${esc(a.label)}</b> 确认删除。</p>
    <label>确认账号名称<input name="confirm_label" required maxlength="60"></label>`,async v => {
    if (v.confirm_label !== a.label) throw new Error('账号名称不匹配。')
    await api.remove(a.id, v.confirm_label)
    toast('账号已删除')
    await refresh()
  },'确认删除',true)
  const ok = form.querySelector('button[type=submit]')
  ok.disabled = true
  form.oninput = () => ok.disabled = form.elements.confirm_label.value !== a.label
}

function overview(el, data, {refresh,login}) {
  const accounts = data.accounts
  const sites = new Map(data.plugins.map(p => [p.id, p.domain]))
  const content = accounts.length ? `<div class="accounts">
    ${accounts.map(a => card(a,sites.get(a.plugin_id))).join('')}</div>` :
    `<div class="empty box"><h2>添加第一个账号</h2>
      <p>选好站点，登录后就可以开始签到。</p>
      <button class="primary" data-act="add">添加账号</button></div>`
  el.innerHTML = `${banner(accounts)}<div class="section-title row"><h2>我的账号 <span>${accounts.length}</span></h2>
    ${accounts.length ? `<button class="primary" data-act="add">添加账号</button>` : ''}</div>${content}`
  el.querySelectorAll('.account').forEach(item => {
    const a = accounts.find(x => x.id === item.dataset.id)
    const input = item.querySelector('input')
    input.disabled = !!a.runtime_state.run_id
    input.onchange = async () => {
      input.disabled = true
      try { await api.change(a.id,{enabled:input.checked}) }
      catch (err) { input.checked = a.enabled; toast(err.message) }
      finally { input.disabled = false; await refresh() }
    }
  })
  el.onclick = async e => {
    const b = e.target.closest('[data-act]')
    const card = e.target.closest('.account')
    const a = accounts.find(x => x.id === card?.dataset.id)
    if (!b && (!a || !card || e.target.closest('input, label, button, a'))) return
    if (b?.disabled) return
    if (!b || b.dataset.act === 'edit') {
      if (document.querySelector('#drawer[open]')?.dataset.edit === String(a.id)) return
      return leaveEditor(() => accountForm(a, data, refresh))
    }
    switch (b.dataset.act) {
      case 'add': return leaveEditor(() => accountForm(null,data,refresh))
      case 'remove': return leaveEditor(() => remove(a,refresh))
      case 'login': return leaveEditor(() => login(a))
      case 'sign':
        b.disabled = true
        try {
          const run = await api.sign(a.id)
          if (!run.run_id) throw new Error('任务未确认，请刷新查看进度。')
          toast('已开始签到')
        } catch (err) { toast(err.message) }
        await refresh()
    }
  }
}
export {overview}
