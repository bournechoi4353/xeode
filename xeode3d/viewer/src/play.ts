/** The Try it tab: a scene that is worked out on the server's side, and shown here as it goes. */
import { play } from './api';
import type { SceneHead } from './api';
import { h, icon, mm, words } from './dom';
import { Joints } from './joints';
import { meshOf } from './stage';
import type { Stage } from './stage';

const ADDED = '#aeb6c4'; // things that are only there to try the design with
const SLOW = 0.2;
const REST = 1200; // ms without news, which means that nothing moves

export class Play {
  /** Parts that the scene does without, and things it adds. */
  out = new Set<string>();
  added = new Set<string>();
  readonly box: HTMLElement;

  private link: ReturnType<typeof play> | null = null;
  private mark = '';
  private head: SceneHead | null = null;
  private free = new Set<string>(); // what the mouse can pull
  private last: Float32Array | null = null;
  private held = new Map<string, boolean>(); // joints that the user has taken, or let go of
  private on = true;
  private slow = false;
  private quiet = 0;
  private readonly say = h('p');
  private readonly rows = h('ul', { className: 'remarks' });
  private readonly basis = h('p', { className: 'faint' });
  private readonly clock = h('small');
  private readonly joints = new Joints((id, value) => this.take(id, value), 'let go');
  private readonly go = h('button', { on: { click: () => this.toggle() } });
  private readonly pace = h('button', { 'aria-pressed': 'false', title: 'A fifth of the speed', on: { click: () => { this.slow = !this.slow; this.pace.setAttribute('aria-pressed', String(this.slow)); this.run(); } } }, 'Slow');

  /** changed: called when the scene has other parts or things than before. */
  constructor(private readonly stage: Stage, private readonly changed: () => void) {
    this.box = h('section', { className: 'try', hidden: true }, h('div', { className: 'row' }, h('h2', {}, 'Try it'), h('span', { className: 'space' }), this.clock), this.say,
      h('div', { className: 'row' }, this.go, h('button', { title: 'Start over (R)', on: { click: () => this.restart() } }, icon('back'), 'Start over'), this.pace),
      this.rows, this.joints.list, this.basis);
    stage.onPull = (part, at, to) => { this.wake(); this.link?.({ do: 'pull', part, at, to }); };
    stage.onLetGo = () => this.link?.({ do: 'let go' });
    document.addEventListener('visibilitychange', () => this.run());
    this.showOn();
  }

  pulls(part: string): boolean { return this.free.has(part); }
  get starting(): boolean { return Boolean(this.link) && !this.head; }

  /** Start the scene. mark: changes when the design or the scene does; then it starts anew. */
  open(mark: string): void {
    if (mark === this.mark && this.link) return;
    this.close();
    this.mark = mark;
    this.box.hidden = false;
    this.say.textContent = 'Getting the scene ready…';
    this.link = play((head) => this.begin(head), (frame) => this.show(frame), (problem) => this.end(problem));
    this.changed();
  }

  close(): void {
    clearTimeout(this.quiet);
    this.link?.(null);
    this.link = this.head = this.last = null;
    this.mark = '';
    this.free.clear();
    this.held.clear();
    this.out = new Set();
    this.added = new Set();
    this.on = true;
    this.showOn();
    this.rows.replaceChildren();
    this.basis.textContent = this.clock.textContent = '';
    this.joints.set([]);
    this.box.hidden = true;
    this.stage.setGround();
    this.stage.unpose();
  }

  /** Put the parts where they were, after some have been loaded again. */
  again(): void { if (this.last) this.show(this.last); }

  toggle(): void { this.on = !this.on; clearTimeout(this.quiet); this.showOn(); this.run(); }

  restart(): void {
    if (!this.link || this.box.classList.contains('ended')) { const { mark } = this; this.mark = ''; this.open(mark); return; }
    this.held.clear();
    this.wake();
    this.link({ do: 'reset' });
    this.legend();
  }

  private wake(): void { if (!this.on) this.toggle(); }
  private run(): void { this.link?.({ do: 'run', on: this.on && !document.hidden, speed: this.slow ? SLOW : 1 }); }

  private showOn(): void {
    this.go.replaceChildren(icon(this.on ? 'pause' : 'play'), this.on ? 'Pause' : 'Play');
    this.go.title = `${this.on ? 'Pause' : 'Go on'} (Space)`;
  }

  private take(id: string, value: number | null): void {
    this.held.set(id, value !== null);
    if (value !== null) this.wake();
    this.link?.({ do: 'joint', joint: id, value });
    this.legend();
  }

  private begin(head: SceneHead): void {
    this.head = head;
    this.box.classList.remove('ended');
    this.out = new Set(head.out);
    this.added = new Set(head.added.map((shape) => shape.name));
    for (const shape of head.added) this.stage.put(shape.name, JSON.stringify(shape), ADDED, meshOf(shape), 0);
    this.free = new Set(head.things.filter((t) => !t.held).flatMap((t) => t.names));
    this.stage.setGround(head.ground);
    this.joints.set(head.joints);
    this.say.textContent = head.say || 'Pull any part with the mouse. Drag beside it to turn the view.';
    this.rows.replaceChildren(...head.rows.map((row) => h('li', { className: row.startsWith('FAULT') ? 'bad' : '' }, h('span', {}, row.replace(/^FAULT /, '')))));
    if (this.slow || document.hidden) this.run();
    this.legend();
    this.changed();
  }

  /** What is worked out, and what is only moved. */
  private legend(): void {
    const { head } = this;
    if (!head) return;
    const moved = head.joints.filter((j) => this.held.get(j.id) ?? j.driven).map((j) => words(j.id)), also = [...this.out].map(words);
    this.basis.replaceChildren(h('b', {}, 'Simulated: '), `gravity, contact, friction ${mm(head.friction)}${head.joints.length ? ', joints without play' : ''}. `,
      ...(moved.length ? [h('b', {}, 'Only moved: '), `${moved.join(', ')}, with whatever force it takes. `] : []), also.length ? `Taken out: ${also.join(', ')}. ` : '',
      `Parts are rigid and ${head.infill === 100 ? 'solid' : `printed with ${mm(head.infill)} % infill`}. An estimate, not proof.`);
  }

  private show(frame: Float32Array): void {
    const { head } = this;
    if (!head) return;
    this.last = frame;
    const many = head.things.length * 7, [time = 0, rate = 1, newtons = 0] = frame;
    this.stage.pose(head.things.map((t) => t.names), frame.subarray(3, 3 + many));
    this.stage.setPull(newtons ? `${Number(newtons.toPrecision(2))} N` : '');
    this.clock.textContent = `${mm(time, 1)} s${rate < 0.8 ? `, at ${Math.round(rate * 100)} % of the speed` : ''}`;
    clearTimeout(this.quiet);
    if (this.on && time) this.quiet = window.setTimeout(() => { this.clock.textContent = `at rest after ${mm(time, 1)} s`; }, REST);
    head.joints.forEach((j, i) => {
      const mine = this.held.get(j.id);
      this.joints.show(j.id, frame[3 + many + i]!, mine ?? j.driven, mine ? 'moved by you' : mine === undefined && j.driven ? 'moved by the scene' : 'moves by itself');
    });
  }

  /** It can't go on. Starting over makes a new one. */
  private end(problem: string): void {
    this.box.classList.add('ended');
    this.say.textContent = '';
    this.rows.replaceChildren(h('li', { className: 'bad' }, h('span', {}, problem)));
    this.free.clear();
    this.changed();
  }
}
