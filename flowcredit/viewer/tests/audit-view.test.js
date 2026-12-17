import test from "node:test";
import assert from "node:assert/strict";

import {
  actorBadge, capabilityChips, createAuditSurface, findingEvidenceHtml, groupFindings, mapOutcome, outcomeBadge,
  renderAuthorization, renderBundle, renderBundles, renderChain, renderGoDeps, renderEntitlementDiff, renderSidecarDetail, renderReaEvidence, renderReaFacts, renderRegression, renderSpecGap,
  renderUncovered, renderCoverage, renderExternalTools, summarizeBundle,
} from "../audit/audit-view.js";

test("四值结果各有唯一的 UI 语气,未知值不猜测", () => {
  assert.equal(mapOutcome("finding").tone, "ok");
  assert.equal(mapOutcome("not_reproduced").tone, "dim");
  assert.equal(mapOutcome("invalid_poc").tone, "bad");
  assert.equal(mapOutcome("not_vulnerable_under_scope").tone, "dim");
  assert.equal(mapOutcome("dismissed").label, "dismissed", "未冻结的值原样显示,不美化");
  assert.equal(mapOutcome(undefined).label, "未知");
});

test("发现按根因归并,空账本给出空数组", () => {
  const groups = groupFindings([
    { finding_id: "F-1", root_cause_group: "approval-memory" },
    { finding_id: "F-2", root_cause_group: "approval-memory" },
    { finding_id: "F-3", root_cause_group: "plaintext-secret" },
  ]);
  assert.deepEqual(groups.map((g) => g.group), ["approval-memory", "plaintext-secret"]);
  assert.equal(groups[0].items.length, 2);
  assert.deepEqual(groupFindings([]), []);
});

test("UI 不显示强于证据的状态:candidate 行永远不是 ok 徽章", () => {
  for (const outcome of ["not_reproduced", "invalid_poc", "not_vulnerable_under_scope"]) {
    const badge = outcomeBadge(outcome);
    assert.ok(!badge.includes("at-ok"), `${outcome} 不得渲染为已验证`);
  }
  assert.ok(outcomeBadge("finding").includes("at-ok"));
});

test("esc 纪律:标题与值中的 HTML 元字符被转义", () => {
  const html = renderBundle(
    {
      audit_id: 'x" onload="alert(1)',
      target: { identity: "<script>alert(2)</script>", manifest_sha256: "a".repeat(64) },
      findings: [], poc_evidence_refs: [], toolchain: {},
    },
    [],
  );
  assert.ok(!html.includes("<script>alert(2)"), "target 身份必须被转义");
  assert.ok(!html.includes('onload="alert(1)"'), "audit_id 必须被转义");
});

test("能力清单:未授予的能力带 deny 样式", () => {
  const chips = capabilityChips([
    { kind: "filesystem_write", scope: "temp", granted: true },
    { kind: "network", scope: "none", granted: false },
  ]);
  assert.ok(chips.includes("at-cap-deny"), "未授予能力必须有 deny 视觉");
  assert.ok(!chips.includes("<script"));
});

test("bundle 摘要:manifest 只露出前 16 位", () => {
  const sum = summarizeBundle({
    audit_id: "a", target: { identity: "t", manifest_sha256: "f".repeat(64) },
    findings: [{}], poc_evidence_refs: ["1", "2"], toolchain: { ruleset_version: 3 },
  });
  assert.equal(sum.manifest, "f".repeat(16) + "…");
  assert.equal(sum.findings, 1);
  assert.equal(sum.evidence, 2);
  assert.equal(sum.ruleset, 3);
});

test("actor 徽章:已知角色着色,未知角色回落 operator 且转义", () => {
  assert.ok(actorBadge("host").includes("at-actor-host"));
  assert.ok(actorBadge("triage·shadow").includes("at-actor-operator"), "未知角色安全回落");
  assert.ok(!actorBadge('<img>').includes("<img"));
});

