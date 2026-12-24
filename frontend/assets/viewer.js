// three.js viewer driven from Rust (Dioxus) through `document::eval`.
// Units are millimetres, Z is up, as in the compiler.
import * as THREE from "https://esm.sh/three@0.170.0";
import { OrbitControls } from "https://esm.sh/three@0.170.0/examples/jsm/controls/OrbitControls.js";
import { toCreasedNormals } from "https://esm.sh/three@0.170.0/examples/jsm/utils/BufferGeometryUtils.js";
import { XRControllerModelFactory } from "https://esm.sh/three@0.170.0/examples/jsm/webxr/XRControllerModelFactory.js";
import { XRHandModelFactory } from "https://esm.sh/three@0.170.0/examples/jsm/webxr/XRHandModelFactory.js";

const PALETTE = [0x5b8def, 0xf2a541, 0x4fbf8f, 0xe5677d, 0x9b7bd8, 0x49b8c9, 0xc9b649];

class Viewer {
  constructor() {
    this.parts = new Map(); // part name -> BufferGeometry
    this.instances = new Map(); // instance id -> Object3D
    this.root = null;
  }

  mount(el) {
    if (this.el === el) return;
    this.el = el;
    if (this.renderer) {
      // The view was re-created by the UI: move the same canvas into it.
      el.innerHTML = "";
      el.appendChild(this.renderer.domElement);
      this.xr.addButtons(el);
      this.observer.disconnect();
      this.observer.observe(el);
      this.resize();
      return;
    }
    // alpha: the passthrough (AR) session shows the room behind the model.
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(window.devicePixelRatio);
    this.renderer.xr.enabled = true;
    el.innerHTML = "";
    el.appendChild(this.renderer.domElement);

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x1d2026);
    this.camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100000);
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(120, -160, 110);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;

    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x404050, 1.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.8);
    sun.position.set(1, -2, 3);
    this.scene.add(sun);

    // Everything in millimetres, Z up, lives in `world`: identity on screen,
    // turned Y up, scaled and carried by the hands in a headset.
    this.world = new THREE.Group();
    this.scene.add(this.world);
    this.grid = new THREE.GridHelper(400, 40, 0x555b66, 0x30343c);
    this.grid.rotation.x = Math.PI / 2;
    this.world.add(this.grid);
    this.world.add(new THREE.AxesHelper(30));

    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(el);
    this.resize();
    this.xr = new XrMode(this);
    this.xr.addButtons(el);
    // setAnimationLoop, not requestAnimationFrame: the headset drives the frames.
    this.renderer.setAnimationLoop((t, frame) => {
      if (this.renderer.xr.isPresenting) this.xr.update(frame);
      else this.controls.update();
      this.renderer.render(this.scene, this.camera);
    });
  }

  resize() {
    const { clientWidth: w, clientHeight: h } = this.el;
    if (!w || !h || this.renderer.xr.isPresenting) return;
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  object(geometry, color, name) {
    const group = new THREE.Group();
    const mesh = new THREE.Mesh(
      geometry,
      new THREE.MeshStandardMaterial({ color, metalness: 0.1, roughness: 0.55, flatShading: false }),
    );
    mesh.userData.part = name; // shown when pointed at in the headset
    group.add(mesh);
    group.add(
      new THREE.LineSegments(
        new THREE.EdgesGeometry(geometry, 25),
        new THREE.LineBasicMaterial({ color: 0x111318 }),
      ),
    );
    return group;
  }

  static matrix(inst) {
    const r = inst.rotation, t = inst.translation_mm;
    return new THREE.Matrix4().set(
      r[0][0], r[0][1], r[0][2], t[0],
      r[1][0], r[1][1], r[1][2], t[1],
      r[2][0], r[2][1], r[2][2], t[2],
      0, 0, 0, 1,
    );
  }

  setScene(data) {
    this.picking = false;
    this.scanMesh = null;
    if (this.root) this.world.remove(this.root);
    this.data = data;
    this.root = new THREE.Group();
    this.parts.clear();
    this.instances.clear();
    const colors = new Map();
    (data.parts || []).forEach((p, i) => {
      colors.set(p.name, PALETTE[i % PALETTE.length]);
      if (!p.mesh) return;
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(p.mesh.positions, 3));
      g.setIndex(p.mesh.indices);
      // Smooth curved faces but keep sharp CAD edges (crease above 30°).
      this.parts.set(p.name, toCreasedNormals(g, Math.PI / 6));
    });

    // Assemblies first, each instance at its world placement.
    const used = new Set();
    let offsetY = 0;
    for (const asm of data.assemblies || []) {
      const group = new THREE.Group();
      group.position.y = offsetY;
      for (const inst of asm.instances) {
        const g = this.parts.get(inst.part);
        if (!g) continue;
        used.add(inst.part);
        const o = this.object(g, colors.get(inst.part), inst.part);
        o.matrixAutoUpdate = false;
        o.matrix.copy(Viewer.matrix(inst));
        group.add(o);
        this.instances.set(`${asm.name}/${inst.id}`, o);
      }
      this.root.add(group);
      const box = new THREE.Box3().setFromObject(group);
      if (!box.isEmpty()) offsetY = box.max.y + 30;
    }

    // Free parts in a row, resting on the grid.
    let x = 0;
    for (const [name, g] of this.parts) {
      if (used.has(name) || data.only_assemblies) continue;
      g.computeBoundingBox();
      const b = g.boundingBox;
      const o = this.object(g, colors.get(name), name);
      o.position.set(x - b.min.x, offsetY - (b.min.y + b.max.y) / 2, -b.min.z);
      this.root.add(o);
      x += b.max.x - b.min.x + 20;
    }
    this.world.add(this.root);
    this.frame();
    this.xr?.sceneChanged(data);
  }

  // Generative design: regions (domain, keep, avoid, fixed, load), then the
  // current shape, coloured by von Mises stress when it is known.
  setTopology(data, reframe) {
    this.picking = false;
    this.scanMesh = null;
    if (this.root) this.world.remove(this.root);
    this.root = new THREE.Group();
    const look = {
      keep: { color: 0x4fbf8f, opacity: 0.35 },
      avoid: { color: 0xe5677d, opacity: 0.25 },
      fixed: { color: 0x5b8def, opacity: 0.55 },
      load: { color: 0xf2a541, opacity: 0.55 },
    };
    const geometry = (mesh) => {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(mesh.positions, 3));
      g.setIndex(mesh.indices);
      return g;
    };
    const show = data.show_regions !== false;
    for (const r of data.regions || []) {
      const g = geometry(r.mesh);
      if (r.role === "domain") {
        g.computeBoundingBox();
        const helper = new THREE.Box3Helper(g.boundingBox, 0x8a919e);
        this.root.add(helper);
        continue;
      }
      if (!show) continue;
      const l = look[r.role] || look.keep;
      g.computeVertexNormals();
      this.root.add(
        new THREE.Mesh(
          g,
          new THREE.MeshStandardMaterial({
            color: l.color, transparent: true, opacity: l.opacity, depthWrite: false,
            side: THREE.DoubleSide,
          }),
        ),
      );
      if (r.role === "load" && r.force) {
        g.computeBoundingBox();
        const c = g.boundingBox.getCenter(new THREE.Vector3());
        const dir = new THREE.Vector3(...r.force);
        if (dir.length() > 0) {
          dir.normalize();
          const len = Math.max(15, g.boundingBox.getSize(new THREE.Vector3()).length() * 0.8);
          const start = c.clone().addScaledVector(dir, -len);
          this.root.add(new THREE.ArrowHelper(dir, start, len, 0xf2a541, len * 0.25, len * 0.12));
        }
      }
    }
    if (data.mesh && data.mesh.positions.length) {
      const g = geometry(data.mesh);
      let material;
      if (data.stress && data.stress.length) {
        const max = data.max_stress || Math.max(...data.stress) || 1;
        const colors = new Float32Array(data.stress.length * 3);
        const c = new THREE.Color();
        data.stress.forEach((s, i) => {
          const t = Math.min(1, s / max);
          c.setHSL((1 - t) * 0.66, 0.85, 0.5);
          colors.set([c.r, c.g, c.b], i * 3);
        });
        g.setAttribute("color", new THREE.BufferAttribute(colors, 3));
        material = new THREE.MeshStandardMaterial({ vertexColors: true, metalness: 0.05, roughness: 0.6 });
      } else {
        material = new THREE.MeshStandardMaterial({ color: 0xe8b7c4, metalness: 0.05, roughness: 0.6 });
      }
      g.computeVertexNormals();
      this.root.add(new THREE.Mesh(g, material));
    }
    this.world.add(this.root);
    if (reframe) this.frame();
    if (reframe) this.xr?.sceneChanged({});
  }

  // Joint values slid on screen, shown on the headset panel too. The studio sets
  // `onJoint(id, value)` to hear the joints moved in the headset.
  setJointValues(values) {
    this.xr?.setJointValues(values);
  }

  setPose(data) {
    for (const asm of data.assemblies || []) {
      for (const inst of asm.instances) {
        const o = this.instances.get(`${asm.name}/${inst.id}`);
        if (o) o.matrix.copy(Viewer.matrix(inst));
      }
    }
  }

  // Scan tab: the repaired scan, the mounting holes (red rings), the mount
  // point and its outward axis (blue arrow) and the zones to keep clear (amber
  // boxes). A click that does not drag calls `onPick(point, normal)` with the
  // point hit on the scan, in millimetres, and the face normal there.
  setScan(data) {
    if (this.root) this.world.remove(this.root);
    this.root = new THREE.Group();
    this.scanMesh = null;
    if (data.mesh && data.mesh.positions.length) {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(data.mesh.positions, 3));
      g.setIndex(data.mesh.indices);
      g.computeVertexNormals();
      this.scanMesh = new THREE.Mesh(
        g,
        new THREE.MeshStandardMaterial({ color: 0xc8ccd4, metalness: 0.05, roughness: 0.7 }),
      );
      this.scanMesh.userData.part = "scan";
      this.root.add(this.scanMesh);
    }
    for (const h of data.holes || []) {
      const ring = new THREE.Mesh(
        new THREE.TorusGeometry(Math.max(h.d / 2, 0.5), Math.max(h.d / 8, 0.25), 8, 32),
        new THREE.MeshBasicMaterial({ color: 0xe5677d, depthTest: false }),
      );
      ring.position.set(h.x, h.y, h.z);
      ring.renderOrder = 2;
      this.root.add(ring);
      const pin = new THREE.Mesh(
        new THREE.CylinderGeometry(h.d / 2, h.d / 2, 6, 16),
        new THREE.MeshBasicMaterial({ color: 0xe5677d, transparent: true, opacity: 0.45 }),
      );
      pin.rotation.x = Math.PI / 2;
      pin.position.set(h.x, h.y, h.z);
      this.root.add(pin);
    }
    for (const z of data.zones || []) {
      const box = new THREE.BoxGeometry(z.size[0], z.size[1], z.size[2]);
      const m = new THREE.Mesh(
        box,
        new THREE.MeshStandardMaterial({
          color: 0xf2a541, transparent: true, opacity: 0.28, depthWrite: false,
        }),
      );
      m.position.set(...z.center);
      this.root.add(m);
      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(box),
        new THREE.LineBasicMaterial({ color: 0xf2a541 }),
      );
      edges.position.set(...z.center);
      this.root.add(edges);
    }
    if (data.mount) {
      const [p, a] = data.mount;
      const dir = new THREE.Vector3(...a).normalize();
      const size = this.scanMesh
        ? new THREE.Box3().setFromObject(this.scanMesh).getSize(new THREE.Vector3()).length()
        : 50;
      const len = Math.max(10, size * 0.18);
      this.root.add(new THREE.ArrowHelper(dir, new THREE.Vector3(...p), len, 0x5b8def, len * 0.3, len * 0.15));
    }
    this.world.add(this.root);
    if (data.reframe !== false) this.frame();
    this.picking = !!data.picking;
    this.renderer.domElement.style.cursor = this.picking ? "crosshair" : "";
    if (!this.pickBound) {
      this.pickBound = true;
      const el = this.renderer.domElement;
      const ray = new THREE.Raycaster();
      let down = null;
      el.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; });
      el.addEventListener("pointerup", (e) => {
        if (!down || !this.picking || !this.scanMesh || !this.onPick) return;
        const moved = Math.hypot(e.clientX - down[0], e.clientY - down[1]);
        down = null;
        if (moved > 4) return; // a drag turns the view
        const r = el.getBoundingClientRect();
        const ndc = new THREE.Vector2(
          ((e.clientX - r.left) / r.width) * 2 - 1,
          -((e.clientY - r.top) / r.height) * 2 + 1,
        );
        ray.setFromCamera(ndc, this.camera);
        const hit = ray.intersectObject(this.scanMesh, false)[0];
        if (!hit) return;
        const local = this.world.worldToLocal(hit.point.clone());
        const n = hit.face ? hit.face.normal.clone() : new THREE.Vector3(0, 0, 1);
        const round = (v) => Math.round(v * 100) / 100;
        this.onPick([local.x, local.y, local.z].map(round), [n.x, n.y, n.z].map(round));
      });
    }
  }

  // Bounding box of the model in millimetres, whatever `world` is doing.
  modelBox() {
    const box = new THREE.Box3();
    if (!this.root) return box;
    const saved = this.world.matrix.clone();
    this.world.position.set(0, 0, 0);
    this.world.quaternion.identity();
    this.world.scale.setScalar(1);
    this.world.updateMatrixWorld(true);
    box.setFromObject(this.root);
    saved.decompose(this.world.position, this.world.quaternion, this.world.scale);
    this.world.updateMatrixWorld(true);
    return box;
  }

  frame() {
    if (this.renderer.xr.isPresenting) return this.xr.place();
    const box = this.modelBox();
    if (box.isEmpty()) return;
    const centre = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3()).length() || 50;
    this.controls.target.copy(centre);
    this.camera.position.copy(centre).add(new THREE.Vector3(0.8, -1.1, 0.8).multiplyScalar(size));
    this.camera.near = size / 1000;
    this.camera.far = size * 100;
    this.camera.updateProjectionMatrix();
  }
}

