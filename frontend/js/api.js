const root = '/api/v1'
const id = encodeURIComponent

async function request(path, method = 'GET', data) {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 30000)
  try {
    const response = await fetch(root + path, {
      method, signal: controller.signal, redirect: 'error', cache: 'no-store',
      headers: data === undefined ? {} : {'Content-Type': 'application/json'},
      body: data === undefined ? undefined : JSON.stringify(data)
    })
    if (response.status === 204) return null
    const payload = await response.json().catch(() => null)
    if (!response.ok || !payload) {
      const messages = {
        LIMIT: '此站点的账号数量已达上限。',
        NAME: '请核对账号名称，不能留空或重名。',
        BUSY: '该账号正在执行任务或已有登录窗口，请稍后重试。',
        LOGIN_INCOMPLETE: '请重新登录，等待跳转到贴吧后再保存。',
        LOGIN_CHECK_FAILED: '暂时无法核对贴吧关注列表，请稍后再试。',
        UNVERIFIED: '尚未自动识别到登录状态。',
        SESSION_EXPIRED: '会话已过期，请重新登录。',
        DISCONNECTED: '连接已断开，请返回后重新登录。',
        SAVE_FAILED: '登录状态写入失败，请返回后重新登录。',
        REQUIRED: '请先填写并保存完整配置。',
        BARK_URL: '请只填允许的 Bark 服务地址，不含设备 Key。官方地址为 https://api.day.app。',
        INVALID: '请检查填写的内容。',
        MISSING: '记录已失效，请刷新后重试。'
      }
      const code = payload?.code
      const message = Object.hasOwn(messages, code) ? messages[code] : '操作未完成，请刷新确认当前状态。'
      throw Object.assign(new Error(message), {code, status: response.status})
    }
    return payload
  } catch (err) {
    if (err.status) throw err
    throw new Error('连接中断，请刷新确认操作结果。')
  } finally {
    clearTimeout(timeout)
  }
}

const post = (path, data = {}) => request(path, 'POST', data)
const put = (path, data) => request(path, 'PUT', data)
const account = key => `/accounts/${id(key)}`
const session = sid => `/login-sessions/${id(sid)}`

export const api = {
  bootstrap: () => request('/bootstrap'),
  add: data => post('/accounts', data),
  change: (key, data) => request(account(key), 'PATCH', data),
  remove: (key, confirm_label) => post(`${account(key)}/delete`, {confirm_label}),
  sign: key => post(`${account(key)}/execute`),
  login: key => post(`${account(key)}/login-session`),
  activity: sid => post(`${session(sid)}/activity`),
  close: (sid, save, force_save = false) => post(`${session(sid)}/close`, {save, force_save}),
  socket(sid) {
    const url = new URL(root + session(sid) + '/vnc', location.origin)
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    return url.href
  },
  history: query => request(`/executions?${new URLSearchParams(query)}`),
  detail: key => request(`/executions/${id(key)}`),
  settings: (name, data) => put(`/settings/${name}`, data),
  test: name => post(`/settings/${name}/test`)
}
