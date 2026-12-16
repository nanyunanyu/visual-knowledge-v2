"""Run inside the script sandbox image with stdin. Only uses loopback test data."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sandbox_runner.capture import render

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100"><circle cx="40" cy="40" r="30" fill="blue"/></svg>'


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<nav>Toolbar</nav><div id="good"><canvas id="chart"></canvas></div>
          <canvas id="empty"></canvas><canvas id="gl"></canvas>
          <div id="bad"><button>Hello</button><canvas></canvas></div>
          <script>const ctx = document.querySelector('#chart').getContext('2d');
          setTimeout(()=>ctx.fillRect(10,10,80,100),200);
          const gl = document.querySelector('#gl').getContext('webgl',{preserveDrawingBuffer:true});
          if(gl){gl.enable(gl.SCISSOR_TEST);gl.scissor(10,10,100,60);gl.clearColor(0,0,1,1);gl.clear(gl.COLOR_BUFFER_BIT)}
          </script>""" + SVG)


server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d/" % server.server_port
assert render(svg=SVG)[1]["height"] == 1024
for selector in ("#chart", "#gl", "svg", "#empty", "#bad", "body"):
    mode = "inline_svg" if selector == "svg" else "element_screenshot"
    try:
        data, meta, original = render(target=dict(selector=selector, page_url=url, capture_method=mode))
    except ValueError as exc:
        assert selector in {"#empty", "#bad", "body"}, (selector, exc)
        print(selector, str(exc))
    else:
        assert selector in {"#chart", "#gl", "svg"}
        assert meta["width"] == (2048 if original else 600)
        print(selector, meta)
server.shutdown()
