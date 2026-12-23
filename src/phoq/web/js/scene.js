// Renderer, camera, lights, room, the optical tables and their instrument shelves.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { TABLE, TABLES, GRID, SHELF, setTableDims, rowSpan } from './util.js';
import { makeBreadboardTexture, makeNameplate } from './textures.js';

export const HOME_VIEW = { pos: new THREE.Vector3(0, 122, 176), target: new THREE.Vector3(0, 9, -6) };
const BASE = { w: 150, d: 90 };   // the table size HOME_VIEW was framed for
// The image export: the home view of a window of this aspect, trimmed to the setup with a margin
// (a fraction of the setup's longer side) and `px` on the image's longer side: 300 dpi at 25 cm,
// more than a journal page is wide.
const FIGURE = { aspect: 16 / 9, margin: 0.02, px: 3000 };

/**
 * Near plane [cm] for a camera this far from what it looks at. The depth buffer stores depth in
 * steps that grow with the square of the distance divided by the near plane. With the near plane
 * at 1 cm, surfaces 0.1 mm apart (a tabletop and the table's skin, a label and its part) share a
 * step from a few meters away and flicker through each other. At 1/50 of the distance the steps
 * are fine enough, and nothing in view is that close to the camera.
 */
const nearPlane = (distance) => Math.max(1, distance / 50);

