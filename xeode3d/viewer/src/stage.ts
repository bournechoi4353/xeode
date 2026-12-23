/** The 3D view: parts, camera, cutting, exploding, picking and measuring. Knows nothing about the server. */
import {
  AmbientLight, BackSide, Box3, BoxGeometry, BufferAttribute, BufferGeometry, CanvasTexture, Color, CylinderGeometry, DirectionalLight, EdgesGeometry,
  Euler, Group, Line, LineBasicMaterial, LineSegments, Matrix4, Mesh, MeshBasicMaterial, MeshStandardMaterial, NoToneMapping, Object3D, PerspectiveCamera,
  ConeGeometry, Plane, PlaneGeometry, PMREMGenerator, Quaternion, Raycaster, Scene, ShadowMaterial, SphereGeometry, SRGBColorSpace, Vector2, Vector3, WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { toCreasedNormals } from 'three/addons/utils/BufferGeometryUtils.js';
import type { MeshData, Shape, Skin, Vec, View } from './api';

Object3D.DEFAULT_UP.set(0, 0, 1); // before any camera is made: controls read it once

export type Axis = 'x' | 'y' | 'z';
export interface Hit { part: string; triangle?: number; point: Vec }
export interface Pin { id: number; part?: string; point: Vec; label: string; chosen: boolean }
export interface Tie { from: Vec; to: Vec; label: string; bad: boolean; a: string; b: string }
/** Faces of a part, to colour in. push: draw the force on each, given as a direction or as 1 for into the face and -1 for out of it. plain: draw only that. */
export interface Mark { part: string; runs: [number, number][]; colour: string; plain: boolean; push?: Vec | number }
interface Body {
  id: string; of: string; // the part that it is, or that it is a piece or a copy of
  colour: string; shine: number; mark: string; group: Group; solid: Mesh<BufferGeometry, MeshStandardMaterial>; inner: Mesh<BufferGeometry, MeshBasicMaterial>;
  edges: LineSegments<BufferGeometry, LineBasicMaterial>; data: MeshData; box: Box3; flash: number;
  crowd: number; // mm of edges for each mm2 of what one sees of the surface
}
interface Colours { ground: string; edge: string; grid: string; accent: string; bad: string; ink: string; floor: string; pale: string }

const VIEWS: Record<string, [Vec, Vec]> = {
  iso: [[1, -1.35, 0.95], [0, 0, 1]], front: [[0, -1, 0], [0, 0, 1]], right: [[1, 0, 0], [0, 0, 1]], top: [[0, 0, 1], [0, 1, 0]],
  back: [[0, 1, 0], [0, 0, 1]], left: [[-1, 0, 0], [0, 0, 1]], bottom: [[0, 0, -1], [0, 1, 0]],
};
const KEEP: Record<Axis, Vec> = { x: [-1, 0, 0], y: [0, 1, 0], z: [0, 0, -1] }; // the half that stays, away from the first view
const FLASH = 1100; // ms a changed part stays lit
const calm = matchMedia('(prefers-reduced-motion: reduce)');

/** From no stress to the most there is; picture.py has the same colours. */
export const HEAT: [number, string][] = [[0, '#dbe4ee'], [0.25, '#f6e08b'], [0.5, '#f3a043'], [0.75, '#d9552b'], [1, '#8f1a1c']];
const BENT = 0.1; // the share of its length by which a bent part is drawn off its place
const INK = 0.25; // the share of a surface that edges may cover before they fade
const SHADED = 1_500_000; // triangles; with more than that, drawing them twice for the shadows would take too long

const vec = (v: Vec): Vector3 => new Vector3(...v);
const plain = (v: Vector3): Vec => [v.x, v.y, v.z];

/** How close together the edges of something are. */
function crowded({ points, triangles, lines }: MeshData): number {
  let length = 0, area = 0;
  for (let i = 0; i < lines.length; i += 6) length += Math.hypot(lines[i + 3]! - lines[i]!, lines[i + 4]! - lines[i + 1]!, lines[i + 5]! - lines[i + 2]!);
  for (let i = 0; i < triangles.length; i += 3) {
    const a = triangles[i]! * 3, b = triangles[i + 1]! * 3, c = triangles[i + 2]! * 3;
    const ux = points[b]! - points[a]!, uy = points[b + 1]! - points[a + 1]!, uz = points[b + 2]! - points[a + 2]!;
    const vx = points[c]! - points[a]!, vy = points[c + 1]! - points[a + 1]!, vz = points[c + 2]! - points[a + 2]!;
    area += Math.hypot(uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx) / 2;
  }
  return area ? length / (area / 4) : 0; // a quarter of a surface is in view, on average
}

/** Which face a triangle belongs to: `faces` holds each face's first triangle. */
export function faceOf(faces: Uint32Array, triangle: number): number {
  let low = 0, high = faces.length - 1;
  while (low < high - 1) {
    const middle = (low + high) >> 1;
    if (faces[middle]! <= triangle) low = middle; else high = middle;
  }
  while (low + 1 < faces.length - 1 && faces[low + 1]! <= triangle) low += 1; // faces without triangles
  return low;
}

export class Stage {
  readonly camera = new PerspectiveCamera(28, 1, 0.1, 10_000);
  onPick: (hit: Hit | null, more: boolean) => void = () => {};
  onHover: (part: string | null, x: number, y: number) => void = () => {};
  onPin: (id: number) => void = () => {};
  onMoved: () => void = () => {};
  onMeasured: (text: string) => void = () => {};
  /** In a scene, whether the mouse may pull this part. */
  pulls: (part: string) => boolean = () => false;
  /** The mouse pulls a point of a part, as it is in the model, to a place. */
  onPull: (part: string, point: Vec, to: Vec) => void = () => {};
  onLetGo: () => void = () => {};

  private readonly renderer: WebGLRenderer;
  private readonly controls: OrbitControls;
  private readonly scene = new Scene();
  private readonly bodies = new Map<string, Body>();
  private readonly rough = new Group(); // sketches and parts of a build that still runs
  private readonly grid = new LineSegments(new BufferGeometry(), new LineBasicMaterial({ transparent: true }));
  private readonly ruler = new Line(new BufferGeometry(), new LineBasicMaterial({ depthTest: false, transparent: true }));
  private readonly ties = new LineSegments(new BufferGeometry(), new LineBasicMaterial({ depthTest: false, transparent: true, vertexColors: true }));
  private lit: Mesh<BufferGeometry, MeshBasicMaterial>[] = []; // chosen faces, each in the group of its part
  private marks: Mark[] = [];
  private marked: Object3D[] = [];
  private load: { part: string; skin: Skin; by: number; share: number; warm: Mesh<BufferGeometry, MeshStandardMaterial>; near: number; text: string; probe: number } | null = null;
  private readonly poses = new Map<string, { at: Vector3; turn: Quaternion }>(); // where joints or a scene have the parts
  private readonly floor = new Group(); // what a scene stands on, which catches the shadows
  private readonly lamp = new DirectionalLight(0xffffff, 0); // it only throws shadows
  private readonly rope = new Line(new BufferGeometry(), new LineBasicMaterial({ depthTest: false, transparent: true }));
  private pull: { part: string; point: Vec; to: Vector3; plane: Plane; on: boolean; text: string } | null = null;
  private readonly ray = new Raycaster();
  private readonly cut = new Plane();
  private readonly sun = new DirectionalLight(0xffffff, 1.15);
  private hiddenParts = new Set<string>();
  private pale = new Set<string>();
  private bed: [number, number] | null = null; // the plate of a printer, in mm
  private colours: Colours = { ground: '#121218', edge: '#0b0b10', grid: '#2a2a36', accent: '#8787f8', bad: '#ff6b6b', ink: '#dcdce6', floor: '#1e1e27', pale: '#4a4a57' };
  private cutting: { axis: Axis; at: number; flip: boolean } | null = null;
  private spread = 0;
  private queued = false;
  private touched = false; // the user has moved the camera, so leave it alone
  private glide: { from: Vector3; to: Vector3; aim: Vector3; aimTo: Vector3; up: Vector3; began: number } | null = null;
  private hoverAt: { x: number; y: number } | null = null;
  private mouse: { x: number; y: number } | null = null; // where it was last over the view
  private hovered: string | null = null;
  private measuring = false;
  private ends: Hit[] = [];
  private pins: Pin[] = [];
  private tied: Tie[] = [];
  private triangles = 0;

  constructor(private readonly canvas: HTMLCanvasElement, private readonly over: HTMLElement) {
    this.renderer = new WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: false });
    this.renderer.toneMapping = NoToneMapping;
    this.renderer.localClippingEnabled = true;
    const room = new PMREMGenerator(this.renderer);
    this.scene.environment = room.fromScene(new RoomEnvironment(), 0.04).texture;
    this.scene.environmentRotation = new Euler(Math.PI / 2, 0, 0); // that room stands on Y
    this.scene.environmentIntensity = 0.5;
    room.dispose();
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(100, -135, 95);
    this.sun.position.set(-0.5, 0.6, 1);
    this.camera.add(this.sun, this.sun.target);
    this.sun.target.position.set(0, 0, -1);
    this.ruler.renderOrder = this.ties.renderOrder = this.rope.renderOrder = 10;
    this.ruler.visible = this.ties.visible = this.rope.visible = this.floor.visible = false;
    const flat = new PlaneGeometry(1, 1), shade = new CanvasTexture(fading());
    this.floor.add(new Mesh(flat, new MeshBasicMaterial({ alphaMap: shade, transparent: true, depthWrite: false })), new Mesh(flat, new ShadowMaterial({ transparent: true, depthWrite: false })));
    this.floor.children.forEach((part, i) => { part.renderOrder = i - 3; part.receiveShadow = true; });
    this.lamp.castShadow = true;
    this.lamp.shadow.mapSize.set(2048, 2048);
    this.lamp.shadow.radius = 5;
    this.scene.add(this.camera, new AmbientLight(0xffffff, 0.3), this.grid, this.rough, this.ruler, this.ties, this.rope, this.floor, this.lamp, this.lamp.target);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = !calm.matches;
    this.controls.dampingFactor = 0.12;
    this.controls.zoomToCursor = true;
    this.controls.addEventListener('change', this.draw);
    this.controls.addEventListener('start', () => { this.touched = true; this.glide = null; });
    this.controls.addEventListener('end', () => this.onMoved());
    new ResizeObserver(() => this.resize()).observe(canvas.parentElement!);
    this.listen();
    this.resize();
  }

  // -- what is shown -------------------------------------------------------------

  setColours(colours: Colours): void {
    this.colours = colours;
    this.scene.background = new Color(colours.ground);
    this.grid.material.color.set(colours.grid);
    this.ruler.material.color.set(colours.accent);
    this.rope.material.color.set(colours.accent);
    const [floor, shadows] = this.floor.children as [Mesh<PlaneGeometry, MeshBasicMaterial>, Mesh<PlaneGeometry, ShadowMaterial>];
    floor.material.color.set(colours.floor);
    shadows.material.opacity = new Color(colours.ground).getHSL({ h: 0, s: 0, l: 0 }).l > 0.5 ? 0.16 : 0.45;
    for (const body of this.bodies.values()) this.paint(body);
    this.draw();
  }

  has(id: string, mark: string): boolean {
    return this.bodies.get(id)?.mark === mark;
  }

  /** The mesh of something that is shown. */
  dataOf(id: string): MeshData | undefined { return this.bodies.get(id)?.data; }

  /** Add or replace a part. shine: from 0 for plastic to 1 for polished metal. of: the part that this is a piece or a copy of. */
  put(id: string, mark: string, colour: string, data: MeshData, shine: number, of = id): void {
    const old = this.bodies.get(id);
    if (old) this.drop(old);
    const geometry = new BufferGeometry();
    geometry.setAttribute('position', new BufferAttribute(data.points, 3));
    geometry.setIndex(new BufferAttribute(data.triangles, 1));
    geometry.computeVertexNormals(); // points belong to one face each, so corners stay sharp
    geometry.computeBoundingBox();
    const solid = new Mesh(geometry, new MeshStandardMaterial({ polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
    // Seen through a cut, the back of the far surface looks like the solid inside.
    const inner = new Mesh(geometry, new MeshBasicMaterial({ side: BackSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
    const lines = new BufferGeometry();
    lines.setAttribute('position', new BufferAttribute(data.lines, 3));
    const edges = new LineSegments(lines, new LineBasicMaterial({ transparent: true, opacity: 0.75 }));
    const group = new Group();
    group.add(solid, inner, edges);
    solid.castShadow = true;
    solid.userData.part = inner.userData.part = id;
    const body: Body = { id, of, colour, shine, mark, group, solid, inner, edges, data, box: geometry.boundingBox!.clone(), flash: old ? performance.now() : 0, crowd: crowded(data) };
    this.bodies.set(id, body);
    this.scene.add(group);
    this.paint(body);
    this.changed();
  }

  /** Remove every part that isn't in the list. */
  only(ids: Set<string>): void {
    for (const body of [...this.bodies.values()]) if (!ids.has(body.id)) this.drop(body);
    this.changed();
  }

  remove(id: string): void {
    const body = this.bodies.get(id);
    if (body) this.drop(body);
    this.changed();
  }

  /** The size of something that is shown. */
  sizeOf(id: string): Vec | undefined {
    const box = this.bodies.get(id)?.box;
    return box && plain(box.getSize(new Vector3()));
  }

  /** Parts that are done while the build still runs, pieces of a file that is being read, or shapes from sketch.txt. They are
   *  see-through. What has the same key as before stays as it is. */
  setRough(shapes: { key: string; colour: string; data?: MeshData; shape?: Shape }[]): void {
    const keys = new Set(shapes.map((s) => s.key)), there = new Set<string>();
    for (const old of [...this.rough.children]) {
      if (keys.has(old.name)) { there.add(old.name); continue; }
      old.traverse((o) => { if (o instanceof Mesh || o instanceof LineSegments) { o.geometry.dispose(); (o.material as MeshBasicMaterial).dispose(); } });
      this.rough.remove(old);
    }
    for (const { key, colour, data, shape } of shapes) {
      if (there.has(key)) continue;
      const geometry = data ? new BufferGeometry() : solidOf(shape!);
      let outline: BufferGeometry;
      if (data) {
        geometry.setAttribute('position', new BufferAttribute(data.points, 3));
        geometry.setIndex(new BufferAttribute(data.triangles, 1));
        geometry.computeVertexNormals();
        outline = new BufferGeometry();
        outline.setAttribute('position', new BufferAttribute(data.lines, 3));
      } else outline = new EdgesGeometry(geometry, 25);
      const group = new Group();
      group.name = key;
      group.add(new Mesh(geometry, new MeshStandardMaterial({ color: colour, roughness: 0.8, transparent: true, opacity: data ? 0.8 : 0.42, depthWrite: Boolean(data) })),
        new LineSegments(outline, new LineBasicMaterial({ color: colour, transparent: true, opacity: 0.9 })));
      if (shape) group.applyMatrix4(placeOf(shape));
      this.rough.add(group);
    }
    this.changed();
  }

  private drop(body: Body): void {
    this.scene.remove(body.group);
    body.solid.geometry.dispose();
    body.edges.geometry.dispose();
    for (const m of [body.solid.material, body.inner.material, body.edges.material]) m.dispose();
    this.bodies.delete(body.id);
  }

  private changed(): void {
    this.triangles = [...this.bodies.values()].reduce((n, b) => n + b.data.triangles.length / 3, 0);
    this.arrange();
    this.lay();
    this.setMarks(this.marks);
    if (!this.touched) this.fit(this.bodies.size + this.rough.children.length > 0 && this.framed);
    this.draw();
  }

  private paint(body: Body): void {
    const pale = this.pale.has(body.id), colour = new Color(body.colour), solid = body.solid.material;
    if (pale) colour.lerp(new Color(this.colours.pale), 0.8);
    solid.color.copy(colour);
    solid.roughness = pale ? 0.85 : 0.62 - 0.3 * body.shine;
    solid.metalness = pale ? 0 : 0.85 * body.shine;
    body.inner.material.color.copy(colour).multiplyScalar(0.55);
    this.outline(body);
    const planes = this.cutting ? [this.cut] : null;
    for (const m of [body.solid.material, body.inner.material, body.edges.material]) m.clippingPlanes = planes;
    const bent = this.load?.part === body.id;
    body.solid.visible = !bent;
    body.inner.visible = Boolean(planes) && !bent;
  }

  /** The colour of its edges. */
  private outline(body: Body): void {
    const { edge, ink, pale } = this.colours;
    body.edges.material.color.set(this.chosen.some((hit) => hit.part === body.of) ? ink : edge);
    if (this.pale.has(body.id)) body.edges.material.color.lerp(new Color(pale), 0.55);
  }

  /** What to draw in pale, because the rest matters now. */
  setPale(ids: Set<string>): void {
    this.pale = ids;
    for (const body of this.bodies.values()) this.paint(body);
    this.draw();
  }

  setHidden(ids: Set<string>): void {
    this.hiddenParts = ids;
    this.hoverAt = this.mouse; // it may be over something else now
    this.arrange();
    this.draw();
  }

  explode(amount: number): void {
    this.spread = amount;
    this.arrange();
    if (!this.touched) this.fit();
    this.draw();
  }

  /** Put groups of parts where joints or a scene have them: x, y, z in mm and a quaternion (w, x, y, z) for each group. */
  pose(groups: string[][], at: ArrayLike<number>): void {
    groups.forEach((ids, i) => ids.forEach((id) => {
      let pose = this.poses.get(id);
      if (!pose) this.poses.set(id, pose = { at: new Vector3(), turn: new Quaternion() });
      pose.at.set(at[i * 7]!, at[i * 7 + 1]!, at[i * 7 + 2]!);
      pose.turn.set(at[i * 7 + 4]!, at[i * 7 + 5]!, at[i * 7 + 6]!, at[i * 7 + 3]!);
    }));
    this.arrange();
    this.draw();
  }

  /** The same from a 4 x 4 matrix for each group, row by row. */
  poseBy(groups: string[][], matrices: number[][]): void {
    this.pose(groups, matrices.flatMap((m) => {
      const at = new Vector3(), turn = new Quaternion();
      new Matrix4().fromArray(m).transpose().decompose(at, turn, new Vector3());
      return [at.x, at.y, at.z, turn.w, turn.x, turn.y, turn.z];
    }));
  }

  /** Every part back to where it was modelled. */
  unpose(): void {
    this.poses.clear();
    this.arrange();
    this.draw();
  }

  /** Put every part in its place, and hide what should be hidden. */
  private arrange(): void {
    const middle = this.spread ? this.whole(false).getCenter(new Vector3()) : null;
    for (const { id, group, box } of this.bodies.values()) {
      const pose = this.poses.get(id);
      if (pose) { group.position.copy(pose.at); group.quaternion.copy(pose.turn); } else { group.position.set(0, 0, 0); group.quaternion.identity(); }
      if (middle) group.position.add(box.getCenter(new Vector3()).sub(middle).multiplyScalar(this.spread));
      group.visible = !this.hiddenParts.has(id);
      group.updateMatrixWorld();
    }
    if (this.tied.length) this.setTies(this.tied);
  }

  /** What the scene stands on: a height in mm, or null for nothing. Without a scene, leave it out. */
  setGround(height?: number | null): void {
    this.ground = height;
    this.lay();
    this.draw();
  }
  private ground: number | null | undefined;

  /** The plate of a printer, with a line every 10 mm, instead of the ground. */
  setBed(size: [number, number] | null): void {
    this.bed = size;
    this.lay();
    this.draw();
  }

  /** The box around the design; with `seen`, only around what is visible, where it is drawn now. */
  whole(seen = true): Box3 {
    const box = new Box3();
    for (const body of this.bodies.values()) if (!seen || body.group.visible) box.union(seen ? body.box.clone().applyMatrix4(body.group.matrixWorld) : body.box);
    if (seen && this.bed) box.union(new Box3(new Vector3(), new Vector3(...this.bed, 1)));
    if (box.isEmpty()) box.setFromObject(this.rough);
    return box.isEmpty() ? new Box3(new Vector3(-30, -30, 0), new Vector3(30, 30, 30)) : box;
  }

  /** A grid on the ground, in steps that suit the size of the design. */
  private lay(): void {
    const box = this.whole(false), size = box.getSize(new Vector3());
    const span = Math.max(size.x, size.y, size.z * 0.6, 10), step = [1, 5, 10, 50, 100, 500, 1000].find((s) => span / s < 30) ?? 5000;
    const half = Math.ceil((span * 1.1) / step), x0 = Math.round((box.min.x + box.max.x) / 2 / step) * step, y0 = Math.round((box.min.y + box.max.y) / 2 / step) * step;
    const points: number[] = [], edge = half * step, z = (this.ground ?? Math.min(box.min.z, 0)) - span * 4e-3; // low enough not to show through the parts' lower edges
    for (let i = -half; i <= half; i++) points.push(x0 + i * step, y0 - edge, z, x0 + i * step, y0 + edge, z, x0 - edge, y0 + i * step, z, x0 + edge, y0 + i * step, z);
    if (this.bed) {
      const [wide, deep] = this.bed, under = -0.05;
      points.length = 0;
      for (let x = 0; x < wide; x += 10) points.push(x, 0, under, x, deep, under);
      for (let y = 0; y < deep; y += 10) points.push(0, y, under, wide, y, under);
      for (const out of [0, 0.4, 0.8]) points.push(-out, -out, under, wide + out, -out, under, wide + out, -out, under, wide + out, deep + out, under, wide + out, deep + out, under, -out, deep + out, under, -out, deep + out, under, -out, -out, under);
    }
    this.grid.geometry.dispose();
    this.grid.geometry = new BufferGeometry().setAttribute('position', new BufferAttribute(new Float32Array(points), 3));
    this.grid.visible = this.ground !== null || this.bed !== null;
    this.floor.visible = typeof this.ground === 'number' && !this.bed;
    this.renderer.shadowMap.enabled = this.floor.visible && this.triangles < SHADED;
    if (!this.floor.visible) return;
    this.floor.position.set(x0, y0, z - span * 1e-3);
    this.floor.scale.setScalar(span * 5);
    this.lamp.target.position.set(x0, y0, z);
    this.lamp.position.set(x0 + span * 1.4, y0 - span, z + span * 3);
    Object.assign(this.lamp.shadow.camera, { left: -span * 1.6, right: span * 1.6, top: span * 1.6, bottom: -span * 1.6, near: span * 0.1, far: span * 6 });
    this.lamp.shadow.camera.updateProjectionMatrix();
  }

  // -- cutting ---------------------------------------------------------------------

  setCut(cutting: { axis: Axis; at: number; flip: boolean } | null): void {
    this.cutting = cutting;
    if (cutting) {
      const normal = vec(KEEP[cutting.axis]).multiplyScalar(cutting.flip ? -1 : 1);
      this.cut.setFromNormalAndCoplanarPoint(normal, normal.clone().multiplyScalar(normal[cutting.axis] * cutting.at));
    }
    for (const body of this.bodies.values()) this.paint(body);
    this.showPicked(this.chosen);
  }

  // -- the camera --------------------------------------------------------------------

  private framed = false;

  /** Show all of the design from one side. */
  look(name: string): void {
    const [toward, up] = VIEWS[name] ?? VIEWS.iso!;
    this.touched = false;
    this.aim(vec(toward).normalize(), vec(up));
  }

  /** Show all that is visible from the first of some sides where nothing is in front of these parts, or from the one where the fewest are hidden. */
  lookFrom(ways: Vec[], ids: string[]): void {
    const far = this.whole().getSize(new Vector3()).length() * 2 + 1, solids = [...this.bodies.values()].filter((b) => b.group.visible).map((b) => b.solid);
    const hides = (toward: Vector3): number => ids.filter((id) => {
      const body = this.bodies.get(id);
      if (!body) return false;
      const at = body.group.localToWorld(body.box.getCenter(new Vector3()));
      this.ray.set(at.clone().addScaledVector(toward, far), toward.clone().negate());
      const [first] = this.ray.intersectObjects(solids, false);
      return Boolean(first) && first!.object !== body.solid && first!.distance < far;
    }).length;
    let best = vec(VIEWS.iso![0]).normalize(), least = Infinity;
    for (const way of ways) {
      const toward = vec(way).normalize(), many = hides(toward);
      if (many < least) { best = toward; least = many; }
      if (!many) break;
    }
    this.touched = false;
    this.aim(best, new Vector3(0, 0, 1));
  }

  fit(smooth = true): void {
    this.aim(this.camera.position.clone().sub(this.controls.target).normalize(), new Vector3(0, 0, 1), smooth);
  }

  /** Stand so far off that every corner of what is visible fits. */
  private aim(toward: Vector3, up: Vector3, smooth = true): void {
    const box = this.whole(), center = box.getCenter(new Vector3());
    // Looking straight down, the controls need a hair of tilt to know which way is up.
    if (Math.abs(toward.z) > 0.999) toward = toward.clone().addScaledVector(up, -1e-3 * Math.sign(toward.z)).normalize();
    const right = new Vector3().crossVectors(Math.abs(toward.z) > 0.99 ? up : new Vector3(0, 0, 1), toward).normalize(), above = new Vector3().crossVectors(toward, right);
    const tall = Math.tan((this.camera.fov * Math.PI) / 360) * 0.84, wide = tall * this.camera.aspect;
    let far = 1;
    for (let i = 0; i < 8; i++) {
      const corner = new Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).sub(center);
      far = Math.max(far, Math.max(Math.abs(corner.dot(right)) / wide, Math.abs(corner.dot(above)) / tall) + corner.dot(toward));
    }
    this.framed = true;
    this.fly(center.clone().addScaledVector(toward, far), center, smooth);
  }

  private fly(to: Vector3, aimTo: Vector3, smooth = true): void {
    if (!smooth || calm.matches) {
      this.glide = null;
      this.camera.position.copy(to);
      this.controls.target.copy(aimTo);
      this.controls.update();
    } else this.glide = { from: this.camera.position.clone(), to, aim: this.controls.target.clone(), aimTo, up: this.camera.up.clone(), began: performance.now() };
    this.draw();
  }

  view(): View {
    return { position: plain(this.camera.position), target: plain(this.controls.target), up: plain(this.camera.up), angle: this.camera.fov };
  }

  goTo(view: View): void {
    this.touched = true;
    this.fly(vec(view.position), vec(view.target));
  }

  // -- choosing things ------------------------------------------------------------------

  private chosen: Hit[] = [];

  /** Light up chosen faces, or whole parts where no face was given. */
  showPicked(hits: Hit[]): void {
    this.chosen = hits;
    for (const lit of this.lit.splice(0)) { lit.removeFromParent(); lit.geometry.dispose(); lit.material.dispose(); }
    for (const hit of hits) for (const body of this.bodies.values()) {
      if (body.of !== hit.part) continue;
      const { faces, triangles } = body.data, whole = hit.triangle === undefined || body.id !== body.of; // faces are numbered for the whole part
      const face = !whole && hit.triangle! < triangles.length / 3 ? faceOf(faces, hit.triangle!) : -1; // the accent would hardly show on a part of the same colour
      this.lit.push(this.light(body, face < 0 ? undefined : [faces[face]!, faces[face + 1]!], whole ? this.colours.ink : this.colours.accent, whole ? 0.2 : 0.55));
    }
    for (const body of this.bodies.values()) this.outline(body);
    this.draw();
  }

  /** A see-through colour over some triangles of a part, or over all of it. */
  private light(body: Body, run: [number, number] | undefined, color: string, opacity: number): Mesh<BufferGeometry, MeshBasicMaterial> {
    const geometry = new BufferGeometry(); // shares the part's own points
    geometry.setAttribute('position', body.solid.geometry.getAttribute('position'));
    geometry.setIndex(body.solid.geometry.getIndex());
    if (run) geometry.setDrawRange(run[0] * 3, (run[1] - run[0]) * 3);
    const lit = new Mesh(geometry, new MeshBasicMaterial({ color, transparent: true, opacity, depthWrite: false, clippingPlanes: this.cutting ? [this.cut] : null }));
    body.group.add(lit);
    return lit;
  }

  // -- a part under a load -----------------------------------------------------------------

  /** Colour in what holds a part and what pushes on it, and draw the forces. */
  setMarks(marks: Mark[]): void {
    this.marks = marks;
    for (const old of this.marked.splice(0)) {
      old.removeFromParent();
      old.traverse((o) => { if (o instanceof Mesh) { o.geometry.dispose(); (o.material as MeshBasicMaterial).dispose(); } });
    }
    for (const { part, runs, colour, plain: bare, push } of marks) {
      const body = this.bodies.get(part);
      if (!body) continue;
      for (const run of runs) {
        if (!bare) this.marked.push(this.light(body, run, colour, 0.6));
        const { at, out } = this.middle(body, run), way = push === undefined ? null : typeof push === 'number' ? out.clone().multiplyScalar(-Math.sign(push)) : vec(push).normalize();
        if (!way?.lengthSq()) continue;
        const long = Math.max(...plain(body.box.getSize(new Vector3()))) * 0.24, arrow = arrowOf(way, long, colour);
        arrow.position.copy(at).addScaledVector(way, way.dot(out) < -0.3 ? -long : 0); // what pushes ends at the face, and what pulls starts there
        if (this.load?.part === part) arrow.position.add(this.offAt(at));
        body.group.add(arrow);
        this.marked.push(arrow);
      }
    }
    this.draw();
  }

  /** The middle of some triangles, and which way they face on the whole. */
  private middle(body: Body, [first, end]: [number, number]): { at: Vector3; out: Vector3 } {
    const { points, triangles } = body.data, at = new Vector3(), out = new Vector3(), corner = (i: number) => new Vector3().fromArray(points, triangles[i]! * 3);
    let area = 0;
    for (let t = first; t < end; t++) {
      const a = corner(t * 3), b = corner(t * 3 + 1), c = corner(t * 3 + 2), side = b.clone().sub(a).cross(c.clone().sub(a)), size = side.length();
      at.add(a.add(b).add(c).multiplyScalar(size / 3));
      out.add(side);
      area += size;
    }
    return { at: at.divideScalar(area || 1), out: out.length() > 0.3 * area ? out.normalize() : new Vector3() };
  }

  /** Show a part as a test found it: in colours for the stress, and bent. at: the weakest place, and what to write there. Without a skin, it is as it was.
   *  Returns how many times larger than it is the bend is drawn. */
  setLoad(part: string, skin: Skin | null, at: Vec = [0, 0, 0], text = ''): number {
    const body = this.bodies.get(part);
    if (this.load) {
      this.load.warm.removeFromParent();
      this.load.warm.geometry.dispose();
      this.load.warm.material.dispose();
      this.load = null;
    }
    if (skin && body) {
      const long = Math.max(...plain(body.box.getSize(new Vector3())));
      let far = 0;
      for (let i = 0; i < skin.moved.length; i += 3) far = Math.max(far, Math.hypot(skin.moved[i]!, skin.moved[i + 1]!, skin.moved[i + 2]!));
      const by = [1000, 500, 200, 100, 50, 20, 10, 5, 2].find((n) => n * far < BENT * long) ?? 1;
      const warm = new Mesh(new BufferGeometry(), new MeshStandardMaterial({ vertexColors: true, roughness: 0.75, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
      body.group.add(warm);
      this.load = { part, skin, by, share: 1, warm, near: nearest(skin, at), text, probe: -1 };
      this.bendLoad(1);
    }
    for (const b of this.bodies.values()) this.paint(b);
    this.draw();
    return this.load?.by ?? 1;
  }

  /** Draw the bend from not at all (0) to in full (1). */
  bendLoad(share: number): void {
    if (!this.load) return;
    const { skin, by, warm } = this.load, { points, moved, triangles, stress } = skin, n = share * by;
    this.load.share = share;
    const colours = new Float32Array(points.length), c = new Color(), steps = HEAT.map(([at, colour]) => ({ at, rgb: new Color(colour).getRGB({ r: 0, g: 0, b: 0 }, SRGBColorSpace) }));
    const most = stress.reduce((a, b) => Math.max(a, b), 1e-12);
    for (let i = 0; i < stress.length; i++) {
      const v = stress[i]! / most, k = Math.max(1, steps.findIndex((s) => s.at >= v)), a = steps[k - 1]!, b = steps[k]!, t = (v - a.at) / (b.at - a.at);
      c.setRGB(a.rgb.r + (b.rgb.r - a.rgb.r) * t, a.rgb.g + (b.rgb.g - a.rgb.g) * t, a.rgb.b + (b.rgb.b - a.rgb.b) * t, SRGBColorSpace).toArray(colours, i * 3);
    }
    const geometry = new BufferGeometry();
    geometry.setAttribute('position', new BufferAttribute(points.map((v, i) => v + n * moved[i]!), 3));
    geometry.setAttribute('color', new BufferAttribute(colours, 3));
    geometry.setIndex(new BufferAttribute(triangles, 1));
    warm.geometry.dispose();
    warm.geometry = toCreasedNormals(geometry, Math.PI / 6);
    this.setMarks(this.marks);
  }

  /** How far a place of the bent part is drawn from where it was. */
  private offAt(at: Vector3): Vector3 {
    const { skin, by, share } = this.load!;
    return new Vector3().fromArray(skin.moved, nearest(skin, plain(at)) * 3).multiplyScalar(by * share);
  }

  /** Write the stress beside a place of the part. */
  probe(point: Vec): void {
    if (this.load) this.load.probe = nearest(this.load.skin, point);
    this.draw();
  }

  /** Turn the view so that a place of a part shows, from the same distance as now. */
  lookAt(part: string, point: Vec): void {
    const at = this.shown(part, point), far = this.camera.position.distanceTo(this.controls.target);
    const ways = Object.values(VIEWS).flatMap(([way]) => [way, [way[0] + 0.9, way[1] - 1.1, way[2] + 0.7], [way[0] - 0.9, way[1] + 1.1, way[2] + 0.7], [way[0] + 0.7, way[1] + 0.9, way[2] - 0.8]] as Vec[]).map((way) => vec(way).normalize());
    const now = this.camera.position.clone().sub(this.controls.target).normalize(), free = [now, ...ways].filter((way) => !this.hidesFrom(at, at.clone().addScaledVector(way, far)));
    const way = free.sort((a, b) => b.dot(now) - a.dot(now))[0]; // as little as possible
    if (!way) return;
    this.touched = true;
    this.fly(this.controls.target.clone().addScaledVector(way, far), this.controls.target.clone());
  }

  /** Whether something stands between a place and an eye. */
  private hidesFrom(at: Vector3, eye: Vector3): boolean {
    const way = at.clone().sub(eye), far = way.length();
    this.ray.set(eye, way.normalize());
    const targets = [...this.bodies.values()].filter((b) => b.group.visible).map((b) => (this.load?.part === b.id ? this.load.warm : b.solid));
    const [first] = this.ray.intersectObjects(targets, false);
    return Boolean(first) && first!.distance < far - 0.004 * far;
  }

  /** What is under a place on the canvas, in the design's own coordinates. */
  hit(x: number, y: number): Hit | null {
    const frame = this.canvas.getBoundingClientRect();
    this.ray.setFromCamera(new Vector2(((x - frame.left) / frame.width) * 2 - 1, 1 - ((y - frame.top) / frame.height) * 2), this.camera);
    const targets = [...this.bodies.values()].filter((b) => b.group.visible).flatMap((b) => (this.cutting ? [b.solid, b.inner] : [b.solid]));
    // The ray doesn't know about the cut, so skip what it has removed.
    const found = this.ray.intersectObjects(targets, false).find((f) => !this.cutting || this.cut.distanceToPoint(f.point) >= 0);
    if (!found) return null;
    const body = this.bodies.get(found.object.userData.part as string)!;
    return { part: body.of, triangle: found.object === body.solid && body.of === body.id ? found.faceIndex ?? undefined : undefined, point: plain(body.group.worldToLocal(found.point)) };
  }

  /** The end of an edge near the cursor, so that measuring is exact. */
  private snap(hit: Hit, x: number, y: number): Hit {
    const body = this.bodies.get(hit.part)!, frame = this.canvas.getBoundingClientRect(), at = new Vector3();
    let best = 12, point = hit.point;
    const { lines } = body.data;
    if (lines.length > 600_000) return hit;
    for (let i = 0; i < lines.length; i += 3) {
      at.set(lines[i]!, lines[i + 1]!, lines[i + 2]!).applyMatrix4(body.group.matrixWorld);
      if (this.cutting && this.cut.distanceToPoint(at) < 0) continue;
      const near: Vec = [lines[i]!, lines[i + 1]!, lines[i + 2]!];
      at.project(this.camera);
      const away = Math.hypot(frame.left + ((at.x + 1) / 2) * frame.width - x, frame.top + ((1 - at.y) / 2) * frame.height - y);
      if (away < best) { best = away; point = near; }
    }
    return { ...hit, point };
  }

  setMeasuring(on: boolean): void {
    this.measuring = on;
    this.ends = [];
    this.canvas.classList.toggle('measuring', on);
    this.onMeasured(on ? 'Click two points. It snaps to corners.' : '');
    this.draw();
  }

  private measure(hit: Hit | null, x: number, y: number): void {
    if (!hit) return;
    this.ends = [...(this.ends.length > 1 ? [] : this.ends), this.snap(hit, x, y)];
    const [a, b] = this.ends;
    if (a && b) {
      const between = this.posed(b.part, b.point).sub(this.posed(a.part, a.point)), d = plain(between).map(Math.abs) as Vec, flat = this.flat(a), other = this.flat(b);
      const apart = flat && other && Math.abs(flat.dot(other)) > 0.99999 ? Math.abs(between.dot(flat)) : 0;
      this.onMeasured(`${apart > 0.001 ? `${apart.toFixed(2)} mm between the faces; ` : ''}${Math.hypot(...d).toFixed(2)} mm between the points (X ${d[0].toFixed(2)}, Y ${d[1].toFixed(2)}, Z ${d[2].toFixed(2)})`);
    } else this.onMeasured('Now the second point.');
    this.draw();
  }

  /** Which way the face under a hit points, if it is flat. */
  private flat(hit: Hit): Vector3 | null {
    const body = this.bodies.get(hit.part);
    if (!body || hit.triangle === undefined) return null;
    const { points, triangles, faces } = body.data, face = faceOf(faces, hit.triangle), corner = (i: number) => new Vector3().fromArray(points, triangles[i]! * 3);
    let first: Vector3 | null = null;
    for (let t = faces[face]!; t < faces[face + 1]!; t++) {
      const a = corner(t * 3), normal = corner(t * 3 + 1).sub(a).cross(corner(t * 3 + 2).sub(a));
      if (normal.length() < 1e-9) continue;
      normal.normalize();
      if (first && first.dot(normal) < 0.99999) return null;
      first ??= normal;
    }
    const pose = this.poses.get(hit.part);
    return pose && first ? first.applyQuaternion(pose.turn) : first;
  }

  /** Where joints have a point of a part, whether or not the parts are drawn apart. */
  private posed(part: string, point: Vec): Vector3 {
    const pose = this.poses.get(part), at = vec(point);
    return pose ? at.applyQuaternion(pose.turn).add(pose.at) : at;
  }

  setPins(pins: Pin[]): void {
    this.pins = pins;
    this.draw();
  }

  /** Lines between parts that are close to each other. */
  setTies(ties: Tie[]): void {
    this.tied = ties;
    const points: number[] = [], colours: number[] = [];
    for (const tie of ties) {
      const [from, to] = [this.shown(tie.a, tie.from), this.shown(tie.b, tie.to)], c = new Color(tie.bad ? this.colours.bad : this.colours.accent);
      points.push(...plain(from), ...plain(to));
      colours.push(c.r, c.g, c.b, c.r, c.g, c.b);
    }
    this.ties.geometry.dispose();
    this.ties.geometry = new BufferGeometry().setAttribute('position', new BufferAttribute(new Float32Array(points), 3)).setAttribute('color', new BufferAttribute(new Float32Array(colours), 3));
    this.ties.visible = ties.length > 0;
    this.draw();
  }

  /** Where a point of a part is drawn now that parts may have moved. */
  private shown(part: string | undefined, point: Vec): Vector3 {
    const at = vec(point), body = part ? this.bodies.get(part) : undefined;
    return body ? body.group.localToWorld(at) : at;
  }

  // -- pulling parts of a scene --------------------------------------------------------------

  /** The place under the cursor, at the depth of what it pulls. */
  private under(e: PointerEvent, plane: Plane): Vector3 | null {
    const frame = this.canvas.getBoundingClientRect();
    this.ray.setFromCamera(new Vector2(((e.clientX - frame.left) / frame.width) * 2 - 1, 1 - ((e.clientY - frame.top) / frame.height) * 2), this.camera);
    return this.ray.ray.intersectPlane(plane, new Vector3());
  }

  private startPull = (e: PointerEvent): void => {
    if (e.button !== 0 || this.measuring) return;
    const hit = this.hit(e.clientX, e.clientY);
    if (!hit || !this.pulls(hit.part)) return;
    const at = this.shown(hit.part, hit.point), plane = new Plane().setFromNormalAndCoplanarPoint(this.camera.getWorldDirection(new Vector3()), at);
    this.pull = { part: hit.part, point: hit.point, to: at, plane, on: false, text: '' };
    this.controls.enabled = false; // the view stays while the mouse holds a part
    this.canvas.setPointerCapture(e.pointerId);
    this.canvas.classList.add('pulling');
    this.hovered = null;
    this.onHover(null, 0, 0);
  };

  private movePull(e: PointerEvent): void {
    const to = this.pull && this.under(e, this.pull.plane);
    if (!this.pull || !to) return;
    this.pull.to = to;
    this.pull.on = true;
    this.onPull(this.pull.part, this.pull.point, plain(to));
    this.draw();
  }

  private endPull = (): void => {
    if (!this.pull) return;
    if (this.pull.on) this.onLetGo();
    this.pull = null;
    this.controls.enabled = true;
    this.canvas.classList.remove('pulling');
    this.draw();
  };

  /** What to write beside the mouse while it pulls. */
  setPull(text: string): void {
    if (this.pull) this.pull.text = text;
  }

  // -- the mouse ---------------------------------------------------------------------------

  private listen(): void {
    let down: { x: number; y: number } | null = null;
    this.canvas.addEventListener('pointerdown', this.startPull, true); // before the controls, which would turn the view
    for (const end of ['pointerup', 'pointercancel', 'lostpointercapture']) this.canvas.addEventListener(end, this.endPull);
    this.canvas.addEventListener('pointerdown', (e) => { down = e.button === 0 ? { x: e.clientX, y: e.clientY } : null; });
    this.canvas.addEventListener('pointerup', (e) => {
      if (!down || Math.hypot(e.clientX - down.x, e.clientY - down.y) > 4) return;
      const hit = this.hit(e.clientX, e.clientY);
      if (this.measuring) this.measure(hit, e.clientX, e.clientY);
      else this.onPick(hit, e.shiftKey || e.metaKey);
    });
    this.canvas.addEventListener('pointermove', (e) => {
      if (this.pull && (this.pull.on || (down && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 4))) this.movePull(e);
      if (e.buttons || this.triangles > 400_000) return;
      this.hoverAt = this.mouse = { x: e.clientX, y: e.clientY };
      this.draw();
    });
    this.canvas.addEventListener('pointerleave', () => { this.hoverAt = this.mouse = null; this.hovered = null; this.onHover(null, 0, 0); });
  }

  // -- drawing ---------------------------------------------------------------------------------

  private resize(): void {
    const { clientWidth: width, clientHeight: height } = this.canvas.parentElement!;
    if (!width || !height) return;
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    if (!this.touched) this.fit(false);
    this.draw();
  }

  /** Draw soon. Nothing is drawn while nothing moves, which spares the battery. */
  draw = (): void => {
    if (this.queued) return;
    this.queued = true;
    requestAnimationFrame(this.frame);
  };

  private frame = (): void => {
    this.queued = false;
    if (this.glide) {
      const g = this.glide, t = Math.min((performance.now() - g.began) / 380, 1), ease = 1 - (1 - t) ** 3;
      this.camera.position.lerpVectors(g.from, g.to, ease);
      this.controls.target.lerpVectors(g.aim, g.aimTo, ease);
      if (t >= 1) { this.glide = null; this.hoverAt = this.mouse; this.onMoved(); } else this.draw();
    }
    this.controls.update();
    const far = this.camera.position.distanceTo(this.controls.target), reach = this.whole(false).getSize(new Vector3()).length() * (1 + this.spread) + Math.hypot(...(this.bed ?? [0]));
    this.camera.near = Math.max(far / 500, 0.01);
    this.camera.far = far + reach * 3 + 100;
    this.camera.updateProjectionMatrix();
    const dense = this.canvas.clientHeight / (2 * Math.tan((this.camera.fov * Math.PI) / 360)); // pixels for each mm, at 1 mm from the camera
    for (const body of this.bodies.values()) {
      const away = Math.max(body.box.distanceToPoint(body.group.worldToLocal(this.camera.position.clone())), this.camera.near);
      const covered = (body.crowd * away) / dense; // seen from far off, the edges of small parts would hide them
      body.edges.material.opacity = Math.min(1, INK / covered) * (this.chosen.some((hit) => hit.part === body.of) ? 1 : 0.75);
      const lit = body.flash ? 1 - (performance.now() - body.flash) / FLASH : 0;
      if (body.flash) {
        body.solid.material.emissive.set(this.colours.accent).multiplyScalar(Math.max(lit, 0) * 0.55);
        if (lit <= 0) body.flash = 0; else this.draw();
      }
    }
    if (this.hoverAt && !this.glide) {
      const { x, y } = this.hoverAt, part = this.hit(x, y)?.part ?? null;
      this.hoverAt = null;
      if (part !== this.hovered) this.canvas.style.cursor = !part ? '' : this.pulls(part) ? 'grab' : 'pointer';
      this.hovered = part;
      this.onHover(part, x, y);
    }
    this.lines();
    this.renderer.render(this.scene, this.camera);
    this.overlay();
  };

  private lines(): void {
    const [a, b] = this.ends;
    this.ruler.visible = Boolean(a && b);
    if (a && b) {
      this.ruler.geometry.dispose();
      this.ruler.geometry = new BufferGeometry().setFromPoints([this.shown(a.part, a.point), this.shown(b.part, b.point)]);
    }
    this.rope.visible = Boolean(this.pull?.on);
    if (this.pull?.on) {
      this.rope.geometry.dispose();
      this.rope.geometry = new BufferGeometry().setFromPoints([this.shown(this.pull.part, this.pull.point), this.pull.to]);
    }
  }

  /** Where a point of the design is on the page. */
  where(point: Vec, part?: string): { x: number; y: number; ahead: boolean } {
    const at = this.shown(part, point).project(this.camera);
    return { x: ((at.x + 1) / 2) * this.canvas.clientWidth, y: ((1 - at.y) / 2) * this.canvas.clientHeight, ahead: at.z < 1 };
  }

  /** The stress at the weakest place, and where the user asked. */
  private readings({ part, skin, near, probe, by, share, text }: NonNullable<Stage['load']>): { kind: string; text: string; at: Vec; part: string }[] {
    const place = (i: number) => [0, 1, 2].map((k) => skin.points[i * 3 + k]! + by * share * skin.moved[i * 3 + k]!) as Vec;
    return [{ i: near, said: text }, ...(probe < 0 || probe === near ? [] : [{ i: probe, said: `${Number(skin.stress[probe]!.toPrecision(2))} N/mm²` }])].flatMap(({ i, said }) => {
      const at = place(i), behind = this.hidesFrom(this.shown(part, at), this.camera.position) ? ' behind' : '';
      return [{ kind: `end${behind}`, text: '', at, part }, { kind: `tie${behind}`, text: behind ? `${said}, behind` : said, at, part }];
    });
  }

  /** Numbers and labels that sit on top of the picture. */
  private overlay(): void {
    const wanted: { kind: string; text: string; at: Vec; part?: string; id?: number; chosen?: boolean }[] = [
      ...this.pins.map((p) => ({ kind: 'pin', text: p.label, at: p.point, part: p.part, id: p.id, chosen: p.chosen })),
      ...this.ends.map((e) => ({ kind: 'end', text: '', at: e.point, part: e.part })),
      ...(this.pull?.on ? [{ kind: 'end', text: '', at: this.pull.point, part: this.pull.part }, { kind: 'tie', text: this.pull.text, at: plain(this.pull.to) }] : []),
      ...(this.load ? this.readings(this.load) : []),
      ...this.tied.map((t) => ({ kind: t.bad ? 'tie bad' : 'tie', text: t.label, at: t.from.map((v, i) => (v + t.to[i]!) / 2) as Vec, part: t.a })),
    ];
    while (this.over.children.length > wanted.length) this.over.lastChild!.remove();
    wanted.forEach((w, i) => {
      let tag = this.over.children[i] as HTMLElement | undefined;
      const kind = w.id === undefined ? 'SPAN' : 'BUTTON';
      if (tag?.tagName !== kind) {
        const made = document.createElement(kind.toLowerCase());
        if (tag) tag.replaceWith(made); else this.over.append(made);
        tag = made;
      }
      if (tag.textContent !== w.text) tag.textContent = w.text;
      const { x, y, ahead } = this.where(w.at, w.part);
      tag.className = `tag ${w.kind}${w.chosen ? ' chosen' : ''}`;
      tag.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
      tag.style.visibility = ahead ? '' : 'hidden';
      tag.onclick = w.id === undefined ? null : () => this.onPin(w.id!);
      if (w.id !== undefined) tag.setAttribute('aria-label', `Comment ${w.id}`);
    });
  }
}

/** The point of a skin that is closest to a place, by its number. */
function nearest({ points }: Skin, [x, y, z]: Vec): number {
  let best = Infinity, found = 0;
  for (let i = 0; i < points.length; i += 3) {
    const away = (points[i]! - x) ** 2 + (points[i + 1]! - y) ** 2 + (points[i + 2]! - z) ** 2;
    if (away < best) { best = away; found = i / 3; }
  }
  return found;
}

/** An arrow from the origin. */
function arrowOf(way: Vector3, long: number, color: string): Group {
  const made = new Group(), material = new MeshBasicMaterial({ color }), head = long * 0.34;
  made.add(new Mesh(new CylinderGeometry(long * 0.045, long * 0.045, long - head, 16).translate(0, (long - head) / 2, 0), material), new Mesh(new ConeGeometry(long * 0.12, head, 24).translate(0, long - head / 2, 0), material));
  made.quaternion.setFromUnitVectors(new Vector3(0, 1, 0), way);
  return made;
}

/** White in the middle, black at the rim: how a floor without edges fades away. */
function fading(): HTMLCanvasElement {
  const canvas = Object.assign(document.createElement('canvas'), { width: 256, height: 256 }), pen = canvas.getContext('2d')!;
  const fade = pen.createRadialGradient(128, 128, 20, 128, 128, 128);
  fade.addColorStop(0, '#fff');
  fade.addColorStop(1, '#000');
  pen.fillStyle = fade;
  pen.fillRect(0, 0, 256, 256);
  return canvas;
}

/** Where a shape from sketch.txt goes: `at` is the middle of its underside, and it turns around that point, in the same order as rotate() in model.py. */
function placeOf(shape: Shape): Matrix4 {
  const ball = shape.kind === 'sphere', up = new Vector3(0, 0, (ball ? shape.size[0]! : shape.size.at(-1)!) / 2);
  const turn = new Euler(...(shape.turn.map((d) => (d * Math.PI) / 180) as Vec), 'XYZ');
  return new Matrix4().makeRotationFromEuler(turn).setPosition((ball ? up : up.applyEuler(turn)).add(new Vector3(...shape.at)));
}

/** Such a shape as the data of a part, in its place. */
export function meshOf(shape: Shape): MeshData {
  const geometry = solidOf(shape).applyMatrix4(placeOf(shape)), triangles = new Uint32Array(geometry.getIndex()!.array);
  return {
    points: new Float32Array(geometry.getAttribute('position').array), triangles, faces: new Uint32Array([0, triangles.length / 3]),
    lines: new Float32Array(new EdgesGeometry(geometry, 25).getAttribute('position').array),
  };
}

/** A shape from sketch.txt, centred on its own middle. */
function solidOf(shape: Shape): BufferGeometry {
  const [a = 1, b = 1, c = 1] = shape.size;
  switch (shape.kind) {
    case 'box': return new BoxGeometry(a, b, c);
    case 'cylinder': return new CylinderGeometry(a / 2, a / 2, b, 48).rotateX(Math.PI / 2);
    case 'cone': return new CylinderGeometry(b / 2, a / 2, c, 48).rotateX(Math.PI / 2);
    case 'sphere': return new SphereGeometry(a / 2, 48, 24);
  }
}
