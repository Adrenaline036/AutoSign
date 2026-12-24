"""锁定前端与真实远端画布尺寸对照。"""

import json
from contextlib import contextmanager
from urllib.parse import urlsplit

from docker_harness import command, write
from playwright.sync_api import sync_playwright
from sandbox_acceptance import audit


@contextmanager
def browser(c):
    with sync_playwright() as driver:
        context = driver.chromium.launch_persistent_context(
            c.folder/"profile", channel="chrome", artifacts_dir=c.folder/"artifacts",
            headless=True, chromium_sandbox=True, has_touch=True,
            viewport={"width": 1440, "height": 900}, locale="zh-CN", service_workers="block",
            args=["--disable-gpu-shader-disk-cache", "--disable-background-networking",
                  "--disable-component-update", "--no-first-run", "--incognito",
                  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        errors = []
        try:
            context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(c.origin+"/")
                          else r.abort())
            p = context.pages[0]
            p.on("pageerror", lambda e: errors.append(e.name))
            p.on("response", lambda r: errors.append([r.status, urlsplit(r.url).path])
                 if r.status >= 400 and "/novnc/" in r.url else None)
            p.set_default_timeout(10000)
            p.goto(c.origin, wait_until="networkidle")
            yield p
        finally:
            print("errors", errors[:5])
            write(c.folder, "ui-errors.json", errors)
            context.close()


def add(p, name):
    p.get_by_role("button", name="添加账号", exact=True).click()
    drawer = p.locator("#drawer")
    drawer.get_by_label("账号名称").fill(name)
    drawer.get_by_role("button", name="添加", exact=True).click()
    p.locator(".account").filter(has_text=name).wait_for()


def logs(c):
    return command("logs", c.cid).decode().splitlines()


SOURCE = r"""
import ctypes as t,json,os
from pathlib import Path
profile,=Path('/dev/shm').glob('autosign-*/profile')
auth=profile.parent/'Xauthority'
os.environ['XAUTHORITY']=str(auth)
x=t.CDLL('libX11.so.6')
x.XOpenDisplay.restype=t.c_void_p
display,=Path('/tmp/.X11-unix').glob('X*')
d=t.c_void_p(x.XOpenDisplay((':'+display.name[1:]).encode()))
assert d
w=x.XDefaultRootWindow(d)
x.XGetImage.restype=t.c_void_p
im=t.c_void_p(x.XGetImage(d,w,0,0,WIDTH,HEIGHT,t.c_ulong(-1),2))
assert im
print(json.dumps([x.XGetPixel(im,a,b)&0xffffff for a,b in POINTS]))
"""


def compare(c, p):
    canvas = p.locator("#viewport canvas")
    width, height = canvas.evaluate("el=>[el.width,el.height]")
    points = [(a, b) for a in range(25, width-25, 43) for b in range(25, height-25, 41)]
    source = json.loads(c.execute(f"WIDTH,HEIGHT,POINTS={width},{height},{points}\n"+SOURCE))
    remote = canvas.evaluate("""(el,points)=>points.map(([x,y])=>{
        const [r,g,b]=el.getContext('2d').getImageData(x,y,1,1).data
        return r*65536+g*256+b})""", points)

    def dark(value):
        return max((value >> k) & 255 for k in (0, 8, 16)) < 55
    mismatch = sum(dark(a) != dark(b) for a, b in zip(source, remote, strict=True))
    return [width, height, len(points), sum(map(dark, source)), sum(map(dark, remote)), mismatch]


def measure(c, p):
    p.get_by_role("button", name="去登录").click()
    p.locator("#save-login:enabled").wait_for(timeout=20000)
    rows = []
    for width, height in [(1440, 900), (390, 844), (1024, 768)]:
        p.set_viewport_size(dict(width=width, height=height))
        p.wait_for_timeout(2300)
        data = p.locator("#viewport canvas").evaluate("""el=>{
          const v=document.querySelector('#viewport')
          return [[v.clientWidth,v.clientHeight],[el.width,el.height],
                  [el.clientWidth,el.clientHeight]]
        }""")
        remote = [line for line in logs(c) if line.startswith("viewport ")]
        alignment = compare(c, p)
        write(c.folder, f"render-{width}.json", alignment)
        assert alignment[-1] <= alignment[2] * 0.02
        rows.append([width, data, remote[-1:]])
        print(rows[-1], flush=True)
        p.screenshot(path=c.folder/f"screen-{width}.png")
    write(c.folder, "sizes.json", rows)
    audit(c)
    return rows


def interaction(c, p):
    add(p, "测试账号")
    rows = measure(c, p)
    for _, (bounds, pixels, visible), remote in rows:
        assert pixels == visible and remote == [f"viewport {pixels[0]}x{pixels[1]}"]
        assert all(0 <= a-b <= 1 for a, b in zip(bounds, pixels, strict=True))
    canvas = p.locator("#viewport canvas")
    canvas.click(position={"x": 90, "y": 25})
    p.wait_for_timeout(500)
    assert not p.locator("#paste, #paste-form").count()
    canvas.evaluate("""el => {
      const clip = new DataTransfer()
      clip.setData('text/plain','AutoSign 中文粘贴')
      el.dispatchEvent(new ClipboardEvent('paste',{clipboardData:clip,bubbles:true}))
    }""")
    p.wait_for_timeout(1200)
    assert "Chinese paste confirmed" in logs(c)
    p.screenshot(path=c.folder/"paste.png")
    p.locator("#save-login").click()
    p.locator("#continue").wait_for(timeout=25000)
    p.screenshot(path=c.folder/"unverified.png")
    p.locator("#continue").click()
    canvas.tap(position={"x": 100, "y": 80})
    p.wait_for_timeout(900)
    p.screenshot(path=c.folder/"touch.png")
    p.locator("#save-login").click()
    p.locator(".account").filter(has_text="已验证").wait_for(timeout=25000)
    p.screenshot(path=c.folder/"verified.png")