export function createScene(container) {
  // alpha: the image export draws on nothing; the lab's own background is opaque
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.setSize(container.clientWidth, container.clientHeight);
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.domElement.className = 'three';
  renderer.domElement.tabIndex = 0;
  container.prepend(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x06080c);
  scene.fog = new THREE.Fog(0x06080c, 320, 720);
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environmentIntensity = 0.42;

  const camera = new THREE.PerspectiveCamera(40, container.clientWidth / container.clientHeight, 1, 2500);
  camera.position.copy(HOME_VIEW.pos);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.copy(HOME_VIEW.target);
  controls.enableDamping = true;
  controls.dampingFactor = 0.09;
  controls.screenSpacePanning = false;
  controls.maxPolarAngle = Math.PI * 0.46;
  controls.minDistance = 20;
  controls.maxDistance = 420;
  controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };

  const { key, accents } = addLights(scene);
  const { wall, room } = addRoom(scene);
  const boardTex = makeBreadboardTexture(renderer);
  let built = [];      // the tables
  let shelves = [];    // the shelf behind each table
  let home = { s: 1, sc: 1 };

  /** Rebuild the tables and shelves at a new size and fit the camera, shadows and fog to the row. */
  function setTableSize(w, d) {
    const dims = setTableDims(w, d);
    for (const g of built) { g.removeFromParent(); disposeGroup(g); }
    built = TABLES.map((t) => {
      const table = buildTable(boardTex, t.name);
      table.position.x = t.x;
      return table;
    });
    scene.add(...built);
    const row = rowSpan().width;
    const s = Math.max(TABLE.width / BASE.w, TABLE.depth / BASE.d);
    home = { s, sc: Math.max(s, 0.85) };   // small tables: keep the shelf in frame
    buildShelves();
    key.position.set(70 * s, 170 * Math.max(1, s * 0.8), 90 * s);
    Object.assign(key.shadow.camera, {
      left: -(row / 2 + 40), right: row / 2 + 40,
      top: TABLE.depth / 2 + 50, bottom: -(TABLE.depth / 2 + 50), far: 450 * Math.max(1, s),
    });
    key.shadow.camera.updateProjectionMatrix();
    // Accent lights stay outside the tables' footprint so they never glare on a breadboard.
    accents[0].position.set(-(row / 2 + 65), 60, -(TABLE.depth / 2 + 75));
    accents[1].position.set(row / 2 + 75, 40, -(TABLE.depth / 2 + 55));
    return dims;
  }

  /** Rebuild the shelf behind each table with its boards (the table's `boards`, as the shelf
   * layout left them) and fit the home view to the highest. */
  function buildShelves() {
    for (const g of shelves) { g.removeFromParent(); disposeGroup(g); }
    shelves = TABLES.map((t) => {
      const shelf = buildShelf(t.boards ?? [SHELF.lowerY, SHELF.y]);
      shelf.position.x = t.x;
      return shelf;
    });
    scene.add(...shelves);
    fitView();
  }

  /**
   * The home view of a viewport of this aspect: framed on one table, then backed off along the
   * same line of sight until the top of the highest shelf stays in view and, for a row of
   * tables, the whole row fits across. `k` is its distance, 1 for a standard table on its own.
   */
  function homeView(aspect) {
    const { s, sc } = home;
    const target = new THREE.Vector3(0, 9, -6 * sc);
    const back = new THREE.Vector3(0, 9 + 113 * sc, -6 + 182 * sc).sub(target);
    const row = rowSpan(), many = TABLES.length > 1;
    const ends = [row.xMin, row.xMax].flatMap((x) => [new THREE.Vector3(x, 0, TABLE.depth / 2), new THREE.Vector3(x, SHELF.y + 25, SHELF.z)]);
    const top = Math.max(...TABLES.map((t) => t.shelfTop ?? SHELF.y)) + 6;   // the tag over a wired output too
    const tops = [row.xMin, row.xMax].map((x) => new THREE.Vector3(x, top, SHELF.z));
    const cam = camera.clone();
    cam.aspect = aspect;
    cam.updateProjectionMatrix();
    const fits = () => {
      cam.position.copy(target).add(back);
      cam.lookAt(target);
      cam.updateMatrixWorld();
      return tops.every((e) => e.clone().project(cam).y < 0.92)
        && (!many || ends.every((e) => Math.abs(e.clone().project(cam).x) < 0.9));   // clear of the toolbox tab
    };
    let grow = 1;
    while (!fits() && grow < 8) { back.multiplyScalar(1.03); grow *= 1.03; }
    return { pos: target.clone().add(back), target, k: s * grow };
  }

  /** Point HOME_VIEW at the viewport's home view; the zoom-out limit, far plane and fog follow
   * its distance. */
  function fitView() {
    const { pos, target, k } = homeView(camera.aspect);
    HOME_VIEW.pos.copy(pos);
    HOME_VIEW.target.copy(target);
    // the back wall grows with a row, so a camera this far out never sees its edges
    const wide = TABLES.length > 1 ? Math.max(1, (rowSpan().width + 800) / 900) : 1;
    wall.scale.set(wide, Math.max(1, wide * 0.8), 1);
    wall.position.y = -(TABLE.thickness + TABLE.legHeight) + 160 * wall.scale.y;
    controls.maxDistance = 420 * k;
    camera.far = 2500 * Math.max(1, k);
    camera.updateProjectionMatrix();
    scene.fog.near = 320 * k;
    scene.fog.far = 720 * k;
  }
  setTableSize(TABLE.width, TABLE.depth);

  /** Fit the near plane to the camera's distance; called before each frame. */
  function fitDepth() {
    const near = nearPlane(controls.getDistance());
    if (Math.abs(near / camera.near - 1) < 0.02) return;   // a new projection only when it matters
    camera.near = near;
    camera.updateProjectionMatrix();
  }

  /**
   * The setup on its own, as a PNG for a document (a Blob): the home view of a 16:9 window,
   * whatever this one shows, without the tables, their shelves, the room and what `hide` lists.
   * The parties' names on the tables' fronts stay, below their stations. The background is
   * transparent and the image trimmed to the setup (see FIGURE).
   */
  function figure(hide = []) {
    const W = 1600, H = Math.round(W / FIGURE.aspect);   // the first look, to find the setup's outline
    const { pos, target } = homeView(FIGURE.aspect);
    const cam = camera.clone();
    cam.aspect = FIGURE.aspect;
    cam.position.copy(pos);
    cam.lookAt(target);
    cam.near = nearPlane(pos.distanceTo(target));
    const tables = built.flatMap((t) => t.children.filter((o) => o.name !== 'nameplate'));
    const hidden = [...tables, ...shelves, ...room, ...hide].filter((o) => o.visible);
    const size = renderer.getSize(new THREE.Vector2()), ratio = renderer.getPixelRatio();
    const clear = renderer.getClearColor(new THREE.Color()), clearAlpha = renderer.getClearAlpha();
    const { background } = scene, { near, far } = scene.fog;
    /** What `cam` sees, on a canvas of its own. */
    const shoot = (w, h) => {
      renderer.setSize(w, h, false);
      const gl = renderer.getContext();
      if (gl.drawingBufferWidth !== w || gl.drawingBufferHeight !== h) throw new Error(`this browser can't draw ${w} × ${h} px`);
      renderer.render(scene, cam);
      const c = document.createElement('canvas');
      c.width = w;
      c.height = h;
      c.getContext('2d', { willReadFrequently: true }).drawImage(renderer.domElement, 0, 0);
      return c;
    };
    let image;
    try {
      for (const o of hidden) o.visible = false;
      scene.background = null;
      Object.assign(scene.fog, { near: 1e5, far: 2e5 });   // beyond everything
      renderer.setClearColor(0x000000, 0);
      renderer.setPixelRatio(1);
      // the outline, in a frame wider than the view and widened until nothing touches its edges
      let box, cut = true;
      for (let wide = 1.3; cut && wide < 5; wide *= 1.3) {
        cam.fov = 2 * THREE.MathUtils.RAD2DEG * Math.atan(wide * Math.tan(camera.fov * THREE.MathUtils.DEG2RAD / 2));
        cam.updateProjectionMatrix();
        box = drawnBox(shoot(W, H));
        if (!box) throw new Error('the setup has nothing to draw');
        cut = box.x0 === 0 || box.y0 === 0 || box.x1 === W || box.y1 === H;
      }
      if (cut) throw new Error('the setup does not fit the image');
      const m = FIGURE.margin * Math.max(box.x1 - box.x0, box.y1 - box.y0);
      const x = box.x0 - m, y = box.y0 - m, w = box.x1 - box.x0 + 2 * m, h = box.y1 - box.y0 + 2 * m;
      const zoom = FIGURE.px / Math.max(w, h);
      cam.setViewOffset(W * zoom, H * zoom, x * zoom, y * zoom, Math.round(w * zoom), Math.round(h * zoom));
      image = shoot(Math.round(w * zoom), Math.round(h * zoom));
    } finally {
      for (const o of hidden) o.visible = true;
      scene.background = background;
      Object.assign(scene.fog, { near, far });
      renderer.setClearColor(clear, clearAlpha);
      renderer.setSize(size.x, size.y, false);    // before the ratio, or the figure's canvas doubles first
      renderer.setPixelRatio(ratio);
      renderer.render(scene, camera);             // the live view again, before the browser paints
    }
    return new Promise((done, fail) => {
      image.toBlob((b) => (b ? done(b) : fail(new Error('the browser could not write the PNG'))), 'image/png');
    });
  }

  return { renderer, scene, camera, controls, setTableSize, fitView, fitDepth, buildShelves, figure };
}