// ---------------------------------------------------------------------------
// Headset mode (WebXR). The same scene, seen in a VR headset or over the room
// (passthrough). The model is a table-top mock-up by default, or life size;
// it is grabbed with the grip or the trigger (a pinch with bare hands), turned
// and scaled with both hands or the thumbstick. A floating panel shows the
// part being pointed at and one slider per joint, as on screen.
// ---------------------------------------------------------------------------

const MOCKUP_SIZE_M = 0.45; // the mock-up's diagonal, in metres
const Y_AXIS = new THREE.Vector3(0, 1, 0);
const controllerModels = new XRControllerModelFactory();
const handModels = new XRHandModelFactory();

function jointsOf(data) {
  const out = [];
  for (const asm of data.assemblies || []) {
    for (const j of asm.joints || []) {
      // A coupled joint (gear, rack) moves with its leader: no slider.
      if (typeof j.follows === "string") continue;
      if (typeof j.lower_si !== "number" || typeof j.upper_si !== "number") continue;
      const unit = j.unit || "";
      const k = unit === "deg" ? 180 / Math.PI : 1000;
      out.push({ id: j.id, unit, min: j.lower_si * k, max: j.upper_si * k });
    }
  }
  return out;
}

class XrMode {
  constructor(viewer) {
    this.v = viewer;
    this.session = null;
    this.lifeSize = false;
    this.joints = [];
    this.values = new Map(); // joint id -> value in its display unit
    this.hoverName = null;
    this.hovered = null;
    this.pending = new Map(); // joint id -> time of the last send
    this.v.renderer.xr.setReferenceSpaceType("local-floor");

    const scene = this.v.scene;
    // A floor in metres, so that the headset view is not a void (VR only).
    this.floor = new THREE.GridHelper(8, 16, 0x4a515e, 0x2c3038);
    this.floor.visible = false;
    scene.add(this.floor);
    this.pivot = new THREE.Object3D(); // two-handed grab
    scene.add(this.pivot);
    this.panel = new XrPanel(this);
    this.panel.mesh.visible = false;
    scene.add(this.panel.mesh);
    this.hands = [0, 1].map((i) => this.makeHand(i));
    this.raycaster = new THREE.Raycaster();
  }

