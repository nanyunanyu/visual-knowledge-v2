import { createServer } from "node:http";
import { timingSafeEqual } from "node:crypto";
import { WebSocketServer } from "ws";
import { MAX_FRAME_BYTES, Peer, parseFrame } from "./protocol.js";
import { SessionPool } from "./sessions.js";

const token = process.env.PI_AGENT_TOKEN;
if (!token) throw new Error("PI_AGENT_TOKEN is required");
const pool = new SessionPool();
const http = createServer((req, res) => {
  res.writeHead(req.url === "/health" ? 200 : 404, { "Content-Type": "application/json" });
  res.end(req.url === "/health" ? '{"ok":true,"protocol":1}' : '{}');
});
const wss = new WebSocketServer({ noServer: true, maxPayload: MAX_FRAME_BYTES });
http.on("upgrade", (req, socket, head) => {
  const supplied = Buffer.from(req.headers.authorization ?? "");
  const expected = Buffer.from(`Bearer ${token}`);
  if (req.url !== "/v1/agent" || supplied.length !== expected.length || !timingSafeEqual(supplied, expected) || wss.clients.size >= 32) {
    socket.end("HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n"); return;
  }
  wss.handleUpgrade(req, socket, head, ws => wss.emit("connection", ws, req));
});
wss.on("connection", socket => {
  const peer = new Peer(socket);
  let running = false;
  socket.on("message", raw => {
    try {
      const frame = parseFrame(raw.toString());
      if (frame.type === "reply") { peer.accept(frame); return; }
      if (frame.type === "cancel") { pool.cancel(peer, frame.payload.session_key); return; }
      if (frame.type === "invalidate") { pool.invalidate(peer, frame.payload.session_key); return; }
      if (frame.type !== "run" || running) throw new Error("unexpected command");
      running = true;
      void pool.run(peer, frame.payload).then(result => peer.reply(frame.id, result), () => {
        // Provider error details are already redacted and recorded by Python.
        if (socket.readyState === 1) peer.send("reply", frame.id, { error: "Pi agent execution failed" });
      }).finally(() => { running = false; });
    } catch { socket.close(1002, "invalid protocol"); }
  });
  socket.on("close", () => { peer.close(); pool.close(peer); });
  socket.on("error", () => { peer.close(); pool.close(peer); });
});
// A run is intentionally serialized per connection; the bounded pool supports
// concurrent task sessions across independent Python workers.
const timer = setInterval(() => pool.sweep(), 1000).unref();
http.listen(Number(process.env.PORT || 8091), "0.0.0.0");
for (const event of ["SIGTERM", "SIGINT"]) process.on(event, () => {
  clearInterval(timer); pool.dispose(); for (const ws of wss.clients) ws.close();
  wss.close(); http.close();
});
