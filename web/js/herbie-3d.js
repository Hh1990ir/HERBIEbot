/* ==========================================================================
 * H.E.R.B.I.E — Three.js 3D dashboard scene + glass tilt interactions
 *
 * Built by `npm run build` (scripts/build_dashboard.mjs) into
 * app/static/js/herbie-3d.js. Everything is bundled locally: no CDN, no
 * external requests, compatible with `default-src 'self'` CSP.
 *
 * Layers:
 *   1. WebGL starfield + glowing wireframe core + orbiting rings (Three.js)
 *   2. Lightweight 2D starfield fallback when WebGL is unavailable
 *   3. Cursor-tracking 3D tilt + glare on glass cards / stat cards / hero
 *   4. Aurora blob parallax
 *
 * Honors prefers-reduced-motion (static gradient only), pauses while the tab
 * is hidden, caps device pixel ratio and adapts density on small screens.
 * ========================================================================== */

import {
  AdditiveBlending,
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  Color,
  Group,
  IcosahedronGeometry,
  Mesh,
  MeshBasicMaterial,
  PerspectiveCamera,
  Points,
  PointsMaterial,
  Scene,
  SRGBColorSpace,
  SphereGeometry,
  TorusGeometry,
  WebGLRenderer,
} from "three";

const REDUCED =
  typeof window.matchMedia === "function" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const PALETTE = {
  violet: 0x7c6cff,
  violetDeep: 0x5b48f0,
  cyan: 0x22d3ee,
  pink: 0xf471b5,
  white: 0xe6ecff,
};

function makeGlowTexture() {
  const canvas = document.createElement("canvas");
  canvas.width = 64;
  canvas.height = 64;
  const ctx = canvas.getContext("2d");
  const gradient = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
  gradient.addColorStop(0, "rgba(255,255,255,1)");
  gradient.addColorStop(0.22, "rgba(255,255,255,0.9)");
  gradient.addColorStop(0.55, "rgba(255,255,255,0.28)");
  gradient.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, 64, 64);
  const texture = new CanvasTexture(canvas);
  texture.colorSpace = SRGBColorSpace;
  return texture;
}

/* -------------------------------------------------------------------------- */
/* Three.js scene                                                             */
/* -------------------------------------------------------------------------- */

