// P2：运行时证据采集——用本机 Chromium 加载目标页，采集网络请求清单、
// console 错误与 storage 键名（值不落盘：可能含会话令牌）。
// 用法：node web_runtime.mjs <url> <out.json>
// 无 playwright/浏览器时以非零退出并打印原因——调用方如实降级，绝不伪造。
//
// REFORM-00 B2：浏览器是第二条网络通路。页面发起的每个请求在发出前先裁决
// （requestDecision）：非 http(s)、未授权的非公网地址一律拦截，被拦截的来源
// 如实写入证据。策略与 web_snapshot.py 的 _allowed_hosts 相同——授权来自
// FCODE_AUDIT_ALLOW_HOSTS（host 或 host:port，逗号分隔），由宿主显式传入。
import fs from 'node:fs';
import net from 'node:net';
import dns from 'node:dns/promises';
import { pathToFileURL } from 'node:url';

function leadingHextets(ip) {
  // IPv6 前两组（16 位）；嵌入的 IPv4 尾巴只影响末尾，可直接去掉
  let text = ip.toLowerCase().split('%')[0];
  const tail = text.match(/(\d+\.\d+\.\d+\.\d+)$/);
  if (tail) text = text.slice(0, -tail[1].length).replace(/:$/, '');
  const halves = text.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves.length === 2 && halves[1] ? halves[1].split(':') : [];
  const groups = halves.length === 2
    ? [...left, ...Array(8 - left.length - right.length).fill('0'), ...right]
    : left;
  if (groups.length !== 8 || groups.some((g) => !/^[0-9a-f]{1,4}$/.test(g))) return null;
  return [parseInt(groups[0], 16), parseInt(groups[1], 16)];
}

export function isNonPublicAddress(ip) {
  if (net.isIPv4(ip)) {
    const [a, b, c] = ip.split('.').map(Number);
    return a === 0 || a === 10 || a === 127
      || (a === 100 && b >= 64 && b <= 127)       // 100.64/10 共享地址空间
      || (a === 169 && b === 254)                  // 链路本地（含云元数据）
      || (a === 172 && b >= 16 && b <= 31)
      || (a === 192 && b === 0 && (c === 0 || c === 2))
      || (a === 192 && b === 168)
      || (a === 198 && (b === 18 || b === 19))    // 基准测试
      || (a === 198 && b === 51 && c === 100)
      || (a === 203 && b === 0 && c === 113)
      || a >= 224;                                // 组播 + 保留 + 广播
  }
  if (net.isIPv6(ip)) {
    const parsed = leadingHextets(ip);
    if (!parsed) return true;
    const [a, b] = parsed;
    // 只放行 2000::/3 全局单播，再排除 IETF 保留、文档、6to4 段；其余（环回、
    // 唯一本地、链路本地、IPv4 映射、NAT64……）一律视为非公网
    const globalUnicast = a >= 0x2000 && a <= 0x3fff;
    const special = (a === 0x2001 && (b <= 0x01ff || b === 0x0db8))
      || a === 0x2002 || (a === 0x3fff && b <= 0x0fff);
    return !(globalUnicast && !special);
  }
  return true; // 认不出的一律按非公网处理
}

export function hostAllowed(hostname, port, allowHosts) {
  const host = (hostname.startsWith('[') && hostname.endsWith(']')
    ? hostname.slice(1, -1) : hostname).toLowerCase();
  const wanted = String(port || '');
  return allowHosts.some((entry) => {
    let entryHost; let entryPort = '';
    if (entry.startsWith('[')) {
      const end = entry.indexOf(']');
      if (end < 0) return false;
      entryHost = entry.slice(1, end);
      const rest = entry.slice(end + 1);
      if (rest.startsWith(':')) entryPort = rest.slice(1);
    } else if (entry.includes(':')) {
      const cut = entry.lastIndexOf(':');
      entryHost = entry.slice(0, cut);
      entryPort = entry.slice(cut + 1);
    } else {
      entryHost = entry;
    }
    if (entryPort && entryPort !== wanted) return false;
    return host === entryHost || host.endsWith(`.${entryHost}`);
  });
}