  // --- Enter buttons, over the 3D view --------------------------------------

  addButtons(el) {
    if (!this.buttons) {
      this.buttons = document.createElement("div");
      this.buttons.className = "xr-buttons";
      this.check();
    }
    el.appendChild(this.buttons);
  }

  async check() {
    const add = (label, title, onclick) => {
      const b = document.createElement("button");
      b.textContent = label;
      b.title = title;
      if (onclick) b.onclick = onclick;
      else b.disabled = true;
      this.buttons.appendChild(b);
      return b;
    };
    const headset = /OculusBrowser|Quest|Pico|Wolvic|VisionOS/i.test(navigator.userAgent);
    if (!window.isSecureContext) {
      // WebXR exists only on https:// or http://localhost pages.
      if (headset) {
        add("VR indisponible", "Le casque n'autorise la VR que sur une page https:// ou http://localhost. " +
          "Voir « Utiliser un casque VR » dans le README.");
      }
      return;
    }
    if (!navigator.xr) return;
    const [vr, ar] = await Promise.all(
      ["immersive-vr", "immersive-ar"].map((m) => navigator.xr.isSessionSupported(m).catch(() => false)),
    );
    if (vr) add("Casque VR", "Voir le modèle dans le casque", () => this.start("immersive-vr"));
    if (ar) add("Passthrough", "Voir le modèle posé dans la pièce (réalité mixte)", () => this.start("immersive-ar"));
  }

