// Башня: бетонные плиты, жилые этажи с ложной глубиной комнат, блоки отделов со стеклом.
import * as THREE from 'three';
import { Geo, concreteTex, oakTex, glowTex, canvasTex } from './util.js';
import { SKY_GLSL, skyUniforms } from './sky.js';
import { T, CORE } from './plan.js';

export const PULL = 3.2; // на сколько метров блок выезжает из башни

const GLASS_COMMON = /* glsl */`
varying vec3 vW; varying vec3 vN; varying vec2 vUv;
vec3 reflSky(vec3 V, vec3 N){
  vec3 R = reflect(-V, N);
  vec3 c = R.y > 0. ? (uRefl > .5 ? skyColor(R, 3) : skyGrad(R)) : mix(hazeColor(R), vec3(0.04,0.05,0.07), smoothstep(0.,-0.35,R.y));
  return c;
}
float fres(vec3 V, vec3 N){ return 0.04 + 0.96*pow(1.-clamp(dot(N,V),0.,1.), 5.); }
`;
const VERT = /* glsl */`
attribute vec4 aux; varying vec3 vW; varying vec3 vN; varying vec2 vUv; varying vec4 vAux;
void main(){ vec4 w = modelMatrix*vec4(position,1.); vW = w.xyz; vN = normalize(mat3(modelMatrix)*normal); vUv = uv; vAux = aux; gl_Position = projectionMatrix*viewMatrix*w; }`;

// Жилые этажи: за стеклом ложная комната (interior mapping), кое-где свет, шторы, отражение неба.
export function windowMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { ...skyUniforms },
    vertexShader: VERT,
    fragmentShader: `${SKY_GLSL} ${GLASS_COMMON} varying vec4 vAux;
      void main(){
        vec3 V = normalize(cameraPosition - vW), N = normalize(vN);
        vec3 Tn = normalize(cross(vec3(0.,1.,0.), N));
        float roomW = 4.4, H = 2.75, D = 5.2;
        float nRooms = max(1., floor(vAux.z/roomW + 0.5)); roomW = vAux.z/nRooms;
        vec2 g = vec2(vUv.x/roomW, vUv.y); vec2 cell = floor(g); vec2 fr = fract(g);
        vec3 d = vec3(dot(-V,Tn), -V.y, dot(V,N));          // z > 0 вглубь комнаты
        vec3 p0 = vec3(fr.x*roomW, fr.y*H, 0.);
        float tx = d.x > 0. ? (roomW-p0.x)/d.x : -p0.x/min(d.x,-1e-4);
        float ty = d.y > 0. ? (H-p0.y)/d.y : -p0.y/min(d.y,-1e-4);
        float tz = D/max(d.z,1e-4);
        float t = min(tx, min(ty, tz));
        vec3 hit = p0 + d*t;
        vec2 sd = floor(vAux.xy*64.+.5)/64.;   // зерно панели: округляем, иначе хеш шумит по пикселям
        float k = h21(cell + sd*37.);
        float lobby = step(0.5, vAux.w);
        float phase = floor(uTime*0.012 + k*9.);
        float lit = max(step(0.42, h21(cell*1.31 + sd*11. + phase*0.37)), lobby);
        vec3 warm = mix(vec3(1.0,0.62,0.30), vec3(1.0,0.80,0.58), h21(cell+3.3));
        warm = mix(warm, vec3(0.95,0.9,0.82), step(0.9, h21(cell+9.1)));
        warm *= 0.55 + 0.75*h21(cell*1.9+4.);
        vec3 wall = mix(vec3(0.62,0.58,0.52), vec3(0.50,0.52,0.56), h21(cell*2.+1.));
        vec3 surf = wall;
        if (t == ty) surf = d.y > 0. ? vec3(0.78) : vec3(0.36,0.27,0.19);
        else if (t == tz) { surf = wall*0.62;                 // на дальней стене дверь и полка
          float door = step(0.62,hit.x/roomW)*step(hit.x/roomW,0.86)*step(hit.y,2.1);
          surf = mix(surf, wall*0.55, door);
          surf = mix(surf, wall*0.6, step(0.12,hit.x/roomW)*step(hit.x/roomW,0.5)*step(1.2,hit.y)*step(hit.y,1.32)); }
        float fall = exp(-t*0.36);
        float lampGlow = exp(-length(vec2(hit.x-roomW*0.5, hit.z-D*0.45))*0.5) * smoothstep(0.,H,hit.y);
        vec3 inside = surf * mix(vec3(0.010,0.014,0.022), warm*(0.8+2.0*lampGlow)*(1.+lobby), lit) * (0.35+0.65*fall);
        // шторы у части окон
        float curt = step(0.86, h21(cell*0.77+5.)) * (1.-lobby) * (1.-lit);
        float cw = 0.25 + 0.3*h21(cell+8.);
        inside = mix(inside, mix(vec3(0.03,0.034,0.042), warm*0.42, lit)*(0.85+0.15*smoothstep(0.,cw,fr.x)), curt*0.8*(1.-smoothstep(cw-0.02,cw,fr.x)));
        float F = fres(V, N);
        vec3 col = mix(inside*vec3(0.86,0.93,0.96), reflSky(V,N)*0.9, clamp(F*1.3 + mix(0.34, 0.12, lit), 0., 1.));
        // переплёт и перекрытие
        float fx = min(fr.x, 1.-fr.x)*roomW, fy = min(fr.y, 1.-fr.y);
        float frame = max(1.-smoothstep(0.03,0.07,fx), 1.-smoothstep(0.02,0.035,fy));
        col = mix(col, vec3(0.022,0.026,0.032), frame);
        col *= mix(0.35 + 0.65*smoothstep(1.0,0.72,vUv.y), 1., lit*0.75);        // тень под плитой сверху
        gl_FragColor = vec4(col, 1.);
      }`,
  });
}

