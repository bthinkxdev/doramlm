/**
 * Binary tree that fills its screen: up to seven levels, no scrolling, no zooming.
 *
 * The whole slice (at most 127 people) is fetched in one request and laid out to use all the width and
 * all the height left under the toolbar. Each level is a row of equal slots; people are round photos
 * with their name underneath, sized by the room they have. Tapping a person opens a pop-up with their
 * basic details, and "Open this team" there makes them the new top. Member data is only ever inserted
 * as text.
 */
import { api } from '../core/api.js';

const root = document.querySelector('[data-tree]');

const FETCH_LEVELS = 7;
const NODE_MAX = 72; // px, the photo size on the roomiest level
const NODE_MIN = 4;
const MIN_GAP = 8;
const MAX_GAP = 90;
const MIN_HEIGHT = 300;
const SHORT_NAME_SLOT = 62; // from this slot width the name is "Kiran M."; narrower, just "Kiran"
const NAME_SLOT = 30; // narrower than this there is no room for a readable name
const SIDE = { L: 'Left', R: 'Right' };
const SVG_NS = 'http://www.w3.org/2000/svg';

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function initials(name) {
  const parts = name.split(/\s+/).filter(Boolean);
  return ((parts[0] || '?')[0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
}

/** A round photo, or the member's initials when there is none. The caller sizes it. */
function fill(target, member, size) {
  target.classList.add('avatar', `avatar--tone-${Number(member.member_id.replace(/\D/g, '')) % 6}`);
  if (member.photo) {
    const image = el('img');
    image.src = member.photo;
    image.alt = '';
    image.width = image.height = size;
    image.decoding = 'async';
    target.append(image);
  } else if (size >= 16) {
    target.append(initials(member.name));
  }
}

function stateOf(member) {
  if (member.status !== 'active') return 'bad';
  return member.activated ? 'on' : 'off';
}

function pill(ok, yes, no) {
  return el('span', `pill ${ok ? 'pill--ok' : 'pill--wait'}`, ok ? yes : no);
}

if (root) {
  const canvas = root.querySelector('[data-tree-canvas]');
  const stage = root.querySelector('[data-tree-viewport]');
  const crumbs = root.querySelector('[data-tree-crumbs]');
  const status = root.querySelector('[data-tree-status]');
  const counts = root.querySelector('[data-tree-counts]');
  const foot = root.querySelector('[data-tree-foot]');
  const dialog = root.querySelector('[data-tree-dialog]');
  const detail = root.querySelector('[data-tree-detail]');
  const table = root.querySelector('[data-tree-table]');
  const levelSelect = root.querySelector('[name="depth"]');
  const searchForm = root.querySelector('[data-tree-search]');

  let tree = null;
  let chosenLevels = null; // set once the person picks a number of levels themselves
  let drawnKey = '';
  let controller;

  const isPhone = () => window.matchMedia('(max-width: 560px)').matches;

  const levelsToShow = () => {
    const real = Math.max(1, tree.height);
    if (chosenLevels) return Math.min(chosenLevels, real);
    return Math.min(real, isPhone() ? 4 : FETCH_LEVELS);
  };

  /** Height left on the screen for the tree, below the toolbar and above the footer and any bottom bar. */
  const availableHeight = () => {
    const top = stage.getBoundingClientRect().top + window.scrollY;
    const bar = document.querySelector('.bottom-nav');
    const barHeight = bar && getComputedStyle(bar).display !== 'none' ? bar.offsetHeight : 0;
    const footHeight = foot ? foot.offsetHeight + 8 : 0;
    return Math.max(MIN_HEIGHT, Math.floor(window.innerHeight - top - barHeight - footHeight - 20));
  };

  /* ---- the details pop-up ---- */
  const showDetails = (member) => {
    const picture = el('span');
    fill(picture, member, 96);
    picture.classList.add('avatar--xl');
    const open = member.open_positions === 0
      ? 'Both positions filled'
      : `${member.open_positions} open position${member.open_positions > 1 ? 's' : ''}`;
    const rows = [
      ['Member ID', member.member_id],
      ['Place', member.row ? `${SIDE[member.side]} side, level ${member.row}` : 'Top of this view'],
      ['Below them', open],
      ['Identity', member.verified ? 'Verified' : 'Not verified'],
      ['Placed on', member.placed_on],
    ];
    const list = el('dl', 'definition');
    rows.forEach(([label, value]) => {
      list.append(el('dt', '', label), el('dd', '', value));
    });
    const badges = el('div', 'bt-detail__badges');
    badges.append(pill(member.activated, 'Activated', 'Not activated'));
    if (member.status !== 'active') badges.append(el('span', 'pill pill--bad', member.status));
    const head = el('div', 'bt-detail__head');
    const heading = el('div');
    heading.append(el('h3', 'h5 mb-1', member.name), badges);
    head.append(picture, heading);
    const actions = el('div', 'bt-detail__actions');
    // Administrators get a link to the member's full record (the address holds 0 where the id goes).
    if (root.dataset.detailUrl && member.id) {
      const record = el('a', 'btn btn-outline-secondary', 'View details');
      record.href = root.dataset.detailUrl.replace(/0\/$/, `${member.id}/`);
      actions.append(record);
    }
    if (member.has_children && member.member_id !== tree.root.member_id) {
      const team = el('button', 'btn btn-primary', 'Open this team');
      team.type = 'button';
      team.addEventListener('click', () => { dialog.close(); load(member.member_id); });
      actions.append(team);
    }
    const close = el('button', 'btn btn-outline-secondary', 'Close');
    close.type = 'button';
    close.dataset.dialogClose = '';
    actions.append(close);
    detail.replaceChildren(head, list, actions);
    dialog.showModal();
  };

  /* ---- drawing ---- */
  const nameFor = (member, slot) => {
    if (slot < NAME_SLOT) return '';
    return slot >= SHORT_NAME_SLOT ? member.name : member.name.split(/\s+/)[0];
  };

  const geometry = (levels, width, available) => {
    const rowsFor = (cap) => {
      let heights = 0;
      const rows = [];
      for (let level = 0; level < levels; level += 1) {
        const slot = width / 2 ** level;
        const size = Math.max(NODE_MIN, Math.min(cap, Math.floor(slot * 0.78)));
        const font = Math.max(8, Math.min(11.5, slot * 0.19));
        const labelled = slot >= NAME_SLOT;
        const labelHeight = labelled ? Math.round(font * 1.25) + 3 : 0;
        rows.push({ slot, size, font, labelled, labelHeight, height: size + labelHeight });
        heights += size + labelHeight;
      }
      return { rows, heights };
    };
    // The biggest photos that still leave every level on the screen.
    let low = NODE_MIN;
    let high = NODE_MAX;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      const { heights } = rowsFor(mid);
      if (heights + MIN_GAP * (levels - 1) <= available) low = mid; else high = mid - 1;
    }
    const { rows, heights } = rowsFor(low);
    const gap = levels > 1
      ? Math.max(MIN_GAP, Math.min(MAX_GAP, Math.floor((available - heights) / (levels - 1))))
      : 0;
    let y = 0;
    rows.forEach((row) => { row.y = y; y += row.height + gap; });
    return { rows, total: y - gap };
  };

  const draw = () => {
    const width = Math.floor(canvas.clientWidth);
    if (!tree || width < 40) return;
    const available = availableHeight();
    drawnKey = `${width}x${available}`;
    const shown = levelsToShow();
    levelSelect.value = String(chosenLevels || shown);
    const { rows, total } = geometry(shown + 1, width, available);

    // Every person to draw, with the slot they occupy; open positions under people above the last level.
    const items = [];
    const place = (member, level, index, parent) => {
      const item = { member, level, index, parent };
      items.push(item);
      if (!member || level >= shown) return;
      ['left', 'right'].forEach((key, side) => place(member[key] || null, level + 1, index * 2 + side, item));
    };
    place(tree.root, 0, 0, null);

    const centre = (item) => (item.index + 0.5) * rows[item.level].slot;
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'bt-lines');
    const frame = Math.max(total, available - 16); // the frame fills the screen even for a small team
    svg.setAttribute('viewBox', `0 0 ${width} ${frame}`);
    svg.setAttribute('aria-hidden', 'true');
    const nodes = [];

    items.forEach((item) => {
      const row = rows[item.level];
      if (!item.member && row.size < 12) return; // empty circles that small are only noise
      if (item.parent) {
        const above = rows[item.parent.level];
        const startY = above.y + above.height;
        const midY = (startY + row.y) / 2;
        const path = document.createElementNS(SVG_NS, 'path');
        path.setAttribute('d', `M${centre(item.parent)} ${startY}V${midY}H${centre(item)}V${row.y}`);
        svg.append(path);
      }
      const holder = el('div', 'bt-item');
      holder.style.cssText = `left:${centre(item) - row.slot / 2}px;top:${row.y}px;width:${row.slot}px`;
      if (!item.member) {
        const empty = el('span', 'bt-open');
        empty.style.width = empty.style.height = `${row.size}px`;
        holder.append(empty);
      } else {
        const member = item.member;
        const node = el('button', `bt-node bt-node--${stateOf(member)}`);
        node.type = 'button';
        node.style.width = node.style.height = `${row.size}px`;
        node.style.fontSize = `${Math.max(8, row.size * 0.36)}px`;
        node.title = `${member.name} · ${member.member_id}`;
        node.setAttribute('aria-label', `${member.name}, ${member.member_id}, ${member.row ? `${SIDE[member.side]} side, level ${member.row}` : 'top of this view'}, ${member.activated ? 'activated' : 'not activated'}. Show details`);
        fill(node, member, row.size);
        node.addEventListener('click', () => showDetails(member));
        holder.append(node);
        const name = nameFor(member, row.slot);
        if (name) {
          const label = el('span', 'bt-label', name);
          label.style.fontSize = `${row.font}px`;
          label.style.maxWidth = `${Math.min(row.slot - 2, 130)}px`;
          holder.append(label);
        }
      }
      nodes.push(holder);
    });

    canvas.style.height = `${frame}px`;
    canvas.replaceChildren(svg, ...nodes);
  };

  /* ---- the same people as a table, for screen readers and printing ---- */
  const renderTable = () => {
    const body = table.querySelector('tbody');
    body.replaceChildren();
    const queue = [[tree.root, '']];
    while (queue.length) {
      const [member, parent] = queue.shift();
      const row = el('tr');
      [
        ['Level', String(member.row)],
        ['Side', SIDE[member.side] || '—'],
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
    try {
      const query = new URLSearchParams({ depth: String(FETCH_LEVELS) });
      if (memberId) query.set('member', memberId);
      tree = await api(`${root.dataset.url}?${query}`, { signal: controller.signal });
      root.dataset.member = tree.root.member_id;
      crumbs.replaceChildren(...tree.breadcrumb.map((crumb, index) => {
        const item = el('li');
        const button = el('button', 'btn btn-sm btn-outline-secondary', `${index ? '› ' : ''}${crumb.member_id}`);
        button.type = 'button';
        if (crumb.member_id === tree.root.member_id) button.setAttribute('aria-current', 'location');
        button.addEventListener('click', () => load(crumb.member_id));
        item.append(button);
        return item;
      }));
      crumbs.hidden = tree.breadcrumb.length < 2;
      const team = tree.counts;
      counts.textContent = `Left ${team.left} (${team.left_activated} activated) · Right ${team.right} (${team.right_activated} activated)`;
      renderTable();
      status.textContent = tree.root.has_children ? '' : 'No one is placed below this member yet.';
      draw();
    } catch (error) {
      if (error.name === 'AbortError') return;
      status.textContent = error.message;
    } finally {
      canvas.removeAttribute('aria-busy');
    }
  };

  levelSelect.addEventListener('change', () => { chosenLevels = Number(levelSelect.value); draw(); });
  searchForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const value = searchForm.elements.member.value.trim().toUpperCase();
    if (value) load(value);
  });

  // Rotating a phone, resizing a window or a browser bar appearing re-fits the same data.
  let pending = 0;
  const refit = () => {
    window.cancelAnimationFrame(pending);
    pending = window.requestAnimationFrame(() => {
      if (tree && `${Math.floor(canvas.clientWidth)}x${availableHeight()}` !== drawnKey) draw();
    });
  };
  new ResizeObserver(refit).observe(stage);
  window.addEventListener('resize', refit);

  load(root.dataset.member || '');
}
