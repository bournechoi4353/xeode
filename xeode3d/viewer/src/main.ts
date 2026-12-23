/** The page around the 3D view: parts, versions, dimensions, comments and tools. */
import './style.css';
import { bytes, follow, parse, remove, send } from './api';
import type { Comment, Gaps, Imported, MeshData, Moved, Param, Part, Pick, Place, Saved, State, Value } from './api';
import { Build } from './build';
import { ago, h, icon, mm, words } from './dom';
import { Joints } from './joints';
import { Play } from './play';
import { Stage } from './stage';
import type { Axis, Hit } from './stage';
import { Strength } from './strength';

const ROUGH = ['#8787f8', '#f2a65a', '#6cc3a0', '#c98bdb', '#e2737a', '#8fa3b8'];
const TIGHT = 0.15; // mm; parts closer than this, but not touching, tend to stick
const GREY = '#9aa3b2'; // imported files, which aren't part of the design

// -- the page -------------------------------------------------------------------------

const title = h('h1', {}, 'xeode3d'), rough = h('span', { className: 'chip', hidden: true }, 'Rough sketch'), status = h('span', { className: 'status', role: 'status' });
const partList = h('ul', { className: 'parts' }), importList = h('ul', { className: 'parts' }), versionList = h('ol', { className: 'versions' });
const canvas = h('canvas', { tabIndex: 0, 'aria-label': 'The design in 3D' }), over = h('div', { className: 'over' });
const banner = h('div', { className: 'banner', hidden: true, role: 'alert' }), tip = h('div', { className: 'tip', hidden: true });
const empty = h('div', { className: 'empty' }), reading = h('div', { className: 'reading', hidden: true, role: 'status' }), popover = h('div', { className: 'popover', hidden: true });
const target = h('div', { className: 'target' }), say = h('textarea', { rows: 3, 'aria-label': 'What should change?' });
const askButton = h('button', { className: 'main' }, 'Ask ChatGPT'), saveButton = h('button', {}, 'Save comment'), said = h('p', { className: 'said', role: 'status' }), chat = h('div', { className: 'chat', hidden: true, role: 'status' });
const paramList = h('div', { className: 'params' }), commentList = h('ul', { className: 'comments' }), checkList = h('ul', { className: 'checks' }), testList = h('ul', { className: 'checks tests' });
const tools = h('div', { className: 'tools', role: 'toolbar', 'aria-label': 'View tools' }), tabs = h('nav', { className: 'pick', role: 'tablist', hidden: true });

const section = (name: string, ...inside: Node[]) => h('section', {}, h('h2', {}, name), ...inside);
const partsBox = section('Parts', partList), importsBox = section('Imported files', importList), versionsBox = section('Versions', versionList), paramsBox = section('Dimensions', paramList);
const commentsBox = section('Comments', commentList), checksBox = section('Checks', checkList), testsBox = section('Saved tests', testList);
const joints = new Joints((id, value) => void moveJoint(id, value), 'back'), jointsBox = section('Joints', joints.list, h('p', { className: 'faint' }, 'Only moved here. In Try it, gravity and contact are simulated.'));
const askBox = h('section', { className: 'ask' }, target, say, h('div', { className: 'row' }, askButton, saveButton), said, chat);
document.body.append(
  h('header', {}, h('img', { src: './icon.svg', alt: '', width: 20, height: 20 }), title, tabs, rough, h('span', { className: 'space' }), status),
  h('div', { className: 'body' },
    h('aside', { className: 'left' }, partsBox, importsBox, versionsBox),
    h('main', {}, canvas, over, tip, empty, banner, reading, popover, tools),
    h('aside', { className: 'right' }, askBox, checksBox, testsBox, jointsBox, paramsBox, commentsBox)));

const stage = new Stage(canvas, over), scene = new Play(stage, () => { showHidden(); renderStatus(); });
const guide = new Build(stage, () => parts(), () => { showHidden(); stage.showPicked(picks as Hit[]); renderStatus(); renderComments(); }, (ids) => void select(ids.map((part) => ({ part }))));
const strength = new Strength(stage, (part) => { if (String(alone) !== part) isolate(part ? [part] : alone); }, () => ({ held: colourOf('--held'), pushed: colourOf('--pushed') }));
askBox.before(scene.box, guide.box, strength.box);
askBox.after(guide.lists);
let state: State | null = null, linkUp = false, everUp = false;
let picks: Pick[] = [], places: Place[] = [], pickTurn = 0, openComment = 0;
const hidden = new Set<string>();
let alone: string[] = []; // the only parts shown, when some are isolated

const parts = (): Part[] => state?.report?.parts ?? [];
const partOf = (id?: string): Part | undefined => parts().find((p) => p.id === id);
const nameOf = (p: Part): string => (p.buy && p.qty ? p.buy : words(p.id));

const wantImport = new Map<string, boolean>(); // what the user chose to see, by key
const idOfImport = (i: Imported): string => `import:${i.name}`;
/** A file shows by itself from when it was read until the next build; then the design has what it needs of it. */
const showsImport = (i: Imported): boolean => Boolean(i.key) && (wantImport.get(i.key) ?? (i.new && !i.used));

