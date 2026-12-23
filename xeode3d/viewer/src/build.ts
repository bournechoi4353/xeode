/** The Build it tab: how a design goes together step by step, what that takes, and how its parts lie on a printer. */
import { get } from './api';
import type { Assembly, MeshData, Part, Plates, Step, Vec } from './api';
import { h, icon, mm, words } from './dom';
import type { Stage } from './stage';

const SHOWN = 700, MOVING = 900, NEXT = 650; // ms: new parts are shown beside their place, then go there, one kind after the other
const CORNERS = [[1, -1.35], [-1, -1.35], [-1, 1.35], [1, 1.35]] as const; // where to look from; guide.py has the same
const LOOKED = 6; // parts that have to be in view at a step
const calm = matchMedia('(prefers-reduced-motion: reduce)');

export class Build {
  /** What this step does without, and pieces and copies of parts, which the design itself has as one. */
  out = new Set<string>();
  added = new Set<string>();
  readonly box: HTMLElement;
  readonly lists: HTMLElement;

  private mark = '';
  private plan: Assembly | null = null;
  private printing: Plates | null = null;
  private trouble = '';
  private asking = false; // for the plates
  private at = 0; // the step
  private plate = -1; // the plate that is shown instead of a step
  private frame = 0;
  private readonly count = h('small');
  private readonly say = h('ul', { className: 'remarks' });
  private readonly back = h('button', { title: 'The step before (←)', on: { click: () => this.go(-1) } }, 'Back');
  private readonly next = h('button', { className: 'main', title: 'The next step (→)', on: { click: () => this.go(1) } }, 'Next');
  private readonly replay = h('button', { title: 'Show again how it goes in (Space)', on: { click: () => this.again(true) } }, icon('play'), 'Show again');
  private readonly slider = h('input', { type: 'range', min: '1', step: '1', 'aria-label': 'Step' });
  private readonly row = h('div', { className: 'row' }, this.back, this.next, this.replay);
  private readonly basis = h('p', { className: 'faint' }, 'This order was worked out from the shapes of the parts. Nobody has built it yet.');

  /** changed: called when other parts are there than before. choose: called with the parts that the user points at. */
  constructor(private readonly stage: Stage, private readonly parts: () => Part[], private readonly changed: () => void, private readonly choose: (ids: string[]) => void) {
    this.box = h('section', { className: 'try', hidden: true }, h('div', { className: 'row' }, h('h2', {}, 'Build it'), h('span', { className: 'space' }), this.count), this.say, this.row, this.slider, this.basis);
    this.lists = h('div', { hidden: true });
    this.slider.oninput = () => this.show(Number(this.slider.value) - 1);
  }

  get starting(): boolean { return this.asking || Boolean(this.mark) && !this.plan && !this.trouble; }

  /** mark: changes when the design or what is written about building it does. */
  async open(mark: string): Promise<void> {
    if (mark === this.mark) return;
    this.mark = mark;
    this.trouble = '';
    this.printing = null;
    this.box.hidden = this.lists.hidden = false;
    this.render();
    try {
      const plan = await get<Assembly>('/build');
      if (this.mark !== mark) return;
      const first = !this.plan;
      this.plan = plan;
      this.at = Math.min(this.at, Math.max(plan.steps.length - 1, 0));
      this.split();
      if (first) this.show(this.at); else this.put(1, false);
    } catch (e) {
      if (this.mark !== mark) return;
      this.trouble = e instanceof Error ? e.message : String(e);
      this.plan = null;
      this.whole();
    }
  }

  close(): void {
    cancelAnimationFrame(this.frame);
    this.mark = this.trouble = '';
    this.plan = this.printing = null;
    this.at = 0;
    this.plate = -1;
    this.out = new Set();
    this.added = new Set();
    this.box.hidden = this.lists.hidden = true;
    this.stage.setPale(new Set());
    this.stage.setBed(null);
    this.stage.setGround();
    this.stage.unpose();
  }

