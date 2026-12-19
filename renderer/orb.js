import * as THREE from '../node_modules/three/build/three.module.js';

// Paramètres visuels par état
const STATES = {
  idle:      { amp: 0.10, speed: 0.35, color: new THREE.Color('#4fd1ff'), scale: 1.00 },
  listening: { amp: 0.22, speed: 0.90, color: new THREE.Color('#5affb8'), scale: 1.08 },
  thinking:  { amp: 0.30, speed: 1.80, color: new THREE.Color('#b78cff'), scale: 0.95 },
  speaking:  { amp: 0.38, speed: 1.20, color: new THREE.Color('#ffd166'), scale: 1.05 },
};

const easeOutBack = (t) => { const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * (t - 1) ** 3 + c1 * (t - 1) ** 2; };
const easeInCubic = (t) => t * t * t;

const noiseGLSL = /* glsl */ `
  float h(vec3 p){ return fract(sin(dot(p, vec3(12.9898,78.233,37.719))) * 43758.5453); }
  float noise(vec3 p){
    vec3 i = floor(p), f = fract(p); f = f*f*(3.0-2.0*f);
    return mix(mix(mix(h(i),h(i+vec3(1,0,0)),f.x), mix(h(i+vec3(0,1,0)),h(i+vec3(1,1,0)),f.x), f.y),
               mix(mix(h(i+vec3(0,0,1)),h(i+vec3(1,0,1)),f.x), mix(h(i+vec3(0,1,1)),h(i+vec3(1,1,1)),f.x), f.y), f.z);
  }
`;

const vertex = /* glsl */ `
  uniform float uTime, uAmp;
  varying float vDisp;
  varying vec3 vNormal;
  ${noiseGLSL}
  void main(){
    float n = noise(normal * 2.2 + uTime);
    vDisp = n;
    vNormal = normalMatrix * normal;
    vec3 p = position + normal * (n - 0.5) * uAmp * 2.0;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
  }
`;

// Fil de fer lumineux
const fragWire = /* glsl */ `
  uniform vec3 uColor; uniform float uOpacity;
  varying float vDisp; varying vec3 vNormal;
  void main(){
    float rim = pow(1.0 - abs(normalize(vNormal).z), 1.6);
    float a = (0.25 + rim * 0.75) * uOpacity;
    gl_FragColor = vec4(uColor * (0.6 + vDisp * 0.8), a);
  }
`;
// Voile fresnel façon Siri : cœur doux + bord brillant
const fragGlow = /* glsl */ `
  uniform vec3 uColor; uniform float uOpacity;
  varying float vDisp; varying vec3 vNormal;
  void main(){
    float f = pow(1.0 - abs(normalize(vNormal).z), 2.2);
    float a = (0.10 + f * 0.55) * uOpacity;
    gl_FragColor = vec4(uColor * (0.8 + vDisp * 0.6), a);
  }
`;

export class Orb {
  constructor(canvas) {
    this.canvas = canvas;
    // pixelRatio plafonné : la UHD 630 doit rester fluide
    this.renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
    this.renderer.setClearColor(0x000000, 0);
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(45, 1, 0.1, 10);
    this.camera.position.z = 3.4;

    this.uniforms = {
      uTime: { value: 0 }, uAmp: { value: 0.1 },
      uColor: { value: new THREE.Color('#4fd1ff') }, uOpacity: { value: 0 },
    };
    const mk = (frag, wireframe) => new THREE.ShaderMaterial({
      vertexShader: vertex, fragmentShader: frag, uniforms: this.uniforms,
      transparent: true, wireframe, depthWrite: false, // blending normal : lisible sur fond clair comme sombre
    });
    this.group = new THREE.Group();
    this.wire = new THREE.Mesh(new THREE.IcosahedronGeometry(1, 4), mk(fragWire, true));
    this.glow = new THREE.Mesh(new THREE.IcosahedronGeometry(1, 3), mk(fragGlow, false));
    this.glow.scale.setScalar(1.04);
    this.group.add(this.glow, this.wire);
    this.scene.add(this.group);

    this.state = 'idle';
    this.level = 0;                 // amplitude audio 0..1 (voix, plus tard)
    this.t = 0;
    this.p = 0;                     // progression apparition 0..1 (peut dépasser 1 : rebond)
    this.burst = 0;                 // énergie du « réveil », décroît
    this.visible = false;
    this.anim = null;
    this.cur = { ...STATES.idle, color: STATES.idle.color.clone() };
    this.clock = new THREE.Clock();
    new ResizeObserver(() => this.resize()).observe(canvas);
    this.resize();
    this.renderOnce();
  }

  setState(s) { if (STATES[s]) this.state = s; }
  setLevel(v) { this.level = Math.max(0, Math.min(1, v)); }

  // ── Apparition / disparition ──────────────────────────────────────────────
  show() {
    this.visible = true;
    this.burst = 1;
    this.#startLoop();
    return this.#animateTo(1, 850, easeOutBack);
  }

  hide() {
    this.visible = false;
    return this.#animateTo(0, 480, easeInCubic).then(() => {
      if (!this.visible) this.#stopLoop();
    });
  }

  #animateTo(to, dur, ease) {
    if (this.anim) this.anim.resolve(); // remplace l'animation en cours
    const from = Math.min(this.p, 1);
    return new Promise((resolve) => {
      this.anim = { from, to, dur, ease, t0: performance.now(), resolve };
    });
  }

  // ── Boucle (arrêtée quand l'orbe est cachée : 0 % CPU/GPU) ────────────────
  #startLoop() { this.clock.getDelta(); this.renderer.setAnimationLoop(() => this.frame()); }
  #stopLoop() { this.renderer.setAnimationLoop(null); this.renderOnce(); }
  renderOnce() { this.uniforms.uOpacity.value = 0; this.renderer.render(this.scene, this.camera); }

  resize() {
    const w = this.canvas.clientWidth, h = this.canvas.clientHeight;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  frame() {
    const dt = Math.min(this.clock.getDelta(), 0.05);

    if (this.anim) {
      const a = this.anim;
      const u = Math.min((performance.now() - a.t0) / a.dur, 1);
      this.p = a.from + (a.to - a.from) * a.ease(u);
      if (u >= 1) { this.p = a.to; this.anim = null; a.resolve(); }
    }

    const target = STATES[this.state];
    const k = 1 - Math.exp(-dt * 4);
    this.burst *= Math.exp(-dt * 2.2);
    this.cur.amp += (target.amp + this.level * 0.25 + this.burst * 0.25 - this.cur.amp) * k;
    this.cur.speed += (target.speed + this.burst * 2.5 - this.cur.speed) * k;
    this.cur.scale += (target.scale - this.cur.scale) * k;
    this.cur.color.lerp(target.color, k);

    this.t += dt * this.cur.speed;
    this.uniforms.uTime.value = this.t;
    this.uniforms.uAmp.value = this.cur.amp;
    this.uniforms.uColor.value.copy(this.cur.color);
    this.uniforms.uOpacity.value = Math.min(Math.max(this.p, 0), 1);
    this.group.scale.setScalar(Math.max(this.p, 0.001) * this.cur.scale);
    this.group.rotation.y += dt * (0.15 + this.burst * 1.2) * this.cur.speed;
    this.group.rotation.x = Math.sin(this.t * 0.4) * 0.15;
    this.renderer.render(this.scene, this.camera);
  }
}
