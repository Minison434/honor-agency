// Сумерки после заката: небо с облаками, город, парк. Всё считается в шейдерах, текстур нет.
import * as THREE from 'three';
import { rng } from './util.js';

export const SUN = new THREE.Vector3(-0.72, -0.06, -0.69).normalize(); // куда ушло солнце
export const skyUniforms = { uTime: { value: 0 }, uSun: { value: SUN }, uRefl: { value: 1 } };

// Общий кусок GLSL: небо нужно и куполу, и отражениям в стекле, и дымке города.
export const SKY_GLSL = /* glsl */`
uniform float uTime; uniform vec3 uSun; uniform float uRefl;
float h21(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
float vnoise(vec2 p){ vec2 i=floor(p), f=fract(p); f=f*f*(3.-2.*f);
  return mix(mix(h21(i),h21(i+vec2(1,0)),f.x), mix(h21(i+vec2(0,1)),h21(i+vec2(1,1)),f.x), f.y); }
float fbm(vec2 p, int oct){ float a=.5, s=0.; for(int i=0;i<6;i++){ if(i>=oct)break; s+=a*vnoise(p); p=p*2.03+vec2(17.3,9.1); a*=.5; } return s; }
float sunSide(vec3 d){ return max(dot(normalize(d.xz+vec2(1e-4)), normalize(uSun.xz)), 0.); }
vec3 skyGrad(vec3 d){
  float h = clamp(d.y, 0., 1.);
  float s = sunSide(d);
  vec3 zen = vec3(0.045,0.085,0.24), mid = vec3(0.17,0.24,0.52), rose = vec3(0.86,0.42,0.50), gold = vec3(1.18,0.6,0.3);
  vec3 c = mix(mid, zen, smoothstep(0.18,0.8,h));
  c = mix(mix(rose*0.55, rose, s), c, smoothstep(0.0,0.34 - 0.14*(1.-s),h));
  c = mix(c, gold, (1.-smoothstep(0.0,0.11,h)) * (0.18+0.82*pow(s,2.5)));
  c += vec3(1.3,0.55,0.2) * pow(s,14.) * (1.-smoothstep(0.,0.16,h)) * 0.35;
  return c;
}
vec3 skyColor(vec3 d, int oct){
  vec3 c = skyGrad(d);
  if (d.y > 0.012) {
    float s = sunSide(d);
    vec2 uv = d.xz/(d.y+0.16)*0.62 + uTime*vec2(0.0035,0.0012);
    float n = fbm(uv*1.15, oct)*0.72 + fbm(uv*3.3+7., oct)*0.28;
    float dens = smoothstep(0.47,0.72,n) * smoothstep(0.012,0.12,d.y) * (1.-smoothstep(0.3,0.62,d.y));
    float low = clamp(1.-d.y*1.9,0.,1.);
    vec3 lit = mix(vec3(0.9,0.5,0.5), vec3(1.1,0.66,0.42), pow(s,1.6));
    vec3 shade = mix(vec3(0.20,0.22,0.40), vec3(0.42,0.30,0.44), low);
    float rim = smoothstep(0.47,0.56,n) * (1.-smoothstep(0.56,0.74,n));
    vec3 cc = mix(shade, lit, clamp(low*0.75 + rim*0.55, 0., 1.));
    c = mix(c, cc, dens*0.9);
  }
  return c;
}
vec3 hazeColor(vec3 viewDir){ vec3 h = skyGrad(normalize(vec3(viewDir.x, 0.06, viewDir.z))); return mix(vec3(dot(h, vec3(.3,.5,.2))), h, 0.75) * 0.5; }
`;

