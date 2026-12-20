import test from "node:test";
import assert from "node:assert/strict";
import { governanceHomeHtml, shadowCandidatesHtml } from "../core/gov-overview.js";
const ev=(type,detail)=>({type,payload:{detail}});
const valid=(events)=>({verification:"kernel",chain_intact:true,events});
test("home gives natural-language actions without exposing slash commands or implying research readiness",()=>{
 const h=governanceHomeHtml({crew:"CREW",recent:"RECENT"});
 for(const x of ["CREW","RECENT","data-gov-fill=\"帮我审计这个目标： \"","data-gov-fill=\"帮我复核最近一次审计\"","data-gov-fill=\"帮我分析最近一次审计的发现\"","尚未接入"])assert.ok(h.includes(x));
 assert.ok(!h.includes("data-gov-hunt"));
 assert.doesNotMatch(h, /data-gov-fill="\//);
 assert.doesNotMatch(h, /\/挖洞|\/判断|\/链/);
});
test("unavailable or weak chain cannot display a zero count",()=>{
 for(const c of [null,{chain_intact:true,verification:"none",events:[]},{...valid([ev("task_created",{})]),chain_intact:false},{...valid([ev("task_created",{})]),verification:"link-only"}]){
  assert.match(shadowCandidatesHtml(c),/无法确认/);
  assert.doesNotMatch(shadowCandidatesHtml(c),/0 条/);
 }
});
test("only model shadow candidates shown, escaped; promotion not repair",()=>{
 const h=shadowCandidatesHtml(valid([
 ev("candidate_proposed",{candidate_id:"C-1",actor:"host",hypothesis:"RULE"}),
 ev("candidate_proposed",{candidate_id:"C-2",actor:"model-shadow",hypothesis:"<script>alert(1)</script>",evidence_refs:["E-1"],verification_plan:"check",severity_guess:"high"}),
 ev("semantic_reproduction_result",{candidate_id:"C-2",status:"REPRODUCED"}),
 ev("finding_promoted",{candidate_id:"C-2",finding_id:"F-1"})]));
 assert.match(h,/1 条历史记录/);assert.match(h,/已晋升/);assert.match(h,/非正式裁决/);
 assert.doesNotMatch(h,/<script>|RULE|C-1/);assert.match(h,/&lt;script&gt;/);
});
test("empty ledger means no recorded hypotheses, not safe",()=>{
 assert.match(shadowCandidatesHtml(valid([ev("task_created",{})])),/不代表目标不存在问题/);
});