// Стекло отдела и ограждений: отражение по Френелю, почти прозрачное в лоб.
export function glassMaterial(tint = 1) {
  return new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, side: THREE.DoubleSide,
    uniforms: { ...skyUniforms, uAlpha: { value: 1 }, uTint: { value: tint } },
    vertexShader: `varying vec3 vW; varying vec3 vN; varying vec2 vUv;
      void main(){ vec4 w = modelMatrix*vec4(position,1.); vW = w.xyz; vN = normalize(mat3(modelMatrix)*normal); vUv = uv; gl_Position = projectionMatrix*viewMatrix*w; }`,
    fragmentShader: `${SKY_GLSL} ${GLASS_COMMON} uniform float uAlpha; uniform float uTint;
      void main(){
        vec3 V = normalize(cameraPosition - vW), N = normalize(vN);
        float inside = step(dot(N,V), 0.); N = mix(N, -N, inside);
        float F = fres(V, N);
        vec3 refl = reflSky(V, N) * mix(1., 0.25, inside);
        float a = clamp(F*1.15 + 0.055*uTint, 0., 1.);
        gl_FragColor = vec4(refl + vec3(0.02,0.035,0.04)*uTint, a*uAlpha);
      }`,
  });
}

// Материал комнаты. У каждой записи мебели свой вид материала (aMat, см. K в props.js): древесный рисунок
// получает только дерево, у металла, ткани и листьев своя шероховатость. Стены, пол и крашеное остаются чистыми:
// прежнее зерно по всем поверхностям давало полосы на людях и рябь на стенах.
function patchRoom(mat, uni) {
  mat.onBeforeCompile = (s) => {
    Object.assign(s.uniforms, uni);
    s.vertexShader = s.vertexShader
      .replace('#include <common>', '#include <common>\n#ifdef USE_INSTANCING\nattribute vec3 aGlow; attribute float aMat;\n#endif\nvarying vec3 vGlow; varying vec3 vRoomP; varying float vMat;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvec4 rp = vec4(transformed, 1.);\n#ifdef USE_INSTANCING\nvGlow = aGlow; vMat = aMat; rp = instanceMatrix*rp;\n#else\nvGlow = vec3(1.); vMat = -1.;\n#endif\nvRoomP = (modelMatrix*rp).xyz;');
    s.fragmentShader = s.fragmentShader
      .replace('#include <common>', `#include <common>
        uniform float uGlow; uniform float uWhite; varying vec3 vGlow; varying vec3 vRoomP; varying float vMat;
        float rh(vec3 p){ p = fract(p*vec3(.1031,.1030,.0973)); p += dot(p, p.yxz+33.33); return fract((p.x+p.y)*p.z); }
        float rn(vec3 p){ vec3 i = floor(p), f = fract(p); f = f*f*(3.-2.*f);
          return mix(mix(mix(rh(i), rh(i+vec3(1,0,0)), f.x), mix(rh(i+vec3(0,1,0)), rh(i+vec3(1,1,0)), f.x), f.y),
                     mix(mix(rh(i+vec3(0,0,1)), rh(i+vec3(1,0,1)), f.x), mix(rh(i+vec3(0,1,1)), rh(i+vec3(1,1,1)), f.x), f.y), f.z); }
        #define RK(a) (step(a-.5, vMat)*(1.-step(a+.5, vMat)))`)
      .replace('#include <map_fragment>', `#include <map_fragment>
        float grain = RK(1.)*((rn(vRoomP*vec3(9., 9., 90.)) - .5)*.16 + (rn(vRoomP*vec3(40., 40., 400.)) - .5)*.07);
        grain *= 1. - smoothstep(.5, 1.5, fwidth(vRoomP.z)*400.)*.6; // мелкая волна тоньше пикселя гасится: без ряби
        diffuseColor.rgb *= 1. + grain*(1.-uWhite)*(1.-clamp(uGlow, 0., 1.));
        diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.90,0.895,0.88), uWhite);`)
      .replace('#include <roughnessmap_fragment>', `#include <roughnessmap_fragment>
        roughnessFactor = mix(roughnessFactor, .5, RK(1.)); roughnessFactor = mix(roughnessFactor, .97, RK(2.)); roughnessFactor = mix(roughnessFactor, .38, RK(3.));
        roughnessFactor = mix(roughnessFactor, .25, RK(4.)); roughnessFactor = mix(roughnessFactor, .55, RK(5.));`)
      .replace('#include <metalnessmap_fragment>', '#include <metalnessmap_fragment>\nmetalnessFactor = mix(metalnessFactor, .5, RK(3.));')
      .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\ntotalEmissiveRadiance = totalEmissiveRadiance*uGlow*(1.-uWhite) + diffuseColor.rgb*vGlow*uGlow;');
  };
  mat.customProgramCacheKey = () => 'room4';
  return mat;
}

