/* Command selection is not execution. No model/network authority here. */
import { esc } from "./format.js";
export const COMMANDS = [
  {cmd:"/挖洞",title:"发现问题",hint:"对授权目标执行确定性审计",argument:"目标路径"},
  {cmd:"/判断",title:"审查发现",hint:"查看操作员判断与处置记录"},
  {cmd:"/链",title:"验证证据",hint:"复核指定审计的事件链",argument:"审计 ID"},
  {cmd:"/audit",title:"审计（别名）",hint:"与 /挖洞 相同",argument:"目标路径"},
  {cmd:"/help",title:"帮助",hint:"查看操作说明"},
  {cmd:"/clear",title:"清空草稿",hint:"仅清空当前输入"}
];
export function commandMatches(value, force=false) {
  const text=String(value||"");
  if(!force && (!text.startsWith("/") || /\s/.test(text)))return [];
  const q=force?"":text.slice(1).toLowerCase();
  return COMMANDS.filter(c=>[c.cmd.slice(1),c.title,c.hint].some(x=>x.toLowerCase().includes(q)));
}
export function commandDraft(c) { return c.cmd+(c.argument?" ":""); }
export function commandCheck(value) {
  const text=String(value||"").trim();
  if(!text)return {ok:false,hint:"选择命令或输入 /"};
  const [word,...rest]=text.split(/\s+/);
  const c=COMMANDS.find(c=>c.cmd===word);
  if(!c)return {ok:false,hint:"治理台当前仅支持命令，输入 / 查看可用操作"};
  if(c.argument&&!rest.length)return {ok:false,hint:"请输入"+c.argument};
  if(!c.argument&&rest.length)return {ok:false,hint:c.cmd+" 不接受参数"};
  return {ok:true,hint:c.title+" · 按 Enter 发送"};
}
/* 治理对话框以自然语言为默认入口：
   模型根据意图自动判断角色/动作并给出提案，发起前由操作员确认。
   旧「/」命令仅作隐藏兼容路径（不展示按钮与菜单），不再要求用户使用。 */
export const GOV_CHAT_HINT="按 Enter 发送 · 模型按意图自动选择角色与动作，发起前由你确认";
export const GOV_EMPTY_HINT="直接描述你想治理什么，例如：帮我审计 https://example.org/demo";
export function govComposerCheck(value) {
  const text=String(value||"").trim();
  if(!text)return {ok:false,hint:GOV_EMPTY_HINT,mode:"empty"};
  if(text.startsWith("/"))return {...commandCheck(text),mode:"command"};
  return {ok:true,hint:GOV_CHAT_HINT,mode:"chat"};
}
export function commandMenuHtml(items,index) {
  return '<div class="gov-picker-heading">治理命令 <span>↑↓ 选择 · Enter 填入</span></div>'+
    items.map((c,i)=>'<button type="button" role="option" id="gov-command-'+i+'" aria-selected="'+(i===index)+'" class="gov-picker-row'+(i===index?' active':'')+'" data-gov-command="'+esc(c.cmd)+'"><span class="gov-picker-name"><b>'+esc(c.title)+'</b><code>'+esc(c.cmd)+'</code></span><span>'+esc(c.hint)+'</span></button>').join("");
}
