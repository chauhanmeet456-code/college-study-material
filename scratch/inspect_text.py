import urllib.request, json, time, subprocess, sys, os

root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)
os.chdir(root_dir)

from app import create_app
from scripts.test_pdf_interactive import SimpleWebSocket

port = 5059
app = create_app()
import threading
server = threading.Thread(target=app.run, kwargs={'host': '127.0.0.1', 'port': port, 'debug': False})
server.daemon = True
server.start()
time.sleep(1.5)

chrome_path = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
debug_port = 9227
cmd = [
    chrome_path, '--headless=new', '--disable-gpu', '--no-sandbox',
    f'--remote-debugging-port={debug_port}', f'http://127.0.0.1:{port}/material/8/view'
]
proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(2)

try:
    with urllib.request.urlopen(f'http://127.0.0.1:{debug_port}/json') as r:
        targets = json.loads(r.read().decode())
    ws = SimpleWebSocket(targets[0]['webSocketDebuggerUrl'])

    # Wait for pdfDoc
    for _ in range(20):
        time.sleep(0.5)
        if ws.eval_js('window.pdfDoc !== null'):
            break

    # Get text from page 1 using awaitPromise
    res = ws.send_cmd('Runtime.evaluate', {
        'expression': "window.pdfDoc.getPage(1).then(p => p.getTextContent()).then(tc => tc.items.map(i => i.str).join(' '))",
        'awaitPromise': True,
        'returnByValue': True
    })
    val = res.get('result', {}).get('result', {}).get('value', '')
    print('PAGE 1 TEXT EXTRACTED:')
    print(repr(val[:350]))
    print('---')

    # Also page 2
    res2 = ws.send_cmd('Runtime.evaluate', {
        'expression': "window.pdfDoc.getPage(2).then(p => p.getTextContent()).then(tc => tc.items.map(i => i.str).join(' '))",
        'awaitPromise': True,
        'returnByValue': True
    })
    val2 = res2.get('result', {}).get('result', {}).get('value', '')
    print('PAGE 2 TEXT EXTRACTED:')
    print(repr(val2[:350]))
finally:
    proc.terminate()
    proc.wait()
