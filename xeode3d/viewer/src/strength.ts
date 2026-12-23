/** The strength test of one part: what holds it, what pushes on it, and what comes of that. */
import { bytes, parseSkin, remove, send } from './api';
import type { Face, Found, State, StressTest, Vec } from './api';
import { h, icon, mm, words } from './dom';
import { HEAT } from './stage';
import type { Hit, Stage } from './stage';

const WAYS: [string, Vec | 1 | -1][] = [['down', [0, 0, -1]], ['up', [0, 0, 1]], ['to the right', [1, 0, 0]], ['to the left', [-1, 0, 0]], ['to the back', [0, 1, 0]], ['to the front', [0, -1, 0]],
  ['into the face', 1], ['out of the face', -1]];
const FACTOR = 2; // times the load, that a part should hold
const GRAVITY = 9.81;

/** The faces that hold the part, or those that one force is spread over. */
interface Field { faces: Face[]; box: HTMLElement; chips: HTMLElement; newtons?: HTMLInputElement; way?: HTMLSelectElement; weight?: HTMLElement; own?: Vec }

export class Strength {
  readonly box = h('section', { className: 'strength', hidden: true });
  part = '';
  private state: State | null = null;
  private held: Field;
  private loads: Field[] = [];
  private active: Field | null; // which one a click on the design is for. While a result shows, none is
  private found: Found | null = null;
  private turn = 0; // of the last question to the server, since answers can come late
  private readonly prompt = h('p');
  private readonly name = h('strong');
  private readonly form = h('div', { className: 'form' });
  private readonly fields = h('div', { className: 'form' });
  private readonly material = h('select', { 'aria-label': 'Material' });
  private readonly up = h('select', { 'aria-label': 'How it lies in the printer' }, ...[['', 'as it is exported'], ['z', 'with Z up'], ['x', 'with X up'], ['y', 'with Y up']].map(([value, text]) => h('option', { value }, text)));
  private readonly layers = h('span', { className: 'row' }, 'printed', this.up);
  private readonly factor = h('input', { type: 'number', min: '0.1', step: 'any', value: String(FACTOR), 'aria-label': 'Safety factor' });
  private readonly go = h('button', { className: 'main', on: { click: () => void this.run() } }, 'Test');
  private readonly said = h('p', { className: 'said', role: 'status' });
  private readonly result = h('div', { className: 'result', role: 'status' });

  /** alone: shows only one part, or all of them. */
  constructor(private readonly stage: Stage, private readonly alone: (part: string) => void, private readonly colours: () => { held: string; pushed: string }) {
    this.held = this.active = this.field('Held still');
    for (const input of [this.material, this.up, this.factor]) input.onchange = () => this.changed();
    this.form.append(this.fields, h('div', { className: 'row wrap' }, 'Made of', this.material, this.layers), h('div', { className: 'row' }, 'Should hold', this.factor, 'times this load'),
      h('div', { className: 'row' }, this.go, h('button', { className: 'link', on: { click: () => { this.loads.push(this.field('Pushed', true)); this.show(this.loads.at(-1)); } } }, 'Another load')));
    this.box.append(h('div', { className: 'row' }, h('h2', {}, 'Strength test'), h('span', { className: 'space' }), this.name, h('button', { className: 'link', on: { click: () => this.choose('') } }, 'other part')),
      this.prompt, this.form, this.said, this.result);
  }

  // -- the part and its faces ----------------------------------------------------------

  /** Start with a part, or let the user click one. */
  open(part: string): void {
    this.box.hidden = false;
    this.choose(part || (this.state?.report?.parts.length === 1 ? this.state.report.parts[0]!.id : ''));
  }

  close(): void {
    this.choose('');
    this.box.hidden = true;
  }

  private choose(part: string): void {
    this.turn += 1;
    this.part = part;
    this.held = this.field('Held still');
    this.loads = part ? [this.field('Pushed', true)] : [];
    this.material.value = this.madeOf();
    this.up.value = '';
    this.factor.value = String(FACTOR);
    this.alone(part);
    this.tell('');
    this.show(this.held);
  }

  private madeOf(): string {
    const name = this.state?.report?.parts.find((p) => p.id === this.part)?.material ?? '';
    return this.state?.materials.some((m) => m.name === name) ? name : '';
  }

