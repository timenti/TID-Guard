// Pass a local mermaid.min.js (11.12.0). Requires Playwright and Edge or Chromium.
const {chromium} = require("playwright");
const fs = require("fs"), path = require("path");
const docs = path.resolve(__dirname, "../docs");
const text = fs.readFileSync(path.join(docs, "ARCHITECTURE.md"), "utf8");
const version = fs.readFileSync(path.join(docs,"RELEASES.md"),"utf8").match(/^## (\d+\.\d+\.\d+(?:-beta\.[1-9]\d{0,3})?) ·/m)[1];
const sourceHash = require("node:crypto").createHash("sha256").update(text.replace(/\r\n/g,"\n")).digest("hex");
const diagrams = [];
for (const part of text.split(/^## /m).slice(1)) {
  const [heading] = part.split(/\r?\n/);
  const number=heading.slice(0,2), title=heading.slice(3);
  const items = part.split("```mermaid").slice(1);
  items.forEach((v, i) => diagrams.push({number:items.length>1 ? number+"."+(i+1) : number,title: i ? "Состояния загрузки" : title, code:v.split("```")[0]}));
}
if(diagrams.length !== 10) throw Error("Check architecture section names");
(async()=>{
  const browser = await chromium.launch({headless:true, ...(process.env.USE_EDGE ? {channel:"msedge"}:{})});
  try {
    const page = await browser.newPage();
    await page.route("**/*",route=>route.abort());
    await page.addScriptTag({path:path.resolve(process.argv[2])});
    const result = await page.evaluate(async list=>{
      mermaid.initialize({startOnLoad:false, securityLevel:"strict",theme:"base", fontFamily:"Arial, sans-serif",
        themeVariables:{darkMode:true, background:"#101318",primaryColor:"#222b37",primaryBorderColor:"#8999ad",
          primaryTextColor:"#f8fafc",lineColor:"#9db6d2",secondaryColor:"#283343",tertiaryColor:"#171b22",
          clusterBkg:"#121820",clusterBorder:"#4b5c72",titleColor:"#fff",edgeLabelBackground:"#171d26",
          actorBkg:"#202936",actorBorder:"#97abc3",actorTextColor:"#ffffff",actorLineColor:"#55647b",
          signalColor:"#aacef4",signalTextColor:"#eff5ff",labelBoxBkgColor:"#263548",labelBoxBorderColor:"#8199b6",
          labelTextColor:"#f3f5f8",loopTextColor:"#f3f5f8",noteTextColor:"#fff",textColor:"#f3f5f8"}});
      let output=[];
      for(let i=0;i<list.length;i++){
        const {svg} = await mermaid.render("tidDiagram"+i,list[i].code);
        let holder=document.createElement("div");
        holder.innerHTML=svg;
        let node=holder.querySelector("svg");
        if(!node || node.querySelector("script,a,image,iframe") || /on(click|load|error)=/i.test(svg)) throw Error("Unexpected graph content");
        const box=node.getAttribute("viewBox").split(/\s+/).map(Number);
        node.removeAttribute("style");
        node.setAttribute("width","100%");
        node.setAttribute("height","100%");
        output.push({number:list[i].number,title:list[i].title,w:box[2],h:box[3],html:node.outerHTML});
      }
      return output;
    },diagrams);
    const html = `<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="architecture-sha256" content="${sourceHash}">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:">
<title>TID Guard — архитектура</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#f4f6fb;background:#0e1116;font:15px Arial,sans-serif;display:grid;grid-template-rows:auto minmax(0,1fr) auto;height:100dvh}
header,footer,.group{display:flex;align-items:center;gap:12px;flex-wrap:wrap}header,footer{padding:16px 3vw;background:#15191f;justify-content:space-between}
header{border-bottom:1px solid #343943}footer{border-top:1px solid #343943;color:#b8c2ce;font-size:13px}
b{font-size:23px;letter-spacing:-.7px}small{color:#adb8c7;font-weight:400}button,select{background:#242b35;color:inherit;border:1px solid #3c4655;border-radius:10px;font:inherit;min-height:42px;padding:0 12px;cursor:pointer}select{font-weight:bold;max-width:70vw}
button:hover,select:hover{background:#323f52}button:focus-visible,select:focus-visible{outline:2px solid #b5d9ff}
main{position:relative;overflow:hidden;touch-action:none;cursor:grab;background:radial-gradient(#253041 0.6px,transparent 1px) 0 0/19px 19px;user-select:none}
#graph{position:absolute;transform-origin:0 0}main:active{cursor:grabbing}a{color:#bddafd}output{min-width:45px;text-align:center}.group{gap:7px}
@media(max-width:720px){header,footer{padding:10px 12px;gap:8px}b{font-size:18px}button{padding:0 10px}footer span{display:none}
header .group:first-of-type{order:3;flex:1 0 100%;min-width:0}select{flex:1;min-width:0;max-width:none}output{min-width:38px}header{font-size:14px}
}
@media(max-width:440px){header b{font-size:16px}header small{display:none}header .group{gap:4px}button{padding:0 8px}footer{font-size:12px;padding:7px 12px}}
</style>
<header><b>TID Guard <small> / ${version}</small></b><div class="group"><button id="prev" aria-label="Назад">←</button><select id="sel" aria-label="Выбрать схему"></select><button id="next" aria-label="Далее">→</button></div>
<div class="group"><button id="less" aria-label="Уменьшить">−</button><output id="scale"></output><button id="more" aria-label="Увеличить">+</button><button id="fit">Целиком</button></div></header>
<main aria-label="Область схемы"><div id="graph"></div></main>
<footer><span>Перетаскивайте схему мышью или пальцем. Колесо меняет масштаб. Стрелки переключают схемы.</span><a id="source" href="https://github.com/timenti/TID-Guard/blob/v${version}/docs/ARCHITECTURE.md">Пояснения и исходники ↗</a></footer>
<script>
const data=${JSON.stringify(result).replace(/</g,"\\u003c")};
const el=id=>document.getElementById(id),g=el("graph"),s=el("sel"),m=g.parentElement;
let z=1,x=0,y=0,drag=null;
data.forEach((d,i)=>s.add(new Option(d.number+'   '+d.title,i)));
function paint(){g.style.transform='translate('+x+'px,'+y+'px) scale('+z+')';el("scale").value=Math.round(z*100)+'%'}
function fit(){let v=data[s.selectedIndex];z=Math.max(.05,Math.min((m.clientWidth-24)/v.w,(m.clientHeight-24)/v.h));x=(m.clientWidth-v.w*z)/2;y=(m.clientHeight-v.h*z)/2;paint()}
function show(i){s.selectedIndex=(i+data.length)%data.length;let d=data[s.selectedIndex];g.style.width=d.w+'px';g.style.height=d.h+'px';g.innerHTML=d.html;el('source').href='https://github.com/timenti/TID-Guard/blob/v${version}/docs/ARCHITECTURE.md#'+d.number.slice(0,2)+'-'+(d.number==='08.2'?'файлы':d.title.toLowerCase());fit()}
function zoom(f,a=m.clientWidth/2,b=m.clientHeight/2){let nz=Math.max(.05,Math.min(5,z*f));x=a-(a-x)*nz/z;y=b-(b-y)*nz/z;z=nz;paint()}
s.onchange=()=>show(+s.value);el('prev').onclick=()=>show(+s.value-1);el('next').onclick=()=>show(+s.value+1);
el('less').onclick=()=>zoom(.8);el('more').onclick=()=>zoom(1.25);el('fit').onclick=fit;
m.onwheel=e=>{e.preventDefault();let r=m.getBoundingClientRect();zoom(e.deltaY>0?.88:1/.88,e.clientX-r.left,e.clientY-r.top)};
m.onpointerdown=e=>{m.setPointerCapture(e.pointerId);drag=[e.clientX-x,e.clientY-y]};m.onpointermove=e=>{if(drag){x=e.clientX-drag[0];y=e.clientY-drag[1];paint()}};
m.onlostpointercapture=()=>drag=null;window.onresize=fit;window.onkeydown=e=>{if(e.target===s)return;if(e.key==='ArrowRight')show(+s.value+1);if(e.key==='ArrowLeft')show(+s.value-1);if(e.key==='+')zoom(1.25);if(e.key==='-')zoom(.8);if(e.key==='0')fit()};show(0)
</script></html>`;
    fs.writeFileSync(path.join(docs,"TID-Architecture.html"),html);
  } finally {await browser.close()}
})();