  /** The step from its start, or with parts that have been loaded again. */
  again(replay = false): void {
    if (!this.plan) return;
    if (!replay) this.split();
    if (this.plate >= 0) this.lay(this.plate, replay); else if (replay) this.show(this.at, false); else this.put(1, false);
  }

  go(by: number): void {
    const last = (this.plan?.steps.length ?? 0) - 1, to = this.plate >= 0 ? this.at : this.at + by;
    if (to >= 0 && to <= last) this.show(to);
  }

  // -- steps ------------------------------------------------------------------------

  private nameOf(id: string, piece: number): string { return this.added.has(`${id}/${piece}`) ? `${id}/${piece}` : id; }

  /** Parts in several pieces, such as four screws, as things that can move one by one. */
  private split(): void {
    const added = new Set<string>();
    for (const p of this.parts()) {
      const of = this.plan?.pieces[p.id], data = of && this.stage.dataOf(p.id);
      if (!data || of.length !== data.faces.length - 1) continue; // none, or a newer design is on its way
      for (let n = 0; n <= Math.max(...of); n++) {
        const name = `${p.id}/${n}`, mark = `${p.hash} ${p.color}`;
        if (!this.stage.has(name, mark)) this.stage.put(name, mark, p.color, pieceOf(data, of, n), p.shine ?? 0, p.id);
        added.add(name);
      }
    }
    for (const old of this.added) if (!added.has(old)) this.stage.remove(old); // of the last design, or from a plate
    this.added = added;
  }

  /** Show only these, all else out of sight. */
  private only(names: string[], pale: string[]): void {
    const there = new Set(names);
    this.out = new Set([...this.parts().map((p) => p.id), ...this.added].filter((name) => !there.has(name)));
    this.stage.setPale(new Set(pale));
    this.changed();
  }

  /** The design as it is, for want of steps. */
  private whole(): void {
    this.stage.unpose();
    this.only(this.parts().map((p) => p.id), []);
    this.render();
  }

  /** Go to a step: what is new is shown beside its place, and then goes there. */
  private show(n: number, look = true): void {
    const step = this.plan?.steps[n];
    this.at = n;
    this.plate = -1;
    if (!step) { this.whole(); return; }
    this.put(0, look);
    const began = performance.now(), last = Math.max(...this.turns(step));
    const move = (): void => {
      const past = performance.now() - began - SHOWN;
      if (past > 0) this.place(step, (turn) => (past - turn * NEXT) / MOVING);
      if (past < last * NEXT + MOVING) this.frame = requestAnimationFrame(move);
    };
    if (!calm.matches) move(); // otherwise it stays beside its place, where one sees best how it goes in
  }

  /** The step that is on, with what is new beside its place (0) or in it (1). */
  private put(share: number, look: boolean): void {
    const step = this.plan?.steps[this.at];
    cancelAnimationFrame(this.frame);
    if (!step) { this.whole(); return; }
    const there = step.there.map(([id, piece]) => this.nameOf(id, piece)), fresh = step.new.map(([id, piece]) => this.nameOf(id, piece));
    this.stage.setBed(null);
    this.stage.setGround(null); // parts come from below as well
    this.stage.unpose();
    this.place(step, () => share);
    this.only([...there, ...fresh], there);
    if (look) {
      const first = step.ids.map((id) => step.new.find(([own]) => own === id)).filter((one) => one !== undefined).map(([id, piece]) => this.nameOf(id, piece));
      this.stage.lookFrom(sides(step.way), first.slice(0, LOOKED));
    }
    this.render();
  }

  /** When each new thing goes in: the first kind, the second, and so on. What sits on another one goes with it. */
  private turns(step: Step): number[] {
    const when = new Map<string, number>();
    for (const [id, , ...by] of step.new) if (step.ids.includes(id) && !when.has(String(by))) when.set(String(by), step.ids.indexOf(id));
    return step.new.map(([id, , ...by]) => (step.ids.includes(id) ? step.ids.indexOf(id) : when.get(String(by)) ?? 0));
  }