  private field(title: string, force = false): Field {
    const chips = h('div', { className: 'faces' });
    const made: Field = { faces: [], chips, box: h('div', { className: 'field', on: { click: () => { if (this.active !== made) this.show(made); } } }, h('div', { className: 'row' }, h('i', { className: force ? 'pushed' : 'held' }), h('b', {}, title), h('span', { className: 'space' })), chips) };
    if (force) {
      made.newtons = h('input', { type: 'number', min: '0', step: 'any', value: '50', 'aria-label': 'Newtons' });
      made.way = h('select', { 'aria-label': 'Which way' }, ...WAYS.map(([name], i) => h('option', { value: String(i) }, name)));
      made.weight = h('small');
      made.newtons.onchange = made.way.onchange = () => this.changed();
      made.box.append(h('div', { className: 'row' }, made.newtons, 'N', made.way));
      made.box.firstElementChild!.append(made.weight, h('button', { className: 'eye', title: 'Leave out this load', 'aria-label': 'Leave out this load', on: { click: (e: Event) => { e.stopPropagation(); this.loads = this.loads.filter((l) => l !== made); this.show(this.loads[0] ?? this.held); } } }, icon('close')));
    }
    return made;
  }

  /** What a click on the design does: choose the part, or add a face to the field that is on, or take it out. */
  async click(hit: Hit | null): Promise<void> {
    if (!hit) return;
    if (!this.part) {
      if (this.state?.report?.parts.some((p) => p.id === hit.part)) this.choose(hit.part);
      return;
    }
    const { active } = this, { triangle } = hit, inside = (f: Face) => triangle !== undefined && f.runs?.some(([first, end]) => triangle >= first && triangle < end);
    if (hit.part !== this.part || triangle === undefined) return;
    if (!active) { this.stage.probe(hit.point); return; }
    const old = active.faces.find(inside);
    if (old) { active.faces = active.faces.filter((f) => f !== old); return this.changed(); }
    await this.add([triangle], active, inside);
  }

  /** Ask what some faces are, and put them in a field, instead of those that `instead` holds for in any field. */
  private async add(picks: (string | number)[], field: Field, instead: (face: Face) => unknown): Promise<void> {
    const turn = this.turn, found = await this.attempt(() => send<Face[]>('/faces', { part: this.part, picks }));
    if (!found || turn !== this.turn) return;
    const [bad] = found.filter((f) => f.problem);
    if (bad) { this.tell(bad.problem!, true); return; }
    for (const f of [this.held, ...this.loads]) f.faces = f.faces.filter((face) => !instead(face));
    field.faces.push(...found);
    this.changed();
  }

  /** Something about the test is different, so its result no longer counts. */
  private changed(): void {
    this.turn += 1;
    this.tell('');
    this.show();
  }

  private show(active: Field = this.active ?? this.loads[0] ?? this.held): void {
    this.active = active;
    this.found = null;
    this.result.replaceChildren();
    this.stage.setLoad('', null);
    this.render();
  }

  private render(): void {
    const { active, held, loads, part } = this, all = [held, ...loads];
    this.name.textContent = words(part);
    this.name.nextElementSibling!.toggleAttribute('hidden', !part || (this.state?.report?.parts.length ?? 0) < 2);
    this.prompt.textContent = part ? '' : 'Click the part to test.';
    this.prompt.hidden = Boolean(part);
    this.form.hidden = !part;
    const hint = (f: Field) => (f === held ? 'Click what holds it, such as its screw holes or the face against the wall.' : 'Click the faces that the load is on.');
    for (const f of all) {
      f.box.classList.toggle('on', f === active);
      f.chips.replaceChildren(...f.faces.map((face) => this.chip(f, face)), ...(f.faces.length ? [] : [h('p', { className: 'faint' }, f === active ? hint(f) : f === held ? 'Nothing yet.' : 'Click here, then on the faces that the load is on.')]));
      if (!f.newtons || !f.way) continue;
      const round = f.faces.some((face) => !face.flat); // then nobody knows which way is into it
      f.way.querySelectorAll('option').forEach((o) => { o.disabled = round && typeof WAYS[Number(o.value)]?.[1] === 'number'; });
      if (f.way.selectedOptions[0]?.disabled) f.way.value = '0';
      f.box.querySelector('.eye')!.toggleAttribute('hidden', loads.length < 2);
      f.weight!.textContent = `about ${mm(Number(f.newtons.value) / GRAVITY, 1)} kg`;
    }
    if (this.fields.children.length !== all.length || all.some((f, i) => this.fields.children[i] !== f.box)) this.fields.replaceChildren(...all.map((f) => f.box));
    this.layers.hidden = !this.state?.materials.find((m) => m.name === this.material.value)?.layered;
    this.go.disabled = !held.faces.length || !loads.length || loads.some((l) => !l.faces.length || !(Number(l.newtons!.value) > 0)) || !(Number(this.factor.value) > 0);
    const { held: blue, pushed: orange } = this.colours();
    this.stage.setMarks(part ? all.flatMap((f) => f.faces.filter((face) => face.runs).map((face) => ({ part, runs: face.runs!, colour: f === held ? blue : orange, plain: Boolean(this.found), push: f === held ? undefined : this.force(f, 1) }))) : []);
  }

