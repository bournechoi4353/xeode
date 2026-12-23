/** What the server sends, and how to talk to it. */
export type Vec = [number, number, number];
export type Value = number | string | boolean;

export interface Part {
  id: string; low: Vec; high: Vec; size: Vec; volume: number; mass: number; material: string; color: string; shine?: number;
  buy: string; qty: number; pieces: number; expected: number; kind: 'brep' | 'mesh' | 'import'; valid: boolean; line: number; hash: string; export: boolean;
}
/** A file in imports/. key: where to get it, once it has been read. new: read after the last build. */
export interface Imported { name: string; file: string; key: string; used: boolean; new: boolean }
/** The file that is being read. began: in seconds since 1970; takes: the seconds it is likely to take. */
export interface Reading { name: string; file: string; began: number; takes: number; stage?: string; done?: number; total?: number; early: string[] }
export interface Param {
  name: string; value: Value; default: Value; min: number | null; max: number | null; unit: string; note: string; choices: Value[] | null;
}
export interface Overlap { a: string; b: string; volume: number; at: Vec; size: Vec }
/** What a build found by moving one joint. from and worst: in degrees or mm. */
export interface Motion {
  joint: string; problem?: string; kind: 'hinge' | 'slider'; range: [number, number]; stuck: [number, number] | null;
  hits: { a: string; b: string; from: number; worst: number; at: Vec; size: Vec }[];
}
export interface Report {
  parts: Part[]; overlaps: Overlap[]; params: Param[]; notes: string[]; fingerprint: string; seconds: number; motion?: Motion[];
}
export interface Failure { cause: string; fix?: string; line?: number; owner?: string; code?: string }
export interface View { position: Vec; target: Vec; up: Vec; angle: number }
export interface Place { part?: string; about?: string; point?: Vec }
export interface Comment extends Place { id: number; text: string; done: boolean; time: number; camera?: View }
export interface Version { n: number; reason: string; time: number; built: boolean }
export interface Shape { kind: 'box' | 'cylinder' | 'cone' | 'sphere'; name: string; size: number[]; at: Vec; turn: Vec }
export interface Gap { a: string; b: string; gap: number; from: Vec; to: Vec }
export interface Gaps { gaps: Gap[]; thin: Record<string, { mm: number; at: Vec } | null> }
/** Faces of a part for a test. runs: the first triangle of each stretch, and the one after its last. like: the name for all holes of the same size. */
export interface Face { word: string; about?: string; flat?: boolean; runs?: [number, number][]; like?: { word: string; about: string } | null; problem?: string }
export interface StressTest { part: string; fix: string[]; push: Record<string, Vec | number>; material: string; up: '' | 'x' | 'y' | 'z'; factor: number }
export interface MotionTest { joint: string; at: Record<string, number>; range: [number, number] | null }
export interface TeethTest { gears: string; torque: Record<string, number>; factor: number }
/** What a stress test found. split: the bond between printed layers gives first. most: the stress at that place, and what it holds there. */
export interface Found { kind: 'stress'; key: string; ok: boolean; factor: string; split: boolean; most: number; holds: number; at: Vec; hottest: number; bend: number; notes: string[]; basis: string }
/** What a test of a joint, of the teeth of two gears or of a bearing found. parts: to look at. */
export interface Moved { kind: 'hinge' | 'slider' | 'teeth' | 'bearing'; ok: boolean; rows: string[]; pose: Record<string, number>; parts?: string[] }
/** A saved test. ok: null where it hasn't run on this design. */
export interface Saved { name: string; test: StressTest | MotionTest | TeethTest | null; ok: boolean | null; said: string }
export interface State {
  tests: Saved[]; materials: { name: string; layered: boolean }[];
  title: string; tabs: string[]; scene: string; guide: string; asks: boolean; chat: { doing: '' | 'working' | 'waiting'; reply: string }; report: Report | null; values: Record<string, Value>; working: boolean; stale: boolean;
  early: string[]; sketch: { shapes: Shape[]; problems: string[] } | null; problem: string; failed: Failure | null;
  versions: Version[]; comments: Comment[]; imports: Imported[]; reading: Reading | null;
}
export interface Pick { part: string; triangle?: number; point?: Vec }

/** The key comes in the link after #, which browsers never send anywhere. */
const key = location.hash.slice(1);

