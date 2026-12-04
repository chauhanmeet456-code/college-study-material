import urllib.request, json, time, subprocess, sys, os

root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)
os.chdir(root_dir)

from app import create_app
from scripts.test_pdf_interactive import SimpleWebSocket

port = 5060
app = create_app()
import threading
server = threading.Thread(target=app.run, kwargs={'host': '127.0.0.1', 'port': port, 'debug': False})
server.daemon = True
server.start()
time.sleep(1.5)

chrome_path = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
debug_port = 9228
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

    for _ in range(20):
        time.sleep(0.5)
        if ws.eval_js('window.pdfDoc !== null'):
            break

    # Test rendering text layer on page 1 into a test div
    test_res = ws.send_cmd('Runtime.evaluate', {
        'expression': """
            new Promise((resolve, reject) => {
                const container = document.createElement('div');
                container.className = 'textLayer';
                container.style.width = '612px';
                container.style.height = '792px';
                container.style.setProperty('--scale-factor', '1');
                document.body.appendChild(container);

                window.pdfDoc.getPage(1).then(page => {
                    const viewport = page.getViewport({ scale: 1.0 });
                    page.getTextContent().then(textContent => {
                        const task = pdfjsLib.renderTextLayer({
                            textContentSource: textContent,
                            container: container,
                            viewport: viewport
                        });
                        task.promise.then(() => {
                            const spans = container.querySelectorAll('span');
                            const spanTexts = Array.from(spans).map(s => s.textContent).slice(0, 10);
                            resolve({
                                spanCount: spans.length,
                                sampleTexts: spanTexts,
                                firstSpanStyle: spans[0] ? spans[0].getAttribute('style') : null
                            });
                        }).catch(reject);
                    });
                }).catch(reject);
            })
        """,
        'awaitPromise': True,
        'returnByValue': True
    })
    print('TextLayer test result:')
    print(json.dumps(test_res, indent=2))
finally:
    proc.terminate()
    proc.wait()