function createThreeScene(canvas) {
  const mode = document.body.getAttribute("data-3d-mode") || "default";
  const isLogin = mode === "login";

  const renderer = new WebGLRenderer({
    canvas,
    alpha: true,
    antialias: true,
    powerPreference: "high-performance",
  });
  renderer.setClearColor(0x000000, 0);
  renderer.outputColorSpace = SRGBColorSpace;

  const scene = new Scene();
  const camera = new PerspectiveCamera(55, 1, 0.1, 120);
  camera.position.set(0, 0, isLogin ? 10.5 : 11.5);

  const glowTexture = makeGlowTexture();

  /* --- starfield ---------------------------------------------------------- */
  const starCount = isLogin ? 950 : 620;
  const positions = new Float32Array(starCount * 3);
  const colors = new Float32Array(starCount * 3);
  const colorChoices = [
    new Color(PALETTE.white),
    new Color(PALETTE.white),
    new Color(PALETTE.white),
    new Color(0xb9c6ff),
    new Color(PALETTE.violet),
    new Color(PALETTE.cyan),
    new Color(PALETTE.pink),
  ];
  for (let i = 0; i < starCount; i += 1) {
    const r = 8 + Math.random() * 26;
    const theta = Math.random() * Math.PI * 2;
    const phi = Math.acos(2 * Math.random() - 1);
    positions[i * 3] = r * Math.sin(phi) * Math.cos(theta);
    positions[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta) * 0.72;
    positions[i * 3 + 2] = -r * Math.cos(phi) * 0.9 - 2;
    const picked = colorChoices[Math.floor(Math.random() * colorChoices.length)];
    colors[i * 3] = picked.r;
    colors[i * 3 + 1] = picked.g;
    colors[i * 3 + 2] = picked.b;
  }
  const starGeometry = new BufferGeometry();
  starGeometry.setAttribute("position", new BufferAttribute(positions, 3));
  starGeometry.setAttribute("color", new BufferAttribute(colors, 3));
  const starMaterial = new PointsMaterial({
    size: isLogin ? 0.17 : 0.14,
    map: glowTexture,
    vertexColors: true,
    transparent: true,
    opacity: 0.92,
    depthWrite: false,
    blending: AdditiveBlending,
    sizeAttenuation: true,
  });
  const stars = new Points(starGeometry, starMaterial);
  scene.add(stars);

  /* --- glowing wireframe core + orbit rings ------------------------------- */
  const core = new Group();
  const outerShell = new Mesh(
    new IcosahedronGeometry(1.55, 1),
    new MeshBasicMaterial({
      color: PALETTE.violet,
      wireframe: true,
      transparent: true,
      opacity: 0.36,
      blending: AdditiveBlending,
      depthWrite: false,
    })
  );
  const innerShell = new Mesh(
    new IcosahedronGeometry(0.98, 0),
    new MeshBasicMaterial({
      color: PALETTE.cyan,
      wireframe: true,
      transparent: true,
      opacity: 0.62,
      blending: AdditiveBlending,
      depthWrite: false,
    })
  );
  const nucleus = new Mesh(
    new SphereGeometry(0.34, 24, 24),
    new MeshBasicMaterial({
      color: 0xd9dcff,
      transparent: true,
      opacity: 0.85,
      blending: AdditiveBlending,
      depthWrite: false,
    })
  );
  core.add(outerShell, innerShell, nucleus);

  const ringSpecs = [
    { radius: 2.15, color: PALETTE.violet, tilt: [1.12, 0.18, 0.12], opacity: 0.42 },
    { radius: 2.55, color: PALETTE.cyan, tilt: [0.52, 0.95, 0.45], opacity: 0.34 },
    { radius: 2.95, color: PALETTE.pink, tilt: [0.22, 0.35, 1.18], opacity: 0.25 },
  ];
  const rings = ringSpecs.map((spec, index) => {
    const ring = new Mesh(
      new TorusGeometry(spec.radius, 0.014, 6, 140),
      new MeshBasicMaterial({
        color: spec.color,
        transparent: true,
        opacity: spec.opacity,
        blending: AdditiveBlending,
        depthWrite: false,
      })
    );
    ring.rotation.set(spec.tilt[0], spec.tilt[1], spec.tilt[2]);
    ring.userData.spin = (index % 2 === 0 ? 1 : -1) * (0.12 + index * 0.045);

    const orb = new Mesh(
      new SphereGeometry(0.075 + index * 0.012, 14, 14),
      new MeshBasicMaterial({
        color: spec.color,
        transparent: true,
        opacity: 0.95,
        blending: AdditiveBlending,
        depthWrite: false,
      })
    );
    orb.position.set(spec.radius, 0, 0);
    ring.add(orb);
    core.add(ring);
    return ring;
  });

  const orbiters = new Group();
  orbiters.add(core);
  scene.add(orbiters);

  // Position/scale the assembly: centred behind the login card, tucked to
  // the visual side of the dashboard hero panel on wide screens.
  function layoutAssembly(width) {
    if (isLogin) {
      core.position.set(0, 0.35, 0);
      core.scale.setScalar(width < 640 ? 1.05 : 1.35);
      return;
    }
    if (width < 760) {
      core.position.set(0, 2.9, -2.4);
      core.scale.setScalar(0.72);
      return;
    }
    core.position.set(-4.35, 1.65, -1.2);
    core.scale.setScalar(1.0);
  }

  /* --- animation / resize / pointer --------------------------------------- */
  let width = 0;
  let height = 0;
  let rafId = 0;
  let running = false;
  let lastT = 0;
  let mouseX = 0;
  let mouseY = 0;
  let targetX = 0;
  let targetY = 0;

  function resize() {
    width = window.innerWidth;
    height = window.innerHeight;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
    renderer.setSize(width, height, false);
    camera.aspect = width / Math.max(1, height);
    camera.updateProjectionMatrix();
    layoutAssembly(width);
  }

  function frame(now) {
    if (!running) return;
    if (!lastT) lastT = now;
    const dt = Math.min(0.05, (now - lastT) / 1000);
    lastT = now;
    const t = now * 0.001;

    mouseX += (targetX - mouseX) * 0.045;
    mouseY += (targetY - mouseY) * 0.045;

    stars.rotation.y += dt * 0.018;
    stars.rotation.x = Math.sin(t * 0.08) * 0.04;

    outerShell.rotation.x += dt * 0.18;
    outerShell.rotation.y += dt * 0.26;
    innerShell.rotation.x -= dt * 0.34;
    innerShell.rotation.y -= dt * 0.42;
    nucleus.scale.setScalar(1 + Math.sin(t * 2.1) * 0.08);

    rings.forEach((ring, index) => {
      ring.rotation.z += dt * ring.userData.spin;
      ring.rotation.y += dt * 0.05 * (index % 2 === 0 ? 1 : -1);
    });

    orbiters.rotation.y = mouseX * 0.28;
    orbiters.rotation.x = mouseY * 0.18;
    orbiters.position.y = Math.sin(t * 0.55) * 0.14 - window.scrollY * 0.0008;

    camera.position.x = mouseX * 0.55;
    camera.position.y = -mouseY * 0.35;
    camera.lookAt(0, 0, -1.5);

    renderer.render(scene, camera);
    rafId = requestAnimationFrame(frame);
  }

  function start() {
    resize();
    window.addEventListener("resize", resize, { passive: true });
    window.addEventListener(
      "pointermove",
      (event) => {
        targetX = (event.clientX / Math.max(1, width)) * 2 - 1;
        targetY = (event.clientY / Math.max(1, height)) * 2 - 1;
      },
      { passive: true }
    );
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        running = false;
        if (rafId) cancelAnimationFrame(rafId);
        rafId = 0;
      } else if (!rafId) {
        running = true;
        lastT = 0;
        rafId = requestAnimationFrame(frame);
      }
    });
    canvas.addEventListener("webglcontextlost", (event) => {
      event.preventDefault();
      running = false;
      if (rafId) cancelAnimationFrame(rafId);
      rafId = 0;
    });
    running = true;
    lastT = 0;
    rafId = requestAnimationFrame(frame);
  }

  start();
  return { stop: () => { running = false; if (rafId) cancelAnimationFrame(rafId); } };
}