test("REA 摘要:artifact、版本、证据数与未覆盖面来自 bundle", () => {
  const sum = summarizeBundle({
    audit_id: "a",
    target: { identity: "t", manifest_sha256: "f".repeat(64), artifact_sha256: "e".repeat(64) },
    findings: [], poc_evidence_refs: [],
    rea_evidence_refs: [{ evidence_id: "ev_a" }],
    toolchain: { ruleset_version: 3, rea: { version: "6.8.0" } },
    uncovered_surfaces: [{ surface: "dynamic", reason: "static only" }],
  });
  assert.equal(sum.artifact, "e".repeat(16) + "…");
  assert.equal(sum.reaVersion, "6.8.0");
  assert.equal(sum.reaEvidence, 1);
  assert.equal(sum.uncovered, 1);
});

test("REA 证据面板:链接按 bundle 的相对路径生成并转义", () => {
  const html = renderReaEvidence({
    rea_evidence_refs: [{
      evidence_id: "ev_" + "a".repeat(64),
      operation: "inspect_go_binary",
      path: "rea-evidence/inspect_go_binary.json",
    }],
  }, 'audit"dir');
  assert.ok(html.includes("inspect_go_binary"));
  assert.ok(html.includes("/api/audit/rea/audit%22dir/inspect_go_binary.json"));
  assert.ok(!html.includes('audit"dir'));
});

test("REA 事实:列出未声明 entitlement,且不把声明外内容当已证明", () => {
  const html = renderReaFacts({
    target: { artifact_sha256: "e".repeat(64) },
    operations: {
      inspect_go_binary: {
        evidence_id: "ev_a",
        facts: { go_version: "go1.26.10", module: { path: "example/app" },
                 dependencies: [{}, {}] },
      },
    },
    host: {
      entitlements: ["audio-input", "disable-library-validation"],
      declared_features: ["audio-input"],
    },
  });
  assert.ok(html.includes("go1.26.10"));
  assert.ok(html.includes("2 deps"));
  assert.ok(html.includes("disable-library-validation"));
  assert.ok(html.includes("未声明 entitlement"));
  assert.ok(html.includes("audio-input"));
});

test("REA 事实:sidecar 摘要展示未授权 listener 与 secret 计数", () => {
  const html = renderReaFacts({
    target: { artifact_sha256: "e".repeat(64) },
    operations: {},
    host: {
      entitlements: [], declared_features: [],
      sidecars: [{
        name: "demo-bridge", source_files: 3, test_files: 2,
        listener_without_auth: [{ file: "bridge.ts", line: 1 }],
        secret_like: [], npm_install: [],
      }],
    },
  });
  assert.ok(html.includes("demo-bridge"));
  assert.ok(html.includes("3 source"));
  assert.ok(html.includes("未授权 listener 1"));
});

test("REA 事实:library validation 判定来自静态加载链事实", () => {
  const html = renderReaFacts({
    target: { artifact_sha256: "e".repeat(64) },
    operations: {},
    host: {
      entitlements: [], declared_features: [],
      library_validation: {
        status: "observed", entitlement_present: true, main_team_id: "TEAM",
        loaded_count: 22, system_count: 22, non_team_signed: [], unresolved: [],
        verdict: "no_static_justification",
      },
    },
  });
  assert.ok(html.includes("library validation"));
  assert.ok(html.includes("TEAM"));
  assert.ok(html.includes("静态加载链未发现必要性"));
});

test("未覆盖面:非空时逐条渲染,空时不生成区块", () => {
  assert.equal(renderUncovered({}), "");
  const html = renderUncovered({
    uncovered_surfaces: [{ surface: "sidecar", reason: "not collected" }],
  });
  assert.ok(html.includes("sidecar") && html.includes("not collected"));
});