/** The part of a canvas that was drawn on [px], null when none was. */
function drawnBox(c) {
  const { width: w, height: h } = c;
  const { data } = c.getContext('2d').getImageData(0, 0, w, h);
  let x0 = w, y0 = h, x1 = 0, y1 = 0;
  for (let y = 0, i = 3; y < h; y++) {
    for (let x = 0; x < w; x++, i += 4) {
      if (data[i] < 8) continue;
      x0 = Math.min(x0, x); x1 = Math.max(x1, x + 1);
      y0 = Math.min(y0, y); y1 = Math.max(y1, y + 1);
    }
  }
  return x1 ? { x0, y0, x1, y1 } : null;
}

function disposeGroup(g) {
  g.traverse((o) => {
    if (!o.isMesh) return;
    o.geometry.dispose();
    o.material.map?.dispose();                     // a per-table clone of the breadboard texture
    o.material.dispose();
  });
}

function addLights(scene) {
  scene.add(new THREE.HemisphereLight(0x9fb8ff, 0x0b0d12, 0.55));

  const key = new THREE.DirectionalLight(0xffffff, 2.1);
  key.position.set(70, 170, 90);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  Object.assign(key.shadow.camera, { left: -115, right: 115, top: 95, bottom: -95, near: 20, far: 450 });
  key.shadow.bias = -0.0004;
  key.shadow.normalBias = 0.04;
  scene.add(key, key.target);

  const fill = new THREE.DirectionalLight(0x7aa7ff, 0.45);
  fill.position.set(-120, 80, -40);
  scene.add(fill);

  // Colored accent lights give the dark lab some depth.
  const cyan = new THREE.PointLight(0x22d3ee, 0.35, 0, 0);
  cyan.position.set(-140, 60, -120);
  const magenta = new THREE.PointLight(0xff3fb4, 0.22, 0, 0);
  magenta.position.set(150, 40, -100);
  scene.add(cyan, magenta);
  return { key, accents: [cyan, magenta] };
}