  async start(mode) {
    if (this.session) return;
    const session = await navigator.xr.requestSession(mode, {
      optionalFeatures: ["local-floor", "bounded-floor", "hand-tracking"],
    });
    const v = this.v;
    this.session = session;
    this.saved = {
      background: v.scene.background,
      camera: v.camera.matrix.clone(),
      target: v.controls.target.clone(),
    };
    if (mode === "immersive-ar") v.scene.background = null;
    this.floor.visible = mode === "immersive-vr";
    this.panel.mesh.visible = true;
    this.needPlace = true;
    session.addEventListener("end", () => this.stop());
    await v.renderer.xr.setSession(session);
  }

  stop() {
    const v = this.v;
    for (const h of this.hands) h.grabbing = h.selecting = false;
    this.setHover(null);
    v.scene.attach(v.world);
    v.world.position.set(0, 0, 0);
    v.world.quaternion.identity();
    v.world.scale.setScalar(1);
    v.scene.background = this.saved.background;
    this.saved.camera.decompose(v.camera.position, v.camera.quaternion, v.camera.scale);
    v.controls.target.copy(this.saved.target);
    this.floor.visible = false;
    this.panel.mesh.visible = false;
    this.session = null;
    v.resize();
  }

  // --- Placement -------------------------------------------------------------

