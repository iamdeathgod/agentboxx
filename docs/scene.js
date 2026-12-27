// Procedural Three.js scene for AgentBoxx (zero external models or textures).
// Built from simple primitives with capped pixel ratio for smooth integrated-GPU rendering.

import * as THREE from "three";

const COLOR_CYAN = 0x22d3ee;
const COLOR_SAFE = 0x34d399;
const COLOR_DANGER = 0xf87171;
const COLOR_AMBER = 0xfbbf24;
const COLOR_SLATE = 0x1e2c3c;

function damp(current, target, lambda, dt) {
  return THREE.MathUtils.lerp(current, target, 1 - Math.exp(-lambda * dt));
}

function makeFileLabelTexture(filename, badgeText, badgeHex) {
  const canvas = document.createElement("canvas");
  canvas.width = 256;
  canvas.height = 160;
  const ctx = canvas.getContext("2d");

  ctx.fillStyle = "#101a26";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  // Subtle code lines
  ctx.fillStyle = "rgba(186, 204, 224, 0.36)";
  ctx.fillRect(20, 72, 165, 11);
  ctx.fillRect(20, 93, 132, 11);
  ctx.fillRect(20, 114, 194, 11);

  // Top accent bar
  ctx.fillStyle = badgeHex;
  ctx.fillRect(0, 0, canvas.width, 12);

  // Filename
  ctx.fillStyle = "#f5f9fc";
  ctx.font = "bold 32px ui-monospace, Menlo, Consolas, monospace";
  ctx.fillText(filename, 18, 49);

  // Status badge
  if (badgeText) {
    ctx.font = "bold 18px system-ui, sans-serif";
    const textW = ctx.measureText(badgeText).width;
    const pillW = textW + 18;
    ctx.fillStyle = "rgba(9, 13, 18, 0.85)";
    ctx.fillRect(canvas.width - pillW - 14, 120, pillW, 28);
    ctx.strokeStyle = badgeHex;
    ctx.lineWidth = 2;
    ctx.strokeRect(canvas.width - pillW - 14, 120, pillW, 28);
    ctx.fillStyle = badgeHex;
    ctx.fillText(badgeText, canvas.width - pillW - 5, 140);
  }

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function createCrackableFile(filename, accentHex = COLOR_SAFE, badgeText = "") {
  const group = new THREE.Group();
  const hexStr = `#${accentHex.toString(16).padStart(6, "0")}`;

  const tex = makeFileLabelTexture(filename, badgeText, hexStr);
  const fullGeo = new THREE.BoxGeometry(1.12, 0.72, 0.07);
  const faceMat = new THREE.MeshStandardMaterial({
    map: tex,
    roughness: 0.42,
    metalness: 0.12,
    transparent: true,
    opacity: 1,
  });
  const bodyMat = new THREE.MeshStandardMaterial({
    color: COLOR_SLATE,
    emissive: accentHex,
    emissiveIntensity: 0.08,
    roughness: 0.48,
    metalness: 0.2,
    transparent: true,
    opacity: 1,
  });

  const whole = new THREE.Mesh(fullGeo, [
    bodyMat,
    bodyMat,
    bodyMat,
    bodyMat,
    faceMat,
    bodyMat,
  ]);
  const wholeEdgeMat = new THREE.LineBasicMaterial({
    color: accentHex,
    transparent: true,
    opacity: 0.85,
  });
  const wholeEdges = new THREE.LineSegments(new THREE.EdgesGeometry(fullGeo), wholeEdgeMat);
  whole.add(wholeEdges);
  group.add(whole);

  // Two cracked halves shown only during Step 2 (Problem)
  const halfGeo = new THREE.BoxGeometry(0.55, 0.72, 0.07);
  const crackMat = new THREE.MeshStandardMaterial({
    color: 0x2b1619,
    emissive: COLOR_DANGER,
    emissiveIntensity: 0.32,
    roughness: 0.6,
    transparent: true,
    opacity: 0,
  });
  const crackEdgeMat = new THREE.LineBasicMaterial({
    color: COLOR_DANGER,
    transparent: true,
    opacity: 0,
  });

  const leftHalf = new THREE.Mesh(halfGeo, crackMat);
  leftHalf.add(new THREE.LineSegments(new THREE.EdgesGeometry(halfGeo), crackEdgeMat));
  leftHalf.position.x = -0.28;
  leftHalf.visible = false;

  const rightHalf = new THREE.Mesh(halfGeo, crackMat);
  rightHalf.add(new THREE.LineSegments(new THREE.EdgesGeometry(halfGeo), crackEdgeMat));
  rightHalf.position.x = 0.28;
  rightHalf.visible = false;

  group.add(leftHalf, rightHalf);

  return {
    group,
    whole,
    faceMat,
    bodyMat,
    wholeEdgeMat,
    leftHalf,
    rightHalf,
    crackMat,
    crackEdgeMat,
    tex,
  };
}

function createRobot() {
  const robot = new THREE.Group();

  const shellMat = new THREE.MeshStandardMaterial({
    color: 0x223447,
    roughness: 0.36,
    metalness: 0.45,
  });
  const glowMat = new THREE.MeshStandardMaterial({
    color: COLOR_CYAN,
    emissive: COLOR_CYAN,
    emissiveIntensity: 0.85,
    roughness: 0.2,
  });

  // Torso
  const torso = new THREE.Mesh(new THREE.BoxGeometry(0.72, 0.64, 0.48), shellMat);
  torso.position.y = -0.2;
  robot.add(torso);

  // Chest light bar
  const chestLight = new THREE.Mesh(new THREE.BoxGeometry(0.34, 0.08, 0.04), glowMat);
  chestLight.position.set(0, -0.14, 0.25);
  robot.add(chestLight);

  // Head
  const head = new THREE.Mesh(new THREE.BoxGeometry(0.64, 0.46, 0.46), shellMat);
  head.position.y = 0.44;
  robot.add(head);

  // Eyes
  const eyeGeo = new THREE.SphereGeometry(0.065, 12, 12);
  const leftEye = new THREE.Mesh(eyeGeo, glowMat);
  leftEye.position.set(-0.14, 0.46, 0.24);
  const rightEye = new THREE.Mesh(eyeGeo, glowMat);
  rightEye.position.set(0.14, 0.46, 0.24);
  robot.add(leftEye, rightEye);

  // Antenna
  const stem = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.025, 0.24, 8), shellMat);
  stem.position.y = 0.78;
  const orb = new THREE.Mesh(new THREE.SphereGeometry(0.075, 12, 12), glowMat);
  orb.position.y = 0.92;
  robot.add(stem, orb);

  // Articulated arms
  const armGeo = new THREE.BoxGeometry(0.15, 0.44, 0.16);
  const leftArm = new THREE.Mesh(armGeo, shellMat);
  leftArm.position.set(-0.49, -0.16, 0.04);
  const rightArm = new THREE.Mesh(armGeo, shellMat);
  rightArm.position.set(0.49, -0.16, 0.04);
  robot.add(leftArm, rightArm);

  return { robot, leftArm, rightArm, head, orb, glowMat };
}

