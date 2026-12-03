const directions = [[0, -1], [1, 0], [0, 1], [-1, 0]];
const brick = /^(?:(?:cracked_|mossy_|chiseled_|infested_)?stone_bricks|stone_brick_stairs)$/;
const unsafe = /^(?:lava|water|bubble_column|fire|soul_fire|magma_block|powder_snow|cobweb|tripwire|pointed_dripstone|cactus|sweet_berry_bush|end_portal|.*pressure_plate)$/;
export const CORRIDOR_SEGMENT_STEPS = 12;
const MAX_CELLS = 256;
const MAX_STEPS = 512;
const SEARCH_RING = 24;
const MAX_RADIUS = 120;
const key = p => [p.x, p.y, p.z].join(',');
const cell = p => ({x: Math.floor(p.x), y: Math.round(p.y * 2) / 2, z: Math.floor(p.z)});
const same = (a, b) => a.x === b.x && a.y === b.y && a.z === b.z;
const neighbor = (a, b) => Math.abs(a.x - b.x) + Math.abs(a.z - b.z) === 1 && Math.abs(a.y - b.y) <= 1;
const arch = name => brick.test(name) || name === 'smooth_stone_slab' || name === 'stone_brick_slab';
const obstacle = b => !b || unsafe.test(b.name) || b.getProperties?.().waterlogged === true;

function clearSight(bot, point) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const ray = point.minus(eye), length = ray.norm();
  if (length < 0.01) return true;
  const direction = ray.scaled(1 / length);
  return !bot.world.raycast(eye, direction, length, (block, iterator) => {
    const hit = iterator.intersect(block.shapes, block.position);
    if (!hit) return false;
    // RaycastIterator 会检查整个已进入的方块格，即使碰撞面比射线终点更远。
    const along = hit.pos.minus(eye).dot(direction);
    return along >= 0 && along < length - 0.025;
  });
}

// 眼轨迹结束后，从角色眼位向可见的地板、墙和台阶投射短射线；不枚举区块中的门房或楼梯。
export function seeStrongholdMasonry(bot) {
  if (!bot.world?.raycast || !bot.entity?.position?.offset || !bot.entity.onGround) return false;
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const markers = new Set();
  let hasBrick = false;
  const observe = (dx, dy, dz) => {
    const end = eye.offset(dx, dy, dz);
    const hit = bot.world.raycast(eye, end.minus(eye).normalize(), 7);
    if (hit && arch(hit.name)) {
      markers.add(String(hit.position));
      hasBrick ||= brick.test(hit.name);
    }
    return hasBrick && markers.size >= 2;
  };
  observe(0, -1, 0);
  for (const [x,z] of [...directions, [1,1], [1,-1], [-1,1], [-1,-1]]) {
    for (const y of [0,-0.5,0.5,-1.5]) if (observe(x,y,z)) return true;
  }
  return false;
}

// 在相邻一格查询碰撞形状；半砖和台阶的顶面可以落在半格高度。支撑面须从当前眼位实际可见。
function landing(bot, origin, dx, dz, {sight = true, doorway = false} = {}) {
  const position = bot.entity.position;
  const column = position.floored().offset(origin.x - Math.floor(position.x) + dx, 0, origin.z - Math.floor(position.z) + dz);
  for (let y = Math.floor(origin.y + 1); y >= Math.floor(origin.y - 2); y--) {
    const p = column.offset(0, y - column.y, 0), block = bot.blockAt(p, false);
    if (obstacle(block) || !block.shapes.length || /(?:door|bars|wall|fence|trapdoor|button)$/.test(block.name)) continue;
    const shapes = block.shapes.filter(([x0,,z0,x1,,z1]) => x0 < .78 && x1 > .22 && z0 < .78 && z1 > .22);
    if (!shapes.length) continue;
    const top = Math.max(...shapes.map(s => s[4])), height = y + top;
    if (Math.abs(height - origin.y) > 1 || !Number.isInteger(height * 2)) continue;
    const feet = p.offset(.5, top, .5);
    const gate = doorway && closedDoor(bot, feet);
    let clear = true;
    for (let h = y; h <= Math.floor(height + 1.79); h++) {
      const body = bot.blockAt(p.offset(0,h-y,0),false);
      const doorHalf = gate && body?.name === gate.name && [gate.position.y, gate.position.y + 1].includes(h);
      if (obstacle(body) || !doorHalf && body.shapes.some(([x0,y0,z0,x1,y1,z1]) =>
        x0 < .79 && x1 > .21 && z0 < .79 && z1 > .21 && h + y1 > height+.001 && h + y0 < height+1.8)) {
        clear = false;
        break;
      }
    }
    const seesSupport = !sight || [[0,0],[-dx*.2,-dz*.2]].some(([x,z]) => clearSight(bot,feet.offset(x,.05,z)));
    if (!clear || !(seesSupport || gate && visibleDoorHalf(bot, gate))) continue;
    return {x:p.x,y:height,z:p.z};
  }
  return null;
}

