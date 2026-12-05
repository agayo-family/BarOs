const CANVAS_SIZE = 120;
const SPRITE_OFFSET = 12;
const activeActions = new WeakMap();
const progress = (time, start, end) => Math.max(0, Math.min(1, (time - start) / (end - start)));
const fade = (time, start, end) => 1 - progress(time, start, end);

function pixel(ctx, x, y, size, color) {
 ctx.fillStyle = color;
 ctx.fillRect(Math.round(x), Math.round(y), size, size);
}

function line(ctx, x1, y1, x2, y2, width, color) {
 const length = Math.max(1, Math.ceil(Math.max(Math.abs(x2 - x1), Math.abs(y2 - y1))));
 ctx.fillStyle = color;
 for (let step = 0; step <= length; step++) {
  ctx.fillRect(Math.round(x1 + (x2 - x1) * step / length - width / 2),
   Math.round(y1 + (y2 - y1) * step / length - width / 2), width, width);
 }
}

function trace(ctx, points, amount, width, color) {
 const extent = amount * (points.length - 1);
 for (let index = 0; index < extent; index++) {
  const [x, y] = points[index], [endX, endY] = points[index + 1];
  const fraction = Math.min(1, extent - index);
  line(ctx, x, y, x + (endX - x) * fraction, y + (endY - y) * fraction, width, color);
 }
}

function shape(ctx, points, color) {
 ctx.fillStyle = color;
 ctx.beginPath();
 ctx.moveTo(...points[0]);
 for (const point of points.slice(1)) ctx.lineTo(...point);
 ctx.closePath();
 ctx.fill();
}

function facet(ctx, x, y, radius, edge, light) {
 shape(ctx, [[x, y - radius], [x + radius, y], [x, y + radius], [x - radius, y]], edge);
 shape(ctx, [[x, y - radius], [x, y + radius], [x - radius, y]], light);
}

function glow(ctx, x, y, radius, color) {
 line(ctx, x - radius, y, x + radius, y, 1, color);
 line(ctx, x, y - radius, x, y + radius, 1, color);
 pixel(ctx, x - 1, y - 1, 2, '#fff3cb');
}

function fire(ctx, time, power, stage) {
 const [x, y] = [[38, 42], [29, 37], [15, 32]][stage - 1];
 const charge = progress(time, 0.04, 0.34);
 if (time < 0.34) {
  ctx.globalAlpha = charge;
  glow(ctx, x - 2, y, 2 + power, '#ffb440');
  return;
 }
 const reach = Math.min(x + 10, (24 + power * 13) * progress(time, 0.34, 0.53));
 const width = (5 + power * 6) * fade(time, 0.73, 0.91);
 const curl = Math.sin(time * 22) * 2;
 if (width > 0) {
  shape(ctx, [[x, y], [x - reach * 0.42, y - width * 0.63],
   [x - reach * 0.75, y - width - curl], [x - reach, y - width * 0.55],
   [x - reach * 0.8, y + width * 0.35], [x - reach * 0.5, y + width * 0.7]], '#e84226');
  shape(ctx, [[x, y], [x - reach * 0.52, y - width * 0.48],
   [x - reach * 0.89, y - width * 0.69], [x - reach * 0.68, y + width * 0.22],
   [x - reach * 0.36, y + width * 0.33]], '#ff9b2f');
  line(ctx, x - 1, y, x - reach * 0.56, y - width * 0.24, 2, '#fff1aa');
 }
 for (let index = 0; index < 6 + power * 6; index++) {
  const flight = progress(time, 0.38 + index * 0.018, 0.93);
  if (!flight || flight === 1) continue;
  ctx.globalAlpha = (1 - flight) * 0.95;
  pixel(ctx, x - flight * (25 + index * 1.4), y + (index % 2 ? 1 : -1) * flight * (4 + index),
   index % 3 === 0 ? 2 : 1, index % 2 ? '#ff8b38' : '#ffde78');
 }
}

function feathers(ctx, time, power) {
 const open = progress(time, 0.12, 0.58);
 ctx.globalAlpha = Math.min(open * 2, fade(time, 0.72, 1));
 for (let index = 0; index < 4 + power * 4; index++) {
  const side = index % 2 ? -1 : 1;
  const arc = index / 8 + open * 1.15;
  const x = 48 + side * (24 + Math.sin(arc * 2.4) * 24);
  const y = 53 - open * 53 + index * 4;
  shape(ctx, [[x, y], [x + side * 4, y - 9], [x + side * 8, y - 11],
   [x + side * 7, y - 3], [x + side * 4, y + 1]], '#ed6846');
  line(ctx, x, y + 3, x + side * 7, y - 9, 2, '#ffd984');
 }
 glow(ctx, 48, 32 - open * 34, 3 + power * 3, '#ffeec5');
}

