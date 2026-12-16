"""Trusted rendering of static SVG and reproducible browser element captures."""
from __future__ import annotations

import base64
import io
import math
import re
from xml.etree import ElementTree as ET

from PIL import Image, ImageStat


def svg_size(blob: bytes, long_edge=2048, short_edge=0):
    if len(blob) > 4 * 1024 * 1024 or b'\x00' in blob or re.search(
        rb'<!DOCTYPE|<!ENTITY|<\?xml-stylesheet', blob, re.I
    ):
        raise ValueError("SVG 超出限制或包含外部声明")
    root = ET.fromstring(blob)
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError("无效的 SVG 原件")
    for n, node in enumerate(root.iter()):
        tag = node.tag.split("}")[-1].lower()
        if n > 50000 or tag in {"script", "foreignobject", "set", "image", "feimage", "iframe", "audio", "video"} or tag.startswith("animate"):
            raise ValueError("SVG 包含动态内容或嵌入资源")
        for key, value in node.attrib.items():
            name = key.split("}")[-1].lower()
            if name.startswith("on") or (name in {"href", "src", "base"} and not value.startswith("#")):
                raise ValueError("SVG 包含事件或外部引用")
        css = " ".join(node.attrib.values()) + (node.text or "")
        if re.search(r"""@import|@keyframes|animation\s*:|url\(\s*(?!['"]?#)|\\|/\*""", css, re.I):
            raise ValueError("SVG 样式包含动画或外部引用")
    view = re.split(r"[ ,\s]+", root.get("viewBox", "").strip())
    try:
        w, h = (float(root.get(k, "").removesuffix("px")) for k in ("width", "height"))
    except ValueError:
        w, h = map(float, view[2:4])
    if not (0 < w <= 1e6 and 0 < h <= 1e6):
        raise ValueError("无效的 SVG 尺寸")
    scale = max(max(2048, long_edge) / max(w, h), short_edge / min(w, h))
    size = (math.ceil(w * scale), math.ceil(h * scale))
    if max(size) > 4096 or min(size) < 1:
        raise ValueError("SVG 渲染尺寸超限")
    return size


def validate_pixels(blob, limit):
    if len(blob) > limit:
        raise ValueError("派生图片超过大小上限")
    with Image.open(io.BytesIO(blob)) as im:
        if im.width * im.height > 16777216 or max(im.size) > 8192:
            raise ValueError("派生图片像素超限")
        if max(ImageStat.Stat(im.convert("RGB")).stddev) < 1:
            raise ValueError("空白图片")
        return im.size


def render(*, svg=None, target=None, proxy_url=None, headers=None, cookies="", limit=20971520,
           long_edge=2048, short_edge=0):
    from playwright.sync_api import sync_playwright
    from .probes import _client_headers

    if svg is not None:
        size = svg_size(svg, long_edge, short_edge)
    opts = {"proxy": {"server": proxy_url}} if proxy_url and target else {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(chromium_sandbox=True, timeout=10000, **opts)
        try:
            if svg is not None:
                page = browser.new_page(service_workers="block")
                page.route("**/*", lambda route: route.abort())
                page.set_content("""<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:"><img>""")
                page.locator("img").evaluate("(img,url) => {img.src=url}", "data:image/svg+xml;base64," + base64.b64encode(svg).decode())
                page.wait_for_function("document.images[0].complete", timeout=5000)
                encoded = page.evaluate("""([w,h]) => {
                    let c=document.createElement('canvas'); c.width=w; c.height=h;
                    let ctx=c.getContext('2d'); ctx.fillStyle='white'; ctx.fillRect(0,0,w,h);
                    ctx.drawImage(document.images[0],0,0,w,h);return c.toDataURL().split(',')[1]
                }""", list(size))
                blob = base64.b64decode(encoded)
                meta = {"capture_method": "svg", "background": "white"}
            else:
                selector = str(target["selector"])
                index = int(target.get("index", 0))
                if len(selector) > 500 or not 0 <= index < 1000:
                    raise ValueError("无效的元素定位")
                page = browser.new_page(device_scale_factor=2, extra_http_headers=_client_headers(headers, cookies))
                page.set_default_timeout(8000)
                page.goto(target["page_url"], wait_until="domcontentloaded", timeout=20000)
                node = page.locator("css=" + selector).nth(index)
                node.wait_for(state="visible")
                node.scroll_into_view_if_needed()
                page.wait_for_function("document.fonts.status === 'loaded'")
                page.wait_for_timeout(750)
                if not node.evaluate("""el => {
                    const r=el.getBoundingClientRect();
                    const visual='img,canvas,svg,[role=img]';
                    const clutter='nav,header,footer,button,input,iframe,[role=dialog],[aria-busy=true],.loading,.spinner,.advertisement';
                    const images=el.matches("img")?[el]:[...el.querySelectorAll("img")];
                    return !el.matches("body,html,main,"+clutter) && !el.querySelector(clutter)
                      && (el.matches(visual)||el.querySelector(visual))
                      && images.every(i=>i.complete&&i.naturalWidth>0)
                      && el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))
                      && r.width*r.height<=4194304 && Math.max(r.width,r.height)<=4096;
                }"""):
                    raise ValueError("目标元素非独立图表、仍在加载、被遮挡或包含无关控件")
                if target.get("capture_method") == "inline_svg":
                    svg = node.evaluate("e=>new XMLSerializer().serializeToString(e)").encode()
                    # Render offline after closing the page context.
                    svg_size(svg, long_edge, short_edge)
                elif target.get("capture_method") == "browser_download":
                    blob = base64.b64decode(node.evaluate("""async e=>{
                        if(e.tagName!=='IMG') throw Error('需要图片元素');
                        const b=await (await fetch(e.currentSrc)).blob();
                        return new Promise((ok,fail)=>{const r=new FileReader();r.onerror=fail;
                          r.onload=()=>ok(r.result.split(',')[1]);r.readAsDataURL(b)})
                    }"""))
                else:
                    blob = node.screenshot(type="png", animations="disabled", scale="device")
                meta = {"capture_method": target["capture_method"], "selector": selector, "index": index}
                if meta["capture_method"] == "element_screenshot":
                    meta["device_scale_factor"] = 2
            meta["renderer"] = "Chromium " + browser.version
        finally:
            browser.close()
    if target and svg is not None:
        blob, _, _ = render(svg=svg, limit=limit, long_edge=long_edge, short_edge=short_edge)
        meta["background"] = "white"
    meta["width"], meta["height"] = validate_pixels(blob, limit)
    return blob, meta, svg
