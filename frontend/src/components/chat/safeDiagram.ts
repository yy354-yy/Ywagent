import bundle from 'mermaid/dist/mermaid.min.js?url'
import { validDiagram } from './chartData'

// Opaque origin, CSP denying every resource except the nonce-bound local runtime.
// Never interpolate the diagram into srcdoc, append returned markup, or download active SVG.
export function diagram(source: string, signal: AbortSignal): Promise<HTMLImageElement> {
  if (!validDiagram(source)) return Promise.reject(Error('无效图表'))
  return new Promise((resolve, reject) => {
    const frame = document.createElement('iframe')
    const nonce = crypto.getRandomValues(new Uint32Array(4)).join('')
    frame.sandbox.add('allow-scripts')
    frame.setAttribute('aria-hidden','true')
    frame.tabIndex = -1
    frame.style.cssText = 'position:fixed;left:-5000px;top:0;width:1100px;height:700px;visibility:hidden;pointer-events:none'
    const channel = new MessageChannel()
    const timer = window.setTimeout(fail, 15000)
    function clear() {
      clearTimeout(timer); frame.remove(); channel.port1.close(); signal.removeEventListener('abort',fail)
    }
    function fail() { clear(); reject(Error('图形解析失败')) }
    signal.addEventListener('abort',fail,{once:true})
    channel.port1.onmessage = ({data}) => {
      if (typeof data!=='string' || data.length>3000000 || !data.startsWith('<svg')) return fail()
      clear()
      const img = new Image()
      img.alt = 'Mermaid 图表'
      img.onload = () => resolve(img)
      img.onerror = () => reject(Error('图形加载失败'))
      img.src = 'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(data)
    }
    frame.addEventListener('load',()=>frame.contentWindow?.postMessage(source,'*',[channel.port2]),{once:true})
    frame.srcdoc = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; form-action 'none'; connect-src 'none'; frame-src 'none'; img-src 'none'">
      <body><script nonce="${nonce}" src="${new URL(bundle, location.href).href}"></script>
      <script nonce="${nonce}">
      mermaid.initialize({startOnLoad:false,securityLevel:'strict',htmlLabels:false,flowchart:{htmlLabels:false},maxEdges:200,maxTextSize:12000,suppressErrorRendering:true});
      addEventListener('message',async e=>{
        if(e.source!==parent||!e.ports[0]) return;
        const port=e.ports[0];
        try {
          const {svg}=await mermaid.render('diagram',e.data);
          const doc=new DOMParser().parseFromString(svg,'image/svg+xml');
          const el=doc.documentElement;
          if(el.localName!=='svg'||el.querySelector('script,image,a,iframe,object,embed,animate,set'))throw Error();
          for(const node of el.querySelectorAll('*'))for(const a of [...node.attributes]){
            if(/^on/i.test(a.localName)||(/^(href|src)$/i.test(a.localName)&&!a.value.startsWith('#')))throw Error();
          }
          const [, ,w,h]=el.getAttribute('viewBox').split(/[ ,]+/).map(Number);
          if(!(w>0&&h>0&&w<20000&&h<20000))throw Error();
          const scale=Math.min(2,4000/Math.max(w,h));
          el.setAttribute('width',String(Math.ceil(w*scale)));el.setAttribute('height',String(Math.ceil(h*scale)));el.style.maxWidth='none';
          port.postMessage(new XMLSerializer().serializeToString(el));
        }catch{port.postMessage(null)}
      },{once:true});</script>`
    document.body.appendChild(frame)
  })
}