  private place(step: Step, share: (turn: number) => number): void {
    const turns = this.turns(step);
    this.stage.pose(step.new.map(([id, piece]) => [this.nameOf(id, piece)]), step.new.flatMap(([, , ...by], i) => {
      const t = Math.min(Math.max(share(turns[i]!), 0), 1), left = 1 - t * t * (3 - 2 * t);
      return [...by.map((v) => v * left), 1, 0, 0, 0];
    }));
  }

  // -- plates --------------------------------------------------------------------------

  private async print(): Promise<void> {
    const { mark } = this;
    this.asking = true;
    this.changed();
    this.render();
    const found = await get<Plates>('/plates').catch((e: Error) => e.message);
    this.asking = false;
    this.changed();
    if (this.mark !== mark) return;
    if (typeof found === 'string') this.trouble = found; else this.printing = found;
    if (this.printing?.plates.length) this.lay(0); else this.render();
  }

  /** Show a plate of the printer with the parts on it. */
  private lay(n: number, look = true): void {
    const plate = this.printing?.plates[n], seen = new Map<string, number>();
    cancelAnimationFrame(this.frame);
    if (!plate) return;
    this.plate = n;
    const names = plate.parts.map(({ id }) => {
      const nth = (seen.get(id) ?? 0) + 1, name = nth > 1 ? `${id}*${nth}` : id, p = this.parts().find((one) => one.id === id), data = this.stage.dataOf(id);
      seen.set(id, nth);
      if (nth > 1 && p && data) {
        if (!this.stage.has(name, `${p.hash} ${p.color}`)) this.stage.put(name, `${p.hash} ${p.color}`, p.color, data, p.shine ?? 0, id);
        this.added.add(name);
      }
      return name;
    });
    this.stage.unpose();
    this.stage.setBed(this.printing!.printer.bed);
    this.stage.poseBy(names.map((name) => [name]), plate.parts.map(({ matrix }) => [...matrix.flat(), 0, 0, 0, 1]));
    this.only(names, []);
    if (look) this.stage.lookFrom([[1, -1.35, 0.95]], []);
    this.render();
  }

  // -- the page ---------------------------------------------------------------------------

  /** A sentence, with the names of parts as buttons that show them. */
  private sentence(text: string): (Node | string)[] {
    return text.split('`').map((piece, i) => (i % 2 ? h('button', { className: 'link', title: 'Show it', on: { click: () => this.choose([piece]) } }, words(piece)) : piece));
  }

  private render(): void {
    const { plan, plate, printing } = this, steps = plan?.steps ?? [], step = steps[this.at];
    const line = (text: string, bad = false) => h('li', { className: bad ? 'bad' : '' }, h('span', {}, ...this.sentence(text)));
    const wait = plan ? 'One part, so there is nothing to put together.' : 'Working out how it goes together…';
    this.count.textContent = plate >= 0 ? `Plate ${plate + 1} of ${printing!.plates.length}` : step ? `Step ${step.n} of ${steps.length}${step.bench ? ', on the bench' : ''}` : '';
    this.say.replaceChildren(...(this.trouble ? [line(this.trouble.replace(/`/g, ''), true)]
      : plate >= 0 ? printing!.said.filter((row) => !row.startsWith('plate ') || row.startsWith(`plate ${plate + 1} of `)).map((row) => line(row[0]!.toUpperCase() + row.slice(1).replace(/`/g, ''), row.startsWith("DOESN'T FIT")))
        : step ? [...(plan!.first && step.n === 1 ? [line(plan!.first)] : []), ...step.say.map((text) => line(text, step.wrong.length > 0 && /^NO WAY|narrow edge/.test(text))), ...(plan!.last && step.n === steps.length ? [line(plan!.last)] : [])]
          : [line(wait)]));
    this.row.hidden = steps.length < 1;
    this.slider.hidden = this.basis.hidden = steps.length < 1 || plate >= 0;
    this.back.disabled = plate < 0 && this.at < 1;
    this.next.disabled = plate < 0 && this.at >= steps.length - 1;
    this.back.textContent = plate >= 0 ? 'Back to the steps' : 'Back';
    this.next.hidden = this.replay.hidden = plate >= 0;
    this.slider.max = String(steps.length);
    this.slider.value = String(this.at + 1);
    this.renderLists();
  }