  private chip(field: Field, face: Face): HTMLElement {
    return h('span', { className: `face${face.problem ? ' bad' : ''}` }, face.problem ?? face.about,
      face.like && h('button', { className: 'link', title: face.like.about, on: { click: () => void this.add([face.like!.word], field, (f) => f.like?.word === face.like!.word) } }, `all ${face.like.about.split(' ')[0]}`),
      h('button', { className: 'eye', 'aria-label': `Leave out ${face.about ?? face.word}`, on: { click: () => { field.faces = field.faces.filter((f) => f !== face); this.changed(); } } }, icon('close')));
  }

  // -- the test --------------------------------------------------------------------------

  /** A force as a test has it: a direction in newtons, or a number that pushes into the face. */
  private force(field: Field, newtons = Number(field.newtons!.value)): Vec | number {
    const way = field.own && field.way!.value === 'own' ? field.own : WAYS[Number(field.way!.value)]![1];
    return typeof way === 'number' ? way * newtons : way.map((v) => v * newtons) as Vec;
  }

  private test(): StressTest {
    return {
      part: this.part, fix: this.held.faces.map((f) => f.word), push: Object.fromEntries(this.loads.map((l) => [l.faces.map((f) => f.word).join('+'), this.force(l)])),
      material: this.material.value, up: this.up.value as StressTest['up'], factor: Number(this.factor.value),
    };
  }

  /** Show a saved test, and what it finds. */
  async load(test: StressTest, name: string): Promise<void> {
    this.box.hidden = false;
    this.choose(test.part);
    const turn = this.turn;
    this.material.value = test.material || this.madeOf();
    this.up.value = test.up;
    this.factor.value = String(test.factor);
    this.loads = Object.values(test.push).map((push) => {
      const field = this.field('Pushed', true), size = typeof push === 'number' ? Math.abs(push) : Math.hypot(...push);
      const way = WAYS.findIndex(([, w]) => (typeof w === 'number' ? typeof push === 'number' && Math.sign(push) === w : typeof push !== 'number' && Math.hypot(...w.map((v, i) => v * size - push[i]!)) < 1e-6 * size));
      field.newtons!.value = String(Number(size.toPrecision(6)));
      if (way < 0) {
        field.own = (push as Vec).map((v) => v / size) as Vec;
        field.way!.append(h('option', { value: 'own' }, `along ${(push as Vec).map((v) => mm(v / size)).join(', ')}`));
      }
      field.way!.value = way < 0 ? 'own' : String(way);
      return field;
    });
    this.show(this.held);
    await this.find([test.fix, ...Object.keys(test.push)].map((w) => (typeof w === 'string' ? w.split('+') : w.flatMap((one) => one.split('+')))));
    if (turn === this.turn && !this.go.disabled) await this.run(name);
  }

  /** Look faces up by the names that a test has for them, for each field. */
  private async find(names: string[][]): Promise<void> {
    const turn = this.turn, found = await this.attempt(() => send<Face[]>('/faces', { part: this.part, picks: names.flat() }));
    if (!found || turn !== this.turn) return;
    let at = 0;
    [this.held, ...this.loads].forEach((field, i) => { field.faces = names[i]!.map((word) => ({ ...found[at++]!, word })); });
    this.show();
  }

  /** The design was built again. The faces are asked for anew, by name. */
  follow(state: State): void {
    const before = this.state, hash = (s: State | null) => s?.report?.parts.find((p) => p.id === this.part)?.hash;
    this.state = state;
    const chosen = this.material.value;
    if (JSON.stringify(before?.materials) !== JSON.stringify(state.materials)) this.material.replaceChildren(...state.materials.map((m) => h('option', { value: m.name }, m.name)));
    this.material.value = chosen || this.madeOf();
    if (this.box.hidden || !this.part) return;
    if (!hash(state)) this.choose('');
    else if (hash(before) !== hash(state)) { this.changed(); void this.find([this.held, ...this.loads].map((f) => f.faces.map((face) => face.word))); }
  }

