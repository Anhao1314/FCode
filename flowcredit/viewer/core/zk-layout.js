/* ZCode 布局与交互的纯函数工具层。
 * 不读 DOM、不碰全局状态，供 sidebar / conversation / zk-shell 与 Node 单测共用。
 */

export const ZK_VIEW_MODES = [
  { key: "grouped", label: "分组视图", desc: "置顶、项目、对话与运行记录分段显示" },
  { key: "timeline", label: "任务时间线", desc: "展开对话与运行记录，连续浏览任务" },
  { key: "compact", label: "紧凑列表", desc: "收紧行高与间距，单屏容纳更多任务" },
];

/** ZCode taskList 相对时间：刚刚 / {m}分 / {h}小时 / {d}天 / MM-DD。 */
export function zkRelativeTime(created, now = Date.now()) {
  if (created === null || created === undefined || created === "") return "";
  const when = created instanceof Date ? created : new Date(created);
  const t = when.getTime();
  if (Number.isNaN(t)) return "";
  const nowMs = now instanceof Date ? now.getTime() : Number(now);
  const diff = Math.max(0, (Number.isFinite(nowMs) ? nowMs : Date.now()) - t);
  if (diff < 60_000) return "刚刚";
  if (diff < 3_600_000) return `${Math.max(1, Math.floor(diff / 60_000))}分`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)}小时`;
  if (diff < 30 * 86_400_000) return `${Math.max(1, Math.floor(diff / 86_400_000))}天`;
  return `${String(when.getMonth() + 1).padStart(2, "0")}-${String(when.getDate()).padStart(2, "0")}`;
}

/** ZCode history 工作时长文案：X 秒 / M 分 S 秒 / H 小时 M 分。 */
export function zkWorkDuration(ms) {
  const value = Number(ms);
  if (!Number.isFinite(value) || value <= 0) return "";
  const totalSec = value / 1000;
  if (totalSec < 10) {
    const rounded = Math.max(0.1, Math.round(totalSec * 10) / 10);
    return `${Number.isInteger(rounded) ? rounded.toFixed(1) : rounded} 秒`;
  }
  if (totalSec < 60) return `${Math.round(totalSec)} 秒`;
  const minutes = Math.floor(totalSec / 60);
  const seconds = Math.round(totalSec % 60);
  if (minutes < 60) return seconds ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`;
  const hours = Math.floor(minutes / 60);
  const restMin = minutes % 60;
  return restMin ? `${hours} 小时 ${restMin} 分` : `${hours} 小时`;
}

/** 项目选择器搜索：按名称、路径、验证命令、id 大小写无关过滤。 */
export function zkFilterProjects(projects, query) {
  const q = String(query || "").trim().toLowerCase();
  const list = Array.isArray(projects) ? projects.filter(Boolean) : [];
  if (!q) return list.slice();
  return list.filter(p => [p.name, p.path, p.verification, p.id]
    .some(v => String(v || "").toLowerCase().includes(q)));
}

/** 侧栏视图模式白名单收敛。 */
export function normalizeZkViewMode(mode) {
  return ZK_VIEW_MODES.some(m => m.key === mode) ? mode : "grouped";
}

/** 给定「原本收起的段」与「当前收起的段」，计算恢复折叠时还需要点哪些段。 */
export function zkSectionsToRestore(hiddenBefore, hiddenNow, knownKeys) {
  const before = new Set(Array.isArray(hiddenBefore) ? hiddenBefore : []);
  const now = new Set(Array.isArray(hiddenNow) ? hiddenNow : []);
  const keys = Array.isArray(knownKeys) ? knownKeys : [];
  return keys.filter(k => before.has(k) && !now.has(k));
}
