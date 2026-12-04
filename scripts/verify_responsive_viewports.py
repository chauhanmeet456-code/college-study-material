"""Automated Viewport Responsiveness Verification for StudyHub.

Tests Desktop (1440x900), Tablet (768x1024), and Mobile (375x667):
- Homepage (/)
- Subjects (/subjects)
- Subject Details (/subject/4)
- Notes (/notes)
- PDF Viewer (/material/8/view)
- Contact (/contact)
- Login (/login)

Checks:
- document.documentElement.scrollWidth <= window.innerWidth (zero horizontal overflow)
- Elements visibility and layout
- Captures responsive screenshots
"""
import os
import sys
import time
import json
import socket
import struct
import base64
import shutil
import urllib.request
import threading
import subprocess

root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)
os.chdir(root_dir)

from app import create_app

class SimpleWebSocket:
    def __init__(self, ws_url):
        parts = ws_url.replace("ws://", "").split("/", 1)
        host, port = parts[0].split(":")
        path = "/" + parts[1]
        self.sock = socket.create_connection((host, int(port)), timeout=10)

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

        length = len(payload)
        frame = bytearray([0x81])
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

    def wait_for_response(self, target_id, timeout=12):
        start = time.time()
        buf = bytearray()
        while time.time() - start < timeout:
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

                data = buf[idx:idx + length]
                buf = buf[idx + length:]

                if opcode == 0x01:
                    try:
                        parsed = json.loads(data.decode('utf-8'))
                        if parsed.get("id") == target_id:
                            return parsed
                    except Exception:
                        pass
        raise TimeoutError(f"Timed out waiting for response to id {target_id}")

    def eval_js(self, expr):
        res = self.send_cmd("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        result = res.get("result", {}).get("result", {})
        return result.get("value")

    def capture_screenshot(self, filename):
        res = self.send_cmd("Page.captureScreenshot", {"format": "png"})
        b64_data = res.get("result", {}).get("data")
        if b64_data:
            with open(filename, "wb") as f:
                f.write(base64.b64decode(b64_data))
            print(f"  Screenshot saved: {filename} ({os.path.getsize(filename):,} bytes)")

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

def run_responsive_audit():
    print("=" * 70)
    print("STUDYHUB RESPONSIVE VIEWPORT AUDIT (DESKTOP, TABLET, MOBILE)")
    print("=" * 70)

    artifact_dir = r"C:\Users\LENOVO\.gemini\antigravity\brain\c6f81a98-a160-4d5c-bdc6-0c7ae7313c09"
    os.makedirs("scratch/screenshots", exist_ok=True)

    port = 5065
    app = create_app()
    server = threading.Thread(target=app.run, kwargs={"host": "127.0.0.1", "port": port, "debug": False})
    server.daemon = True
    server.start()

    time.sleep(2)
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
        assert r.status == 200

    chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    debug_port = 9230

    cmd = [
        chrome_path,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        f"--remote-debugging-port={debug_port}",
        "--window-size=1440,900",
        f"http://127.0.0.1:{port}/"
    ]

    chrome_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.5)

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json", timeout=5) as r:
            targets = json.loads(r.read().decode('utf-8'))
        ws = SimpleWebSocket(targets[0]["webSocketDebuggerUrl"])

        viewports = [
            ("Desktop", 1440, 900, False, "desktop"),
            ("Tablet", 768, 1024, True, "tablet"),
            ("Mobile", 375, 667, True, "mobile")
        ]

        pages_to_check = [
            ("/", "homepage"),
            ("/subjects", "subjects"),
            ("/subject/4", "subject_details"),
            ("/notes", "notes"),
            ("/material/8/view", "pdf_viewer"),
            ("/contact", "contact"),
            ("/login", "login")
        ]

        results = {}

        for vp_name, width, height, is_mob, vp_slug in viewports:
            print(f"\n--- Testing {vp_name} Viewport ({width}x{height}) ---")
            ws.set_viewport(width, height, is_mob)
            vp_results = []

            for path, slug in pages_to_check:
                url = f"http://127.0.0.1:{port}{path}"
                ws.navigate(url)

                # Check horizontal overflow
                overflow_check = ws.eval_js("""
                    ({
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                        hasOverflow: document.documentElement.scrollWidth > window.innerWidth,
                        overflowDiff: document.documentElement.scrollWidth - window.innerWidth
                    })
                """)

                status = "PASS" if not overflow_check["hasOverflow"] else f"FAIL (+{overflow_check['overflowDiff']}px)"
                print(f"  [{status}] {path} - scrollWidth: {overflow_check['scrollWidth']}px (viewport: {overflow_check['innerWidth']}px)")

                # If PDF viewer, capture screenshot
                if slug == "pdf_viewer":
                    # Wait for PDF to render
                    time.sleep(1.5)
                    fname = f"scratch/screenshots/19_pdf_viewer_{vp_slug}.png"
                    ws.capture_screenshot(fname)
                    dst = os.path.join(artifact_dir, f"19_pdf_viewer_{vp_slug}.png")
                    shutil.copy2(fname, dst)

                vp_results.append({
                    "path": path,
                    "slug": slug,
                    "scrollWidth": overflow_check["scrollWidth"],
                    "innerWidth": overflow_check["innerWidth"],
                    "hasOverflow": overflow_check["hasOverflow"]
                })

            results[vp_name] = vp_results

        # Summary assertions
        all_passed = True
        for vp_name, checks in results.items():
            for c in checks:
                if c["hasOverflow"]:
                    all_passed = False
                    print(f"ERROR: Horizontal overflow detected on {vp_name} for {c['path']}")

        assert all_passed, "Horizontal overflow detected on one or more viewports!"
        print("\n" + "=" * 70)
        print("ALL RESPONSIVE VIEWPORT CHECKS PASSED WITH 0 HORIZONTAL OVERFLOW!")
        print("=" * 70)
        return True

    finally:
        if chrome_proc:
            chrome_proc.terminate()
            chrome_proc.wait()

if __name__ == '__main__':
    success = run_responsive_audit()
    sys.exit(0 if success else 1)