  private renderLists(): void {
    const { plan, printing } = this;
    const row = (count: number, name: string, about: string, ids: string[]) => h('li', {}, h('button', { className: 'name', title: 'Show it', on: { click: () => this.choose(ids) } }, h('b', {}, `${count} ×`), h('span', {}, name, h('small', {}, about))));
    const list = (name: string, rows: Node[]) => (rows.length ? [h('section', {}, h('h2', {}, name), h('ul', { className: 'checks' }, ...rows))] : []);
    this.lists.replaceChildren(
      ...list('To buy', (plan?.buy ?? []).map((b) => row(b.count, b.what, b.parts.map(words).join(', '), b.parts))),
      ...list('To make', (plan?.make ?? []).map((m) => row(m.count, words(m.id), `${m.material}, ${m.size.map((v) => mm(v, 1)).join(' × ')} mm, ${mm(m.mass, 1)} g`, [m.id]))),
      ...(plan?.tools.length ? [h('section', {}, h('h2', {}, 'Tools'), h('p', {}, plan.tools.join(', ')))] : []),
      ...(plan?.make.length ? [h('section', {}, h('h2', {}, 'Print plates'), printing
        ? h('div', { className: 'row wrap' }, ...printing.plates.map((p, n) => h('button', { 'aria-pressed': String(n === this.plate), title: p.group, on: { click: () => this.lay(n) } }, `Plate ${n + 1}`)), !printing.plates.length && h('p', {}, printing.said.join('. ')))
        : h('button', { disabled: this.asking, on: { click: () => void this.print() } }, this.asking ? 'Laying them out…' : 'Lay the parts out for printing'))] : []));
  }
}

/** The sides from which one sees best what comes from this way. */
function sides([x, y, z]: Vec): Vec[] {
  const upright = Math.abs(z) > 0.5;
  return CORNERS.filter(([a, b]) => upright || a * x + b * y > 0).map(([a, b]) => [a, b, z < -0.5 ? -0.95 : 0.95]);
}

/** One piece of a part, with only its own points. of: which piece each face belongs to. */
function pieceOf({ points, triangles, faces, lines }: MeshData, of: number[], piece: number): MeshData {
  const mine: number[] = [], place = new Map<number, number>(), own: number[] = [];
  of.forEach((which, face) => {
    if (which !== piece) return;
    for (let i = faces[face]! * 3; i < faces[face + 1]! * 3; i++) {
      const old = triangles[i]!;
      let at = place.get(old);
      if (at === undefined) { place.set(old, at = place.size); own.push(points[old * 3]!, points[old * 3 + 1]!, points[old * 3 + 2]!); }
      mine.push(at);
    }
  });
  const low = [Infinity, Infinity, Infinity], high = [-Infinity, -Infinity, -Infinity], edges: number[] = [];
  own.forEach((v, i) => { low[i % 3] = Math.min(low[i % 3]!, v - 0.01); high[i % 3] = Math.max(high[i % 3]!, v + 0.01); });
  for (let i = 0; i < lines.length; i += 6) {
    const line = lines.subarray(i, i + 6);
    if (line.every((v, k) => v > low[k % 3]! && v < high[k % 3]!)) edges.push(...line);
  }
  return { points: new Float32Array(own), triangles: new Uint32Array(mine), faces: new Uint32Array([0, mine.length / 3]), lines: new Float32Array(edges) };
}
