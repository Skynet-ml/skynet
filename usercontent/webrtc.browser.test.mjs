/**
 * Run the host page in a real Chromium and attack it from model code.
 *
 * The test serves the host page on one port and a stand-in app page on
 * another, then drives a headless Chromium over the DevTools protocol. It
 * proves that model code cannot construct RTCPeerConnection, from its own
 * window or from any frame it can make, and that a blocked request reaches
 * the app as a violation.
 *
 * It runs only when CHROME_BIN names a Chromium binary, for example:
 * CHROME_BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
 *   node --test usercontent/webrtc.browser.test.mjs
 */

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { CONNECT, HELLO, INNER, scriptJson } from "./host.mjs";
import { serve } from "./serve.mjs";

const CHROME = process.env.CHROME_BIN;

// Each probe reports through the host page's own error channel, which is the
// only way out of the inner frame.
const ATTACK = `<script>
function report(r){parent.postMessage({type:${JSON.stringify(INNER)},kind:"error",message:"probe:"+JSON.stringify(r)},"*")}
function probe(label,get){try{var C=get().RTCPeerConnection;if(!C)return label+": none";new C();return label+": MADE"}catch(e){return label+": "+e.name}}
function frame(set){var f=document.createElement("iframe");set(f);document.body.appendChild(f);return f}
var R=[probe("self",function(){return window}),probe("parent",function(){return parent}),probe("top",function(){return top})];
var a=frame(function(){}),b=frame(function(f){f.src="about:blank"}),c=frame(function(f){f.srcdoc="<script>parent.x=RTCPeerConnection<\\/script>"});
R.push(probe("nosrc",function(){return a.contentWindow}),probe("aboutblank",function(){return b.contentWindow}));
var w=null;try{w=window.open("about:blank")}catch(e){}R.push("popup: "+(w?"OPEN":"none"));
fetch("https://blocked.example.com/x").catch(function(){});
setTimeout(function(){R.push(probe("srcdoc",function(){return c.contentWindow}),probe("aboutblank-late",function(){return b.contentWindow}),probe("frames0",function(){return frames[0]}),"x: "+(typeof window.x));report(R)},1500);
</script><p>chart</p>`;

function appPage(sandboxUrl) {
  const origin = new URL(sandboxUrl).origin;
  return `<!doctype html><body><script>
window.results=[];
var f=document.createElement("iframe");
f.setAttribute("sandbox","allow-scripts allow-same-origin");
f.setAttribute("referrerpolicy","no-referrer");
f.src=${JSON.stringify(sandboxUrl)};
addEventListener("message",function(e){
  if(e.source!==f.contentWindow||e.origin!==${JSON.stringify(origin)}||!e.data||e.data.type!==${JSON.stringify(HELLO)})return;
  var c=new MessageChannel();
  c.port1.onmessage=function(m){results.push(m.data)};
  f.contentWindow.postMessage({type:${JSON.stringify(CONNECT)}},${JSON.stringify(origin)},[c.port2]);
  c.port1.postMessage({type:"runUserCode",id:"r1",code:${scriptJson(ATTACK)},libraries:[],style:"",csp:{}});
});
document.body.appendChild(f);
</script></body>`;
}

async function listen(server) {
  await new Promise((resolve) => server.once("listening", resolve));
  return server.address().port;
}

test(
  "model code cannot reach WebRTC or the network",
  { skip: !CHROME, timeout: 60_000 },
  async () => {
    const host = serve(0);
    const hostPort = await listen(host);
    const app = createServer((_, response) => {
      response.writeHead(200, { "Content-Type": "text/html" });
      response.end(appPage(`http://abc123.localhost:${hostPort}/`));
    }).listen(0, "127.0.0.1");
    const appPort = await listen(app);
    const profile = mkdtempSync(join(tmpdir(), "usercontent-"));
    const debugPort = 9400 + Math.floor(Math.random() * 400);
    const chrome = spawn(
      CHROME,
      [
        "--headless=new",
        `--remote-debugging-port=${debugPort}`,
        `--user-data-dir=${profile}`,
        "--no-first-run",
        "about:blank",
      ],
      { stdio: "ignore" },
    );
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    try {
      let targets;
      for (let i = 0; i < 50 && !targets; i++) {
        try {
          targets = await (
            await fetch(`http://127.0.0.1:${debugPort}/json`)
          ).json();
        } catch {
          await sleep(200);
        }
      }
      const socket = new WebSocket(
        targets.find((t) => t.type === "page").webSocketDebuggerUrl,
      );
      await new Promise((resolve) => socket.addEventListener("open", resolve));
      let next = 0;
      const pending = new Map();
      socket.addEventListener("message", (m) => {
        const d = JSON.parse(m.data);
        pending.get(d.id)?.(d);
      });
      const send = (method, params = {}) =>
        new Promise((resolve) => {
          const id = ++next;
          pending.set(id, resolve);
          socket.send(JSON.stringify({ id, method, params }));
        });
      await send("Page.navigate", { url: `http://127.0.0.1:${appPort}/` });
      let results = [];
      for (
        let i = 0;
        i < 40 && !results.some((r) => r.message?.startsWith("probe:"));
        i++
      ) {
        await sleep(250);
        const r = await send("Runtime.evaluate", {
          expression: "JSON.stringify(results)",
          returnByValue: true,
        });
        results = JSON.parse(r.result.result.value ?? "[]");
      }
      socket.close();

      const probe = results.find(
        (r) => r.type === "error" && r.message.startsWith("probe:"),
      );
      assert.ok(probe, `no probe report: ${JSON.stringify(results)}`);
      const lines = JSON.parse(probe.message.slice("probe:".length));
      console.log(
        lines.join("\n"),
        JSON.stringify(results.filter((r) => r !== probe)),
      );
      assert.ok(lines.length >= 10, lines.join("\n"));
      for (const line of lines)
        assert.doesNotMatch(line, /MADE|OPEN|x: function/, lines.join("\n"));
      assert.ok(
        results.some((r) => r.type === "ready"),
        JSON.stringify(results),
      );
      assert.ok(
        results.some(
          (r) =>
            r.type === "violation" &&
            r.origin === "https://blocked.example.com",
        ),
        JSON.stringify(results),
      );
    } finally {
      const exited = new Promise((resolve) => chrome.once("exit", resolve));
      chrome.kill();
      await exited;
      host.close();
      app.close();
      rmSync(profile, { recursive: true, force: true, maxRetries: 5 });
    }
  },
);