/** A part or an imported file: anything that can be pointed at. */
function thingOf(id?: string): { id: string; name: string; colour: string; detail: string } | undefined {
  const p = partOf(id), sizes = (size: readonly number[]) => `${size.map((v) => mm(v)).join(' × ')} mm`;
  if (p) return { id: p.id, name: nameOf(p), colour: p.color, detail: `${sizes(p.size)}${p.buy ? '' : `, ${mm(p.mass, 1)} g ${p.material}`}` };
  if (id && scene.added.has(id)) return { id, name: words(id), colour: GREY, detail: 'only in this scene' };
  const i = state?.imports.find((x) => idOfImport(x) === id), size = id && stage.sizeOf(id);
  return i && size ? { id: id!, name: i.file, colour: GREY, detail: `${sizes(size)}, imported` } : undefined;
}

/** Do something the server may refuse, and show why if it does. */
async function attempt<T>(work: () => Promise<T>): Promise<T | undefined> {
  try { return await work(); } catch (e) { tell(e instanceof Error ? e.message : String(e), true); return undefined; }
}

let quiet = 0;
function tell(text: string, bad = false): void {
  said.textContent = text;
  said.classList.toggle('bad', bad);
  clearTimeout(quiet);
  quiet = window.setTimeout(() => { said.textContent = ''; }, Math.max(9000, text.length * 90)); // time to read it
}

// -- colours follow the system ------------------------------------------------------------