function createGlassBox() {
  const boxGroup = new THREE.Group();
  const size = 2.05;

  const glassMat = new THREE.MeshPhysicalMaterial({
    color: 0x164e63,
    emissive: COLOR_CYAN,
    emissiveIntensity: 0.08,
    transparent: true,
    opacity: 0.22,
    roughness: 0.18,
    metalness: 0.05,
    side: THREE.DoubleSide,
    depthWrite: false,
  });

  const edgeMat = new THREE.LineBasicMaterial({
    color: COLOR_CYAN,
    transparent: true,
    opacity: 0.92,
  });

  // Base + 4 walls (open top so lid flaps swing visibly)
  const floorGeo = new THREE.BoxGeometry(size, 0.06, size);
  const floor = new THREE.Mesh(floorGeo, glassMat);
  floor.position.y = -size / 2;
  boxGroup.add(floor);

  const wallGeo = new THREE.PlaneGeometry(size, size);
  const wallPositions = [
    { pos: [0, 0, size / 2], rot: [0, 0, 0] },
    { pos: [0, 0, -size / 2], rot: [0, Math.PI, 0] },
    { pos: [-size / 2, 0, 0], rot: [0, Math.PI / 2, 0] },
    { pos: [size / 2, 0, 0], rot: [0, -Math.PI / 2, 0] },
  ];
  for (const w of wallPositions) {
    const mesh = new THREE.Mesh(wallGeo, glassMat);
    mesh.position.set(...w.pos);
    mesh.rotation.set(...w.rot);
    boxGroup.add(mesh);
  }

  // Outer glowing wireframe cube
  const wireCube = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(size, size, size)),
    edgeMat
  );
  boxGroup.add(wireCube);

  // Two hinged lid flaps
  const flapGeo = new THREE.BoxGeometry(size / 2, 0.05, size);
  const leftPivot = new THREE.Group();
  leftPivot.position.set(-size / 2, size / 2, 0);
  const leftFlap = new THREE.Mesh(flapGeo, glassMat);
  leftFlap.position.x = size / 4;
  leftFlap.add(new THREE.LineSegments(new THREE.EdgesGeometry(flapGeo), edgeMat));
  leftPivot.add(leftFlap);

  const rightPivot = new THREE.Group();
  rightPivot.position.set(size / 2, size / 2, 0);
  const rightFlap = new THREE.Mesh(flapGeo, glassMat);
  rightFlap.position.x = -size / 4;
  rightFlap.add(new THREE.LineSegments(new THREE.EdgesGeometry(flapGeo), edgeMat));
  rightPivot.add(rightFlap);

  boxGroup.add(leftPivot, rightPivot);

  return { boxGroup, glassMat, edgeMat, leftPivot, rightPivot };
}