test("授权卡:operator/scope/granted_at 和目标信息来自 bundle", () => {
  const html = renderAuthorization({
    authorization: { operator: "alice", scope: "static audit", granted_at: "2026-11-01T00:00:00Z",
                     time_window: "2026-11-01 → 2026-11-02" },
    target: { identity: "/tmp/app", version: "1.0.0",
              manifest_sha256: "a".repeat(64), artifact_sha256: "b".repeat(64),
              profile: "artifact" },
    toolchain: { ruleset_version: 6, replayer: "flowaudit.poc.replay/v1",
                 rea: { version: "6.8.0", facts_schema: "fcode.rea-facts/v1" } },
  });
  assert.ok(html.includes("alice"), "operator");
  assert.ok(html.includes("static audit"), "scope");
  assert.ok(html.includes("2026-11-01T00:00:00Z"), "granted_at");
  assert.ok(html.includes("2026-11-01 → 2026-11-02"), "time_window");
  assert.ok(html.includes("/tmp/app"), "target identity");
  assert.ok(html.includes("1.0.0"), "target version");
  assert.ok(html.includes("a".repeat(16) + "…"), "manifest short");
  assert.ok(html.includes("b".repeat(16) + "…"), "artifact short");
  assert.ok(html.includes("artifact"), "profile");
  assert.ok(html.includes("6.8.0"), "REA version");
  assert.ok(html.includes("v6"), "ruleset version");
  assert.ok(html.includes("授权与范围"), "section heading");
});

test("provenance chain:事件列表和链完整性状态", () => {
  const html = renderChain({
    chain_intact: true, verification: "kernel", count: 3,
    events: [
      { sequence: 1, type: "task_created", payload: { audit_id: "x" },
        prev_hash: null, hash: "a".repeat(64), at: "2026-11-01T00:00:00Z" },
      { sequence: 2, type: "candidate_proposed", payload: { candidate_id: "C-0001" },
        prev_hash: "a".repeat(64), hash: "b".repeat(64), at: "2026-11-01T00:00:01Z" },
      { sequence: 3, type: "finding_promoted", payload: { finding_id: "F-POC-0001" },
        prev_hash: "b".repeat(64), hash: "c".repeat(64), at: "2026-11-01T00:00:02Z" },
    ],
  });
  assert.ok(html.includes("task_created"), "event type");
  assert.ok(html.includes("finding_promoted"), "promoted event");
  assert.ok(html.includes("C-0001"), "candidate_id");
  assert.ok(html.includes("链完整"), "chain integrity badge");
  assert.ok(html.includes("3 events"), "event count");
});

test("provenance chain:断裂时显示警告", () => {
  const html = renderChain({
    chain_intact: false, count: 2,
    events: [
      { sequence: 1, type: "task_created", payload: {}, prev_hash: null, hash: "a".repeat(64), at: "" },
      { sequence: 2, type: "candidate_proposed", payload: {}, prev_hash: "WRONG", hash: "b".repeat(64), at: "" },
    ],
  });
  assert.ok(html.includes("链断裂"), "tamper warning");
});

test("spec-gap report:conforms 与 undetermined 判定", () => {
  const html = renderSpecGap({
    report_id: "spec-gap-demo",
    judgments: [
      { judgment_id: "SG-0001", subject: "workspace-write 下写 /tmp",
        verdict: "conforms", basis: { doc_refs: ["README.md:46"] } },
      { judgment_id: "SG-0002", subject: "session 归属校验",
        verdict: "undetermined",
        missing_spec: { question: "是否校验 session 归属？", searched_refs: ["docs/"], result: "未找到规范" } },
    ],
  });
  assert.ok(html.includes("SG-0001"), "judgment id");
  assert.ok(html.includes("conforms"), "conforms badge");
  assert.ok(html.includes("undetermined"), "undetermined badge");
  assert.ok(html.includes("workspace-write"), "subject");
  assert.ok(html.includes("1 conforms"), "conforms count");
  assert.ok(html.includes("1 undetermined"), "undetermined count");
});