function memoryTree(ctx, time, power) {
 const rise = progress(time, 0.14, 0.65);
 const top = 83 - (66 + 20 * power) * rise;
 ctx.globalAlpha = fade(time, 0.78, 1);
 line(ctx, 49, 86, 47, top, 3, '#a48157');
 for (const side of [-1, 1]) {
  for (let branch = 1; branch <= 3; branch++) {
   const y = 83 - (branch * 19 + 10) * rise;
   const x = 49 + side * (branch === 3 ? 31 : 52) * rise;
   const amount = progress(time, 0.24 + branch * 0.04, 0.61);
   line(ctx, 48, y + 14 * rise, 48 + (x - 48) * amount, y - 4 * rise, 2, '#83ad54');
   if (amount > 0.8) facet(ctx, x, y - 6, 3 + branch + power * 2, '#4c986a', '#c5f195');
  }
 }
}

function tideWave(ctx, time, power) {
 const travel = progress(time, 0.15, 0.83);
 ctx.globalAlpha = Math.min(travel * 4, fade(time, 0.73, 1));
 for (let index = 0; index < 2 + power * 2; index++) {
  const y = 73 + index * 6;
  const crest = -18 + travel * (100 + 11 * power) - index * 10;
  trace(ctx, [[crest - 21, y + 7], [crest - 11, y + 5], [crest - 4, y - 4],
   [crest + 4, y - 8], [crest + 9, y - 4], [crest + 4, y], [crest + 17, y + 4]], 1, 3, '#3baac8');
  line(ctx, crest - 4, y - 5, crest + 5, y - 7, 2, '#e1faf5');
  facet(ctx, crest + 7, y - 13 - travel * 7, 2, '#59b8cc', '#ccf8ff');
 }
}

function orbitMoons(ctx, time, power) {
 const turn = progress(time, 0.13, 0.85);
 ctx.globalAlpha = Math.min(turn * 5, fade(time, 0.76, 1));
 for (let index = 0; index < 2 + Math.round(power); index++) {
  const angle = turn * 6.28 + index * 2.1;
  const x = 48 + Math.cos(angle) * (37 + power * 8);
  const y = 42 + Math.sin(angle) * 19;
  const r = 5 + power * 3 + index;
  shape(ctx, [[x - r, y - 2], [x - 3, y - r], [x + 2, y - r], [x - 1, y - 1],
   [x + 3, y + 3], [x + r, y + 1], [x + 3, y + r], [x - 3, y + r], [x - r, y + 3]], '#e4cbff');
  glow(ctx, x - 8, y + 7, 2, '#ad8cf1');
 }
}

function thunder(ctx, time, power, stage) {
 const side = stage === 2 ? -1 : 1;
 const x = side === 1 ? 84 : 7;
 const charge = progress(time, 0.08, 0.43);
 ctx.globalAlpha = charge * fade(time, 0.77, 1);
 shape(ctx, [[x - 14, 14], [x - 14, 6], [x - 8, 6], [x - 6, 0], [x + 4, 0],
  [x + 8, 4], [x + 14, 4], [x + 17, 8], [x + 17, 14]], '#657cd0');
 line(ctx, x - 11, 6, x - 2, 4, 2, '#c2daff');
 const bolt = progress(time, 0.39, 0.52);
 if (!bolt) return;
 ctx.globalAlpha = fade(time, 0.65, 0.86);
 const impact = 63 + power * 23;
 const points = [[x, 13], [x - side * 8, 32], [x + side * 5, 28], [x - side * 5, 49],
  [x + side * 4, 47], [x - side * 7, impact]];
 trace(ctx, points, bolt, 5 + Math.round(power), '#536de5');
 trace(ctx, points, bolt, 2, '#dbfbff');
 trace(ctx, [[x - side * 5, 48], [x + side * 13, 59], [x + side * 10, 71]], bolt, 1, '#a1cbff');
 if (bolt === 1) glow(ctx, x - side * 7, impact, 5 + power * 3, '#b8d7ff');
}

