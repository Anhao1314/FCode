/* DR-05: explicit user-opened local drafts. No write API, code execution,
 * authority promotion, networked preview or persistent secrets. */
import { renderMarkdown } from "../core/chat-format.js";
import { esc, sha256Hex } from "../core/format.js";
const LIMIT = 65536, MAX_VERSIONS = 12;
const MAX_RESPONSE = 524288, MAX_PREVIEW_NODES = 1200, MAX_DEPTH = 32;
const validRunId = id => typeof id === "string" && /^[a-zA-Z0-9_-]{1,128}$/.test(id);
async function readBoundedJson(response) {
  const declared = Number(response.headers.get("content-length") || 0);
  if (declared > MAX_RESPONSE) {
    await response.body?.cancel();
    throw new Error("文件响应超过 512 KiB");
  }
  if (!response.body) throw new Error("响应没有可读内容");
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", {fatal:true});
  let bytes = 0, text = "";
  try {
    while (true) {
      const {done,value} = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > MAX_RESPONSE) throw new Error("文件响应超过 512 KiB");
      text += decoder.decode(value, {stream:true});
    }
    return JSON.parse(text + decoder.decode());
  } catch (error) {
    try { await reader.cancel(); } catch {}
    throw error;
  } finally { reader.releaseLock(); }
}
const TYPES = new Set("md markdown txt html htm svg css js ts jsx tsx py json csv yaml yml xml toml rs c cpp h sh sql diff patch".split(" "));
export function artifactType(path) {
  const ext = String(path || "").split(".").pop().toLowerCase();
  return TYPES.has(ext) ? ext : "";
}
export function validArtifactPath(path) {
  return typeof path === "string" && path.length > 0 && path.length <= 512 &&
    !path.startsWith("/") && !path.startsWith("~") && !/[\\:\u0000-\u001f\u007f]/.test(path) &&
    path.split("/").every(x => x && x !== "." && x !== ".." && x !== ".git") && !!artifactType(path);
}
export function artifactButton(path, runId = "") {
  if (!validArtifactPath(path) || !validRunId(runId)) return "";
  return `<button type="button" class="artifact-open-btn" data-artifact-path="${esc(path)}" data-artifact-run="${esc(runId)}">打开工作区</button>`;
}
/* Compare the bytes just read with the delivery projector's expected sha.
   Only a real 64-hex digest makes a claim; no digest = no claim ("unknown"). */