  private async run(name = ''): Promise<void> {
    const turn = ++this.turn, test = this.test(), began = Date.now();
    const tick = () => { if (turn === this.turn) this.tell(`Working it out… ${Math.round((Date.now() - began) / 1000)} s`); }, clock = window.setInterval(tick, 500);
    this.go.disabled = true;
    tick();
    const found = await this.attempt(() => send<Found>('/test', { test })), skin = found && turn === this.turn ? await this.attempt(async () => parseSkin(await bytes(`/surface/${found.key}`))) : undefined;
    clearInterval(clock);
    this.go.disabled = false;
    if (turn !== this.turn || !found || !skin) return;
    this.tell('');
    this.found = found;
    this.active = null;
    const by = this.stage.setLoad(this.part, skin, found.at, `${mm(found.most, 1)} N/mm²`);
    this.render();
    this.answer(found, test, name, by);
  }

  /** What came of it, in words, with what the colours mean. by: how many times larger the bend is drawn. */
  private answer(found: Found, test: StressTest, name: string, by: number): void {
    const bend = h('input', { type: 'range', min: '0', max: '1', step: 'any', value: '1', 'aria-label': 'How much of the bending to draw' });
    bend.oninput = () => this.stage.bendLoad(Number(bend.value));
    const material = test.material || this.madeOf();
    this.result.replaceChildren(
      h('p', { className: found.ok ? 'good' : 'bad' }, h('strong', {}, found.ok ? 'It holds. ' : 'Too weak. '), `Safety factor ${found.factor}; you want at least ${mm(test.factor)}.`),
      h('p', {}, found.split ? 'Its printed layers would split first, at ' : 'It is most stressed at ', h('button', { className: 'link', title: 'Turn the view so that it shows', on: { click: () => this.stage.lookAt(this.part, found.at) } }, 'the dot'),
        `: ${mm(found.most, 1)} of the ${mm(found.holds, 1)} N/mm² that ${found.split ? 'hold them together' : `${material} holds`}.`),
      ...found.notes.map((note) => h('p', {}, `${note[0]!.toUpperCase()}${note.slice(1)}.`)),
      h('div', { className: 'heat', title: 'Click the part to read the stress there' }, h('small', {}, '0'), h('i', { style: `background: linear-gradient(90deg, ${HEAT.map(([at, colour]) => `${colour} ${at * 100}%`).join(', ')})` }), h('small', {}, `${mm(found.hottest, 1)} N/mm²`)),
      h('p', {}, found.bend >= 0.01 ? `It bends up to ${mm(found.bend)} mm${by > 1 ? `, drawn ${by} times larger` : ''}.` : 'It bends less than 0.01 mm.'), bend,
      this.keep(test, name),
      h('p', { className: 'faint' }, `${found.basis.replace(/N\/mm2/g, 'N/mm²')}.`.replace(/^a/, 'A')));
  }

  /** Saving the test, so that it runs again whenever ChatGPT builds the design. */
  private keep(test: StressTest, name: string): HTMLElement {
    const row = h('div', { className: 'row' }), saved = (as: string) => row.replaceChildren(h('span', {}, `Saved as ${words(as)}`), h('button', { className: 'link', on: { click: () => void this.attempt(() => remove(`/tests/${as}`)).then(() => ask()) } }, 'forget it'));
    const save = async (as: string) => {
      const id = as.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^[_0-9]+|_+$/g, '').slice(0, 40);
      if (id && await this.attempt(async () => { await send(`/tests/${id}`, { test }); return true; })) { this.tell(''); saved(id); }
    };
    const ask = () => {
      const input = h('input', { value: `${words(this.part)} load`, 'aria-label': 'What to call this test' });
      input.onkeydown = (e) => { if (e.key === 'Enter') void save(input.value); };
      row.replaceChildren(input, h('button', { on: { click: () => void save(input.value) } }, 'Save test'));
    };
    if (name) saved(name); else ask();
    return row;
  }

  private tell(text: string, bad = false): void {
    this.said.textContent = text;
    this.said.classList.toggle('bad', bad);
  }

  private async attempt<T>(work: () => Promise<T>): Promise<T | undefined> {
    const { turn } = this;
    try { return await work(); } catch (e) { if (turn === this.turn) this.tell(e instanceof Error ? e.message : String(e), true); return undefined; }
  }
}
