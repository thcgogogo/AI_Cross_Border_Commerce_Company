// ===========================================================================
// sky.js — the moving picture of the landing page: the edge of the Earth at night, city lights,
// and one straight line that touches it at sunrise (a tangent, the name of the product).
//
// One small program for the graphics card (WebGL), nothing loaded from anywhere. The still picture
// in style.css (.lp-hero::before) lies under it and stays where this cannot run: no WebGL, an
// error, or a computer so slow that the picture would cost it its breath. With "reduce motion" on,
// one picture is drawn and nothing moves.
// ===========================================================================
const LOOK = `
precision highp float; uniform vec2 R; uniform float T; uniform vec2 P;
float h(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float n(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(h(i),h(i+vec2(1,0)),f.x),mix(h(i+vec2(0,1)),h(i+vec2(1,1)),f.x),f.y);}
float land(vec2 p){float a=.5,s=0.;for(int i=0;i<5;i++){s+=a*n(p);p=p*2.03+17.;a*=.5;}return s;}
void main(){
  vec2 p=gl_FragCoord.xy; float w=R.x/R.y, u=R.y; vec2 q=p/u; bool phone=w<.8;
  // where the line touches the curve
  float rad=phone?1.2:1.75; vec2 dir=normalize(vec2(phone?-.34:-.33,1.)); vec2 side=vec2(dir.y,-dir.x);
  vec2 touch=vec2(w*(phone?.76:.80),phone?.345:.63)+(P-.5)*.012, c=touch-dir*rad, v=q-c;
  float d=length(v)-rad, off=acos(clamp(dot(v/length(v),dir),-1.,1.))*rad, sun=exp(-off*2.6), wide=exp(-off*1.05);
  vec3 col=vec3(.012,.018,.036);
  if(d>0.){                                     // the sky: stars and air
    vec2 g=floor(p/(u/700.)); col+=step(.9985,h(g))*.5*h(g+3.)*(1.-wide*.8);
    col+=vec3(.16,.36,.95)*exp(-d*7.)*wide*.62+vec3(.32,.60,1.)*exp(-d*22.)*wide*.85;
    col+=vec3(.80,.92,1.)*exp(-d*95.)*(sun*1.1+.10)+vec3(1.,.72,.50)*exp(-d*260.)*sun*1.1;
  }else{                                        // the ground: land and cities, turning slowly
    vec2 s=vec2(asin(clamp(dot(v,side)/rad,-1.,1.))*3.2+T*.004,sqrt(max(0.,-d))*1.7);
    float l=smoothstep(.47,.56,land(s*2.6+3.));
    float city=(pow(n(s*46.),9.)*2.2+pow(n(s*130.),14.)*3.4)*l*smoothstep(.35,.62,land(s*7.+9.));
    col=vec3(.010,.017,.036)+l*vec3(.012,.020,.036)+vec3(1.,.80,.56)*city*(1.08+.12*sin(T*2.+s.x*300.))*(1.-exp(d*8.));
    col+=vec3(.10,.26,.72)*exp(d*16.)*wide*.8+vec3(.55,.76,1.)*exp(d*70.)*sun*.9;
  }
  vec2 e=q-touch; float along=abs(dot(e,side)), across=abs(dot(e,dir)), r=length(e);
  col+=vec3(.78,.90,1.)*exp(-across*u/1.15)*exp(-along*(phone?1.6:.85))*.95+vec3(.5,.72,1.)*exp(-across*70.)*exp(-along*3.2)*.42;
  col+=vec3(1.,.95,.88)*exp(-r*85.)*1.8+vec3(.62,.80,1.)*exp(-r*11.)*.55;
  col*=smoothstep(0.,.16,q.y); col=col/(1.+col*.22)+(h(p+fract(T))-.5)/200.;
  gl_FragColor=vec4(col,1.);
}`;
const START = 8;            // seconds: the first picture, and the only one with "reduce motion"
const PIXELS = 2_600_000;   // no more than this are painted, on any screen
const SLOW_MS = 45;         // a picture that takes longer than this is not worth moving

function program(gl) {
  const made = gl.createProgram();
  for (const [kind, text] of [[gl.VERTEX_SHADER, "attribute vec2 a;void main(){gl_Position=vec4(a,0,1);}"], [gl.FRAGMENT_SHADER, LOOK]]) {
    const shader = gl.createShader(kind);
    gl.shaderSource(shader, text);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) return null;
    gl.attachShader(made, shader);
  }
  gl.linkProgram(made);
  return gl.getProgramParameter(made, gl.LINK_STATUS) ? made : null;
}

// Paints on `canvas` until the function it returns is called.
export function paintSky(canvas) {
  const gl = canvas.getContext("webgl", { antialias: false, alpha: false, powerPreference: "low-power" });
  const made = gl && program(gl);
  if (!made) { canvas.remove(); return () => {}; }
  gl.useProgram(made);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.bindAttribLocation(made, 0, "a");
  gl.vertexAttribPointer(gl.getAttribLocation(made, "a"), 2, gl.FLOAT, false, 0, 0);
  const at = Object.fromEntries(["R", "T", "P"].map((name) => [name, gl.getUniformLocation(made, name)]));

  const still = window.matchMedia("(prefers-reduced-motion: reduce)");
  let frame = 0, last = 0, seen = true, slow = 0, tired = false, from = null;
  let [x, y, toX, toY] = [0.5, 0.5, 0.5, 0.5];

  function draw(seconds) {
    const wide = canvas.clientWidth, high = canvas.clientHeight;
    const scale = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(PIXELS / Math.max(1, wide * high)));
    const [w, h] = [Math.round(wide * scale), Math.round(high * scale)];
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    gl.viewport(0, 0, w, h);
    gl.uniform2f(at.R, w, h);
    gl.uniform1f(at.T, seconds);
    gl.uniform2f(at.P, x, y);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function loop(now) {
    frame = requestAnimationFrame(loop);
    if (now - last < 30) return;                      // 30 pictures a second are plenty
    // Pictures that keep coming late: this computer has better things to do.
    if (last && now - last > SLOW_MS && now - last < 1000) slow += 1; else slow = Math.max(0, slow - 1);
    last = now;
    if (slow > 20) { tired = true; go(); return; }
    from ??= now;
    x += (toX - x) * 0.06;
    y += (toY - y) * 0.06;
    draw(START + (now - from) / 1000);
  }

  // Moves only while it can be seen and nobody asked for calm.
  function go() {
    cancelAnimationFrame(frame);
    last = 0;
    if (seen && !tired && !still.matches && !document.hidden) frame = requestAnimationFrame(loop);
    else if (still.matches) draw(START);
  }

  const point = (e) => { toX = e.clientX / window.innerWidth; toY = 1 - e.clientY / window.innerHeight; };
  const size = () => { if (!gl.isContextLost()) draw(START + (from === null ? 0 : (performance.now() - from) / 1000)); };
  const eye = new IntersectionObserver(([entry]) => { seen = entry.isIntersecting; go(); });
  canvas.addEventListener("webglcontextlost", () => { cancelAnimationFrame(frame); canvas.remove(); });
  window.addEventListener("pointermove", point, { passive: true });
  window.addEventListener("resize", size);
  document.addEventListener("visibilitychange", go);
  still.addEventListener("change", go);
  draw(START);
  eye.observe(canvas);

  return () => {
    cancelAnimationFrame(frame);
    eye.disconnect();
    window.removeEventListener("pointermove", point);
    window.removeEventListener("resize", size);
    document.removeEventListener("visibilitychange", go);
    still.removeEventListener("change", go);
  };
}