export function deliveryShaVerdict(currentSha, expectedSha, source = "") {
  if (source === "conflict") return "conflict";
  const expected = String(expectedSha || "").toLowerCase();
  if (!/^[a-f0-9]{64}$/.test(expected)) return "unknown";
  return String(currentSha || "").toLowerCase() === expected ? "match" : "changed";
}
const SAFE_TAGS = new Set("a div span p h1 h2 h3 h4 h5 h6 section article header footer main aside ul ol li dl dt dd table thead tbody tfoot tr th td caption blockquote pre code b strong i em u s small br hr figure figcaption details summary style svg g rect circle ellipse line polyline polygon path text tspan defs linearGradient radialGradient stop".toLowerCase().split(" "));
const SAFE_ATTRS = new Set("class id style title role aria-label colspan rowspan open viewbox width height x y x1 x2 y1 y2 cx cy r rx ry d points fill stroke stroke-width stroke-linecap stroke-linejoin opacity transform text-anchor font-size font-family offset stop-color stop-opacity".split(" "));
export function safeArtifactDocument(raw, type) {
  if(typeof raw !== "string" || raw.length > LIMIT) throw new Error("预览超过字符限制");
  const template = document.createElement("template");
  template.innerHTML = type === "md" || type === "markdown" ? renderMarkdown(raw) : raw;
  const elements = [...template.content.querySelectorAll("*")];
  if(elements.length > MAX_PREVIEW_NODES) throw new Error("预览元素超过 1200");
  for (const el of elements) {
    let depth=0;
    for(let parent=el.parentElement;parent;parent=parent.parentElement) {
      if(++depth > MAX_DEPTH) throw new Error("预览嵌套超过 32 层");
    }
    if (!SAFE_TAGS.has(el.localName.toLowerCase())) { el.remove(); continue; }
    for (const attr of [...el.attributes]) {
      if (!SAFE_ATTRS.has(attr.name.toLowerCase()) || attr.value.length > 8192) el.removeAttribute(attr.name);
    }
  }
  const csp = "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; font-src 'none'; script-src 'none'; connect-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none'; frame-src 'none'";
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><meta name="viewport" content="width=device-width, initial-scale=1"><style>body{font:15px/1.7 system-ui,sans-serif;margin:24px;color:#282522;background:#fffdf9;overflow-wrap:anywhere}pre{white-space:pre-wrap;background:#f2efe9;padding:12px}table{border-collapse:collapse}td,th{padding:8px;border:1px solid #ccc}svg{max-width:100%}</style></head><body>${template.innerHTML}</body></html>`;
}
export function createArtifactWorkspace({ fetchImpl = (...a) => fetch(...a) } = {}) {
  let dialog = null, controller = null, current = null, origin = null;
  const WIDTH_KEY = "fa.artifactWidth", DEFAULT_WIDTH = 600;
  const MIN_WIDTH = 360, MAX_WIDTH = 960;
  let preferredWidth = DEFAULT_WIDTH;
  function viewportMaxWidth() {
    // Leave the task column at least 45% of the window once the split opens.
    const ratio = Math.round(window.innerWidth * 0.55 / 8) * 8;
    return Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, ratio));
  }
  function clampWidth(value, ceiling = MAX_WIDTH) {
    const numeric = Number.parseFloat(value);
    return Math.round(Math.max(MIN_WIDTH, Math.min(ceiling,
      Number.isFinite(numeric) ? numeric : DEFAULT_WIDTH)) / 8) * 8;
  }
  function applyArtifactWidth(persist = false) {
    const ceiling = viewportMaxWidth();
    const width = clampWidth(preferredWidth, ceiling);
    document.documentElement.style.setProperty("--artifact-w", `${width}px`);
    const resizer = dialog?.querySelector(".aw-resizer");
    resizer?.setAttribute("aria-valuenow", String(width));
    resizer?.setAttribute("aria-valuemin", String(MIN_WIDTH));
    resizer?.setAttribute("aria-valuemax", String(ceiling));
    if (persist) {
      try { localStorage.setItem(WIDTH_KEY, String(preferredWidth)); } catch { /* storage denied */ }
    }
    return width;
  }
  function setArtifactWidth(value, persist = true) {
    preferredWidth = clampWidth(value, MAX_WIDTH);
    return applyArtifactWidth(persist);
  }
  try {
    preferredWidth = clampWidth(localStorage.getItem(WIDTH_KEY) || DEFAULT_WIDTH, MAX_WIDTH);
  } catch { preferredWidth = DEFAULT_WIDTH; }
  applyArtifactWidth(false);
  window.addEventListener("resize", () => { if (dialog) applyArtifactWidth(false); });
  function close() {
    controller?.abort(); controller = null;
    const old = dialog; dialog = null; current = null;
    document.body.classList.remove("artifact-open");
    if (old) { old.close(); old.remove(); }
    if (origin?.isConnected) origin.focus({preventScroll:true});
    origin = null;
  }
  function mount(name, source) {
    close(); origin = document.activeElement;
    dialog = document.createElement("dialog");
    dialog.className = "artifact-workspace";
    dialog.setAttribute("aria-labelledby","artifact-title");
    dialog.innerHTML = '<button type="button" class="aw-resizer" role="separator" aria-label="调整交付物工作区宽度" aria-orientation="vertical" aria-valuemin="360" aria-valuemax="960" aria-valuenow="600"></button><header class="aw-head"><div><small>FCODE / ARTIFACTS</small><h2 id="artifact-title"></h2><p id="artifact-origin"></p></div><button type="button" data-aw="close" aria-label="关闭交付物工作区">关闭</button></header><div class="aw-toolbar"><button type="button" data-aw="source" aria-pressed="true">源码</button><button type="button" data-aw="preview" aria-pressed="false">预览</button><button type="button" data-aw="save">保存草稿版本</button><label>版本 <select id="aw-versions"></select></label><button type="button" data-aw="download">导出当前草稿</button></div><div class="aw-status" role="status" id="aw-status"></div><div class="aw-body"><textarea id="aw-source" spellcheck="false" aria-label="交付物源码草稿" disabled></textarea><iframe id="aw-frame" title="隔离交付物预览" sandbox="" hidden></iframe></div><footer>草稿仅在本次工作区会话中保留；关闭即丢弃。不会修改 Runtime 文件、提交代码或执行脚本。</footer>';
    dialog.querySelector("#artifact-title").textContent = name;
    dialog.querySelector("#artifact-origin").textContent = source;
    dialog.addEventListener("cancel",e=>{e.preventDefault();requestClose()});
    dialog.addEventListener("keydown",e=>{
      if(e.key==="Escape"){e.preventDefault();requestClose();}
    });
    const resizer=dialog.querySelector(".aw-resizer");
    resizer.setAttribute("aria-valuenow",String(applyArtifactWidth(false)));
    resizer.addEventListener("keydown",e=>{
      const currentWidth=Number(resizer.getAttribute("aria-valuenow"));
      const ceiling=viewportMaxWidth();
      const next=e.key==="ArrowLeft"?currentWidth-24:e.key==="ArrowRight"?currentWidth+24:
        e.key==="Home"?MIN_WIDTH:e.key==="End"?ceiling:e.key==="PageDown"?currentWidth-96:e.key==="PageUp"?currentWidth+96:null;
      if(next===null)return;
      e.preventDefault();setArtifactWidth(next);
    });
    resizer.addEventListener("dblclick",()=>setArtifactWidth(DEFAULT_WIDTH));
    resizer.addEventListener("pointerdown",e=>{
      if(e.button!==0)return;
      e.preventDefault();resizer.focus({preventScroll:true});resizer.setPointerCapture(e.pointerId);
      const startX=e.clientX,startWidth=Number(resizer.getAttribute("aria-valuenow"));
      const move=event=>setArtifactWidth(startWidth+startX-event.clientX);
      const up=()=>{resizer.removeEventListener("pointermove",move);resizer.removeEventListener("pointerup",up);resizer.removeEventListener("pointercancel",up);};
      resizer.addEventListener("pointermove",move);resizer.addEventListener("pointerup",up);resizer.addEventListener("pointercancel",up);
    });
    dialog.addEventListener("click",e=>{
      const action=e.target.closest("[data-aw]")?.dataset.aw;
      if (action==="close") return requestClose();
      if (!current || !action) return;
      const editor=dialog.querySelector("#aw-source");
      if(editor.value.length>LIMIT) return status("草稿超过字符上限");
      if (action==="source"||action==="preview") show(action);
      if (action==="save") {
        if(editor.value===current.versions[current.selected]) return status("内容与当前版本一致");
        if(current.versions.length>=MAX_VERSIONS) return status("版本上限 12；请导出草稿后重新打开");
        current.versions.push(editor.value); versions(); status("已保存本地草稿版本");
      }
      if(action==="download") {
        const url=URL.createObjectURL(new Blob([editor.value],{type:"text/plain;charset=utf-8"}));
        const a=document.createElement("a");a.href=url;a.download=current.name.split("/").at(-1)+".draft.txt";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
        status("已请求导出文本草稿");
      }
    });
    dialog.querySelector("#aw-source").addEventListener("input",()=>status("未保存的本地修改"));
    dialog.querySelector("#aw-versions").addEventListener("change",e=>{
      if(!current)return;
      const editor=dialog.querySelector("#aw-source");
      if(editor.value!==current.versions[current.selected] && !window.confirm("切换版本将丢弃未保存的编辑，继续？")){e.target.value=String(current.selected);return;}
      current.selected=Number(e.target.value);editor.value=current.versions[current.selected];show("source");status("已载入本地版本");
    });
    document.body.append(dialog);
    document.body.classList.add("artifact-open");
    dialog.show();
    status("正在加载…");
    dialog.querySelectorAll(".aw-toolbar button,.aw-toolbar select").forEach(x=>x.disabled=true);
    return dialog;
  }
  function requestClose() {
    if(current&&(current.versions.length>1||dialog.querySelector("#aw-source").value!==current.versions[0])&&!window.confirm("关闭将丢弃本次草稿版本。继续？"))return;
    close();
  }
  function status(text) { if(dialog)dialog.querySelector("#aw-status").textContent=text; }
  function versions() {
    const select=dialog.querySelector("#aw-versions");
    select.replaceChildren(...current.versions.map((_,i)=>new Option(i===0?"原始内容":`草稿 v${i}`,String(i))));
    current.selected=current.versions.length-1;select.value=String(current.selected);
  }
  function show(mode) {
    const editor=dialog.querySelector("#aw-source"),frame=dialog.querySelector("#aw-frame");
    if(mode==="preview" && !["html","htm","svg","md","markdown"].includes(current.type)) return status("此格式仅支持源码查看，不执行代码");
    dialog.querySelectorAll("[data-aw=source],[data-aw=preview]").forEach(x=>x.setAttribute("aria-pressed",String(x.dataset.aw===mode)));
    editor.hidden=mode==="preview";frame.hidden=mode!=="preview";
    if(mode==="preview"){
      try { frame.srcdoc=safeArtifactDocument(editor.value,current.type); }
      catch(error) {
        frame.removeAttribute("srcdoc"); show("source"); status("预览已拒绝："+error.message);
      }
    }
    else frame.removeAttribute("srcdoc");
  }
  function load(name, type, text, note) {
    if(typeof text!=="string"||text.length>LIMIT)return status("文件超出 65536 字符限制或不是文本；未载入");
    const normalized=text.replace(/\r\n?/g,"\n");
    if(normalized!==text) note+="；草稿换行统一为 LF";
    text=normalized;
    current={name,type,versions:[text],selected:0};
    const editor=dialog.querySelector("#aw-source");editor.maxLength=LIMIT;editor.value=text;editor.disabled=false;
    dialog.querySelectorAll(".aw-toolbar button,.aw-toolbar select").forEach(x=>x.disabled=false);
    versions();show("source");status(note);
  }
  async function openRun(runId,path) {
    if(!validArtifactPath(path)||!validRunId(runId))return;
    const opened=mount(path,"Runtime 工作区读取 · 当前文件内容不等于历史验收快照");
    const request=new AbortController();controller=request;
    const timeout=setTimeout(()=>request.abort("读取超时"),10000);
    let expected = null;
    // The unified delivery view supplies the expected digest, when one exists.
    // It is advisory: a missing/failed endpoint keeps the conservative warning.
    const deliveryPromise=fetchImpl(`/api/runs/${encodeURIComponent(runId)}/delivery`,{cache:"no-store",signal:request.signal})
      .then(response=>response.ok?readBoundedJson(response):null)
      .then(payload=>{
        const item=(Array.isArray(payload?.items)?payload.items:[]).find(entry=>entry&&entry.path===path);
        expected = item?.expected;
      })
      .catch(()=>{});
    try {
      const response=await fetchImpl(`/api/runs/${encodeURIComponent(runId)}/workspace/${encodeURIComponent(path)}`,{cache:"no-store",signal:request.signal});
      if(!response.ok)throw new Error("HTTP "+response.status);
      const data=await readBoundedJson(response);
      if(dialog!==opened||request.signal.aborted)return;
      if(data.truncated===true)throw new Error("服务端返回截断内容");
      if(typeof data.content!=="string" || data.content.length>LIMIT || data.path!==path)throw new Error("不支持的文件内容或路径");
      const bytes=new TextEncoder().encode(data.content).length;
      if(data.bytes!==bytes || data.sha256!==await sha256Hex(data.content))throw new Error("文本与服务端文件摘要不一致；未载入");
      if(dialog!==opened||request.signal.aborted)return;
      await Promise.race([deliveryPromise,new Promise(resolve=>setTimeout(resolve,1200))]);
      if(dialog!==opened||request.signal.aborted)return;
      const verdict=deliveryShaVerdict(data.sha256,expected?.sha256,expected?.source);
      if(verdict==="match"){
        opened.querySelector("#artifact-origin").textContent="Runtime 工作区读取 · 与交付记录摘要一致";
        load(path,artifactType(path),data.content,"已读取当前工作区文件；与交付记录摘要一致；草稿不会覆盖原件");
      } else if(verdict==="changed"){
        opened.querySelector("#artifact-origin").textContent="Runtime 工作区读取 · 文件已变更（与交付记录不一致）";
        load(path,artifactType(path),data.content,"已读取当前工作区文件；与交付记录摘要不一致：文件在交付后已变更；草稿不会覆盖原件");
      } else if(verdict==="conflict"){
        opened.querySelector("#artifact-origin").textContent="Runtime 工作区读取 · 交付版本存在冲突";
        load(path,artifactType(path),data.content,"无法确定最终交付版本。当前显示工作区文件，草稿不会覆盖原件");
      } else {
        load(path,artifactType(path),data.content,"已读取当前工作区文件；草稿不会覆盖原件");
      }
    } catch(e) { if(dialog===opened)status("读取失败："+(request.signal.aborted?"读取已取消或超时":String(e.message))); }
    finally { clearTimeout(timeout); }
  }
  function openText(text, lang) {
    const ext=({markdown:"md",javascript:"js",typescript:"ts",python:"py",text:"txt",bash:"sh",shell:"sh"})[lang]||lang||"txt";
    const type=TYPES.has(ext)?ext:"txt",name="chat-artifact."+type;
    mount(name,"Chat 内容副本 · 模型生成 / 未核验");
    load(name,type,text,"已载入内容副本；原对话不受编辑影响");
  }
  function handleClick(event) {
    const button=event.target.closest("[data-artifact-path]");
    if(button){openRun(button.dataset.artifactRun,button.dataset.artifactPath);return true;}
    return false;
  }
  return {openRun,openText,handleClick,close};
}