export function initScene(canvas, { onContextLost } = {}) {
  const renderer = new THREE.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: true,
    powerPreference: "low-power",
  });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();

  const camera = new THREE.PerspectiveCamera(38, 4 / 3, 0.1, 50);
  camera.position.set(0, 1.45, 7.2);
  camera.lookAt(0, -0.05, 0);

  // Lightweight three-point lighting
  scene.add(new THREE.AmbientLight(0xd7ecff, 0.9));
  const keyLight = new THREE.DirectionalLight(0xffffff, 1.25);
  keyLight.position.set(4, 6, 6);
  scene.add(keyLight);
  const cyanRim = new THREE.PointLight(COLOR_CYAN, 2.1, 14);
  cyanRim.position.set(-2.5, 2.5, 2.5);
  scene.add(cyanRim);

  // Scene elements
  const box = createGlassBox();
  scene.add(box.boxGroup);

  const agent = createRobot();
  agent.robot.scale.setScalar(0.88);
  scene.add(agent.robot);

  // Real project files (outside the box)
  const realFiles = [
    createCrackableFile("app.py", COLOR_SAFE, ""),
    createCrackableFile("README.md", COLOR_SAFE, ""),
    createCrackableFile("notes.md", COLOR_SAFE, ""),
  ];
  for (const f of realFiles) scene.add(f.group);

  // Copy files (inside box during Run)
  const copyFiles = [
    createCrackableFile("app.py", COLOR_CYAN, "COPY"),
    createCrackableFile("README.md", COLOR_CYAN, "COPY"),
    createCrackableFile("notes.md", COLOR_CYAN, "COPY"),
  ];
  for (const f of copyFiles) scene.add(f.group);

  // Review change cards (Step 4 & Step 5)
  const reviewCards = [
    createCrackableFile("helper.py", COLOR_SAFE, "+ ADDED"),
    createCrackableFile("README.md", COLOR_AMBER, "~ EDITED"),
    createCrackableFile("notes.md", COLOR_DANGER, "× DELETED"),
  ];
  for (const f of reviewCards) scene.add(f.group);

  let currentStep = 0;
  let currentAction = "idle"; // "idle" | "applied" | "undone"
  let paused = false;
  let visible = true;
  let rafId = null;
  let lastTime = performance.now();
  let elapsed = 0;
  let lidAngle = 1.05;
  let disposed = false;

  const setSize = () => {
    const rect = canvas.parentElement?.getBoundingClientRect();
    if (!rect || rect.width < 10 || rect.height < 10) return;
    const w = Math.floor(rect.width);
    const h = Math.floor(rect.height);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.position.z = w < 460 ? 8.8 : 7.2;
    camera.updateProjectionMatrix();
  };
  setSize();

  const resizeObserver = new ResizeObserver(setSize);
  if (canvas.parentElement) resizeObserver.observe(canvas.parentElement);

  const handleContextLost = (e) => {
    e.preventDefault();
    stopLoop();
    if (onContextLost) onContextLost();
  };
  canvas.addEventListener("webglcontextlost", handleContextLost);

  const updateScene = (dt) => {
    if (!paused) elapsed += dt;

    // 1. Box state (lid open in Hero, receded in Problem, tightly shut in Run/Review/Apply)
    const targetBoxScale = currentStep === 1 ? 0.62 : currentStep === 3 ? 0.85 : 1.0;
    const targetBoxX = currentStep === 2 ? 0.85 : currentStep === 3 ? -1.15 : currentStep === 4 ? -0.95 : 0;
    const targetLid = currentStep === 0 ? 1.05 : currentStep === 1 ? 1.25 : 0.0;
    const targetBoxOpacity = currentStep === 1 ? 0.09 : 0.22;
    const targetEdgeColor = currentStep === 1 ? COLOR_DANGER : COLOR_CYAN;

    box.boxGroup.scale.setScalar(damp(box.boxGroup.scale.x, targetBoxScale, 6, dt));
    box.boxGroup.position.x = damp(box.boxGroup.position.x, targetBoxX, 6, dt);
    lidAngle = damp(lidAngle, targetLid, 7, dt);
    box.leftPivot.rotation.z = lidAngle;
    box.rightPivot.rotation.z = -lidAngle;
    box.glassMat.opacity = damp(box.glassMat.opacity, targetBoxOpacity, 6, dt);
    box.edgeMat.color.lerp(new THREE.Color(targetEdgeColor), 1 - Math.exp(-6 * dt));
    box.glassMat.emissive.lerp(new THREE.Color(targetEdgeColor), 1 - Math.exp(-6 * dt));

    // 2. Robot idle bob & coding motion
    agent.robot.position.x = damp(agent.robot.position.x, targetBoxX, 6, dt);
    agent.robot.position.y = Math.sin(elapsed * 2.2) * 0.08 + (currentStep === 1 ? -0.1 : 0);
    agent.robot.rotation.y = Math.sin(elapsed * 0.9) * (currentStep === 2 ? 0.35 : 0.22);
    agent.robot.scale.setScalar(damp(agent.robot.scale.x, currentStep === 1 ? 0.68 : 0.88, 6, dt));
    const codingSpeed = currentStep === 2 ? 9.0 : 2.5;
    agent.leftArm.rotation.x = Math.sin(elapsed * codingSpeed) * 0.28 - 0.15;
    agent.rightArm.rotation.x = Math.sin(elapsed * codingSpeed + Math.PI) * 0.28 - 0.15;
    agent.glowMat.emissive.lerp(
      new THREE.Color(currentStep === 1 ? COLOR_DANGER : COLOR_CYAN),
      1 - Math.exp(-6 * dt)
    );
    cyanRim.color.lerp(
      new THREE.Color(currentStep === 1 ? COLOR_DANGER : COLOR_CYAN),
      1 - Math.exp(-6 * dt)
    );

    // 3. Real project files
    const heroPos = [
      [-2.15, 0.72, 0.3],
      [2.15, 0.45, 0.3],
      [2.05, -0.78, 0.4],
    ];
    const runOrigPos = [
      [-1.95, 0.92, 0.2],
      [-1.95, 0.0, 0.2],
      [-1.95, -0.92, 0.2],
    ];
    const crackTargets = [
      { pos: [-1.85, 0.45, 0.6], rot: [0.15, 0.25, -0.28], fade: 0.95 },
      { pos: [1.8, 0.65, 0.4], rot: [-0.2, -0.25, 0.32], fade: 0.9 },
      { pos: [0.25, -1.25, -0.5], rot: [0.45, 0.15, -0.45], fade: 0.25 },
    ];

    realFiles.forEach((f, idx) => {
      let tx = heroPos[idx][0];
      let ty = heroPos[idx][1] + Math.sin(elapsed * 1.4 + idx) * 0.06;
      let tz = heroPos[idx][2];
      let rz = 0;
      let ry = 0;
      let op = 1;
      const cracking = currentStep === 1;

      if (currentStep === 1) {
        tx = crackTargets[idx].pos[0];
        ty = crackTargets[idx].pos[1];
        tz = crackTargets[idx].pos[2];
        rz = crackTargets[idx].rot[2];
        ry = crackTargets[idx].rot[1];
        op = crackTargets[idx].fade;
      } else if (currentStep === 2) {
        tx = runOrigPos[idx][0];
        ty = runOrigPos[idx][1];
        tz = runOrigPos[idx][2];
      } else if (currentStep === 3) {
        tx = -2.35;
        ty = 0.85 - idx * 0.85;
        tz = -0.35;
        op = 0.55;
      } else if (currentStep === 4) {
        tx = 1.65;
        ty = 0.9 - idx * 0.88;
        tz = 0.25;
        if (currentAction === "applied" && idx === 2) {
          op = 0.2;
          tx = 2.05;
        } else {
          op = 1;
        }
      }

      f.group.position.set(
        damp(f.group.position.x, tx, 6, dt),
        damp(f.group.position.y, ty, 6, dt),
        damp(f.group.position.z, tz, 6, dt)
      );
      f.group.rotation.y = damp(f.group.rotation.y, ry, 6, dt);
      f.group.rotation.z = damp(f.group.rotation.z, rz, 6, dt);

      f.whole.visible = !cracking;
      f.leftHalf.visible = cracking;
      f.rightHalf.visible = cracking;

      if (cracking) {
        const split = 0.14 + Math.sin(elapsed * 2 + idx) * 0.04;
        f.leftHalf.position.x = damp(f.leftHalf.position.x, -0.3 - split, 6, dt);
        f.rightHalf.position.x = damp(f.rightHalf.position.x, 0.3 + split, 6, dt);
        f.leftHalf.rotation.z = damp(f.leftHalf.rotation.z, 0.12, 6, dt);
        f.rightHalf.rotation.z = damp(f.rightHalf.rotation.z, -0.16, 6, dt);
        f.crackMat.opacity = damp(f.crackMat.opacity, op, 6, dt);
        f.crackEdgeMat.opacity = damp(f.crackEdgeMat.opacity, op, 6, dt);
      } else {
        f.faceMat.opacity = damp(f.faceMat.opacity, op, 6, dt);
        f.bodyMat.opacity = damp(f.bodyMat.opacity, op, 6, dt);
        f.wholeEdgeMat.opacity = damp(f.wholeEdgeMat.opacity, op * 0.9, 6, dt);
      }
    });

    // 4. Copies inside the box (visible mainly during Step 2 Run)
    copyFiles.forEach((f, idx) => {
      const show = currentStep === 2;
      const tx = show ? 0.85 + (idx - 1) * 0.35 : -1.95;
      const ty = show ? -0.58 + (idx === 1 ? 0.18 : 0) : 0.9 - idx * 0.9;
      const tz = show ? 0.45 - idx * 0.18 : 0.2;
      const op = show ? 0.92 : 0;
      const sc = show ? 0.56 : 0.35;

      f.group.position.set(
        damp(f.group.position.x, tx, 6, dt),
        damp(f.group.position.y, ty, 6, dt),
        damp(f.group.position.z, tz, 6, dt)
      );
      f.group.scale.setScalar(damp(f.group.scale.x, sc, 6, dt));
      f.faceMat.opacity = damp(f.faceMat.opacity, op, 7, dt);
      f.bodyMat.opacity = damp(f.bodyMat.opacity, op * 0.8, 7, dt);
      f.wholeEdgeMat.opacity = damp(f.wholeEdgeMat.opacity, op, 7, dt);
      f.group.visible = f.faceMat.opacity > 0.02;
    });

    // 5. Review cards (Step 3 floats out; Step 4 Apply moves helper.py + README into originals, Undo rewinds)
    reviewCards.forEach((f, idx) => {
      let show = currentStep === 3;
      let tx = 1.55;
      let ty = 0.95 - idx * 0.92;
      let tz = 0.65;
      let sc = 0.98;
      let op = idx === 2 ? 0.68 : 1;

      if (currentStep === 4) {
        if (currentAction === "applied") {
          show = idx !== 2;
          tx = idx === 0 ? 1.65 : 1.65;
          ty = idx === 0 ? 1.72 : 0.02;
          tz = 0.42;
          sc = idx === 0 ? 0.92 : 1.01;
          op = idx === 2 ? 0 : 0.96;
        } else if (currentAction === "undone") {
          show = false;
          tx = -0.95;
          ty = 0;
          tz = 0;
          sc = 0.4;
          op = 0;
        } else {
          show = true;
          tx = -0.05;
          ty = 0.92 - idx * 0.9;
          tz = 0.85;
          sc = 0.72;
          op = idx === 2 ? 0.55 : 0.92;
        }
      }

      if (!show && currentStep !== 4) {
        tx = 0.2;
        ty = 0;
        tz = -0.2;
        sc = 0.35;
        op = 0;
      }

      f.group.position.set(
        damp(f.group.position.x, tx, 6.5, dt),
        damp(f.group.position.y, ty, 6.5, dt),
        damp(f.group.position.z, tz, 6.5, dt)
      );
      f.group.scale.setScalar(damp(f.group.scale.x, sc, 6.5, dt));
      f.faceMat.opacity = damp(f.faceMat.opacity, show ? op : 0, 7, dt);
      f.bodyMat.opacity = damp(f.bodyMat.opacity, show ? op : 0, 7, dt);
      f.wholeEdgeMat.opacity = damp(f.wholeEdgeMat.opacity, show ? op : 0, 7, dt);
      f.group.visible = f.faceMat.opacity > 0.02;
    });
  };

  const renderFrame = (now) => {
    if (disposed) return;
    const dt = Math.min((now - lastTime) / 1000, 0.05);
    lastTime = now;
    updateScene(dt);
    renderer.render(scene, camera);
    if (visible && !document.hidden) {
      rafId = requestAnimationFrame(renderFrame);
    } else {
      rafId = null;
    }
  };

  const startLoop = () => {
    if (disposed || rafId !== null || !visible || document.hidden) return;
    lastTime = performance.now();
    rafId = requestAnimationFrame(renderFrame);
  };

  const stopLoop = () => {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
  };

  const onVisChange = () => {
    if (document.hidden) stopLoop();
    else startLoop();
  };
  document.addEventListener("visibilitychange", onVisChange);

  startLoop();

  return {
    setStep(step) {
      currentStep = step;
      if (step !== 4) currentAction = "idle";
      startLoop();
    },
    setAction(action) {
      currentAction = action;
      startLoop();
    },
    setPaused(isPaused) {
      paused = isPaused;
      if (!paused) startLoop();
    },
    setVisible(isVis) {
      visible = isVis;
      if (visible) startLoop();
      else stopLoop();
    },
    dispose() {
      disposed = true;
      stopLoop();
      resizeObserver.disconnect();
      document.removeEventListener("visibilitychange", onVisChange);
      canvas.removeEventListener("webglcontextlost", handleContextLost);
      renderer.dispose();
    },
  };
}