/* -------------------------------------------------------------------------- */
/* 2D canvas fallback (no WebGL)                                              */
/* -------------------------------------------------------------------------- */

function createFallback2D(canvas) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const stars = [];
  let width = 0;
  let height = 0;
  let dpr = 1;
  let rafId = 0;
  let lastT = 0;
  let running = true;

  const colors = [
    "226,232,255",
    "124,108,255",
    "34,211,238",
    "244,113,181",
  ];

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    const count = Math.max(60, Math.min(180, Math.round((width * height) / 10000)));
    stars.length = 0;
    for (let i = 0; i < count; i += 1) {
      stars.push({
        x: Math.random(),
        y: Math.random(),
        r: 0.5 + Math.random() * 1.7,
        phase: Math.random() * Math.PI * 2,
        speed: 0.5 + Math.random() * 1.4,
        color: colors[Math.floor(Math.random() * colors.length)],
      });
    }
  }

  function frame(now) {
    if (!running) return;
    if (!lastT) lastT = now;
    const t = now * 0.001;
    lastT = now;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    for (const star of stars) {
      const alpha = 0.35 + 0.45 * Math.sin(t * star.speed + star.phase) ** 2;
      ctx.beginPath();
      ctx.fillStyle = `rgba(${star.color},${alpha.toFixed(3)})`;
      ctx.arc(star.x * width, star.y * height, star.r, 0, Math.PI * 2);
      ctx.fill();
    }
    rafId = requestAnimationFrame(frame);
  }

  resize();
  window.addEventListener("resize", resize, { passive: true });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    } else if (!rafId) {
      lastT = 0;
      rafId = requestAnimationFrame(frame);
    }
  });
  rafId = requestAnimationFrame(frame);
  return { stop: () => { running = false; cancelAnimationFrame(rafId); } };
}

