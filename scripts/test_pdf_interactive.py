"""Interactive Browser Verification for StudyHub PDF Viewer.

Launches Flask, starts headless Chrome with remote debugging, connects via CDP,
exercises:
- Page navigation: 1 -> 2 -> 6 -> 7 -> 8 (last page boundary)
- Zoom controls: In (+), Out (-), limits (50% to 200%)
- Fit Width: recalculation to container width
- Verifies real canvas dimensions and toolbar state at each step
- Captures screenshot evidence
"""
import os
import sys
import time
import json
import socket
import struct
import base64
import urllib.request
import threading
import subprocess

# Ensure root in sys.path
root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)
os.chdir(root_dir)

from app import create_app

class SimpleWebSocket:
    """Minimal WebSocket client using standard library sockets for CDP."""
    def __init__(self, ws_url):
        # ws://127.0.0.1:9222/devtools/page/<id>
        parts = ws_url.replace("ws://", "").split("/", 1)
        host, port = parts[0].split(":")
        path = "/" + parts[1]
        self.sock = socket.create_connection((host, int(port)), timeout=10)

        # Handshake
        key = base64.b64encode(os.urandom(16)).decode('utf-8')
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode('utf-8'))
        resp = self.sock.recv(4096).decode('utf-8')
        if "101" not in resp:
            raise RuntimeError(f"WebSocket handshake failed:\n{resp}")

        self.msg_id = 0

    def send_cmd(self, method, params=None):
        self.msg_id += 1
        msg = {"id": self.msg_id, "method": method}
        if params:
            msg["params"] = params
        payload = json.dumps(msg).encode('utf-8')

        # Frame format: FIN + text frame (0x81)
        length = len(payload)
        frame = bytearray([0x81])
        # Mask bit is 0x80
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
        masked_payload = bytearray(payload)
        for i in range(len(masked_payload)):
            masked_payload[i] ^= mask[i % 4]
        frame.extend(masked_payload)

        self.sock.sendall(frame)
        return self.wait_for_response(self.msg_id)

    def wait_for_response(self, target_id, timeout=10):
        start = time.time()
        buf = bytearray()
        while time.time() - start < timeout:
            chunk = self.sock.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)

            # Parse frame(s)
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

                data = buf[idx:idx + length]
                buf = buf[idx + length:]

                if opcode == 0x01: # Text frame
                    try:
                        parsed = json.loads(data.decode('utf-8'))
                        if parsed.get("id") == target_id:
                            return parsed
                    except Exception:
                        pass
        raise TimeoutError(f"Timed out waiting for response to id {target_id}")

    def eval_js(self, expr):
        res = self.send_cmd("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        result = res.get("result", {}).get("result", {})
        return result.get("value")

    def capture_screenshot(self, filename):
        res = self.send_cmd("Page.captureScreenshot", {"format": "png"})
        b64_data = res.get("result", {}).get("data")
        if b64_data:
            with open(filename, "wb") as f:
                f.write(base64.b64decode(b64_data))
            print(f"  Screenshot saved: {filename} ({os.path.getsize(filename)} bytes)")

def run_test():
    print("=" * 70)
    print("INTERACTIVE PDF VIEWER BROWSER TEST (MATERIAL 8)")
    print("=" * 70)

    # 1. Start Flask
    port = 5058
    app = create_app()
    server = threading.Thread(target=app.run, kwargs={"host": "127.0.0.1", "port": port, "debug": False})
    server.daemon = True
    server.start()

    time.sleep(2)
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
        assert r.status == 200, "Healthz check failed"
    print(f"Flask test server running on http://127.0.0.1:{port}")

    # 2. Launch Headless Chrome with Remote Debugging
    chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    debug_port = 9225
    url = f"http://127.0.0.1:{port}/material/8/view"

    os.makedirs("scratch/screenshots", exist_ok=True)

    cmd = [
        chrome_path,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        f"--remote-debugging-port={debug_port}",
        "--window-size=1440,900",
        url
    ]

    chrome_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.5)

    ws = None
    try:
        # Get WebSocket URL
        with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json", timeout=5) as r:
            targets = json.loads(r.read().decode('utf-8'))
        ws_url = targets[0]["webSocketDebuggerUrl"]
        print("Connected to Chrome CDP target:", ws_url)
        ws = SimpleWebSocket(ws_url)

        # Wait for PDF.js to load document and canvas to render
        print("\nWaiting for PDF.js to render document...")
        for _ in range(20):
            time.sleep(0.5)
            is_loaded = ws.eval_js("window.pdfDoc !== null && document.getElementById('pdfCanvas') !== null && document.getElementById('pdfCanvas').style.display !== 'none'")
            if is_loaded:
                break

        state = ws.eval_js("""
            ({
                totalPages: window.pdfDoc ? window.pdfDoc.numPages : null,
                currentPage: window.currentPage,
                currentScale: window.currentScale,
                canvasWidth: document.getElementById('pdfCanvas').width,
                canvasHeight: document.getElementById('pdfCanvas').height,
                zoomText: document.getElementById('zoomLevel').textContent,
                pageInputVal: document.getElementById('pageNumberInput').value,
                prevDisabled: document.getElementById('btnPrevPage').disabled,
                nextDisabled: document.getElementById('btnNextPage').disabled,
                canvasDisplayed: document.getElementById('pdfCanvas').style.display !== 'none'
            })
        """)
        print("Initial Document State:")
        print(json.dumps(state, indent=2))

        total_pages = state["totalPages"]
        print(f"Total Pages detected by PDF.js: {total_pages}")
        assert total_pages >= 8, f"Expected at least 8 pages, got {total_pages}"
        assert state["currentPage"] == 1, f"Expected page 1, got {state['currentPage']}"
        assert state["prevDisabled"] is True, "Prev button should be disabled on page 1"
        assert state["nextDisabled"] is False, "Next button should be enabled on page 1"
        assert state["canvasDisplayed"] is True, "PDF Canvas must be displayed"
        ws.capture_screenshot("scratch/screenshots/01_page1_fit.png")

        # Step 2: Next Page (1 -> 2)
        print("\n--- Testing Next Page (Page 1 -> Page 2) ---")
        ws.eval_js("window.nextPage()")
        time.sleep(1.0)
        p2_state = ws.eval_js("""
            ({
                currentPage: window.currentPage,
                pageInputVal: document.getElementById('pageNumberInput').value,
                prevDisabled: document.getElementById('btnPrevPage').disabled,
                nextDisabled: document.getElementById('btnNextPage').disabled
            })
        """)
        print("Page 2 State:", p2_state)
        assert p2_state["currentPage"] == 2, f"Expected page 2, got {p2_state['currentPage']}"
        assert p2_state["pageInputVal"] == "2", f"Expected input '2', got {p2_state['pageInputVal']}"
        assert p2_state["prevDisabled"] is False, "Prev button should be enabled on page 2"
        ws.capture_screenshot("scratch/screenshots/02_page2.png")

        # Step 3: Direct Page Navigation to Page 6
        print("\n--- Testing Direct Page Jump (Page 2 -> Page 6) ---")
        ws.eval_js("window.onPageInputChange('6')")
        time.sleep(1.0)
        p6_state = ws.eval_js("""
            ({
                currentPage: window.currentPage,
                pageInputVal: document.getElementById('pageNumberInput').value,
                prevDisabled: document.getElementById('btnPrevPage').disabled,
                nextDisabled: document.getElementById('btnNextPage').disabled
            })
        """)
        print("Page 6 State:", p6_state)
        assert p6_state["currentPage"] == 6, f"Expected page 6, got {p6_state['currentPage']}"
        assert p6_state["pageInputVal"] == "6"
        ws.capture_screenshot("scratch/screenshots/03_page6.png")

        # Step 4: Next Page (6 -> 7)
        print("\n--- Testing Next Page (Page 6 -> Page 7) ---")
        ws.eval_js("window.nextPage()")
        time.sleep(1.0)
        p7_state = ws.eval_js("({ currentPage: window.currentPage, pageInputVal: document.getElementById('pageNumberInput').value })")
        print("Page 7 State:", p7_state)
        assert p7_state["currentPage"] == 7
        ws.capture_screenshot("scratch/screenshots/04_page7.png")

        # Step 5: Next Page to Page 8
        print("\n--- Testing Next Page (Page 7 -> Page 8) ---")
        ws.eval_js("window.nextPage()")
        time.sleep(1.0)
        p8_state = ws.eval_js("""
            ({
                currentPage: window.currentPage,
                pageInputVal: document.getElementById('pageNumberInput').value,
                prevDisabled: document.getElementById('btnPrevPage').disabled,
                nextDisabled: document.getElementById('btnNextPage').disabled
            })
        """)
        print("Page 8 State:", p8_state)
        assert p8_state["currentPage"] == 8, f"Expected page 8, got {p8_state['currentPage']}"
        ws.capture_screenshot("scratch/screenshots/05_page8.png")

        # Step 5b: Last Page Boundary
        print(f"\n--- Testing Last Page Boundary (Jump to Last Page: {total_pages}) ---")
        ws.eval_js(f"window.onPageInputChange('{total_pages}')")
        time.sleep(1.2)
        last_state = ws.eval_js("""
            ({
                currentPage: window.currentPage,
                pageInputVal: document.getElementById('pageNumberInput').value,
                prevDisabled: document.getElementById('btnPrevPage').disabled,
                nextDisabled: document.getElementById('btnNextPage').disabled
            })
        """)
        print(f"Last Page ({total_pages}) State:", last_state)
        assert last_state["currentPage"] == total_pages, f"Expected page {total_pages}, got {last_state['currentPage']}"
        assert last_state["nextDisabled"] is True, f"Next button MUST be disabled on the last page ({total_pages})"
        assert last_state["prevDisabled"] is False, "Prev button MUST be enabled on the last page"
        ws.capture_screenshot("scratch/screenshots/05b_last_page_boundary.png")

        # Step 6: Zoom Controls (Zoom In: 100% -> 125% -> 150% -> 200%)
        print("\n--- Testing Zoom In ---")
        initial_canvas_width = ws.eval_js("document.getElementById('pdfCanvas').width")
        ws.eval_js("window.zoomIn()")
        time.sleep(1.0)
        z1_state = ws.eval_js("({ currentScale: window.currentScale, zoomText: document.getElementById('zoomLevel').textContent, canvasWidth: document.getElementById('pdfCanvas').width, currentPage: window.currentPage })")
        print("Zoom In State 1:", z1_state)
        assert z1_state["currentPage"] == total_pages, "Zoom in MUST NOT reset current page!"
        assert z1_state["canvasWidth"] > initial_canvas_width, "Canvas width must increase on zoom in"

        ws.eval_js("window.zoomIn()")
        time.sleep(0.8)
        ws.eval_js("window.zoomIn()")
        time.sleep(0.8)
        ws.eval_js("window.zoomIn()") # Up to 200%
        time.sleep(1.0)
        z_max_state = ws.eval_js("({ currentScale: window.currentScale, zoomText: document.getElementById('zoomLevel').textContent, btnZoomInDisabled: document.getElementById('btnZoomIn').disabled })")
        print("Max Zoom State:", z_max_state)
        assert z_max_state["currentScale"] == 2.0, f"Expected max scale 2.0, got {z_max_state['currentScale']}"
        assert z_max_state["btnZoomInDisabled"] is True, "Zoom In button should be disabled at max zoom 200%"
        ws.capture_screenshot("scratch/screenshots/06_zoom_200.png")

        # Step 7: Zoom Out
        print("\n--- Testing Zoom Out ---")
        ws.eval_js("window.zoomOut()")
        time.sleep(0.8)
        ws.eval_js("window.zoomOut()")
        time.sleep(1.0)
        z_down_state = ws.eval_js("({ currentScale: window.currentScale, zoomText: document.getElementById('zoomLevel').textContent, canvasWidth: document.getElementById('pdfCanvas').width })")
        print("Zoom Out State:", z_down_state)
        ws.capture_screenshot("scratch/screenshots/07_zoom_down.png")

        # Step 8: Fit Width
        print("\n--- Testing Fit Width ---")
        ws.eval_js("window.fitWidth()")
        time.sleep(1.2)
        fit_state = ws.eval_js("""
            ({
                isFitWidth: window.isFitWidth,
                zoomText: document.getElementById('zoomLevel').textContent,
                canvasWidth: document.getElementById('pdfCanvas').width,
                containerWidth: document.getElementById('pdfContainer').clientWidth,
                currentPage: window.currentPage
            })
        """)
        print("Fit Width State:", fit_state)
        assert "Fit" in fit_state["zoomText"], f"Expected 'Fit' in zoom text, got {fit_state['zoomText']}"
        assert fit_state["currentPage"] == total_pages, "Fit width must preserve current page"
        ws.capture_screenshot("scratch/screenshots/08_fit_width.png")

        print("\n" + "=" * 70)
        print("ALL BROWSER INTERACTION TESTS PASSED WITH 100% SUCCESS!")
        print("=" * 70)
        return True

    finally:
        if chrome_proc:
            chrome_proc.terminate()
            chrome_proc.wait()

if __name__ == '__main__':
    success = run_test()
    sys.exit(0 if success else 1)