function closedDoor(bot, feet) {
  const door = bot.blockAt(feet.floored(),false);
  if (!door?.name.endsWith('_door') || door.getProperties().open) return null;
  return door.getProperties().half === 'upper' ? bot.blockAt(door.position.offset(0,-1,0),false) : door;
}

function visibleDoorHalf(bot, door) {
  const upper = bot.blockAt(door.position.offset(0,1,0),false);
  return [door, upper].find(block => block?.name === door.name && bot.canSeeBlock?.(block));
}

function doorControl(bot, door) {
  if (door.name !== 'iron_door') return visibleDoorHalf(bot, door);
  // 只认石砖门柱上紧邻天然铁门的墙钮。打开后仍须看到服务端门状态改变才能踏入。
  for (const [dx,dz] of directions) {
    const jamb = door.position.offset(dx,1,dz);
    if (!brick.test(bot.blockAt(jamb,false)?.name || '')) continue;
    for (const [sx,sz,facing] of [[1,0,'east'],[-1,0,'west'],[0,1,'south'],[0,-1,'north']]) {
      if (dx*sx + dz*sz !== 0) continue;
      const button = bot.blockAt(jamb.offset(sx,0,sz),false);
      const properties = button?.getProperties?.();
      if (button?.name === 'stone_button' && properties.face === 'wall' && properties.facing === facing &&
          button.position.offset(.5,.5,.5).distanceTo(bot.entity.position.offset(0,1.62,0)) < 4.5 &&
          bot.canSeeBlock?.(button)) return button;
    }
  }
  return null;
}

async function openDoor(ctx, next, health) {
  const bot = ctx.bot, pos = bot.entity.position.floored();
  const door = closedDoor(bot, pos.offset(next.x-pos.x,Math.floor(next.y)-pos.y,next.z-pos.z));
  if (!door) return true;
  const control = doorControl(bot,door);
  if (!control || !bot.activateBlock || !safe(ctx,health)) return false;
  await bot.activateBlock(control);
  for (let i=0;i<6 && safe(ctx,health);i++) {
    if (bot.blockAt(door.position,false)?.getProperties?.().open) return true;
    await ctx.sleep(50);
  }
  return false;
}

export function validCorridor(state) {
  const valid = p => p && Number.isSafeInteger(p.x) && Math.abs(p.x) <= 30_000_000 &&
    Number.isSafeInteger(p.z) && Math.abs(p.z) <= 30_000_000 &&
    typeof p.y === 'number' && Number.isSafeInteger(p.y * 2) && p.y >= -64 && p.y <= 320;
  if (!state || !valid(state.origin) || !Number.isInteger(state.steps) || state.steps<0 || state.steps>MAX_STEPS ||
      !Array.isArray(state.visited) || !state.visited.length || state.visited.length>MAX_CELLS ||
      !Array.isArray(state.path) || !state.path.length || state.path.length>state.visited.length ||
      !state.visited.every(valid) || !state.path.every(valid) || !Number.isInteger(state.radius) ||
      state.radius < SEARCH_RING || state.radius > MAX_RADIUS || state.radius % SEARCH_RING ||
      !Array.isArray(state.parents) || state.parents.length !== state.visited.length || state.parents[0] !== null ||
      !state.parents.slice(1).every((parent, i) => Number.isInteger(parent) && parent >= 0 && parent <= i &&
        neighbor(state.visited[parent],state.visited[i+1])) || !Array.isArray(state.deferred) ||
      state.deferred.length > state.visited.length || !state.deferred.every(row => row && Number.isInteger(row.at) &&
        row.at >= 0 && row.at < state.visited.length && Number.isInteger(row.radius) && row.radius > SEARCH_RING &&
        row.radius <= MAX_RADIUS && row.radius % SEARCH_RING === 0) ||
      new Set(state.deferred.map(row => row.at)).size !== state.deferred.length) return false;
  const visited = new Set(state.visited.map(key));
  const index = state.visited.findIndex(p => same(p,state.path.at(-1)));
  if (index < 0 || !same(state.origin,state.visited[0]) || state.steps < state.visited.length - 1 ||
      (state.steps - (state.path.length - 1)) % 2 || visited.size !== state.visited.length ||
      !(state.destination === null || state.deferred.some(({at,radius}) => at === state.destination && radius <= state.radius))) return false;
  const route = trailTo(state,index);
  return route.length === state.path.length && route.every((point,i) => same(point,state.path[i]));
}

