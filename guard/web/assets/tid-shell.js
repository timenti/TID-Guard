// The surface is driven by time, independently of the React form lifecycle.
// A single persistent, local animation. No remote assets or connection status claims.
// The only interaction signals are the focused control's type and form step.
// The film is independent from authentication and never represents a successful login.
function motion(canvas){
 const box=document.createElement('div'), reduce=matchMedia('(prefers-reduced-motion: reduce)');
 box.className='tid-cinema flow interactive';
 box.setAttribute('role','group');box.tabIndex=0;
 box.setAttribute('aria-label','Модель NanoKVM. Вращение — стрелками, вид снизу — стрелкой вниз, смена режима — пробелом, сброс — Escape.');
 box.title='Тяните для поворота · Вверх — вид снизу · Колесо — режим · Экран — режимы · Корпус — сброс';
 canvas.replaceWith(box);
 box.closest('.nk-scene')?.removeAttribute('aria-hidden');
 box.closest('.tid-stage')?.removeAttribute('aria-hidden');
 const frame=document.createElement('canvas'),face=document.createElement('canvas');
 frame.width=frame.height=960;face.width=720;face.height=360;
 let c=frame.getContext('2d',{alpha:false}),d=face.getContext('2d');
 box.append(frame);
 const fields=['desk','id','lock','otp','request'];
 const ease=u=>u*u*(3-2*u),clamp=x=>Math.max(0,Math.min(1,x));
 const show=()=>!done&&!document.hidden&&box.clientWidth>0;
 let done=false,started=false,intro=true,raf=0,stamp=0,elapsed=0,stage=0,anim=0;
 let velocity=0,dial=0,base=0,aim=0,pos=0,prev=0;
 let boot=0,displayOn=false;
// Orthographic product viewer. Geometry and interaction share the same projection.
 const PI=Math.PI,TAU=PI*2,cos=Math.cos,sin=Math.sin,abs=Math.abs;
 const logo=new Path2D('M3 0H41L38 8H25V36H15V8H0ZM44 0H54V36H44ZM61 0H79C92 0 100 6 100 18S92 36 79 36H61V14H71V28H79C86 28 90 25 90 18S86 8 79 8H58Z');
 const qr=["000000000000000000000000000000000", "000000000000000000000000000000000", "000000000000000000000000000000000", "000000000000000000000000000000000", "000011111110110010100011111110000", "000010000010010101101010000010000", "000010111010110111001010111010000", "000010111010000111100010111010000", "000010111010011100100010111010000", "000010000010111010100010000010000", "000011111110101010101011111110000", "000000000000010110111000000000000", "000010100011011101101001001010000", "000010110000110101010011010110000", "000011001011101100010101111010000", "000010000100010001000101010000000", "000001010110111011001010000010000", "000000011001101010011011000110000", "000011001111011011111000011010000", "000000100000101110101101110000000", "000011010110101001111111100100000", "000000000000110001111000100010000", "000011111110100100001010100010000", "000010000010001001011000100110000", "000010111010001111011111100110000", "000010111010011010001100101100000", "000010111010101011100101110110000", "000010000010001110101101100000000", "000011111110111001101010010010000", "000000000000000000000000000000000", "000000000000000000000000000000000", "000000000000000000000000000000000", "000000000000000000000000000000000"];
 function surface(w,h,paint){
   const el=document.createElement('canvas');el.width=w;el.height=h;paint(el.getContext('2d'));return el
 }
 const plate=surface(1200,1100,g=>{
   function mark(offset,color){
     g.save();g.translate(600,280+offset);g.fillStyle=color;
     g.save();g.translate(-205,-70);g.scale(1.91,1.91);g.fill(logo);g.restore();
     g.font='500 73px system-ui, sans-serif';g.textAlign='left';g.fillText('Guard',7,-9);
     g.font='500 32px system-ui, sans-serif';g.textAlign='center';g.fillText('Powered by Timenti',0,54);g.restore()
   }
   // Bare aluminium exposed through anodizing, with a shallow cut along the edges.
   const cell=17,size=qr.length*cell;
   const modules=new Path2D();
   qr.forEach((row,j)=>{for(const m of row.matchAll(/1+/g))modules.rect(m.index*cell,j*cell,m[0].length*cell,cell)});
   function engrave(offset,color){
     mark(offset,color);
     g.save();g.translate(Math.round(600-size/2),385+offset);g.scale(1,.877);
     g.fillStyle=color;g.fill(modules);
     g.font='500 31px system-ui, sans-serif';g.textAlign='center';g.fillText('timenti.com',size/2,size+34);g.restore()
   }
   const alloy=g.createLinearGradient(255,680,892,466);
   for(const [a,b] of [[0,'#76777a'],[.22,'#acadaf'],[.45,'#858689'],[.74,'#b4b5b6'],[1,'#858689']])alloy.addColorStop(a,b);
   engrave(2,'#bfc0c166');engrave(-2,'#060608');engrave(0,alloy);

 });
 const foot=surface(160,160,g=>{
   for(const [r,tone] of [[79,'#101012'],[75,'#525357'],[72,'#070709'],[64,'#26272a'],[61,'#141517']]){
     g.fillStyle=tone;g.beginPath();g.arc(80,80,r,0,TAU);g.fill()
   }
   for(let n=1;n<12;n++){g.strokeStyle='#ffffff0b';g.lineWidth=1;g.beginPath();g.arc(80,80,5*n,0,TAU);g.stroke()}
 })
 const cap=surface(360,360,g=>{
   g.translate(180,180);
   for(const [r,l] of [[180,'#060607'],[171,'#77787b'],[163,'#222326'],[148,'#e1e3e7'],[135,'#444548']]){
      g.fillStyle=l;g.beginPath();g.arc(0,0,r,0,TAU);g.fill()
   }
   const metal=g.createConicGradient?g.createConicGradient(.22,0,0):g.createLinearGradient(-135,0,135,0);
   for(let i=0;i<=12;i++)metal.addColorStop(i/12,['#4a4b4d','#a9aaad','#616265','#404144','#929398','#505155'][i%6]);
   g.fillStyle=metal;g.beginPath();g.arc(0,0,126,0,TAU);g.fill();
   for(let i=0;i<125;i+=1.5){g.strokeStyle=i%3?'#ffffff0d':'#0808091c';g.lineWidth=.85;g.beginPath();g.arc(0,0,i,0,TAU);g.stroke()}
 })
 let cy=1,sy,ce,se,scale,X0,Y0,curYaw=0,curPitch=.068,knobXY,frontMap,bodyBounds;
 function at(x,y,z){return [X0+scale*(cy*x-sy*z),Y0+scale*(se*(sy*x+cy*z)-ce*y)]}
 function basis(x,y,z,a,b){
   const p=at(x,y,z),q=at(x+a[0],y+a[1],z+a[2]),r=at(x+b[0],y+b[1],z+b[2]);
   c.setTransform(q[0]-p[0],q[1]-p[1],r[0]-p[0],r[1]-p[1],p[0],p[1])
 }
 function frontPlane(x,y,z){basis(x,y,z,[1,0,0],[0,-1,0])}
 function bottomPlane(x,y,z){basis(x,y,z,[1,0,0],[0,0,-1])}
 function band(p,q,r,s,tone){
   c.fillStyle=c.strokeStyle=tone;c.lineWidth=.86;c.beginPath();c.moveTo(...p);c.lineTo(...q);c.lineTo(...r);c.lineTo(...s);c.closePath();c.fill();c.stroke()
 }
 function sweep(ring,z0,z1,axis,mat){
   const points=ring.map(([x,y])=>axis==='y'?[at(x,z0,y),at(x,z1,y)]:[at(x,y,z0),at(x,y,z1)]);
   for(let i=0;i<ring.length;i++){
     const j=(i+1)%ring.length;
     const dx=ring[j][0]-ring[i][0],dy=ring[j][1]-ring[i][1],l=Math.hypot(dx,dy);
     if(l<1e-8)continue;
     const nx=dy/l,ny=-dx/l;
     const facing=nx*sy*ce+ny*(axis==='y'?cy*ce:se);
     if(facing<=.00001)continue;
     const [a,b]=points[i],[d,e]=points[j];
     band(a,b,e,d,mat(nx,ny,facing,i,a,b,d))
   }
 }
 const ring=[];
 for(let i=0;i<4;i++)for(let j=0;j<=16;j++){
   const a=(i+j/16)*PI/2;
   ring.push([(i===0||i===3?1.54:-1.54)+.36*cos(a),(i<2?.402:-.402)+.36*sin(a)])
 }
 const gray=n=>'rgb('+[n,n,n+1].map(x=>Math.max(0,Math.round(x))).join(',')+')';
 function feet(){
   for(let x of [-1.34,1.34])for(let z of [-1.23,1.23]){
     const path=Array.from({length:32},(_,i)=>[x+.176*cos(i*TAU/32),z+.176*sin(i*TAU/32)]);
     sweep(path,-.762,-.854,'y',(_,n,f)=>gray(11+14*f+6*n));
     if(se<-.001){c.save();bottomPlane(x,-.855,z);c.drawImage(foot,-.176,-.176,.352,.352);c.restore()}
   }
 }
 function wheel(){
   const path=Array.from({length:128},(_,i)=>{const a=i*TAU/128-dial,r=.429+.008*cos(i*PI/2);return [1.38+r*cos(a),.254+r*sin(a)]});
   sweep(path,1.685,1.898,'z',(x,y,f,i)=>gray(27+28*f+17*y+18*x));
   if(cy*ce<.002)return;
   c.save();frontPlane(1.38,.254,1.9);c.drawImage(cap,-.422,-.422,.844,.844);
   c.rotate(dial);c.lineCap='round';c.lineWidth=.025;c.strokeStyle='#fafafa';c.shadowColor='#080809';c.shadowBlur=4;
   c.beginPath();c.moveTo(0,-.254);c.lineTo(0,-.177);c.stroke();c.restore()
 }
 function underside(){
   c.save();bottomPlane(0,-.764,0);c.drawImage(plate,-1.54,-1.60,3.08,3.22);c.restore()
 }
 function glass(){
   if(cy*ce<.004)return;
   c.save();frontPlane(-.55,0,1.744);
   c.fillStyle='#08090b';c.beginPath();c.roundRect(-1.204,-.612,2.408,1.224,.229);c.fill();c.clip();
   c.globalAlpha=reduce.matches?1:ease(clamp((elapsed-boot)/.58));
   c.drawImage(face,-1.08,-.54,2.16,1.08);c.globalAlpha=1;
   let center=-.65+sy*1.14;
   const shine=c.createLinearGradient(center-.74,-.2,center+.74,.2);
   shine.addColorStop(0,'#ffffff00');shine.addColorStop(.5,'#c7d4ee18');shine.addColorStop(1,'#ffffff00');
   c.fillStyle=shine;c.fillRect(-1.3,-.74,2.6,1.48);c.restore()
 }
 // Reuse the fixed housing while the dial turns. Only the LCD and knob need repaints.
 let still=null,lastPose='';
 function paint(a,e){
   curYaw=a;curPitch=e;
   cy=cos(a);sy=sin(a);ce=cos(e);se=sin(e);
   const half=1.54*abs(cy)+.36+1.65*abs(sy);
   const high=(1.54*abs(sy*se)+.402*ce+.36+1.68*abs(se));
   const visible=clamp(box.clientHeight/Math.max(1,box.clientWidth));
   scale=Math.min(218,416/half,Math.max(100,403*visible/high));
   X0=480+sy*scale*.04;Y0=480-scale*1.52*se*cy*Math.exp(-14*se*se);
   if(intro){
     const u=1-filmPose;
     scale*=1-.28*u;
     X0-=u*126;Y0+=u*48
   }
   knobXY=at(1.38,.254,1.90);
   frontMap=at(-1.63,.54,1.744);
   bodyBounds=[half*scale,high*scale];
   c.setTransform(1,0,0,1,0,0);c.imageSmoothingQuality="medium";
   if(intro&&filmTime<=filmHold&&openingLayer&&layerScale===scale){
     c.drawImage(openingLayer,0,0);leads();return
   }
   const fixed=!intro&&cy*ce>.05&&(manual||mouseDriven||locked);
   const pose=fixed?[a,e,scale].join('/'):'';
   if(fixed&&still&&lastPose===pose){c.drawImage(still,0,0);glass();wheel();return}
   lastPose='';
   c.fillStyle='#101113';c.fillRect(0,0,960,960);
   c.save();c.translate(350+sy*120,328);c.scale(1.5,1);
   const light=c.createRadialGradient(0,0,0,0,0,505);
   light.addColorStop(0,'#48494c');light.addColorStop(.6,'#1a1b1e');light.addColorStop(1,'#0b0c0e');
   c.fillStyle=light;c.fillRect(-900,-900,1800,1800);c.restore();
   c.save();c.translate(X0,Math.min(925,510+high*scale));c.scale(1,.095);
   const shadow=c.createRadialGradient(0,0,0,0,0,407);
   shadow.addColorStop(0,'#000e');shadow.addColorStop(1,'#0000');c.fillStyle=shadow;c.fillRect(-410,-410,820,820);c.restore();
   if(cy>0&&intro)leads();
   if(se>=0)feet();
   if(cy<=0)wheel();
   housing();
   if(se<0)feet();
   if(cy<=0&&intro){
     if(filmTime<=filmHold){
       openingLayer=surface(960,960,g=>g.drawImage(frame,0,0));layerScale=scale;grips.clear()
     }
     leads()
   }
   if(fixed){
     if(!still)still=surface(960,960,()=>{});
     still.getContext('2d').drawImage(frame,0,0);lastPose=pose
   }
   if(cy>0){glass();wheel()}
 }

 // Connector profiles are clockwise in rear-panel coordinates. +z runs into the enclosure.
 function boreGeometry(dx,dy){
   const proj=(x,y,z)=>[x+dx*z,y+dy*z];
   function rounded(x,y,w,h,r){
     const result=[];
     for(let i=0;i<4;i++)for(let j=0;j<=4;j++){
       const a=(i+j/4)*PI/2;
       result.push([x+(i===0||i===3?1:-1)*(w/2-r)+r*cos(a),y+(i<2?1:-1)*(h/2-r)+r*sin(a)])
     }
     return result
   }
   function extrude(points,z0,z1,inside,brightness){
     const pts=points.map(([x,y])=>[proj(x,y,z0),proj(x,y,z1)]);
     for(let i=0;i<points.length;i++){
       const j=(i+1)%points.length,ex=points[j][0]-points[i][0],ey=points[j][1]-points[i][1];
       const l=Math.hypot(ex,ey),sense=inside?1:-1;
       if(l<1e-5||sense*(ex*dy-ey*dx)<.002*l)continue;
       const [p,q]=pts[i],[r,s]=pts[j];
       const n=brightness*(1+.36*sense*ex/l-.17*sense*ey/l);
       const g=c.createLinearGradient(...p,...q);
       for(const [t,k] of (inside?[[0,1.9],[.085,.76],[.24,1],[.62,.45],[1,.09]]:[[0,.96],[.13,.7],[1,.2]]))g.addColorStop(t,gray(n*k));
       const wall=polygon([p,r,s,q]);fill(wall,g);line(wall,g,.56)
     }
   }
   function cavity(profile,depth,w,callback,mat=44){
     const path=polygon(profile);
     const xs=profile.map(p=>p[0]),ys=profile.map(p=>p[1]),x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
     const edge=finishMetal((x0+x1)/2,(y0+y1)/2,x1-x0,y1-y0);
     line(path,'#08090a',w+7);
     line(path,edge,w+2);
     c.save();c.clip(path);fill(path,'#050608');
     extrude(profile,0,depth,true,mat);
     c.save();c.translate(dx*depth,dy*depth);fill(path,'#0d0e10');line(path,'#050507',5);c.restore();
     callback();
     const shade=c.createLinearGradient(0,y0,0,y1);
     for(const [t,k] of [[0,.66],[.12,.21],[.48,0],[.88,.04],[1,.38]])shade.addColorStop(t,'rgba(0,0,0,'+k+')');
     fill(path,shade);
     c.restore();
     line(path,'#07080abf',1.45)
   }
   // Contact strips run along the upper and lower faces, ending just before the nose.
   function tongue(x,y,w,h,z0,z1,count){
     const body=rounded(x,y,w,h,Math.min(2,h*.45));
     extrude(body,z0,z1,false,70);
     const side=dy>=0?1:-1,level=y+side*h/2;
     const pitch=(w-14)/count;
     for(let i=0;i<count;i++){
       const a=x+(i-count/2+.24)*pitch,b=a+pitch*.45;
       if(abs(dy)>.006){
         const g=c.createLinearGradient(...proj(a,level,z0+1),...proj(a,level,z1));
         for(const [t,color] of [[0,'#c7ae80'],[.11,'#ebd7b6'],[.28,'#93774d'],[1,'#231d18']])g.addColorStop(t,color);
         fill(polygon([proj(a,level,z0+.8),proj(b,level,z0+.8),proj(b,level,z1),proj(a,level,z1)]),g)
       }
     }
     c.save();c.translate(dx*z0,dy*z0);
     const nose=c.createLinearGradient(0,y-h/2,0,y+h/2);
     for(const [t,k] of [[0,146],[.18,88],[.7,53],[1,21]])nose.addColorStop(t,gray(k));
     fill(polygon(body),nose);
     for(let i=0;i<count;i++)fill(rect(x+(i-(count-1)/2)*pitch,y+side*(h*.5-.85),pitch*.42,1.7,.32),'#b6a281');
     c.restore()
   }
   function ethernet(){
     const p=[[-311,-44],[-271,-44],[-271,-65],[-195,-65],[-195,-44],[-156,-44],[-156,64],[-311,64]];
     cavity(p,94,8,()=>{
       const slot=rounded(-233,47,114,34,2);
       extrude(slot,17,68,false,24);
       // One spring carrier, recessed with the copper tips inside the same slots at all angles.
       c.save();c.translate(dx*17,dy*17);c.clip(polygon(slot));
       fill(polygon(slot),'#1c1d20');
       for(let j=0;j<8;j++){
         const x=-275+j*12;
         fill(rect(x,48,8.5,35,1.8),'#060608');
         const gold=c.createLinearGradient(0,31,0,65);
         for(const [t,col] of [[0,'#473f33'],[.46,'#917857'],[.8,'#dbc297'],[1,'#655038']])gold.addColorStop(t,col);
         fill(rect(x,50,3.8,25,1.6),gold)
       }
       c.restore();
       for(const x of [-308,-159]){
         const tab=rounded(x,8,6,25,1.5);
         extrude(tab,5,39,false,68);
         c.save();c.translate(dx*5,dy*5);fill(polygon(tab),'#8f9193');c.restore()
       }
     },37)
   }
   return {rounded,cavity,tongue,ethernet}
 }

 // Coordinates on the end cap are in machining units (200 per world unit).
 const rect=(x,y,w,h,r=0)=>{const p=new Path2D();p.roundRect(x-w/2,y-h/2,w,h,r);return p};
 const polygon=pts=>{const p=new Path2D();pts.forEach(([x,y],i)=>i?p.lineTo(x,y):p.moveTo(x,y));p.closePath();return p};
 const fill=(p,color)=>{c.fillStyle=color;c.fill(p)};
 const line=(p,color,w)=>{c.lineWidth=w;c.strokeStyle=color;c.stroke(p)};
 function finishMetal(x,y,w,h){
   const f=c.createLinearGradient(x-w*.5,y-h*.3,x+w*.5,y+h*.35);
   for(const [t,col] of [[0,85],[.08,211],[.23,116],[.53,64],[.83,190],[.91,236],[1,107]])f.addColorStop(t,gray(col));
   return f
 }
 function legend(text,x,y,size=15,tone='#c1c2c4'){
   c.font='600 '+size+'px Arial, sans-serif';c.fillStyle=tone;c.textAlign='center';c.textBaseline='middle';c.fillText(text,x,y)
 }
 function rear(){
   c.save();c.scale(.005,.005);c.lineJoin='round';
   const dx=sy/cy,dy=se/(ce*cy);
   const {rounded,cavity,tongue,ethernet}=boreGeometry(dx,dy);
   // Clip each recessed layer to the aperture in front of it. The tongue, pins and back wall have different depths.
   function socket(path,x,y,w,h,fn,metal=5){
     line(path,'#09090a',metal+6);line(path,finishMetal(x,y,w,h),metal);
     c.save();c.clip(path);fill(path,'#39393b');
     function depth(z,draw){
       c.save();c.translate(dx*z,dy*z);draw();c.restore()
     }
     depth(3,()=>fill(path,'#111113'));depth(11,()=>fill(path,'#040406'));
     fn(depth);c.restore();
     line(path,'#0009',1.2)
   }
   // Back panel of the desktop Pro, viewed from the connector side.
   const ink='#e1e2e3';
   function portMark(x,y,kind){
     c.save();c.translate(x,y);c.lineCap='round';c.lineJoin='round';
     function trace(pts,w=1.65){
       const p=new Path2D();p.moveTo(...pts[0]);for(const pt of pts.slice(1))p.lineTo(...pt);
       line(p,ink,w)
     }
     if(kind==='ATX'){
       trace([[5,-5],[-5,-5],[-5,-1],[4,-1],[5,1],[5,5],[-5,5]],2);
       trace([[-3,1],[0,3],[3,1]],1.3)
     }else if(kind==='PWR'){
       fill(polygon([[-2,-6],[4,-6],[.6,-1],[5,-1],[-3,7],[-.6,1],[-5,1]]),ink)
     }else if(kind==='HID'){
       line(rect(0,0,10,12,4),ink,1.65);trace([[0,-5],[0,-1]]);trace([[-4.5,-1],[4.5,-1]])
     }else if(kind==='GbE'){
       trace([[0,-2],[0,1],[-5,1],[-5,3]]);trace([[0,1],[5,1],[5,3]]);
       for(const [a,b] of [[0,-4],[-5,5],[5,5]])line(rect(a,b,4,4,.65),ink,1.4)
     }else if(kind==='TF'){
       line(polygon([[-5,-3],[-1,-7],[5,-7],[5,7],[-5,7]]),ink,1.7);
       for(let i=0;i<4;i+=2)trace([[i,-5],[i,-2]],1)
     }else{
       trace([[-1,-5],[-6,-5],[-6,6],[5,6],[5,1]]);
       trace([[-2,2],[6,-6]]);
       trace(kind==='OUT'?[[1,-6],[6,-6],[6,-1]]:[[-2,-3],[-2,2],[3,2]]);
     }
     c.restore()
   }
   for(const [x,txt] of [[-56,'ATX'],[111,'PWR'],[280,'HID']]){
     cavity(rounded(x,-52,94,29,12),42,3.8,()=>tongue(x,-52,73,6,9,38,12));
     line(rect(x,-89,64,21,8),ink,1.75);portMark(x-21,-89,txt);legend(txt,x+7,-88,15,ink)
   }
   for(const [x,txt] of [[27,'USR'],[195,'RST']]){
     legend(txt,x,-88,15,ink);const hole=rect(x,-56,33,33,16);
     socket(hole,x,-56,32,32,depth=>depth(6,()=>{fill(rect(x,-56,25,25,12),'#222326');line(rect(x,-56,24,24,12),'#464649',1)}),1)
   }
   for(const [x,txt] of [[-2,'OUT'],[241,'IN']]){
     const shape=[[-76,15],[76,15],[81,21],[81,53],[60,74],[-60,74],[-81,53],[-81,21]];
     c.save();c.translate(x,0);
     cavity(shape,68,6,()=>tongue(0,45,119,10,14,60,19),52);
     legend(txt,9,-3,15,ink);portMark(txt==='OUT'?-16:-9,-4,txt);
     const lens=new Path2D();lens.arc(-110,87,12,0,Math.PI*2);
     fill(lens,'#08090b');line(lens,'#636466',1.5);
     c.restore()
   }
   ethernet();
   portMark(-252,95,'GbE');legend('GbE',-225,96,16,ink);fill(rect(-233,-88,166,35,3),'#08090a');
   const pins=['2R','2T','1R','1T','G'];
   for(let j=0;j<5;j++){
     let x=-294+j*30;
     legend(pins[j],x,-118,15,ink);
     fill(rect(x,-88,28,28,1),'#333438');socket(rect(x,-88,16,16,1),x,-88,16,16,z=>z(9,()=>fill(rect(x,-88,6,6),'#b2a489')),1.3)
   }
   cavity(rounded(244,111,143,17,7),38,2,()=>tongue(244,115,117,5,8,35,8),32);
   portMark(131,115,'TF');legend('TF',151,116,15,ink);c.restore()
 }
 // Aperture lips and the inset perforated heat spreader move independently with the view.
 function vents(){
   const sign=Math.sign(sy);
   c.save();basis(sign*1.901,0,.03,[0,0,-sign],[0,-1,0]);c.scale(.005,.005);
   const shift=-cy/abs(sy),lift=se/(abs(sy)*ce);
   const holes=new Path2D();
   for(let i=-11;i<=11;i++)holes.roundRect(21*i-5,-56,10,112,5);
   c.save();c.translate(0,1.8);fill(holes,'#ffffff3d');c.restore();
   fill(holes,'#080809');c.save();c.clip(holes);
   c.translate(shift*3,lift*3);fill(holes,'#030304');
   c.translate(shift*6,lift*6);
   c.fillStyle='#18191b';for(let j=-5;j<=5;j++)c.fillRect(-280,11*j,560,2);
   c.restore();c.restore()
 }

 // A single, continuous anodized extrusion, including the bottom beneath the etch.
 const grain=surface(900,760,g=>{
   const a=g.createImageData(900,760);let seed=157;
   for(let p=0;p<a.data.length;p+=4){
     seed=(Math.imul(seed,1664525)+1013904223)>>>0;
     const v=seed>2147483648?255:0;
     a.data[p]=a.data[p+1]=a.data[p+2]=v;const u=(p/4)%900,b=p/3600;
     a.data[p+3]=Math.min(1,u/96,(899-u)/96,b/54,(760-b)/54)*((seed>>>24)%(v?13:64))
   }
   g.putImageData(a,0,0)
 });
 function endcap(front){
   c.save();basis(0,0,front?1.692:-1.612,[front?1:-1,0,0],[0,-1,0]);
   const shell=rect(0,0,3.8,1.524,.36);
   c.clip(shell);fill(shell,finishMetal(0,0,3.8,1.524));
   const a=c.createLinearGradient(-1.85,-.8,1.85,.56);
   const shift=sy*(front?1:-1);
   for(const [p,n] of [[0,27],[.34+.31*shift,56],[1,19]])a.addColorStop(p,gray(n));
   fill(rect(0,0,3.787,1.51,.35),'#07080a');
   fill(rect(0,0,3.765,1.49,.34),a);
   line(rect(0,0,3.66,1.394,.284),'#090a0d',.015);
   line(rect(0,.009,3.681,1.417,.297),'#ffffff2e',.006);
   c.drawImage(grain,-1.9,-.762,3.8,1.524);
   if(front){
     for(const [grow,tone] of [[.055,'#121315'],[.043,'#616266'],[.034,'#28292b'],[.022,'#070809']])
       fill(rect(-.55,0,2.4+grow,1.215+grow,.215+grow*.6),tone);
     fill(rect(1.38,-.254, .974,.974,.486),'#0a0a0b');
     line(rect(1.38,-.254, .99,.99,.494),'#59595b',.009);
     c.save();c.translate(1.193,.488);c.scale(.005,.005);
     const badge=rect(0,0,153,43,9);
     line(badge,'#111214',6);fill(badge,'#343539');line(badge,'#747578',1.2);
     c.drawImage(grain,-76,-21,152,42);legend('KVM Pro',0,1,29,'#cacbce');c.restore()
   }else rear();
   c.restore()
 }
 function housing(){
   sweep(ring,-1.61,1.69,'z',(x,y,f,i,a,b,d)=>{
     const lit=.47*x+.88*y,reflex=Math.exp(-((f-.32)**2)/.013);
     const col=24+14*f+11*lit+32*reflex+5*y;
     const ex=d[0]-a[0],ey=d[1]-a[1],l=ex*ex+ey*ey||1;
     const k=((b[0]-a[0])*ex+(b[1]-a[1])*ey)/l;
     const g=c.createLinearGradient(...a,b[0]-ex*k,b[1]-ey*k);
     for(const [s,n] of [[0,14],[.008,col+11],[.019,col],[.024,10],[.028,col+8],[.04,col],[.27,col*.82],[.72,col*.96],[.954,col*.82],[.962,col+9],[.967,8],[.974,col+12],[.991,col],[1,16]])g.addColorStop(s,gray(n));
     return g
   });
   if(abs(se)>.002){
     c.save();bottomPlane(0,Math.sign(se)*.763,.04);
     c.drawImage(grain,-1.54,-1.63,3.08,3.26);c.restore();
     if(se<0)underside()
   }
   if(abs(sy)*ce>.004){
     c.save();basis(Math.sign(sy)*1.901,0,.04,[0,0,-Math.sign(sy)],[0,-1,0]);
     c.drawImage(grain,-1.63,-.402,3.26,.804);c.restore();vents()
   }
   if(abs(cy)*ce>.004)endcap(cy>0)
 }

 // All plugs use the same local axes as the sockets and housing.
 let filmTime=0,filmPose=0;
 const ramp=(a,b,t)=>ease(clamp((t-a)/(b-a)));
 const grips=new Map(),filmHold=3.54,filmLight=5.34;
 let openingLayer=null,layerScale=0;
 function releaseIntro(){openingLayer=null;grips.clear()}
 // A constant approach followed by a tangent-matched deceleration into the socket.
 function travel(left){
   const brake=.77,speed=4.05;
   if(left<=0)return 0;
   if(left>=brake)return speed*(left-brake*.5);
   const p=left/brake;
   return speed*brake*p*p*p*(1-.5*p)
 }
 function plug(x,y,kind,arrival){
   const lan=kind==='lan',hd=kind==='hdmi',gap=travel(arrival-filmTime);
   if(gap>0&&at(x+.48,y,-1.612-gap+.63)[0]>966)return;
   const width=lan?.68:hd?.868:.525,height=lan?.53:hd?.39:.226;
   const neck=hd?.83:lan?.78:.645,r=lan?.106:hd?.104:.071;
   const flange=-1.63-gap;
   const point=(u,v,z)=>at(x+u,y+v,flange-z);
   function sleeve(a,b,w,h,radius,polish=0){
     const path=[];
     for(let i=0;i<4;i++)for(let j=0;j<=3;j++){
       const t=(i+j/3)*PI/2;
       path.push([x+(i===0||i===3?1:-1)*(w/2-radius)+radius*cos(t),y+(i<2?1:-1)*(h/2-radius)+radius*sin(t)])
     }
     sweep(path,flange-b,flange-a,'z',(u,v,f,i,p,q)=>{
       const n=24+14*f+18*v+6*u+25*Math.exp(-((f-.52)**2)/.033);
       if(polish===2)return gray(n*.75);
       const g=c.createLinearGradient(...p,...q);
       const colors=polish===1?[80,192,109,173,88,204]:polish===2?[13,33,26,21,30,11]:[12,n+16,n,n*.83,n+7,12];
       [0,.054,.14,.81,.959,1].forEach((t,k)=>g.addColorStop(t,gray(colors[k]+(polish===1?v*30:0))));
       return g
     });
     c.save();basis(x,y,flange-(cy<0?b:a),[1,0,0],[0,-1,0]);
     fill(rect(0,0,w,h,radius),polish===1?'#656669':'#151618');
     line(rect(0,0,w-.009,h-.009,radius*.92),polish===1?'#bababe':'#454649',.007);
     c.restore()
   }
   function tip(){
     const length=Math.min(gap+.013,lan?.59:hd?.39:.32);
     if(gap<=0)return;
     const w=lan?.66:hd?.756:.422,h=lan?.45:hd?.246:.117;
     sleeve(-length,0,w,h,lan?.021:hd?.035:.055,1);
     if(lan){
       c.save();basis(x,y+.23,flange,[1,0,0],[0,0,1]);
       for(let j=-3.5;j<=3.5;j++)fill(rect(j*.062,length*.65,.033,length*.49,.008),'#c4ac79');
       c.restore();
       for(let j=0;j<3;j++){
         c.save();basis(x+.331,y,flange,[0,0,1],[0,-1,0]);
         fill(rect(length*.51,(j-1)*.097,length*.78,.049,.012),'#2b2c2f');c.restore()
       }
     }
   }
   function grip(){
     sleeve(0,neck,width,height,.07);
     // A shallow parting line around the grip, with a satin inset on its side.
     c.save();basis(x+width/2+.001,y,flange,[0,0,-1],[0,-1,0]);
     fill(rect(neck*.52,0,neck*.71,height*.43,.026),'#101113');
     line(rect(neck*.52,0,neck*.71,height*.43,.026),'#58595a',.005);
     for(let j=0;j<5;j++)fill(rect(neck*(.375+.07*j),0,.012,height*.25,.005),'#4d4e50');
     c.restore();
     if(lan){
       const tab=polygon([point(.162,height/2,0),point(.162,height/2+.124,.46),point(.162,height/2+.096,.51),point(.162,height/2,.27)]);
       fill(tab,'#5e6062');line(tab,'#222326',1.2)
     }
   }
   function boot(){
     const radius=r*1.35;
     sleeve(neck,neck+.352,radius*2,radius*2,radius,2);
     for(let i=0;i<5;i++){
       const j=cy<0?i:4-i,rr=radius*(1.12-.052*j),z=neck+.018+.065*j;
       sleeve(z,z+.041,2*rr,2*rr,rr)
     }
   }
   function wire(){
     const a=point(0,0,neck+.335),b=point(0,0,neck+.9),q=point(x*.2,y*.28-.32,neck+3.1),end=point(x*.13,y*.56-.28,neck+14);
     const cord=new Path2D();cord.moveTo(...a);cord.bezierCurveTo(...b,...q,...end);
     c.save();c.lineCap='round';
     for(const [k,n] of [[1.03,5],[.94,23],[.81,31],[.67,41],[.57,37],[.43,28],[.36,26],[.22,29]]){
       c.save();c.translate(0,-scale*r*(1-k)*.57);
       line(cord,gray(n),2*r*scale*k);c.restore()
     }
     c.setLineDash([.95,2.4]);line(cord,'#ffffff0d',1.68*r*scale);c.restore()
   }
   if(filmTime<=filmHold){
     // The camera is fixed during insertion. Only the exposed metal and flexing cable need redrawing.
     const p=point(0,0,0);
     if(!grips.has(kind)){
       const main=c,oldX=X0,oldY=Y0;
       try{
         X0+=84-p[0];Y0+=96-p[1];
         grips.set(kind,surface(324,250,g=>{c=g;grip();boot()}))
       }finally{c=main;X0=oldX;Y0=oldY}
     }
     tip();c.drawImage(grips.get(kind),p[0]-84,p[1]-96);wire()
   }else if(cy<0){grip();boot();wire()}else{wire();boot();grip()}
 }
 function leads(){
   if(!intro||filmTime>5.56)return;
   c.save();c.globalAlpha=1-ramp(5.01,5.55,filmTime);
   plug(-1.4,.26,'usb',1.125);
   plug(-1.205,-.222,'hdmi',1.54);
   plug(-.555,.26,'usb',1.96);
   plug(.01,-.222,'hdmi',2.4);
   plug(.28,.26,'usb',2.86);
   plug(1.165,-.044,'lan',3.42);
   c.restore()
 }
 function opening(t){
   filmTime=t;
   const pan=ramp(filmHold,6.14,t);
   filmPose=pan;
   if(t>filmHold&&openingLayer)releaseIntro();
   const a=2.54*(1-pan),e=.225+.115*sin(PI*pan)-.147*pan;
   const shot=t<filmHold?'cables':'turn';
   if(box.dataset.shot!==shot)box.dataset.shot=shot;
   boot=filmLight;elapsed=t;
   if(a<PI/2)screen(t);
   paint(a,e);
   if(t>=6.14){az=0;tilt=.078;finish(true)}
 }
 // A decoded frame replaces the vector intro only when both clocks agree.
 // Keep the live canvas under it for immediate interaction and offline fallback.
 let film=null,playing=false,progressAt=0,lastMediaTime=-1,aligned=false,priming=0;
 function dropFilm(){
   const v=film;film=null;playing=false;
   if(!v)return;
   v.pause();v.removeAttribute('src');v.load();v.remove()
 }
 function startFilm(){
   const v=document.createElement('video');
   if(!v.canPlayType('video/mp4; codecs="avc1.640020"')||navigator.connection?.saveData)return;
   film=v;v.muted=true;v.defaultMuted=true;v.playsInline=true;v.preload='auto';
   v.setAttribute('aria-hidden','true');v.disablePictureInPicture=true;
   v.style.cssText='display:block;position:absolute;inset:50% auto auto 50%;transform:translate(-50%,-50%);width:100%;height:auto;max-width:none;aspect-ratio:1;pointer-events:none;opacity:0;transition:none;object-fit:contain';
   if(getComputedStyle(box).position==='static')box.style.position='relative';
   box.append(v);
   v.addEventListener('error',()=>{if(v===film)dropFilm()});
   v.addEventListener('ended',()=>{if(v===film&&intro)opening(6.14)});
   v.src=new URL('./tid-opening.mp4',import.meta.url).href;
   // Let the first housing frame reach the compositor before starting playback.
   priming=performance.now();
   requestAnimationFrame(()=>requestAnimationFrame(()=>{
     if(v===film&&show())v.play().catch(()=>{if(v===film)dropFilm()})
   }))
 }
 function filmTick(ts,dt){
   const v=film;
   if(v&&!playing&&!filmTime&&v.currentTime===0&&ts-priming<135)return;
   if(v&&!playing&&!v.seeking&&v.readyState>=2&&v.currentTime>0){
     if(!aligned&&filmTime-v.currentTime>.045){
       aligned=true;v.currentTime=Math.min(6.12,filmTime+.035)
     }else if(v.currentTime>=filmTime-.04){
       playing=true;progressAt=ts;v.className='front';v.style.opacity='1';
       releaseIntro()
     }
   }
   if(v&&playing){
     if(v.currentTime!==lastMediaTime){lastMediaTime=v.currentTime;progressAt=ts}
     if(v.ended||v.currentTime>=6.14){opening(6.14);return}
     if(ts-progressAt<400){
       elapsed=filmTime=v.currentTime;
       const shot=filmTime<filmHold?'cables':'turn';
       if(box.dataset.shot!==shot)box.dataset.shot=shot;
       return
     }
     dropFilm()
   }
   opening(Math.min(6.14,filmTime+dt))
 }

 function start(){
   started=true;
   if(reduce.matches){finish();return}
   opening(0);startFilm();wake()
 }

 const light='#f2f6ff';
 function stroke(ctx,p,w=3,col=light){ctx.lineWidth=w;ctx.lineCap='round';ctx.lineJoin='round';ctx.strokeStyle=col;ctx.stroke(p)}
 function home(t){
     for(let i=-8;i<=8;i++){
       d.beginPath();
       for(let x=0;x<=720;x+=8){
         const y=180+8*i+25*Math.sin(x/86+t*1.6+i*.16)+13*Math.cos(x/49-t*.95-i*.08);
         d.lineTo(x,y)
       }
       d.lineWidth=1.6;d.strokeStyle='rgba(187,203,227,'+(.55-.035*Math.abs(i))+')';d.stroke()
     }
     const shade=d.createLinearGradient(0,0,720,0);
     for(const [a,b] of [[0,0],[.205,0],[.31,1],[.69,1],[.795,0],[1,0]])shade.addColorStop(a,'rgba(6,7,9,'+b+')');
     d.fillStyle=shade;d.fillRect(0,0,720,360);
     d.save();d.translate(220,130);d.scale(2.8,2.8);d.fillStyle=light;d.shadowColor='#959fb6';d.shadowBlur=15;d.fill(logo);d.restore()
   }

 // One persistent LCD. Morph paths in place, keeping the dial ticks and page markers fixed.
 function sample(points,n=64){
   const lengths=[0];
   for(let i=1;i<points.length;i++){
     const [x,y]=points[i],p=points[i-1];
     lengths.push(lengths[i-1]+Math.hypot(x-p[0],y-p[1]))
   }
   return Array.from({length:n},(_,i)=>{
     const s=lengths.at(-1)*i/(n-1);
     let k=1;while(k<points.length-1&&lengths[k]<s)k++;
     const u=(s-lengths[k-1])/(lengths[k]-lengths[k-1]||1);
     return points[k-1].map((x,j)=>x+(points[k][j]-x)*u)
   })
 }
 function arcPoints(x,y,r,a,b){
   return Array.from({length:29},(_,i)=>[x+r*cos(a+(b-a)*i/28),y+r*sin(a+(b-a)*i/28)])
 }
 function rectPoints(x,y,w,h,r){
   const points=[[x,y-h]];
   for(let k=0;k<4;k++)points.push(...arcPoints(x+(k===0||k===1?w-r:r-w),y+(k===0||k===3?r-h:h-r),r,(k-1)*PI/2,k*PI/2));
   points.push(points[0]);return points
 }
 const shapes=[
   [rectPoints(0,0,50,33,8),[[-46,-27],[0,6],[46,-27]],[[0,6],[0,6]]],
   [rectPoints(0,17,40,29,8),[[-25,-12],...arcPoints(0,-29,25,PI,TAU),[25,-12]],[[0,11],[0,24]]],
   [arcPoints(0,0,47,-PI/2,1.5*PI),[[0,-27],[0,0],[20,12]],[[0,0],[0,0]]],
   [[[0,-51],[42,-35],[42,0],[37,20],[23,38],[0,52],[-23,38],[-37,20],[-42,0],[-42,-35],[0,-51]],[[-19,-10],[19,-10]],[[0,-10],[0,18]]]
 ].map(paths=>paths.map(p=>sample(p)));
 let icon=shapes[0],origin=icon,label=1,heading=1,open=0,sourceOpen=0;
 function screen(t){
   d.clearRect(0,0,720,360);
   if(notice){statusFace(t);return}
   const p=ease(phase);
   open=sourceOpen+((stage?1:0)-sourceOpen)*p;
   if(open<.5){
     const u=1-open*2;
     d.save();d.translate(360,180);d.scale(u,u);d.translate(-360,-180);
     home(t);d.restore();return
   }
   const size=2*open-1;
   if(size<.001)return;
   d.save();d.translate(360,180);d.scale(size,size);d.translate(-360,-180);
   d.save();d.translate(184,180);
   for(let j=0;j<68;j++){
     const a=j*PI/34;
     d.globalAlpha=.22+.76*(.5+.5*cos(a-t*1.75))**5;
     d.fillStyle=light;d.fillRect(101,-1.7,j%17===0?19:11,3.4);d.rotate(PI/34)
   }
   d.globalAlpha=1;d.beginPath();d.arc(0,0,88,t*1.5,t*1.5+4.4);d.strokeStyle='#cdd5e9';d.lineWidth=3.6;d.stroke();
   const goal=shapes[heading-1];
   icon=p===1?goal:origin.map((line,i)=>line.map(([x,y],j)=>{
     const b=goal[i][j];return [x+(b[0]-x)*p,y+(b[1]-y)*p]
   }));
   icon.forEach((line,i)=>{
     if(i===2&&Math.abs(line.at(-1)[1]-line[0][1])<1)return;
     const path=new Path2D();path.moveTo(...line[0]);for(let k=1;k<line.length;k++)path.lineTo(...line[k]);
     if(!i)path.closePath();stroke(d,path,7.5)
   });
   d.restore();
   if(p>=.5)label=heading;
   d.save();d.translate(494,142);
   d.fillStyle=light;d.textAlign='center';d.textBaseline='middle';d.font='500 79px system-ui, sans-serif';
   d.fillText(['','ID','KEY','2FA','TID'][label],0,0);d.restore();
   for(let j=0;j<4;j++){
     const active=(abs(stage-1-prev)>1.5)?(j===stage-1?p:j===Math.round(prev)?1-p:0):Math.max(0,1-abs(pos-j));d.fillStyle=gray(105+141*active);d.beginPath();
     d.arc(380+78*j,235,10+active*(4+sin(3*t)),0,TAU);d.fill()
   }
   d.restore()
 }

 let held=null,manual=false,az=0,tilt=.068,aimYaw=0,aimTilt=.068;
 let locked=false,hoverX=0,hoverY=0,gestureSum=0,lastPacket=-Infinity;
 const steps=[];
 let returnToFront=false,phase=1,turnRate=0,mouseDriven=false;
 const wrap=a=>Math.atan2(sin(a),cos(a));
 const limitTilt=v=>Math.min(1.47,Math.max(-PI/2,v));
 function center(){
   manual=false;locked=false;held=null;hoverX=hoverY=0;az=wrap(az);change(0)
 }
 function change(k,step){
   if(done)return;
   clearStatus();
   if(intro){finish();boot=elapsed-.6}
   if(!step){steps.length=0;mouseDriven=false;returnToFront=false}
   if(k===stage){box.dataset.shot=fields[k];wake();return}
   sourceOpen=open;origin=icon;
   if(k){heading=k;if(!stage){icon=origin=shapes[k-1];label=k}}
   prev=pos;
   if(!step)aim=dial+wrap(k*PI/4-dial);
   else if(!step.direct)aim+=PI/4*step.sign;
   phase=0;anim=elapsed;stage=k;box.dataset.shot=fields[k];wake()
 }
 function cycle(sign){
   if(notice){clearStatus();stage=0;open=0;phase=1}
   mouseDriven=true;
   steps.push({sign,direct:held?.kind==='wheel'&&held.moved});
   wake()
 }
 let paintDue=0;
 function tick(ts){
   raf=0;if(!show())return;
   // Independent 60 Hz canvas clock, including on 120/144/180 Hz displays.
   if(!reduce.matches&&stamp&&ts+.65<paintDue){wake();return}
   paintDue=(!stamp||ts>paintDue+17?ts:paintDue)+1000/60;
   const dt=stamp?Math.min(.075,(ts-stamp)/1000):0;stamp=ts;
   if(intro){filmTick(ts,dt);wake();return}
   if(!reduce.matches)elapsed+=dt;
   if(phase===1&&steps.length){
     const step=steps.shift();
     change(stage===0?(step.sign>0?1:4):1+(stage-1+step.sign+4)%4,step)
   }
   // An endpoint always gets its own painted frame before the following detent starts.
   const duration=steps.length?Math.max(.042,.128/(steps.length+.25)):mouseDriven?.18:.285;
   phase=reduce.matches?1:Math.min(1,phase+dt/duration);
   const z=ease(phase);
   const speed=held?.kind==='wheel'&&held.moved?44:steps.length?34:19;
   const error=dial-aim,v=turnRate+speed*error,f=Math.exp(-speed*dt);
   dial=reduce.matches?aim:aim+(error+v*dt)*f;turnRate=reduce.matches?0:(turnRate-speed*v*dt)*f;
   pos=prev+((stage?stage-1:prev)-prev)*z;
   const autoYaw=mouseDriven?0:[0,-.078,.074,-.048,.052][stage],sway=reduce.matches||mouseDriven?0:(stage?.016:.044)*sin(.55*elapsed);
   const target=manual?aimYaw:autoYaw+hoverX+sway;
   const targetPitch=manual?aimTilt:.078+.04*abs(autoYaw/.2)+hoverY+(reduce.matches||mouseDriven?0:.014*sin(.91*elapsed));
   const rate=(held?.kind==='body'||held?.kind==='screen')?38:manual?9:4.7;
   const k=reduce.matches?1:1-Math.exp(-dt*rate);
   if(returnToFront&&abs(az)<.03&&abs(tilt-.078)<.03)returnToFront=false;
   if(!returnToFront&&(locked||held?.kind==='wheel'||mouseDriven)&&!manual){velocity=0}
   else if(manual){
     az+=(target-az)*k;tilt+=(targetPitch-tilt)*k;velocity=0
   }else{
     const delta=wrap(az-target),slope=velocity+4.4*delta,decay=Math.exp(-4.4*dt);
     az=reduce.matches?target:target+(delta+slope*dt)*decay;
     velocity=reduce.matches?0:(velocity-4.4*slope*dt)*decay;
     tilt+=(targetPitch-tilt)*k
   }

   if(cy*ce>.002||!displayOn)screen(elapsed);
   paint(az,tilt);
   displayOn=true;
   confirmStatus();
   if(steps.length||!reduce.matches&&(!manual||held||abs(tilt-targetPitch)+abs(az-target)>.0001||cy*ce>.012||elapsed-anim<1.5))wake()
 }
 function wake(){if(show()&&!raf)raf=requestAnimationFrame(tick)}
 function finish(natural=false){
   if(done||!intro)return;
   intro=false;dropFilm();releaseIntro();stamp=natural?stamp:0;boot=natural?filmLight:elapsed-.6;
   box.dataset.shot=fields[stage];wake()
 }
 function point(e){
   const b=frame.getBoundingClientRect();
   return [(e.clientX-b.x)*960/b.width,(e.clientY-b.y)*960/b.height]
 }
 function hit([x,y]){
   if(!knobXY||intro)return 'empty';
   if(cy*ce>.27){
     if(Math.hypot(x-knobXY[0],y-knobXY[1])<.458*scale)return 'wheel';
     const a=(x-frontMap[0])/(cy*scale),b=((y-frontMap[1])/scale-se*sy*a)/ce;
     if(!notice&&stage&&b>.54&&b<.9){
       const j=Math.round((a/.003-380)/78);
       if(j>=0&&j<=3&&abs(a/.003-(380+78*j))<39)return j+1
     }
     if(a>-.1&&a<2.26&&b>-.06&&b<1.14)return 'screen'
   }
   return abs(x-X0)<=bodyBounds[0]+5&&abs(y-Y0)<=bodyBounds[1]+6?'body':'empty'
 }
 function engage(e){
   const p=point(e);
   if(intro&&abs(p[0]-480)<417&&abs(p[1]-480)<210){
     finish();boot=elapsed-.6;screen(elapsed);paint(az,tilt)
   }
   return p
 }
 function dragStart(e){
   if(!e.isPrimary||e.button!==0)return;
   const [x,y]=engage(e),kind=hit([x,y]);
   if(kind==='empty'){if(!intro)center();return}
   locked=kind!=='body';
   held={id:e.pointerId,x,y,kind,ax:az,ay:tilt,lastAngle:Math.atan2(y-knobXY[1],x-knobXY[0]),sum:0,moved:false};
   box.setPointerCapture(e.pointerId);box.style.cursor=kind==='body'?'grabbing':'pointer';wake()
 }
 function dragMove(e){
   const [x,y]=point(e);
   if(!held){
     const kind=hit([x,y]);
     locked=kind==='wheel'||typeof kind==='number';
     box.style.cursor=kind==='empty'?'default':kind==='body'?'grab':'pointer';
     if(!manual&&!intro&&!reduce.matches&&e.pointerType==='mouse'){
       hoverX=kind==='body'?(x-480)/4600:0;
       hoverY=kind==='body'?(480-y)/3800:0
     }
     return
   }
   if(held.id!==e.pointerId)return;
   const dx=x-held.x,dy=y-held.y;
   if(!held.moved&&Math.hypot(dx,dy)<8)return;
   held.moved=true;
   if(held.kind==='body'||held.kind==='screen'){
     manual=true;returnToFront=false;aimYaw=held.ax-dx*.0064;aimTilt=limitTilt(held.ay+dy*.00465)
   }else if(held.kind==='wheel'){
     const angle=Math.atan2(y-knobXY[1],x-knobXY[0]);
     if(Math.hypot(x-knobXY[0],y-knobXY[1])<scale*.1){held.lastAngle=null;return}
     const delta=held.lastAngle===null?0:wrap(angle-held.lastAngle);
     held.lastAngle=angle;aim+=delta;held.sum+=delta;
     while(abs(held.sum)>=PI/4){const step=Math.sign(held.sum);held.sum-=step*PI/4;cycle(step)}
   }
   wake()
 }
 function dragEnd(e){
   if(!held||e.pointerId!==held.id)return;
   const h=held;held=null;
   if(h.kind==='wheel'&&h.moved){
     const n=Math.sign(h.sum)*Math.round(abs(h.sum)/(PI/4));
     aim+=n*PI/4-h.sum;
     if(n){held=h;cycle(n);held=null}
     locked=true
   }
   if(box.hasPointerCapture(e.pointerId))box.releasePointerCapture(e.pointerId);
   box.style.cursor='grab';
   if(e.type==='pointerup'){
     if(!h.moved){
       if(typeof h.kind==='number')change(h.kind);
       else if(h.kind==='screen'){if(notice){clearStatus();change(1)}else cycle(1)}
       else if(h.kind==='wheel')cycle(1);
       else if(h.kind==='body')center()
     }else if((h.kind==='body'||h.kind==='screen')&&aimTilt<-1.02){
       aimYaw-=wrap(aimYaw);aimTilt=-PI/2
     }
   }
   wake()
 }
 function roll(e){
   if(e.ctrlKey||!e.deltaY||hit(engage(e))==='empty')return;
   locked=true;
   e.preventDefault();
   const now=e.timeStamp;
   if(now-lastPacket>140)gestureSum=0;
   lastPacket=now;
   const delta=e.deltaY*(e.deltaMode===1?32:e.deltaMode===2?100:1);
   if(gestureSum*delta<0)gestureSum=0;
   gestureSum+=delta;
   const unit=e.deltaMode===1?96:100;
   const count=Math.floor((abs(gestureSum)+.001)/unit);
   if(!count&&abs(delta)<48)return;
   if(manual&&cy*ce<.55){manual=false;locked=false;hoverX=hoverY=0;az=wrap(az);returnToFront=true}
   const sign=Math.sign(gestureSum);
   for(let j=0;j<Math.max(1,count);j++)cycle(sign);
   gestureSum=count?gestureSum-count*unit*sign:0;
 }
 function keyboard(e){
   if(e.altKey||e.ctrlKey||e.metaKey||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Enter',' ','Escape','Home'].includes(e.key))return;
   e.preventDefault();
   locked=false;if(intro)finish();
   if(e.key==='Home'||e.key==='Escape')center();
   else if(e.key==='Enter'||e.key===' '){if(cy*ce<.55){az=wrap(az);hoverX=hoverY=0;returnToFront=true}manual=false;cycle(e.shiftKey?-1:1)}
   else{
     if(!manual){aimYaw=az;aimTilt=tilt;manual=true}
     if(e.key==='ArrowDown'){aimTilt=-PI/2;aimYaw-=wrap(aimYaw)}
     if(e.key==='ArrowUp')aimTilt=.06;
     if(e.key==='ArrowRight')aimYaw+=.35;
     if(e.key==='ArrowLeft')aimYaw-=.35;
     wake()
   }
 }
 function leave(){if(held?.kind==='wheel')return;locked=false;hoverX=hoverY=0}

 // Display only public form feedback. Never copy input contents onto the product screen.
 let notice=null,tracked=null,noticeAt=0,expiry=0;
 function clearStatus(){
   notice=null;
   if(expiry)clearTimeout(expiry);
   expiry=0
 }
 function notify(kind,text,source=null){
   if(done||!show())return;
   if(intro)finish();
   manual=false;locked=false;mouseDriven=false;held=null;steps.length=0;
   az=wrap(az);hoverX=hoverY=0;velocity=0;
   clearStatus();noticeAt=performance.now();
   notice={kind,text,source};box.dataset.shot=kind;
   if(kind==='waiting')expiry=setTimeout(()=>{if(notice?.kind==='waiting')center()},15000);
   wake()
 }
 function statusFace(t){
   const {kind,text}=notice,waiting=kind==='waiting',error=kind==='error';
   const color=error?'#ff7973':light;
   const start=reduce.matches?1:ease(clamp((performance.now()-noticeAt)/190));
   d.save();d.translate(360,120);d.scale(.9+.1*start,.9+.1*start);
   d.lineCap='round';d.lineJoin='round';
   d.lineWidth=5;d.strokeStyle=waiting?'#414145':color;d.beginPath();d.arc(0,0,50,0,TAU);d.stroke();
   if(waiting){d.strokeStyle=light;d.beginPath();d.arc(0,0,50,4*t,4*t+2.25);d.stroke()}
   else if(error){
     stroke(d,new Path2D('M0 -23V6'),8,color);d.fillStyle=color;d.beginPath();d.arc(0,24,4.7,0,TAU);d.fill()
   }else{stroke(d,new Path2D('M0 22V-5M0 -23V-22'),8)}
   d.restore();
   d.save();d.fillStyle='#fafafa';d.textAlign='center';d.textBaseline='middle';
   const words=text.split(/\s+/);let lines;
   for(let size=box.clientWidth<456?64:54;size>=30;size-=2){
     d.font='550 '+size+'px system-ui, sans-serif';lines=[''];
     for(const word of words){
       const i=lines.length-1,proposal=lines[i]?lines[i]+' '+word:word;
       if(lines[i]&&d.measureText(proposal).width>630)lines.push(word);
       else lines[i]=proposal
     }
     if(lines.length===1||lines.length===2&&size<=52)break
   }
   if(lines.length>2){lines=lines.slice(0,2);lines[1]+='…'}
   lines.forEach((v,i)=>d.fillText(v,360,(lines.length===1?238:211)+i*56,630));d.restore()
 }
 // Route transient guest messages before the first layout following the DOM update.
 function guestLayout(panel,note){
   const guest=!!panel?.querySelector('.tid-options');
   if(!panel)return;
   const canShow=guest&&box.clientWidth>=290&&box.clientHeight>=148;
   panel.classList.toggle('tid-guest-space',guest&&!canShow);
   if(!guest||!note||note.querySelector('a,button,input'))return false;
   const short=note.textContent.trim().length<=(box.clientWidth>=456?60:30);
   note.classList.toggle('tid-lcd-only',canShow&&short);
   note.classList.toggle('tid-guest-fallback',!canShow&&short);
   return true
 }
 function confirmStatus(){
   const src=notice?.source;
   if(!src?.isConnected||!src.classList.contains('tid-note'))return;
   if(src.closest('.nk-inner')?.querySelector('.tid-options'))return;
   if(box.clientWidth>=290&&box.clientHeight>=148&&cy*ce>.9&&notice.text.length<=(box.clientWidth>=456?54:24)&&!src.querySelector('a,button,input')){
     if(!src.classList.contains('tid-lcd-only'))src.classList.add('tid-lcd-only')
   }else if(src.classList.contains('tid-lcd-only'))src.classList.remove('tid-lcd-only')
 }
 function syncStatus(){
   const panel=document.querySelector('.nk-entry .nk-inner');
   const note=panel?.querySelector('.tid-note');
   guestLayout(panel,note);
   const bad=panel?.querySelector('.ant-form-item-explain-error,.ant-form-item-has-error,[aria-invalid="true"]');
   const src=bad||note;
   if(!src){
     if(tracked&&notice?.source===tracked.source)center();
     tracked=null;return
   }
   const errors=panel.querySelectorAll('.ant-form-item-has-error');
   const field=bad?.closest('.ant-form-item')?.querySelector('label')?.textContent?.trim();
   const hint=errors.length>1?'Проверьте поля':({'Почта':'Проверьте почту','Пароль':'Проверьте пароль','Код 2FA':'Проверьте код 2FA'}[field]||'Проверьте поля');
   const text=src===note?(note.querySelector('div')||note).textContent.trim().replace(/^[!✓]\s*/,'').replace(/\.$/,''):hint;
   if(!text)return;
   if(tracked?.source===src&&tracked.text===text)return;
   tracked={source:src,text};
   notify(src===note&&note.classList.contains('good')?'info':'error',text,src)
 }
 function pending(form){
   if(!form)return;
   if(form.matches?.('.tid-option')&&notice?.kind==='waiting')return;
   tracked=null;
   notify('waiting','Проверка…');
   requestAnimationFrame(()=>{if(!done)syncStatus()})
 }
 function invalid(e){
   if(e.target.closest?.('.nk-entry .nk-inner'))notify('error','Проверьте поля')
 }
 function focus(e){
   const f=e.target;if(!(f instanceof HTMLInputElement)||!f.closest('.nk-entry .nk-inner'))return;
   if(e.type==='input'&&(f!==document.activeElement||!notice))return;
   if(held||box.matches(':active'))return;
   if(e.type==='focusin'&&notice?.kind==='error'&&performance.now()-noticeAt<250)return;
   manual=false;az=wrap(az);leave();
   const r=f.autocomplete+' '+f.name+' '+f.id;
   change(f.type==='password'||/password/i.test(r)?2:/one-time-code|otp|totp|verification|verify|code/i.test(r)||f.inputMode==='numeric'||f.type==='tel'||f.type==='number'||f.maxLength===6?3:1)
 }
 function click(e){
   if(box.contains(e.target))return;
   const b=e.target.closest?.('.nk-inner button');
   if(b){
     manual=false;leave();
     if(b.matches('.nk-primary,.tid-option'))pending(b);
     else change(b.matches('.tid-request')?4:0);
     return
   }
   if(e.target instanceof HTMLInputElement){focus(e);return}
   if(e.target.closest?.('button,textarea,select,a,label,.ant-input-affix-wrapper,.ant-input-group'))return;
   if(!intro)center()
 }
 function submit(e){pending(e.target.closest?.('.nk-entry .nk-inner'))}
 function reset(){tracked=null;if(!intro)center();queueMicrotask(syncStatus)}
 function resize(){
   if(!show()){if(film)film.pause();tracked=null;syncStatus();cancelAnimationFrame(raf);raf=stamp=0;return}
   if(film&&film.paused&&!film.ended)film.play().catch(dropFilm);
   if(!started){if(stage||notice){started=true;finish();wake()}else start()}
   else if(reduce.matches){finish();wake()}
   else wake();
   syncStatus();confirmStatus()
 }
 function liveNote(){return document.querySelector('.nk-inner .tid-note.tid-lcd-only')}
 const ro=new ResizeObserver(resize);ro.observe(box);
 const watch=new MutationObserver(records=>{
   if(!done&&records.some(r=>r.target.closest?.('.nk-inner,.nk-body')||r.type==='childList'))syncStatus()
 });
 watch.observe(document,{childList:true,subtree:true,characterData:true,attributes:true,attributeFilter:['aria-invalid','class']});
 const listeners=[[box,'pointerdown',dragStart],[box,'pointermove',dragMove],[box,'pointerup',dragEnd],[box,'lostpointercapture',dragEnd],[box,'pointercancel',dragEnd],[box,'pointerleave',leave],[box,'wheel',roll],[box,'keydown',keyboard],[document,'invalid',invalid],[document,'input',focus],[document,'focusin',focus],[document,'click',click],[document,'submit',submit],[document,'visibilitychange',resize],[reduce,'change',resize],[window,'hashchange',reset]];
 for(const [target,event,fn] of listeners)target.addEventListener(event,fn,true);
 resize();
 return ()=>{
   done=true;dropFilm();ro.disconnect();watch.disconnect();clearStatus();cancelAnimationFrame(raf);
   for(const [target,event,fn] of listeners)target.removeEventListener(event,fn,true);
   liveNote()?.classList.remove('tid-lcd-only');box.remove()
 }
}

let artwork,stop,teardown,leaving=false;
function dispose(){
  stop?.();stop=null;artwork?.remove();artwork=null;leaving=false
}
function keepScene(){
  clearTimeout(teardown);
  if(!artwork){
    const root=document.createElement('div');
    root.className='nk-entry tid-stage';
    root.setAttribute('aria-hidden','true');
    const add=(parent,tag,cls,label)=>{
      const node=document.createElement(tag);
      if(cls)node.className=cls;
      if(label)node.textContent=label;
      parent.appendChild(node);
      return node
    };
    const scene=add(root,'section','nk-scene');
    const brand=add(scene,'div','nk-stamp');
    add(brand,'span','','NANO');add(brand,'b','','KVM');add(brand,'small','','PRO');
    const canvas=add(scene,'canvas','tid-knot');
    document.body.appendChild(root);
    artwork=root;stop=motion(canvas)
  }
  artwork.classList.remove('tid-gap');
  leaving=false;
  return ()=>{
    artwork?.classList.add('tid-gap');
    teardown=setTimeout(dispose,location.hash.startsWith('#/auth/')?1100:0)
  }
}

const screens={
  password:()=>import('./reset-password-gEGedDmh.js'),
  factor:()=>import('./setup-DOrc-C4Q.js'),
  login:()=>import('./login-DLSUI3a3.js')
};
export function changePage(page,go){
  if(leaving)return;
  const panel=document.querySelector('main.nk-entry .nk-inner');
  if(!panel){go();return}
  leaving=true;
  const next=screens[page]().catch(()=>{});
  const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches;
  const current=location.hash;
  const exit=!reduced && panel.animate ? panel.animate(
    [{opacity:1,transform:'translateX(0)'},{opacity:0,transform:'translateX('+(page==='login'?10:-10)+'px)'}],
    {duration:125,easing:'cubic-bezier(.36,0,.68,.5)',fill:'forwards'}) : null;
  Promise.all([exit?.finished.catch(()=>{}),Promise.race([next,new Promise(r=>setTimeout(r,220))])]).then(()=>{
    if(!panel.isConnected||current!==location.hash){leaving=false;exit?.cancel();return}
    go();
    setTimeout(()=>{if(panel.isConnected){leaving=false;exit?.cancel()}},850)
  })
}
export function makeFrame(React){
  const el=React.createElement;
  function Graphic(){
    React.useLayoutEffect(keepScene,[]);
    React.useEffect(()=>{
      const timer=setTimeout(()=>{
        if(location.hash.startsWith('#/auth/login')){
          screens.password().catch(()=>{});screens.factor().catch(()=>{})
        }else if(location.hash.startsWith('#/auth/'))screens.login().catch(()=>{})
      },350);
      return ()=>clearTimeout(timer)
    },[]);
    return el('div',{className:'tid-spacer','aria-hidden':true})
  }

  return function Frame({title,description,error,notice,children,screen,online=true,recovery=false}){
    if(/^Вход (в|на) (NanoKVM|NKVM)$/i.test(title)){title='Вход на NKVM';description=''}
    const tag=screen||title;
    React.useEffect(()=>{document.title=title==='Вход на NKVM'?'TID Guard':title+' · TID Guard'},[title]);
    return el('main',{className:'nk-entry'+(recovery?' tid-recovery':'')},
      el(Graphic),
      el('section',{className:'nk-body'},
        el('header',{className:'nk-top'},
          el('span',{className:'nk-mark'},'NanoKVM ',el('b',null,'PRO')),
          el('div',{className:'tid-brand','aria-label':'TID Guard'},
            el('svg',{width:100,height:36,viewBox:'0 0 100 36',fill:'currentColor','aria-hidden':true},
               el('path',{d:'M3 0H41L38 8H25V36H15V8H0ZM44 0H54V36H44ZM61 0H79C92 0 100 6 100 18S92 36 79 36H61V14H71V28H79C86 28 90 25 90 18S86 8 79 8H58Z'})),el('strong',null,'Guard'))),
        el('div',{className:'nk-inner',key:tag},
          title!=='Вход на NKVM'&&el('h1',null,title),
          description&&el('p',{className:'nk-copy'},description),
          (error||notice)&&el('div',{key:error||notice,className:'tid-note'+(!error?' good':''),role:'status'},
            el('span',{'aria-hidden':true},error?'!':'✓'),el('div',null,error||notice)),
          children),
        null))
  }
}