test("spec-gap report:空报告不渲染", () => {
  assert.equal(renderSpecGap({ judgments: [] }), "");
  assert.equal(renderSpecGap(null), "");
});

test("Go 依赖表:展示依赖列表和 pre-release 标记", () => {
  const html = renderGoDeps({
    operations: { inspect_go_binary: { facts: { dependencies: [
      { path: "example/rc", version: "v1.0.0-rc1", prerelease: true },
      { path: "example/stable", version: "v1.2.3", prerelease: false },
    ]}}},
  });
  assert.ok(html.includes("example/rc"), "dep path");
  assert.ok(html.includes("pre-release"), "prerelease badge");
  assert.ok(html.includes("v1.2.3"), "stable version");
});

test("entitlements 对照表:undeclared 高亮", () => {
  const html = renderEntitlementDiff({
    host: { entitlements: ["audio", "library-validation"],
            declared_features: ["audio"] },
  });
  assert.ok(html.includes("audio"), "entitlement key");
  assert.ok(html.includes("undeclared"), "undeclared badge");
  assert.ok(html.includes(">declared<"), "declared badge");
});

test("sidecar 详情表:展示 flags", () => {
  const html = renderSidecarDetail({
    host: { sidecars: [
      { name: "demo-bridge", source_files: 3, test_files: 2, runtime_bundled: false,
        listener_without_auth: [{}], secret_like: [], npm_install: [], dangerous_calls: [] },
    ]},
  });
  assert.ok(html.includes("demo-bridge"), "sidecar name");
  assert.ok(html.includes("未授权 listener"), "unauth flag");
});

test("回归对比:known/new/verified-fixed/not-detected/unverified/regressed 六桶展示", () => {
  const html = renderRegression({
    prior_audit_id: "prior-001",
    known: [{ category: "AGI-07", root_cause_group: "entitlement" }],
    new: [{ category: "AGI-05", root_cause_group: "supply-chain" }],
    fixed: [{ category: "AGI-03", root_cause_group: "secret-leak" }],
    not_detected: [{ category: "VIBE-03", root_cause_group: "silent-catch" }],
    unverified: [{ category: "WEB-06", root_cause_group: "missing-security-headers" }],
    regressed: [{ category: "AGI-02", root_cause_group: "approval" }],
  });
  assert.ok(html.includes("known"), "known badge");
  assert.ok(html.includes("new"), "new badge");
  assert.ok(html.includes("已验收修复"), "verified-fixed label");
  assert.ok(html.includes("未再次检出"), "not-detected label");
  assert.ok(html.includes("unverified"), "unverified badge");
  assert.ok(html.includes("regressed"), "regressed badge");
  assert.ok(html.includes("prior-001"), "prior audit id");
  assert.ok(html.includes("entitlement"), "known finding detail");
  assert.ok(html.includes("missing-security-headers"), "unverified finding detail");
});

test("回归对比:只有 unverified 也要展示，不能误读成干净", () => {
  const html = renderRegression({
    unverified: [{ category: "WEB-06", root_cause_group: "missing-security-headers" }],
  });
  assert.ok(html.includes("unverified"));
  assert.ok(html.includes("1 项"));
});

test("覆盖摘要:执行的规则数与未执行原因都可见", () => {
  const html = renderCoverage({
    coverage: {
      rules: [
        { rule_id: "RULE-WEB06-001", status: "executed", candidates: 1 },
        { rule_id: "RULE-AGI02-001", status: "not_applicable", reason: "no files matched '**/*.py'" },
      ],
    },
  });
  assert.ok(html.includes("1/2 已执行"));
  assert.ok(html.includes("RULE-AGI02-001"));
  assert.ok(html.includes("not_applicable"));
  assert.ok(html.includes("no files matched"));
});

