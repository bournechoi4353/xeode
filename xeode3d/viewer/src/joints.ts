/** A slider for each joint that can be moved by itself. What moves it is up to the tab: in Try it that is a scene. */
import { h, mm, words } from './dom';

export interface Joint { id: string; kind: string; range: [number, number] }
interface Row { slide: HTMLInputElement; shown: HTMLElement; free: HTMLButtonElement; note: HTMLElement; unit: string }

export class Joints {
  readonly list = h('div', { className: 'params' });
  private rows = new Map<string, Row>();
  private made = '';

  /** move: called with where the user wants a joint, or null to let go of it. letting: what that is called. */
  constructor(private readonly move: (id: string, value: number | null) => void, private readonly letting: string) {}

  /** The joints there are. The sliders stay as they are while these don't change. */
  set(joints: Joint[]): void {
    const made = JSON.stringify(joints);
    if (made === this.made) return;
    this.made = made;
    this.rows = new Map(joints.map(({ id, kind, range: [low, high] }) => {
      const slide = h('input', { type: 'range', step: 'any', min: String(low), max: String(high), value: '0', 'aria-label': words(id) });
      const free = h('button', { className: 'link', hidden: true, on: { click: () => this.move(id, null) } }, this.letting);
      slide.oninput = () => this.move(id, Number(slide.value));
      return [id, { slide, free, shown: h('output'), note: h('p', { className: 'faint' }), unit: kind === 'slider' ? ' mm' : '°' }];
    }));
    this.list.replaceChildren(...[...this.rows].map(([id, r]) => h('div', { className: 'param' }, h('div', { className: 'row' }, h('span', {}, words(id)), r.free, h('span', { className: 'space' }), r.shown), r.slide, r.note)));
  }

  /** Where a joint is now. held: whether the user can let go of it. */
  show(id: string, value: number, held: boolean, note = ''): void {
    const row = this.rows.get(id);
    if (!row) return;
    const text = `${mm(value, 1)}${row.unit}`;
    if (row.shown.textContent !== text) row.shown.textContent = text;
    if (!row.slide.matches(':active')) row.slide.value = String(value); // the thumb belongs to the user while they drag it
    if (row.free.hidden === held) row.free.hidden = !held;
    if (row.note.textContent !== note) row.note.textContent = note;
  }
}