async function ask(method: string, path: string, body?: unknown): Promise<Response> {
  const answer = await fetch(path, {
    method,
    headers: { 'X-Key': key, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!answer.ok) {
    const said = await answer.json().catch(() => null) as { detail?: unknown } | null;
    throw new Error(typeof said?.detail === 'string' ? said.detail : `the viewer answered ${answer.status}`);
  }
  return answer;
}

export const get = async <T>(path: string): Promise<T> => (await ask('GET', path)).json() as Promise<T>;
export const send = async <T>(path: string, body: unknown = {}): Promise<T> => (await ask('POST', path, body)).json() as Promise<T>;
export const remove = async (path: string): Promise<void> => { await ask('DELETE', path); };
export const bytes = async (path: string): Promise<ArrayBuffer> => (await ask('GET', path)).arrayBuffer();

/** Receive every new state. Tries again when the link breaks, and says when it does. */
export function follow(onState: (state: State) => void, onLink: (up: boolean) => void): void {
  let wait = 500;
  const open = () => {
    const live = new WebSocket(`ws://${location.host}/live?key=${encodeURIComponent(key)}`);
    live.onopen = () => { wait = 500; onLink(true); };
    live.onmessage = (event) => onState(JSON.parse(event.data as string) as State);
    live.onclose = () => { onLink(false); setTimeout(open, wait); wait = Math.min(wait * 2, 10_000); };
  };
  open();
}

/** What a scene tells once. driven: moved by the scene, whatever force it takes. */
export interface SceneHead {
  things: { names: string[]; held: boolean }[]; added: Shape[]; out: string[]; say: string; ground: number | null; friction: number; infill: number; rows: string[];
  joints: { id: string; kind: 'hinge' | 'slider'; range: [number, number]; driven: boolean }[];
}
export type Doing = { do: 'pull'; part: string; at: Vec; to: Vec } | { do: 'joint'; joint: string; value: number | null } | { do: 'run'; on: boolean; speed: number } | { do: 'let go' | 'reset' };

/** Run the scene of the Try it tab. A frame holds seconds, how fast it runs, newtons of the mouse, 7 numbers for each thing, and where each joint is.
 *  Returns what sends it something to do; null ends it. */
export function play(onHead: (head: SceneHead) => void, onFrame: (frame: Float32Array) => void, onEnd: (problem: string) => void): (doing: Doing | null) => void {
  const link = new WebSocket(`ws://${location.host}/play?key=${encodeURIComponent(key)}`);
  let left = false, told = false;
  link.binaryType = 'arraybuffer';
  link.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
    if (left) return;
    if (typeof data !== 'string') return onFrame(new Float32Array(data));
    const said = JSON.parse(data) as SceneHead | { problem: string };
    if ('problem' in said) { told = true; onEnd(said.problem); } else if ('things' in said) onHead(said);
  };
  link.onclose = () => { if (!left && !told) onEnd('The scene has stopped.'); };
  return (doing) => {
    if (!doing) { left = true; link.close(); } else if (link.readyState === WebSocket.OPEN) link.send(JSON.stringify(doing));
  };
}

/** A step of putting a design together. say: what to do, with the names of parts in backticks. there: parts and pieces of them that are in place.
 *  new: those that go in, each with how far from its place it is drawn first. way: which side they come from. bench: a group that is made by itself. */
export interface Step { n: number; bench: boolean; say: string[]; ids: string[]; way: Vec; there: [string, number][]; new: [string, number, number, number, number][]; wrong: string[] }
/** pieces: for each part that has several, which of them each of its faces belongs to. */
export interface Assembly {
  steps: Step[]; pieces: Record<string, number[]>; tools: string[]; first: string; last: string;
  buy: { what: string; count: number; parts: string[] }[]; make: { id: string; count: number; material: string; size: Vec; mass: number }[];
}
/** How the parts lie on a printer. matrix: 3 rows of 4 numbers, from the design to the plate. said: the same in words, with what doesn't fit. */
export interface Plates { printer: { bed: [number, number] }; plates: { group: string; parts: { id: string; matrix: number[][] }[] }[]; said: string[] }

/** The skin of a part under a load: n points, triangles, the stress at each point in N/mm2, and how far it moves in mm. */
export interface Skin { points: Float32Array; triangles: Uint32Array; stress: Float32Array; moved: Float32Array }

/** Two counts, then the arrays; Surface in xeode3d/mesh.py writes it. */
export function parseSkin(data: ArrayBuffer): Skin {
  const [n, t] = new Uint32Array(data, 0, 2) as unknown as [number, number];
  return { points: new Float32Array(data, 8, n * 3), triangles: new Uint32Array(data, 8 + n * 12, t * 3), stress: new Float32Array(data, 8 + (n + t) * 12, n), moved: new Float32Array(data, 8 + (n + t) * 12 + n * 4, n * 3) };
}

export interface MeshData { points: Float32Array; triangles: Uint32Array; faces: Uint32Array; lines: Float32Array }

/** Four counts, then the arrays; xeode3d/mesh.py writes it. */
export function parse(data: ArrayBuffer): MeshData {
  const [points, triangles, faces, lines] = new Uint32Array(data, 0, 4) as unknown as [number, number, number, number];
  let at = 16;
  const floats = (n: number) => { const found = new Float32Array(data, at, n); at += n * 4; return found; };
  const whole = (n: number) => { const found = new Uint32Array(data, at, n); at += n * 4; return found; };
  return { points: floats(points * 3), triangles: whole(triangles * 3), faces: whole(faces), lines: floats(lines * 6) };
}