  head() {
    const cam = this.v.renderer.xr.getCamera();
    const pos = new THREE.Vector3().setFromMatrixPosition(cam.matrixWorld);
    const dir = new THREE.Vector3(0, 0, -1).transformDirection(cam.matrixWorld);
    dir.y = 0;
    if (dir.lengthSq() < 1e-6) dir.set(0, 0, -1);
    dir.normalize();
    if (pos.y < 0.5) pos.y = 1.6; // no pose yet
    return { pos, dir };
  }

  // Put the model in front of the user, at hand height, and the panel to its left.
  place() {
    const v = this.v;
    const { pos, dir } = this.head();
    const box = v.modelBox();
    const centre = box.isEmpty() ? new THREE.Vector3() : box.getCenter(new THREE.Vector3());
    const size = box.isEmpty() ? 100 : box.getSize(new THREE.Vector3()).length() || 100;
    const s = this.lifeSize ? 0.001 : MOCKUP_SIZE_M / size;
    const distance = Math.max(0.6, size * s * 0.9);
    const target = pos.clone().addScaledVector(dir, distance);
    target.y = pos.y - 0.3;
    const yaw = Math.atan2(-dir.x, -dir.z);
    v.scene.attach(v.world);
    // Z up (CAD) to Y up (WebXR), then face the user.
    v.world.quaternion
      .setFromAxisAngle(Y_AXIS, yaw)
      .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), -Math.PI / 2));
    v.world.scale.setScalar(s);
    v.world.position.copy(target).sub(centre.clone().applyQuaternion(v.world.quaternion).multiplyScalar(s));
    v.world.updateMatrixWorld(true);

    const right = new THREE.Vector3().crossVectors(dir, Y_AXIS).normalize();
    this.panel.mesh.position.copy(pos).addScaledVector(dir, 0.55).addScaledVector(right, -0.42);
    this.panel.mesh.position.y = pos.y - 0.15;
    this.panel.mesh.lookAt(pos);
    this.needPlace = false;
    this.panel.draw();
  }

  toggleScale() {
    this.lifeSize = !this.lifeSize;
    this.place();
  }

  sceneChanged(data) {
    this.joints = jointsOf(data);
    this.values = new Map();
    if (this.session) this.place();
    this.panel.draw();
  }

  // Values typed or slid on screen, so that the panel agrees with them.
  setJointValues(values) {
    for (const [id, text] of Object.entries(values || {})) {
      const x = parseFloat(text);
      if (Number.isFinite(x)) this.values.set(id, x);
    }
    this.panel.draw();
  }

  setJoint(joint, value, final) {
    const x = Math.min(joint.max, Math.max(joint.min, value));
    this.values.set(joint.id, x);
    this.panel.draw();
    // The studio solves the pose: at most ~8 requests a second, and the last one.
    const now = performance.now();
    if (!final && now - (this.pending.get(joint.id) || 0) < 120) return;
    this.pending.set(joint.id, now);
    const digits = joint.unit === "deg" ? 1 : 2;
    this.v.onJoint?.(joint.id, `${x.toFixed(digits)}${joint.unit}`);
  }

  // --- Hands and controllers ---------------------------------------------------

  makeHand(i) {
    const xr = this.v.renderer.xr;
    const ctrl = xr.getController(i);
    const grip = xr.getControllerGrip(i);
    grip.add(controllerModels.createControllerModel(grip));
    const hand = xr.getHand(i);
    hand.add(handModels.createHandModel(hand, "spheres"));
    const ray = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3(0, 0, -1)]),
      new THREE.LineBasicMaterial({ color: 0x9fc3ff, transparent: true, opacity: 0.8 }),
    );
    ray.scale.z = 3;
    ctrl.add(ray);
    const h = { ctrl, ray, source: null, grabbing: false, selecting: false, drag: null, buttons: [] };
    ctrl.addEventListener("connected", (e) => (h.source = e.data));
    ctrl.addEventListener("disconnected", () => {
      h.source = null;
      h.grabbing = h.selecting = false;
      h.drag = null;
      this.regrip();
    });
    // Trigger or pinch: press the panel if it is pointed at, else grab the model.
    ctrl.addEventListener("selectstart", () => this.selectStart(h));
    ctrl.addEventListener("selectend", () => this.selectEnd(h));
    ctrl.addEventListener("squeezestart", () => this.grab(h, true));
    ctrl.addEventListener("squeezeend", () => this.grab(h, false));
    this.v.scene.add(ctrl, grip, hand);
    return h;
  }

  pointAt(h) {
    this.raycaster.setFromXRController(h.ctrl);
    const onPanel = this.raycaster.intersectObject(this.panel.mesh, false)[0];
    if (onPanel) return { panel: onPanel };
    const meshes = [];
    this.v.root?.traverse((o) => o.isMesh && o.userData.part && o.visible && meshes.push(o));
    const onPart = this.raycaster.intersectObjects(meshes, false)[0];
    return onPart ? { part: onPart } : {};
  }

  selectStart(h) {
    const hit = this.pointAt(h);
    if (hit.panel) {
      h.selecting = true;
      h.drag = this.panel.press(hit.panel.uv);
      return;
    }
    this.grab(h, true);
  }

  selectEnd(h) {
    if (h.selecting) {
      if (h.drag) {
        const hit = this.pointAt(h);
        if (hit.panel) this.panel.drag(h.drag, hit.panel.uv, true);
        else this.setJoint(h.drag, this.values.get(h.drag.id) || 0, true);
      }
      h.selecting = false;
      h.drag = null;
      return;
    }
    this.grab(h, false);
  }

  grab(h, on) {
    h.grabbing = on;
    this.regrip();
  }

  // One hand carries the model; two hands move, turn (about the vertical) and scale it.
  regrip() {
    const { scene, world } = this.v;
    scene.attach(world);
    const active = this.hands.filter((h) => h.grabbing);
    if (active.length === 1) {
      active[0].ctrl.attach(world);
    } else if (active.length >= 2) {
      this.two = active.slice(0, 2);
      const [a, b] = this.two.map((h) => h.ctrl.getWorldPosition(new THREE.Vector3()));
      this.twoDistance = Math.max(0.01, a.distanceTo(b));
      this.movePivot(a, b, 1);
      this.pivot.attach(world);
    }
  }

  movePivot(a, b, scale) {
    this.pivot.position.copy(a).add(b).multiplyScalar(0.5);
    this.pivot.rotation.set(0, Math.atan2(-(b.z - a.z), b.x - a.x), 0);
    this.pivot.scale.setScalar(scale);
    this.pivot.updateMatrixWorld(true);
  }

  setHover(mesh) {
    if (this.hovered === mesh) return;
    this.hovered?.material.emissive.setHex(0x000000);
    this.hovered = mesh;
    mesh?.material.emissive.setHex(0x2a3550);
    const name = mesh ? mesh.userData.part.replace("__apercu", " (aperçu)") : null;
    if (name !== this.hoverName) {
      this.hoverName = name;
      this.panel.draw();
    }
  }

  update(frame) {
    if (this.needPlace && frame) this.place();
    const now = performance.now();
    const dt = Math.min(0.05, (now - (this.lastTime || now)) / 1000);
    this.lastTime = now;
    const { world, scene } = this.v;

    if (this.hands.filter((h) => h.grabbing).length >= 2 && world.parent === this.pivot) {
      const [a, b] = this.two.map((h) => h.ctrl.getWorldPosition(new THREE.Vector3()));
      this.movePivot(a, b, a.distanceTo(b) / this.twoDistance);
    }

    let hoverMesh = null;
    let panelHover = null;
    for (const h of this.hands) {
      if (!h.source) continue;
      const hit = this.pointAt(h);
      const d = hit.panel?.distance ?? hit.part?.distance ?? 3;
      h.ray.scale.z = d;
      if (hit.panel) panelHover = hit.panel.uv;
      if (hit.part && !hoverMesh) hoverMesh = hit.part.object;
      if (h.drag && hit.panel) this.panel.drag(h.drag, hit.panel.uv, false);

      const pad = h.source.gamepad;
      if (!pad) continue;
      // A / X: life size or mock-up. B / Y: put the model back in front.
      const pressed = pad.buttons.map((b) => b.pressed);
      if (pressed[4] && !h.buttons[4]) this.toggleScale();
      if (pressed[5] && !h.buttons[5]) this.place();
      h.buttons = pressed;
      // Thumbstick: left/right turns the model, up/down scales it.
      const [x, y] = [pad.axes[2] || 0, pad.axes[3] || 0];
      if (world.parent === scene && (Math.abs(x) > 0.2 || Math.abs(y) > 0.2)) {
        const c = world.localToWorld(this.v.modelBox().getCenter(new THREE.Vector3()));
        if (Math.abs(x) > 0.2) {
          const q = new THREE.Quaternion().setFromAxisAngle(Y_AXIS, -x * dt * 1.6);
          world.position.sub(c).applyQuaternion(q).add(c);
          world.quaternion.premultiply(q);
        }
        if (Math.abs(y) > 0.2) {
          const f = Math.exp(-y * dt * 1.2);
          world.position.sub(c).multiplyScalar(f).add(c);
          world.scale.multiplyScalar(f);
        }
      }
    }
    this.setHover(hoverMesh);
    this.panel.hover(panelHover);
  }
}

