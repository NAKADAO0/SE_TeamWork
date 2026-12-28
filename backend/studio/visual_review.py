"""Independent visual probes on an ephemeral app and isolated browser context."""
import base64
import hashlib
import tempfile
from pathlib import Path

from .sandbox import clean_env
from .runners import browser

# Observe actual draw submissions, including scenes that only render on interaction.
DRAW_MONITOR = """(() => {
 const counts = new WeakMap();
 if (!window.WebGL2RenderingContext) return;
 const proto = WebGL2RenderingContext.prototype;
 for (const name of ['drawArrays','drawElements','drawArraysInstanced','drawElementsInstanced']) {
   const original = proto[name];
   proto[name] = function(...args) {
     const result = original.apply(this,args);
     if (args[name.includes("Arrays") ? 2 : 1]>0)
       counts.set(this.canvas, (counts.get(this.canvas)||0)+1);
     return result;
   };
 }
 Object.defineProperty(window,'__studioDrawCount',{value:canvas=>counts.get(canvas)||0});
})();"""

LAYOUT = """() => {
 const visible = e => e.getClientRects().length && getComputedStyle(e).visibility==='visible';
 const controls = [...document.querySelectorAll('button,input,select,textarea,a[href]')].filter(visible);
 const tiny = controls.filter(e=>e.offsetWidth<24 || e.offsetHeight<24).length;
 const unlabeled = controls.filter(e=>!(e.innerText?.trim() || e.labels?.length ||
    e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || e.title || e.value)).length;
 const c = document.querySelector('canvas');
 return {overflow: Math.max(0,document.documentElement.scrollWidth-innerWidth),
   text: document.body.innerText.trim().length, controls:controls.length, tiny, unlabeled,
   imagesBroken:[...document.images].filter(i=>visible(i)&&i.complete&&!i.naturalWidth).length,
   canvas: c ? [c.clientWidth,c.clientHeight] : null,
   draws:window.__studioDrawCount?.(c) || 0,
   webgl:!!c && !!window.__studioDrawCount?.(c) && !!c.getContext('webgl2') && !c.getContext('webgl2').isContextLost()};
}"""

SAMPLES = """async url => {
 const img = new Image(); img.src=url; await img.decode();
 const c=document.createElement('canvas'); c.width=64; c.height=48;
 const ctx=c.getContext('2d'); ctx.drawImage(img,0,0,64,48);
 const d=ctx.getImageData(0,0,64,48).data, result=[];
 for(let i=0;i<d.length;i+=4) result.push((d[i]>>4)*256+(d[i+1]>>4)*16+(d[i+2]>>4));
 return result;
}"""


def inspect_page(browser_instance, url, width, height, three, save):
    ctx = browser_instance.new_context(viewport=dict(width=width,height=height),
                                       service_workers="block", accept_downloads=False)
    errors = []
    try:
        ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url+"/")
                  else route.abort())
        if hasattr(ctx, "route_web_socket"):
            ctx.route_web_socket("**/*", lambda ws: ws.close())
        page = ctx.new_page()
        if three:
            page.add_init_script(DRAW_MONITOR)
        page.set_default_timeout(8000)
        page.on("pageerror", lambda exc: errors.append(str(exc)[:180]))
        loaded = set()
        page.on("response", lambda resp: loaded.add(resp.url) if resp.ok else None)
        response = page.goto(url+"/", wait_until="load", timeout=12000)
        if not response or not response.ok:
            raise ValueError("首页 HTTP 请求失败")
        canvas = page.locator("canvas").first
        if three:
            canvas.wait_for(state="visible")
            page.wait_for_function("() => window.__studioDrawCount?.(document.querySelector('canvas'))>0",timeout=6500)
        page.wait_for_timeout(500)
        metrics = page.evaluate(LAYOUT)
        image = page.screenshot(timeout=8000)
        artifact = save(image)
        decoder = ctx.new_page()

        def sample(data):
            return decoder.evaluate(SAMPLES, "data:image/png;base64,"+base64.b64encode(data).decode())

        metrics["colors"] = len(set(sample(image)))
        if metrics["colors"]<2:
            errors.append("首屏为空白或纯色")
        if metrics["overflow"]>2:
            errors.append("存在横向溢出")
        if metrics["imagesBroken"]:
            errors.append("可见图片加载失败")
        if three:
            if url+"/static/vendor/three/three.module.min.js" not in loaded:
                errors.append("缺少已锁定的 Three.js 模块")
            if not metrics["webgl"] or min(metrics["canvas"] or [0]) < 120:
                errors.append("缺少可见的 WebGL2 视口")
            else:
                bounds = canvas.bounding_box()
                before = sample(canvas.screenshot())
                metrics["canvasColors"] = len(set(before))
                if metrics["canvasColors"]<3:
                    errors.append("三维视口没有足够的可见内容")
                x = bounds["x"]+bounds["width"]*.5
                y = bounds["y"]+bounds["height"]*.5
                page.mouse.move(x,y)
                page.mouse.down()
                page.mouse.move(x+bounds["width"]*.2,y+25,steps=8)
                page.mouse.up()
                page.wait_for_timeout(250)
                after = sample(canvas.screenshot())
                metrics["changedPixels"] = sum(a!=b for a,b in zip(before,after))
                if metrics["changedPixels"]<8:
                    errors.append("拖动视图后未检测到明显画面变化")
        return dict(size=[width,height], metrics=metrics, screenshot=artifact, issues=errors[:6])
    finally:
        ctx.close()


def review(box, three, timeout, save):
    from playwright.sync_api import sync_playwright
    views = []
    with tempfile.TemporaryDirectory(prefix="studio-visual-") as tmp:
        env = dict(clean_env(),DATABASE_PATH=str(Path(tmp)/"visual.db"))
        proc = box._live_http(env,timeout)
        try:
            with sync_playwright() as pw:
                instance = pw.chromium.launch(headless=True, executable_path=browser())
                try:
                    for width,height in [(1366,850),(390,844)]:
                        try:
                            views.append(inspect_page(instance,env["LIVE_HTTP_BASE_URL"],width,height,three,save))
                        except Exception as exc:
                            views.append(dict(size=[width,height],issues=[str(exc)[:260]]))
                finally:
                    instance.close()
        finally:
            box._close_live_http(proc)
    return dict(name="visual",passed=all(not v["issues"] for v in views),views=views)


def run(engine, state, box):
    rid = state["run_id"]

    def save(data):
        key = hashlib.sha256(data).hexdigest()
        with engine.db() as db:
            db.execute("INSERT OR REPLACE INTO execution_outputs(run_id,key,output) VALUES(?,?,?)",
                       (rid,"visual:"+key,base64.b64encode(data).decode()))
        return key

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(review,box,bool(state["options"].get("browser_package")),
                                 state["options"]["timeout"],save).result()
    except Exception as exc:
        result = dict(name="visual",passed=False,issues=[str(exc)[:300]])
    problems = list(result.get("issues", []))
    for view in result.get("views", []):
        problems.extend(f"{view['size'][0]}px {issue}" for issue in view["issues"])
    result["source"] = "browser"
    result["evidence"] = "；".join(problems)[:1800] or "桌面和移动视口实测通过，见 visual_review.views"
    engine.emit(rid,"visual.reviewed",result)
    return result