test("外部工具信号:执行/跳过/失败分明，且不冒充 finding", () => {
  const html = renderExternalTools({
    external_tools: [
      { tool: "retire", status: "executed", version: "6.1.1", findings_count: 0 },
      { tool: "gitleaks", status: "executed", version: "8.24.3", findings_count: 1,
        findings: [{ file: "app.js", rule: "generic-api-key" }] },
      { tool: "lighthouse", status: "skipped", reason: "not installed", findings_count: 0 },
    ],
  });
  assert.ok(html.includes("retire"));
  assert.ok(html.includes("gitleaks"));
  assert.ok(html.includes("lighthouse"));
  assert.ok(html.includes("skipped"));
  assert.ok(html.includes("not installed"));
  assert.ok(html.includes("不自动晋升为 finding"));
});

test("回归对比:有指纹的发现显示短指纹,便于跨审计对齐", () => {
  const html = renderRegression({
    prior_audit_id: "prior-001",
    known: [{ category: "AGI-02", root_cause_group: "approval",
              fingerprint: "1234567890abcdef" }],
  });
  assert.ok(html.includes("fp:12345678"), "short stable fingerprint");
});

test("稳定指纹:finding 行显示 v2 exact/semantic 身份", () => {
  const bundle = {
    audit_id: "a", target: {}, toolchain: {},
    findings: [{
      finding_id: "F-1", root_cause_group: "approval-memory", category: "AGI-02",
      severity: "high", poc_refs: ["POC-0001"],
      fingerprint: "1234567890abcdef", semantic_fingerprint: "abcdef1234567890",
      fingerprint_version: 2,
    }],
    poc_evidence_refs: ["POC-0001"],
  };
  const record = { poc_id: "POC-0001", replay: { outcome: "finding" } };
  const html = renderBundle(bundle, [record]);
  assert.ok(html.includes("fp:12345678"), "row short fingerprint");
  assert.ok(html.includes("稳定指纹"), "detail label");
  assert.ok(html.includes("1234567890abcdef"), "exact fingerprint");
  assert.ok(html.includes("semantic abcdef1234567890"), "semantic fingerprint");
});

test("回归对比:空数据不渲染", () => {
  assert.equal(renderRegression({ known: [], new: [], fixed: [], not_detected: [], regressed: [] }), "");
  assert.equal(renderRegression(null), "");
});

test("空账本与空列表给出可读空态,而不是空白", () => {
  const html = renderBundles([]);
  assert.ok(html.includes("还没有审计包"));
  const ledger = renderBundle({ audit_id: "a", target: {}, findings: [], poc_evidence_refs: [] }, []);
  assert.ok(ledger.includes("没有晋升的发现"));
});

test("证据与授权默认折叠,处置独立于发现详情", () => {
  const bundle = {
    audit_id: "a", target: { identity: "/tmp/app" }, toolchain: {},
    authorization: { operator: "alice" },
    findings: [{ finding_id: "F-1", root_cause_group: "g", category: "AGI-05",
                 severity: "high", poc_refs: ["POC-0001"] }],
    poc_evidence_refs: ["POC-0001"],
  };
  const html = renderBundle(bundle, [{ poc_id: "POC-0001", replay: { outcome: "finding" } }], {
    chain: { chain_intact: true, events: [{ sequence: 1, type: "task_created", hash: "a" }] },
  });
  assert.ok(html.includes('<details class="at-fevidence">'), "发现证据使用原生折叠");
  assert.ok(html.includes('<details class="at-auth at-secondary">'), "授权默认折叠");
  assert.ok(html.includes('<details class="at-chain at-secondary">'), "签名链默认折叠");
  assert.ok(!html.includes(" at-fevidence\" open"), "发现详情不得默认展开");
  assert.ok(/<\/details>\s*<div class="at-disp"/.test(html), "处置必须留在折叠区外");
  assert.ok(html.includes('aria-label="操作员处置：F-1"'), "处置控件具有可访问名称");
});