// The floating panel: a canvas drawn in 2D, shown on a plane, clicked by ray.
class XrPanel {
  constructor(xr) {
    this.xr = xr;
    this.canvas = document.createElement("canvas");
    this.canvas.width = 1024;
    this.texture = new THREE.CanvasTexture(this.canvas);
    this.texture.colorSpace = THREE.SRGBColorSpace;
    this.mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(1, 1),
      new THREE.MeshBasicMaterial({ map: this.texture, transparent: true, toneMapped: false }),
    );
    this.mesh.renderOrder = 10;
    this.targets = [];
    this.hoverAt = null;
    this.height = 0;
  }

  layout() {
    const rows = this.xr.joints.length;
    return { header: 170, buttons: 130, joints: rows ? 80 + rows * 100 : 0, footer: 150 };
  }

  draw() {
    const W = 1024;
    const L = this.layout();
    const H = L.header + L.buttons + L.joints + L.footer;
    if (H !== this.height) {
      this.height = H;
      this.canvas.height = H;
      const w = 0.5;
      this.mesh.geometry.dispose();
      this.mesh.geometry = new THREE.PlaneGeometry(w, (w * H) / W);
      this.texture.dispose();
      this.texture = new THREE.CanvasTexture(this.canvas);
      this.texture.colorSpace = THREE.SRGBColorSpace;
      this.mesh.material.map = this.texture;
    }
    const g = this.canvas.getContext("2d");
    const xr = this.xr;
    g.clearRect(0, 0, W, H);
    g.fillStyle = "rgba(24, 27, 33, 0.94)";
    round(g, 0, 0, W, H, 36);
    g.fill();
    this.targets = [];

    g.fillStyle = "#8a919e";
    g.font = "500 34px system-ui, sans-serif";
    g.fillText("PtahCAD Studio", 44, 62);
    const s = xr.v.world.scale.x;
    g.textAlign = "right";
    g.fillText(xr.lifeSize ? "Taille réelle" : `Maquette ×${(s * 1000).toFixed(s * 1000 < 10 ? 1 : 0)}`, W - 44, 62);
    g.textAlign = "left";
    g.fillStyle = xr.hoverName ? "#ffffff" : "#8a919e";
    g.font = `${xr.hoverName ? 600 : 400} 46px system-ui, sans-serif`;
    g.fillText(xr.hoverName || "Pointez une pièce", 44, 130, W - 88);

    let y = L.header;
    const buttons = [
      { id: "scale", label: xr.lifeSize ? "Maquette" : "Taille réelle" },
      { id: "center", label: "Recentrer" },
      { id: "exit", label: "Quitter" },
    ];
    const bw = (W - 88 - 2 * 24) / 3;
    buttons.forEach((b, i) => {
      const r = { x: 44 + i * (bw + 24), y, w: bw, h: 96 };
      const hot = this.isHover(r);
      g.fillStyle = b.id === "exit" ? (hot ? "#a94a5a" : "#7a3442") : hot ? "#4a77d0" : "#323844";
      round(g, r.x, r.y, r.w, r.h, 20);
      g.fill();
      g.fillStyle = "#ffffff";
      g.font = "500 38px system-ui, sans-serif";
      g.textAlign = "center";
      g.fillText(b.label, r.x + r.w / 2, r.y + 62);
      g.textAlign = "left";
      this.targets.push({ kind: "button", id: b.id, ...r });
    });
    y += L.buttons;

    if (xr.joints.length) {
      g.fillStyle = "#c9ced8";
      g.font = "600 38px system-ui, sans-serif";
      g.fillText("Liaisons", 44, y + 50);
      y += 80;
      for (const j of xr.joints) {
        const value = xr.values.get(j.id) ?? 0;
        g.fillStyle = "#e4e7ec";
        g.font = "400 34px system-ui, sans-serif";
        g.fillText(j.id, 44, y + 44, 260);
        const r = { x: 330, y: y + 14, w: 470, h: 44 };
        const t = j.max > j.min ? (value - j.min) / (j.max - j.min) : 0;
        g.fillStyle = "#323844";
        round(g, r.x, r.y + 14, r.w, 16, 8);
        g.fill();
        g.fillStyle = "#5b8def";
        round(g, r.x, r.y + 14, r.w * t, 16, 8);
        g.fill();
        g.beginPath();
        g.arc(r.x + r.w * t, r.y + 22, this.isHover(r) ? 26 : 20, 0, Math.PI * 2);
        g.fillStyle = "#ffffff";
        g.fill();
        g.fillStyle = "#c9ced8";
        g.textAlign = "right";
        g.fillText(j.unit === "deg" ? `${value.toFixed(0)}°` : `${value.toFixed(1)} ${j.unit}`, W - 44, y + 44);
        g.textAlign = "left";
        this.targets.push({ kind: "joint", joint: j, x: r.x - 20, y: y, w: r.w + 40, h: 80, bar: r });
        y += 100;
      }
    }

    g.fillStyle = "#8a919e";
    g.font = "400 28px system-ui, sans-serif";
    const help = [
      "Gâchette, poignée ou pincement : saisir le modèle",
      "Deux mains : tourner et zoomer · Joystick : tourner, zoomer",
      "A / X : taille réelle ou maquette · B / Y : recentrer",
    ];
    help.forEach((line, i) => g.fillText(line, 44, y + 50 + i * 38, W - 88));
    this.texture.needsUpdate = true;
  }

  isHover(r) {
    const p = this.hoverAt;
    return p && p.x >= r.x && p.x <= r.x + r.w && p.y >= r.y && p.y <= r.y + r.h;
  }

  toPx(uv) {
    return { x: uv.x * this.canvas.width, y: (1 - uv.y) * this.canvas.height };
  }

  target(uv) {
    const p = this.toPx(uv);
    return this.targets.find((r) => p.x >= r.x && p.x <= r.x + r.w && p.y >= r.y && p.y <= r.y + r.h);
  }

  hover(uv) {
    const before = this.hoverKey;
    this.hoverAt = uv ? this.toPx(uv) : null;
    const t = uv ? this.target(uv) : null;
    this.hoverKey = t ? t.id || t.joint.id : null;
    if (before !== this.hoverKey) this.draw();
  }

  // A button acts at once; a joint slider is returned, to be dragged.
  press(uv) {
    const t = this.target(uv);
    if (!t) return null;
    if (t.kind === "button") {
      if (t.id === "scale") this.xr.toggleScale();
      if (t.id === "center") this.xr.place();
      if (t.id === "exit") this.xr.session?.end();
      return null;
    }
    this.drag(t.joint, uv, false);
    return t.joint;
  }

  drag(joint, uv, final) {
    const t = this.targets.find((r) => r.kind === "joint" && r.joint.id === joint.id);
    if (!t) return;
    const p = this.toPx(uv);
    const f = Math.min(1, Math.max(0, (p.x - t.bar.x) / t.bar.w));
    this.xr.setJoint(joint, joint.min + f * (joint.max - joint.min), final);
  }
}

function round(g, x, y, w, h, r) {
  r = Math.min(r, w / 2, h / 2);
  g.beginPath();
  g.roundRect(x, y, Math.max(0, w), h, r);
}

window.roboViewer = window.roboViewer || new Viewer();