function addRoom(scene) {
  const floorY = -(TABLE.thickness + TABLE.legHeight);
  const floor = new THREE.Mesh(
    new THREE.PlaneGeometry(4000, 4000),
    new THREE.MeshStandardMaterial({ color: 0x0b0e13, roughness: 0.92, metalness: 0.0 }),
  );
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = floorY;
  floor.receiveShadow = true;
  scene.add(floor);

  const grid = new THREE.GridHelper(2400, 96, 0x1b2433, 0x121823);
  grid.position.y = floorY + 0.05;
  scene.add(grid);

  // Back wall panel with a faint lab-strip glow.
  const wall = new THREE.Mesh(
    new THREE.PlaneGeometry(900, 320),
    new THREE.MeshStandardMaterial({ color: 0x0a0d13, roughness: 0.95 }),
  );
  wall.position.set(0, floorY + 160, -230);
  scene.add(wall);
  const strip = new THREE.Mesh(new THREE.PlaneGeometry(700, 1.2), new THREE.MeshBasicMaterial({ color: 0x1fb6d1 }));
  strip.position.set(0, floorY + 230, -229.5);
  scene.add(strip);
  return { wall, room: [floor, grid, wall, strip] };
}

/** A table (built at x = 0), with its party's `name` on a plate on its front. */
function buildTable(boardTex, name = '') {
  const { width: W, depth: D, thickness: T, legHeight: L } = TABLE;
  const g = new THREE.Group();
  g.name = 'table';

  const tex = boardTex.clone();
  tex.repeat.set(W / GRID, D / GRID);
  tex.needsUpdate = true;
  const top = new THREE.Mesh(
    new THREE.PlaneGeometry(W, D),
    new THREE.MeshStandardMaterial({ map: tex, metalness: 0.55, roughness: 0.5 }),
  );
  top.rotation.x = -Math.PI / 2;
  top.receiveShadow = true;
  top.name = 'tabletop';
  g.add(top);

  const steel = new THREE.MeshStandardMaterial({ color: 0x3d434f, metalness: 0.8, roughness: 0.35 });
  const skin = new THREE.Mesh(new THREE.BoxGeometry(W + 0.6, 1.2, D + 0.6), steel);
  skin.position.y = -0.61;
  skin.receiveShadow = true;

  const body = new THREE.Mesh(
    new THREE.BoxGeometry(W, T - 1.2, D),
    new THREE.MeshStandardMaterial({ color: 0x15181f, metalness: 0.35, roughness: 0.65 }),
  );
  body.position.y = -1.2 - (T - 1.2) / 2;
  body.castShadow = true;

  // Thin accent line round the table edge.
  const trim = new THREE.Mesh(new THREE.BoxGeometry(W + 0.7, 0.25, D + 0.7), new THREE.MeshBasicMaterial({ color: 0x0e7490 }));
  trim.position.y = -3.2;
  g.add(skin, body, trim);
  if (name) {
    const { texture, aspect } = makeNameplate(name);
    const h = Math.min(13, (W - 8) / aspect);              // most of the front's height, a long name's less
    const plate = new THREE.Mesh(new THREE.PlaneGeometry(h * aspect, h),
      new THREE.MeshStandardMaterial({ map: texture, emissive: 0xffffff, emissiveMap: texture, emissiveIntensity: 0.32, roughness: 0.65, transparent: true }));
    plate.position.set(0, -3.4 - (T - 3.4) / 2, D / 2 + 0.2);   // on the front, below the accent line
    plate.name = 'nameplate';
    g.add(plate);
  }

  // Pneumatic isolator legs: more of them under long tables.
  const legMat = new THREE.MeshStandardMaterial({ color: 0x1d222b, metalness: 0.6, roughness: 0.4 });
  const ringMat = new THREE.MeshStandardMaterial({ color: 0x0f1218, metalness: 0.4, roughness: 0.6 });
  const legGeo = new THREE.CylinderGeometry(7, 8, L, 32);
  const ringGeo = new THREE.CylinderGeometry(8.6, 8.6, 3, 32);
  const perSide = W > 330 ? 4 : W > 200 ? 3 : 2;
  const inset = Math.min(13, W / 6);
  for (let i = 0; i < perSide; i++) {
    const x = -(W / 2 - inset) + (i * (W - 2 * inset)) / (perSide - 1);
    for (const sz of [-1, 1]) {
      const z = sz * (D / 2 - Math.min(12, D / 5));
      const leg = new THREE.Mesh(legGeo, legMat);
      leg.position.set(x, -T - L / 2, z);
      leg.castShadow = leg.receiveShadow = true;
      const ring = new THREE.Mesh(ringGeo, ringMat);
      ring.position.set(x, -T - 9, z);
      g.add(leg, ring);
    }
  }
  for (const sz of [-1, 1]) {
    const beam = new THREE.Mesh(new THREE.BoxGeometry(W - 2 * inset, 4, 4), legMat);
    beam.position.set(0, -T - L + 14, sz * (D / 2 - Math.min(12, D / 5)));
    g.add(beam);
  }
  return g;
}

