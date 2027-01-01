import * as THREE from "three";

/** A place on the screen from 0 to 1, from its top left corner. */
export interface ScreenPlace {
  x: number;
  y: number;
}

export interface DeviceScene {
  setRatio: (ratio: number) => void;
  /** Degrees between the two halves. 180 is flat, and null is a phone that does not fold now. */
  setAngle: (angle: number | null) => void;
  /** Puts a keyboard under the body, for a tablet that lies on its long side. */
  setKeyboard: (attached: boolean) => void;
  resize: (width: number, height: number) => void;
  /** Turns the body by the drag of a pointer, in pixels. */
  turn: (dx: number, dy: number) => void;
  /** Comes closer with a number above 0, and goes away with one below. */
  zoom: (step: number) => void;
  /** The front of the body, as at the start. */
  restore: () => void;
  /** The place on the screen under a pointer, with both numbers from 0 to 1 of the view. */
  hit: (x: number, y: number) => ScreenPlace | null;
  close: () => void;
}

const DEPTH = 0.09;
const EDGE = 0.05;
const TURN = 0.008;
/** How far the keyboard opens from the back of the screen, in degrees. */
const KEYBOARD_TILT = 20;
const KEY_ROWS = 5;
const KEYS_IN_ROW = 14;
const DISTANCE = 4.6;
/** The natural logarithm of the closest and the farthest view. */
const MOST_ZOOM = 1;
/** A screen that is wider than this, held upright, is a tablet. */
const TABLET_RATIO = 0.6;
const START = { x: -0.12, y: -0.45 };

function rounded(width: number, height: number, radius: number): THREE.Shape {
  const [x, y] = [width / 2, height / 2];
  const shape = new THREE.Shape();
  shape.moveTo(-x + radius, -y);
  shape.lineTo(x - radius, -y);
  shape.quadraticCurveTo(x, -y, x, -y + radius);
  shape.lineTo(x, y - radius);
  shape.quadraticCurveTo(x, y, x - radius, y);
  shape.lineTo(-x + radius, y);
  shape.quadraticCurveTo(-x, y, -x, y - radius);
  shape.lineTo(-x, -y + radius);
  shape.quadraticCurveTo(-x, -y, -x + radius, -y);
  return shape;
}

/**
 * The keys on the edge and the cameras on the back of a body that does not fold now.
 *
 * They are plain shapes for a phone or a tablet, and no copy of a real product.
 */
export function bodyDetails(width: number, height: number, shell: THREE.Material, dark: THREE.Material): THREE.Group {
  const [short, long] = [Math.min(width, height), Math.max(width, height)];
  const tablet = short / long > TABLET_RATIO;
  const group = new THREE.Group();
  const key = (side: -1 | 1, y: number, length: number) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(0.03, length, DEPTH * 0.4), shell);
    mesh.position.set(side * (short / 2 + 0.02), y, -DEPTH / 2);
    group.add(mesh);
  };
  key(1, long * 0.2, long * 0.1);
  key(-1, long * 0.24, long * 0.06);
  key(-1, long * 0.16, long * 0.06);

  const lenses = tablet ? 1 : 2;
  const size = short * (tablet ? 0.07 : 0.15);
  const [plateWidth, plateHeight] = [size * 1.5, size * 1.3 * lenses + size * 0.2];
  const plate = new THREE.Mesh(
    new THREE.ExtrudeGeometry(rounded(plateWidth, plateHeight, size * 0.4), { depth: 0.03, bevelEnabled: false }),
    shell,
  );
  const [x, top] = [short / 2 - plateWidth / 2 - short * 0.07, long / 2 - short * 0.07];
  const back = -DEPTH - 0.015;
  plate.position.set(x, top - plateHeight / 2, back - 0.03);
  group.add(plate);
  for (let i = 0; i < lenses; i++) {
    const lens = new THREE.Mesh(new THREE.CylinderGeometry(size / 2, size / 2, 0.03, 32), dark);
    lens.rotation.x = Math.PI / 2;
    lens.position.set(x, top - size * (0.75 + 1.3 * i), back - 0.045);
    group.add(lens);
  }
  // On its long side, the whole body lies turned.
  if (width > height) group.rotation.z = Math.PI / 2;
  return group;
}

/** The side of a fold hinge that a half is on. A whole body has no side. */
type Side = -1 | 0 | 1;

/**
 * Draws a plain phone body with the live picture on it.
 *
 * The body is made here from its measure. It is no copy of a real product.
 */