function colourOf(name: string): string { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

function colours(): void {
  const of = colourOf;
  stage.setColours({ ground: of('--ground'), edge: of('--edge'), grid: of('--grid'), accent: of('--accent'), bad: of('--bad'), ink: of('--ink'), floor: of('--floor'), pale: of('--pale') });
}
matchMedia('(prefers-color-scheme: light)').addEventListener('change', colours);

// -- new state from the server ----------------------------------------------------------------

let loading = 0, fetching = false;

/** Fetch the parts that changed, then swap them in together so the design never shows half old, half new. */
async function loadParts(): Promise<void> {
  const turn = ++loading, now = state!;
  const report = now.report, files = now.imports.filter(showsImport).map((i) => ({ id: idOfImport(i), hash: i.key, color: GREY, shine: 0, buy: '', path: `/import/${i.key}` }));
  const all = [...parts().map((p) => ({ ...p, path: `/mesh/${p.id}?hash=${p.hash}` })), ...files], wanted = new Set(all.map((p) => p.id));
  const mark = (p: typeof all[number]): string => `${p.hash} ${p.color} ${p.shine ?? 0}`;
  const fresh = all.filter((p) => !stage.has(p.id, mark(p)));
  fetching = fresh.length > 0;
  renderStatus();
  const data = await Promise.all(fresh.map((p) => bytes(p.path).then(parse).catch(() => null)));
  if (turn !== loading) return; // something newer came in meanwhile
  stage.only(now.sketch && !now.working && !report ? new Set(files.map((f) => f.id)) : new Set([...wanted, ...scene.added, ...guide.added]));
  fresh.forEach((p, i) => { const mesh = data[i]; if (mesh) stage.put(p.id, mark(p), p.color, mesh, p.shine ?? 0); });
  if (picks.some((pick) => fresh.some((p) => p.id === pick.part) || !wanted.has(pick.part))) // faces are numbered anew
    void select(picks.filter((pick) => wanted.has(pick.part)).map(({ part }) => ({ part })));
  await loadRough(turn, now);
  if (turn !== loading) return;
  fetching = false;
  renderStatus();
  renderTarget();
  showHidden();
  cutRange();
  if (fresh.length && gapsOn) void loadGaps();
  if (tab === 'try') scene.again(); else if (tab === 'build') guide.again(); else if (Object.keys(moved).length) void pose();
}

const earlyMeshes = new Map<string, MeshData>(); // of the build or the file that is under way

/** What isn't finished yet: parts of a build that still runs, the sketched shapes they haven't replaced, and pieces of a file that is being read. */
async function loadRough(turn: number, now: State): Promise<void> {
  const idOf = (name: string) => name.slice(4, -11), done = new Set(now.sketch ? [] : now.report?.parts.map((p) => p.id)); // 001-lid-f2a65a.bin
  const wanted = [...now.early.filter((name) => !done.has(idOf(name))).map((name) => ({ key: `/early/${name}`, colour: `#${name.slice(-10, -4)}` })),
    ...(now.reading?.early ?? []).map((name) => ({ key: `/reading/${name}?of=${now.reading!.began}`, colour: GREY }))];
  for (const key of [...earlyMeshes.keys()]) if (!wanted.some((w) => w.key === key)) earlyMeshes.delete(key);
  const early = await Promise.all(wanted.map(async ({ key, colour }) => {
    const data = earlyMeshes.get(key) ?? await bytes(key).then(parse).catch(() => null);
    if (data) earlyMeshes.set(key, data);
    return data && { key, colour, data };
  }));
  if (turn !== loading) return;
  const names = [...new Set(now.sketch?.shapes.map((s) => s.name))], ids = new Set(now.early.map(idOf)), alike = [...ids].every((id) => names.includes(id));
  const left = (now.sketch?.shapes ?? []).filter((s) => !ids.size || (alike && !ids.has(s.name)));
  stage.setRough([...early.filter((e) => e !== null), ...left.map((shape) => ({ key: JSON.stringify(shape), colour: ROUGH[names.indexOf(shape.name) % ROUGH.length]!, shape }))]);
}

follow((next) => {
  const before = state;
  state = next;
  document.title = `${next.title} – xeode3d`;
  title.textContent = next.title;
  const seen = (s: State | null) => JSON.stringify([s?.report, s?.early, s?.sketch, s?.working, s?.imports, s?.reading?.early]);
  if (seen(before) !== seen(next)) void loadParts();
  render();
}, (up) => { linkUp = up; everUp ||= up; renderStatus(); renderBanner(); });

function render(): void {
  renderStatus();
  renderBanner();
  renderTabs();
  renderJoints();
  renderParts();
  renderImports();
  renderVersions();
  renderParams();
  renderComments();
  renderChecks();
  renderTests();
  renderTarget();
  if (state) strength.follow(state);
}

let ticking = 0;

/** How far the reading of a file is. The kernel says nothing until it has read all of the text, so until then the time has to do. */
function readingText(): string {
  const r = state?.reading;
  clearTimeout(ticking);
  if (!r) return '';
  ticking = window.setTimeout(renderStatus, 1000);
  const past = Math.max(0, Math.round(Date.now() / 1000 - r.began));
  return `Reading ${r.file}${r.total ? `: ${r.done} of ${r.total} solids` : r.takes > 5 ? `: ${past} s of about ${r.takes} s` : '…'}`;
}

function renderStatus(): void {
  const s = state, file = readingText();
  const [kind, text] = !linkUp ? (everUp ? ['off', 'Closed'] : ['busy', 'Connecting…'])
    : file ? ['busy', file] : s?.working || sending ? ['busy', 'Building…'] : fetching || scene.starting || guide.starting ? ['busy', 'Loading…'] : s?.failed || s?.problem ? ['bad', "Didn't build"] : s?.stale ? ['busy', 'Waiting to build'] : s?.report ? ['good', 'Up to date'] : ['idle', 'Nothing built yet'];
  status.className = `status ${kind}`;
  status.textContent = text!;
  const sketching = Boolean(s?.sketch?.shapes.length);
  rough.hidden = !sketching;
  empty.hidden = Boolean(s?.report || sketching || s?.early.length || s?.reading?.early.length || s?.imports.some(showsImport) || s?.failed || s?.problem || !s);
  if (!empty.hidden) empty.replaceChildren(file ? `${file}. Its solids appear here as they are ready.` : s?.working ? 'Building the first version…' : 'Nothing to show yet. Ask ChatGPT for a design, and it appears here while it is being made.');
}

function renderBanner(): void {
  const s = state, failed = s?.failed;
  if (everUp && !linkUp) {
    banner.replaceChildren(h('strong', {}, 'The viewer was closed.'), h('p', {}, 'Open it again from xeode, or with xeode3d view.'));
  } else if (s && (failed || s.problem)) {
    const where = [failed?.owner, failed?.line && `line ${failed.line}`].filter(Boolean).join(', ');
    const last = s.versions.at(-1), good = Object.fromEntries((s.report?.params ?? []).filter((p) => p.name in s.values && s.values[p.name] !== p.value).map((p) => [p.name, p.value]));
    banner.replaceChildren(
      h('strong', {}, "This change didn't build"),
      h('p', {}, `${where ? `${where}: ` : ''}${failed?.cause ?? s.problem}`),
      failed?.fix ? h('p', {}, `Try: ${failed.fix}`) : '',
      s.report && last ? h('p', { className: 'faint' }, `You are still looking at version ${last.n}.`) : '',
      Object.keys(good).length ? h('button', { on: { click: () => setParams(good) } }, icon('back'), 'Undo the change') : '');
  } else { banner.hidden = true; return; }
  banner.hidden = false;
}

// -- parts -----------------------------------------------------------------------------------------

function showHidden(): void {
  const aside = tab === 'model' ? [] : (state?.imports ?? []).map(idOfImport); // a file that is shown by itself isn't in the scene, nor in a step
  const gone = new Set(alone.length ? parts().map((p) => p.id).filter((id) => !alone.includes(id)) : hidden);
  stage.setHidden(new Set([...gone, ...[...guide.added].filter((name) => gone.has(name.split(/[/*]/)[0]!)), ...scene.out, ...guide.out, ...aside]));
}

function hide(ids: string[]): void {
  alone = [];
  const all = ids.every((id) => hidden.has(id));
  for (const id of ids) if (all) hidden.delete(id); else hidden.add(id);
  showHidden();
  renderParts();
}

function isolate(ids: string[]): void {
  alone = String(alone) === String(ids) ? [] : ids;
  showHidden();
  renderParts();
  stage.fit();
}

function renderParts(): void {
  const chosen = new Set(picks.map((p) => p.part));
  const row = ([p, ...more]: [Part, ...Part[]]) => {
    const same = [p, ...more], ids = same.map((q) => q.id), these = ids.map((part) => ({ part })), count = same.reduce((sum, q) => sum + q.qty, 0);
    const off = ids.every((id) => alone.length ? !alone.includes(id) : hidden.has(id));
    const trouble = !p.valid && p.kind !== 'import' ? 'broken surface' : p.pieces > p.expected && !p.buy ? `${p.pieces} loose pieces` : '';
    return h('li', { className: `${ids.every((id) => chosen.has(id)) ? 'chosen' : ''}${off ? ' off' : ''}` },
      h('button', { className: 'name', title: 'Click to select, double-click to show it alone', on: { click: (e: MouseEvent) => void select(e.shiftKey || e.metaKey ? [...picks, ...these] : these), dblclick: () => isolate(ids) } },
        h('i', { style: `background:${p.color}` }), h('span', {}, nameOf(p)), trouble && h('em', {}, trouble), count !== 1 && h('small', {}, count ? `×${count}` : 'comes with it')),
      h('button', { className: 'eye', title: off ? 'Show' : 'Hide', 'aria-label': `${off ? 'Show' : 'Hide'} ${ids.map(words).join(', ')}`, on: { click: () => hide(ids) } }, icon(off ? 'hidden' : 'eye')));
  };
  const made = parts().filter((p) => !p.buy).map((p): [Part] => [p]), groups = new Map<string, [Part, ...Part[]]>();
  for (const p of parts()) if (p.buy) { const key = p.qty ? p.buy : p.id, found = groups.get(key); if (found) found.push(p); else groups.set(key, [p]); } // the same thing in the shop has one line
  const bought = [...groups.values()];
  partList.replaceChildren(...made.map(row), ...(bought.length ? [h('li', { className: 'head' }, 'To buy'), ...bought.map(row)] : []),
    ...(alone.length || hidden.size ? [h('li', {}, h('button', { className: 'link', on: { click: () => { alone = []; hidden.clear(); showHidden(); renderParts(); stage.fit(); } } }, 'Show everything'))] : []));
  partsBox.hidden = !parts().length;
}

function renderImports(): void {
  const chosen = new Set(picks.map((p) => p.part)), all = state?.imports ?? [];
  importsBox.hidden = !all.length;
  importList.replaceChildren(...all.map((i) => {
    const on = showsImport(i), id = idOfImport(i), show = (want: boolean) => { wantImport.set(i.key, want); if (!want && chosen.has(id)) void select([]); renderImports(); renderStatus(); void loadParts(); };
    return h('li', { className: `${chosen.has(id) ? 'chosen' : ''}${on ? '' : ' off'}` },
      h('button', { className: 'name', title: i.key ? 'Click to select' : 'xeode3d reads it when the design first needs it', on: { click: () => { if (!i.key) return; if (on) void select([{ part: id }]); else show(true); } } },
        h('i', { style: `background:${GREY}` }), h('span', {}, i.file), h('small', {}, i.file === state?.reading?.file ? 'reading…' : i.used ? 'in the design' : i.key ? '' : 'not read yet')),
      i.key && h('button', { className: 'eye', title: on ? 'Hide' : 'Show the file by itself', 'aria-label': `${on ? 'Hide' : 'Show'} ${i.file}`, on: { click: () => show(!on) } }, icon(on ? 'eye' : 'hidden')));
  }));
}

// -- selecting ----------------------------------------------------------------------------------------

async function select(next: Pick[]): Promise<void> {
  const turn = ++pickTurn;
  picks = next.filter((p, i) => next.findIndex((q) => q.part === p.part && q.triangle === p.triangle) === i);
  places = picks.map(({ part, point }) => ({ part, point }));
  stage.showPicked(picks as Hit[]);
  renderParts();
  renderImports();
  renderTarget();
  const found = await attempt(() => send<Place[]>('/look', { selected: picks, camera: stage.view() }));
  if (turn !== pickTurn || !found) return;
  places = found;
  renderTarget();
}

stage.onPick = (hit, more) => void (tool === 'strength' ? strength.click(hit) : select(hit && !scene.added.has(hit.part) ? (more ? [...picks, hit] : [hit]) : more ? picks : []));
stage.onHover = (id, x, y) => {
  const p = thingOf(id ?? undefined), frame = canvas.getBoundingClientRect();
  tip.hidden = !p;
  if (p) { tip.textContent = p.name; tip.style.transform = `translate(${x - frame.left + 14}px, ${y - frame.top + 16}px)`; }
};
let settle = 0;
stage.onMoved = () => {
  clearTimeout(settle);
  settle = window.setTimeout(() => { if (linkUp) void send('/look', { selected: picks, camera: stage.view() }).catch(() => {}); }, 700);
};

function renderTarget(): void {
  const first = places[0], p = thingOf(first?.part), more = places.length - 1;
  target.replaceChildren(...(p && first ? [
    h('div', { className: 'what' }, h('i', { style: `background:${p.colour}` }), h('strong', {}, p.name), more > 0 && h('small', {}, `and ${more} more`),
      h('button', { className: 'eye', title: 'Clear the selection (Esc)', 'aria-label': 'Clear the selection', on: { click: () => void select([]) } }, icon('close'))),
    h('p', {}, first.about ?? 'all of it'),
    h('p', { className: 'faint' }, p.detail),
  ] : [h('div', { className: 'what' }, h('strong', {}, 'The whole design')), h('p', { className: 'faint' }, 'Click a part or a face to talk about just that.')]));
  askButton.hidden = !state?.asks;
  saveButton.className = state?.asks ? '' : 'main';
  const { doing, reply } = state?.chat ?? { doing: '', reply: '' };
  chat.hidden = !doing && !reply;
  chat.className = `chat ${doing}`;
  chat.replaceChildren(doing === 'working' ? 'ChatGPT is working…' : doing === 'waiting' ? 'xeode has a question for you in the terminal.' : reply);
  say.placeholder = p ? 'What should change here?' : 'What should change?';
}

async function comment(ask: boolean): Promise<void> {
  const text = say.value.trim();
  if (!text) { say.focus(); return; }
  const made = await attempt(() => send<Comment>('/comments', { ...(picks[0] ?? {}), text, camera: stage.view(), ask }));
  if (!made) return;
  say.value = '';
  tell(ask ? (state?.chat.doing ? 'ChatGPT gets this when it finishes what it is doing.' : 'Sent to ChatGPT.') : state?.asks ? 'Saved.' : 'Saved. In your chat, say: apply my comments');
}
askButton.onclick = () => void comment(true);
saveButton.onclick = () => void comment(false);
say.onkeydown = (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); void comment(Boolean(state?.asks)); }
  if (e.key === 'Escape') canvas.focus();
};

function renderComments(): void {
  const all = [...(state?.comments ?? [])].sort((a, b) => Number(a.done) - Number(b.done) || b.id - a.id);
  commentsBox.hidden = !all.length;
  commentList.replaceChildren(...all.slice(0, 60).map((c) => h('li', { className: `${c.done ? 'done' : ''}${c.id === openComment ? ' chosen' : ''}` },
    h('button', { className: 'name', title: 'Show the place', on: { click: () => goTo(c) } }, h('b', {}, c.id), h('span', {}, c.text, h('small', {}, [c.part ? words(c.part.replace('import:', 'imported ')) : 'whole design', c.about, ago(c.time)].filter(Boolean).join(' · ')))),
    h('button', { className: 'eye', title: c.done ? 'Open again' : 'Done', 'aria-label': c.done ? 'Open again' : 'Mark as done', on: { click: () => void attempt(() => send(`/comments/${c.id}`, { done: !c.done })) } }, icon(c.done ? 'back' : 'check')),
    h('button', { className: 'eye', title: 'Delete', 'aria-label': 'Delete the comment', on: { click: () => void attempt(() => remove(`/comments/${c.id}`)) } }, icon('close')))));
  stage.setPins(all.filter((c) => !c.done && c.point && (c.part ? thingOf(c.part) && !guide.out.has(c.part) : tab !== 'build')).map((c) => ({ id: c.id, part: c.part, point: c.point!, label: String(c.id), chosen: c.id === openComment })));
}

function goTo(c: Comment): void {
  openComment = openComment === c.id ? 0 : c.id;
  if (openComment && c.camera) stage.goTo(c.camera);
  if (openComment && thingOf(c.part)) void select([{ part: c.part! }]);
  renderComments();
}
stage.onPin = (id) => { const c = state?.comments.find((x) => x.id === id); if (c) goTo(c); };

// -- dimensions: changed here, built here, no tokens ----------------------------------------------------------

let sending = false, waiting: Record<string, Value> = {};

/** One build at a time. Changes made meanwhile go together in the next one. */
async function setParams(values: Record<string, Value>): Promise<void> {
  waiting = { ...waiting, ...values };
  if (sending) return;
  sending = true;
  renderStatus();
  while (Object.keys(waiting).length) {
    const now = waiting;
    waiting = {};
    await send('/params', { values: now }).catch(() => {}); // the banner says what went wrong
  }
  sending = false;
  renderStatus();
}

function field(p: Param): HTMLElement {
  const value = (): Value => state?.values[p.name] ?? p.value;
  const reset = h('button', { className: 'link', title: `Back to ${p.default}`, on: { click: () => void setParams({ [p.name]: p.default }) } }, 'reset');
  const head = h('div', { className: 'row' }, h('label', { htmlFor: `p-${p.name}`, title: p.note }, words(p.name)), reset, h('span', { className: 'space' }));
  const box = h('div', { className: 'param' }, head);
  let show = (): void => {};
  if (typeof p.default === 'boolean' || p.choices) {
    const input = p.choices ? h('select', { id: `p-${p.name}` }, ...p.choices.map((c) => h('option', { value: String(c) }, words(String(c))))) : h('input', { id: `p-${p.name}`, type: 'checkbox' });
    input.onchange = () => void setParams({ [p.name]: p.choices ? p.choices[(input as HTMLSelectElement).selectedIndex]! : (input as HTMLInputElement).checked });
    head.append(input);
    show = () => { if (input instanceof HTMLSelectElement) input.value = String(value()); else input.checked = Boolean(value()); };
  } else {
    const whole = Number.isInteger(p.default) && (p.unit === '' || Number.isInteger(p.min ?? 0)), span = p.min !== null && p.max !== null ? p.max - p.min : 0;
    const step = span ? (span > 20 ? 1 : span > 4 ? 0.5 : 0.1) : whole ? 1 : 0.1;
    const number = h('input', { id: `p-${p.name}`, type: 'number', step: 'any', ...(p.min === null ? {} : { min: String(p.min) }), ...(p.max === null ? {} : { max: String(p.max) }) });
    const slide = span ? h('input', { type: 'range', min: String(p.min), max: String(p.max), step: String(step), 'aria-label': words(p.name) }) : null;
    const set = (text: string) => {
      const v = Number(text);
      if (text === '' || !Number.isFinite(v) || text === mm(Number(value()), 4)) return show();
      void setParams({ [p.name]: Math.min(Math.max(v, p.min ?? -Infinity), p.max ?? Infinity) });
    };
    number.onchange = () => set(number.value);
    head.append(number, h('small', {}, p.unit));
    if (slide) {
      slide.oninput = () => { number.value = slide.value; };
      slide.onchange = () => set(slide.value);
      box.append(slide);
    }
    show = () => { if (document.activeElement !== number || !sending) number.value = mm(Number(value()), 4); if (slide && document.activeElement !== slide) slide.value = String(value()); };
  }
  if (p.note) box.append(h('p', { className: 'faint' }, p.note));
  updates.push(() => { reset.hidden = value() === p.default; show(); });
  return box;
}

let updates: (() => void)[] = [], fields = '';
function renderParams(): void {
  const list = state?.report?.params ?? [], shape = JSON.stringify(list.map(({ value: _, ...rest }) => rest));
  if (shape !== fields) { // the fields themselves changed, so make them anew; otherwise keep what is being typed
    fields = shape;
    updates = [];
    paramList.replaceChildren(...list.map(field));
  }
  updates.forEach((update) => update());
  paramsBox.hidden = !list.length;
}

// -- tabs and joints ----------------------------------------------------------------------------------------------

const TABS = { model: 'Model', try: 'Try it', build: 'Build it' };
type Tab = keyof typeof TABS;
let tab: Tab = 'model';

function renderTabs(): void {
  const offered = (Object.keys(TABS) as Tab[]).filter((t) => t === 'model' || state?.tabs.includes(t));
  if (tab !== 'model' && (!offered.includes(tab) || !state?.report)) return show('model'); // which comes back here
  tabs.hidden = !state?.report || offered.length < 2;
  tabs.replaceChildren(...offered.map((t) => h('button', { role: 'tab', 'aria-selected': String(t === tab), 'aria-pressed': String(t === tab), on: { click: () => show(t) } }, TABS[t])));
  document.body.dataset.tab = tab;
  if (tab === 'try') scene.open(`${state!.report!.fingerprint} ${state!.scene}`);
  if (tab === 'build') void guide.open(`${state!.report!.fingerprint} ${state!.guide}`);
}

function show(next: Tab): void {
  if (next === tab) return;
  if (tool && tool !== 'section') use(tool); // the others say nothing about parts that move
  if (tab === 'try') { stage.pulls = () => false; scene.close(); }
  if (tab === 'build') guide.close();
  tab = next;
  moved = {};
  stage.unpose();
  if (tab === 'try') stage.pulls = (id) => scene.pulls(id);
  void loadParts(); // without what the last tab added
  render();
}

let moved: Record<string, number> = {}, posing = false; // joints that were moved in the Model tab

/** Ask where the parts are now, one question at a time. */
async function pose(): Promise<void> {
  if (posing) return;
  posing = true;
  for (let asked = ''; tab === 'model' && asked !== JSON.stringify(moved);) {
    asked = JSON.stringify(moved);
    const found = await send<{ groups: string[][]; at: number[][] }>('/pose', { joints: moved }).catch(() => null); // where a loop of joints can't go, the parts stay
    if (found && tab === 'model') stage.poseBy(found.groups, found.at);
  }
  posing = false;
  renderJoints();
}

async function moveJoint(id: string, value: number | null): Promise<void> {
  if (value === null) delete moved[id]; else moved[id] = value;
  renderJoints();
  await pose();
}

function renderJoints(): void {
  const tests = (state?.report?.motion ?? []).filter((t) => !t.problem);
  jointsBox.hidden = tab !== 'model' || !tests.length;
  joints.set(tests.map((t) => ({ id: t.joint, kind: t.kind, range: t.stuck ?? t.range })));
  for (const t of tests) joints.show(t.joint, moved[t.joint] ?? 0, t.joint in moved);
}

// -- versions ---------------------------------------------------------------------------------------------------

function renderVersions(): void {
  const all = [...(state?.versions ?? [])].reverse(), current = all[0]?.n;
  versionsBox.hidden = !all.length;
  versionList.replaceChildren(...all.map((v) => h('li', { className: v.n === current ? 'chosen' : '' }, h('b', {}, v.n), h('span', {}, v.reason, h('small', {}, `${ago(v.time)}${v.built ? '' : ' · not built'}`,
    v.n !== current && h('button', { className: 'link', title: 'The version you have now is kept', on: { click: () => void attempt(() => send('/revert', { n: v.n })) } }, 'Go back'))))));
}

// -- checks --------------------------------------------------------------------------------------------------------

let gapsOn = false, gaps: (Gaps & { limit: number }) | null = null;

/** Screws and inserts are meant to sit close, so only parts that are made can be too tight. */
const isTight = (g: Gaps['gaps'][number]): boolean => g.gap > 0.001 && g.gap < TIGHT && !partOf(g.a)?.buy && !partOf(g.b)?.buy;

async function loadGaps(): Promise<void> {
  gaps = (await attempt(() => send<Gaps & { limit: number }>('/gaps'))) ?? null;
  renderChecks();
}

function renderChecks(): void {
  const rows: HTMLElement[] = [], pair = (a: string, b: string) => `${words(a)} and ${words(b)}`;
  const row = (text: string, ids: string[], bad: boolean) => h('li', { className: bad ? 'bad' : '' }, h('button', { className: 'name', on: { click: () => void select(ids.map((part) => ({ part }))) } }, h('span', {}, text)));
  for (const o of state?.report?.overlaps ?? []) rows.push(row(`${pair(o.a, o.b)} overlap by ${mm(o.volume)} mm³`, [o.a, o.b], true));
  for (const t of state?.report?.motion ?? []) {
    const unit = t.kind === 'slider' ? ' mm' : '°';
    if (t.problem) rows.push(row(t.problem, [], true));
    if (t.stuck) rows.push(row(`${words(t.joint)} only goes from ${mm(t.stuck[0], 1)} to ${mm(t.stuck[1], 1)}${unit}, since its joints form a loop`, [], true));
    for (const hit of t.hits ?? []) {
      const go = () => { show('model'); void select([hit.a, hit.b].map((part) => ({ part }))); void moveJoint(t.joint, hit.worst); };
      rows.push(h('li', { className: 'bad' }, h('button', { className: 'name', title: 'Show it', on: { click: go } }, h('span', {}, `${words(t.joint)}: ${words(hit.a)} runs into ${words(hit.b)} at ${mm(hit.from, 1)}${unit}`))));
    }
  }
  if (gapsOn && gaps) {
    for (const [id, thin] of Object.entries(gaps.thin)) if (thin && thin.mm < gaps.limit) rows.push(row(`${words(id)} has a wall of only ${mm(thin.mm)} mm`, [id], true));
    for (const g of [...gaps.gaps].sort((a, b) => a.gap - b.gap)) {
      const tight = isTight(g);
      rows.push(row(g.gap <= 0.001 ? `${pair(g.a, g.b)} touch` : `${pair(g.a, g.b)}: ${mm(g.gap)} mm apart${tight ? ', tight' : ''}`, [g.a, g.b], tight));
    }
    if (!rows.length) rows.push(h('li', {}, h('span', {}, 'No parts are close to each other, and no wall is thin.')));
  } else if (gapsOn) rows.push(h('li', {}, h('span', { className: 'faint' }, 'Measuring…')));
  checksBox.hidden = !rows.length || tab !== 'model';
  checkList.replaceChildren(...rows);
  stage.setTies(gapsOn && gaps ? gaps.gaps.filter((g) => g.gap > 0.001).map((g) => ({ a: g.a, b: g.b, from: g.from, to: g.to, label: `${mm(g.gap)}`, bad: isTight(g) })) : []);
}

/** The tests in the project's tests folder. A click shows what one finds, and runs it if nobody has yet. */
function renderTests(): void {
  const all = state?.tests ?? [], late = all.filter((t) => t.test && t.ok === null);
  const row = (t: Saved) => h('li', { className: t.ok === false ? 'bad' : '' }, h('button', { className: 'name', title: 'Show it', on: { click: () => void showTest(t) } }, h('span', {}, words(t.name), h('small', {}, t.said))),
    t.test && h('button', { className: 'eye', title: 'Forget this test', 'aria-label': `Forget ${words(t.name)}`, on: { click: () => void attempt(() => remove(`/tests/${t.name}`)) } }, icon('close')));
  testsBox.hidden = !all.length || tab !== 'model';
  testList.replaceChildren(...all.map(row), ...(late.length > 1 ? [h('li', {}, h('button', { className: 'link', on: { click: () => void runAll(late) } }, 'Run those that have not run'))] : []));
}

async function showTest({ name, test }: Saved): Promise<void> {
  if (!test) return;
  if ('part' in test) {
    if (tool !== 'strength') use('strength');
    return strength.load(test, name);
  }
  if (tool) use(tool);
  const found = await attempt(() => send<Moved>('/test', { test }));
  if (!found) return;
  moved = { ...found.pose };
  if (found.parts) void select(found.parts.map((part) => ({ part })));
  tell(found.rows.map((row) => row.replace(/N\/mm2/g, 'N/mm²')).join('. '), !found.ok);
  renderJoints();
  await pose();
}

async function runAll(tests: Saved[]): Promise<void> {
  for (const { test } of tests) await attempt(() => send('/test', { test }));
}

// -- tools -------------------------------------------------------------------------------------------------------------

type Tool = 'explode' | 'section' | 'measure' | 'gaps' | 'strength';
let axis: Axis = 'y', cutAt: number | null = null, flipped = false, spread = 0, tool: Tool | '' = '';
const buttons = {} as Record<Tool, HTMLButtonElement>;
const cutSlider = h('input', { type: 'range', step: 'any', 'aria-label': 'Where to cut' }), cutText = h('small', { className: 'wide' });
const axes = (['x', 'y', 'z'] as Axis[]).map((a) => h('button', { title: `Cut along ${a.toUpperCase()}`, on: { click: () => { axis = a; cutAt = null; applyCut(); } } }, a.toUpperCase()));
const spreadSlider = h('input', { type: 'range', min: '0', max: '1.5', step: '0.01', 'aria-label': 'How far apart' });
spreadSlider.oninput = () => { spread = Number(spreadSlider.value); stage.explode(spread); };
cutSlider.oninput = () => { cutAt = Number(cutSlider.value); applyCut(); };

function cutRange(): void { if (tool === 'section') applyCut(); }

function applyCut(): void {
  const box = stage.whole(tab === 'build'), low = box.min[axis], high = box.max[axis], pad = (high - low) * 0.001;
  cutAt = Math.min(Math.max(cutAt ?? (low + high) / 2, low), high);
  Object.assign(cutSlider, { min: String(low + pad), max: String(high - pad) });
  cutSlider.value = String(cutAt);
  cutText.textContent = `${axis.toUpperCase()} = ${mm(cutAt, 1)} mm`;
  axes.forEach((b, i) => b.setAttribute('aria-pressed', String('xyz'[i] === axis)));
  stage.setCut({ axis, at: cutAt, flip: flipped });
}

function use(next: Tool): void {
  const was = tool;
  tool = was === next ? '' : next;
  if (was === 'section') stage.setCut(null);
  if (was === 'measure') stage.setMeasuring(false);
  if (was === 'explode') { spread = 0; stage.explode(0); }
  if (was === 'gaps') { gapsOn = false; renderChecks(); }
  if (was === 'strength') { strength.close(); askBox.hidden = false; }
  if (tool === 'section') applyCut();
  if (tool === 'measure') { void select([]); stage.setMeasuring(true); }
  if (tool === 'explode') { spread = 0.6; spreadSlider.value = '0.6'; stage.explode(spread); }
  if (tool === 'gaps') { gapsOn = true; gaps = null; renderChecks(); void loadGaps(); }
  if (tool === 'strength') {
    const part = partOf(picks[0]?.part)?.id ?? '';
    moved = {};
    stage.unpose();
    renderJoints();
    void select([]);
    askBox.hidden = true; // clicks are about the test now
    strength.open(part);
  }
  for (const [name, button] of Object.entries(buttons)) button.setAttribute('aria-pressed', String(name === tool));
  popover.hidden = tool !== 'section' && tool !== 'explode';
  if (tool === 'section') popover.replaceChildren(h('div', { className: 'pick' }, ...axes), cutSlider, cutText, h('button', { className: 'eye', title: 'Other half', 'aria-label': 'Show the other half', on: { click: () => { flipped = !flipped; applyCut(); } } }, icon('flip')));
  if (tool === 'explode') popover.replaceChildren(h('small', {}, 'Together'), spreadSlider, h('small', {}, 'Apart'));
}

stage.onMeasured = (text) => { reading.hidden = !text; reading.textContent = text; };
const looks: [string, string, string][] = [['iso', '3D', '1'], ['front', 'Front', '2'], ['right', 'Right', '3'], ['top', 'Top', '4']];
const toolNames: [Tool, string, string][] = [['explode', 'Explode', 'E'], ['section', 'Cut', 'X'], ['measure', 'Measure', 'M'], ['gaps', 'Gaps', 'G'], ['strength', 'Strength', 'S']];
tools.append(
  h('div', { className: 'pick' }, ...looks.map(([name, text, letter]) => h('button', { title: `${text} view (${letter})`, on: { click: () => stage.look(name) } }, text))),
  h('button', { title: 'Show all of it (F)', 'aria-label': 'Fit', on: { click: () => stage.fit() } }, icon('fit'), h('span', {}, 'Fit')),
  h('span', { className: 'line' }),
  ...toolNames.map(([name, text, letter]) => (buttons[name] = h('button', { className: name === 'section' ? '' : 'still', title: `${text} (${letter})`, 'aria-label': text, 'aria-pressed': 'false', on: { click: () => use(name) } }, icon(name), h('span', {}, text)))));

addEventListener('keydown', (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey || (e.target instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName))) return;
  const key = e.key.toLowerCase(), chosen = [...new Set(picks.map((p) => p.part))];
  const view = looks.find(([, , letter]) => letter === key), named = toolNames.find(([, , letter]) => letter.toLowerCase() === key);
  if (view) stage.look(view[0]);
  else if (tab === 'try' && key === ' ') scene.toggle();
  else if (tab === 'try' && key === 'r') scene.restart();
  else if (tab === 'build' && (key === 'arrowright' || key === 'arrowleft')) guide.go(key === 'arrowright' ? 1 : -1);
  else if (tab === 'build' && key === ' ') guide.again(true);
  else if (tab !== 'model' && named && named[0] !== 'section') return;
  else if (named) use(named[0]);
  else if (key === 'f') stage.fit();
  else if (key === 'h' && chosen.length) hide(chosen);
  else if (key === 'i' && chosen.length) isolate(chosen);
  else if (key === 'c') say.focus();
  else if (key === 'escape') { if (tool) use(tool); else void select([]); }
  else return;
  e.preventDefault();
});

colours();
render();
Object.assign(window, { stage }); // for our own tests, which click where a part is drawn