function refraction(ctx, time, power) {
 const colors = ['#da93fa', '#9d9cf9', '#77c9f6', '#81e5d6', '#c9ed83', '#ffd888', '#f4a8ba'];
 const lift = progress(time, 0.15, 0.67);
 ctx.globalAlpha = fade(time, 0.73, 1);
 for (let index = 0; index < colors.length; index++) {
  const angle = Math.PI * (0.18 + index * 0.108);
  const radius = (38 + 17 * power) * lift;
  const x = 48 + Math.cos(angle) * radius, y = 44 - Math.sin(angle) * radius;
  line(ctx, 48, 44, x, y, 2, colors[index]);
  if (lift > 0.45) facet(ctx, x, y, 3 + power, '#6686b6', colors[index]);
 }
 if (lift) glow(ctx, 48, 44, 4 + power, '#a8fff1');
}

function hourglass(ctx, time, power) {
 const x = 85, top = 18, bottom = 65 + power * 7;
 ctx.globalAlpha = Math.min(progress(time, 0.08, 0.26), fade(time, 0.76, 1));
 const side = 10 + power * 3, middle = (top + bottom) / 2;
 line(ctx, x - side - 3, top, x + side + 3, top, 3, '#d7a769');
 line(ctx, x - side - 3, bottom, x + side + 3, bottom, 3, '#d7a769');
 for (const direction of [-1, 1]) {
  trace(ctx, [[x + direction * side, top], [x + direction * 2, middle], [x + direction * side, bottom]], 1, 2, '#b7cde0');
 }
 const flow = progress(time, 0.27, 0.48) * fade(time, 0.58, 0.8);
 for (let index = 0; index < 5; index++) pixel(ctx, x + index % 2, middle + flow * (index * 4 + 1), 2, '#ffe199');
 shape(ctx, [[x - side + 2, bottom - 3], [x, bottom - 10 - flow * 4], [x + side - 2, bottom - 3]], '#cf9252');
}

function inkScript(ctx, time, power) {
 const length = progress(time, 0.13, 0.72);
 ctx.globalAlpha = fade(time, 0.82, 1);
 const strokes = [[53, 65], [69, 64], [81, 57], [91, 46], [86, 34], [77, 34], [73, 40],
  [80, 46], [96, 42], [104, 35 - power * 9]];
 trace(ctx, strokes, length, 4, '#584093');
 trace(ctx, strokes, length, 1, '#ecc8ff');
 const point = strokes[Math.min(strokes.length - 1, Math.round(length * (strokes.length - 1)))];
 facet(ctx, point[0], point[1], 3, '#e89a52', '#ffe8ad');
 if (length > 0.67) {
  for (let index = 0; index < 3 + power * 2; index++) pixel(ctx, 78 + index * 4, 69 + index % 2 * 4, 2, '#c8a9e3');
 }
}

function iceCastle(ctx, time, power) {
 const build = progress(time, 0.24, 0.69);
 ctx.globalAlpha = fade(time, 0.78, 1);
 for (let index = 0; index < 5; index++) {
  const x = 4 + index * 22;
  const height = (18 + Math.abs(2 - index) * 10 + power * 16) * build;
  shape(ctx, [[x - 5, 92], [x - 4, 92 - height * 0.65], [x + 2, 92 - height],
   [x + 7, 92 - height * 0.64], [x + 6, 92]], '#4784c0');
  shape(ctx, [[x - 5, 92], [x - 4, 92 - height * 0.65], [x + 2, 92 - height], [x + 1, 92]], '#b6f1ff');
  if (build > 0.2) pixel(ctx, x + 7, 65 - height * 0.4, 2, '#d4f4ff');
 }
 if (build) line(ctx, 5, 93, 93, 93, 1, '#b1e3ff');
}

function constellation(ctx, time, power) {
 const points = [[5, 62], [14, 37], [31, 16], [55, 11 - power * 7], [78, 23], [96, 42]];
 const draw = progress(time, 0.05, 0.75);
 ctx.globalAlpha = fade(time, 0.8, 1);
 trace(ctx, points, draw, 1, '#a18ff2');
 for (let index = 0; index < draw * points.length; index++) {
  glow(ctx, points[index][0], points[index][1], 2 + index % 3 + power, '#e5c4ff');
 }
}

