export function initTheme() {
  const choices = document.querySelectorAll('.themes button')
  const media = matchMedia('(prefers-color-scheme: dark)')
  const key = 'autosign.theme'
  let preference = 'system'
  try {
    const stored = localStorage.getItem(key)
    if (['light', 'dark', 'system'].includes(stored)) preference = stored
  } catch { /* 禁用本地存储时，保留本页的选择。 */ }

  function apply() {
    document.documentElement.dataset.mode = preference === 'system'
      ? (media.matches ? 'dark' : 'light') : preference
    choices.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.theme === preference)))
  }

  choices.forEach(b => b.addEventListener('click', () => {
    preference = b.dataset.theme
    try { localStorage.setItem(key, preference) } catch { /* 仍可切换本页主题。 */ }
    apply()
  }))
  media.addEventListener('change', () => {
    if (preference === 'system') apply()
  })
  apply()
}
