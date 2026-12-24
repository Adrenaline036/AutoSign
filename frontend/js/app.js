import {initTheme} from './theme.js'
import {api} from './api.js'
import {esc, toast, leaveEditor} from './ui.js'
import {overview} from './views/overview.js'
import {historyView} from './views/history.js'
import {settingsView} from './views/settings.js'
import {openLogin} from './views/login.js'

initTheme()
const links = [...document.querySelectorAll('nav a')]
const views = {overview: dashboard, history: historyView}

function dashboard(el, state, actions) {
  if (!el.querySelector('#settings')) {
    el.innerHTML = '<div id="accounts"></div><section id="settings" aria-label="消息推送与运行状态"></section>'
  }
  overview(el.querySelector('#accounts'), state, actions)
  const settings = el.querySelector('#settings')
  settingsView(settings, state, actions)
  if (location.hash === '#settings') {
    history.replaceState(null, '', '#overview')
    settings.scrollIntoView()
  }
}
let data
let active
let version = 0
let timer
let loginOpen = false
const page = () => Object.hasOwn(views, location.hash.slice(1)) ? location.hash.slice(1) : 'overview'

async function refresh() {
  const stamp = ++version
  clearTimeout(timer)
  try {
    const state = await api.bootstrap()
    if (stamp !== version || loginOpen) return
    data = state
    views[active.id](active, data, {refresh, login})
  } catch (err) {
    if (stamp !== version) return
    if (!data || !active.childElementCount) {
      active.innerHTML = `<div class="empty"><h2>暂时无法读取数据</h2><p>${esc(err.message)}</p>
        <button class="primary">重新连接</button></div>`
      active.querySelector('button').onclick = refresh
    } else toast(err.message)
  } finally {
    if (stamp === version && !loginOpen && data && active.id === 'overview') {
      const running = data.accounts.some(a => a.runtime_state.run_id)
      timer = setTimeout(refresh, running ? 1400 : 60000 - Date.now() % 60000)
    }
  }
}

async function login(account) {
  if (loginOpen) return
  document.getElementById('toast').hidden = true
  loginOpen = true
  clearTimeout(timer)
  try {
    await openLogin(account)
  } catch (err) {
    toast(err.message)
  } finally {
    loginOpen = false
    activate()
  }
}
function activate() {
  if (loginOpen) return
  const key = page()
  if (document.querySelector('#drawer[open][data-edit]') && active?.id !== key) {
    const target = location.hash
    history.replaceState(null, '', '#' + active.id)
    return leaveEditor(() => { location.hash = target })
  }
  if (location.hash === '#settings' && active?.querySelector('#settings')) {
    history.replaceState(null, '', '#overview')
    active.querySelector('#settings').scrollIntoView()
    return
  }
  links.forEach(a => {
    if (a.hash === '#' + key) {
      a.setAttribute('aria-current', 'page')
      document.title = a.textContent.trim() + ' · AutoSign'
    } else a.removeAttribute('aria-current')
  })
  document.querySelectorAll('#main > section').forEach(el => el.hidden = el.id !== key)
  if (active && active.id !== key) {
    document.getElementById('toast').hidden = true
    document.getElementById('drawer').close()
    active.replaceChildren()
  }
  active = document.getElementById(key)
  window.scrollTo(0,0)
  active.replaceChildren()
  refresh()
}
window.addEventListener('hashchange', activate)
window.addEventListener('online', refresh)
activate()
