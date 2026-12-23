/** Small helpers for building the page. Text always goes in as text, never as HTML: names and comments are data. */
type Child = Node | string | number | false | null | undefined;
type Props = { [name: string]: unknown; on?: { [event: string]: (event: never) => void } };

export function h<K extends keyof HTMLElementTagNameMap>(tag: K, props: Props = {}, ...children: Child[]): HTMLElementTagNameMap[K] {
  const made = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === 'on') for (const [event, run] of Object.entries(props.on ?? {})) made.addEventListener(event, run as EventListener);
    else if (name in made && name !== 'list') (made as unknown as Record<string, unknown>)[name] = value;
    else if (value !== false && value !== undefined && value !== null) made.setAttribute(name, String(value));
  }
  made.append(...children.filter((c): c is Node | string | number => c !== false && c !== null && c !== undefined).map((c) => (c instanceof Node ? c : String(c))));
  return made;
}

const ICONS = {
  fit: 'M3 8V3h5M16 3h5v5M21 16v5h-5M8 21H3v-5M9 9h6v6H9z',
  explode: 'M12 9V3m0 0L9.5 5.5M12 3l2.5 2.5M12 15v6m0 0 2.5-2.5M12 21l-2.5-2.5M9 12H3m0 0 2.5 2.5M3 12l2.5-2.5M15 12h6m0 0-2.5-2.5M21 12l-2.5 2.5',
  section: 'M5 4h14v16H5zM5 20 19 4M5 13 13 4M11 20l8-9',
  measure: 'M3 15 15 3l6 6L9 21zM7 11l2 2M10 8l3 3M13 5l2 2',
  gaps: 'M4 5h5v14H4zM15 5h5v14h-5zM9 12h6',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  hidden: 'M3 3l18 18M10 5.2A10 10 0 0 1 12 5c6 0 10 7 10 7a18 18 0 0 1-3 3.7M6.5 6.6C3.700 8.500 2 12 2 12s4 7 10 7a9.600 9.600 0 0 0 5-1.400',
  close: 'M6 6l12 12M18 6 6 18',
  check: 'm5 13 4 4L19 7',
  flip: 'M12 3v18M8 7l-5 5 5 5M16 7l5 5-5 5',
  back: 'M9 14 4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3',
  play: 'M7 4v16l13-8z',
  strength: 'M4 4v16M4 9h13a3 3 0 0 1 3 3v1M4 14h9M20 15v5m0 0 2-2.500M20 20l-2-2.500',
  pause: 'M8 5v14M16 5v14',
} as const;

export function icon(name: keyof typeof ICONS): SVGSVGElement {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}

export const mm = (value: number, digits = 2): string => String(Number(value.toFixed(digits)));
export const words = (name: string): string => name.replace(/_/g, ' ');

export function ago(seconds: number): string {
  const past = Date.now() / 1000 - seconds;
  if (past < 60) return 'just now';
  if (past < 3600) return `${Math.floor(past / 60)} min ago`;
  if (past < 86_400) return `${Math.floor(past / 3600)} h ago`;
  return new Date(seconds * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}