/* -------------------------------------------------------------------------- */
/* 3D tilt for glass cards                                                    */
/* -------------------------------------------------------------------------- */

function attachTilt(root) {
  root = root || document;
  if (REDUCED) return;
  if (window.matchMedia && window.matchMedia("(hover: none)").matches) return;
  const targets = root.querySelectorAll(".card, .login-card, .stat, .hero-panel");
  Array.prototype.forEach.call(targets, (el) => {
    if (el.__herbieTilt) return;
    el.__herbieTilt = true;
    let rect = null;
    el.addEventListener("mouseenter", () => {
      rect = el.getBoundingClientRect();
    });
    el.addEventListener("mousemove", (event) => {
      if (!rect || rect.width === 0 || rect.height === 0) rect = el.getBoundingClientRect();
      const px = (event.clientX - rect.left) / rect.width;
      const py = (event.clientY - rect.top) / rect.height;
      const rx = (py - 0.5) * -3.6;
      const ry = (px - 0.5) * 3.6;
      el.style.setProperty("--rx", `${rx.toFixed(2)}deg`);
      el.style.setProperty("--ry", `${ry.toFixed(2)}deg`);
      el.style.setProperty("--mx", `${(px * 100).toFixed(1)}%`);
      el.style.setProperty("--my", `${(py * 100).toFixed(1)}%`);
    });
    el.addEventListener("mouseleave", () => {
      el.style.setProperty("--rx", "0deg");
      el.style.setProperty("--ry", "0deg");
      el.style.setProperty("--mx", "50%");
      el.style.setProperty("--my", "-20%");
      rect = null;
    });
  });
}

/* -------------------------------------------------------------------------- */
/* Aurora parallax                                                            */
/* -------------------------------------------------------------------------- */

function attachAuroraParallax() {
  if (REDUCED) return;
  let raf = 0;
  let mx = 0;
  let my = 0;
  let tx = 0;
  let ty = 0;
  function tick() {
    mx += (tx - mx) * 0.06;
    my += (ty - my) * 0.06;
    document.body.style.setProperty("--aurora-x", `${mx.toFixed(2)}px`);
    document.body.style.setProperty("--aurora-y", `${my.toFixed(2)}px`);
    raf = Math.abs(tx - mx) > 0.2 || Math.abs(ty - my) > 0.2 ? requestAnimationFrame(tick) : 0;
  }
  window.addEventListener(
    "pointermove",
    (event) => {
      tx = (event.clientX / Math.max(1, window.innerWidth) - 0.5) * 28;
      ty = (event.clientY / Math.max(1, window.innerHeight) - 0.5) * 20;
      if (!raf) raf = requestAnimationFrame(tick);
    },
    { passive: true }
  );
}

/* -------------------------------------------------------------------------- */
/* Public API + auto init                                                     */
/* -------------------------------------------------------------------------- */

window.Herbie3D = { attachTilt };

function init() {
  if (REDUCED) return; // static gradient fallback, no canvas, no tilt
  const canvas = document.getElementById("herbie3d");
  if (canvas) {
    let scene = null;
    try {
      scene = createThreeScene(canvas);
    } catch (err) {
      console.warn("H.E.R.B.I.E 3D: WebGL unavailable, using 2D fallback.", err);
      try {
        scene = createFallback2D(canvas);
      } catch (fallbackErr) {
        scene = null;
      }
    }
    window.__herbieScene = scene;
  }
  attachTilt(document);
  attachAuroraParallax();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
