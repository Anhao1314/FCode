import test from "node:test";
import assert from "node:assert/strict";
import {integrityState} from "../core/gov-integrity.js";
import {chainCardHtml} from "../core/gov-cards.js";
import {renderChain} from "../audit/audit-view.js";
const events=[{sequence:1,type:"task_created",payload:{},hash:"abc"}];
test("chain projections agree on unknown, weak, empty and verified evidence",()=>{
 for(const c of [null,{chain_intact:true,events},{chain_intact:true,verification:"kernel",events:[]},{chain_intact:true,verification:"link-only",events}]){
  assert.equal(integrityState(c).tone,"dim");
  assert.doesNotMatch(chainCardHtml("d",c),/🔗 链完整/);
  if(c)assert.doesNotMatch(renderChain(c),/at-ok/);
 }
 const strong={chain_intact:true,verification:"kernel",events};
 assert.equal(integrityState(strong).tone,"ok");
 assert.match(chainCardHtml("d",strong),/链完整/);
 assert.match(renderChain(strong),/at-ok/);
});
test("tamper remains visible even without readable events",()=>{
 const c={chain_intact:false,verification:"kernel",tamper:"hash mismatch",events:[]};
 assert.equal(integrityState(c).tone,"bad");
 assert.match(renderChain(c),/hash mismatch/);
});