// Дерево в единичном размере: ствол от земли, над ним округлая неровная крона радиусом около 1.
const CROWN_Y = 1.75;
function treeGeometry() {
  const pos = [], nor = [], crown = [], idx = [];
  const S = 3, H = 1.05, R0 = 0.11, R1 = 0.07; // ствол: трёхгранная сужающаяся призма без крышек
  for (let i = 0; i < S; i++) {
    const a = (i / S) * Math.PI * 2, c = Math.cos(a), s = Math.sin(a);
    pos.push(c * R0, 0, s * R0, c * R1, H, s * R1); nor.push(c, 0, s, c, 0, s); crown.push(0, 0);
    const j = ((i + 1) % S) * 2, k = i * 2;
    idx.push(k, k + 1, j, j, k + 1, j + 1);
  }
  const sp = new THREE.SphereGeometry(1, 7, 5), pa = sp.attributes.position, base = pos.length / 3, rr = rng(77), seen = new Map(), d = new THREE.Vector3();
  for (let i = 0; i < pa.count; i++) {
    d.fromBufferAttribute(pa, i);
    const key = d.toArray().map((x) => x.toFixed(3)).join();
    if (!seen.has(key)) seen.set(key, Math.abs(d.y) > 0.99 ? 1 : 0.84 + rr() * 0.3); // общие вершины двигаются вместе: крона без щелей
    const k = seen.get(key), y = d.y * k;
    pos.push(d.x * k, CROWN_Y + (y < 0 ? y * 0.72 : y), d.z * k);                      // низ кроны приплюснут
    d.normalize(); nor.push(d.x, d.y, d.z); crown.push(1);
  }
  for (let i = 0; i < sp.index.count; i++) idx.push(sp.index.getX(i) + base);
  sp.dispose();
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('normal', new THREE.Float32BufferAttribute(nor, 3));
  g.setAttribute('aCrown', new THREE.Float32BufferAttribute(crown, 1));
  g.setIndex(idx);
  return g;
}