export function buildTower(plan, floors) {
  const byId = Object.fromEntries(floors.map((f) => [f.id, f]));
  const concrete = new THREE.MeshStandardMaterial({ map: concreteTex(), color: 0xd9d5cd, roughness: 0.93, metalness: 0 });
  const metal = new THREE.MeshStandardMaterial({ color: 0x24262b, roughness: 0.42, metalness: 0.85 });
  const winMat = windowMaterial();
  const railGlass = glassMaterial(1.6);
  const oak = oakTex(), glow = glowTex();

  const stat = new THREE.Group(); // всё, что не выезжает
  const gc = new Geo(), gw = new Geo(), gr = new Geo(), gm = new Geo();
  const rail = (geoGlass, geoMetal, b, y) => {
    const X0 = b.x0 - b.bl, X1 = b.x1 + b.br, Z1 = b.z1 + b.bf, Z0 = b.z0 - b.bb, top = y + 1.06;
    const h = 0.03;
    if (b.bf > 0.55) {
      geoGlass.quad([X0, y, Z1 - 0.04], [X1, y, Z1 - 0.04], [X1, top, Z1 - 0.04], [X0, top, Z1 - 0.04], [0, 0, 1]);
      geoMetal.box(X0, X1, top, top + h * 1.4, Z1 - 0.07, Z1 - 0.01);
    }
    if (b.br > 0.55) {
      geoGlass.quad([X1 - 0.04, y, Z1], [X1 - 0.04, y, Z0], [X1 - 0.04, top, Z0], [X1 - 0.04, top, Z1], [1, 0, 0]);
      geoMetal.box(X1 - 0.07, X1 - 0.01, top, top + h * 1.4, Z0, Z1);
    }
    if (b.bl > 0.55) {
      geoGlass.quad([X0 + 0.04, y, Z0], [X0 + 0.04, y, Z1], [X0 + 0.04, top, Z1], [X0 + 0.04, top, Z0], [-1, 0, 0]);
      geoMetal.box(X0 + 0.01, X0 + 0.07, top, top + h * 1.4, Z0, Z1);
    }
  };
  const facade = (geo, b, y0, y1, seed, kind = 0, noFront = false) => {
    const w = b.x1 - b.x0, d = b.z1 - b.z0;
    if (!noFront) geo.quad([b.x0, y0, b.z1], [b.x1, y0, b.z1], [b.x1, y1, b.z1], [b.x0, y1, b.z1], [0, 0, 1], [0, 0, w, 0, w, 1, 0, 1], [seed, 1, w, kind]);
    geo.quad([b.x1, y0, b.z1], [b.x1, y0, b.z0], [b.x1, y1, b.z0], [b.x1, y1, b.z1], [1, 0, 0], [0, 0, d, 0, d, 1, 0, 1], [seed, 2, d, kind]);
    geo.quad([b.x0, y0, b.z0], [b.x0, y0, b.z1], [b.x0, y1, b.z1], [b.x0, y1, b.z0], [-1, 0, 0], [0, 0, d, 0, d, 1, 0, 1], [seed, 3, d, kind]);
    geo.quad([b.x1, y0, b.z0], [b.x0, y0, b.z0], [b.x0, y1, b.z0], [b.x1, y1, b.z0], [0, 0, -1], [0, 0, w, 0, w, 1, 0, 1], [seed, 4, w, kind]);
  };

  const blocks = new Map();
  let seed = 1;
  for (const lvl of plan.levels) {
    if (lvl.kind === 'dept') continue;
    for (const b of lvl.boxes) {
      gc.box(b.x0 - b.bl, b.x1 + b.br, lvl.y, lvl.y + T, b.z0 - b.bb, b.z1 + b.bf);
      gc.box(b.x0 - 0.12, b.x1 + 0.12, lvl.y + lvl.h - 0.16, lvl.y + lvl.h, b.z0 - 0.12, b.z1 + 0.12);
      if (lvl.kind === 'lobby') {
        // вестибюль в два света: нижний ярус тёплый
        facade(gw, b, lvl.y + T, lvl.y + lvl.h - 0.16, seed++, 1);
        gc.box(-4.5, 4.5, lvl.y + 3.2, lvl.y + 3.4, b.z1, b.z1 + 3.2);
      } else facade(gw, b, lvl.y + T, lvl.y + lvl.h - 0.16, seed++ * 0.731, 0);
      rail(gr, gm, b, lvl.y + T);
    }
  }
  // ядро здания (видно, когда блок выехал) и площадь у входа
  gc.box(CORE.x0, CORE.x1, 0, plan.height - 3, CORE.z0, CORE.z1);
  gc.box(-21, 21, 0, 0.18, -15, 17);
  gc.box(-16, 16, 0.18, 0.36, -11, 12);
  gm.box(plan.mast[0] - 0.07, plan.mast[0] + 0.07, plan.height, plan.height + 9, plan.mast[1] - 0.07, plan.mast[1] + 0.07);

  const mConcrete = new THREE.Mesh(gc.build(), concrete);
  const mWin = new THREE.Mesh(gw.build(), winMat);
  const mRail = new THREE.Mesh(gr.build(), railGlass);
  const mMetal = new THREE.Mesh(gm.build(), metal);
  mRail.renderOrder = 5;
  stat.add(mConcrete, mWin, mMetal, mRail);
  const beacon = new THREE.Mesh(new THREE.SphereGeometry(0.22, 12, 8), new THREE.MeshBasicMaterial({ color: new THREE.Color(6, 0.5, 0.3) }));
  beacon.position.set(plan.mast[0], plan.height + 9.1, plan.mast[1]);
  stat.add(beacon);

  // ---- блоки отделов
  for (const lvl of plan.levels) {
    if (lvl.kind !== 'dept') continue;
    const fl = byId[lvl.id], b = lvl.box;
    const g = new THREE.Group();
    g.name = lvl.id;
    const fy = lvl.y + T, cy = lvl.y + lvl.h - 0.16; // пол и низ потолка
    const D = Math.min(6.4, b.z1 - b.z0 - 2.6), W = b.x1 - b.x0, H = cy - fy;
    const uni = { uGlow: { value: 1 }, uWhite: { value: 0 } };
    const shellUni = { uGlow: uni.uGlow, uWhite: uni.uWhite };

    const sg = new Geo().box(b.x0 - b.bl, b.x1 + b.br, lvl.y, fy, b.z0 - b.bb, b.z1 + b.bf);
    const slab = new THREE.Mesh(sg.build(), concrete);
    slab.receiveShadow = true;
    // пол с пятнами света от рабочих мест (вторая развёртка под карту света)
    const fg = new Geo().quad([b.x0, fy + 0.004, b.z1], [b.x1, fy + 0.004, b.z1], [b.x1, fy + 0.004, b.z1 - D], [b.x0, fy + 0.004, b.z1 - D], [0, 1, 0], [0, 0, W / 2.6, 0, W / 2.6, D / 2.6, 0, D / 2.6]).build();
    fg.setAttribute('uv1', new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2));
    const pools = document.createElement('canvas');
    pools.width = 256; pools.height = 96;
    const poolTex = new THREE.CanvasTexture(pools);
    poolTex.colorSpace = THREE.SRGBColorSpace; poolTex.channel = 1;
    const floorMat = patchRoom(new THREE.MeshStandardMaterial({ map: oak, roughness: 0.62, emissive: 0xffffff, emissiveMap: poolTex, emissiveIntensity: 1.6 }), { uGlow: uni.uGlow, uWhite: uni.uWhite });
    const floor = new THREE.Mesh(fg, floorMat);
    floor.receiveShadow = true;

    // потолок со световыми линиями: уходит, когда этаж раскрывается в макет
    const lidMat = new THREE.MeshStandardMaterial({ color: 0xf1efea, roughness: 0.95, transparent: true });
    const lid = new THREE.Mesh(new Geo().box(b.x0 - 0.1, b.x1 + 0.1, cy, lvl.y + lvl.h, b.z0 - 0.1, b.z1 + 0.1).build(), lidMat);
    const lg = new Geo();
    const rows = 3;
    for (let i = 0; i < rows; i++) { const z = b.z1 - 1.1 - i * ((D - 1.6) / (rows - 1)); lg.box(b.x0 + 0.9, b.x1 - 0.9, cy - 0.012, cy + 0.01, z - 0.05, z + 0.05); }
    const lineMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(2.6, 2.1, 1.5), transparent: true });
    const lines = new THREE.Mesh(lg.build(), lineMat);

    // стекло: фасад и торцы
    const gg = new Geo();
    gg.quad([b.x0, fy, b.z1], [b.x1, fy, b.z1], [b.x1, cy, b.z1], [b.x0, cy, b.z1], [0, 0, 1]);
    gg.quad([b.x1, fy, b.z1], [b.x1, fy, b.z1 - D], [b.x1, cy, b.z1 - D], [b.x1, cy, b.z1], [1, 0, 0]);
    gg.quad([b.x0, fy, b.z1 - D], [b.x0, fy, b.z1], [b.x0, cy, b.z1], [b.x0, cy, b.z1 - D], [-1, 0, 0]);
    const glassMat = glassMaterial(1);
    const glass = new THREE.Mesh(gg.build(), glassMat);
    glass.renderOrder = 20;
    // тыльная часть блока: глухие панели и жилые окна
    const bw = new Geo();
    facade(bw, { x0: b.x0, x1: b.x1, z0: b.z0, z1: b.z1 - D - 0.12 }, fy, cy, seed++ * 0.613, 0, true);
    const back = new THREE.Mesh(bw.build(), winMat);
    // ограждение балкона
    const rg = new Geo(), rm = new Geo();
    rail(rg, rm, b, fy);
    const railM = new THREE.Mesh(rg.build(), railGlass);
    railM.renderOrder = 21;
    const railMat = metal.clone();
    const railMetal = new THREE.Mesh(rm.build(), railMat);

    // сигнал этажа: световая линия в торце плиты и отсвет на балконе
    const ledMat = new THREE.MeshBasicMaterial({ color: 0x000000 });
    const led = new THREE.Mesh(new Geo()
      .box(b.x0 - b.bl, b.x1 + b.br, lvl.y + 0.1, lvl.y + 0.2, b.z1 + b.bf, b.z1 + b.bf + 0.035)
      .box(b.x1 + b.br, b.x1 + b.br + 0.035, lvl.y + 0.1, lvl.y + 0.2, b.z0 - b.bb, b.z1 + b.bf)
      .box(b.x0 - b.bl - 0.035, b.x0 - b.bl, lvl.y + 0.1, lvl.y + 0.2, b.z0 - b.bb, b.z1 + b.bf).build(), ledMat);
    const washMat = new THREE.MeshBasicMaterial({ map: glow, color: 0x000000, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false });
    const wg = new Geo();
    wg.quad([b.x0 - b.bl, fy + 0.012, b.z1 + b.bf], [b.x1 + b.br, fy + 0.012, b.z1 + b.bf], [b.x1 + b.br, fy + 0.012, b.z1 - 0.2], [b.x0 - b.bl, fy + 0.012, b.z1 - 0.2], [0, 1, 0], [0.1, 0.5, 0.9, 0.5, 0.9, 0.02, 0.1, 0.02]);
    wg.quad([b.x0 - b.bl, lvl.y - 0.012, b.z1 - 0.5], [b.x1 + b.br, lvl.y - 0.012, b.z1 - 0.5], [b.x1 + b.br, lvl.y - 0.012, b.z1 + b.bf], [b.x0 - b.bl, lvl.y - 0.012, b.z1 + b.bf], [0, -1, 0], [0.1, 0.5, 0.9, 0.5, 0.9, 0.98, 0.1, 0.98]);
    const wash = new THREE.Mesh(wg.build(), washMat);
    wash.renderOrder = 6;

    g.add(slab, floor, lid, lines, back, railMetal, glass, railM, led, wash);
    stat.add(g);
    blocks.set(lvl.id, {
      id: lvl.id, fl, lvl, box: b, group: g, fy, cy, W, D, H, uni, shellUni, slab, floor, floorMat, lid, lidMat, lines, lineMat, railMat, railCol: metal.color.clone(), glass, glassMat, back, led, ledMat, wash, washMat, pools, poolTex,
      P: (u, h, d) => new THREE.Vector3(b.x0 + u, fy + h, b.z1 - d),
      center: new THREE.Vector3((b.x0 + b.x1) / 2, lvl.y + lvl.h / 2, (b.z0 + b.z1) / 2),
    });
  }
  return { stat, blocks, mats: { concrete, metal, winMat, railGlass }, patchRoom };
}