function blossom(ctx, time, power) {
 const x = 86, rise = progress(time, 0.15, 0.57);
 const y = 90 - (25 + 18 * power) * rise;
 ctx.globalAlpha = fade(time, 0.82, 1);
 trace(ctx, [[x - 9, 89], [x - 4, 79], [x, y]], rise, 2, '#74af5b');
 if (rise > 0.52) {
  shape(ctx, [[x - 5, y + 20], [x - 14, y + 13], [x - 13, y + 9], [x - 5, y + 11], [x + 1, y + 18]], '#a2cd63');
  shape(ctx, [[x - 2, y + 17], [x + 5, y + 7], [x + 13, y + 5], [x + 10, y + 13]], '#63ab5f');
 }
 const open = progress(time, 0.51, 0.68);
 if (!open) return;
 for (let index = 0; index < 6; index++) {
  const angle = index * Math.PI / 3;
  const r = (5 + power * 4) * open;
  facet(ctx, x + Math.cos(angle) * r, y + Math.sin(angle) * r, (3 + power) * open, '#e49742', '#ffed91');
 }
 facet(ctx, x, y, 3 + power, '#d78a42', '#fff0a3');
}

function sandstorm(ctx, time, power) {
 const swirl = progress(time, 0.1, 0.82);
 ctx.globalAlpha = fade(time, 0.73, 1);
 const count = 18 + power * 12;
 for (let index = 0; index < count; index++) {
  const ring = index / count;
  if (ring > swirl + 0.18) break;
  const angle = ring * 14 + swirl * 11;
  const radius = (28 + power * 17) * (1 - ring * 0.45);
  const x = 48 + Math.cos(angle) * radius;
  const y = 90 - ring * 62 + Math.sin(angle) * 7;
  pixel(ctx, x, y, index % 4 === 0 ? 3 : 2, index % 2 ? '#ecb476' : '#e8d596');
  pixel(ctx, x - 6, y + 2, 1, '#a88550');
 }
}

function groundStrike(ctx, time, power) {
 const impact = progress(time, 0.36, 0.64);
 if (!impact) return;
 const radius = (29 + power * 24) * impact;
 ctx.globalAlpha = fade(time, 0.65, 1);
 for (const side of [-1, 1]) {
  const center = 48;
  const crack = [[center, 86], [center + side * radius * 0.32, 90], [center + side * radius * 0.48, 86],
   [center + side * radius * 0.66, 94], [center + side * radius, 97]];
  trace(ctx, crack, 1, 3, '#90544b');
  trace(ctx, crack, 1, 1, '#ffc978');
  for (let index = 1; index <= 4 + power * 3; index++) {
   const flight = progress(time, 0.36, 0.83 + index * 0.016);
   const x = 48 + side * (7 + index * 7 * flight);
   const y = 89 - Math.sin(flight * Math.PI) * (8 + index * 2);
   pixel(ctx, x, y, index % 2 ? 3 : 2, index % 2 ? '#ae795e' : '#ffd589');
  }
 }
}

function dreamWeave(ctx, time, power) {
 const thread = progress(time, 0.11, 0.72);
 ctx.globalAlpha = fade(time, 0.82, 1);
 const colors = ['#f2b2d8', '#b5a2ff', '#a6c6ee', '#f4d0a6'];
 for (let strand = 0; strand < 4; strand++) {
  const points = [];
  for (let index = 0; index <= 8; index++) {
   const x = 8 + index * 10;
   const y = 81 - Math.sin(index / 8 * Math.PI) * (19 + strand * 5 + power * 7) + strand * 2;
   points.push([x, y]);
  }
  trace(ctx, points, thread, 1, colors[strand]);
 }
 if (thread > 0.75) glow(ctx, 48, 54 - power * 8, 4, '#ffd9eb');
}

