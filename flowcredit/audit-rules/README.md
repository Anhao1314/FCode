# audit-rules

版本化的审计规则库。**规则是数据,不是代码**——引擎(`flowaudit.vulns`)读它,不 import 它;规则作者不需要懂 Python。

## 为什么是 JSON 而不是 YAML

Runtime 的零依赖约束(`pyproject.toml` 的 `dependencies = []`)是 CI 强制断言的卖点。规则用 JSON,stdlib 直接解析,约束不破。

## 规则文件契约(`docs/rule-authoring.md` 是完整指南)

```json
{
  "version": 1,
  "rules": [
    {
      "id": "RULE-AGI02-001",
      "category": "AGI-02",
      "title": "Tool executes without a permission gate",
      "severity": "high",
      "trigger": { "type": "static", "match": "…" },
      "poc": { "kind": "command", "spec": "…" },
      "verdict": "poc_replay_passes",
      "references": ["file:line …"]
    }
  ]
}
```

字段语义:

| 字段 | 含义 |
| --- | --- |
| `id` | `RULE-<分类号>-<序号>`,规则稳定标识 |
| `category` | AGI 分类号(见 `flowaudit.vulns.AGI_CATEGORIES`) |
| `severity` | `critical` / `high` / `medium` / `low` / `info` |
| `trigger` | 触发条件(`static` 静态匹配、`probe` 动态探针引用、`rea` 匹配 REA 事实快照) |
| `poc` | PoC 规格:规则必须能生成一个**可独立重放**的复现物 |
| `verdict` | 判定契约:`poc_replay_passes` 表示重放成功才算发现 |
| `references` | 规则依据(已知案例、CWE 映射、真实样本) |

## 版本化

`version` 字段单调整数递增;规则只增不删,废弃的规则置 `"deprecated": true` 保留在库里——审计报告的历史结论要能追溯到当时的规则集。

当前版本 12 新增三条可选外部质量规则（lizard 非 Python 复杂度/god function、jscpd 跨文件重复块），规则集共 33 条活跃规则（AGI 10 / VIBE 16 / WEB 7）。版本 11 新增 WEB-01–WEB-07 七类 Web 规则（第三方脚本、SRI、内联事件、eval、sourcemap、安全响应头、运行时第三方源）。

版本 8 新增 VIBE-02 / VIBE-05 五条规则：
- **VIBE-02 一致性缺陷**：`RULE-VIBE02-001` 同名常量跨文件取值分歧、
  `RULE-VIBE02-002` 同文件魔法值散落（≥5 次）
- **VIBE-05 AI 指纹**：`RULE-VIBE05-001` 注释里的 AI 对话残留、
  `RULE-VIBE05-002` 跨文件重复函数体（复制粘贴分叉）、
  `RULE-VIBE05-003` 生产源码中的占位实现桩（pass/NotImplementedError）

版本 7 新增 VIBE-01/03/04（god file/函数、静默吞异常、TODO 密度），
版本 6 新增 `RULE-AGI05-104`（主二进制运行时全局 npm 安装命令），
版本 5 的离线 OSV、版本 4 的三条 sidecar 规则、版本 3 的 pre-release
依赖 / entitlements 规则；配套事实契约与使用方式见
[docs/integration-rea.md](../docs/integration-rea.md)。