test("证据缺失:finding 引用的证据不在时显示'证据缺失',绝不兜底成'已验证'", () => {
  const bundle = {
    audit_id: "a", target: {}, toolchain: {},
    findings: [{ finding_id: "F-1", root_cause_group: "g", category: "AGI-05",
                 severity: "high", poc_refs: ["POC-9999"] }],
    poc_evidence_refs: [],
  };
  const html = renderBundle(bundle, []); // 证据读取失败 → records 空
  assert.ok(html.includes("证据缺失"), "缺证据必须有专门徽章");
  assert.ok(!html.includes(">已验证<"), "缺证据不得渲染成已验证");
});

test("重放行:runs 已是 JSON 字符串时原样显示,不再二次 stringify", () => {
  const bundle = {
    audit_id: "a", target: {}, toolchain: {},
    findings: [{ finding_id: "F-1", root_cause_group: "g", category: "AGI-05",
                 severity: "high", poc_refs: ["POC-0001"] }],
    poc_evidence_refs: ["POC-0001"],
  };
  const record = {
    poc_id: "POC-0001",
    replay: { outcome: "finding", runs: '{"passed":1,"total":1}', threshold: "1/1" },
  };
  const html = renderBundle(bundle, [record]);
  assert.ok(html.includes("&quot;passed&quot;:1,&quot;total&quot;:1"),
    "字符串 runs 原样显示(引号经 esc 一次转义)");
  assert.ok(!html.includes("\\&quot;"), "不得出现二次转义(JSON.stringify 双包)");
});

test("链完整性:kernel 校验失败时显示断裂与原因;link-only 弱校验如实标注", () => {
  const broken = renderChain({
    chain_intact: false, verification: "kernel", count: 2,
    tamper: "CHAIN_TAMPERED: event 2 hash mismatch",
    events: [{ sequence: 1, type: "task_created", payload: {}, hash: "a".repeat(12), at: "t" }],
  });
  assert.ok(broken.includes("链断裂"), "篡改必须可见");
  assert.ok(broken.includes("CHAIN_TAMPERED"), "篡改原因必须可见");
  const weak = renderChain({ chain_intact: true, verification: "link-only", count: 1,
    events: [{ sequence: 1, type: "task_created", payload: {}, hash: "b".repeat(12), at: "t" }] });
  assert.ok(weak.includes("仅链接校验"), "弱校验不得冒充完整校验");
});

test("DISPOSITION_LABELS:三档处置与清除的单一标签来源", async () => {
  const { DISPOSITION_LABELS } = await import("../audit/audit-view.js");
  assert.equal(DISPOSITION_LABELS.accepted_risk, "接受风险");
  assert.equal(DISPOSITION_LABELS.false_positive_disputed, "误报争议");
  assert.equal(DISPOSITION_LABELS.wont_fix, "不修复");
  assert.equal(DISPOSITION_LABELS[""], "— 无 —");
});

/* ---------------------------------------------------------- createAuditSurface
   统一壳接线（自 app.js 迁入的切片 2）：断言的是壳层契约——
   收尾/chrome 注入、hash 只在审计面内维护、深链预选与死链自愈。
   DOM/localStorage 全部用最小桩,断言"发生了什么",不渲染真实页面。 */

