// The surface is driven by time, independently of the React form lifecycle.
function motion(canvas){
 const box=document.createElement('div'), reduce=matchMedia('(prefers-reduced-motion: reduce)');
 box.className='tid-cinema flow interactive';
 box.setAttribute('role','group');box.tabIndex=0;
 box.setAttribute('aria-label','NanoKVM Pro. Поверните корпус мышью. Колесо выбирает действие. Нажмите экран, чтобы выполнить его.');box.title='Потяните за корпус · Прокрутите колесо · Нажмите на дисплей';
 canvas.replaceWith(box);
 box.closest('.nk-scene')?.removeAttribute('aria-hidden');
 box.closest('.tid-stage')?.removeAttribute('aria-hidden');
 const frame=document.createElement('canvas'),face=document.createElement('canvas');
 let R=2;face.width=1440;face.height=720;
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
 const cap=surface(1080,1080,g=>{g.scale(3,3);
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
   c.setTransform(...[q[0]-p[0],q[1]-p[1],r[0]-p[0],r[1]-p[1],p[0],p[1]].map(v=>v*R))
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
   const visible=.6;
   scale=Math.min(228,440/half,221/high);
   X0=480+sy*scale*.04;Y0=262;
   if(intro){
     const u=1-filmPose;
     scale*=1-.28*u;
     X0-=u*126;Y0+=u*48
   }
   knobXY=at(1.38,.254,1.90);
   frontMap=at(-1.63,.54,1.744);
   bodyBounds=[half*scale,high*scale];
   c.setTransform(R,0,0,R,0,0);c.imageSmoothingQuality="high";
   if(intro&&filmTime<=filmHold&&openingLayer&&layerScale===scale){
     c.drawImage(openingLayer,0,0);leads();return
   }
   const fixed=!intro&&cy*ce>.05&&(manual||mouseDriven||locked);
   const pose=fixed?[a,e,scale].join('/'):'';
   if(fixed&&still&&lastPose===pose){c.drawImage(still,0,0,960,540);glass();wheel();return}
   lastPose='';
   c.fillStyle='#000';c.fillRect(0,0,960,540);
   const halo=c.createRadialGradient(460,245,0,460,245,515);halo.addColorStop(0,'#2c2d30');halo.addColorStop(1,'#000');
   c.save();c.translate(0,122);c.scale(1,.50);c.fillStyle=halo;c.fillRect(0,-245,960,1080);c.restore();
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
     if(!still)still=surface(frame.width,frame.height,()=>{});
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
   for(const [x,txt] of [[-56,'ATX'],[111,'PWR'],[280,'HID']]){
     cavity(rounded(x,-52,94,29,12),42,3.8,()=>tongue(x,-52,73,6,9,38,12));
     line(rect(x,-89,66,21,8),'#aaa',1.8);legend(txt,x,-88,15)
   }
   for(const [x,txt] of [[27,'USR'],[195,'RST']]){
     legend(txt,x,-88);const hole=rect(x,-56,33,33,16);
     socket(hole,x,-56,32,32,depth=>depth(6,()=>{fill(rect(x,-56,25,25,12),'#222326');line(rect(x,-56,24,24,12),'#464649',1)}),1)
   }
   c.fillStyle='#959599';c.fillRect(-103,-13,446,2.5);
   for(const [x,txt] of [[-2,'OUT'],[241,'IN']]){
     const shape=[[-76,15],[76,15],[81,21],[81,53],[60,74],[-60,74],[-81,53],[-81,21]];
     c.save();c.translate(x,0);
     cavity(shape,68,6,()=>tongue(0,45,119,10,14,60,19),52);
     legend(txt,-110,49,15);fill(rect(-110,87,23,14,7),'#08090b');line(rect(-110,87,24,15,7),'#48494b',1.5);
     c.restore()
   }
   ethernet();
   legend('GbE',-233,96,18);fill(rect(-233,-88,166,35,3),'#08090a');
   for(let j=0;j<5;j++){
     let x=-294+j*30;
     fill(rect(x,-88,28,28,1),'#333438');socket(rect(x,-88,16,16,1),x,-88,16,16,z=>z(9,()=>fill(rect(x,-88,6,6),'#b2a489')),1.3)
   }
   cavity(rounded(244,111,143,17,7),38,2,()=>tongue(244,115,117,5,8,35,8),32);
   legend('TF CARD',117,111,15);c.restore()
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



 intro=false;elapsed=2;dial=.68;
 let manual=true,locked=false,mouseDriven=false,angle=-.092,pitch=.113;
 let grab=null,roll=.68,dirty=0;
 function drawLCD(){
  d.setTransform(2,0,0,2,0,0);d.fillStyle='#030405';d.fillRect(0,0,720,360);
  d.textAlign='center';d.textBaseline='middle';
  const text=(s,y,n,col='#fcfcfc',weight=600)=>{d.fillStyle=col;d.font=weight+' '+n+'px "Segoe UI",sans-serif';d.fillText(s,360,y)};

  const labels=window.tidHost?['Проверить связь','Диск KVM']:['Проверить связь','Права доступа','Запуск с Windows','Запрос при запуске'];
  const now=performance.now(), age=now-since;
  const line=(color,width)=>{d.strokeStyle=color;d.lineWidth=width;d.lineCap='round';d.lineJoin='round'};
  if(!enabled){
   d.save();d.translate(180,111);d.scale(3.60,3.60);d.fillStyle='#fff';d.fill(logo);d.restore();
  } else if(status && choice===0){
   const running=status==='checking', pending=status==='pending', ok=status==='ok', offline=status==='offlineDisk', a=reduce.matches?1:Math.min(1,age/420);
   d.save();d.translate(360,135);
   for(let i=0;i<3;i++){
    const p=(age/1250+i/3)%1;
    line('rgba(183,218,255,'+(running&&!reduce.matches ? .65*(1-p):.15)+')',4);
    d.beginPath();d.arc(0,0,running&&!reduce.matches?43+p*85:60+i*20,0,TAU);d.stroke()
   }
   line(ok?'#adffdb':running||offline||pending?'white':'#ff9b94',9);
   if(running){d.beginPath();d.arc(0,0,60,age/180,age/180+4.4);d.stroke()}
   else{
    d.scale(a,a);d.beginPath();
    if(offline){d.moveTo(-23,0);d.lineTo(23,0)}
    else if(pending){d.arc(0,0,35,0,TAU);d.moveTo(0,-20);d.lineTo(0,0);d.lineTo(15,9)}
    else if(ok){d.moveTo(-26,0);d.lineTo(-7,18);d.lineTo(29,-20)}
    else{d.moveTo(-19,-19);d.lineTo(19,19);d.moveTo(-19,19);d.lineTo(19,-19)}
    d.stroke()
   }
   d.restore();text(running?'Проверяем связь':pending?'Ждём решения':ok||offline?'KVM на связи':'Сбой проверки',287,53);
   if(!reduce.matches&&(running||age<450))update()
  } else {
   const on=choice===2?startup:ask;
   d.save();d.translate(310,44);d.fillStyle='#fff';d.fill(logo);d.restore();
   text(labels[choice],162,61);
   if(choice>1){
    d.fillStyle=on?'white':'#42454e';d.beginPath();d.roundRect(303,222,114,55,28);d.fill();
    d.fillStyle=on?'black':'white';d.beginPath();d.arc(on?388:332,249,21,0,TAU);d.fill()
   }else text(choice?(window.tidHost?(startup?'Открыть':'Подключить'):'Открыть настройки'):'Начать проверку',243,36,'#b1b8c5',400)
   for(let i=0;i<labels.length;i++){d.fillStyle=i===choice?'#fff':'#626570';d.beginPath();d.roundRect((window.tidHost?326:276)+44*i,308,i===choice?33:15,15,8);d.fill()}
  }
 }
 let choice=0,status='',since=0,enabled=false,startup=false,ask=false;
 const send=message=>window.chrome?.webview?.postMessage(message);
 function select(i,notify){
  if(!enabled)return;
  const count=window.tidHost?2:4;
  i=(i+count)%count;
  if(i!==choice){dial+=((i-choice+4)%4===3?-1:1)*.52;choice=i;status=''}
  if(notify)send('select'+choice);
  update()
 }
 window.driveState=(active,n,run,request,state)=>{
  enabled=active;startup=run;ask=request;select(n,false);
  if(state!==status)since=performance.now();
  status=state;update()
 };
 function execute(){if(enabled)send('run'+choice)}
 function repaint(res){
  if(frame.width!==960*res){R=res;frame.width=960*R;frame.height=540*R;still=null;lastPose=''}
  drawLCD();paint(angle,pitch)
 }
 function update(){
  if(!show()||dirty)return;
  dirty=requestAnimationFrame(()=>{dirty=0;repaint(grab?1:Math.min(4,Math.max(1,Math.ceil(box.clientWidth*devicePixelRatio/720))))})
 }

 function point(e){
  const b=frame.getBoundingClientRect();
  return [(e.clientX-b.left)*960/b.width,(e.clientY-b.top)*540/b.height]
 }
 box.onpointerdown=e=>{
  if(e.button!==0||grab||!knobXY)return;
  box.setPointerCapture(e.pointerId);
  const [x,y]=point(e),[u,v]=knobXY;
  grab={id:e.pointerId,x,y,a:angle,p:pitch,dial:enabled&&cy>.4&&Math.hypot(x-u,y-v)<scale*.48,phase:Math.atan2(y-v,x-u),rest:0,moved:false}
 };
 box.onpointermove=e=>{
  if(!grab||grab.id!==e.pointerId)return;
  const [x,y]=point(e),dx=x-grab.x,dy=y-grab.y;
  if(!grab.moved&&Math.hypot(dx,dy)<8)return;
  grab.moved=true;
  if(grab.dial){
    const t=Math.atan2(y-knobXY[1],x-knobXY[0]), delta=t-grab.phase;
    grab.rest+=Math.atan2(Math.sin(delta),Math.cos(delta));grab.phase=t;
    while(Math.abs(grab.rest)>.85){let step=Math.sign(grab.rest);select(choice+step,true);grab.rest-=step*.85}
  }else{angle=grab.a-dx/200;pitch=Math.max(-1.48,Math.min(1.48,grab.p+dy/300));update()}
 };
 box.onpointerup=e=>{
  if(!grab||grab.id!==e.pointerId)return;
  const g=grab;grab=null;
  if(!g.moved){
   const [x,y]=point(e);
   const u=(x-frontMap[0])/(cy*scale),v=(y-frontMap[1]-se*sy*scale*u)/(ce*scale);
   if(g.dial)execute();
   else if(enabled&&cy>.25&&u>=0&&u<=2.16&&v>=0&&v<=1.08){
    if(v>.86&&u>.78&&u<1.38)select(window.tidHost?Number(u>1.08):Math.min(3,Math.floor((u-.78)/.15)),true);
    else execute()
   }else{angle=-.092;pitch=.113}
  }
  update()
 };
 box.onpointercancel=box.onlostpointercapture=e=>{
  if(grab?.id===e.pointerId){grab=null;update()}
 };
 window.addEventListener('blur',()=>{if(grab){grab=null;update()}});
 let scroll=0,last=0;
 box.onwheel=e=>{
  e.preventDefault();
  if(!enabled||e.deltaY===0){scroll=0;return}
  const now=performance.now();
  if(now-last>180||scroll*e.deltaY<0)scroll=0;
  last=now;
  // WebView2 reports pixel-mode wheel deltas in scaled CSS coordinates.
  const unit=e.deltaMode===2?120:e.deltaMode===1?40:Math.max(1,Math.min(2,devicePixelRatio));
  scroll+=e.deltaY*unit;
  if(Math.abs(scroll)>=55){select(choice+Math.sign(scroll),true);scroll=0}
 };
 box.onkeydown=e=>{
  if(e.key==='Enter'||e.key===' ')execute();
  else if(e.key==='ArrowRight')select(choice+1,true);
  else if(e.key==='ArrowLeft')select(choice-1,true);
  else if(e.key==='Escape'){angle=-.092;pitch=.113}else return;
  e.preventDefault();update()
 };
 window.addEventListener('resize',update);document.addEventListener('visibilitychange',()=>{
  if(document.hidden)grab=null;
  update()
 });
 update()
}
motion(document.querySelector('canvas'));