function trailTo(state, index) {
  const route = [];
  for (let at = index; at !== null; at = state.parents[at]) route.push(state.visited[at]);
  return route.reverse();
}

function walkTowardFrontier(state) {
  const route = trailTo(state,state.destination);
  const ancestor = state.path.findLastIndex((p,i) => route[i] && same(p, route[i]));
  return ancestor === state.path.length - 1 ? route[ancestor+1] : state.path.at(-2);
}

function safe(ctx, health) {
  const bot = ctx.bot;
  return !ctx.interrupted && Number.isFinite(bot.health) && bot.health >= health && bot.health > 12 &&
    ['overworld','minecraft:overworld'].includes(bot.game?.dimension) && !ctx.findHostile(12);
}

async function walk(ctx, next, start, health) {
  const bot = ctx.bot;
  try {
    for (let tick=0; tick<28; tick++) {
      if (!safe(ctx,health)) return false;
      const p = bot.entity.position;
      const dx = next.x - start.x, dz = next.z - start.z;
      let x = next.x + .5 - p.x, z = next.z + .5 - p.z;
      const distance = Math.hypot(x,z);
      if (distance <= .24 && Math.abs(next.y-p.y)<.03 && bot.entity.onGround) return true;
      const surface = landing(bot,start,dx,dz,{sight:false});
      if (distance>1.85 || p.y<Math.min(start.y,next.y)-.12 || !surface || !same(surface,next)) return false;
      // 直角进窄门前先贴齐通道中心，避免沿对角线把肩卡在门柱。
      if (same(cell(p),start)) {
        if (dx && Math.abs(z) > .18) x = 0;
        if (dz && Math.abs(x) > .18) z = 0;
      }
      await bot.look(Math.atan2(-x,-z),0,true);
      if (!safe(ctx,health)) return false;
      bot.setControlState('jump', next.y - p.y > .61 && bot.entity.onGround);
      bot.setControlState('forward', distance > .17);
      await ctx.sleep(50);
    }
    return false;
  } finally {
    bot.setControlState('forward',false);
    bot.setControlState('jump',false);
  }
}