// Срез-полоса: светящийся пояс вокруг выбранного этажа, ездит по башне при выборе.
export function buildSlice() {
  const mat = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
    uniforms: { uBox: { value: new THREE.Vector4(-10, 10, -5, 6) }, uCol: { value: new THREE.Color(1.5, 1.2, 0.8) }, uK: { value: 1 }, uH: { value: 4.6 } },
    vertexShader: `uniform vec4 uBox; uniform float uH; varying float vY; varying float vN;
      void main(){ vY = position.y*2.; vN = abs(normal.y);
        vec3 p = vec3(mix(uBox.x-1.3, uBox.y+1.3, position.x*.5+.5), position.y*uH, mix(uBox.z-1.3, uBox.w+1.3, position.z*.5+.5));
        gl_Position = projectionMatrix*viewMatrix*(modelMatrix*vec4(p,1.)); }`,
    fragmentShader: `uniform vec3 uCol; uniform float uK; varying float vY; varying float vN;
      void main(){ if (vN > .5) discard; float v = abs(vY);
        float a = 0.05 + 0.16*pow(v, 3.) + 0.9*smoothstep(0.94, 0.985, v);
        gl_FragColor = vec4(uCol*a*uK, 1.); }`,
  });
  const m = new THREE.Mesh(new THREE.BoxGeometry(2, 1, 2), mat);
  m.renderOrder = 30; m.frustumCulled = false;
  return m;
}
