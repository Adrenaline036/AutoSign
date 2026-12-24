class Screen extends EventTarget {
  constructor(target, url) {
    super()
    const sid = new URL(url).pathname.split('/').at(-2)
    this.root = document.createElement('div')
    this.root.id = 'practice'
    target.append(this.root)
    this.root.innerHTML = `<style>
      #practice{display:grid;justify-items:center;align-content:safe center;gap:16px;
        min-height:100%;padding:24px 12px;text-align:center}
      #practice .demo-box{padding:26px;display:grid;gap:14px;width:min(100%,390px)}
      #practice .fake-field{display:flex;align-items:center;justify-content:space-between;
        padding:12px;background:var(--quiet);border-radius:8px;color:var(--secondary)}
      #practice .scenario{display:flex;gap:7px;flex-wrap:wrap;justify-content:center}
      #practice .scenario button{font-size:13px;padding-inline:10px}
      #practice output{color:var(--accent);font-size:13px}
      #practice .warning{font-weight:600;color:var(--orange)}
    </style>
      <span class="warning">本地模拟登录预览 · 仅使用假数据</span>
      <div class="box demo-box">
        <h2>体验站点登录</h2>
        <div class="fake-field">虚拟账号 <b>晨光</b></div>
        <div class="fake-field" tabindex="0">模拟输入框 <b>点击后可试直通输入</b></div>
        <button class="primary" data-mode="verified">模拟登录成功</button>
        <output aria-live="polite">尚未登录，可以直接尝试保存</output>
      </div>
      <div class="scenario">
        <button data-mode="unknown">未识别</button>
        <button data-mode="failure">模拟写入失败</button>
        <button data-mode="expired">模拟过期</button>
        <button data-mode="disconnect">模拟断线</button>
      </div>`
    this.note = this.root.querySelector('output')
    this.root.onclick = async e => {
      const mode = e.target.dataset.mode
      if (!mode) return
      const title = {verified:'已模拟登录，点击顶部完成并保存', failure:'保存时将模拟写入失败',
        unknown:'尚未识别登录状态', expired:'已模拟过期，请尝试保存', disconnect:'连接已断开'}
      try {
        const response = await fetch('/_screen/' + sid, {
          method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mode})
        })
        this.note.textContent = response.ok ? title[mode] : '会话已失效'
        if (mode === 'disconnect') this.disconnect()
      } catch {
        this.disconnect()
      }
    }
    setTimeout(() => this.dispatchEvent(new Event('connect')),80)
  }

  focus() {
    this.root.querySelector('[tabindex]').focus()
  }
  clipboardPasteFrom() {
    this.note.textContent = '已模拟粘贴，内容未保存'
  }
  sendKey() {}
  disconnect() {
    this.dispatchEvent(new Event('disconnect'))
    this.root.querySelectorAll('button').forEach(el => el.disabled = true)
  }
}
export default Screen
