import test from "node:test";
import assert from "node:assert/strict";
import { reasoningParts } from "../core/conversation.js";
import { applyChatEvent } from "../core/chat-streams.js";
import { chatLivePhase } from "../core/chat-live.js";
import { chatMessageHtml } from "../core/chat-view.js";
import { govChatEntryHtml } from "../core/gov-chat-view.js";
import { runMirrorHtml, mirrorFrom } from "../core/run-card.js";

const tool = {type:"tool",name:"write_file",call_id:"w",status:"ok",reasoning_end:2};
const message = {id:"m",role:"assistant",status:"ok",reasoning:"查🔎核实",blocks:[tool,{type:"text",text:"回复"}]};

test("Unicode boundaries preserve multi-round order on both surfaces", () => {
  assert.deepEqual([...reasoningParts(message)], [[0,"查🔎"],[1,"核实"]]);
  for(const render of [chatMessageHtml,govChatEntryHtml]){
    const html=render(message);
    assert.ok(html.indexOf("查🔎") < html.indexOf("data-tool-call"));
    assert.ok(html.indexOf("data-tool-call") < html.indexOf("核实"));
    assert.ok(html.indexOf("核实") < html.indexOf("回复"));
  }
});

test("older records do not get invented per-tool boundaries", () => {
  const old={...message,blocks:[{...tool,reasoning_end:undefined}]};
  assert.deepEqual([...reasoningParts(old)],[[0,message.reasoning]]);
  assert.doesNotMatch(chatMessageHtml({...message,reasoning:""}),/chat-reasoning/);
});

test("tool to reasoning to text and quota release use real events", () => {
  const a={status:"streaming"};
  for (const [e,expected] of [
    [{type:"wait",seconds:10},"quota"],
    [{type:"reasoning",text:"查🔎"},"reasoning"],
    [{...tool,type:"tool_call"},"tool"],
    [{type:"tool_result",call_id:"w",status:"ok"},"waiting"],
    [{type:"reasoning",text:"核实"},"reasoning"],
    [{type:"delta",text:"回复"},"output"],
  ]) {
    applyChatEvent({},a,e);
    assert.equal(chatLivePhase(a),expected);
  }
});

test("unknown results and aborted approvals must never look successful", () => {
  const a={id:"m",role:"assistant",status:"streaming"};
  applyChatEvent({},a,{...tool,type:"tool_call"});
  applyChatEvent({},a,{type:"tool_result",call_id:"w"});
  assert.equal(a.blocks[0].status,"unknown");
  const html=chatMessageHtml({...message,status:"cancelled",blocks:[{...tool,status:"awaiting"}]});
  assert.doesNotMatch(html,/data-tool-allow|正在调用|已完成/);
  assert.match(html,/状态未知/);
});

test("command error remains visible and previews are escaped", () => {
  const failed={...tool,name:"run_command",result:{exit_code:3,stderr:"<img onerror=x>"}};
  const html=chatMessageHtml({...message,blocks:[failed,message.blocks[1]]});
  assert.match(html,/fc-chain"[^>]* open/);
  assert.match(html,/退出码 3/);
  assert.doesNotMatch(html,/<img onerror/);
});

test("file receipts deduplicate successful writes without granting validation", () => {
  const result={path:'x"><svg>.md',bytes:41};
  const html=chatMessageHtml({...message,blocks:[{...tool,result},{...tool,result,call_id:"w2"},
    {...tool,call_id:"w3",status:"error",result:{path:"not-written"}},
    {...tool,call_id:"w4",result:{path:"unchanged",changed:false}}]});
  assert.equal(html.match(/data-path-copy=/g)?.length,1);
  assert.match(html,/尚未独立验收/);
  assert.doesNotMatch(html,/<svg>|data-artifact-run/);
});

test("run mirror offers bounded history and keeps the last three rows", () => {
  const rounds=Array.from({length:102},(_,i)=>({index:i+1,observation:{tool:"read_file",result:{}}}));
  const mirror=mirrorFrom({rounds});
  assert.equal(mirror.rows.length,3);
  assert.equal(mirror.previousRows.length,93);
  const html=runMirrorHtml({id:"m"},mirror);
  assert.match(html,/data-previous-rounds/);
  assert.match(html,/最近 96 轮/);
  assert.match(html,/#102/);
});