export const petActions = {
 ember: {name: 'Огненное дыхание', pose: 'breath', duration: 1700, poster: 0.58, draw: fire, follows: true},
 aurora: {name: 'Шлейф рассвета', pose: 'lift', duration: 1750, poster: 0.58, draw: feathers, behind: true},
 moss: {name: 'Дерево памяти', pose: 'focus', duration: 2100, poster: 0.7, draw: memoryTree, behind: true},
 tide: {name: 'Жемчужная волна', pose: 'sway', duration: 1750, poster: 0.62, draw: tideWave},
 moon: {name: 'Лунная орбита', pose: 'focus', duration: 2200, poster: 0.57, draw: orbitMoons},
 storm: {name: 'Грозовой разряд', pose: 'charge', duration: 1650, poster: 0.58, draw: thunder},
 prism: {name: 'Спектр призмы', pose: 'focus', duration: 1800, poster: 0.63, draw: refraction, behind: true},
 clock: {name: 'Пауза времени', pose: 'focus', duration: 2050, poster: 0.54, draw: hourglass},
 ink: {name: 'Живые чернила', pose: 'sway', duration: 1850, poster: 0.75, draw: inkScript},
 snow: {name: 'Ледяной дворец', pose: 'charge', duration: 2000, poster: 0.72, draw: iceCastle, behind: true},
 star: {name: 'Созвездие', pose: 'lift', duration: 1950, poster: 0.75, draw: constellation, behind: true},
 sprout: {name: 'Цветок Пипа', pose: 'focus', duration: 2000, poster: 0.72, draw: blossom},
 sand: {name: 'Песчаный вихрь', pose: 'sway', duration: 1900, poster: 0.65, draw: sandstorm},
 forge: {name: 'Удар о землю', pose: 'strike', duration: 1550, poster: 0.62, draw: groundStrike},
 dream: {name: 'Нити сна', pose: 'sway', duration: 1900, poster: 0.76, draw: dreamWeave},
};

export function stopPetAction(figure) {
 const active = activeActions.get(figure);
 if (!active) return;
 window.cancelAnimationFrame(active.frame);
 clearTimeout(active.timer);
 active.canvas.remove();
 figure.removeAttribute('data-pet-action');
 figure.style.removeProperty('--pet-action-duration');
 activeActions.delete(figure);
}

export function playPetAction(figure, {automatic = false} = {}) {
 if (!figure?.isConnected || figure.closest('[hidden],[inert]') || document.hidden) return;
 const action = petActions[figure.dataset.pet];
 if (!action) return;
 const preference = window.matchMedia?.('(prefers-reduced-motion: reduce)');
 if (automatic && preference?.matches) return;
 if (!automatic) figure.scrollIntoView?.({block: 'nearest', inline: 'nearest'});
 const replaying = activeActions.has(figure);
 stopPetAction(figure);

 const canvas = document.createElement('canvas');
 const context = canvas.getContext('2d');
 if (!context) return;
 canvas.width = CANVAS_SIZE;
 canvas.height = CANVAS_SIZE;
 canvas.className = 'pet-action-effect';
 if (action.behind) canvas.classList.add('pet-action-behind');
 canvas.setAttribute('aria-hidden', 'true');
 const stage = Number(figure.dataset.petStage);
 const power = (stage - 1) / 2;
 const active = {canvas};
 activeActions.set(figure, active);
 const surface = action.follows ? figure.querySelector('.pet-idle') : figure;
 surface.append(canvas);

 function draw(time) {
  context.clearRect(0, 0, CANVAS_SIZE, CANVAS_SIZE);
  context.save();
  context.translate(SPRITE_OFFSET, SPRITE_OFFSET);
  action.draw(context, time, power, stage);
  context.restore();
 }

 function showStill() {
  figure.removeAttribute('data-pet-action');
  draw(action.poster);
  active.timer = setTimeout(() => stopPetAction(figure), 1600);
 }

 if (preference?.matches) {
  showStill();
  return;
 }
 if (replaying) void figure.offsetWidth;
 figure.dataset.petAction = action.pose;
 figure.style.setProperty('--pet-action-duration', `${action.duration}ms`);
 let started;
 function tick(now) {
  if (!figure.isConnected || figure.closest('[hidden],[inert]') || document.hidden) {
   stopPetAction(figure);
   return;
  }
  if (preference?.matches) {
   if (automatic) stopPetAction(figure);
   else showStill();
   return;
  }
  started ??= now;
  const time = (now - started) / action.duration;
  if (time >= 1) {
   stopPetAction(figure);
   return;
  }
  draw(time);
  active.frame = window.requestAnimationFrame(tick);
 }
 active.frame = window.requestAnimationFrame(tick);
}

export function watchPetAction(figure) {
 if (!('IntersectionObserver' in window)) return () => {};
 let timer;
 function schedule(delay) {
  timer = setTimeout(() => {
   if (!activeActions.has(figure)) playPetAction(figure, {automatic: true});
   schedule(16000);
  }, delay);
 }
 const observer = new window.IntersectionObserver(([entry]) => {
  clearTimeout(timer);
  if (entry.isIntersecting && entry.intersectionRatio >= 0.65) schedule(4200);
  else stopPetAction(figure);
 }, {threshold: 0.65});
 observer.observe(figure);
 return () => {
  observer.disconnect();
  clearTimeout(timer);
  stopPetAction(figure);
 };
}
