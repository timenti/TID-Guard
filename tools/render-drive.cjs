// Render the original login model. TID Drive draws its LCD at runtime.
const fs=require('node:fs'),{chromium}=require('playwright');
(async()=>{
 const viewer=fs.readFileSync('guard/web/assets/tid-shell.js','utf8');
 const browser=await chromium.launch({channel:process.env.USE_EDGE?'msedge':undefined});
 try {
 const p=await browser.newPage({viewport:{width:960,height:960}});
 await p.setContent('<style>body{margin:0}.tid-cinema{width:960px;height:960px}</style><canvas></canvas>');
 const src=viewer.slice(0,viewer.indexOf(' const ro=new ResizeObserver(resize)')).replace('import.meta.url','location.href');
 await p.addScriptTag({content:src+`
 intro=false;dial=.68;elapsed=2;paint(0,.106);
 window.iconPNG=(size)=>{
    const high=size*4;
    const icon=surface(high,high,g=>{
      g.scale(high/128,high/128);
      g.beginPath();g.roundRect(2,2,124,124,32);
      const gradient=g.createLinearGradient(10,0,110,128);
      gradient.addColorStop(0,'#383d47');gradient.addColorStop(1,'#090a0d');
      g.fillStyle=gradient;g.fill();g.strokeStyle='#8c95a6';g.lineWidth=2;g.stroke();
      g.beginPath();g.moveTo(64,15);g.lineTo(106,29);g.lineTo(106,61);
      g.quadraticCurveTo(106,94,64,114);g.quadraticCurveTo(22,94,22,61);g.lineTo(22,29);g.closePath();
      g.strokeStyle='#ecf2ff';g.lineWidth=5;g.stroke();
      g.fillStyle='white';g.translate(30,48);g.scale(.68,.68);g.fill(logo)
    });
    return surface(size,size,g=>{g.imageSmoothingQuality='high';g.drawImage(icon,0,0,size,size)}).toDataURL()
 };
 window.housing=frame.toDataURL();window.lcd=frontMap;
}
motion(document.querySelector('canvas'));`});
 const data=await p.evaluate(()=>({png:window.housing,xy:window.lcd,icons:[16,24,32,48,64,128,256].map(n=>window.iconPNG(n))}));
 const bytes=s=>Buffer.from(s.split(',')[1],'base64');
 console.log('LCD origin',data.xy);
 fs.writeFileSync('windows/Housing.png',bytes(data.png));
 const pictures=data.icons.map(bytes),head=Buffer.alloc(6+16*pictures.length);
 head.writeUInt16LE(1,2);head.writeUInt16LE(pictures.length,4);
 let off=head.length;
 pictures.forEach((pic,i)=>{const a=6+16*i;head[a]=head[a+1]=pic.readUInt32BE(16)%256;head.writeUInt16LE(1,a+4);head.writeUInt16LE(32,a+6);head.writeUInt32LE(pic.length,a+8);head.writeUInt32LE(off,a+12);off+=pic.length;});
 fs.writeFileSync('windows/Drive.ico',Buffer.concat([head,...pictures]));
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exit(1)});
