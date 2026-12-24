import {api} from '../api.js'
import {esc, toast} from '../ui.js'

function workspace(label) {
  return `<header class="login-bar">
    <button id="abandon">放弃返回</button>
    <div class="session-title"><b>${esc(label)}</b><span id="countdown"></span></div>
    <button id="save-login" class="primary" disabled>完成并保存</button>
    <div id="login-feedback" role="status">
      <span id="login-message">正在连接…</span>
      <div id="choice" hidden>
        <button id="continue">继续登录</button><button id="force">仍然保存</button>
      </div>
    </div></header>
    <div id="viewport"></div>`
}

async function openLogin(account) {
  const host = document.getElementById('workspace')
  const shell = document.getElementById('shell')
  const find = key => host.querySelector('#' + key)
  const {default: RFB} = await import('/novnc/core/rfb.js').catch(() => {
    throw new Error('登录组件暂时不可用。')
  })
  const session = await api.login(account.id)
  const sid = session.id
  host.innerHTML = workspace(account.label + ' · ' + session.site_name)
  shell.hidden = true
  host.hidden = false
  const viewport = find('viewport')
  const choice = find('choice')
  const save = find('save-login')
  const abandon = find('abandon')
  const feedback = find('login-feedback')
  let client
  let alive = false
  let busy = false
  let failed = false
  let closed = false
  let canForce = false
  let armed = false
  let expires = Date.parse(session.expires_at)
  let lastActivity = 0
  let finish
  const complete = new Promise(resolve => { finish = resolve })
  function notice(message) {
    feedback.hidden = !message
    find('login-message').textContent = message
  }
  function update() {
    choice.hidden = !(canForce && alive && !busy && !failed)
    save.disabled = !alive || busy || failed || !choice.hidden
    abandon.disabled = busy
  }
  function fault(message) {
    if (closed || failed) return
    failed = true
    canForce = false
    notice(message)
    update()
  }
  function tick() {
    const seconds = Math.max(0,Math.ceil((expires - Date.now()) / 1000))
    find('countdown').textContent = `剩余 ${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,'0')}`
    if (!seconds) fault('会话已过期，请返回后重新登录。')
  }
  const clock = setInterval(tick,1000)
  tick()
  async function activity() {
    if (!alive || busy || failed || closed || Date.now() - lastActivity < 10000) return
    lastActivity = Date.now()
    try {
      const info = await api.activity(sid)
      if (!closed && info?.expires_at) expires = Date.parse(info.expires_at)
    } catch (err) {
      if (!busy && !closed) fault(err.message)
    }
  }
  function dispose() {
    closed = true
    clearInterval(clock)
    clearTimeout(connectTimeout)
    document.removeEventListener('paste',onPaste,true)
    window.removeEventListener('pagehide',onLeave)
    client?.disconnect()
    host.replaceChildren()
    host.hidden = true
    shell.hidden = false
    finish()
  }
  function onLeave() {
    if (!closed && !busy) api.close(sid,false).catch(() => {})
  }
  async function close(shouldSave, force = false) {
    if (busy || closed || (shouldSave && (!alive || failed || (force && !canForce)))) return
    busy = true
    update()
    notice(shouldSave ? '正在保存…' : '正在释放会话…')
    try {
      const result = await api.close(sid,shouldSave,force)
      if (shouldSave && !result?.saved) throw new Error('保存失败，请返回后重试。')
      if (shouldSave) toast(result.verified ? '登录已验证' : '已保存（待验证）')
      dispose()
    } catch (err) {
      if (!shouldSave) {
        if (!['SESSION_EXPIRED','MISSING'].includes(err.code)) toast('未确认释放，会话将超时关闭。')
        dispose()
      } else if (!failed && err.code === 'UNVERIFIED' && err.status === 409 && alive && !force) {
        canForce = true
        notice('尚未自动识别到登录状态。')
      } else if (failed) notice('无法保存，请返回后重新登录。')
      else fault(err.message)
    } finally {
      busy = false
      if (!closed) update()
    }
  }
  save.onclick = () => close(true)
  abandon.onclick = () => close(false)
  find('force').onclick = () => close(true,true)
  find('continue').onclick = () => {
    canForce = false
    notice('')
    update()
    client.focus()
  }

  let sending = false
  async function transmit(value) {
    if (busy || sending || !alive || failed || closed || !value) return
    if (!armed) return notice('先点击远端输入框，再发送。')
    if (value.length > 4096) return notice('请分段发送，每次最多 4096 个字符。')
    sending = true
    try {
      client.focus()
      client.clipboardPasteFrom(value)
      await new Promise(resolve => setTimeout(resolve,120))
      if (!alive || closed || failed || busy) return
      client.sendKey(0xffe3,'ControlLeft',true)
      client.sendKey(0x0076,'KeyV',true)
      client.sendKey(0x0076,'KeyV',false)
      client.sendKey(0xffe3,'ControlLeft',false)
      activity()
      if (!canForce) notice('已发送，请核对远端输入。')
    } catch {
      fault('粘贴失败，请检查连接。')
    } finally {
      sending = false
    }
  }
  function onPaste(e) {
    if (!viewport.contains(e.target)) return
    e.preventDefault()
    transmit(e.clipboardData?.getData('text/plain'))
  }
  document.addEventListener('paste',onPaste,true)
  window.addEventListener('pagehide',onLeave)
  viewport.addEventListener('pointerdown',() => { armed = true; activity() },true)
  viewport.addEventListener('keydown', e => {
    activity()
    // 让浏览器先发出粘贴事件，避免远端先粘贴上一次的内容。
    if ((e.ctrlKey || e.metaKey) && e.code === 'KeyV') e.stopImmediatePropagation()
  },true)
  const connectTimeout = setTimeout(() => fault('连接超时，请重新打开。'),15000)
  try {
    client = new RFB(viewport,api.socket(sid))
    client.resizeSession = true
    client.addEventListener('connect',() => {
      if (closed || failed) return
      clearTimeout(connectTimeout)
      alive = true
      notice('')
      update()
    })
    client.addEventListener('disconnect',() => {
      alive = false
      fault('连接已断开，请返回后重新登录。')
    })
  } catch {
    fault('无法连接登录窗口，请返回重试。')
  }
  return complete
}
export {openLogin}
