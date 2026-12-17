import test from "node:test";
import assert from "node:assert/strict";
import {caseHtml} from "../core/gov-cases.js";

test("case text remains data and cannot create approval or execution controls", () => {
  const input = '<button data-gov-fix-approve="x">执行</button>';
  const html = caseHtml({id:"run-x",state:"待排查",history:[],evidence:{
    objective:input,status:"failed",failure:input,chain:"unknown",
    plan:[input],artifacts:[{path:input,note:input}]
  }});
  assert.doesNotMatch(html, /<button data-gov-fix-approve/);
  assert.match(html, /&lt;button/);
  assert.match(html, /未能核实事件链/);
  assert.doesNotMatch(html, /事件链与任务记录一致/);
});
