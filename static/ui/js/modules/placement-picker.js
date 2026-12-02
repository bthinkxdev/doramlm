/**
 * Position picker for adding a member.
 *
 * Lists only the vacant positions the server offers (the sponsor's team, inside the signed-in
 * member's own), lets the person search, and fills the form's hidden parent_code and side fields.
 * Nothing here is trusted: the server validates the choice again.
 */
import { api } from '../core/api.js';

const SIDE_NAME = { L: 'left', R: 'right' };

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function picture(slot) {
  if (slot.photo) {
    const image = node('img', 'avatar avatar--sm');
    image.src = slot.photo;
    image.alt = '';
    image.width = 36;
    image.height = 36;
    return image;
  }
  const tone = Number((slot.member_id.match(/\d+/) || ['0'])[0]) % 6;
  const initials = slot.name.split(/\s+/).filter(Boolean).slice(0, 2).map((part) => part[0]).join('').toUpperCase();
  const span = node('span', `avatar avatar--sm avatar--tone-${tone}`, initials);
  span.setAttribute('aria-hidden', 'true');
  return span;
}

class Placer {
  constructor(root) {
    this.root = root;
    this.form = root.closest('form');
    this.url = root.dataset.slotsUrl;
    this.sponsor = this.form.elements.namedItem('sponsor_code');
    this.parent = this.form.elements.namedItem('parent_code');
    this.side = this.form.elements.namedItem('side');
    this.search = root.querySelector('[data-placer-search]');
    this.list = root.querySelector('[data-placer-list]');
    this.sideBox = root.querySelector('[data-placer-side]');
    this.sponsorLine = root.querySelector('[data-placer-sponsor]');
    this.note = root.querySelector('[data-placer-note]');
    this.slots = [];
    this.chosen = null;
    this.mine = false;
    this.timer = null;
    this.controller = null;
    this.loaded = false;

    this.search.addEventListener('input', () => this.later(250));
    if (this.sponsor) this.sponsor.addEventListener('input', () => this.later(500));
    this.sideBox.addEventListener('change', (event) => {
      if (event.target.name === 'placer-side') {
        this.side.value = event.target.value;
        this.describe();
      }
    });
    this.form.addEventListener('submit', (event) => this.check(event), true);

    const dialog = root.closest('dialog');
    if (dialog && !dialog.open) {
      new MutationObserver(() => { if (dialog.open && !this.loaded) this.load(); }).observe(dialog, { attributes: true, attributeFilter: ['open'] });
    } else {
      this.load();
    }
  }

  later(delay) {
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.load(), delay);
  }

  async load() {
    this.loaded = true;
    if (this.controller) this.controller.abort();
    this.controller = new AbortController();
    const params = new URLSearchParams();
    const sponsor = this.sponsor ? this.sponsor.value.trim() : '';
    if (sponsor) params.set('sponsor', sponsor);
    if (this.search.value.trim()) params.set('q', this.search.value.trim());
    try {
      const data = await api(`${this.url}?${params}`, { signal: this.controller.signal });
      this.show(data);
    } catch (error) {
      if (error.name === 'AbortError') return;
      this.slots = [];
      this.choose(null);
      this.list.replaceChildren();
      this.sponsorLine.textContent = '';
      this.note.textContent = error.message;
      this.note.className = 'placer__note placer__note--error';
    }
  }

  show(data) {
    this.slots = data.slots;
    this.mine = data.sponsor.is_me;
    this.sponsorLine.textContent = this.mine
      ? 'Vacant positions in your own team.'
      : `Vacant positions in the team of ${data.sponsor.name} (${data.sponsor.member_id}).`;
    this.note.className = 'placer__note';
    this.list.replaceChildren();
    const keep = this.chosen && this.slots.find((slot) => slot.member_id === this.chosen.member_id);
    if (!this.slots.length) {
      this.list.append(node('p', 'muted', 'No vacant position matches. Try a different name or member ID.'));
      this.choose(null);
      return;
    }
    this.slots.forEach((slot) => this.list.append(this.row(slot)));
    // Directly under the sponsor is the natural first choice when it is free.
    const first = this.slots[0];
    this.choose(keep || (!this.search.value.trim() && first.is_scope ? first : null));
  }

  title(slot) {
    if (!slot.is_scope) return slot.name;
    return this.mine ? 'Directly under me' : `Directly under ${slot.name}`;
  }

  row(slot) {
    const label = node('label', 'placer__row');
    const radio = node('input');
    radio.type = 'radio';
    radio.name = 'placer-slot';
    radio.setAttribute('form', 'placer-none');
    radio.value = slot.member_id;
    radio.addEventListener('change', () => this.choose(slot));
    const text = node('span', 'placer__text');
    const heading = node('span');
    heading.append(node('strong', '', this.title(slot)), ' ', node('span', 'muted', slot.member_id));
    const where = slot.is_scope ? '' : `${slot.leg === 'L' ? 'Left' : 'Right'} team, row ${slot.row} · `;
    const free = slot.free.map((side) => SIDE_NAME[side]).join(' and ');
    text.append(heading, node('span', 'placer__meta', `${where}free: ${free}`));
    label.append(radio, picture(slot), text);
    return label;
  }

  choose(slot) {
    this.chosen = slot;
    this.parent.value = slot ? slot.member_id : '';
    this.list.querySelectorAll('input[name="placer-slot"]').forEach((radio) => { radio.checked = !!slot && radio.value === slot.member_id; });
    const radios = this.sideBox.querySelectorAll('input[name="placer-side"]');
    radios.forEach((radio) => { radio.checked = false; });
    this.side.value = '';
    this.sideBox.hidden = true;
    if (slot && slot.free.length === 1) {
      this.side.value = slot.free[0];
    } else if (slot) {
      this.sideBox.hidden = false;
    }
    this.describe();
  }

  describe() {
    this.note.className = 'placer__note';
    if (!this.chosen) {
      this.note.textContent = '';
      return;
    }
    const name = this.chosen.is_scope && this.mine ? 'you' : this.chosen.name;
    this.note.textContent = this.side.value
      ? `They will be placed on the ${SIDE_NAME[this.side.value]} of ${name}.`
      : `Choose a side under ${name}.`;
  }

  check(event) {
    // A position must be chosen and, when both sides are free, a side too.
    if (this.parent.value && this.side.value) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    this.note.className = 'placer__note placer__note--error';
    this.note.textContent = this.parent.value ? 'Choose left or right.' : 'Choose a vacant position first.';
    (this.parent.value ? this.sideBox : this.search).scrollIntoView({ block: 'center' });
  }
}

document.querySelectorAll('[data-placer]').forEach((root) => {
  if (!root.__placer && root.closest('form')) root.__placer = new Placer(root);
});