/** The shelf behind a table (built at x = 0), its boards' tops at `boards`: the laptops and the
 * network switch on the lower board, the setup's oscilloscopes and counters on the one above,
 * and more boards above those when they need them. The posts stand at the boards' back edge, out
 * of the way of what sits on them, and reach 13 cm above the top board. */
function buildShelf(boards) {
  const { width: W } = TABLE;
  const z0 = SHELF.z;
  const g = new THREE.Group();
  g.name = 'shelf';
  const postMat = new THREE.MeshStandardMaterial({ color: 0x2a303b, metalness: 0.85, roughness: 0.3 });
  const posts = W > 330 ? 4 : W > 200 ? 3 : 2;
  const foot = -20, head = Math.max(...boards) + 13.2;
  for (let i = 0; i < posts; i++) {
    const post = new THREE.Mesh(new THREE.BoxGeometry(3, head - foot, 3), postMat);
    post.position.set(-(W / 2 - 2) + (i * (W - 4)) / (posts - 1), (head + foot) / 2, z0 - SHELF.depth / 2 + 1.5);
    post.castShadow = true;
    g.add(post);
  }
  const boardMat = new THREE.MeshStandardMaterial({ color: 0x1a1f28, metalness: 0.5, roughness: 0.5 });
  for (const top of boards) {
    const board = new THREE.Mesh(new THREE.BoxGeometry(W, 1.6, SHELF.depth), boardMat);
    board.position.set(0, top - 0.8, z0);
    board.castShadow = board.receiveShadow = true;
    g.add(board);
  }
  return g;
}
