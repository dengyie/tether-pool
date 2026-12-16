import{r as R,j as U}from"./chunk-vendor-react-38b0f8ae.js";const J=(a,e,t,r)=>Number.isFinite(a)?Math.min(r,Math.max(t,a)):e,O=(a,e)=>{const t=(a??"").trim();return/^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(t)||/^rgba?\(\s*[\d.%\s,]+\)$/i.test(t)?t:e},ge=a=>{let e=a.replace("#","");e.length===3&&(e=e.split("").map(r=>r+r).join(""));const t=Number.parseInt(e,16);return[t>>16&255,t>>8&255,t&255]},D=(a,e)=>a+Math.random()*(e-a),Me=({speed:a=1,density:e=72,baseColor:t="#0d0d0d",midColor:r="#23241b",bloomColor:i="#6b5947",bloomOpacity:s=.55,vignetteColor:n="rgba(0,0,0,0.62)",emberColor:o="#e6b745",emberCoreColor:l,emberBlend:p="lighter",interactive:d=!1,paused:M=!1,maxDpr:C=1.25,maxFps:T=32,className:L="",style:Z})=>{const k=R.useRef(null);return R.useEffect(()=>{const b=k.current;if(!b)return;const u=b.getContext("2d");if(!u)return;const ee=J(a,1,0,4),B=Math.round(J(e,72,1,220)),H=O(t,"#0d0d0d"),I=O(r,"#23241b"),z=O(i,"#6b5947"),$=J(s,.55,0,1),le=O(n,"rgba(0,0,0,0.62)"),g=O(o,"#e6b745"),te=l?O(l,g):g,P=document.createElement("canvas"),m=64;P.width=m,P.height=m;const F=P.getContext("2d");if(!F)return;const[ie,G,re]=ge(te),[W,Y,q]=ge(g),x=F.createRadialGradient(m/2,m/2,0,m/2,m/2,m/2);x.addColorStop(0,`rgba(${ie},${G},${re},1)`),x.addColorStop(.38,`rgba(${W},${Y},${q},0.58)`),x.addColorStop(1,`rgba(${W},${Y},${q},0)`),F.fillStyle=x,F.fillRect(0,0,m,m);const S=Array.from({length:B},()=>({x:D(0,1),y:D(-.1,1.1),r:D(1.5,6.5),rise:D(.008,.032),sway:D(.002,.012),swayAmp:D(.004,.03),phase:D(0,Math.PI*2),twinkle:D(.5,1.8),alpha:D(.35,.95)})),N=Math.min(window.devicePixelRatio||1,J(C,1.25,.5,2)),se=1e3/J(T,32,10,60),[X,ce,he]=ge(z),A=document.createElement("canvas"),j=A.getContext("2d"),_=document.createElement("canvas"),V=_.getContext("2d");let h=1,c=1;const E={x:.5,y:.5,tx:.5,ty:.5},De=()=>{if(j){(A.width!==h||A.height!==c)&&(A.width=h,A.height=c);const v=j.createLinearGradient(0,0,0,c);v.addColorStop(0,H),v.addColorStop(.55,I),v.addColorStop(1,z),j.fillStyle=v,j.fillRect(0,0,h,c)}if(V){(_.width!==h||_.height!==c)&&(_.width=h,_.height=c),V.clearRect(0,0,h,c);const v=V.createRadialGradient(h/2,c*.45,Math.min(h,c)*.2,h/2,c*.45,Math.max(h,c)*.78);v.addColorStop(0,"rgba(0,0,0,0)"),v.addColorStop(1,le),V.fillStyle=v,V.fillRect(0,0,h,c)}},xe=()=>{h=Math.max(1,Math.round((b.clientWidth||window.innerWidth)*N)),c=Math.max(1,Math.round((b.clientHeight||window.innerHeight)*N)),(b.width!==h||b.height!==c)&&(b.width=h,b.height=c),De()},ue=v=>{if(j&&A.width>0&&A.height>0)u.drawImage(A,0,0);else{const f=u.createLinearGradient(0,0,0,c);f.addColorStop(0,H),f.addColorStop(.55,I),f.addColorStop(1,z),u.fillStyle=f,u.fillRect(0,0,h,c)}const y=(.5+(E.x-.5)*.12)*h,K=(.92+(E.y-.5)*.06)*c,w=u.createRadialGradient(y,K,0,y,K,Math.max(h,c)*.8);w.addColorStop(0,`rgba(${X},${ce},${he},${$})`),w.addColorStop(.45,`rgba(${X},${ce},${he},${($*.34).toFixed(3)})`),w.addColorStop(1,`rgba(${X},${ce},${he},0)`),u.fillStyle=w,u.fillRect(0,0,h,c),u.globalCompositeOperation=p;for(const f of S){const Se=(f.x+Math.sin(v*f.sway+f.phase)*f.swayAmp)*h,Ae=f.y*c,_e=.65+.35*Math.sin(v*f.twinkle+f.phase),ne=f.r*N*6;u.globalAlpha=f.alpha*_e,u.drawImage(P,Se-ne/2,Ae-ne/2,ne,ne)}if(u.globalAlpha=1,u.globalCompositeOperation="source-over",V&&_.width>0&&_.height>0)u.drawImage(_,0,0);else{const f=u.createRadialGradient(h/2,c*.45,Math.min(h,c)*.2,h/2,c*.45,Math.max(h,c)*.78);f.addColorStop(0,"rgba(0,0,0,0)"),f.addColorStop(1,le),u.fillStyle=f,u.fillRect(0,0,h,c)}},be=typeof window.matchMedia=="function"?window.matchMedia("(prefers-reduced-motion: reduce)").matches:!1;let Q=0,de=0,fe=0,oe=0;const ve=M,ye=v=>{if(ve)return;const y=v-fe;if(y>=se){const K=Math.min(.08,y/1e3);fe=v-y%se,oe+=K*ee,E.x+=(E.tx-E.x)*.05,E.y+=(E.ty-E.y)*.05;for(const w of S)w.y-=w.rise*K*ee,w.y<-.1&&(w.y=1.1,w.x=Math.random());ue(oe)}Q=requestAnimationFrame(ye)},Ee=()=>{ve||(fe=performance.now(),be?ue(oe):(cancelAnimationFrame(Q),Q=requestAnimationFrame(ye)))},we=()=>{cancelAnimationFrame(de),de=0,cancelAnimationFrame(Q),Q=0},Re=()=>{document.hidden?we():Ee()},Te=()=>{xe(),(ve||be)&&ue(oe)},Fe=v=>{if(!d)return;const y=b.getBoundingClientRect();E.tx=(v.clientX-y.left)/(y.width||1),E.ty=(v.clientY-y.top)/(y.height||1)};return xe(),d&&window.addEventListener("pointermove",Fe,{passive:!0}),window.addEventListener("resize",Te),document.addEventListener("visibilitychange",Re),de=requestAnimationFrame(Ee),()=>{we(),d&&window.removeEventListener("pointermove",Fe),window.removeEventListener("resize",Te),document.removeEventListener("visibilitychange",Re)}},[a,e,t,r,i,s,n,o,l,p,d,M,C,T]),U.jsx("canvas",{ref:k,"aria-hidden":"true",className:`fixed inset-0 pointer-events-none w-full h-full z-0 ${L}`,style:Z})},Ce=`
precision highp float;
attribute vec2 aPosition;
varying vec2 vUv;
varying vec2 vL;
varying vec2 vR;
varying vec2 vT;
varying vec2 vB;
uniform vec2 texelSize;

void main () {
  vUv = aPosition * 0.5 + 0.5;
  vL = vUv - vec2(texelSize.x, 0.0);
  vR = vUv + vec2(texelSize.x, 0.0);
  vT = vUv + vec2(0.0, texelSize.y);
  vB = vUv - vec2(0.0, texelSize.y);
  gl_Position = vec4(aPosition, 0.0, 1.0);
}
`,Le=`
precision mediump float;
precision mediump sampler2D;
varying highp vec2 vUv;
uniform sampler2D uTexture;
uniform float value;

void main () {
  gl_FragColor = value * texture2D(uTexture, vUv);
}
`,Pe=`
precision highp float;
precision highp sampler2D;
varying vec2 vUv;
uniform sampler2D uTarget;
uniform float aspectRatio;
uniform vec3 color;
uniform vec2 point;
uniform float radius;

void main () {
  vec2 offset = vUv - point;
  offset.x *= aspectRatio;
  vec3 splat = exp(-dot(offset, offset) / radius) * color;
  vec3 base = texture2D(uTarget, vUv).xyz;
  gl_FragColor = vec4(base + splat, 1.0);
}
`,Ue=`
precision highp float;
precision highp sampler2D;
varying vec2 vUv;
uniform sampler2D uVelocity;
uniform sampler2D uSource;
uniform vec2 texelSize;
uniform vec2 dyeTexelSize;
uniform float dt;
uniform float dissipation;

vec4 bilerp (sampler2D source, vec2 uv, vec2 size) {
  vec2 coord = uv / size - 0.5;
  vec2 index = floor(coord);
  vec2 weight = fract(coord);
  vec4 a = texture2D(source, (index + vec2(0.5, 0.5)) * size);
  vec4 b = texture2D(source, (index + vec2(1.5, 0.5)) * size);
  vec4 c = texture2D(source, (index + vec2(0.5, 1.5)) * size);
  vec4 d = texture2D(source, (index + vec2(1.5, 1.5)) * size);
  return mix(mix(a, b, weight.x), mix(c, d, weight.x), weight.y);
}

void main () {
#ifdef MANUAL_FILTERING
  vec2 coord = vUv - dt * bilerp(uVelocity, vUv, texelSize).xy * texelSize;
  vec4 result = bilerp(uSource, coord, dyeTexelSize);
#else
  vec2 coord = vUv - dt * texture2D(uVelocity, vUv).xy * texelSize;
  vec4 result = texture2D(uSource, coord);
#endif
  gl_FragColor = result / (1.0 + dissipation * dt);
}
`,Be=`
precision mediump float;
precision mediump sampler2D;
varying highp vec2 vUv;
varying highp vec2 vL;
varying highp vec2 vR;
varying highp vec2 vT;
varying highp vec2 vB;
uniform sampler2D uVelocity;

void main () {
  float left = texture2D(uVelocity, vL).x;
  float right = texture2D(uVelocity, vR).x;
  float top = texture2D(uVelocity, vT).y;
  float bottom = texture2D(uVelocity, vB).y;
  vec2 center = texture2D(uVelocity, vUv).xy;

  if (vL.x < 0.0) left = -center.x;
  if (vR.x > 1.0) right = -center.x;
  if (vT.y > 1.0) top = -center.y;
  if (vB.y < 0.0) bottom = -center.y;

  float divergence = 0.5 * (right - left + top - bottom);
  gl_FragColor = vec4(divergence, 0.0, 0.0, 1.0);
}
`,Ie=`
precision mediump float;
precision mediump sampler2D;
varying highp vec2 vL;
varying highp vec2 vR;
varying highp vec2 vT;
varying highp vec2 vB;
uniform sampler2D uVelocity;

void main () {
  float left = texture2D(uVelocity, vL).y;
  float right = texture2D(uVelocity, vR).y;
  float top = texture2D(uVelocity, vT).x;
  float bottom = texture2D(uVelocity, vB).x;
  float value = right - left - top + bottom;
  gl_FragColor = vec4(0.5 * value, 0.0, 0.0, 1.0);
}
`,ze=`
precision highp float;
precision highp sampler2D;
varying vec2 vUv;
varying vec2 vL;
varying vec2 vR;
varying vec2 vT;
varying vec2 vB;
uniform sampler2D uVelocity;
uniform sampler2D uCurl;
uniform float curl;
uniform float dt;

void main () {
  float left = texture2D(uCurl, vL).x;
  float right = texture2D(uCurl, vR).x;
  float top = texture2D(uCurl, vT).x;
  float bottom = texture2D(uCurl, vB).x;
  float center = texture2D(uCurl, vUv).x;
  vec2 force = 0.5 * vec2(abs(top) - abs(bottom), abs(right) - abs(left));
  force /= length(force) + 0.0001;
  force *= curl * center;
  force.y *= -1.0;

  vec2 velocity = texture2D(uVelocity, vUv).xy;
  velocity += force * dt;
  velocity = clamp(velocity, -1000.0, 1000.0);
  gl_FragColor = vec4(velocity, 0.0, 1.0);
}
`,Ge=`
precision mediump float;
precision mediump sampler2D;
varying highp vec2 vUv;
varying highp vec2 vL;
varying highp vec2 vR;
varying highp vec2 vT;
varying highp vec2 vB;
uniform sampler2D uPressure;
uniform sampler2D uDivergence;

void main () {
  float left = texture2D(uPressure, vL).x;
  float right = texture2D(uPressure, vR).x;
  float top = texture2D(uPressure, vT).x;
  float bottom = texture2D(uPressure, vB).x;
  float divergence = texture2D(uDivergence, vUv).x;
  float pressure = (left + right + bottom + top - divergence) * 0.25;
  gl_FragColor = vec4(pressure, 0.0, 0.0, 1.0);
}
`,Ne=`
precision mediump float;
precision mediump sampler2D;
varying highp vec2 vUv;
varying highp vec2 vL;
varying highp vec2 vR;
varying highp vec2 vT;
varying highp vec2 vB;
uniform sampler2D uPressure;
uniform sampler2D uVelocity;

void main () {
  float left = texture2D(uPressure, vL).x;
  float right = texture2D(uPressure, vR).x;
  float top = texture2D(uPressure, vT).x;
  float bottom = texture2D(uPressure, vB).x;
  vec2 velocity = texture2D(uVelocity, vUv).xy;
  velocity -= vec2(right - left, top - bottom);
  gl_FragColor = vec4(velocity, 0.0, 1.0);
}
`,Xe=`
precision highp float;
precision highp sampler2D;
varying vec2 vUv;
varying vec2 vL;
varying vec2 vR;
varying vec2 vT;
varying vec2 vB;
uniform sampler2D uTexture;
uniform vec2 texelSize;
uniform float uLightMode;

vec3 linearToGamma (vec3 color) {
  color = max(color, vec3(0.0));
  return max(1.055 * pow(color, vec3(0.416666667)) - 0.055, vec3(0.0));
}

void main () {
  vec3 color = texture2D(uTexture, vUv).rgb;

#ifdef SHADING
  vec3 left = texture2D(uTexture, vL).rgb;
  vec3 right = texture2D(uTexture, vR).rgb;
  vec3 top = texture2D(uTexture, vT).rgb;
  vec3 bottom = texture2D(uTexture, vB).rgb;
  float dx = length(right) - length(left);
  float dy = length(top) - length(bottom);
  vec3 normal = normalize(vec3(dx, dy, length(texelSize) * 3.0));
  float diffuse = clamp(dot(normal, vec3(0.0, 0.0, 1.0)) + 0.85, 0.85, 1.0);
  color *= diffuse;
#endif

  float peak = max(color.r, max(color.g, color.b));
  color = min(linearToGamma(color), vec3(1.0));
  float alpha = clamp(peak * 1.35, 0.0, 1.0);
  if (uLightMode >= 0.5) {
    vec3 silk = mix(color, color * vec3(0.88, 0.72, 0.62), 0.35);
    gl_FragColor = vec4(silk * alpha, alpha);
  } else {
    gl_FragColor = vec4(color, alpha);
  }
}
`;function ae(a){return(a%1+1)%1}function me(a,e=0,t=1){return Math.min(t,Math.max(e,a))}function Ve(a,e,t){const r=Math.floor(a*6),i=a*6-r,s=t*(1-e),n=t*(1-i*e),o=t*(1-(1-i)*e);switch(r%6){case 0:return{r:t,g:o,b:s};case 1:return{r:n,g:t,b:s};case 2:return{r:s,g:t,b:o};case 3:return{r:s,g:n,b:t};case 4:return{r:o,g:s,b:t};default:return{r:t,g:s,b:n}}}class Oe{canvas;cfg;lightMode=!1;view;gl;isGl2;textures=new Set;fbos=new Set;programs=new Set;shaders=new Set;buffers=new Set;inputs=[];linear=!1;texType=0;rgba={internal:0,format:0};rg={internal:0,format:0};r={internal:0,format:0};prog=null;dye=null;velocity=null;divergence=null;curlFbo=null;pressure=null;frame=0;lastTime=0;lastInput=0;hue=.52;pointer=null;visible=!0;active=!1;dead=!1;constructor(e,t){this.canvas=e,this.cfg={simResolution:t.simResolution??128,dyeResolution:t.dyeResolution??768,densityDissipation:t.densityDissipation??2.4,velocityDissipation:t.velocityDissipation??1.6,pressure:t.pressure??.8,pressureIterations:t.pressureIterations??20,curl:t.curl??13,splatRadius:t.splatRadius??.24,splatForce:t.splatForce??4800,shading:t.shading??!0,colorSpeed:t.colorSpeed??.055,colorStep:t.colorStep??.012,colorSaturation:t.colorSaturation??.72,colorValue:t.colorValue??1,colorIntensity:t.colorIntensity??.26,idleMs:t.idleMs??4e3,maxPixelRatio:t.maxPixelRatio??1.5},this.lightMode=!!t.lightMode,this.view=e.ownerDocument.defaultView??window;const r={alpha:!0,depth:!1,stencil:!1,antialias:!1,premultipliedAlpha:!0,preserveDrawingBuffer:!1};let i=null,s=null;try{i=e.getContext("webgl2",r),s=i?null:e.getContext("webgl",r)}catch{i=null,s=null}const n=i??s;if(!n)throw new Error("WebGL is unavailable");this.gl=n,this.isGl2=!!i;try{this.initFormats(),this.initPrograms(),this.initQuad(),this.resizeCanvas(),this.initFramebuffers(),this.clearScreen()}catch(o){throw this.releaseGl(),o}}update=e=>{if(this.frame=0,this.dead||!this.visible)return;if(e-this.lastInput>=this.cfg.idleMs&&this.inputs.length===0){this.active=!1,this.clearAll();return}const t=Math.min(Math.max((e-this.lastTime)/1e3,.001),1/60);this.lastTime=e,this.hue=ae(this.hue+t*this.cfg.colorSpeed),this.resizeCanvas()&&this.initFramebuffers(),this.applyInputs(),this.step(t),this.render(),this.frame=this.view.requestAnimationFrame(this.update)};move(e,t){if(this.dead||!this.visible)return;const r=this.toPoint(e,t),i=this.pointer;if(this.pointer=r,!i){this.queue({...r,vx:0,vy:0,color:this.nextColor()}),this.wake();return}const s=Math.max(this.canvas.clientWidth,1),n=Math.max(this.canvas.clientHeight,1),o=(r.x-i.x)*s,l=(r.y-i.y)*n,p=Math.hypot(o,l),d=me(Math.ceil(p/14),1,32),M=this.correctX((r.x-i.x)/d)*this.cfg.splatForce,C=this.correctY((r.y-i.y)/d)*this.cfg.splatForce;for(let T=1;T<=d;T+=1){const L=T/d;this.queue({x:i.x+(r.x-i.x)*L,y:i.y+(r.y-i.y)*L,vx:M,vy:C,color:this.nextColor()})}this.wake()}splat(e,t){if(this.dead||!this.visible)return;const r=this.toPoint(e,t),i=this.hue,s=Math.min(this.canvas.clientWidth,this.canvas.clientHeight)*.1;this.pointer=r,this.queue({...r,vx:0,vy:0,color:this.makeColor(i,1.4),radius:.19});for(let n=0;n<6;n+=1){const o=n/6*Math.PI*2,l=this.toPoint(e+Math.cos(o)*s,t+Math.sin(o)*s);this.queue({...l,vx:Math.cos(o)*140,vy:-Math.sin(o)*140,color:this.makeColor(i+n/6,1.7),radius:.11})}this.hue=ae(i+this.cfg.colorStep*7),this.wake()}resize(){this.dead||this.resizeCanvas()&&(this.initFramebuffers(),this.active||this.clearScreen())}setVisible(e){if(!(this.dead||e===this.visible)){if(this.visible=e,this.pointer=null,!e){this.inputs.length=0,this.stop(),this.clearAll();return}this.active=!1,this.clearScreen()}}setLightMode(e){this.lightMode!==e&&(this.lightMode=e,!this.dead&&this.active&&this.render())}destroy(){this.dead||(this.dead=!0,this.stop(),this.inputs.length=0,this.pointer=null,this.clearScreen(),this.releaseGl())}initFormats(){const e=this.gl;if(this.isGl2){const o=e;o.getExtension("EXT_color_buffer_float"),this.linear=!!o.getExtension("OES_texture_float_linear"),this.texType=o.HALF_FLOAT;const l=this.supportedFormat(o.RGBA16F,o.RGBA,this.texType),p=this.supportedFormat(o.RG16F,o.RG,this.texType),d=this.supportedFormat(o.R16F,o.RED,this.texType);if(l&&p&&d){this.rgba=l,this.rg=p,this.r=d;return}}const t=e.getExtension("OES_texture_half_float"),r=e.getExtension("OES_texture_half_float_linear"),i=e.getExtension("OES_texture_float"),s=e.getExtension("OES_texture_float_linear"),n=[t&&{type:t.HALF_FLOAT_OES,linear:!!r},i&&{type:e.FLOAT,linear:!!s}].filter(Boolean);for(const o of n){const l=this.supportedFormat(e.RGBA,e.RGBA,o.type);if(l){this.texType=o.type,this.linear=o.linear,this.rgba=l,this.rg=l,this.r=l;return}}throw new Error("WebGL floating-point framebuffers are unavailable")}supportedFormat(e,t,r){if(this.isRenderable(e,t,r))return{internal:e,format:t};if(!this.isGl2)return null;const i=this.gl;return e===i.R16F?this.supportedFormat(i.RG16F,i.RG,r):e===i.RG16F?this.supportedFormat(i.RGBA16F,i.RGBA,r):null}isRenderable(e,t,r){const i=this.gl,s=i.createTexture(),n=i.createFramebuffer();if(!s||!n)return!1;i.bindTexture(i.TEXTURE_2D,s),i.texParameteri(i.TEXTURE_2D,i.TEXTURE_MIN_FILTER,i.NEAREST),i.texParameteri(i.TEXTURE_2D,i.TEXTURE_MAG_FILTER,i.NEAREST),i.texParameteri(i.TEXTURE_2D,i.TEXTURE_WRAP_S,i.CLAMP_TO_EDGE),i.texParameteri(i.TEXTURE_2D,i.TEXTURE_WRAP_T,i.CLAMP_TO_EDGE),i.texImage2D(i.TEXTURE_2D,0,e,4,4,0,t,r,null),i.bindFramebuffer(i.FRAMEBUFFER,n),i.framebufferTexture2D(i.FRAMEBUFFER,i.COLOR_ATTACHMENT0,i.TEXTURE_2D,s,0);const o=i.checkFramebufferStatus(i.FRAMEBUFFER)===i.FRAMEBUFFER_COMPLETE;return i.deleteTexture(s),i.deleteFramebuffer(n),o}initPrograms(){const e=this.gl,t=this.compileShader(e.VERTEX_SHADER,Ce),r=(n,o=[])=>{const l=this.compileShader(e.FRAGMENT_SHADER,n,o);return this.linkProgram(t,l)},i=this.linear?[]:["MANUAL_FILTERING"],s=this.cfg.shading&&this.linear?["SHADING"]:[];this.prog={clear:r(Le),splat:r(Pe),advection:r(Ue,i),divergence:r(Be),curl:r(Ie),vorticity:r(ze),pressure:r(Ge),gradient:r(Ne),display:r(Xe,s)}}compileShader(e,t,r=[]){const i=this.gl,s=i.createShader(e);if(!s)throw new Error("Failed to create WebGL shader");this.shaders.add(s);const n=r.map(o=>`#define ${o}
`).join("");if(i.shaderSource(s,`${n}${t}`),i.compileShader(s),!i.getShaderParameter(s,i.COMPILE_STATUS)){const o=i.getShaderInfoLog(s)||"Shader compile error";throw i.deleteShader(s),this.shaders.delete(s),new Error(o)}return s}linkProgram(e,t){const r=this.gl,i=r.createProgram();if(!i)throw new Error("Failed to create WebGL program");if(this.programs.add(i),r.attachShader(i,e),r.attachShader(i,t),r.bindAttribLocation(i,0,"aPosition"),r.linkProgram(i),!r.getProgramParameter(i,r.LINK_STATUS)){const o=r.getProgramInfoLog(i)||"Program link error";throw r.deleteProgram(i),this.programs.delete(i),new Error(o)}const s={},n=r.getProgramParameter(i,r.ACTIVE_UNIFORMS);for(let o=0;o<n;o+=1){const l=r.getActiveUniform(i,o);l&&(s[l.name]=r.getUniformLocation(i,l.name))}return{raw:i,uniforms:s}}initQuad(){const e=this.gl,t=e.createBuffer(),r=e.createBuffer();if(!t||!r)throw new Error("Failed to create geometry buffers");this.buffers.add(t),this.buffers.add(r),e.bindBuffer(e.ARRAY_BUFFER,t),e.bufferData(e.ARRAY_BUFFER,new Float32Array([-1,-1,-1,1,1,1,1,-1]),e.STATIC_DRAW),e.bindBuffer(e.ELEMENT_ARRAY_BUFFER,r),e.bufferData(e.ELEMENT_ARRAY_BUFFER,new Uint16Array([0,1,2,0,2,3]),e.STATIC_DRAW),e.vertexAttribPointer(0,2,e.FLOAT,!1,0,0),e.enableVertexAttribArray(0)}initFramebuffers(){const e=this.gl;this.releaseTargets();const t=this.calcResolution(this.cfg.simResolution),r=this.calcResolution(this.linear?this.cfg.dyeResolution:256),i=this.linear?e.LINEAR:e.NEAREST;e.disable(e.BLEND),this.dye=this.createDoubleFbo(r.width,r.height,this.rgba,i),this.velocity=this.createDoubleFbo(t.width,t.height,this.rg,i),this.divergence=this.createFbo(t.width,t.height,this.r,e.NEAREST),this.curlFbo=this.createFbo(t.width,t.height,this.r,e.NEAREST),this.pressure=this.createDoubleFbo(t.width,t.height,this.r,e.NEAREST)}createFbo(e,t,r,i){const s=this.gl,n=s.createTexture(),o=s.createFramebuffer();if(!n||!o)throw new Error("Failed to create FBO");return this.textures.add(n),this.fbos.add(o),s.activeTexture(s.TEXTURE0),s.bindTexture(s.TEXTURE_2D,n),s.texParameteri(s.TEXTURE_2D,s.TEXTURE_MIN_FILTER,i),s.texParameteri(s.TEXTURE_2D,s.TEXTURE_MAG_FILTER,i),s.texParameteri(s.TEXTURE_2D,s.TEXTURE_WRAP_S,s.CLAMP_TO_EDGE),s.texParameteri(s.TEXTURE_2D,s.TEXTURE_WRAP_T,s.CLAMP_TO_EDGE),s.texImage2D(s.TEXTURE_2D,0,r.internal,e,t,0,r.format,this.texType,null),s.bindFramebuffer(s.FRAMEBUFFER,o),s.framebufferTexture2D(s.FRAMEBUFFER,s.COLOR_ATTACHMENT0,s.TEXTURE_2D,n,0),s.viewport(0,0,e,t),s.clearColor(0,0,0,0),s.clear(s.COLOR_BUFFER_BIT),{texture:n,raw:o,width:e,height:t,texelX:1/e,texelY:1/t}}createDoubleFbo(e,t,r,i){const s=this.createFbo(e,t,r,i),n=this.createFbo(e,t,r,i),o={read:s,write:n,width:e,height:t,texelX:1/e,texelY:1/t,swap:()=>{const l=o.read;o.read=o.write,o.write=l}};return o}releaseTargets(){this.divergence&&this.deleteFbo(this.divergence),this.curlFbo&&this.deleteFbo(this.curlFbo),this.dye&&(this.deleteFbo(this.dye.read),this.deleteFbo(this.dye.write)),this.velocity&&(this.deleteFbo(this.velocity.read),this.deleteFbo(this.velocity.write)),this.pressure&&(this.deleteFbo(this.pressure.read),this.deleteFbo(this.pressure.write)),this.dye=null,this.velocity=null,this.divergence=null,this.curlFbo=null,this.pressure=null}deleteFbo(e){this.gl.deleteTexture(e.texture),this.gl.deleteFramebuffer(e.raw),this.textures.delete(e.texture),this.fbos.delete(e.raw)}calcResolution(e){const t=this.gl.drawingBufferWidth,r=this.gl.drawingBufferHeight,i=Math.max(t/Math.max(r,1),r/Math.max(t,1)),s=Math.round(e),n=Math.round(e*i);return t>r?{width:n,height:s}:{width:s,height:n}}resizeCanvas(){const e=Math.min(this.view.devicePixelRatio||1,this.cfg.maxPixelRatio),t=this.canvas.clientWidth||this.canvas.width||1,r=this.canvas.clientHeight||this.canvas.height||1,i=Math.max(1,Math.floor(t*e)),s=Math.max(1,Math.floor(r*e));return this.canvas.width===i&&this.canvas.height===s?!1:(this.canvas.width=i,this.canvas.height=s,!0)}toPoint(e,t){const r=this.canvas.getBoundingClientRect(),i=Math.max(r.width,1),s=Math.max(r.height,1),n=me((e-r.left)/i),o=1-me((t-r.top)/s);return{x:n,y:o}}correctX(e){const t=this.canvas.width/Math.max(this.canvas.height,1);return t<1?e*t:e}correctY(e){const t=this.canvas.width/Math.max(this.canvas.height,1);return t>1?e/t:e}correctRadius(e){const t=this.canvas.width/Math.max(this.canvas.height,1);return t>1?e*t:e}makeColor(e,t=1){const r=Ve(ae(e),this.cfg.colorSaturation,this.cfg.colorValue),i=this.cfg.colorIntensity*t;return{r:r.r*i,g:r.g*i,b:r.b*i}}nextColor(e=1){const t=this.makeColor(this.hue,e);return this.hue=ae(this.hue+this.cfg.colorStep),t}queue(e){this.inputs.length>=128&&this.inputs.shift(),this.inputs.push(e)}wake(){typeof this.view.requestAnimationFrame=="function"&&(this.lastInput=typeof this.view.performance?.now=="function"?this.view.performance.now():Date.now(),this.active=!0,!this.frame&&this.visible&&(this.lastTime=this.lastInput,this.frame=this.view.requestAnimationFrame(this.update)))}stop(){this.frame&&typeof this.view.cancelAnimationFrame=="function"&&(this.view.cancelAnimationFrame(this.frame),this.frame=0)}applyInputs(){const e=Math.min(this.inputs.length,10);for(let t=0;t<e;t+=1){const r=this.inputs.shift();r&&this.applySplat(r)}}applySplat(e){if(!this.prog||!this.velocity||!this.dye)return;const t=this.prog.splat,r=this.gl,i=this.velocity,s=this.dye;this.bindProg(t),this.u1f(t,"aspectRatio",this.canvas.width/Math.max(this.canvas.height,1)),this.u2f(t,"point",e.x,e.y),this.u1f(t,"radius",this.correctRadius(this.cfg.splatRadius*(e.radius??1)/100)),this.u1i(t,"uTarget",this.attachTex(i.read,0)),this.u3f(t,"color",e.vx,e.vy,0),this.blit(i.write),i.swap(),this.u1i(t,"uTarget",this.attachTex(s.read,0)),this.u3f(t,"color",e.color.r,e.color.g,e.color.b),this.blit(s.write),s.swap(),r.bindTexture(r.TEXTURE_2D,null)}step(e){if(!this.prog||!this.velocity||!this.pressure||!this.dye||!this.divergence||!this.curlFbo)return;const t=this.gl,r=this.prog,i=this.velocity,s=this.pressure,n=this.dye,o=this.divergence,l=this.curlFbo;t.disable(t.BLEND),this.bindProg(r.curl),this.u2f(r.curl,"texelSize",i.texelX,i.texelY),this.u1i(r.curl,"uVelocity",this.attachTex(i.read,0)),this.blit(l),this.bindProg(r.vorticity),this.u2f(r.vorticity,"texelSize",i.texelX,i.texelY),this.u1i(r.vorticity,"uVelocity",this.attachTex(i.read,0)),this.u1i(r.vorticity,"uCurl",this.attachTex(l,1)),this.u1f(r.vorticity,"curl",this.cfg.curl),this.u1f(r.vorticity,"dt",e),this.blit(i.write),i.swap(),this.bindProg(r.divergence),this.u2f(r.divergence,"texelSize",i.texelX,i.texelY),this.u1i(r.divergence,"uVelocity",this.attachTex(i.read,0)),this.blit(o),this.bindProg(r.clear),this.u1i(r.clear,"uTexture",this.attachTex(s.read,0)),this.u1f(r.clear,"value",this.cfg.pressure),this.blit(s.write),s.swap(),this.bindProg(r.pressure),this.u2f(r.pressure,"texelSize",i.texelX,i.texelY),this.u1i(r.pressure,"uDivergence",this.attachTex(o,0));for(let d=0;d<this.cfg.pressureIterations;d+=1)this.u1i(r.pressure,"uPressure",this.attachTex(s.read,1)),this.blit(s.write),s.swap();this.bindProg(r.gradient),this.u2f(r.gradient,"texelSize",i.texelX,i.texelY),this.u1i(r.gradient,"uPressure",this.attachTex(s.read,0)),this.u1i(r.gradient,"uVelocity",this.attachTex(i.read,1)),this.blit(i.write),i.swap(),this.bindProg(r.advection),this.u2f(r.advection,"texelSize",i.texelX,i.texelY),this.linear||this.u2f(r.advection,"dyeTexelSize",i.texelX,i.texelY);const p=this.attachTex(i.read,0);this.u1i(r.advection,"uVelocity",p),this.u1i(r.advection,"uSource",p),this.u1f(r.advection,"dt",e),this.u1f(r.advection,"dissipation",this.cfg.velocityDissipation),this.blit(i.write),i.swap(),this.linear||this.u2f(r.advection,"dyeTexelSize",n.texelX,n.texelY),this.u1i(r.advection,"uVelocity",this.attachTex(i.read,0)),this.u1i(r.advection,"uSource",this.attachTex(n.read,1)),this.u1f(r.advection,"dissipation",this.cfg.densityDissipation),this.blit(n.write),n.swap()}render(){if(!this.prog||!this.dye)return;const e=this.gl,t=this.prog.display,r=this.dye;this.clearScreen(),e.blendFunc(e.ONE,e.ONE_MINUS_SRC_ALPHA),e.enable(e.BLEND),this.bindProg(t),this.u2f(t,"texelSize",1/e.drawingBufferWidth,1/e.drawingBufferHeight),this.u1i(t,"uTexture",this.attachTex(r.read,0)),this.u1f(t,"uLightMode",this.lightMode?1:0),this.blit(null)}clearAll(){const e=this.gl,t=[this.divergence,this.curlFbo,this.dye?this.dye.read:null,this.dye?this.dye.write:null,this.velocity?this.velocity.read:null,this.velocity?this.velocity.write:null,this.pressure?this.pressure.read:null,this.pressure?this.pressure.write:null];e.disable(e.BLEND),e.clearColor(0,0,0,0);for(const r of t)r&&(e.viewport(0,0,r.width,r.height),e.bindFramebuffer(e.FRAMEBUFFER,r.raw),e.clear(e.COLOR_BUFFER_BIT));this.clearScreen()}clearScreen(){const e=this.gl;e.viewport(0,0,e.drawingBufferWidth,e.drawingBufferHeight),e.bindFramebuffer(e.FRAMEBUFFER,null),e.disable(e.BLEND),e.clearColor(0,0,0,0),e.clear(e.COLOR_BUFFER_BIT)}bindProg(e){this.gl.useProgram(e.raw)}attachTex(e,t){const r=this.gl;return r.activeTexture(r.TEXTURE0+t),r.bindTexture(r.TEXTURE_2D,e.texture),t}blit(e){const t=this.gl;e?(t.viewport(0,0,e.width,e.height),t.bindFramebuffer(t.FRAMEBUFFER,e.raw)):(t.viewport(0,0,t.drawingBufferWidth,t.drawingBufferHeight),t.bindFramebuffer(t.FRAMEBUFFER,null)),t.drawElements(t.TRIANGLES,6,t.UNSIGNED_SHORT,0)}u1i(e,t,r){const i=e.uniforms[t];i!=null&&this.gl.uniform1i(i,r)}u1f(e,t,r){const i=e.uniforms[t];i!=null&&this.gl.uniform1f(i,r)}u2f(e,t,r,i){const s=e.uniforms[t];s!=null&&this.gl.uniform2f(s,r,i)}u3f(e,t,r,i,s){const n=e.uniforms[t];n!=null&&this.gl.uniform3f(n,r,i,s)}releaseGl(){const e=this.gl;this.releaseTargets(),this.textures.forEach(t=>e.deleteTexture(t)),this.fbos.forEach(t=>e.deleteFramebuffer(t)),this.programs.forEach(t=>e.deleteProgram(t)),this.shaders.forEach(t=>e.deleteShader(t)),this.buffers.forEach(t=>e.deleteBuffer(t)),this.textures.clear(),this.fbos.clear(),this.programs.clear(),this.shaders.clear(),this.buffers.clear(),e.bindTexture(e.TEXTURE_2D,null),e.bindFramebuffer(e.FRAMEBUFFER,null),e.bindBuffer(e.ARRAY_BUFFER,null),e.bindBuffer(e.ELEMENT_ARRAY_BUFFER,null),e.useProgram(null),this.prog=null}}const ke=({simResolution:a=128,dyeResolution:e=640,densityDissipation:t=2.4,velocityDissipation:r=1.6,pressure:i=.8,pressureIterations:s=16,curl:n=13,splatRadius:o=.24,splatForce:l=4800,shading:p=!0,colorSpeed:d=.055,colorStep:M=.012,colorSaturation:C=.72,colorValue:T=1,colorIntensity:L=.26,idleMs:Z=3e3,maxPixelRatio:k=1.25,className:b="fixed inset-0 pointer-events-none w-full h-full -z-10",style:u,opacity:ee=.58,lightMode:B=!1})=>{const H=R.useRef(null),I=R.useRef(null),z=R.useRef(B);return z.current=B,R.useEffect(()=>{I.current?.setLightMode(B)},[B]),R.useEffect(()=>{const $=H.current;if(!$||typeof window>"u"||(typeof window.matchMedia=="function"?window.matchMedia("(prefers-reduced-motion: reduce)"):{matches:!1}).matches)return;let g=null,te=!1,P=!1,m=null,F=null;const ie=()=>{m!==null&&typeof window.cancelIdleCallback=="function"&&window.cancelIdleCallback(m),m=null,F!==null&&window.clearTimeout(F),F=null},G=()=>{if(te)return null;if(g)return g;if(P)return null;P=!0,ie();try{return g=new Oe($,{simResolution:a,dyeResolution:e,densityDissipation:t,velocityDissipation:r,pressure:i,pressureIterations:s,curl:n,splatRadius:o,splatForce:l,shading:p,colorSpeed:d,colorStep:M,colorSaturation:C,colorValue:T,colorIntensity:L,idleMs:Z,maxPixelRatio:k,lightMode:z.current}),I.current=g,g.setVisible(!document.hidden),g}catch{return null}},re=x=>{if(!x.isPrimary)return;const S=G();if(!S)return;const N=x,se=typeof N.getCoalescedEvents=="function"?N.getCoalescedEvents():[x];for(const X of se)S.move(X.clientX,X.clientY)},W=x=>{if(!x.isPrimary)return;const S=G();S&&S.splat(x.clientX,x.clientY)},Y=()=>{g?.resize()},q=()=>{g?.setVisible(!document.hidden)};return window.addEventListener("pointermove",re,{capture:!0,passive:!0}),window.addEventListener("pointerdown",W,{capture:!0,passive:!0}),window.addEventListener("resize",Y),document.addEventListener("visibilitychange",q),typeof window.requestIdleCallback=="function"?m=window.requestIdleCallback(()=>{G()},{timeout:800}):F=window.setTimeout(()=>{G()},350),()=>{te=!0,ie(),window.removeEventListener("pointermove",re,!0),window.removeEventListener("pointerdown",W,!0),window.removeEventListener("resize",Y),document.removeEventListener("visibilitychange",q),I.current=null,g?.destroy(),g=null}},[a,e,t,r,i,s,n,o,l,p,d,M,C,T,L,Z,k]),U.jsx("canvas",{ref:H,"aria-hidden":"true",className:b,style:{opacity:ee,...u}})};function pe(){if(typeof document>"u")return!1;const a=document.documentElement;return a.dataset.resolvedTheme==="dark"?!0:a.dataset.resolvedTheme==="light"?!1:a.classList.contains("dark")}function He(){if(typeof window>"u")return!1;const a=window.innerWidth>0&&window.innerWidth<768,e=typeof window.matchMedia=="function"&&window.matchMedia("(pointer: coarse)").matches,t=typeof navigator<"u"&&typeof navigator.hardwareConcurrency=="number"&&navigator.hardwareConcurrency>0&&navigator.hardwareConcurrency<=4;return a||e||t}const We=({variant:a="workspace"})=>{const[e,t]=R.useState(pe),[r]=R.useState(He);R.useEffect(()=>{t(pe());const n=()=>{t(pe())};window.addEventListener("mango-connect-theme-change",n);let o=null;return typeof MutationObserver=="function"&&(o=new MutationObserver(n),o.observe(document.documentElement,{attributes:!0,attributeFilter:["class","data-resolved-theme"]})),()=>{window.removeEventListener("mango-connect-theme-change",n),o?.disconnect()}},[]);const i=a==="hero",s=e?i?r?44:64:r?32:48:i?r?40:60:r?30:44;return U.jsxs("div",{"data-site-backdrop":a,"aria-hidden":"true",className:"mc-backdrop pointer-events-none fixed inset-0 z-0 overflow-hidden",children:[U.jsx(Me,{className:"!absolute inset-0 h-full w-full pointer-events-none",baseColor:e?"#0a0a0c":"#f4ebdc",midColor:e?"#1e1a14":"#ebd9be",bloomColor:e?"#6c4d32":"#d49650",bloomOpacity:e?.55:.42,vignetteColor:e?"rgba(0,0,0,0.58)":"rgba(124,62,18,0.16)",emberColor:e?"#eab846":"#d97706",emberCoreColor:e?void 0:"#fef08a",emberBlend:e?"lighter":"source-over",density:s,maxDpr:r?1:1.25,maxFps:r?24:32,speed:.85,interactive:!0}),U.jsx(ke,{className:"!absolute inset-0 h-full w-full pointer-events-none",lightMode:!e,simResolution:r?96:128,dyeResolution:r?448:640,pressureIterations:r?12:16,maxPixelRatio:r?1:1.25,opacity:e?i?.46:.32:i?.5:.36,colorIntensity:e?i?.24:.18:i?.34:.26,colorSaturation:e?.72:.86,colorValue:e?1:.85,splatRadius:i?.23:.2,densityDissipation:e?2.3:2.1,idleMs:r?2200:3200}),U.jsx("div",{className:"mc-hero-glow pointer-events-none absolute inset-0 opacity-40 dark:opacity-30"}),U.jsx("div",{className:"mc-ambient-veil pointer-events-none absolute inset-0"})]})};export{We as S};
