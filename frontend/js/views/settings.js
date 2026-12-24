import {api} from '../api.js'
import {esc, fields, time, timezone, toggle, toast} from '../ui.js'

function confidential(title,name,configured,min = 1) {
  const prompt = configured ? '已配置，留空不变' : '尚未配置'
  return `<label>${title}<input name="${name}" type="password" autocomplete="new-password" spellcheck="false"
    placeholder="${prompt}" minlength="${min}" maxlength="2048" ${configured ? '' : 'required'}></label>`
}
function clock(s,label) {
  return `<div class="pair"><label>${label}<input type="time" name="daily_time" required value="${esc(s.daily_time)}"></label>
    ${timezone(s.timezone)}</div>`
}
function runtime(sys) {
  return `<h2>运行状态</h2><dl class="capacity">
    <div><dt>版本</dt><dd>${esc(sys.version)}</dd></div>
    <div><dt>运行时长</dt><dd>${Math.floor(sys.uptime/3600)} 小时 ${Math.floor(sys.uptime/60)%60} 分</dd></div>
    ${[['自动签到',sys.jobs],['手动登录',sys.logins]].map(([label,pool]) =>
      `<div><dt>${label}并发</dt><dd>${Number(pool.used)} / ${Number(pool.limit)}</dd></div>`).join('')}
    </dl>`
}
function settingsView(el,data,{refresh}) {
  const {bark} = data.settings
  if (!el.querySelector('form')) {
    el.innerHTML = `<div class="settings-grid">
      <form class="box setting" data-setting="bark" autocomplete="off">
        <div class="row"><h2>Bark 通知</h2>${toggle('启用Bark 通知',bark.enabled)}</div>
        <p class="hint">每天到点发送一次简报。如有任务正在执行或等待重试，结束后再发。异常时立即单独提醒。</p>
        <p class="hint">官方服务地址只填 https://api.day.app，设备 Key 单独填写。</p>
        ${confidential('服务地址','url',bark.configured)}
        ${confidential('设备 Key','key',bark.configured)}
        ${clock(bark,'简报时间')}
        <div class="problem" role="alert"></div>
        <footer><button type="button" data-action="test">发送测试</button>
          <button class="primary">保存</button></footer>
      </form>
      <section id="capacity" class="box setting"></section>
    </div>`
    const form = el.querySelector('form')
    const name = form.dataset.setting
    const problem = form.querySelector('.problem')
    const buttons = form.querySelectorAll('button')
    form.addEventListener('invalid', () => {
      problem.textContent = '请检查必填内容与长度。'
    }, true)
    form.oninput = () => {
      form.dataset.dirty = 'true'
      problem.textContent = ''
    }
    async function act(action) {
      if (form.ariaBusy === 'true') return
      if (action && form.dataset.dirty) {
        problem.textContent = '请先保存修改，再执行操作。'
        return
      }
      form.ariaBusy = 'true'
      problem.textContent = ''
      const values = fields(form)
      buttons.forEach(b => b.disabled = true)
      form.querySelectorAll('input,select').forEach(i => i.disabled = true)
      try {
        if (!action) {
          await api.settings(name,values)
          form.querySelectorAll('input[type=password]').forEach(input => {
            input.placeholder = '已配置，留空不变'
            input.required = false
          })
          delete form.dataset.dirty
          toast('配置已保存')
        } else if (action === 'test') {
          const result = await api.test(name)
          toast(result.ok ? '测试成功' : '测试失败，请检查配置。')
        }
        await refresh()
      } catch (err) {
        problem.textContent = err.message + (action ? '' : ' 如需更换凭据，请重新输入。')
      } finally {
        form.querySelectorAll('input[type=password]').forEach(i => i.value = '')
        form.querySelectorAll('input,select,button').forEach(i => i.disabled = false)
        form.ariaBusy = 'false'
      }
    }
    form.onsubmit = e => {e.preventDefault(); act()}
    form.querySelectorAll('[data-action]').forEach(b => b.onclick = () => act(b.dataset.action))
  }
  el.querySelector('#capacity').innerHTML = runtime(data.system)
}
export {settingsView}
