/* Render only server-reported facts. A run status is not model reasoning. */
import {esc,num} from "./format.js";
const roles={auditor:["审计员","确定性审计"],verifier:["复核员","证据复核"],analyst:["分析员","分析任务"]};
const states={pending:"待批准",queued:"排队",running:"执行中",done:"完成",failed:"失败",rejected:"已拒绝"};
const label=(obj,key,fallback)=>Object.hasOwn(obj,key)?obj[key]:fallback;
const count=v=>Number.isSafeInteger(v)&&v>=0?num(v):"未记录";
export function runActivityHtml(run, role="auditor") {
 const [name,kind]=label(roles,role,["治理任务","执行类型未知"]);
 const status=label(states,run.status,"状态未确认");
 const active=run.status==="running"&&!run.poll_stale;
 const t=run.triage_status;
 const lines=[];
 if(run.started_at)lines.push(["任务记录",run.started_at]);
 if(run.job_id)lines.push(["关联审计作业",run.job_id]);
 if(run.finished_at)lines.push(["结束记录",run.finished_at]);
 if(run.audit_id)lines.push(["审计包",run.audit_id]);
 if(t)lines.push(["后续分析",label({pending:"待完成",done:"已记录（仅提议）",error:"失败"},t,"状态未确认")]);
 return '<section class="gov-run-activity" aria-label="运行活动">'+
 '<div class="gov-activity-heading"><span class="gov-role-glyph" data-doodle="'+(role==="verifier"?"shield-check":role==="analyst"?"clipboard-list":"search")+'" aria-hidden="true"></span><b>'+name+'</b><span>'+kind+'</span><span class="gov-activity-state'+(active?' active':'')+'">'+esc(status)+(run.poll_stale?' · 上次记录':'')+'</span></div>'+
 (!run.poll_stale&&run.status==="running"?'<p class="gov-activity-note">正在执行已提交的任务。</p>':'')+
 (!run.poll_stale&&run.status==="queued"?'<p class="gov-activity-note">等待执行，尚未开始。</p>':'')+
 (run.status==="rejected"?'<p class="gov-activity-note">操作员拒绝执行</p>':'')+
 (run.poll_stale?'<p class="gov-activity-note">暂未获取最新状态；不代表任务仍在执行。</p>':'')+
 (run.status==="done"&&role==="auditor"?'<div class="gov-activity-results"><span><b>'+count(run.findings)+'</b> 登记发现</span><span><b>'+count(run.evidence)+'</b> 证据记录</span></div><p class="gov-activity-note">完成审计不等于确认目标安全。</p>':'')+
 (run.error?'<p class="gov-activity-error">'+esc(String(run.error).slice(0,300))+'</p>':'')+
 '<details class="gov-activity-details" data-activity-key="'+esc(run.run_id||run.job_id||"")+'"><summary>运行记录 <span>'+lines.length+' 项</span></summary>'+
 (lines.length?'<dl>'+lines.map(([k,v])=>'<div><dt>'+k+'</dt><dd>'+esc(v)+'</dd></div>').join("")+'</dl>':'<p class="gov-activity-note">尚无更多运行记录。</p>')+
 '<p class="gov-activity-note">来源：治理运行记录。当前未提供实时工具调用或模型推理流。</p></details></section>';
}
export function evidenceActivityHtml(chain,state="idle") {
 if(state==="loading")return '<p class="gov-activity-note" role="status">正在读取审计事件…</p>';
 if(state==="error")return '<p class="gov-activity-note">事件读取失败，未确认完整性。</p>';
 if(!chain)return '';
 if(chain.verification!=="kernel"||chain.chain_intact!==true||!Array.isArray(chain.events)||!chain.events.length)
  return '<p class="gov-activity-note">缺少完整内核校验事件链，无法确认活动证据。</p>';
 const names={task_created:"建立审计会话",candidate_proposed:"登记候选",finding_promoted:"晋升发现",candidate_pruned:"剪枝候选",promotion_refused:"拒绝晋升",tool_succeeded:"工具执行成功",tool_failed:"工具执行失败",semantic_reproduction_result:"复现裁决",semantic_repair_evaluated:"修复验收"};
 const tail=chain.events.slice(-12);
 return '<div class="gov-evidence-events"><p class="gov-activity-note">内核已校验 · '+num(chain.events.length)+' 条历史事件 · 最近 '+tail.length+' 条（非实时流）</p><ol>'+
 tail.map(e=>{const d=e?.payload?.detail||{};const type=String(e.type||"unknown");const tool=(type==="tool_succeeded"||type==="tool_failed")&&typeof d.tool==="string"?d.tool:"";return '<li><span class="gov-event-dot"></span><span><b>'+esc(label(names,type,type))+'</b>'+(tool?'<code>'+esc(tool)+'</code>':'')+'</span><small>#'+esc(e.sequence??"—")+'</small></li>';}).join("")+'</ol></div>';
}
