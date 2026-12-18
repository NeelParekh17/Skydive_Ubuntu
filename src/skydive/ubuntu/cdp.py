"""Optional Chrome/Chromium/Electron CDP bridge (`browser_bridge = true`).

Connects only to an isolated browser instance started by `skydive browser` on 127.0.0.1
(never touches your everyday browser profile). Extracts interactive DOM controls as `#N`
elements and invokes click/type/focus/select directly without hijacking the mouse.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import shutil
import subprocess
import time
from typing import Any

import httpx
from PIL import Image

from ..config import data_dir
from ..types import ElementTable, Frame, UIElement
from .apps import RunningWindow
from .shell import launch_env

DEFAULT_PORT = 9222
_BROWSERS = ("google-chrome", "chromium", "chromium-browser", "brave-browser", "microsoft-edge")

_SNAPSHOT_JS = r"""
(() => {
  const sel = [
    'a[href]', 'button', 'input', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="textbox"]', '[role="searchbox"]',
    '[role="checkbox"]', '[role="radio"]', '[role="tab"]', '[role="menuitem"]',
    '[role="combobox"]', '[role="option"]', '[contenteditable="true"]'
  ].join(',');
  const out = [];
  const seen = new Set();
  // Marks from an earlier look would make two elements share one number
  for (const old of document.querySelectorAll('[data-skydive-ref]')) old.removeAttribute('data-skydive-ref');
  const nodes = document.querySelectorAll(sel);
  let idx = 0;
  for (const el of nodes) {
    if (seen.has(el)) continue;
    seen.add(el);
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) continue;
    if (rect.bottom < 0 || rect.top > window.innerHeight || rect.right < 0 || rect.left > window.innerWidth) continue;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || parseFloat(style.opacity || '1') === 0) continue;
    idx += 1;
    const ref = 'cdp:' + idx;
    el.setAttribute('data-skydive-ref', ref);
    const tag = (el.tagName || '').toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const isPassword = tag === 'input' && type === 'password';
    const role = (el.getAttribute('role') || (
      tag === 'a' ? 'link' :
      tag === 'button' ? 'push-button' :
      tag === 'select' ? 'combo-box' :
      tag === 'textarea' ? 'text' :
      tag === 'input' ? (type === 'checkbox' ? 'check-box' : type === 'radio' ? 'radio-button' : 'entry') :
      'panel'
    ));
    const ticks = tag === 'input' && (type === 'checkbox' || type === 'radio');
    const aria = el.getAttribute('aria-checked');
    const label = el.labels && el.labels.length ? el.labels[0].innerText : '';
    let name = (
      el.getAttribute('aria-label') ||
      (ticks && label) ||
      el.getAttribute('title') ||
      el.getAttribute('placeholder') ||
      (tag !== 'select' && el.innerText) ||
      label ||
      el.getAttribute('name') ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 80);
    if (!name && el.id) {
      const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (lbl) name = (lbl.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    }
    // The value of a box to tick is what it would send, not whether it is ticked
    const val = isPassword || ticks ? '' : (
      (tag === 'input' || tag === 'textarea' || tag === 'select') ? String(el.value || '').slice(0, 60) : ''
    );
    out.push({
      ref,
      role,
      name,
      value: val,
      is_password: isPassword,
      checked: ticks ? el.checked : aria === null ? null : aria === 'true',
      focused: document.activeElement === el,
      enabled: !el.disabled,
      x: Math.round(rect.left),
      y: Math.round(rect.top),
      w: Math.round(rect.width),
      h: Math.round(rect.height),
    });
    if (out.length >= 120) break;
  }
  return {
    title: document.title || '', url: location.href || '', items: out,
    inner_w: window.innerWidth, inner_h: window.innerHeight, dpr: window.devicePixelRatio || 1,
  };
})()
"""


def find_browser() -> str | None:
    for name in _BROWSERS:
        if path := shutil.which(name):
            return path
    return None


def launch_browser(port: int = DEFAULT_PORT, url: str = "") -> tuple[bool, str]:
    """Start an isolated Chromium-family browser with local DevTools enabled for Skydive."""
    binary = find_browser()
    if not binary:
        return False, "no Chromium-based browser found (install google-chrome or chromium)"
    profile = data_dir() / "browser-profile"
    profile.mkdir(parents=True, exist_ok=True)
    argv = [
        binary,
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if url:
        argv.append(url)
    try:
        subprocess.Popen(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=launch_env(),
            start_new_session=True,
        )
    except OSError as exc:
        return False, f"could not launch {binary}: {exc}"
    return True, f"launched {binary} with local CDP on 127.0.0.1:{port} (isolated profile: {profile})"


def viewport_origin(win: RunningWindow, inner_w: float, inner_h: float, zoom: float) -> tuple[float, float] | None:
    """Where the page starts on screen: below the toolbar, and centred between equal side borders.
    None when the numbers do not add up (a side panel or docked developer tools), so nobody clicks a guess."""
    side, top = (win.width - inner_w * zoom) / 2, win.height - inner_h * zoom
    if not (-2 <= side <= 24 and -2 <= top <= 320):
        return None
    return win.x + side, win.y + top - min(side, 8)


class CdpBridge:
    """Thin asyncio client for local Chrome DevTools Protocol over 127.0.0.1."""

    def __init__(self, port: int = DEFAULT_PORT, *, fake: bool = False):
        self.port = port
        self.fake = fake
        self._last_ws_url: str = ""  # the page that the current `#N` belong to
        self._page_area: tuple[float, float, float, float] | None = None  # where `snapshot` placed that page

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _list_targets(self) -> list[dict[str, Any]]:
        if self.fake:
            return []
        try:
            async with httpx.AsyncClient(timeout=0.5) as client:
                r = await client.get(f"{self.base_url}/json/list")
                if r.status_code != 200:
                    return []
                data = r.json()
                return data if isinstance(data, list) else []
        except Exception:
            return []

    async def available(self) -> bool:
        return bool(await self._active_target())

    async def _active_target(self, window: RunningWindow | None = None) -> dict[str, Any] | None:
        """The page to work on: the one shown in `window`, or the most recently used one without a window."""
        targets = await self._list_targets()
        pages = [
            t
            for t in targets
            if t.get("type") == "page"
            and t.get("webSocketDebuggerUrl")
            and not str(t.get("url") or "").startswith("devtools://")
        ]
        if window is not None:
            # Another browser window may be in front, or another tab: the window title names the page it shows
            title = " ".join(window.title.split())
            pages = [t for t in pages if (name := " ".join(str(t.get("title") or "").split())) and title.startswith(name)]
            pages.sort(key=lambda t: -len(str(t.get("title"))))
        return pages[0] if pages else None

    async def _call(self, ws_url: str, method: str, params: dict[str, Any], timeout: float = 3.0) -> dict[str, Any]:
        import websockets

        async with websockets.connect(ws_url, open_timeout=timeout, close_timeout=1.0, max_size=16 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": method, "params": params}))
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                rem = max(0.1, deadline - asyncio.get_running_loop().time())
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise RuntimeError(str(msg["error"]))
                    return dict(msg.get("result") or {})

    async def _eval(self, ws_url: str, expression: str, timeout: float = 3.0) -> Any:
        result = await self._call(
            ws_url, "Runtime.evaluate", {"expression": expression, "returnByValue": True}, timeout
        )
        if "exceptionDetails" in result:
            raise RuntimeError(str(result["exceptionDetails"]))
        return result.get("result", {}).get("value")

    async def eval_js(self, expression: str, *, timeout: float = 3.0) -> Any:
        """Evaluate JavaScript in the active CDP page target and return its JSON value."""
        target = await self._active_target()
        if not target:
            raise RuntimeError("no CDP browser tab connected")
        ws_url = str(target["webSocketDebuggerUrl"])
        self._last_ws_url = ws_url
        return await self._eval(ws_url, expression, timeout=timeout)

    async def navigate(self, url: str, *, timeout: float = 5.0) -> bool:
        """Navigate the active CDP page tab to `url` and wait briefly for document ready."""
        import websockets

        target = await self._active_target()
        if not target:
            return False
        ws_url = str(target["webSocketDebuggerUrl"])
        self._last_ws_url = ws_url
        async with websockets.connect(ws_url, open_timeout=timeout, close_timeout=1.0) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Page.navigate", "params": {"url": url}}))
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                rem = max(0.1, deadline - asyncio.get_running_loop().time())
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                if msg.get("id") == 1:
                    break
        for _ in range(25):
            try:
                state = await self._eval(ws_url, "document.readyState", timeout=1.5)
                if state in ("interactive", "complete"):
                    break
            except Exception:
                pass
            await asyncio.sleep(0.1)
        return True

    async def capture_frame(self, *, max_width: int = 1280, quality: int = 80, timeout: float = 4.0) -> Frame | None:
        """Picture of the page that `snapshot` read last (works even in background), in the same coordinates.
        Without one, of the most recently used page."""
        import websockets

        ws_url = self._last_ws_url
        if not ws_url:
            target = await self._active_target()
            if not target:
                return None
            ws_url = str(target["webSocketDebuggerUrl"])
        try:
            async with websockets.connect(ws_url, open_timeout=timeout, close_timeout=1.0, max_size=16 * 1024 * 1024) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "id": 1,
                            "method": "Page.captureScreenshot",
                            "params": {"format": "jpeg", "quality": max(30, min(95, quality))},
                        }
                    )
                )
                deadline = asyncio.get_running_loop().time() + timeout
                b64_data = ""
                while True:
                    rem = max(0.1, deadline - asyncio.get_running_loop().time())
                    msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                    if msg.get("id") == 1:
                        b64_data = str(msg.get("result", {}).get("data") or "")
                        break
            if not b64_data:
                return None
            raw = base64.b64decode(b64_data)
            im = Image.open(io.BytesIO(raw)).convert("RGB")
            sw, sh = im.size
            if sw > max_width:
                nh = max(1, round(sh * max_width / sw))
                im = im.resize((max_width, nh), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=quality)
                raw = buf.getvalue()
            x, y, w, h = self._page_area or (0, 0, sw, sh)
            return Frame(
                jpeg=raw,
                width=im.width,
                height=im.height,
                screen_x=round(x),
                screen_y=round(y),
                screen_width=round(w),
                screen_height=round(h),
                captured_at=time.time(),
            )
        except Exception:
            return None

    async def snapshot(
        self, *, max_elements: int = 90, window: RunningWindow | None = None, scale: float = 1.0
    ) -> ElementTable:
        """Capture interactive DOM controls as `#N` elements. Positions are on screen when `window` is given
        (`scale` is the display's scale), and inside the page otherwise, where `capture_frame` shows them."""
        self._last_ws_url, self._page_area = "", None
        target = await self._active_target(window)
        if not target:
            return ElementTable()
        ws_url = str(target["webSocketDebuggerUrl"])
        self._last_ws_url = ws_url
        try:
            data = await self._eval(ws_url, _SNAPSHOT_JS)
        except Exception:
            return ElementTable()
        if not isinstance(data, dict):
            return ElementTable()
        items = data.get("items") or []
        zoom, origin = 1.0, (0.0, 0.0)
        if window is not None:
            zoom = float(data.get("dpr") or 1) / (scale or 1.0)
            found = viewport_origin(window, float(data.get("inner_w") or 0), float(data.get("inner_h") or 0), zoom)
            zoom, origin = (zoom, found) if found else (0.0, (0.0, 0.0))  # size 0 means "position unknown"
        inner_w, inner_h = float(data.get("inner_w") or 0), float(data.get("inner_h") or 0)
        if inner_w and inner_h:
            self._page_area = (*origin, inner_w * (zoom or 1.0), inner_h * (zoom or 1.0))
        els: dict[int, UIElement] = {}
        for idx, item in enumerate(items[:max_elements], start=1):
            els[idx] = UIElement(
                id=idx,
                role=str(item.get("role") or "panel"),
                title=str(item.get("name") or ""),
                x=round(origin[0] + (item.get("x") or 0) * zoom),
                y=round(origin[1] + (item.get("y") or 0) * zoom),
                width=round((item.get("w") or 0) * zoom),
                height=round((item.get("h") or 0) * zoom),
                value_preview=str(item.get("value") or ""),
                focused=bool(item.get("focused")),
                enabled=bool(item.get("enabled", True)),
                is_password=bool(item.get("is_password")),
                checked=item.get("checked"),
                app_name=f"Browser ({str(data.get('title') or '')[:32]})",
                ref_id=str(item.get("ref") or f"cdp:{idx}"),
            )
        return ElementTable(
            app_name="Browser",
            pid=window.pid if window else 0,
            window_title=str(data.get("title") or ""),
            elements=els,
            truncated=len(items) > max_elements,
        )

    async def perform(
        self,
        el: UIElement,
        action: str,
        *,
        text: str = "",
        value: str = "",
    ) -> tuple[bool, str, bool]:
        """Execute an action on a CDP element (`press`, `type`, `focus`, `select`, `right_click`)."""
        ws_url = self._last_ws_url
        if not ws_url:
            target = await self._active_target()
            if not target:
                return False, "no CDP browser tab connected", True
            ws_url = str(target["webSocketDebuggerUrl"])
            self._last_ws_url = ws_url
        ref_js = json.dumps(el.ref_id)
        act_js = json.dumps(action)
        txt_js = json.dumps(text)
        val_js = json.dumps(value)
        expr = f"""
(() => {{
  const el = document.querySelector('[data-skydive-ref="' + CSS.escape({ref_js}) + '"]');
  if (!el) return {{ ok: false, stale: true, error: 'element no longer in DOM' }};
  const act = {act_js};
  el.scrollIntoView({{ block: 'nearest', inline: 'nearest', behavior: 'instant' }});
  if (act === 'press' || act === 'right_click') {{
    // A real click at its middle, when nothing covers it there; many pages ignore scripted clicks
    const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    const top = document.elementFromPoint(x, y);
    if (top && (el.contains(top) || top.contains(el)) && el.tagName !== 'SELECT') return {{ ok: true, click: [x, y] }};
  }}
  if (act === 'focus') {{ el.focus(); return {{ ok: true }}; }}
  if (act === 'press') {{ el.focus(); el.click(); return {{ ok: true }}; }}
  if (act === 'right_click') {{
    el.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, button: 2 }}));
    return {{ ok: true }};
  }}
  if (act === 'type') {{
    el.focus();
    if ('value' in el && el.select) el.select();
    else if (el.isContentEditable) {{
      const range = document.createRange(); range.selectNodeContents(el);
      const marked = getSelection(); marked.removeAllRanges(); marked.addRange(range);
    }}
    return {{ ok: true, insert: true }};
  }}
  if (act === 'select') {{
    const want = ({val_js} || {txt_js}).toLowerCase();
    if (el.tagName === 'SELECT') {{
      for (const opt of el.options) {{
        if ((opt.text || '').toLowerCase().includes(want) || (opt.value || '').toLowerCase() === want) {{
          el.value = opt.value;
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
          return {{ ok: true }};
        }}
      }}
      return {{ ok: false, stale: false, error: 'option not found in select' }};
    }}
    el.click();
    return {{ ok: true }};
  }}
  return {{ ok: false, stale: false, error: 'unsupported CDP action ' + act }};
}})()
"""
        try:
            res = await self._eval(ws_url, expr)
        except Exception as exc:
            return False, f"CDP action failed: {exc}", True
        if isinstance(res, dict) and res.get("ok"):
            try:
                if at := res.get("click"):
                    button = "right" if action == "right_click" else "left"
                    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                        await self._call(
                            ws_url,
                            "Input.dispatchMouseEvent",
                            {"type": kind, "x": at[0], "y": at[1], "button": button, "clickCount": 1},
                        )
                elif res.get("insert"):
                    if text:
                        await self._call(ws_url, "Input.insertText", {"text": text})
                    else:
                        await self._eval(ws_url, "document.execCommand('delete')")
            except Exception as exc:
                return False, f"CDP action failed: {exc}", True
            return True, "", False
        if isinstance(res, dict):
            return False, str(res.get("error") or "CDP action failed"), bool(res.get("stale"))
        return False, "unexpected CDP response", False
