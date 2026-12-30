/* The planet behind every page (from the design, 2026-12). The earth is a circle, the light a tangent; they
   touch at one point, and that point is the thing that matters on the page. One canvas, drawn once,
   never loaded again: only the camera moves. Cameras of the public page: poses(). Cameras of the app:
   inside(). Cities: data.js. js/planet.js starts it and says which page is open.
   Map data: NASA night lights, Natural Earth roads and cities, GeoNames cities (CC BY 4.0). */
window.TangentGlobe = (() => {
  const { cities } = window.TANGENT, THREE = window.THREE;
  const rad = Math.PI / 180, clamp = (v, a, b) => Math.min(b, Math.max(a, v)), mix = (a, b, t) => a + (b - a) * t;
  const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const dir = (lon, lat) => new THREE.Vector3(Math.cos(lat * rad) * Math.sin(lon * rad), Math.sin(lat * rad), Math.cos(lat * rad) * Math.cos(lon * rad));
  const ints = s => new Int16Array(Uint8Array.from(atob(s), c => c.charCodeAt(0)).buffer);
  // from which side a city is seen, so that lit land lies towards the horizon
  const heading = { 纽约: -48, 洛杉矶: 38, 芝加哥: -20, 伦敦: 52, 都柏林: 60, 东京: -36, 大阪: -30, 圣保罗: 20, 悉尼: -30, 墨尔本: 20, 约翰内斯堡: 10, 深圳: 16, 上海: -30, 马德里: 34, 雅加达: -40, 迪拜: -40, 迈阿密: -12, 西雅图: 40 };

  const common = `
    uniform vec4 uHover,uRip,uQA,uQB;uniform float uDpr,uH;
    float near(vec3 n){float a=acos(clamp(dot(n,uHover.xyz),-1.,1.));return exp(-pow(a/.11,2.))*uHover.w;}
    float wave(vec3 n){float a=acos(clamp(dot(n,uRip.xyz),-1.,1.));return exp(-pow((a-uRip.w*1.5)/.07,2.))*pow(max(0.,1.-uRip.w),1.4)*step(.0001,uRip.w);}
    float zone(vec2 p,vec4 q){vec2 d=(p-q.xy)/max(q.zw,vec2(1.));return 1.-smoothstep(.45,1.25,length(d));}`;

  const shade = common + `
    float quiet(){vec2 p=vec2(gl_FragCoord.x/uDpr,uH-gl_FragCoord.y/uDpr);return max(zone(p,uQA),zone(p,uQB));}`;

  const earthV = `varying vec3 vL,vW;varying vec2 vUv;void main(){vL=position;vUv=uv;vec4 w=modelMatrix*vec4(position,1.);vW=w.xyz;gl_Position=projectionMatrix*viewMatrix*w;}`;
  const earthF = `precision highp float;varying vec3 vL,vW;varying vec2 vUv;uniform mat4 uM;uniform sampler2D tL,tT;uniform float uD,uDim,uSunAmt,uOn;uniform vec3 uSun,uMoon;${shade}
    void main(){
      vec3 n=normalize(vL),N=normalize(vW),V=normalize(vec3(0.,0.,uD)-N);float nv=max(dot(N,V),0.);
      float h=texture2D(tT,vUv).r,land=smoothstep(.05,.17,h),l=texture2D(tL,vUv).r;
      vec2 e=vec2(1./2048.,1./1024.)*.6;
      float hx=texture2D(tT,vUv+vec2(e.x,0.)).r-h,hy=texture2D(tT,vUv+vec2(0.,e.y)).r-h;
      vec3 E=normalize(cross(vec3(0.,1.,0.),n)+vec3(1e-5)),U=cross(n,E);
      vec3 B=normalize(mat3(uM)*(n-(E*hx+U*hy)*9.*land));
      float moon=max(dot(B,uMoon),0.);
      vec3 H=normalize(uMoon+V);float glint=pow(max(dot(N,H),0.),20.)*(1.-land);
      vec3 sea=vec3(.004,.010,.026)+vec3(.026,.046,.096)*glint;
      vec3 ground=vec3(.036,.058,.112)*(.12+1.9*moon*moon+.35*moon)*(.62+1.25*h);
      vec3 col=mix(sea,ground,land);
      float a=pow(l,1.5),g=near(n),w=wave(n),q=quiet();
      vec3 lamp=mix(vec3(.62,.28,.10),vec3(1.,.70,.36),smoothstep(.03,.34,a));
      lamp=mix(lamp,vec3(1.,.94,.84),smoothstep(.42,.95,a));
      float air=smoothstep(.02,.34,nv);
      vec3 light=lamp*a*2.05*(1.+1.5*g+2.6*w)*air*uOn;
      light+=vec3(.30,.45,.85)*(w*.05+g*.018)*(.4+land);
      col=col*mix(1.,.45,q)+light*uDim*mix(1.,.10,q);
      float s=dot(N,uSun),dawn=smoothstep(-.02,.44,s);
      float rim=pow(1.-nv,4.);
      col+=vec3(.20,.38,.85)*rim*(.16+.7*dawn*uSunAmt);
      col+=mix(vec3(.10,.22,.62),vec3(.72,.86,1.),dawn)*pow(dawn,2.2)*uSunAmt*.75*rim;
      gl_FragColor=vec4(col,1.);}`;

  const ptsV = `attribute float pop;varying float vB;varying vec3 vC;uniform mat4 uM;uniform float uR,uTime,uD;${common}
    void main(){vec3 n=normalize(position);float g=near(n),w=wave(n),r=fract(sin(dot(n.xy,vec2(91.7,47.3)))*4375.5);
      vec3 N=mat3(uM)*n;float nv=dot(N,normalize(vec3(0.,0.,uD)-N));
      float tw=.86+.14*sin(uTime*(.5+r*1.3)+r*40.);
      vB=(.16+.75*pop)*tw*(1.+2.*g+3.*w)*smoothstep(.02,.3,nv);
      vC=mix(vec3(1.,.74,.44),vec3(1.,.96,.9),clamp(pop+g*.5,0.,1.));
      gl_Position=projectionMatrix*viewMatrix*vec4(N*(1.0008+(.004+.022*r)*g+.012*w),1.);
      gl_PointSize=(1.3+3.4*pop*pop)*(1.+1.0*g+1.0*w)*uDpr*clamp(uR/760.,.6,1.7);}`;
  const ptsF = `precision highp float;varying float vB;varying vec3 vC;uniform float uDim,uOn;${shade}
    void main(){float d=length(gl_PointCoord-.5)*2.;float a=smoothstep(1.,.0,d);gl_FragColor=vec4(vC*a*a*vB*uDim*uOn*mix(1.,.1,quiet()),1.);}`;

  const colV = `attribute vec3 iDir;attribute vec2 iHC;varying vec3 vP;varying float vH,vS,vN;uniform mat4 uM;uniform vec4 uRise;uniform float uW,uTall;
    void main(){float k=(abs(iHC.y-uRise.x)<.5?uRise.y:0.)+(abs(iHC.y-uRise.z)<.5?uRise.w:0.);
      float s=fract(sin(dot(iDir.xy,vec2(12.9,78.2)))*43758.5);
      k=clamp(k*1.6-s*.6,0.,1.);k=1.-pow(1.-k,3.);
      vec3 E=normalize(cross(vec3(0.,1.,0.),iDir)),U=cross(iDir,E);
      float h=iHC.x*uTall*k,w=uW*(.7+.6*s);
      vec3 p=iDir*(1.+(position.y+.5)*h)+(E*position.x+U*position.z)*w;
      vec3 N=mat3(uM)*(E*normal.x+U*normal.z+iDir*normal.y);
      vP=vec3((position.x+position.z)*3.,(position.y+.5)*h,s);vH=h;vS=normal.y;vN=.5+.5*dot(N,normalize(vec3(-.6,.5,.6)));
      gl_Position=k<.004?vec4(2.,2.,2.,1.):projectionMatrix*viewMatrix*(uM*vec4(p,1.));}`;
  const colF = `precision highp float;varying vec3 vP;varying float vH,vS,vN;uniform float uDim,uR,uDpr;
    float hs(vec2 p){return fract(sin(dot(p,vec2(41.3,289.1)))*45758.5);}
    void main(){float y=vP.y/max(vH,1e-4),r=vP.y*170.,f=fract(r),k=hs(vec2(floor(r),vP.z*91.));
      float row=smoothstep(.0,.22,f)*smoothstep(1.,.62,f)*smoothstep(.38,.62,k);
      vec3 warm=mix(vec3(1.,.66,.32),vec3(1.,.95,.86),clamp(y*.8+k*.3,0.,1.));
      vec3 col=mix(vec3(.035,.055,.12),vec3(.10,.16,.32),vN)+warm*mix(.42,row,smoothstep(5.,13.,uR*uDpr/170.))*(.22+.66*y)*(.35+.75*vN)*(.5+.5*smoothstep(.0,.06,vH));
      col+=vec3(1.,.62,.28)*exp(-y*6.)*.55*vN;
      col+=vec3(.55,.74,1.)*pow(y,7.)*.55;
      if(vS>.5)col=mix(vec3(.16,.23,.42),vec3(.86,.93,1.),smoothstep(.02,.085,vH));
      gl_FragColor=vec4(col*uDim,1.);}`;

  const skyV = `void main(){gl_Position=vec4(position.xy,0.,1.);}`;
  const skyF = `precision highp float;uniform float uDpr,uH,uR,uTime,uSunAmt,uBurst,uCore,uLine,uLen,uGlow,uDim;uniform vec2 uC,uS,uP,uT;
    float hs(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
    void main(){vec2 p=vec2(gl_FragCoord.x/uDpr,uH-gl_FragCoord.y/uDpr),v=p-uC;float d=length(v),x=(d-uR)/uR;vec2 u=v/d;
      float s=pow(clamp(dot(u,uS)*.5+.5,0.,1.),9.);vec3 c=vec3(0.);
      float out_=smoothstep(-.6,.6,d-uR);
      vec3 blue=vec3(.24,.46,1.),ice=vec3(.80,.90,1.);
      c+=out_*(blue*exp(-x*30.)*(.13+.85*s*uSunAmt)+blue*exp(-x*7.)*(.02+.26*s*uSunAmt)+blue*exp(-x*2.2)*.09*s*uSunAmt);
      c+=(1.-out_)*blue*exp(min(x,0.)*46.)*(.10+.5*s*uSunAmt);
      c+=ice*exp(-abs(d-uR)/1.1)*(.16+.8*s*s*uSunAmt);
      vec2 b=uC+uS*uR;float g=length(p-b)/uR;vec2 tb=vec2(-uS.y,uS.x);float al=abs(dot(p-b,tb))/uR,ac=abs(dot(p-b,uS))/uR;
      float k=uCore/(.018*uR);c+=uBurst*(ice*exp(-pow(g/(.018*k),2.))*1.6+mix(blue,ice,.45)*.0065*k/(g+.012*k)*exp(-g*4.)+ice*exp(-al*9./k)*exp(-ac*130./k)*.5);
      for(int i=0;i<2;i++){float z=i==0?74.:131.;vec2 q=floor(p/z)+float(i)*17.,o=vec2(hs(q),hs(q+7.7)),f=fract(p/z);float m=hs(q+3.1);
        float r=length((f-(.1+.8*o))*z);c+=step(.45,m)*out_*exp(-r*r*2.4)*(.10+.55*pow(hs(q+9.),4.))*(.8+.2*sin(uTime*.6+m*50.))*vec3(.86,.92,1.);}
      vec2 lp=p-uP;float t=dot(lp,uT),n=abs(dot(lp,vec2(-uT.y,uT.x))),fade=exp(-pow(t/uLen,2.));
      c+=uLine*fade*(mix(vec3(.45,.65,1.),vec3(1.),exp(-abs(t)/140.))*smoothstep(1.25,.1,n)*.85+blue*exp(-n/7.)*.13);
      float gd=length(lp);c+=uGlow*(vec3(1.,.70,.38)*exp(-gd*gd/5200.)*.20+vec3(1.,.95,.88)*exp(-gd*gd/14.)*1.1);
      c+=(hs(gl_FragCoord.xy*.013+fract(uTime))-.5)/200.;
      gl_FragColor=vec4(c,1.);}`;

  function start({ canvas, labels, sections, onFrame, onSelect, keep, dock, contact }) {
    let stirred = 0; const stir = () => { stirred = performance.now(); };
    let gl;
    try { gl = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' }); } catch (e) { return null; }
    gl.outputColorSpace = THREE.LinearSRGBColorSpace; gl.setClearColor(0x04060d, 1); gl.autoClear = true;
    const scene = new THREE.Scene(), cam = new THREE.PerspectiveCamera(), M = new THREE.Matrix4(), q = new THREE.Quaternion();
    const U = {}; const u = (k, v) => U[k] = { value: v };
    u('uM', M); u('uHover', new THREE.Vector4(0, 0, 1, 0)); u('uRip', new THREE.Vector4(0, 0, 1, 0)); u('uQA', new THREE.Vector4(-9e3, 0, 1, 1)); u('uQB', new THREE.Vector4(-9e3, 0, 1, 1));
    for (const k of ['uDpr', 'uH', 'uD', 'uR', 'uTime', 'uDim', 'uSunAmt', 'uBurst', 'uCore', 'uLine', 'uLen', 'uGlow', 'uOn']) u(k, k === 'uOn' ? 0 : 1);
    u('uSun', new THREE.Vector3()); u('uMoon', new THREE.Vector3(-.55, .55, .63).normalize()); u('uC', new THREE.Vector2()); u('uS', new THREE.Vector2()); u('uP', new THREE.Vector2()); u('uT', new THREE.Vector2());
    u('uRise', new THREE.Vector4(-1, 0, -1, 0)); u('uW', .0034); u('uTall', .135); u('tL', null); u('tT', null);
    const mat = (v, f, o) => new THREE.ShaderMaterial({ uniforms: U, vertexShader: v, fragmentShader: f, ...o });
    const add = { blending: THREE.AdditiveBlending, depthWrite: false, transparent: true };

    const X = 220, Y = 140, pos = [], uv = [], idx = [];
    for (let j = 0; j <= Y; j++) for (let i = 0; i <= X; i++) { const p = dir(i / X * 360 - 180, j / Y * 180 - 90); pos.push(p.x, p.y, p.z); uv.push(i / X, j / Y); if (i < X && j < Y) { const a = j * (X + 1) + i, b = a + X + 1; idx.push(a, a + 1, b, b, a + 1, b + 1); } }
    const eg = new THREE.BufferGeometry(); eg.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); eg.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2)); eg.setIndex(idx);
    const earth = new THREE.Mesh(eg, mat(earthV, earthF)); earth.matrixAutoUpdate = false; earth.matrix = M;

    const pd = ints(window.TANGENT.pts), pn = pd.length / 3, pp = new Float32Array(pn * 3), po = new Float32Array(pn);
    for (let i = 0; i < pn; i++) { const p = dir(pd[i * 3] / 32767 * 181, pd[i * 3 + 1] / 32767 * 91); pp.set([p.x, p.y, p.z], i * 3); po[i] = clamp((pd[i * 3 + 2] / 3000 - 4.1) / 3.1, 0, 1); }
    const pg = new THREE.BufferGeometry(); pg.setAttribute('position', new THREE.BufferAttribute(pp, 3)); pg.setAttribute('pop', new THREE.BufferAttribute(po, 1));
    const pts = new THREE.Points(pg, mat(ptsV, ptsF, add));

    const cd = ints(window.TANGENT.cols), cn = cd.length / 3, cp = new Float32Array(cn * 3), ch = new Float32Array(cn * 2);
    for (let i = 0; i < cn; i++) { const p = dir(cd[i * 3] / 32767 * 181, cd[i * 3 + 1] / 32767 * 91), v = cd[i * 3 + 2]; cp.set([p.x, p.y, p.z], i * 3); ch.set([(v >> 6) / 255, v & 63], i * 2); }
    const bg = new THREE.InstancedBufferGeometry().copy(new THREE.BoxGeometry(1, 1, 1)); bg.instanceCount = cn; bg.setAttribute('iDir', new THREE.InstancedBufferAttribute(cp, 3)); bg.setAttribute('iHC', new THREE.InstancedBufferAttribute(ch, 2));
    const bars = new THREE.Mesh(bg, mat(colV, colF));
    const tri = new THREE.BufferGeometry(); tri.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
    const sky = new THREE.Mesh(tri, mat(skyV, skyF, { ...add, depthTest: false }));
    [earth, bars, pts, sky].forEach((m, i) => { m.renderOrder = i; m.frustumCulled = false; scene.add(m); });

    let w = 0, h = 0, dpr = 1, coarse = 1, narrow = false, D = 2.6, f = 1, C = { x: 0, y: 0 }, R = 1;
    const size = () => { w = innerWidth; h = innerHeight; narrow = w < 900; dpr = Math.min(devicePixelRatio || 1, 2); if (w * h * dpr * dpr > 6e6) dpr = Math.sqrt(6e6 / w / h); dpr *= coarse; gl.setPixelRatio(dpr); gl.setSize(w, h, false); U.uDpr.value = dpr; U.uH.value = h; };
    size(); addEventListener('resize', size);
    const load = (src, k) => new Promise(ok => new THREE.TextureLoader().load(src, t => { t.wrapS = THREE.RepeatWrapping; t.anisotropy = Math.min(8, gl.capabilities.getMaxAnisotropy()); t.minFilter = THREE.LinearMipmapLinearFilter; t.colorSpace = THREE.NoColorSpace; U[k].value = t; ok(); }, undefined, ok));
    const big = gl.capabilities.maxTextureSize >= 8192 && w * dpr > 1000;
    load('/planet/terrain.webp', 'tT'); load(big ? '/planet/lights-8k.webp' : '/planet/lights-4k.webp', 'tL').then(() => lit = performance.now());
    let lit = 0;

    /* Cameras: r radius of the earth, top height of the horizon, cx its centre, tx/ty where the chosen city stands.
       The public page comes and goes, so its parts are asked for each time. */
    const anchor = () => { const d = dock(); return d ? d.getBoundingClientRect().top : h; };
    const poses = sel => narrow ? [
      { r: mix(.52, .80, sel) * h, top: mix(.45, .43, sel) * h, cx: mix(.55, .72, sel) * w, D: 2.5, tx: .36 * w, ty: .60 * h, dim: 1, sun: .55, burst: 0, core: 14, len: .7 * w, line: 1, rise: 1, a: 62, la: 112, city: 1, gap: 0 },
      { r: Math.max(.42 * h, .55 * w), top: anchor() - .30 * h, cx: .56 * w, D: 2.6, tx: .50 * w, ty: anchor() - .13 * h, dim: .9, sun: .5, burst: 0, core: 14, len: .5 * w, line: 1, rise: 0, a: 62, la: 100, city: 1, gap: 0 },
      { r: 1.1 * h, top: 1.05 * h, cx: .5 * w, D: 2.6, tx: .5 * w, ty: 1.1 * h, dim: .6, sun: .35, burst: 0, core: 14, len: .5 * w, line: 0, rise: 0, a: 70, la: 90, city: 1, gap: 0 },
      { r: .95 * h, top: .47 * h, cx: .86 * w, D: 2.4, tx: .4 * w, ty: .66 * h, dim: .8, sun: 1.0, burst: 1, core: 14, len: 1.1 * w, line: 1, rise: 0, a: 104, la: 104, city: 0, gap: 0 }
    ] : [
      { r: mix(.84, 1.24, sel) * h, top: mix(.15, .12, sel) * h, cx: mix(.70, .80, sel) * w, D: 2.35, tx: .60 * w, ty: .50 * h, dim: 1, sun: .6, burst: 0, core: 24, len: .52 * w, line: 1, rise: 1, a: 58, la: 108, city: 1, gap: 0 },
      { r: .47 * h, top: .10 * h, cx: .80 * w, D: 2.8, tx: .775 * w, ty: .40 * h, dim: 1, sun: .6, burst: 0, core: 24, len: .15 * w, line: 1, rise: 0, a: 52, la: 100, city: 1, gap: 0 },
      { r: 1.5 * h, top: .93 * h, cx: .5 * w, D: 2.6, tx: .6 * w, ty: 1.1 * h, dim: .7, sun: .4, burst: 0, core: 24, len: .4 * w, line: 0, rise: 0, a: 80, la: 90, city: 1, gap: 0 },
      { r: 1.5 * h, top: .33 * h, cx: .80 * w, D: 2.2, tx: .52 * w, ty: .60 * h, dim: .85, sun: 1.1, burst: 1, core: 24, len: .9 * w, line: 1, rise: 0, a: 107, la: 107, city: 0, gap: 0 }
    ];
    /* Inside the app every camera stands on the middle axis, and the line keeps the height of the .stage of the page.
       chat: the planet carries the line one types on. answer, today: the city of the matter turns up to the line and
       its skyline rises. assets: the small planet rests on the line. gap: no figures yet, so the two do not touch. */
    const inside = () => { const c = touch, base = { dim: 1, burst: 0, core: 6, line: 1, rise: 0, city: 0, gap: 0, cx: c.x, tx: c.x, a: 90, la: 90, sun: .6 }, R0 = Math.max(1.02 * h, .78 * w), up = { ...base, r: R0, top: c.y - .042 * h, D: 2.15, ty: c.y, len: (narrow ? .5 : .30) * w, city: 1, rise: 1, tall: Math.min(.135, (c.h || 150) * .56 / R0) }, idle = { ...base, r: R0 * 1.15, top: c.y + 34, D: 2.1, ty: c.y + .16 * h, len: (narrow ? .6 : .30) * w, gap: 34 };
      return {
        chat: { ...base, r: Math.max(1.75 * h, 1.12 * w), top: c.y, D: 2.0, tx: c.x + (narrow ? 0 : .05 * w), ty: c.y + .13 * h, burst: .8, len: (narrow ? .55 : .34) * w },
        answer: sel ? up : idle, today: sel ? up : idle, soon: idle,
        assets: { ...base, r: .145 * h, top: c.y - .29 * h, D: 3, ty: c.y - .16 * h, sun: .75, len: (narrow ? .8 : .36) * w, a: 46, la: -90 }
      }; };
    let view = 'site', vt = 1, from = null, goal = null, goalT = 0, flare = 0; const touch = { x: innerWidth * .6, y: innerHeight * .4, set: false };
    const setView = (v, o = {}) => { if (v !== view) { from = P && { ...P }; vt = still.matches || !P ? 1 : 0; touch.set = false; } stir(); view = v; goal = o.goal ? { ...o.goal, n: '' } : null; goalT = goal ? 1 : 0; if (goal) goal.v = dir(goal.lon, goal.lat); };
    const blend = (a, b, t) => { const o = {}; for (const k in b) o[k] = mix(k in a ? a[k] : b[k], b[k], t); return o; };
    let sect = 0, P = null;
    const where = () => { const parts = sections(); if (parts.length < 2) return; const m = scrollY + h / 2, c = parts.map(s => s.offsetTop + Math.min(s.offsetHeight, h * 1.1) / 2); let i = 0; while (i < c.length - 2 && m > c[i + 1]) i++; sect = i + smooth(.18, .82, (m - c[i]) / (c[i + 1] - c[i])); };

    const project = v => ({ x: C.x + f * v.x / (D - v.z), y: C.y - f * v.y / (D - v.z), z: v.z - 1 / D });
    const unproject = (x, y, hard) => { let a = x - C.x, b = y - C.y; const L = Math.hypot(a, b), m = R * .985; if (L > m) { if (hard && L > R) return null; a *= m / L; b *= m / L; } const d = new THREE.Vector3(a / f, -b / f, -1), A = d.lengthSq(), t = (D - Math.sqrt(Math.max(0, D * D - A * (D * D - 1)))) / A; return d.multiplyScalar(t).add(new THREE.Vector3(0, 0, D)).normalize(); };
    const qx = new THREE.Vector3(1, 0, 0), qy = new THREE.Vector3(0, 1, 0), qz = new THREE.Vector3(0, 0, 1), Q = (a, r) => new THREE.Quaternion().setFromAxisAngle(a, r);
    const aim = c => { const v = unproject(P.tx, P.ty), la = c.lat * rad, dl = Math.asin(clamp(v.x / Math.cos(la), -.95, .95)); let a = Math.atan2(Math.sin(la), Math.cos(la) * Math.cos(dl)) - Math.atan2(v.y, v.z); const q0 = Q(qx, a).multiply(Q(qy, dl - c.lon * rad)), now = c.v.clone().applyQuaternion(q0); return Q(now, (heading[c.n] || 0) * rad).multiply(q0); };

    cities.forEach((c, i) => { c.i = i; c.v = dir(c.lon, c.lat); const b = document.createElement('button'); b.type = 'button'; b.className = 'city'; b.textContent = c.n; b.addEventListener('click', () => select(c)); b.addEventListener('pointerenter', () => { hot = c; }); b.addEventListener('pointerleave', () => { if (hot === c) hot = null; }); labels.append(b); c.el = b; });
    let sel = null, hot = null, selAmt = 0, fly = null, drag = null, spin = { x: 0, y: .00035 }, hoverAmt = 0, mouse = null, limb = 112, rip = -1, riseA = 0, prev = null, riseB = 0, lineAmt = 0, frame = 0, last = performance.now(), T = 0;
    q.copy(Q(qx, .25)).multiply(Q(qy, 1.2));

    function select(c, quiet) {
      stir();
      if (c === sel) return; if (sel) { prev = sel; riseB = riseA; } sel = c; riseA = 0; hot = null; spin.x = spin.y = 0;
      if (c) { fly = { from: q.clone(), t: still.matches ? 1 : 0, far: 0 }; if (still.matches) lineAmt = 1; } else { fly = null; spin.y = .00035; }
      onSelect(c, quiet);
    }
    const hit = (x, y, r = 28) => { let b = null, bd = r; for (const c of cities) { if (!c.s || c.s.z < .04) continue; const d = Math.hypot(c.s.x - x, c.s.y - y) + (c.tier - 1) * 3; if (d < bd) { bd = d; b = c; } } return b; };
    canvas.addEventListener('pointerdown', e => { if (e.button) return; drag = { x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY, far: false, on: (view === 'site' || !sel) && !!unproject(e.clientX, e.clientY, true), touch: e.pointerType === 'touch' }; if (drag.on) canvas.setPointerCapture(e.pointerId); });
    canvas.addEventListener('pointermove', e => {
      if (e.pointerType !== 'touch' || drag) mouse = { x: e.clientX, y: e.clientY };
      if (drag && drag.on) { const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) > 6) { if (!drag.far) { drag.far = true; fly = null; document.body.classList.add('dragging', 'moved'); } } if (drag.far) { const ry = dx / R, rx = drag.touch ? 0 : dy / R; q.premultiply(Q(qy, ry)).premultiply(Q(qx, rx)); spin.y = clamp(ry, -.025, .025); spin.x = clamp(rx, -.025, .025); } drag.x = e.clientX; drag.y = e.clientY; }
      else { hot = view === 'site' ? hit(e.clientX, e.clientY) : null; canvas.style.cursor = hot ? 'pointer' : unproject(e.clientX, e.clientY, true) ? 'grab' : ''; }
    });
    const up = e => { if (drag && !drag.far && e.type === 'pointerup') { const c = view === 'site' ? hit(e.clientX, e.clientY, 36) : null, v = unproject(e.clientX, e.clientY, true); if (v) { ripple(c ? c.v : v.clone().applyQuaternion(q.clone().invert())); document.body.classList.add('moved'); } if (c) select(c); } drag = null; document.body.classList.remove('dragging'); if (e.pointerType === 'touch') mouse = null; };
    canvas.addEventListener('pointerup', up); canvas.addEventListener('pointercancel', up); canvas.addEventListener('pointerleave', () => { if (!drag) { mouse = null; hot = null; } });
    const ripple = v => { U.uRip.value.set(v.x, v.y, v.z, 0); rip = 0; };

    /* A computer that cannot keep up gets a coarser picture, and after that fewer pictures. */
    let slow = 0, seen = 0, weak = false;
    const judge = ms => { if (ms > 400) return; seen++; if (ms > 34) slow++; if (seen < 45) return; if (slow > 28) { if (coarse > .5) { coarse *= .7; size(); } else weak = true; } seen = slow = 0; };
    ['pointermove', 'pointerdown', 'wheel', 'scroll', 'keydown', 'input', 'resize'].forEach(n => addEventListener(n, stir, { passive: true, capture: true }));

    function tick(now) {
      requestAnimationFrame(tick); if (document.hidden) { last = now; return; }
      // Nothing moves but the slow turn of the earth: a third of the pictures is enough, and saves the battery.
      const busy = vt < 1 || drag || rip >= 0 || flare > .02 || (fly && fly.t < 1) || goalT > 0 || now - stirred < 900;
      if (!busy && now - last < (weak ? 160 : 48)) return;
      if (busy) judge(now - last);
      const dt = Math.min(50, now - last), k = dt / 16.7, ease = s => 1 - Math.pow(1 - s, k); last = now; frame++; if (!still.matches) T += dt / 1000; where();
      selAmt += ((sel ? 1 : 0) - selAmt) * (still.matches ? 1 : ease(.055));
      const site = view === 'site'; let roll = 0;
      if (!site) { const c = contact && contact(view); if (c) { const x0 = touch.x; touch.x = touch.set ? mix(touch.x, c.x, still.matches ? 1 : ease(.13)) : c.x; if (touch.set) roll = touch.x - x0; touch.y = c.y; touch.h = c.h || 150; touch.set = true; } }
      if (site) { const ps = poses(selAmt), i = Math.min(2, Math.floor(sect)); P = blend(ps[i], ps[i + 1], sect - i); } else { P = inside()[view]; P.dim *= mix(1, .3, smooth(0, .7 * h, scrollY)); }
      if (vt < 1) { vt = Math.min(1, vt + dt / 1500); if (from) P = blend(from, P, vt < .5 ? 4 * vt ** 3 : 1 - Math.pow(-2 * vt + 2, 3) / 2); }
      let pull = 1;
      if (fly && sel) { if (fly.t < 1) { fly.t = Math.min(1, fly.t + dt / 1900); pull = 1 - Math.sin(fly.t * Math.PI) * .20 * clamp(fly.far, 0, 1); } }
      R = P.r * pull; D = P.D; C.x = P.cx; C.y = P.top + P.r * mix(1, pull, .35); f = R * Math.sqrt(D * D - 1);
      if (sel && fly) { const to = aim(sel); if (fly.t === 0 || !fly.far) fly.far = fly.from.angleTo(to) / 1.2; const e = fly.t < .5 ? 4 * fly.t ** 3 : 1 - Math.pow(-2 * fly.t + 2, 3) / 2; q.slerpQuaternions(fly.from, to, e); if (fly.t > .62 && rip < 0 && !fly.rung) { fly.rung = 1; ripple(sel.v); } }
      else if (goal && goalT > 0 && !drag) { goalT -= dt / 3200; q.slerp(aim(goal), still.matches ? 1 : ease(.05)); }
      else if (!drag) { q.premultiply(Q(qy, spin.y * k)).premultiply(Q(qx, spin.x * k)); const rest = sel || still.matches ? 0 : .00035; spin.y += (rest - spin.y) * ease(.045); spin.x += -spin.x * ease(.06); if (!sel) { const n = qy.clone().applyQuaternion(q), m = Math.hypot(n.x, n.y); if (m > .3) q.premultiply(Q(qz, Math.atan2(n.x, n.y) * ease(.008))); } }
      if (roll) q.premultiply(Q(qz, (P.la > 0 ? 1 : -1) * roll / R));
      q.normalize(); M.makeRotationFromQuaternion(q);

      const e = cam.projectionMatrix.elements, nr = .05, fr = 12; e.fill(0); e[0] = 2 * f / w; e[5] = 2 * f / h; e[8] = -(2 * C.x / w - 1); e[9] = -(1 - 2 * C.y / h); e[10] = -(fr + nr) / (fr - nr); e[11] = -1; e[14] = -2 * fr * nr / (fr - nr); cam.projectionMatrixInverse.copy(cam.projectionMatrix).invert(); cam.position.set(0, 0, D);
      for (const c of cities) c.s = project(c.v.clone().applyQuaternion(q));
      if (sel && !fly && (sel.s.z < -.01 || (site && sect < .5 && (sel.s.x < 0 || sel.s.x > w - 20 || sel.s.y < 40 || sel.s.y > h - 60)))) { limb = clamp(Math.atan2(C.y - sel.s.y, sel.s.x - C.x) / rad, 40, 150); select(null); }

      // the line: through the chosen city, tangent to the circle there; along the horizon when none is chosen
      const land = sel ? (fly ? smooth(.55, 1, fly.t) : 1) : 1; lineAmt += (land * P.line * (vt < .5 ? 0 : 1) - lineAmt) * ease(sel && fly && fly.t < .5 ? .25 : .09);
      limb += (P.la - limb) * (still.matches ? 1 : ease(site && sect < .5 ? .02 : .25));
      const la = limb * rad, lp = { x: C.x + R * Math.cos(la), y: C.y - R * Math.sin(la) }, use = sel ? P.city : 0, pt = { x: mix(lp.x, sel ? sel.s.x : 0, use), y: mix(lp.y, sel ? sel.s.y : 0, use) };
      const nx = pt.x - C.x, ny = pt.y - C.y, nl = Math.hypot(nx, ny) || 1, ang = Math.atan2(-nx / nl, ny / nl < 0 ? -ny / nl : 1e-3);
      const gap = P.gap * (1 - use); U.uP.value.set(pt.x + nx / nl * gap, pt.y + ny / nl * gap); U.uT.value.set(-ny / nl, nx / nl); U.uLine.value = lineAmt; U.uLen.value = P.len * (.25 + .75 * lineAmt) * (site ? mix(.34, 1, Math.max(selAmt, smooth(2.2, 3, sect))) : 1);
      const on = smooth(0, 1400, lit ? now - lit : 0); U.uOn.value = still.matches ? (lit ? 1 : 0) : on;
      U.uTall.value = P.tall || .135; U.uGlow.value = lineAmt * use ;flare += -flare * ease(.05); U.uBurst.value = P.burst * P.burst * (vt < 1 ? vt : 1) + flare * 1.2; U.uCore.value = P.core + flare * 26; U.uSunAmt.value = P.sun; U.uDim.value = P.dim; U.uD.value = D; U.uR.value = R; U.uTime.value = T; U.uC.value.set(C.x, C.y);
      const sa = P.a * rad; U.uS.value.set(Math.cos(sa), -Math.sin(sa)); U.uSun.value.set(Math.cos(sa) * .5, Math.sin(sa) * .5, -.86).normalize();
      riseA += ((sel && land > .3 ? P.rise : 0) - riseA) * ease(.05); riseB += -riseB * ease(.09); if (still.matches && sel) riseA = P.rise;
      const peek = hot && hot !== sel ? hot : null; if (peek) { if (prev !== peek) { prev = peek; riseB = 0; } riseB += (.6 - riseB) * ease(.14); }
      U.uRise.value.set(sel ? sel.i : -1, riseA, prev ? prev.i : -1, prev === sel ? 0 : riseB);
      const over = mouse && !(drag && drag.far && drag.touch) ? unproject(mouse.x, mouse.y, true) : null; hoverAmt += ((over ? 1 : 0) - hoverAmt) * ease(.1); if (over) { over.applyQuaternion(q.clone().invert()); const hv = U.uHover.value, s = ease(.22); hv.set(mix(hv.x, over.x, s), mix(hv.y, over.y, s), mix(hv.z, over.z, s), 0); const L = Math.hypot(hv.x, hv.y, hv.z) || 1; hv.x /= L; hv.y /= L; hv.z /= L; } U.uHover.value.w = hoverAmt;
      if (rip >= 0) { rip += dt / 2100; U.uRip.value.w = still.matches ? 0 : Math.max(.0002, rip); if (rip > 1) { rip = -1; U.uRip.value.w = 0; } }

      onFrame({ view, sect, w, h, narrow, city: sel, at: sel && sel.s, amt: sel ? lineAmt * land : 0, angle: ang, quiet: (k, r) => { const v = U[k].value; r ? v.set(r.x, r.y, r.rx, r.ry) : v.set(-9e3, 0, 1, 1); } });
      if (frame % 8 === 1) layout();
      for (const c of cities) if (c.show) c.el.style.transform = `translate(${c.s.x.toFixed(1)}px,${c.s.y.toFixed(1)}px)`;
      gl.render(scene, cam);
    }
    function layout() {
      const site = view === 'site';
      const boxes = (view === 'site' ? keep() : []).map(n => n.getBoundingClientRect()).filter(r => r.width && r.bottom > 0 && r.top < h).map(r => [r.left - 14, r.top - 8, r.right + 14, r.bottom + 8]);
      if (sel && site && sect < .6) boxes.push([sel.s.x - 80, sel.s.y - R * .17, sel.s.x + 70, sel.s.y + 6]);
      const max = !site || sect > .6 ? 0 : R / (narrow ? 420 : 560) + 1, want = [...cities].sort((a, b) => (b === hot) - (a === hot) || (b === sel) - (a === sel) || a.tier - b.tier);
      for (const c of want) {
        const own = c === sel; let ok = c.s && c.s.z > (own ? 0 : .09) && (c.tier <= max || c === hot || own) && !(own && site && sect < .6); if (own && (site ? sect > 1.6 : true)) ok = false;
        const b = c.s && [c.s.x - 8, c.s.y - 13, c.s.x + 16 + c.n.length * 14, c.s.y + 13];
        if (ok && (b[0] < 6 || b[2] > w - 6 || b[1] < 70 || b[3] > h - 6)) ok = false;
        if (ok && c !== hot && boxes.some(o => b[0] < o[2] && b[2] > o[0] && b[1] < o[3] && b[3] > o[1])) ok = false;
        if (ok) boxes.push(b); if (c.show !== ok) { c.show = ok; c.el.classList.toggle('on', ok); if (ok) c.el.style.transform = `translate(${c.s.x}px,${c.s.y}px)`; }
        c.el.classList.toggle('hot', c === hot);
      }
    }
    requestAnimationFrame(tick);
    return { select, cities, setView, flare: v => { flare = still.matches ? 0 : v; }, ripple: () => sel && ripple(sel.v), step: d => { const o = [...cities].sort((a, b) => a.lon - b.lon), i = sel ? o.indexOf(sel) : 0; let j = i; do j = (j + d + o.length) % o.length; while (o[j].tier > 1); select(o[j]); } };
  }
  return { start };
})();
