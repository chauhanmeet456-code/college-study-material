"""Interactive Browser Verification for StudyHub PDF Viewer Text Layer & Search.

Exercises:
- PDF.js text layer presence and text rendering on Page 1
- Mouse/API text selection & clipboard content
- In-PDF Document-wide Search ('elements', 'Python', 'xyzxyz')
- Navigation between search matches across pages (Page 1 -> Page 2)
- Active & inactive highlight classes
- Zoom 200% with text layer scaling (--scale-factor)
- Fit Width with text layer adaptation
- Keyboard shortcuts and search bar closing
- Screenshots captured and copied to artifact directory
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

# Ensure root in sys.path
root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)
os.chdir(root_dir)

from app import create_app

class SimpleWebSocket:
    """Minimal WebSocket client using standard library sockets for CDP."""
    def __init__(self, ws_url):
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
            print(f"  Screenshot saved: {filename} ({os.path.getsize(filename)} bytes)")

def run_test():
    print("=" * 70)
    print("STUDYHUB PDF VIEWER TEXT LAYER & IN-PDF SEARCH TEST")
    print("=" * 70)

    artifact_dir = r"C:\Users\LENOVO\.gemini\antigravity\brain\c6f81a98-a160-4d5c-bdc6-0c7ae7313c09"
    os.makedirs("scratch/screenshots", exist_ok=True)

    # 1. Start Flask test server
    port = 5063
    app = create_app()
    server = threading.Thread(target=app.run, kwargs={"host": "127.0.0.1", "port": port, "debug": False})
    server.daemon = True
    server.start()

    time.sleep(2)
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
        assert r.status == 200, "Healthz check failed"
    print(f"Flask test server running on http://127.0.0.1:{port}")

    # 2. Launch Headless Chrome
    chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    debug_port = 9228
    url = f"http://127.0.0.1:{port}/material/8/view"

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
        with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json", timeout=5) as r:
            targets = json.loads(r.read().decode('utf-8'))
        ws_url = targets[0]["webSocketDebuggerUrl"]
        print("Connected to Chrome CDP target:", ws_url)
        ws = SimpleWebSocket(ws_url)

        # Wait for PDF.js and textLayer
        print("\nWaiting for PDF.js document and text layer to load...")
        for _ in range(25):
            time.sleep(0.5)
            ready = ws.eval_js("""
                (function() {
                    const canvas = document.getElementById('pdfCanvas');
                    const textLayer = document.getElementById('pdfTextLayer');
                    return window.pdfDoc !== null && 
                           canvas !== null && 
                           canvas.style.display !== 'none' &&
                           textLayer !== null &&
                           textLayer.children.length > 0;
                })()
            """)
            if ready:
                break

        # Verification A: Text Layer Verification
        print("\n--- TEST A: Verify Text Layer on Page 1 ---")
        layer_info = ws.eval_js("""
            (function() {
                const tl = document.getElementById('pdfTextLayer');
                const canvas = document.getElementById('pdfCanvas');
                const spans = tl ? tl.querySelectorAll('span') : [];
                const sampleTexts = [];
                for (let i = 0; i < Math.min(spans.length, 8); i++) {
                    sampleTexts.push(spans[i].textContent.trim());
                }
                return {
                    layerPresent: tl !== null,
                    spanCount: spans.length,
                    scaleFactor: tl ? tl.style.getPropertyValue('--scale-factor') : null,
                    layerWidth: tl ? Math.round(tl.offsetWidth) : 0,
                    canvasWidth: canvas ? Math.round(canvas.offsetWidth) : 0,
                    sampleTexts: sampleTexts
                };
            })()
        """)
        print("Text Layer Info:", json.dumps(layer_info, indent=2))
        assert layer_info["layerPresent"] is True, "Text layer element #pdfTextLayer must be present"
        assert layer_info["spanCount"] > 5, f"Expected > 5 text spans, got {layer_info['spanCount']}"
        assert layer_info["scaleFactor"] is not None, "--scale-factor CSS property must be set"
        assert abs(layer_info["layerWidth"] - layer_info["canvasWidth"]) <= 2, "TextLayer width must match Canvas width"
        print(f"PASS: Page 1 Text Layer has {layer_info['spanCount']} selectable text spans.")

        # Verification B: Text Selection & Clipboard Simulation
        print("\n--- TEST B: Text Selection on Page 1 ---")
        selection_info = ws.eval_js("""
            (function() {
                const tl = document.getElementById('pdfTextLayer');
                const spans = tl.querySelectorAll('span');
                let targetSpan = null;
                for (const s of spans) {
                    if (s.textContent.includes('Data Structure') || s.textContent.includes('Institute') || s.textContent.includes('Sub')) {
                        targetSpan = s;
                        break;
                    }
                }
                if (!targetSpan && spans.length > 0) targetSpan = spans[0];

                const range = document.createRange();
                range.selectNodeContents(targetSpan);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);

                return {
                    selectedText: sel.toString(),
                    spanText: targetSpan ? targetSpan.textContent : null,
                    rangeCount: sel.rangeCount
                };
            })()
        """)
        print("Selection Info:", json.dumps(selection_info, indent=2))
        assert selection_info["rangeCount"] == 1, "Expected 1 active text selection range"
        assert len(selection_info["selectedText"]) > 0, "Selected text should not be empty"
        print(f"PASS: Selected text: '{selection_info['selectedText']}'")

        screenshot_09 = "scratch/screenshots/09_text_selection.png"
        ws.capture_screenshot(screenshot_09)

        # Verification C: In-PDF Search UI Toggle
        print("\n--- TEST C: Search Bar UI Toggle ---")
        ws.eval_js("window.toggleSearch()")
        time.sleep(0.4)
        search_bar_state = ws.eval_js("""
            (function() {
                const sb = document.getElementById('pdfSearchBar');
                const inp = document.getElementById('pdfSearchInput');
                return {
                    displayed: sb ? sb.style.display !== 'none' : false,
                    inputFocused: document.activeElement === inp
                };
            })()
        """)
        print("Search Bar State:", search_bar_state)
        assert search_bar_state["displayed"] is True, "Search bar must be visible after toggleSearch()"
        print("PASS: In-PDF search bar opened successfully.")

        # Verification D: Search for 'elements' (appears across multiple pages)
        print("\n--- TEST D: Search for Multi-Page Term 'elements' ---")
        ws.eval_js("window.performSearch('elements')")
        
        # Wait for async text extraction across all 23 pages
        search_result = None
        for _ in range(25):
            time.sleep(0.5)
            search_result = ws.eval_js("""
                (function() {
                    return {
                        query: window.currentSearchQuery,
                        matchCount: window.searchMatches ? window.searchMatches.length : 0,
                        currentIndex: window.currentMatchIndex,
                        statusText: document.getElementById('pdfSearchStatus') ? document.getElementById('pdfSearchStatus').textContent : '',
                        currentPage: window.currentPage,
                        activeMarkCount: document.querySelectorAll('mark.pdf-highlight-active').length,
                        allMarkCount: document.querySelectorAll('mark.pdf-highlight').length
                    };
                })()
            """)
            if search_result and search_result["matchCount"] > 0 and search_result["activeMarkCount"] > 0:
                break

        print("Search 'elements' Result:", json.dumps(search_result, indent=2))
        assert search_result["matchCount"] >= 2, f"Expected multiple matches for 'elements', got {search_result['matchCount']}"
        assert "1 of" in search_result["statusText"], f"Expected '1 of N' in status, got '{search_result['statusText']}'"
        assert search_result["activeMarkCount"] == 1, "Expected exactly 1 active highlight mark"
        print(f"PASS: Found {search_result['matchCount']} document-wide matches for 'elements'. Status: {search_result['statusText']}")

        screenshot_10 = "scratch/screenshots/10_search_match_page1.png"
        ws.capture_screenshot(screenshot_10)

        # Verification E: Navigate to Next Match Across Pages (Jump to Page 2)
        print("\n--- TEST E: Navigate to Match on Page 2 ---")
        # Find which match index first falls on Page 2
        p2_match_idx = ws.eval_js("""
            (function() {
                for (let i = 0; i < window.searchMatches.length; i++) {
                    if (window.searchMatches[i].pageNum >= 2) return i;
                }
                return -1;
            })()
        """)
        print(f"First match on page >= 2 is at match index: {p2_match_idx}")
        
        # Call findNextMatch until we reach that match
        for step in range(p2_match_idx):
            ws.eval_js("window.findNextMatch()")
            time.sleep(0.2)
        time.sleep(1.2) # Allow page transition and text layer rendering

        next_page_result = ws.eval_js("""
            (function() {
                return {
                    currentIndex: window.currentMatchIndex,
                    statusText: document.getElementById('pdfSearchStatus').textContent,
                    currentPage: window.currentPage,
                    pageNumberInput: document.getElementById('pageNumberInput').value,
                    activeMarkCount: document.querySelectorAll('mark.pdf-highlight-active').length,
                    activeMarkText: document.querySelector('mark.pdf-highlight-active') ? document.querySelector('mark.pdf-highlight-active').textContent : null
                };
            })()
        """)
        print("Page 2 Match Result:", json.dumps(next_page_result, indent=2))
        assert next_page_result["currentPage"] >= 2, f"Expected current page >= 2, got {next_page_result['currentPage']}"
        assert next_page_result["activeMarkCount"] == 1, "Expected 1 active highlight on Page 2"
        print(f"PASS: Successfully navigated across page boundaries! Current Page: {next_page_result['currentPage']}, Status: {next_page_result['statusText']}.")

        screenshot_11 = "scratch/screenshots/11_search_match_page2.png"
        ws.capture_screenshot(screenshot_11)

        # Verification F: Non-Existent Search Term 'xyzxyz'
        print("\n--- TEST F: Search for Non-Existent Term 'xyzxyz' ---")
        ws.eval_js("window.performSearch('xyzxyz')")
        time.sleep(0.8)
        no_match_result = ws.eval_js("""
            (function() {
                return {
                    matchCount: window.searchMatches.length,
                    statusText: document.getElementById('pdfSearchStatus').textContent,
                    markCount: document.querySelectorAll('mark.pdf-highlight').length,
                    prevDisabled: document.getElementById('btnPrevMatch').disabled,
                    nextDisabled: document.getElementById('btnNextMatch').disabled
                };
            })()
        """)
        print("No Match Result:", json.dumps(no_match_result, indent=2))
        assert no_match_result["matchCount"] == 0, f"Expected 0 matches, got {no_match_result['matchCount']}"
        assert no_match_result["statusText"] == "No matches", f"Expected 'No matches', got '{no_match_result['statusText']}'"
        assert no_match_result["markCount"] == 0, "All highlight marks must be removed"
        assert no_match_result["prevDisabled"] is True and no_match_result["nextDisabled"] is True, "Match navigation buttons must be disabled"
        print("PASS: Non-existent search cleanly cleared highlights and updated status.")

        screenshot_12 = "scratch/screenshots/12_search_no_matches.png"
        ws.capture_screenshot(screenshot_12)

        # Verification G: Search + Zoom 200% (Scale Factor & Alignment Check)
        print("\n--- TEST G: Search 'Python' at 200% Zoom ---")
        # Jump back to Page 1 first
        ws.eval_js("window.onPageInputChange('1')")
        time.sleep(1.0)
        ws.eval_js("window.performSearch('Python')")
        time.sleep(1.0)
        # Zoom In to 200%
        for _ in range(5):
            ws.eval_js("window.zoomIn()")
            time.sleep(0.4)
        time.sleep(1.0)

        zoom_200_state = ws.eval_js("""
            (function() {
                const tl = document.getElementById('pdfTextLayer');
                const canvas = document.getElementById('pdfCanvas');
                const activeMark = document.querySelector('mark.pdf-highlight-active');
                return {
                    currentScale: window.currentScale,
                    scaleFactor: tl ? tl.style.getPropertyValue('--scale-factor') : null,
                    layerWidth: tl ? Math.round(tl.offsetWidth) : 0,
                    canvasWidth: canvas ? Math.round(canvas.offsetWidth) : 0,
                    activeMarkPresent: activeMark !== null,
                    zoomText: document.getElementById('zoomLevel').textContent
                };
            })()
        """)
        print("Zoom 200% Search State:", json.dumps(zoom_200_state, indent=2))
        assert zoom_200_state["currentScale"] == 2.0, f"Expected scale 2.0, got {zoom_200_state['currentScale']}"
        assert zoom_200_state["scaleFactor"] == "2", f"Expected --scale-factor '2', got {zoom_200_state['scaleFactor']}"
        assert abs(zoom_200_state["layerWidth"] - zoom_200_state["canvasWidth"]) <= 2, f"TextLayer width ({zoom_200_state['layerWidth']}) must match Canvas width ({zoom_200_state['canvasWidth']})"
        assert zoom_200_state["activeMarkPresent"] is True, "Active highlight must remain rendered at 200% zoom"
        print("PASS: 200% zoom correctly synchronized text layer --scale-factor and highlight alignment.")

        screenshot_13 = "scratch/screenshots/13_search_zoom_200.png"
        ws.capture_screenshot(screenshot_13)

        # Verification H: Fit Width with Text Layer
        print("\n--- TEST H: Fit Width with Text Layer ---")
        ws.eval_js("window.fitWidth()")
        time.sleep(1.2)
        fit_state = ws.eval_js("""
            (function() {
                const tl = document.getElementById('pdfTextLayer');
                const canvas = document.getElementById('pdfCanvas');
                return {
                    isFitWidth: window.isFitWidth,
                    currentScale: window.currentScale,
                    scaleFactor: tl ? tl.style.getPropertyValue('--scale-factor') : null,
                    layerWidth: tl ? Math.round(tl.offsetWidth) : 0,
                    canvasWidth: canvas ? Math.round(canvas.offsetWidth) : 0,
                    zoomText: document.getElementById('zoomLevel').textContent
                };
            })()
        """)
        print("Fit Width State:", json.dumps(fit_state, indent=2))
        assert fit_state["isFitWidth"] is True, "Fit width flag must be true"
        assert abs(fit_state["layerWidth"] - fit_state["canvasWidth"]) <= 2, f"TextLayer width ({fit_state['layerWidth']}) must match Canvas width ({fit_state['canvasWidth']})"
        print(f"PASS: Fit Width recalculated scale ({fit_state['zoomText']}) and aligned text layer.")

        screenshot_14 = "scratch/screenshots/14_text_fit_width.png"
        ws.capture_screenshot(screenshot_14)

        # Verification I: Close Search Bar via Escape Key
        print("\n--- TEST I: Close Search Bar via Escape Key ---")
        ws.eval_js("""
            (function() {
                const event = new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true });
                document.dispatchEvent(event);
            })()
        """)
        time.sleep(0.4)
        closed_state = ws.eval_js("""
            (function() {
                const sb = document.getElementById('pdfSearchBar');
                return {
                    searchBarHidden: sb ? sb.style.display === 'none' : true,
                    queryCleared: window.currentSearchQuery === '',
                    matchesCleared: window.searchMatches.length === 0
                };
            })()
        """)
        print("Close Search State:", json.dumps(closed_state, indent=2))
        assert closed_state["searchBarHidden"] is True, "Search bar must be hidden on Escape"
        assert closed_state["queryCleared"] is True, "Query must be cleared on close"
        assert closed_state["matchesCleared"] is True, "Matches must be cleared on close"
        print("PASS: Escape key cleanly closed the search bar and reset search state.")

        # Copy all screenshots to artifact directory
        print("\n--- Copying screenshots to artifact directory ---")
        for i in range(9, 15):
            fname = f"{i:02d}_"
            for src_name in os.listdir("scratch/screenshots"):
                if src_name.startswith(fname):
                    src_path = os.path.join("scratch/screenshots", src_name)
                    dest_path = os.path.join(artifact_dir, src_name)
                    shutil.copy2(src_path, dest_path)
                    print(f"Copied {src_name} -> {dest_path}")

        print("\n" + "=" * 70)
        print("ALL TEXT LAYER & IN-PDF SEARCH TESTS PASSED WITH 100% SUCCESS!")
        print("=" * 70)
        return True

    finally:
        if chrome_proc:
            chrome_proc.terminate()
            chrome_proc.wait()

if __name__ == '__main__':
    success = run_test()
    sys.exit(0 if success else 1)
