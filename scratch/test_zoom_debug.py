import urllib.request, json, time, sys, os
from scripts.test_pdf_interactive import SimpleWebSocket

with urllib.request.urlopen("http://127.0.0.1:9225/json") as r:
    ws_url = json.loads(r.read().decode('utf-8'))[0]["webSocketDebuggerUrl"]

ws = SimpleWebSocket(ws_url)
print("Connected to running Chrome")

res = ws.eval_js("""
(function() {
    const c = document.getElementById('pdfContainer');
    const p23 = document.getElementById('pdfPageContainer_23');
    return {
        currentPage: window.currentPage,
        currentScale: window.currentScale,
        scrollTop: c.scrollTop,
        scrollHeight: c.scrollHeight,
        clientHeight: c.clientHeight,
        p23OffsetTop: p23 ? p23.offsetTop : null,
        p23ClientHeight: p23 ? p23.clientHeight : null,
        cOffsetTop: c.offsetTop
    };
})()
""")
print("Current state:", json.dumps(res, indent=2))
