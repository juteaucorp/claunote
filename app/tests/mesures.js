// Mesures d'une page (tests/test_navigateur_menus_contre.py) : cibles de moins de 44 px, contraste sous 4,5, champs sans nom, débordement
() => {
 const res={petites:[],contraste:[],sansnom:[],deborde:document.documentElement.scrollWidth-innerWidth};
 const vis=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return r.width>0&&r.height>0&&s.visibility!=="hidden"&&s.opacity!=="0"&&!e.closest("[hidden],[inert]")&&(e.checkVisibility?e.checkVisibility():true)};
 const cv=document.createElement("canvas");cv.width=cv.height=1;const cx=cv.getContext("2d",{willReadFrequently:true});
 const col=c=>{cx.clearRect(0,0,1,1);cx.fillStyle=c;cx.fillRect(0,0,1,1);const d=cx.getImageData(0,0,1,1).data;return[d[0],d[1],d[2],d[3]/255]};
 const lum=c=>{const f=c.slice(0,3).map(v=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4});return .2126*f[0]+.7152*f[1]+.0722*f[2]};
 const mel=(a,b)=>[0,1,2].map(i=>a[i]*a[3]+b[i]*(1-a[3])).concat(1);
 const fond=e=>{const p=[];for(let x=e;x;x=x.parentElement){const s=getComputedStyle(x);if(s.backgroundImage!=="none"&&!s.backgroundImage.includes("url"))return null;const c=col(s.backgroundColor);if(c[3]>0)p.push(c);if(c[3]===1)break}let b=[255,255,255,1];for(const c of p.reverse())b=mel(c,b);return b};
 const nom=e=>(e.getAttribute("aria-label")||(e.getAttribute("aria-labelledby")||"").split(" ").map(i=>document.getElementById(i)?.textContent||"").join(" ").trim()||(e.labels&&[...e.labels].map(l=>l.textContent).join(" ").trim())||e.innerText||e.textContent||e.title||[...e.querySelectorAll("img[alt],svg title")].map(i=>i.alt||i.textContent).join("")||(e.tagName==="INPUT"&&/submit|button/.test(e.type)&&e.value)||"").trim();
 const c=document.querySelector("main,#contenu")||document.body;
 for(const e of document.querySelectorAll("a[href],button,summary,input:not([type=hidden]),select,textarea,[role=tab]")){
  if(!vis(e))continue;const r=e.getBoundingClientRect();
  const n=nom(e);if(!n)res.sansnom.push(e.outerHTML.slice(0,140));
  if(e.matches("input[type=file]"))continue;
  // lien au fil du texte : hors cible (WCAG 2.5.8 « inline »)
  const inl=e.tagName==="A"&&getComputedStyle(e).display==="inline"&&e.parentElement&&[...e.parentElement.childNodes].some(x=>x.nodeType===3&&x.textContent.trim().length>1);
  let h=r.height,w=r.width; const lab=e.labels&&e.labels[0]; if(lab){const q=lab.getBoundingClientRect();h=Math.max(h,q.height);w=Math.max(w,q.width)}
  if(!inl&&(h<43.5||w<43.5)){e.scrollIntoView({block:"center",inline:"center"});const q=e.getClientRects()[0],X=q.x+q.width/2,Y=q.y+q.height/2,ok=(x,y)=>{const z=document.elementFromPoint(x,y);return z&&(z===e||e.contains(z)||(z.closest&&z.closest("a,button,summary,label")===e)||(e.labels&&[...e.labels].some(l=>l.contains(z))))};
   if(h<43.5&&ok(X,Y-20)&&ok(X,Y+20))h=44; if(w<43.5&&ok(X-20,Y)&&ok(X+20,Y))w=44;}
  if(!inl&&(h<43.5||w<43.5))res.petites.push([Math.round(w)+"x"+Math.round(h),e.tagName,n.slice(0,40),(e.className||"").toString().slice(0,30)]);
 }
 const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);let t;const vus=new Set();
 while(t=w.nextNode()){if(!t.textContent.trim())continue;const e=t.parentElement;if(!e||e.closest("script,style,template,noscript,svg")||!vis(e)||e.closest(":disabled"))continue;
  const s=getComputedStyle(e),b=fond(e);if(!b)continue;let f=col(s.color);let o=1;for(let x=e;x;x=x.parentElement)o*=+getComputedStyle(x).opacity;f=mel([f[0],f[1],f[2],f[3]*o],b);
  const a=lum(f),d=lum(b),k=(Math.max(a,d)+.05)/(Math.min(a,d)+.05);const g=parseFloat(s.fontSize)>=24||(parseFloat(s.fontSize)>=18.66&&+s.fontWeight>=700);
  if(k<(g?3:4.5)-.02){const cle=t.textContent.trim().slice(0,40);if(!vus.has(cle)){vus.add(cle);res.contraste.push([k.toFixed(2),cle,(e.className||e.tagName).toString().slice(0,40)])}}}
 return res}
