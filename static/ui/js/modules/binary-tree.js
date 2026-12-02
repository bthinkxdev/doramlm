/**
 * Interactive binary tree. Loads at most a few levels at a time; selecting a member makes it
 * the new root. Member data is inserted as text only.
 */
import { api } from '../core/api.js';

const root = document.querySelector('[data-tree]');

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function pill(ok, yes, no) {
  return el('span', `pill ${ok ? 'pill--ok' : 'pill--wait'}`, ok ? yes : no);
}

function picture(member) {
  if (member.photo) {
    const image = el('img', 'avatar avatar--md');
    image.src = member.photo;
    image.alt = '';
    image.width = image.height = 96;
    image.loading = 'lazy';
    return image;
  }
  const parts = member.name.split(/\s+/).filter(Boolean);
  const initials = ((parts[0] || '?')[0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
  const tone = el('span', `avatar avatar--md avatar--tone-${member.member_id.replace(/\D/g, '') % 6}`, initials);
  tone.setAttribute('aria-hidden', 'true');
  return tone;
}

function memberNode(member, load) {
  const button = el('button', `node${member.activated ? ' node--activated' : ''}`);
  button.type = 'button';
  const side = member.side === 'L' ? 'Left' : member.side === 'R' ? 'Right' : 'Top';
  button.append(
    picture(member),
    el('span', 'muted', member.row ? `${side} · row ${member.row}` : 'Selected'),
    el('strong', '', member.name),
    el('span', '', member.member_id),
    pill(member.activated, 'Activated', 'Not activated'),
  );
  if (member.status !== 'active') button.append(el('span', 'pill pill--bad', member.status));
  // The name a screen reader speaks is the visible text plus what the tooltip and the lines show.
  button.append(el('span', 'visually-hidden', `Placed on ${member.placed_on}${member.has_children ? '. Has a team below' : ''}`));
  button.title = `Placed on ${member.placed_on}`;
  button.addEventListener('click', () => load(member.member_id));
  return button;
}

function branch(member, depth, load) {
  const item = el('li');
  item.append(memberNode(member, load));
  if (member.row < depth) {
    const list = el('ul');
    ['left', 'right'].forEach((key) => {
      if (member[key]) list.append(branch(member[key], depth, load));
      else {
        const empty = el('li');
        empty.append(el('div', 'node node--empty', `${key === 'left' ? 'Left' : 'Right'}: open position`));
        list.append(empty);
      }
    });
    item.append(list);
  }
  return item;
}

if (root) {
  const canvas = root.querySelector('[data-tree-canvas]');
  const viewport = root.querySelector('[data-tree-viewport]');
  const crumbs = root.querySelector('[data-tree-crumbs]');
  const status = root.querySelector('[data-tree-status]');
  const counts = root.querySelector('[data-tree-counts]');
  const table = root.querySelector('[data-tree-table]');
  const depthSelect = root.querySelector('[name="depth"]');
  const searchForm = root.querySelector('[data-tree-search]');
  let current = root.dataset.member || '';
  let scale = 1;
  let controller;

  const renderTable = (tree) => {
    const body = table.querySelector('tbody');
    body.replaceChildren();
    const queue = [[tree.root, '']];
    while (queue.length) {
      const [member, parent] = queue.shift();
      const row = el('tr');
      [
        ['Row', String(member.row)],
        ['Side', member.side === 'L' ? 'Left' : member.side === 'R' ? 'Right' : '—'],
        ['Member', `${member.name} (${member.member_id})`],
        ['Under', parent || '—'],
        ['Status', member.activated ? 'Activated' : 'Not activated'],
        ['Placed', member.placed_on],
      ].forEach(([label, value]) => {
        const cell = el('td', '', value);
        cell.dataset.label = label;
        row.append(cell);
      });
      body.append(row);
      ['left', 'right'].forEach((key) => { if (member[key]) queue.push([member[key], member.member_id]); });
    }
  };

  const load = async (memberId) => {
    if (controller) controller.abort();
    controller = new AbortController();
    status.textContent = 'Loading…';
    canvas.setAttribute('aria-busy', 'true');
    if (!canvas.childElementCount) canvas.append(el('div', 'skeleton p-5'));
    try {
      const query = new URLSearchParams({ depth: depthSelect.value });
      if (memberId) query.set('member', memberId);
      const tree = await api(`${root.dataset.url}?${query}`, { signal: controller.signal });
      current = tree.root.member_id;
      const list = el('ul', 'tree');
      list.append(branch(tree.root, tree.depth, load));
      canvas.replaceChildren(list);
      crumbs.replaceChildren(...tree.breadcrumb.map((crumb, index) => {
        const item = el('li');
        const button = el('button', 'btn btn-sm btn-outline-secondary', `${index ? '› ' : ''}${crumb.member_id}`);
        button.type = 'button';
        if (crumb.member_id === current) button.setAttribute('aria-current', 'location');
        button.addEventListener('click', () => load(crumb.member_id));
        item.append(button);
        return item;
      }));
      const team = tree.counts;
      counts.textContent = `Left team ${team.left} (${team.left_activated} activated) · Right team ${team.right} (${team.right_activated} activated)`;
      renderTable(tree);
      status.textContent = tree.root.has_children ? 'Select a member to see the team below them.' : 'No one is placed below this member yet.';
      viewport.scrollLeft = Math.max(0, (viewport.scrollWidth - viewport.clientWidth) / 2);
    } catch (error) {
      if (error.name === 'AbortError') return;
      status.textContent = error.message;
      if (!canvas.querySelector('.tree')) canvas.replaceChildren();
    } finally {
      canvas.removeAttribute('aria-busy');
    }
  };

  root.querySelectorAll('[data-zoom]').forEach((button) => {
    button.addEventListener('click', () => {
      const step = Number(button.dataset.zoom);
      scale = step === 0 ? 1 : Math.min(1.5, Math.max(0.5, scale + step * 0.15));
      canvas.style.transform = `scale(${scale})`;
    });
  });
  depthSelect.addEventListener('change', () => load(current));
  searchForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const value = searchForm.elements.member.value.trim().toUpperCase();
    if (value) load(value);
  });

  let drag = null;
  viewport.addEventListener('pointerdown', (event) => {
    if (event.pointerType !== 'mouse' || event.target.closest('button')) return;
    drag = { x: event.clientX, y: event.clientY, left: viewport.scrollLeft, top: viewport.scrollTop };
    viewport.classList.add('is-panning');
  });
  window.addEventListener('pointermove', (event) => {
    if (!drag) return;
    viewport.scrollLeft = drag.left - (event.clientX - drag.x);
    viewport.scrollTop = drag.top - (event.clientY - drag.y);
  });
  window.addEventListener('pointerup', () => { drag = null; viewport.classList.remove('is-panning'); });

  if (window.matchMedia('(max-width: 560px)').matches) depthSelect.value = '1';
  load(current);
}
