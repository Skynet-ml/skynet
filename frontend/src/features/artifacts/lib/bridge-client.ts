/**
 * The bridge's client: an inline script for the artifact's frame (SKY-1049).
 * It gives the artifact's code `window.skynet.data`,
 * `window.skynet.storage`, `window.skynet.model` (SKY-1050) and
 * `window.skynet.connectors` (SKY-1052) and `window.skynet.jobs` (SKY-1053). Each call posts one request to the parent with the
 * document's token and waits for the answer with the same id. The script
 * holds no credential and no API address; the host makes every request.
 */

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { BRIDGE_REQUEST, BRIDGE_RESPONSE } from "./bridge-protocol.ts";

// A call that gets no answer in this time fails, so the artifact does not wait forever.
const TIMEOUT_MS = 30_000;
// A connector call can wait while the user answers the grant question in the chat.
const CONNECTOR_TIMEOUT_MS = 600_000;

/**
 * Build the client script for one frame document.
 *
 * Args:
 *   tokenJson: The document's token, as JSON that is safe in an inline script.
 *
 * Returns:
 *   A `<script>` tag that defines `window.skynet`. A failed call rejects
 *   with an Error whose `code` is the bridge's error code.
 */
export function bridgeClient(tokenJson: string): string {
  const req = JSON.stringify(BRIDGE_REQUEST);
  const res = JSON.stringify(BRIDGE_RESPONSE);
  // Like the error hook, the client keeps `parent` before the artifact's code runs, and its
  // script removes itself, so the token lives only in the closure: the artifact cannot read
  // it from the page or catch it with a parent of its own (SKY-1048). The token is a
  // variable, not a literal in a function, and the client keeps the globals it calls, so
  // an artifact that replaces Promise or setTimeout gets no source with the token in it.
  return (
    `<script>(function(){"use strict";var P=parent,T=${tokenJson},R=Promise,ST=setTimeout,CT=clearTimeout,` +
    `S=document.currentScript,n=0,wait={};if(S)S.remove();` +
    `addEventListener("message",function(e){var d=e.data;` +
    `if(e.source!==P||!d||d.type!==${res}||!wait[d.id])return;` +
    `var w=wait[d.id];delete wait[d.id];CT(w.t);` +
    `if(d.ok){w.ok(d.result)}else{var x=new Error(d.error&&d.error.code||"failed");` +
    `x.code=x.message;x.detail=d.error;w.no(x)}});` +
    `function call(m,p,w){return new R(function(ok,no){var id="c"+(++n);` +
    `var t=ST(function(){delete wait[id];var x=new Error("timeout");x.code="timeout";no(x)},w||${TIMEOUT_MS});` +
    `wait[id]={ok:ok,no:no,t:t};P.postMessage({type:${req},token:T,id:id,method:m,params:p||{}},"*")})}` +
    `window.skynet=Object.freeze({` +
    `data:Object.freeze({read:function(o){return call("data.read",o)},writeColumns:function(rows){return call("data.write_columns",{rows:rows})}}),` +
    `storage:Object.freeze({get:function(k){return call("storage.get",{key:k})},set:function(k,v){return call("storage.set",{key:k,value:v})}}),` +
    `model:Object.freeze({call:function(o){return call("model.call",o)},estimate:function(o){return call("model.estimate",o)}}),` +
    `connectors:Object.freeze({call:function(o){return call("connectors.call",o,${CONNECTOR_TIMEOUT_MS})}}),` +
    `jobs:Object.freeze({start:function(o){return call("jobs.start",o,${CONNECTOR_TIMEOUT_MS})},stop:function(id){return call("jobs.stop",{job_id:id})},list:function(){return call("jobs.list")}})` +
    `});})()</script>`
  );
}