export function createDeviceScene(canvas: HTMLCanvasElement, picture: HTMLCanvasElement): DeviceScene {
  const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 50);
  const light = new THREE.DirectionalLight(0xffffff, 2.5);
  light.position.set(-2, 3, 5);
  scene.add(light, new THREE.AmbientLight(0xffffff, 1.4));
  const body = new THREE.Group();
  scene.add(body);
  const shell = new THREE.MeshStandardMaterial({ color: 0x3a3a3f, roughness: 0.45, metalness: 0.6 });
  const keys = new THREE.MeshStandardMaterial({ color: 0x17171a, roughness: 0.8 });
  let texture = new THREE.CanvasTexture(picture);
  const face = new THREE.MeshBasicMaterial();
  const applyTexture = () => {
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.generateMipmaps = false;
    texture.minFilter = THREE.LinearFilter;
    face.map = texture;
    face.needsUpdate = true;
  };
  applyTexture();

  let screens: THREE.Mesh[] = [];
  let ratio = 0.5;
  let angle: number | null = null;
  let keyboard = false;
  let pictureSize = "";

  const half = (width: number, height: number, side: Side) => {
    const group = new THREE.Group();
    const radius = Math.min(width, height) * 0.08;
    const solid = new THREE.ExtrudeGeometry(rounded(width, height, radius), {
      depth: DEPTH,
      bevelEnabled: true,
      bevelSize: 0.015,
      bevelThickness: 0.015,
      bevelSegments: 3,
    });
    solid.translate(0, 0, -DEPTH);
    group.add(new THREE.Mesh(solid, shell));
    const [w, h] = [width - EDGE * 2, height - EDGE * 2];
    const glass = new THREE.ShapeGeometry(rounded(w, h, Math.max(0.01, radius - EDGE / 2)));
    const at = glass.getAttribute("position");
    const uv = glass.getAttribute("uv");
    for (let i = 0; i < at.count; i++) {
      const u = at.getX(i) / w + 0.5;
      uv.setXY(i, side === 0 ? u : u / 2 + (side === 1 ? 0.5 : 0), at.getY(i) / h + 0.5);
    }
    const screen = new THREE.Mesh(glass, face);
    screen.position.z = 0.02;
    group.add(screen);
    screens.push(screen);
    return group;
  };

  /** A deck with keys and a touch surface. Its back edge is at the bottom of the body. */
  const deck = (width: number, height: number) => {
    const group = new THREE.Group();
    const depth = height * 0.85;
    const base = new THREE.Mesh(new THREE.BoxGeometry(width, 0.05, depth), shell);
    base.position.z = depth / 2;
    const [column, row] = [(width * 0.92) / KEYS_IN_ROW, (depth * 0.5) / KEY_ROWS];
    const all = new THREE.InstancedMesh(
      new THREE.BoxGeometry(column * 0.86, 0.02, row * 0.84),
      keys,
      KEY_ROWS * KEYS_IN_ROW,
    );
    const at = new THREE.Matrix4();
    for (let i = 0; i < all.count; i++) {
      const x = ((i % KEYS_IN_ROW) - (KEYS_IN_ROW - 1) / 2) * column;
      const z = depth * 0.1 + (Math.floor(i / KEYS_IN_ROW) + 0.5) * row;
      all.setMatrixAt(i, at.makeTranslation(x, 0.035, z));
    }
    const pad = new THREE.Mesh(new THREE.BoxGeometry(width * 0.4, 0.01, depth * 0.3), keys);
    pad.position.set(0, 0.03, depth * 0.81);
    group.add(base, all, pad);
    group.position.set(0, -height / 2 - 0.04, -DEPTH);
    group.rotation.x = THREE.MathUtils.degToRad(KEYBOARD_TILT);
    return group;
  };

  const clear = () => {
    for (const part of [...body.children]) {
      part.traverse((item) => {
        if (item instanceof THREE.Mesh) item.geometry.dispose();
      });
      body.remove(part);
    }
    screens = [];
  };

  const build = () => {
    clear();
    const height = ratio > 1 ? 2 / ratio : 2;
    const width = height * ratio;
    if (angle === null || angle <= 0 || angle >= 180) {
      body.add(half(width, height, 0), bodyDetails(width, height, shell, keys));
      if (keyboard && ratio > 1) body.add(deck(width, height));
      return;
    }
    const bend = THREE.MathUtils.degToRad((180 - angle) / 2);
    for (const side of [-1, 1] as const) {
      const hinge = new THREE.Group();
      const part = half(width / 2, height, side);
      part.position.x = (side * width) / 4;
      hinge.add(part);
      hinge.rotation.y = -side * bend;
      body.add(hinge);
    }
  };

  let zoom = 0;
  // A narrow pane needs more distance to show the whole width.
  const place = () => void (camera.position.z = (DISTANCE * Math.max(1, 0.75 / camera.aspect)) / Math.exp(zoom));
  const restore = () => {
    body.rotation.set(START.x, START.y, 0);
    zoom = 0;
    place();
  };
  build();
  restore();

  let frame = 0;
  const draw = () => {
    frame = requestAnimationFrame(draw);
    const size = `${picture.width}x${picture.height}`;
    // A texture keeps its first size on the graphics card.
    if (size !== pictureSize) {
      pictureSize = size;
      texture.dispose();
      texture = new THREE.CanvasTexture(picture);
      applyTexture();
    }
    texture.needsUpdate = true;
    renderer.render(scene, camera);
  };
  frame = requestAnimationFrame(draw);

  const ray = new THREE.Raycaster();
  return {
    setRatio(next) {
      if (next === ratio) return;
      ratio = next;
      build();
    },
    setAngle(next) {
      if (next === angle) return;
      angle = next;
      build();
    },
    setKeyboard(next) {
      if (next === keyboard) return;
      keyboard = next;
      build();
    },
    resize(width, height) {
      if (width === 0 || height === 0) return;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      place();
      camera.updateProjectionMatrix();
    },
    turn(dx, dy) {
      body.rotation.y += dx * TURN;
      body.rotation.x = THREE.MathUtils.clamp(body.rotation.x + dy * TURN, -1.4, 1.4);
    },
    zoom(step) {
      zoom = THREE.MathUtils.clamp(zoom + step, -MOST_ZOOM, MOST_ZOOM);
      place();
    },
    restore,
    hit(x, y) {
      ray.setFromCamera(new THREE.Vector2(x * 2 - 1, 1 - y * 2), camera);
      const first = ray.intersectObjects(body.children, true)[0];
      // The back of the body can be in front of the screen.
      if (!first?.uv || !screens.includes(first.object as THREE.Mesh)) return null;
      return { x: first.uv.x, y: 1 - first.uv.y };
    },
    close() {
      cancelAnimationFrame(frame);
      clear();
      texture.dispose();
      face.dispose();
      shell.dispose();
      keys.dispose();
      renderer.dispose();
    },
  };
}
