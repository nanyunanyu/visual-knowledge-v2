"""Container smoke check: consecutive SPA actions and POST pagination evidence.

Run inside the sandbox image with the source directory mounted read-only.
This uses only an ephemeral loopback fixture, without external sites or models.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sandbox_runner import probes


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        self.send_json(
            {
                "items": [{"image_url": "/image.png", "description": "record"}],
                "next_page": None if body["page"] == 2 else 2,
            }
        )

    def send_json(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/api"):
            self.send_json({"image_url": f"/image-{self.path.split('=')[-1]}.png"})
            return
        if self.path.endswith(".png"):
            self.send_error(404)
            return
        html = b"""<html><body><main><figure><img src="/first.png"><figcaption>first</figcaption></figure></main>
<button id="more">More</button><script>
let n=0; document.querySelector('#more').onclick=async()=>{
 const row=await(await fetch('/api?n='+ ++n)).json();
 const figure=document.createElement('figure');
 figure.innerHTML='<img src="'+row.image_url+'"><figcaption>item '+n+'</figcaption>';
 document.querySelector('main').append(figure);
 if(n===2) document.querySelector('#more').disabled=true;
};</script></body></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        rendered = probes.probe_browser(
            url,
            wait_ms=300,
            scroll_steps=0,
            actions=[{"type": "click", "selector": "#more", "wait_ms": 400}] * 2,
            extraction={
                "kind": "html",
                "items_css": "figure",
                "image_css": "img",
                "description_css": "figcaption",
                "next_css": "#more",
                "terminal_css": "#more:disabled",
            },
        )
        assert rendered["extracted"]["count"] == 3, rendered
        assert rendered["extracted"]["terminal"] is True, rendered
        assert (
            len(
                [
                    r
                    for r in rendered["xhr_requests"]
                    if r.get("resource_type") == "fetch"
                ]
            )
            == 2
        )
        assert all(a["ok"] for a in rendered["actions"])
        rules = {
            "kind": "json",
            "items_path": "items",
            "image_path": "image_url",
            "description_path": "description",
            "next_path": "next_page",
        }
        first = probes.probe_http(
            url + "/api", method="POST", body='{"page":1}', extraction=rules
        )
        last = probes.probe_http(
            url + "/api", method="POST", body='{"page":2}', extraction=rules
        )
        assert not first["extracted"]["terminal"] and last["extracted"]["terminal"]
        print(
            "PASS: same-context SPA actions, XHR capture, explicit terminal and POST evidence"
        )
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