// 一次请求的裁决：{ action: 'allow' | 'block', reason }。resolve 可注入（测试用）。
export async function requestDecision(rawUrl, { allowHosts, resolve }) {
  let url;
  try { url = new URL(rawUrl); } catch { return { action: 'block', reason: 'malformed' }; }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    return { action: 'block', reason: 'scheme' };
  }
  const hostname = url.hostname.replace(/^\[|\]$/g, '');
  const port = url.port || (url.protocol === 'https:' ? '443' : '80');
  if (hostAllowed(hostname, port, allowHosts.map((entry) => entry.toLowerCase()))) {
    return { action: 'allow', reason: 'authorized' };
  }
  let addresses;
  if (net.isIP(hostname)) {
    addresses = [hostname];
  } else {
    try { addresses = await resolve(hostname); } catch { return { action: 'block', reason: 'unresolved' }; }
  }
  if (!addresses.length || addresses.some((address) => isNonPublicAddress(address))) {
    return { action: 'block', reason: 'non-public' };
  }
  return { action: 'allow', reason: 'public' };
}

function allowHostsFromEnv() {
  const raw = process.env.FCODE_AUDIT_ALLOW_HOSTS || '';
  return raw.split(/[,;\s]+/).map((entry) => entry.trim()).filter(Boolean);
}

async function guardRequests(context, allowHosts, evidence) {
  const cache = new Map();
  const resolve = (hostname) => {
    if (!cache.has(hostname)) {
      cache.set(hostname, dns.lookup(hostname, { all: true }).then((rows) => rows.map((row) => row.address)));
    }
    return cache.get(hostname);
  };
  const record = (rawUrl, reason, resource) => {
    if (evidence.blocked_requests.length >= 40) return;
    try {
      evidence.blocked_requests.push({ origin: new URL(rawUrl).origin, reason, resource });
    } catch { /* malformed url */ }
  };
  await context.route('**/*', async (route) => {
    const request = route.request();
    let decision;
    try {
      decision = await requestDecision(request.url(), { allowHosts, resolve });
    } catch {
      decision = { action: 'block', reason: 'resolver-failed' };
    }
    if (decision.action === 'block') {
      record(request.url(), decision.reason, request.resourceType());
      return route.abort('blockedbyclient');
    }
    return route.continue();
  });
  // WebSocket 握手不经过 route：一律关闭，不连服务端
  await context.routeWebSocket(/.*/, (ws) => {
    record(ws.url(), 'websocket', 'websocket');
    ws.close({ code: 1008, reason: 'blocked by audit network policy' });
  });
}

