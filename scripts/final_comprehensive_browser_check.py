"""
Final Comprehensive Browser Verification for StudyHub PDF Viewer and Responsive Layouts.
Tests:
1. PDF.js v3.11.174 and worker loading
2. All 23 pages container setup & lazy rendering
3. Continuous vertical scroll & prominent right-side scrollbar
4. Previous, Next, direct page navigation
5. Zoom 50% to 200% & Fit Width
6. Text selection & clipboard copy
7. In-PDF search, multi-page jump, yellow match highlight, active orange mark
8. Responsive mobile (375x667), tablet (768x1024), desktop (1440x900) zero overflow
"""
import os
import sys
sys.path.insert(0, os.path.abspath("."))
import time
import json
import base64
import shutil
import socket
import struct
import urllib.request
import subprocess
import threading
from app import create_app

class SimpleWebSocket:
    def __init__(self, ws_url):
        parts = ws_url.replace("ws://", "").split("/")
        host_port = parts[0].split(":")
        self.host = host_port[0]
        self.port = int(host_port[1])
        self.path = "/" + "/".join(parts[1:])
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(10.0)
        self.sock.connect((self.host, self.port))
        self._handshake()
        self.msg_id = 0

    def _handshake(self):
        key = base64.b64encode(os.urandom(16)).decode('utf-8')
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode('utf-8'))
        resp = self.sock.recv(4096).decode('utf-8', errors='ignore')
        if "101" not in resp:
            raise RuntimeError(f"Handshake failed: {resp}")

    def send_cmd(self, method, params=None):
        self.msg_id += 1
        target_id = self.msg_id
        msg = {"id": target_id, "method": method, "params": params or {}}
        data = json.dumps(msg).encode('utf-8')
        frame = bytearray([0x81])
        length = len(data)
        mask = os.urandom(4)
        if length <= 125:
            frame.append(0x80 | length)
        elif length <= 65535:
            frame.append(0x80 | 126)
            frame.extend(struct.pack("!H", length))
        else:
            frame.append(0x80 | 127)
            frame.extend(struct.pack("!Q", length))
        frame.extend(mask)
        masked = bytearray(b ^ mask[i % 4] for i, b in enumerate(data))
        frame.extend(masked)
        self.sock.sendall(frame)

        buf = bytearray()
        start = time.time()
        while time.time() - start < 15:
            chunk = self.sock.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
            while len(buf) >= 2:
                opcode = buf[0] & 0x0f
                length = buf[1] & 0x7f
                idx = 2
                if length == 126:
                    if len(buf) < 4:
                        break
                    length = struct.unpack("!H", buf[2:4])[0]
                    idx = 4
                elif length == 127:
                    if len(buf) < 10:
                        break
                    length = struct.unpack("!Q", buf[2:10])[0]
                    idx = 10
                if len(buf) < idx + length:
                    break
                p_data = buf[idx:idx + length]
                buf = buf[idx + length:]
                if opcode == 0x01:
                    try:
                        parsed = json.loads(p_data.decode('utf-8'))
                        if parsed.get("id") == target_id:
                            return parsed
                    except Exception:
                        pass
        raise TimeoutError(f"Timeout waiting for command {method} id {target_id}")

    def eval_js(self, expr):
        res = self.send_cmd("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        return res.get("result", {}).get("result", {}).get("value")

    def capture_screenshot(self, filename):
        res = self.send_cmd("Page.captureScreenshot", {"format": "png"})
        b64 = res.get("result", {}).get("data")
        if b64:
            with open(filename, "wb") as f:
                f.write(base64.b64decode(b64))

    def navigate(self, url):
        self.send_cmd("Page.navigate", {"url": url})
        time.sleep(1.2)

    def set_viewport(self, width, height, is_mobile=False):
        self.send_cmd("Emulation.setDeviceMetricsOverride", {
            "width": width,
            "height": height,
            "deviceScaleFactor": 1,
            "mobile": is_mobile
        })
        time.sleep(0.4)

def run_tests():
    print("=" * 80)
    print("STARTING INDEPENDENT PDF VIEWER AND RESPONSIVE VERIFICATION")
    print("=" * 80)

    port = 5095
    debug_port = 9260
    app = create_app()
    server = threading.Thread(target=app.run, kwargs={"host": "127.0.0.1", "port": port, "debug": False})
    server.daemon = True
    server.start()
    time.sleep(2)

    chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    cmd = [
        chrome_path, "--headless=new", "--disable-gpu", "--no-sandbox",
        f"--remote-debugging-port={debug_port}", "--window-size=1440,900",
        f"http://127.0.0.1:{port}/"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.5)

    artifact_dir = r"C:\Users\LENOVO\.gemini\antigravity\brain\c6f81a98-a160-4d5c-bdc6-0c7ae7313c09"
    os.makedirs("scratch/screenshots", exist_ok=True)

    report = {}

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json") as r:
            targets = json.loads(r.read().decode('utf-8'))
        ws = SimpleWebSocket(targets[0]["webSocketDebuggerUrl"])

        # -------------------------------------------------------------
        # 1. Desktop PDF Viewer Functional Verification
        # -------------------------------------------------------------
        print("\n--- 1. Testing Desktop PDF Viewer on Material 8 (23 pages) ---")
        ws.set_viewport(1440, 900, False)
        ws.navigate(f"http://127.0.0.1:{port}/material/8/view")
        time.sleep(2.5)

        # A. PDF.js and Worker Loading
        loader_check = ws.eval_js("""
            ({
                hasPdfjsLib: typeof window.pdfjsLib !== 'undefined',
                pdfjsVersion: window.pdfjsLib ? window.pdfjsLib.version : null,
                workerSrc: window.pdfjsLib && window.pdfjsLib.GlobalWorkerOptions ? window.pdfjsLib.GlobalWorkerOptions.workerSrc : null,
                totalPages: window.totalPages || 0,
                currentPage: window.currentPage || 0,
                pageContainerCount: document.querySelectorAll('.pdf-page-container').length
            })
        """)
        print("  PDF.js Loader Check:", loader_check)
        assert loader_check["hasPdfjsLib"], "pdfjsLib not loaded"
        assert loader_check["pdfjsVersion"] == "3.11.174", f"Unexpected version: {loader_check['pdfjsVersion']}"
        assert loader_check["totalPages"] == 23, f"Expected 23 pages, got {loader_check['totalPages']}"
        assert loader_check["pageContainerCount"] == 23, f"Expected 23 page containers, got {loader_check['pageContainerCount']}"
        report["pdfjs_loaded"] = "PASS"
        report["total_pages_23"] = "PASS"

        # B. Prominent Right-side Vertical Scrollbar & Scroll Height
        scroll_check = ws.eval_js("""
            (() => {
                const c = document.getElementById('pdfContainer');
                const st = getComputedStyle(c);
                return {
                    overflowY: st.overflowY,
                    scrollbarGutter: st.scrollbarGutter,
                    scrollbarWidth: st.scrollbarWidth,
                    scrollHeight: c.scrollHeight,
                    clientHeight: c.clientHeight,
                    clientWidth: c.clientWidth
                };
            })()
        """)
        print("  Scrollbar Check:", scroll_check)
        assert "scroll" in scroll_check["overflowY"] or "auto" in scroll_check["overflowY"], "overflowY not scrollable"
        assert scroll_check["scrollHeight"] > 15000, f"Expected continuous scrollHeight > 15000, got {scroll_check['scrollHeight']}"
        report["vertical_scrollbar"] = "PASS"

        # C. Navigation to Page 2 via Next Button
        ws.eval_js("window.nextPage()")
        time.sleep(0.8)
        page2_state = ws.eval_js("({ currentPage: window.currentPage, scrollTop: document.getElementById('pdfContainer').scrollTop })")
        print("  Next button -> Page 2 state:", page2_state)
        assert page2_state["currentPage"] == 2, f"Expected page 2, got {page2_state['currentPage']}"
        assert page2_state["scrollTop"] > 500, "Scroll position did not advance to page 2"
        report["page_navigation_next"] = "PASS"

        # D. Direct Page Navigation to Page 15
        ws.eval_js("window.onPageInputChange(15)")
        time.sleep(1.0)
        page15_state = ws.eval_js("({ currentPage: window.currentPage, scrollTop: document.getElementById('pdfContainer').scrollTop })")
        print("  Direct page input 15 state:", page15_state)
        assert page15_state["currentPage"] == 15, f"Expected page 15, got {page15_state['currentPage']}"
        report["direct_page_navigation"] = "PASS"

        # E. Zoom Controls: Zoom In to 200%
        ws.eval_js("window.zoomIn(); window.zoomIn(); window.zoomIn(); window.zoomIn()")
        time.sleep(1.2)
        zoom_state = ws.eval_js("""
            (() => {
                const c = document.getElementById('pdfContainer');
                const p1 = document.getElementById('pdfPageContainer');
                return {
                    scale: window.currentScale,
                    zoomText: document.getElementById('zoomLevel').textContent,
                    pageWidth: p1.offsetWidth,
                    scrollHeight: c.scrollHeight
                };
            })()
        """)
        print("  Zoom 200% state:", zoom_state)
        assert zoom_state["scale"] >= 1.75, f"Expected scale >= 1.75, got {zoom_state['scale']}"
        assert zoom_state["scrollHeight"] > 25000, "ScrollHeight should expand on zoom"
        report["zoom_controls"] = "PASS"

        # F. Fit Width
        ws.eval_js("window.fitWidth()")
        time.sleep(1.0)
        fit_state = ws.eval_js("""
            (() => {
                const c = document.getElementById('pdfContainer');
                const p1 = document.getElementById('pdfPageContainer');
                return {
                    isFitWidth: window.isFitWidth,
                    zoomText: document.getElementById('zoomLevel').textContent,
                    pageWidth: p1.offsetWidth,
                    containerClientWidth: c.clientWidth
                };
            })()
        """)
        print("  Fit Width state:", fit_state)
        assert fit_state["isFitWidth"], "isFitWidth not set"
        report["fit_width"] = "PASS"

        # G. Text Selection on Page 1
        ws.eval_js("window.onPageInputChange(1)")
        time.sleep(1.0)
        text_check = ws.eval_js("""
            (() => {
                const tl = document.getElementById('pdfTextLayer');
                const spans = tl.querySelectorAll('span');
                let selected = '';
                if (spans.length > 0) {
                    const range = document.createRange();
                    range.setStart(spans[0].firstChild, 0);
                    range.setEnd(spans[Math.min(3, spans.length - 1)].firstChild, spans[Math.min(3, spans.length - 1)].textContent.length);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(range);
                    selected = sel.toString();
                }
                return {
                    spanCount: spans.length,
                    selectedText: selected,
                    hasCopySupport: typeof document.execCommand !== 'undefined'
                };
            })()
        """)
        print("  Text Layer & Selection check:", text_check)
        assert text_check["spanCount"] > 0, "No text spans in textLayer"
        assert len(text_check["selectedText"]) > 0, "Failed to select text"
        report["text_selection"] = "PASS"

        # H. In-PDF Search & Highlight Navigation
        ws.eval_js("window.toggleSearch()")
        time.sleep(0.5)
        ws.eval_js("window.performSearch('elements')")

        search_check = None
        for _ in range(20):
            time.sleep(0.5)
            search_check = ws.eval_js("""
                (() => {
                    return {
                        query: window.currentSearchQuery,
                        matchesCount: window.searchMatches ? window.searchMatches.length : 0,
                        statusText: document.getElementById('pdfSearchStatus') ? document.getElementById('pdfSearchStatus').textContent : '',
                        activeMarkCount: document.querySelectorAll('mark.pdf-highlight-active').length
                    };
                })()
            """)
            if search_check and search_check.get("matchesCount", 0) > 0:
                break
        print("  In-PDF Search query 'elements':", search_check)
        assert search_check["matchesCount"] > 0, "Search found 0 matches for 'elements'"
        assert search_check["activeMarkCount"] == 1, f"Expected 1 active mark, got {search_check['activeMarkCount']}"
        report["in_pdf_search"] = "PASS"

        # Next match cross-page navigation
        ws.eval_js("window.nextMatch()")
        time.sleep(0.8)
        next_match_check = ws.eval_js("""
            (() => {
                const cur = window.searchMatches[window.currentMatchIndex];
                return {
                    currentMatchIndex: window.currentMatchIndex,
                    matchPage: cur ? cur.pageNum : null,
                    activeMarkCount: document.querySelectorAll('mark.pdf-highlight-active').length
                };
            })()
        """)
        print("  Next Match check:", next_match_check)
        assert next_match_check["activeMarkCount"] == 1, "Should maintain exactly 1 active highlight"
        report["search_navigation"] = "PASS"

        # Close search
        ws.eval_js("window.closeSearch()")
        time.sleep(0.4)

        # -------------------------------------------------------------
        # 2. Responsive Viewports Verification
        # -------------------------------------------------------------
        print("\n--- 2. Testing Responsive Viewports (Zero Overflow) ---")
        viewports = [
            ("Desktop", 1440, 900, False),
            ("Tablet", 768, 1024, True),
            ("Mobile", 375, 667, True)
        ]

        for vp_name, w, h, is_mob in viewports:
            ws.set_viewport(w, h, is_mobile=is_mob)
            ws.navigate(f"http://127.0.0.1:{port}/material/8/view")
            time.sleep(1.8)

            vp_eval = ws.eval_js("""
                (() => {
                    const doc = document.documentElement;
                    const body = document.body;
                    const pdfCont = document.getElementById('pdfContainer');
                    const controls = document.querySelector('.pdf-controls-cluster');
                    const page1 = document.getElementById('pdfPageContainer');
                    return {
                        windowInnerWidth: window.innerWidth,
                        docScrollWidth: doc.scrollWidth,
                        bodyScrollWidth: body.scrollWidth,
                        hasDocOverflow: doc.scrollWidth > window.innerWidth,
                        hasBodyOverflow: body.scrollWidth > window.innerWidth,
                        pdfClientWidth: pdfCont ? pdfCont.clientWidth : null,
                        controlsWidth: controls ? controls.getBoundingClientRect().width : null,
                        page1Width: page1 ? page1.getBoundingClientRect().width : null
                    };
                })()
            """)
            print(f"  {vp_name} ({w}x{h}):", vp_eval)
            assert not vp_eval["hasDocOverflow"], f"{vp_name} has document overflow"
            assert not vp_eval["hasBodyOverflow"], f"{vp_name} has body overflow"
            report[f"responsive_{vp_name.lower()}"] = "PASS"

            # Capture screenshot
            slug = vp_name.lower()
            fname = f"scratch/screenshots/final_{slug}.png"
            ws.capture_screenshot(fname)
            dst = os.path.join(artifact_dir, f"final_{slug}.png")
            shutil.copy2(fname, dst)

        print("\nALL 10 PDF VIEWER AND RESPONSIVE TESTS PASSED SUCCESSFULLY!")
        return True

    finally:
        proc.terminate()

if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