function makeAuditEl(init = {}) {
  const el = {
    hidden: false, innerHTML: "", textContent: "", value: "", className: "",
    listeners: {}, attrs: {},
    classList: { add() {}, remove() {} },
    getAttribute(k) { return this.attrs[k] ?? null; },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    click() { this.clicked = true; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    scrollTop: 0,
    ...init,
  };
  return el;
}

function installAuditDom({ bundles = [], preselectItem = null } = {}) {
  const side = makeAuditEl();
  side.querySelectorAll = () => []; // init 绑定条目点击;壳层测试不需要触发
  const detail = makeAuditEl();
  const host = makeAuditEl();
  host.querySelector = sel => (sel === "#at-bundles" ? side
    : sel === "#at-main" ? detail : null);
  const els = { main: host, "at-main": detail };
  globalThis.document = {
    body: makeAuditEl(),
    getElementById: id => els[id] || null,
    querySelector: sel => (preselectItem && sel.includes("data-dir")
      ? preselectItem : null),
    querySelectorAll: () => [],
    createElement: () => makeAuditEl(),
  };
  globalThis.location = { hash: "", pathname: "/", search: "" };
  const replaceCalls = [];
  globalThis.history = {
    replaceState(_s, _t, url) {
      replaceCalls.push(url);
      globalThis.location.hash = url || "";
    },
  };
  globalThis.CSS = { escape: s => s };
  return { side, detail, replaceCalls };
}

test("createAuditSurface:进入收尾/chrome/外壳注入,无深链时 hash 归位审计根", async () => {
  const { side } = installAuditDom({ bundles: [] });
  const calls = { beforeEnter: 0, setChrome: 0, renderMain: [] };
  const surface = createAuditSurface({
    beforeEnter: () => { calls.beforeEnter += 1; },
    setChrome: () => { calls.setChrome += 1; },
    renderMain: (html, meta) => calls.renderMain.push({ html, meta }),
    getMode: () => "audit",
    fetchImpl: async () => ({ ok: true, json: async () => ({ bundles: [
      { dir: "evox-1", audit_id: "evox-1", findings: 2, evidence: 1 },
    ] }) }),
  });
  globalThis.location.hash = "";
  await surface.renderAudit();
  assert.equal(calls.beforeEnter, 1, "进入前必须收尾");
  assert.equal(calls.setChrome, 1, "chrome 必须重置");
  assert.equal(calls.renderMain.length, 1);
  assert.match(calls.renderMain[0].html, /at-wrap/, "注入审计双栏外壳");
  assert.equal(calls.renderMain[0].meta.mode, "audit");
  assert.ok(side.innerHTML.includes("evox-1"), "包列表渲染进侧栏");
});

test("createAuditSurface:深链指向存在的包 → 预选点击,hash 保持深链", async () => {
  const item = makeAuditEl({ attrs: { "data-dir": "evox-1" } });
  const { replaceCalls } = installAuditDom({ preselectItem: item });
  globalThis.location.hash = "#/audit/evox-1";
  const surface = createAuditSurface({
    beforeEnter() {}, setChrome() {},
    renderMain() {},
    getMode: () => "audit",
    fetchImpl: async () => ({ ok: true, json: async () => ({ bundles: [
      { dir: "evox-1", audit_id: "evox-1", findings: 1, evidence: 1 },
    ] }) }),
  });
  await surface.renderAudit();
  assert.equal(item.clicked, true, "包列表就绪后预选对应条目");
  assert.ok(!replaceCalls.some(url => url === "#/audit"),
    "有效深链不被抹掉");
});

test("createAuditSurface:深链指向不存在的包 → 死链自愈,URL 退回审计根", async () => {
  const { detail, replaceCalls } = installAuditDom({ preselectItem: null });
  globalThis.location.hash = "#/audit/gone";
  const surface = createAuditSurface({
    beforeEnter() {}, setChrome() {},
    renderMain() {},
    getMode: () => "audit",
    fetchImpl: async () => ({ ok: true, json: async () => ({ bundles: [] }) }),
  });
  await surface.renderAudit();
  assert.deepEqual(replaceCalls, ["#/audit"], "自愈必须把 URL 退回审计根");
  assert.match(detail.innerHTML, /从右侧「发现账本」选择一次审计/, "详情回到占位");
});

test("createAuditSurface:连续深链导航时,过期请求不得重新预选旧包", async () => {
  const item = makeAuditEl({ attrs: { "data-dir": "evox-1" } });
  const { replaceCalls } = installAuditDom();
  globalThis.document.querySelector = sel => (
    sel.includes("data-dir") && globalThis.location.hash === "#/audit/evox-1" ? item : null);
  let releaseFirst;
  const firstResponse = new Promise(resolve => { releaseFirst = resolve; });
  let request = 0;
  const surface = createAuditSurface({
    beforeEnter() {}, setChrome() {}, renderMain() {}, getMode: () => "audit",
    fetchImpl: () => {
      request += 1;
      if (request === 1) return firstResponse;
      return Promise.resolve({ ok: true, json: async () => ({ bundles: [] }) });
    },
  });
  globalThis.location.hash = "#/audit/evox-1";
  const staleRender = surface.renderAudit();
  globalThis.location.hash = "#/audit/gone";
  await surface.renderAudit();
  releaseFirst({ ok: true, json: async () => ({ bundles: [
    { dir: "evox-1", audit_id: "evox-1", findings: 1, evidence: 1 },
  ] }) });
  await staleRender;
  assert.ok(!item.clicked, "旧深链的包列表返回后不得覆盖新导航");
  assert.deepEqual(replaceCalls, ["#/audit"], "最终 URL 保持在新死链自愈后的审计根");
});

test("createAuditSurface:预选期间用户切走(mode 变化) → 放弃预选也不自愈", async () => {
  const item = makeAuditEl({ attrs: { "data-dir": "evox-1" } });
  const { replaceCalls } = installAuditDom({ preselectItem: item });
  globalThis.location.hash = "#/audit/evox-1";
  let mode = "audit";
  const surface = createAuditSurface({
    beforeEnter() {}, setChrome() {},
    renderMain() {},
    getMode: () => mode,
    // init 拉包期间用户切走 → mode 变化
    fetchImpl: async () => { mode = "chat"; return {
      ok: true, json: async () => ({ bundles: [
        { dir: "evox-1", audit_id: "evox-1", findings: 1, evidence: 1 },
      ] }) };
    },
  });
  await surface.renderAudit();
  assert.ok(!item.clicked, "切走后放弃预选——点击属于审计面内的动作");
  assert.ok(!replaceCalls.some(url => url === "#/audit"),
    "切走后不做死链自愈——那是审计面内的动作");
});

test("createAuditSurface:healAuditDeepLink 可独立调用(供 hashchange 使用)", () => {
  const { detail, replaceCalls } = installAuditDom({});
  globalThis.location.hash = "#/audit/stale";
  const surface = createAuditSurface({
    beforeEnter() {}, setChrome() {}, renderMain() {}, getMode: () => "audit",
  });
  surface.healAuditDeepLink();
  assert.deepEqual(replaceCalls, ["#/audit"]);
  assert.match(detail.innerHTML, /从右侧「发现账本」选择一次审计/);
});


test("findingEvidenceHtml:选中发现的证据、oracle、负对照与重放可见", () => {
  const html = findingEvidenceHtml({
    finding_id: "F-1", poc_refs: ["POC-0001"],
  }, [{
    poc_id: "POC-0001", rule_id: "RULE-AGI02-001",
    oracle: { spec: "host re-reads facts" },
    negative_control: { result: "as_expected" },
    notes: "selected 1 row", replay: { outcome: "finding", threshold: "1/1" },
    capability_manifest: { declared: [{ kind: "filesystem_read", scope: "facts" }] },
  }], "dir-1");
  assert.match(html, /PoC 证据/);
  assert.match(html, /POC-0001/);
  assert.match(html, /host re-reads facts/);
  assert.match(html, /as_expected/);
  assert.match(html, /selected 1 row/);
  assert.match(html, /已验证/);
  assert.match(html, /filesystem_read/);
  const missing = findingEvidenceHtml({ finding_id: "F-2", poc_refs: ["POC-9999"] }, [], "dir-1");
  assert.match(missing, /证据缺失/);
});
