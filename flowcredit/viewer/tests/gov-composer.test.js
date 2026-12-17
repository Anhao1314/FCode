import test from "node:test";
import assert from "node:assert/strict";
import {COMMANDS,commandMatches,commandDraft,commandCheck,commandMenuHtml} from "../core/gov-composer.js";
import {GOV_COMMANDS} from "../core/slash-scope.js";
test("picker exposes only implemented governance commands",()=>{
 assert.deepEqual(new Set(COMMANDS.map(c=>c.cmd)),new Set(GOV_COMMANDS));
 assert.equal(commandMatches("/").length,6);
 assert.equal(commandMatches("/链")[0].cmd,"/链");
 assert.equal(commandMatches("/链 abc").length,0);
 assert.equal(commandMatches("/remember").length,0);
});
test("selection only constructs a draft, argument required before submit",()=>{
 const c=COMMANDS.find(c=>c.cmd==="/挖洞");
 assert.equal(commandDraft(c),"/挖洞 ");
 assert.equal(commandCheck(commandDraft(c)).ok,false);
 assert.equal(commandCheck("/挖洞 /tmp/My Repo").ok,true);
 assert.equal(commandCheck("/判断 something").ok,false);
 assert.equal(commandCheck("/判断").ok,true);
 assert.equal(commandCheck("自然语言").ok,false);
});
test("menu escapes input and exposes selection",()=>{
 const html=commandMenuHtml([{cmd:"/<script>",title:"<b>",hint:"<&"}],0);
 assert.match(html,/aria-selected="true"/);
 assert.doesNotMatch(html,/<script>/);
});
