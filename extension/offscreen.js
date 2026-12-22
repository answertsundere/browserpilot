// 0.9.0 Offscreen 常驻保活：文档本身不做业务，只维持一条到 SW 的端口并每 20s 发一次 ping（SW 侧收到消息即刷新空闲计时）。
let port = null;

function connect() {
  try {
    port = chrome.runtime.connect({ name: "keepalive-offscreen" });
  } catch (_) {
    port = null;
  }
  if (port) {
    port.onDisconnect.addListener(() => { port = null; setTimeout(connect, 2000); });
  } else {
    setTimeout(connect, 2000);
  }
}

connect();
setInterval(() => {
  if (!port) return;
  try { port.postMessage({ ping: Date.now() }); } catch (_) {}
}, 20000);