export function buildSky() {
  const group = new THREE.Group();
  // купол
  const dome = new THREE.Mesh(
    new THREE.SphereGeometry(6000, 48, 24),
    new THREE.ShaderMaterial({
      side: THREE.BackSide, depthWrite: false, depthTest: false,
      uniforms: { ...skyUniforms, uOct: { value: 5 } },
      vertexShader: `varying vec3 vDir; void main(){ vDir = position; vec4 p = modelViewMatrix*vec4(position,0.); gl_Position = projectionMatrix*vec4(p.xyz,1.); gl_Position.z = gl_Position.w; }`,
      fragmentShader: `${SKY_GLSL} uniform int uOct; varying vec3 vDir;
        void main(){ vec3 d = normalize(vDir); vec3 c = d.y > 0. ? skyColor(d, uOct) : mix(skyGrad(vec3(d.x,0.,d.z)), vec3(0.03,0.04,0.06), smoothstep(0.,-0.25,d.y)); gl_FragColor = vec4(c,1.); }`,
    }),
  );
  dome.renderOrder = -100;
  dome.frustumCulled = false;
  group.add(dome);

  // земля: кварталы, улицы с фонарями, парк у подножия
  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(9000, 9000).rotateX(-Math.PI / 2),
    new THREE.ShaderMaterial({
      uniforms: { ...skyUniforms },
      vertexShader: `varying vec3 vW; void main(){ vec4 w = modelMatrix*vec4(position,1.); vW = w.xyz; gl_Position = projectionMatrix*viewMatrix*w; }`,
      fragmentShader: `${SKY_GLSL} varying vec3 vW;
        void main(){
          vec2 p = vW.xz; float r = length(p);
          vec2 g = abs(fract(p/72.)-.5)*72.;            // расстояние до оси улицы
          float road = 1.-smoothstep(4.5,5.5,min(g.x,g.y));
          float park = 1.-smoothstep(95.,130.,r);
          vec3 c = mix(vec3(0.03,0.036,0.042), vec3(0.018,0.032,0.024), park);
          c = mix(c, vec3(0.05,0.052,0.06), road*(1.-park));
          // фонари вдоль улиц
          vec2 q = p/72.; vec2 along = fract(vec2(p.y,p.x)/24.)-.5;
          float lx = (1.-smoothstep(3.,7.,g.x)) * exp(-along.x*along.x*60.);
          float lz = (1.-smoothstep(3.,7.,g.y)) * exp(-along.y*along.y*60.);
          c += vec3(1.6,0.9,0.42) * (lx+lz) * 0.55 * (1.-park) * (0.6+0.4*h21(floor(q)));
          // дорожки парка
          float path = (1.-smoothstep(1.2,2.0,abs(abs(p.x)-abs(p.y))*0.7)) * park * smoothstep(16.,26.,r);
          c = mix(c, vec3(0.10,0.09,0.085), path*0.6);
          float ring = 1.-smoothstep(3.2,4.2,abs(r-58.));                    // улица вокруг парка у башни
          c = mix(c, vec3(0.06,0.06,0.068), ring);
          float ang = atan(p.y,p.x), la = fract(ang*26./6.2832)-.5;
          float lamp = exp(-la*la*90.) * exp(-pow((r-62.5)*0.28,2.));
          c += vec3(1.5,0.82,0.36) * lamp * 0.9;
          float walk = (1.-smoothstep(2.6,3.4,abs(p.x-1.))) * step(4.,p.y) * (1.-smoothstep(54.,58.,p.y)); // дорожка ко входу
          c = mix(c, vec3(0.13,0.115,0.10), walk);
          c += vec3(1.5,0.8,0.36) * exp(-pow(abs(abs(p.x-1.)-3.6)*0.9,2.)) * exp(-pow((fract(p.y/9.)-.5)*5.,2.)) * step(8.,p.y) * step(p.y,56.) * 0.5;
          c += vec3(1.4,0.8,0.42) * exp(-max(r-9.,0.)*0.11) * 0.22;        // свет вестибюля на площади
          vec3 vd = normalize(vW-cameraPosition); float dist = length(vW-cameraPosition);
          float f = 1.-exp(-pow(dist*0.0011,1.5));
          gl_FragColor = vec4(mix(c, hazeColor(vd), f),1.);
        }`,
    }),
  );
  ground.position.y = -0.02;
  group.add(ground);

  // здания города одним вызовом
  const r = rng(404);
  const items = [];
  for (let gx = -22; gx <= 22; gx++) for (let gz = -30; gz <= 10; gz++) {
    const cx = gx * 72 + 36, cz = gz * 72 + 36, d = Math.hypot(cx, cz);
    if (d < 150 || d > 2100) continue;
    const n = 1 + Math.floor(r() * 3);
    for (let k = 0; k < n; k++) {
      if (r() < 0.2) continue;
      const w = 14 + r() * 26, dp = 14 + r() * 26;
      const far = Math.min(1, d / 900);
      let h = 9 + r() * r() * (28 + far * 60);
      if (r() < 0.05 + far * 0.06) h += 40 + r() * 70;
      items.push([cx + (r() - 0.5) * (56 - w), h / 2, cz + (r() - 0.5) * (56 - dp), w, h, dp, r()]);
    }
  }
  const bGeo = new THREE.BoxGeometry(1, 1, 1);
  bGeo.setAttribute('aSeed', new THREE.InstancedBufferAttribute(new Float32Array(items.map((i) => i[6])), 1));
  const cityMat = new THREE.ShaderMaterial({
    uniforms: { ...skyUniforms },
    vertexShader: `attribute float aSeed; varying vec3 vW; varying vec3 vN; varying float vSeed;
      void main(){ vec4 w = modelMatrix*instanceMatrix*vec4(position,1.); vW = w.xyz; vN = normal; vSeed = aSeed; gl_Position = projectionMatrix*viewMatrix*w; }`,
    fragmentShader: `${SKY_GLSL} varying vec3 vW; varying vec3 vN; varying float vSeed;
      void main(){
        vec3 n = normalize(vN);
        vec3 alb = mix(vec3(0.20,0.21,0.25), vec3(0.27,0.24,0.24), vSeed);
        float amb = 0.14 + 0.16*max(n.y,0.);
        float rim = max(dot(n, normalize(vec3(uSun.x,0.,uSun.z))), 0.);
        vec3 c = alb * (vec3(0.30,0.36,0.62)*amb*1.5 + vec3(1.2,0.6,0.42)*rim*0.3);
        float dist = length(vW-cameraPosition);
        if (abs(n.y) < 0.5) {
          float u = abs(n.x) > 0.5 ? vW.z : vW.x;
          vec2 uv = vec2(u/3.4, vW.y/3.3); vec2 cell = floor(uv); vec2 fr = fract(uv);
          vec2 e = min(fr, 1.-fr);
          // край окна шириной в один пиксель экрана на любом расстоянии: вблизи резко, вдали без ряби
          vec2 fw = max(fwidth(uv), vec2(1e-4));
          float sharp = smoothstep(0.12-fw.x*.5, 0.12+fw.x*.5, e.x)*smoothstep(0.16-fw.y*.5, 0.16+fw.y*.5, e.y);
          float flat_ = smoothstep(0.3, 0.8, max(fw.x, fw.y));               // окно мельче пикселя: средний тон вместо мерцания
          float win = mix(sharp, 0.517, flat_);
          float k = h21(cell + floor(vSeed*4096.+.5)/4096.*91.7);
          vec3 lit = mix(vec3(1.0,0.62,0.30), vec3(0.9,0.74,0.52), h21(cell*1.7+3.));
          vec3 pane = vec3(0.03,0.04,0.07) + skyGrad(vec3(-n.x,0.3,-n.z))*0.16;
          c = mix(c, pane, win*0.8);
          float on = mix(step(0.8, k) * (0.35+0.5*h21(cell+7.)), 0.12, flat_);
          c += lit * on * win * mix(1., 0.45, clamp(dist/1200., 0., 1.));
        }
        vec3 vd = normalize(vW-cameraPosition);
        float f = 1.-exp(-pow(dist*0.0011,1.5));
        f = max(f, 0.35*(1.-smoothstep(0., 60., vW.y))*smoothstep(150., 500., dist)); // дымка лежит у земли
        gl_FragColor = vec4(mix(c, hazeColor(vd), f),1.);
      }`,
  });
  const city = new THREE.InstancedMesh(bGeo, cityMat, items.length);
  const m = new THREE.Matrix4();
  items.forEach((it, i) => { m.makeScale(it[3], it[4], it[5]).setPosition(it[0], it[1], it[2]); city.setMatrixAt(i, m); });
  city.frustumCulled = false;
  group.add(city);

  // деревья парка и бульваров: ствол и округлая крона одной геометрией, все деревья одним вызовом
  const trees = [];
  for (let i = 0; i < 1300; i++) {
    const a = r() * Math.PI * 2, d = 20 + Math.pow(r(), 0.7) * 135;
    const x = Math.cos(a) * d, z = Math.sin(a) * d;
    if (Math.abs(x) < 17 && Math.abs(z) < 15) continue;
    if (Math.abs(Math.abs(x) - Math.abs(z)) * 0.7 < 2.4 && d > 16) continue;
    if (Math.abs(d - 60) < 6.5) continue;
    if (Math.abs(x - 1) < 5.5 && z > 0 && z < 58) continue;
    trees.push([x, z, 1.5 + r() * 1.9, r(), r()]);
  }
  const tGeo = treeGeometry();
  tGeo.setAttribute('aSeed', new THREE.InstancedBufferAttribute(new Float32Array(trees.map((t) => t[3])), 1));
  const treeMat = new THREE.ShaderMaterial({
    uniforms: { ...skyUniforms },
    vertexShader: `attribute float aSeed; attribute float aCrown; varying vec3 vW; varying vec3 vN; varying float vSeed; varying float vCrown; varying float vUp;
      void main(){ vec4 w = modelMatrix*instanceMatrix*vec4(position,1.); vW = w.xyz; vN = normalize(mat3(instanceMatrix)*normal); vSeed = aSeed; vCrown = aCrown; vUp = position.y - ${CROWN_Y.toFixed(2)}; gl_Position = projectionMatrix*viewMatrix*w; }`,
    fragmentShader: `${SKY_GLSL} varying vec3 vW; varying vec3 vN; varying float vSeed; varying float vCrown; varying float vUp;
      void main(){ vec3 n = normalize(vN);
        vec3 leaf = mix(vec3(0.075,0.155,0.085), vec3(0.14,0.17,0.07), vSeed);
        vec3 alb = mix(vec3(0.07,0.055,0.045), leaf, step(0.5, vCrown));
        float rim = max(dot(n, normalize(vec3(uSun.x,0.35,uSun.z))), 0.);
        float top = smoothstep(-0.7, 0.9, vUp);                              // верх кроны светлее низа: кроны читаются по отдельности
        vec3 c = alb*(vec3(0.34,0.42,0.7)*(0.22+0.6*max(n.y,0.)) + vec3(1.35,0.62,0.4)*rim*0.42);
        c *= mix(1., 0.5+0.75*top, step(0.5, vCrown));
        vec3 vd = normalize(vW-cameraPosition); float f = 1.-exp(-pow(length(vW-cameraPosition)*0.0011,1.5));
        gl_FragColor = vec4(mix(c, hazeColor(vd), f),1.); }`,
  });
  const tm = new THREE.InstancedMesh(tGeo, treeMat, trees.length);
  const q = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0), sc = new THREE.Vector3(), ps = new THREE.Vector3();
  trees.forEach((t, i) => {
    const s = t[2];
    m.compose(ps.set(t[0], 0, t[1]), q.setFromAxisAngle(up, t[4] * Math.PI * 2), sc.set(s * (0.85 + t[3] * 0.3), s * (0.9 + t[4] * 0.4), s * (1.15 - t[3] * 0.3)));
    tm.setMatrixAt(i, m);
  });
  tm.frustumCulled = false;
  group.add(tm);

  return { group, dome, city, ground, trees: tm };
}