export async function exploreStrongholdCorridor(ctx, saved, onFootstep, seeFrames) {
  const bot = ctx.bot, health = bot.health;
  if (!bot.entity?.position?.floored || !bot.world?.raycast || !bot.look || !bot.setControlState || !ctx.sleep) return null;
  const start = cell(bot.entity.position);
  if (!saved && !seeStrongholdMasonry(bot)) return null;
  if (saved && !validCorridor(saved)) return {state:saved,stop:'invalid_corridor_checkpoint'};
  const state = saved ? {...saved,path:[...saved.path],visited:[...saved.visited],parents:[...saved.parents],deferred:[...saved.deferred]}
    : {origin:start,path:[start],visited:[start],steps:0,parents:[null],radius:SEARCH_RING,deferred:[],destination:null};
  if (!same(start,state.path.at(-1)) || !bot.entity.onGround) return {state,stop:'corridor_position_changed'};
  const visited = new Map(state.visited.map((p,i) => [key(p),i])), missed = new Set();
  if (!safe(ctx,health)) return {state,stop:'corridor_unsafe'};
  const initialScan = seeFrames(state);
  onFootstep(state);
  if (initialScan.frames.length || !initialScan.fresh || !initialScan.stable) return {state,scan:initialScan};
  for (let step=0;step<CORRIDOR_SEGMENT_STEPS;step++) {
    if (!safe(ctx,health)) return {state,stop:'corridor_unsafe'};
    if (state.steps>=MAX_STEPS) return {state,stop:'corridor_step_limit'};
    const here = state.path.at(-1), parent = state.path.at(-2);
    const hereIndex = visited.get(key(here));
    if (state.destination === hereIndex) state.destination = null;
    const points = directions.map(([dx,dz]) => landing(bot,here,dx,dz,{doorway:true})).filter(Boolean);
    const unknown = points.filter(p => !visited.has(key(p)) && !missed.has(key(here)+'>'+key(p)));
    const ring = p => Math.max(SEARCH_RING, Math.ceil(Math.hypot(p.x-state.origin.x,p.z-state.origin.z)/SEARCH_RING)*SEARCH_RING);
    const otherRing = unknown.map(ring).filter(radius => radius > state.radius && radius <= MAX_RADIUS);
    state.deferred = state.deferred.filter(({at}) => at !== hereIndex);
    if (otherRing.length) state.deferred.push({at:hereIndex,radius:Math.min(...otherRing)});
    const fresh = unknown.filter(p => ring(p) <= state.radius);
    const scores = new Map();
    for (const p of fresh) {
      const dx = p.x - here.x, dz = p.z - here.z;
      let ahead = p, score = 0;
      for (let i=0; i<5 && ahead; i++) {
        const point = ahead;
        const parallel = state.visited.some(v => Math.abs(v.y-point.y) < .5 &&
          Math.max(Math.abs(v.x-point.x),Math.abs(v.z-point.z)) <= 1 && !same(v,here));
        score += visited.has(key(point)) ? -2 : parallel ? -.3 : 1;
        ahead = landing(bot,point,dx,dz);
      }
      const straight = parent && (dx*(here.x-parent.x)+dz*(here.z-parent.z));
      const gate = closedDoor(bot, bot.entity.position.offset(dx, p.y-bot.entity.position.y, dz));
      const passage = gate && doorControl(bot, gate) ? 6 : 0;
      scores.set(p,score + (straight || 0)*.6 + (p.y<here.y ? 2 : 0) + passage);
    }
    fresh.sort((a,b) => scores.get(b)-scores.get(a));
    const canDiscover = state.visited.length < MAX_CELLS;
    let next = canDiscover && fresh[0] || parent;
    if (state.destination === null && !next && canDiscover && state.deferred.length) {
      // 先查近处，之后沿真正走过的路返回更远的岔口，避免一直在同一条深支路挖掘。
      const selected = [...state.deferred].sort((a,b) => a.radius-b.radius || a.at-b.at)[0];
      state.radius = Math.max(state.radius,selected.radius);
      state.destination = selected.at;
    }
    if (state.destination !== null) next = walkTowardFrontier(state);
    if (!next) return {state,stop:parent?'corridor_return_blocked':'corridor_exhausted'};
    const checked = landing(bot,here,next.x-here.x,next.z-here.z,{sight:false,doorway:true});
    if (!checked || !same(checked,next)) return {state,stop:'corridor_return_blocked'};
    if (!await openDoor(ctx,next,health) || !await walk(ctx,next,here,health)) {
      if (!safe(ctx,health) || !same(cell(bot.entity.position),here) || !bot.entity.onGround || visited.has(key(next))) {
        ctx.log?.('要塞走廊本步未确认', {from: here, to: next, position: bot.entity.position, grounded: bot.entity.onGround});
        return {state,stop:'corridor_step_unconfirmed'};
      }
      missed.add(key(here)+'>'+key(next));
      continue;
    }
    state.steps++;
    if (!visited.has(key(next))) {
      visited.set(key(next),state.visited.length);
      state.visited.push(next);
      state.parents.push(hereIndex);
    }
    state.path = trailTo(state,visited.get(key(next)));
    const scan=seeFrames(state);
    onFootstep(state);
    if (scan.frames.length || !scan.fresh || !scan.stable) return {state,scan};
  }
  return {state};
}