async function main() {
  const [url, outPath] = process.argv.slice(2);
  if (!url || !outPath) {
    console.error('usage: node web_runtime.mjs <url> <out.json>');
    process.exit(2);
  }

  let chromium;
  try {
    const mod = await import(new URL('./node_modules/playwright-core/index.js', import.meta.url).href);
    // CJS/ESM 互操作：chromium 可能在 default 上。
    chromium = mod.chromium || (mod.default && mod.default.chromium);
    if (!chromium) throw new Error('chromium export missing');
  } catch (error) {
    console.error(`playwright unavailable: ${error.message}`);
    process.exit(3);
  }

  const evidence = {
    captured_at: new Date().toISOString(),
    url,
    requests: [],
    blocked_requests: [],
    console_errors: [],
    storage_keys: {},
    page_title: '',
    status: 'ok',
    reason: '',
  };

  const proxy = (process.env.FCODE_AUDIT_PROXY || '').trim();
  const ua = (process.env.FCODE_AUDIT_UA || '').trim();
  const DEFAULT_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36';
  const allowHosts = allowHostsFromEnv();
  evidence.network_policy = { mode: 'public-only', allowed_hosts: allowHosts };

  let browser;
  try {
    browser = await chromium.launch({
      ...(proxy ? { proxy: { server: proxy } } : {}),
      // 保真模式：去掉 Playwright 默认的 AutomationControlled 特征。
      args: ['--disable-blink-features=AutomationControlled'],
    });
    // 与普通 Chrome 用户一致的上下文（locale/时区/视口/UA 完整一致）。
    const context = await browser.newContext({
      userAgent: ua || DEFAULT_UA,
      locale: 'en-US',
      timezoneId: 'America/New_York',
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1,
      // Service Worker 发出的请求不经过 route 拦截——证据采集用不到，直接禁用
      serviceWorkers: 'block',
    });
    await guardRequests(context, allowHosts, evidence);
    await context.addInitScript(() => {
      Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
      Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
    });
    const page = await context.newPage();
    const seen = new Set();
    page.on('request', (request) => {
      if (evidence.requests.length >= 120) return;
      try {
        const parsed = new URL(request.url());
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return;
        const key = `${request.method()} ${parsed.origin}`;
        if (seen.has(key)) return;
        seen.add(key);
        evidence.requests.push({
          method: request.method(),
          origin: parsed.origin,
          first_path: parsed.pathname.slice(0, 80),
          resource: request.resourceType(),
        });
      } catch { /* malformed url */ }
    });
    page.on('console', (message) => {
      if (message.type() !== 'error' || evidence.console_errors.length >= 20) return;
      evidence.console_errors.push(String(message.text()).slice(0, 200));
    });
    // load 事件会被慢追踪器（GA/GTM）拖住——证据采集关心的是"发出了哪些
    // 请求"，domcontentloaded 即足够；goto 超时不判死，已采到的证据照常落盘。
    let gotoNote = '';
    try {
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
    } catch (error) {
      gotoNote = `goto degraded: ${error.name || 'Error'}: ${String(error.message || '').slice(0, 120)}`;
    }
    await page.waitForTimeout(3500);
    if (gotoNote) evidence.reason = gotoNote;
    evidence.page_title = (await page.title()).slice(0, 120);
    // 反自动化挑战：如实记录为审计事实（覆盖受限），绝不尝试破解。
    const challengeProbe = `${page.url()} ${evidence.page_title}`.toLowerCase();
    const markers = ['just a moment', 'attention required', 'verify you are human', 'captcha', 'challenge-platform', 'turnstile'];
    const hit = markers.find((marker) => challengeProbe.includes(marker));
    if (hit) evidence.challenge = hit;
    evidence.webdriver_hidden = await page.evaluate(() => navigator.webdriver === undefined || navigator.webdriver === false);
    // 站内路由发现：渲染后的 DOM 链接（覆盖声明用，不自动抓取）。
    evidence.same_origin_links = await page.evaluate(() => {
      const origin = location.origin;
      const paths = new Set();
      for (const anchor of document.querySelectorAll('a[href]')) {
        try {
          const href = new URL(anchor.href, location.href);
          if (href.origin !== origin) continue;
          const path = href.pathname.replace(/\/$/, '') || '/';
          paths.add(path.slice(0, 80));
          if (paths.size >= 20) break;
        } catch { /* malformed */ }
      }
      return [...paths];
    });
    evidence.storage_keys = await page.evaluate(() => {
      const keys = {};
      for (const [store, area] of [['localStorage', window.localStorage], ['sessionStorage', window.sessionStorage]]) {
        keys[store] = [];
        for (let i = 0; i < Math.min(area.length, 40); i += 1) keys[store].push(area.key(i) || '');
      }
      return keys;
    });
  } catch (error) {
    evidence.status = 'error';
    evidence.reason = `${error.name || 'Error'}: ${String(error.message || error).slice(0, 200)}`;
  } finally {
    if (browser) await browser.close().catch(() => {});
    fs.writeFileSync(outPath, JSON.stringify(evidence, null, 1));
    process.exit(evidence.status === 'ok' ? 0 : 1);
  }
}

// 只有被当作脚本直接运行时才启动浏览器；被测试 import 时不产生任何副作用
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await main();
}
