function esc(text) {
  return String(text ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`)
}
const results = {
  success: ['签到成功','good'], already_signed: ['今日已签','good'],
  failed: ['签到失败','bad'], needs_action: ['需人工处理','attention'], uncertain: ['结果不确定','attention']
}
function badge(status, at) {
  const [title, tone] = results[status] ?? ['暂无结果', 'quiet']
  const older = at && new Date(at).toDateString() !== new Date().toDateString()
  const label = older && status === 'already_signed' ? '当日已签' : title
  return `<span class="badge ${tone}">${label}</span>`
}
function time(iso, date = true) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (isNaN(d)) return '—'
  const pad = n => String(n).padStart(2,'0')
  return (date ? `${pad(d.getMonth()+1)}月${pad(d.getDate())}日 ` : '') +
    `${pad(d.getHours())}:${pad(d.getMinutes())}`
}
function options(entries, selected) {
  return entries.map(([value, name, disabled]) =>
    `<option value="${esc(value)}" ${String(value) === String(selected) ? 'selected' : ''} ${disabled ? 'disabled' : ''}>${esc(name)}</option>`).join('')
}
function timezone(current) {
  const zones = [...new Set([current,'Asia/Shanghai','Asia/Hong_Kong','Asia/Tokyo','Asia/Singapore',
    'UTC','Europe/London','America/Los_Angeles','America/New_York'].filter(Boolean))]
  return `<label>时区<select name="timezone">${options(zones.map(t => [t,t]),current)}</select></label>`
}
function toggle(label, enabled, name='enabled') {
  return `<label class="toggle"><input type="checkbox" role="switch" aria-label="${esc(label)}" name="${name}"
    ${enabled ? 'checked' : ''}><span></span></label>`
}
function fields(form) {
  const values = Object.fromEntries(new FormData(form))
  for (const input of form.querySelectorAll('input')) {
    if (input.type === 'checkbox') values[input.name] = input.checked
    if (input.type === 'number') values[input.name] = input.valueAsNumber
    if (input.type === 'password' && !input.value) delete values[input.name]
  }
  return values
}
let timeout
function toast(message) {
  const box = document.querySelector('#toast')
  box.textContent = message
  box.hidden = false
  clearTimeout(timeout)
  timeout = setTimeout(() => {box.hidden = true}, 3200)
}

const drawer = document.querySelector('#drawer')
function leaveEditor(next) {
  if (!drawer.open || drawer.dataset.edit === undefined) return next()
  const form = drawer.querySelector('form')
  if (form.ariaBusy === 'true') return toast('正在保存，请稍候。')
  const leave = () => { drawer.close(); next() }
  if (!form.dataset.dirty) return leave()
  const question = form.querySelector('.discard')
  question.hidden = false
  question.querySelector('.stay').onclick = () => { question.hidden = true }
  question.querySelector('.drop').onclick = leave
  question.querySelector('.stay').focus()
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && drawer.open && drawer.dataset.edit !== undefined) {
    e.preventDefault()
    leaveEditor(() => {})
  }
})

function panel(title, content, submit, action = '保存', danger = false, editId = null) {
  delete drawer.dataset.edit
  drawer.innerHTML = `<form autocomplete="off">
    <header class="row"><h2 id="drawer-title">${esc(title)}</h2>
    <button type="button" class="plain close" aria-label="关闭">关闭</button></header>
    <div class="panel-main">${content}<p role="alert" class="problem"></p></div>
    <footer>${editId !== null ? `<div hidden class="discard" role="alert">有修改尚未保存
      <button type="button" class="stay">继续编辑</button>
      <button type="button" class="drop">放弃修改</button></div>` : ''}${submit ? `<button type="button" class="close">取消</button>
      <button class="${danger ? 'danger' : 'primary'}" type="submit">${esc(action)}</button>` :
      '<button class="close" type="button">关闭</button>'}</footer></form>`
  const form = drawer.querySelector('form')
  drawer.querySelectorAll('.close').forEach(b => b.onclick = () => drawer.close())
  drawer.oncancel = e => { if (form.ariaBusy === 'true') e.preventDefault() }
  form.onsubmit = async e => {
    e.preventDefault()
    if (!submit || form.ariaBusy === 'true') return
    form.ariaBusy = 'true'
    const buttons = form.querySelectorAll('button')
    buttons.forEach(b => b.disabled = true)
    try {
      await submit(fields(form))
      drawer.close()
    } catch (err) {
      form.querySelector('.problem').textContent = err.message
    } finally {
      buttons.forEach(b => b.disabled = false)
      form.ariaBusy = 'false'
    }
  }
  if (editId !== null) {
    drawer.dataset.edit = String(editId)
    form.oninput = () => { form.dataset.dirty = '1' }
    drawer.querySelectorAll('.close').forEach(b => b.onclick = () => leaveEditor(() => {}))
    drawer.show()
    drawer.scrollTop = 0
  } else drawer.showModal()
  return form
}
export { esc, results, badge, time, options, timezone, toggle, fields, toast, panel, leaveEditor}
