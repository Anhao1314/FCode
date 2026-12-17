import test from "node:test";
import assert from "node:assert/strict";
import {runActivityHtml,evidenceActivityHtml} from "../core/gov-activity.js";
test("queue, pending and unknown do not pretend to execute",()=>{
 for(const status of ["pending","queued","unknown","rejected"]){
  const h=runActivityHtml({status});
  assert.doesNotMatch(h,/gov-activity-state active/);
  assert.doesNotMatch(h,/思考中|0<\/b> 登记发现/);
 }
 assert.match(runActivityHtml({status:"running"}),/gov-activity-state active/);
 assert.doesNotMatch(runActivityHtml({status:"running",poll_stale:true}),/gov-activity-state active/);
 assert.match(runActivityHtml({status:"running",poll_stale:true}),/上次记录/);
});
test("missing counts stay unknown and registered findings are not safety",()=>{
 assert.match(runActivityHtml({status:"done"}),/未记录/);
 assert.match(runActivityHtml({status:"done",findings:0,evidence:0}),/0<\/b> 登记发现/);
 assert.match(runActivityHtml({status:"done",findings:0}),/不等于确认目标安全/);
 assert.match(runActivityHtml({status:"done",error:"<script>"}),/&lt;script&gt;/);
});
test("only kernel-verified event history exposes actual tool names",()=>{
 const events=[{type:"tool_succeeded",sequence:2,payload:{detail:{tool:"read_file"}}}];
 for(const chain of [{verification:"link-only",chain_intact:true,events},{verification:"kernel",chain_intact:false,events},{verification:"none",chain_intact:true,events:[]}]){
  assert.match(evidenceActivityHtml(chain),/无法确认/);
  assert.doesNotMatch(evidenceActivityHtml(chain),/read_file/);
 }
 const h=evidenceActivityHtml({verification:"kernel",chain_intact:true,events});
 assert.match(h,/read_file/);assert.match(h,/非实时流/);
 assert.match(evidenceActivityHtml(null,"error"),/未确认/);
});
test("unknown roles and prototype-like keys do not break rendering",()=>{
 assert.match(runActivityHtml({status:"__proto__"},"constructor"),/状态未确认/);
 const h=evidenceActivityHtml({verification:"kernel",chain_intact:true,events:[{type:"<script>"}]});
 assert.match(h,/&lt;script&gt;/);
});
