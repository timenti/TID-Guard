// Generate a multi-resolution tab icon. All letters are paths, no system font is needed.
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require('playwright');
const sizes=[16,20,24,32,40,48,64,96,128,256];
const output=path.resolve(__dirname,'../guard/web/assets/kvm.ico');
// Use the original TID outline from Guard. Never substitute a font at small sizes.
function outline(file){
 const match=fs.readFileSync(path.resolve(__dirname,'..',file),'utf8').match(/const logo=new Path2D\('([MLHVCSZ0-9 .-]+)'\)/);
 if(!match) throw Error('Missing TID outline in '+file);
 return match[1];
}
const mark=outline('guard/web/assets/tid-shell.js');
if(mark!==outline('windows/drive-model.js')) throw Error('Guard and TID Drive artwork differ');
const artwork=()=>`<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 64 64">
 <defs>
  <linearGradient id="glass" x2="0.15" y2="1"><stop stop-color="#343438"/><stop offset=".47" stop-color="#111113"/><stop offset="1" stop-color="#020203"/></linearGradient>
  <linearGradient id="rim" x2=".28" y2="1"><stop stop-color="#99999d"/><stop offset=".4" stop-color="#404045"/><stop offset="1" stop-color="#29292b"/></linearGradient>
 </defs>
 <rect x=".65" y=".65" width="62.7" height="62.7" rx="14.6" fill="url(#glass)" stroke="url(#rim)" stroke-width="1.3"/>
 <path fill="#f7f7f7" transform="translate(6 22.64) scale(.52)" d="${mark}"/>
</svg>`;
(async()=>{
 const b=await chromium.launch({channel:process.env.USE_EDGE?'msedge':undefined,headless:true});
 try {
  const page=await b.newPage();
  const frames=await page.evaluate(async({svg,sizes})=>{
   return Promise.all(sizes.map(async n=>{
    const vector=new Image();vector.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg);
    await vector.decode();
    const canvas=document.createElement('canvas');canvas.width=canvas.height=n;
    const c=canvas.getContext('2d');c.imageSmoothingQuality='high';
    c.drawImage(vector,0,0,n,n);
    return canvas.toDataURL('image/png').split(',')[1];
   }));
  },{svg:artwork(),sizes});
  const table=Buffer.alloc(6+16*sizes.length);
  table.writeUInt16LE(1,2);table.writeUInt16LE(sizes.length,4);
  let offset=table.length;
  const pngs=frames.map((data,i)=>{
   const buf=Buffer.from(data,'base64'),p=6+i*16;
   table[p]=table[p+1]=sizes[i]%256;
   table.writeUInt16LE(1,p+4);table.writeUInt16LE(32,p+6);
   table.writeUInt32LE(buf.length,p+8);table.writeUInt32LE(offset,p+12);
   offset+=buf.length;return buf;
  });
  const ico=Buffer.concat([table,...pngs]);
  if(process.argv.includes('--check')){
    if(!ico.equals(fs.readFileSync(output)))throw Error('Icon differs from local render');
  }else fs.writeFileSync(output,ico);
 }finally{await b.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
