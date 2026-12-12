'use strict';

// Mono metadata and the live singleton must agree before an input can be armed.
const keys = Object.freeze({ W: 119, S: 115, Shift: 304, Space: 32, CapsLock: 301, A: 97, D: 100, E: 101, P: 112,
    One: 49, Two: 50, Three: 51, Four: 52, Five: 53, Six: 54, V: 118, C: 99 });
const maxRouteFrames = 120;
const nil = ptr(0);
const mono = Process.findModuleByName('mono-2.0-bdwgc.dll');
if (Process.arch !== 'x64' || mono === null) throw new Error('Expected an initialized x64 Mono battle');

function api(name, result, parameters) {
    return new NativeFunction(mono.getExportByName('mono_' + name), result, parameters);
}

const rootDomain = api('get_root_domain', 'pointer', []);
const domainOfThread = api('domain_get', 'pointer', []);
const attach = api('thread_attach', 'pointer', ['pointer']);
const detach = api('thread_detach', 'void', ['pointer']);
const assemblies = api('assembly_foreach', 'void', ['pointer', 'pointer']);
const imageOf = api('assembly_get_image', 'pointer', ['pointer']);
const imageName = api('image_get_name', 'pointer', ['pointer']);
const classOf = api('class_from_name', 'pointer', ['pointer', 'pointer', 'pointer']);
const objectClass = api('object_get_class', 'pointer', ['pointer']);
const className = api('class_get_name', 'pointer', ['pointer']);
const classNamespace = api('class_get_namespace', 'pointer', ['pointer']);
const classSize = api('class_instance_size', 'int', ['pointer']);
const classIsEnum = api('class_is_enum', 'int', ['pointer']);
const enumBase = api('class_enum_basetype', 'pointer', ['pointer']);
const classVTable = api('class_vtable', 'pointer', ['pointer', 'pointer']);
const typeClass = api('class_from_mono_type', 'pointer', ['pointer']);
const typeCode = api('type_get_type', 'int', ['pointer']);
const methodOf = api('class_get_method_from_name', 'pointer', ['pointer', 'pointer', 'int']);
const methodClass = api('method_get_class', 'pointer', ['pointer']);
const methodFlags = api('method_get_flags', 'uint', ['pointer', 'pointer']);
const signatureOf = api('method_signature', 'pointer', ['pointer']);
const paramCount = api('signature_get_param_count', 'uint', ['pointer']);
const paramType = api('signature_get_params', 'pointer', ['pointer', 'pointer']);
const returnType = api('signature_get_return_type', 'pointer', ['pointer']);
const fieldOf = api('class_get_field_from_name', 'pointer', ['pointer', 'pointer']);
const fieldParent = api('field_get_parent', 'pointer', ['pointer']);
const fieldFlags = api('field_get_flags', 'uint', ['pointer']);
const fieldType = api('field_get_type', 'pointer', ['pointer']);
const fieldOffset = api('field_get_offset', 'uint', ['pointer']);
const readStatic = api('field_static_get_value', 'void', ['pointer', 'pointer', 'pointer']);
const compile = api('compile_method', 'pointer', ['pointer']);
const invoke = api('runtime_invoke', 'pointer', ['pointer', 'pointer', 'pointer', 'pointer']);
const unbox = api('object_unbox', 'pointer', ['pointer']);

const domain = rootDomain();
if (domain.isNull()) throw new Error('Mono domain not ready');
let collector, singleton, vtable, xOffset, yOffset, leftOffset, attackOffset = null, entry, addKey, loadedImages;
const thread = attach(domain);
if (thread.isNull()) throw new Error('Cannot attach a Mono metadata thread');
try {
    const images = new Map();
    const visit = new NativeCallback(assembly => {
        const image = imageOf(assembly);
        if (image.isNull() || imageName(image).isNull()) return;
        const name = imageName(image).readUtf8String().replace(/\.dll$/i, '');
        if (!images.has(name)) images.set(name, []);
        images.get(name).push(image);
    }, 'void', ['pointer', 'pointer']);
    assemblies(visit, nil);
    loadedImages = images;
    const game = images.get('Assembly-CSharp');
    if (!game || game.length !== 1) throw new Error('Expected one loaded Assembly-CSharp');
    collector = classOf(game[0], Memory.allocUtf8String('Assets.Scripts.Input'), Memory.allocUtf8String('InputCollector'));
    if (collector.isNull()) throw new Error('InputCollector was not found');

    function method(name) {
        const found = methodOf(collector, Memory.allocUtf8String(name), 1);
        if (found.isNull() || !methodClass(found).equals(collector) || (methodFlags(found, Memory.alloc(4)) & 0x10)) {
            throw new Error('Unexpected instance method ' + name);
        }
        const signature = signatureOf(found);
        if (signature.isNull() || paramCount(signature) !== 1 || typeCode(returnType(signature)) !== 1) {
            throw new Error('Unexpected signature ' + name);
        }
        const iterator = Memory.alloc(Process.pointerSize);
        iterator.writePointer(nil);
        const parameter = paramType(signature, iterator);
        if (parameter.isNull()) throw new Error('Missing parameter ' + name);
        return [found, parameter];
    }

    const [collect, floatType] = method('Collect');
    const [keyMethod, keyType] = method('AddKey');
    const keyClass = typeClass(keyType);
    if (typeCode(floatType) !== 12 || typeCode(keyType) !== 17 || keyClass.isNull() || !classIsEnum(keyClass) ||
            classNamespace(keyClass).readUtf8String() !== 'UnityEngine' || className(keyClass).readUtf8String() !== 'KeyCode' ||
            typeCode(enumBase(keyClass)) !== 8) throw new Error('Unexpected Collect/AddKey parameter types');
    addKey = keyMethod;

    function field(name, isStatic) {
        const found = fieldOf(collector, Memory.allocUtf8String(name));
        if (found.isNull() || !fieldParent(found).equals(collector) || Boolean(fieldFlags(found) & 0x10) !== isStatic) {
            throw new Error('Unexpected field ' + name);
        }
        return found;
    }

    singleton = field('Instance', true);
    vtable = classVTable(domain, collector);
    if (vtable.isNull() || !typeClass(fieldType(singleton)).equals(collector)) throw new Error('Unexpected singleton type');
    const axes = [field('_axisX', false), field('_axisY', false)];
    const size = classSize(collector);
    [xOffset, yOffset] = axes.map(axis => {
        const offset = fieldOffset(axis);
        if (typeCode(fieldType(axis)) !== 12 || offset < 2 * Process.pointerSize || offset % 4 || offset + 4 > size) {
            throw new Error('Unexpected input axis layout');
        }
        return offset;
    });
    const left = field('_leftMouse', false);
    leftOffset = fieldOffset(left);
    if (typeCode(fieldType(left)) !== 2 || leftOffset < 16 || leftOffset >= size) throw new Error('Unexpected fire field');
    // The game's own Collect() forces _leftMouse while this public flag is set.
    const attack = fieldOf(collector, Memory.allocUtf8String('isAttack'));
    if (!attack.isNull() && fieldParent(attack).equals(collector) && !(fieldFlags(attack) & 0x10)
            && typeCode(fieldType(attack)) === 2) {
        const offset = fieldOffset(attack);
        if (offset > 0 && offset < size) attackOffset = offset;
    }
    if (xOffset === yOffset) throw new Error('Overlapping input axes');
    entry = compile(collect);
    if (entry.isNull()) throw new Error('Collect entry point unavailable');
} finally {
    detach(thread);
}

const instanceValue = Memory.alloc(Process.pointerSize);
const exception = Memory.alloc(Process.pointerSize);
const keyValue = Memory.alloc(4);
const keyArgs = Memory.alloc(Process.pointerSize);
keyArgs.writePointer(keyValue);
let hook, instance = nil, frameThread = 0, frames = 0, sequence = 0, disposed = false, attackWrote = false;
let pending = null, last = null, lastTurn = null, failure = null;
let combatEnabled = false, combat = null;
const userKeys = new Map();
const queuedKeys = [];
let queuedKeySequence = 0, queuedKeyReceipt = null, queuedKeyInFlight = null, lastQueuedRequest = null;
let backpackBindings = null, backpack = null;

function bindBackpack() {
    const attached = attach(domain);
    if (attached.isNull()) throw new Error('Cannot attach backpack metadata thread');
    try {
        const library = loadedImages.get('SSJJEntitas_Library');
        if (!library || library.length !== 1) throw new Error('Expected SSJJEntitas_Library for backpack input');
        const image = library[0];
        function klass(namespace, name) {
            const value = classOf(image, Memory.allocUtf8String(namespace), Memory.allocUtf8String(name));
            if (value.isNull()) throw new Error('Missing backpack class ' + name);
            return value;
        }
        function method(owner, name, parameters, result, isStatic = false) {
            const value = methodOf(owner, Memory.allocUtf8String(name), parameters.length);
            if (value.isNull() || !methodClass(value).equals(owner) || Boolean(methodFlags(value, Memory.alloc(4)) & 0x10) !== isStatic) {
                throw new Error('Unexpected backpack method ' + name);
            }
            const signature = signatureOf(value), iterator = Memory.alloc(Process.pointerSize);
            iterator.writePointer(nil);
            if (paramCount(signature) !== parameters.length || typeCode(returnType(signature)) !== result ||
                    parameters.some(code => typeCode(paramType(signature, iterator)) !== code)) {
                throw new Error('Unexpected backpack signature ' + name);
            }
            return value;
        }
        const contexts = klass('', 'Contexts'), player = klass('', 'PlayerContext');
        const entity = klass('', 'PlayerEntity'), command = klass('', 'UserCommandContext');
        const input = klass('Assets.Sources.Components.UserComand', 'InputComponent');
        const extensions = klass('', 'ContextsExtensions');
        const shared = fieldOf(contexts, Memory.allocUtf8String('_sharedInstance'));
        const bag = fieldOf(input, Memory.allocUtf8String('Bag'));
        if (shared.isNull() || !fieldParent(shared).equals(contexts) || !(fieldFlags(shared) & 0x10) ||
                bag.isNull() || !fieldParent(bag).equals(input) || fieldFlags(bag) & 0x10 || typeCode(fieldType(bag)) !== 8) {
            throw new Error('Unexpected backpack input fields');
        }
        const bagOffset = fieldOffset(bag);
        if (bagOffset < 16 || bagOffset + 4 > classSize(input)) throw new Error('Unexpected backpack input layout');
        const table = classVTable(domain, contexts);
        if (table.isNull()) throw new Error('Backpack contexts are not initialized');
        backpackBindings = { shared, table, input, bagOffset,
            player: method(contexts, 'get_player', [], 18),
            playerBag: method(contexts, 'get_playerBag', [], 18),
            command: method(contexts, 'get_userCommand', [], 18),
            actor: method(player, 'get_myPlayerEntity', [], 18),
            canChange: method(entity, 'IsCanChangeBag', [], 2),
            current: method(entity, 'GetCurrentBagId', [], 8),
            inputGetter: method(command, 'get_input', [], 18),
            findBag: method(extensions, 'GetEntityWithBagId', [18, 8], 18, true) };
    } finally {
        detach(attached);
    }
}

function backpackCall(method, self, parameters = nil) {
    exception.writePointer(nil);
    const result = invoke(method, self, parameters, exception);
    if (!exception.readPointer().isNull()) throw new Error('Backpack managed method raised an exception');
    return result;
}

function updateBackpack() {
    if (backpack === null || backpack.error || backpack.state === 'confirmed' || Date.now() >= backpack.end) return;
    const request = backpack, bindings = backpackBindings;
    try {
        instanceValue.writePointer(nil);
        readStatic(bindings.table, bindings.shared, instanceValue);
        const contexts = instanceValue.readPointer();
        if (contexts.isNull()) return;
        const player = backpackCall(bindings.player, contexts);
        if (player.isNull()) return;
        const actor = backpackCall(bindings.actor, player);
        if (actor.isNull()) return;
        request.current = unbox(backpackCall(bindings.current, actor)).readS32();
        if (request.current === request.slot) { request.state = 'confirmed'; return; }
        if (request.state === 'sent') return;
        request.state = 'waiting-for-change';
        if (unbox(backpackCall(bindings.canChange, actor)).readU8() === 0) return;
        const bags = backpackCall(bindings.playerBag, contexts);
        const slotValue = Memory.alloc(4), parameters = Memory.alloc(2 * Process.pointerSize);
        slotValue.writeS32(request.slot);
        parameters.writePointer(bags);
        parameters.add(Process.pointerSize).writePointer(slotValue);
        if (backpackCall(bindings.findBag, nil, parameters).isNull()) throw new Error('Requested backpack is not available');
        const command = backpackCall(bindings.command, contexts);
        const input = backpackCall(bindings.inputGetter, command);
        if (input.isNull() || !objectClass(input).equals(bindings.input)) throw new Error('Backpack input changed');
        // 与 PlayerBagModel.SelectBag 相同：由游戏下一帧把 Bag 转为 UserCmd.BagId。
        input.add(bindings.bagOffset).writeS32(request.slot);
        request.state = 'sent';
    } catch (error) {
        request.error = error instanceof Error ? error.message : String(error);
    }
}

function finish(reason) {
    if (pending !== null) {
        const { id, frames, turnRequested, turnApplied } = pending;
        last = { id, frames, reason, turnRequested, turnApplied };
        pending = null;
    }
}

function waitingTurn(step, now) {
    return step.turnRequested && !step.turnApplied && now < step.turnEnd;
}

function expired(now = Date.now()) {
    if (pending === null) return false;
    if (now >= pending.start && now >= pending.end && waitingTurn(pending, now)) {
        if (pending.keyCodes.length !== 0) pending.keyCodes = [];
        return false;
    }
    if (now < pending.start || now >= pending.end) {
        finish('expired');
        return true;
    }
    return false;
}

function clearFire() {
    if (!combatEnabled || instance.isNull()) return;
    const attached = domainOfThread().equals(domain);
    const managedThread = attached ? nil : attach(domain);
    if (!attached && managedThread.isNull()) throw new Error('Cannot attach for fire release');
    try {
        instanceValue.writePointer(nil);
        readStatic(vtable, singleton, instanceValue);
        const current = instanceValue.readPointer();
        if (current.equals(instance) && objectClass(current).equals(collector)) {
            current.add(leftOffset).writeU8(0);
            if (attackOffset !== null && attackWrote) current.add(attackOffset).writeU8(0);
            attackWrote = false;
        }
    } finally {
        if (!attached) detach(managedThread);
    }
}

function finishQueuedKey(key, state) {
    key.state = state;
    // A returning native call can be older than a request accepted/cancelled
    // while AddKey yielded. It must never overwrite that newer receipt.
    if (queuedKeyReceipt === null || key.id >= queuedKeyReceipt.id) queuedKeyReceipt = key;
}

function clearQueuedKeys(state) {
    for (const key of queuedKeys) finishQueuedKey(key, state);
    queuedKeys.length = 0;
}

function fail(error) {
    failure = error instanceof Error ? error.message : String(error);
    combat = null;
    userKeys.clear();
    clearQueuedKeys('fault');
    clearFire();
    finish('fault');
}

function enqueue(key, self) {
    keyValue.writeS32(key);
    exception.writePointer(nil);
    invoke(addKey, self, keyArgs, exception);
    if (!exception.readPointer().isNull()) throw new Error('InputCollector.AddKey raised an exception');
}

hook = Interceptor.attach(entry, {
    onEnter(args) {
        if (disposed || failure !== null || expired()) return;
        try {
            if (!domainOfThread().equals(domain)) return;
            const self = args[0];
            instanceValue.writePointer(nil);
            readStatic(vtable, singleton, instanceValue);
            if (self.isNull() || !self.equals(instanceValue.readPointer()) || !objectClass(self).equals(collector)) return;
            if (instance.isNull()) {
                instance = self;
                frameThread = this.threadId;
            } else if (!instance.equals(self) || frameThread !== this.threadId) {
                throw new Error('InputCollector instance or thread changed');
            }
            frames += 1;
            this.collector = self;
            updateBackpack();
            const firing = combatEnabled && combat !== null && Date.now() < combat.end && combat.fire && failure === null;
            if (attackOffset !== null && (firing || attackWrote)) {
                self.add(attackOffset).writeU8(firing ? 1 : 0);
                attackWrote = firing;
                if (firing) self.add(leftOffset).writeU8(1);
            }
            const currentCombat = combat;
            if (currentCombat !== null && Date.now() < currentCombat.end && currentCombat.skill &&
                    !currentCombat.skillApplied && Date.now() < currentCombat.skillEnd) {
                enqueue(101, self);
                if (combat === currentCombat) currentCombat.skillApplied = true;
            }
            for (const [name, key] of userKeys) {
                if (Date.now() >= key.end) { userKeys.delete(name); continue; }
                if (!key.applied || !['E', 'P', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'V', 'C'].includes(name)) enqueue(keys[name], self);
                key.applied = true;
            }
            while (queuedKeys.length && Date.now() >= queuedKeys[0].end) {
                finishQueuedKey(queuedKeys.shift(), 'expired');
            }
            if (queuedKeys.length && queuedKeyInFlight === null) {
                const key = queuedKeys.shift();
                queuedKeyInFlight = key;
                key.state = 'in-flight';
                try {
                    // AddKey can yield to release/cancel/new-request RPCs.
                    // Only this captured object may be completed afterwards.
                    enqueue(keys[key.name], self);
                    finishQueuedKey(key, 'applied');
                } catch (error) {
                    finishQueuedKey(key, 'fault');
                    throw error;
                } finally {
                    if (queuedKeyInFlight === key) queuedKeyInFlight = null;
                }
            }
            const step = pending;
            if (step === null) return;
            if (step.singleFrame && step.leaseFrames > 0) return;
            if (step.leaseFrames >= maxRouteFrames) {
                finish('frame-limit');
                return;
            }
            if (waitingTurn(step, Date.now())) {
                this.turn = step;
                this.self = self;
            }
            if (step.keyCodes.length !== 0) {
                const keyCodes = step.keyCodes;
                for (let i = 0; i < keyCodes.length; i += 1) {
                    if (pending !== step || expired() || step.keyCodes !== keyCodes) return;
                    if (i === 0) {
                        // Managed AddKey can yield to the release RPC before returning.
                        step.frames += 1;
                        step.leaseFrames += 1;
                    }
                    enqueue(keyCodes[i], self);
                }
                if (step.singleFrame && pending === step) finish('frame-pulse');
            }
        } catch (error) {
            fail(error);
        }
    },
    onLeave() {
        if (combatEnabled && this.collector) {
            this.collector.add(leftOffset).writeU8(combat !== null && Date.now() < combat.end && combat.fire && failure === null ? 1 : 0);
        }
        const step = this.turn;
        const now = Date.now();
        if (!step || pending !== step || step.turnApplied || expired(now) || !waitingTurn(step, now)) return;
        try {
            const x = this.self.add(xOffset), y = this.self.add(yOffset);
            const actualX = x.readFloat(), actualY = y.readFloat();
            if (![actualX, actualY].every(value => Number.isFinite(value) && Math.abs(value) <= 1024)) {
                throw new Error('Input axis is out of expected range');
            }
            if (step.dx) x.writeFloat(actualX + step.dx);
            if (step.dy) y.writeFloat(actualY + step.dy);
            lastTurn = step.id;
            step.turnApplied = true;
            if (step.keyCodes.length === 0) step.frames += 1;
        } catch (error) {
            fail(error);
        }
    }
});

function arm(step, leaseMs) {
    expired();
    if (disposed || failure !== null || frames === 0 || pending !== null) throw new Error('InputCollector is not ready to arm');
    const start = Date.now();
    const end = start + leaseMs;
    pending = { ...step, id: ++sequence, frames: 0, start, end, turnEnd: end };
    return pending.id;
}

function releaseRouteKeys() {
    const now = Date.now();
    expired(now);
    const step = pending;
    if (step !== null) {
        step.keyCodes = [];
        step.end = Math.min(step.end, now);
        if (!waitingTurn(step, now)) finish('released');
    }
    return { released: true, id: step?.id ?? null, last };
}

function revokeRoute() {
    expired();
    const id = pending?.id ?? null;
    if (id !== null) finish('disarmed');
    return { disarmed: true, id, last };
}

rpc.exports = {
    queueBackpack(slot) {
        if (!combatEnabled || disposed || failure !== null || !Number.isInteger(slot) || slot < 1 || slot > 5) {
            throw new Error('Invalid backpack request');
        }
        if (backpackBindings === null) bindBackpack();
        if (backpack === null || backpack.slot !== slot) backpack = { slot, state: 'waiting-for-player', current: 0, error: null };
        backpack.end = Date.now() + 150;
        return { accepted: true };
    },
    backpackStatus() {
        return backpack === null ? { state: 'idle' } : { state: backpack.state, current: backpack.current, error: backpack.error };
    },
    cancelBackpack() { backpack = null; return { cancelled: true }; },
    setUserKey(name, down) {
        if (!combatEnabled || disposed || failure !== null || !Object.prototype.hasOwnProperty.call(keys, name) || typeof down !== 'boolean') throw new Error('Invalid process key');
        if (down) userKeys.set(name, { end: Date.now() + 150, applied: userKeys.get(name)?.applied ?? false });
        else userKeys.delete(name);
        return { accepted: true };
    },
    queueUserKey(name, request) {
        if (!combatEnabled || disposed || failure !== null || !Object.prototype.hasOwnProperty.call(keys, name) ||
                !Number.isSafeInteger(request) || request <= 0) throw new Error('Invalid queued process key');
        const previous = (lastQueuedRequest?.request === request ? lastQueuedRequest : null) ??
            (queuedKeyInFlight?.request === request ? queuedKeyInFlight : null) ??
            queuedKeys.find(key => key.request === request) ??
            (queuedKeyReceipt?.request === request ? queuedKeyReceipt : null);
        if (previous !== null) {
            if (previous.name !== name) throw new Error('Queued key request changed');
            return { accepted: true, id: previous.id };
        }
        if (lastQueuedRequest !== null && request <= lastQueuedRequest.request) throw new Error('Stale queued key request');
        const id = ++queuedKeySequence;
        const key = {id, request, name, end: Date.now() + 150, state: 'queued'};
        queuedKeys.push(key);
        lastQueuedRequest = key;
        return { accepted: true, id };
    },
    queuedKeyStatus() {
        const key = lastQueuedRequest ?? queuedKeyInFlight ?? queuedKeyReceipt;
        if (failure !== null) return { ...key, state: 'fault', failure };
        return key === null ? null : { ...key };
    },
    cancelQueuedKey(id) {
        if (queuedKeyInFlight?.id === id) return { cancelled: false, state: 'in-flight' };
        const index = queuedKeys.findIndex(key => key.id === id);
        let key;
        if (index >= 0) {
            key = queuedKeys.splice(index, 1)[0];
            finishQueuedKey(key, 'cancelled');
        } else {
            key = lastQueuedRequest?.id === id ? lastQueuedRequest : queuedKeyReceipt?.id === id ? queuedKeyReceipt : null;
        }
        return { cancelled: key?.state === 'cancelled' || key?.state === 'expired', state: key?.state ?? 'unknown' };
    },
    enableCombat() { combatEnabled = true; return { enabled: true }; },
    setCombatInput(fire, skill, leaseMs) {
        if (!combatEnabled || disposed || failure !== null || frames === 0 || typeof fire !== 'boolean' || typeof skill !== 'boolean' ||
                !Number.isInteger(leaseMs) || leaseMs < 1 || leaseMs > 180) throw new Error('Invalid combat lease');
        const now = Date.now();
        const skillEnd = skill ? (combat?.skill ? combat.skillEnd : now + 50) : now;
        combat = { fire, skill, skillEnd, skillApplied: Boolean(skill && combat?.skill && combat.skillApplied), end: now + leaseMs };
        return { armed: true, frames };
    },
    releaseCombatInput() {
        combat = null;
        clearFire();
        return { released: true };
    },
    releaseUserKeys() { userKeys.clear(); clearQueuedKeys('cancelled'); return { released: true }; },
    status() {
        expired();
        const route = pending !== null ? {
            id: pending.id, frames: pending.frames, turnRequested: pending.turnRequested, turnApplied: pending.turnApplied
        } : null;
        return { frames, pending: pending?.id ?? null, last, failure, route, lastTurn,
            attack: attackOffset, left: leftOffset };
    },
    setRouteInput(names, dx, dy, leaseMs) {
        if (!Array.isArray(names) || names.length > 5 || new Set(names).size !== names.length ||
                names.some(name => typeof name !== 'string' || !Object.prototype.hasOwnProperty.call(keys, name))) {
            throw new Error('Route keys must be unique W, S, Shift or Space');
        }
        if (![dx, dy].every(value => Number.isInteger(value) && Math.abs(value) <= (combatEnabled ? 32767 : 4096))) {
            throw new Error('Route turn must use integer input units within 4096');
        }
        if (!Number.isInteger(leaseMs) || leaseMs < 1 || leaseMs > (combatEnabled ? 240 : 150)) throw new Error('Expected a 1–150 ms lease');
        expired();
        if (disposed || failure !== null || frames === 0) {
            throw new Error('InputCollector is not ready to arm');
        }
        const keyCodes = names.map(name => keys[name]).sort((left, right) => left - right);
        const turnRequested = dx !== 0 || dy !== 0;
        if (!turnRequested && keyCodes.length === 0) {
            releaseRouteKeys();
            return null;
        }
        if (!turnRequested && pending !== null && !pending.singleFrame) {
            const start = Date.now();
            const sameKeys = keyCodes.length === pending.keyCodes.length &&
                keyCodes.every((key, index) => key === pending.keyCodes[index]);
            // Keep an unconsumed turn armed. Once applied, record a separate
            // walk command so its forward frames can prove a blocked leg.
            if ((!pending.turnRequested && sameKeys) || waitingTurn(pending, start)) {
                if (!sameKeys) pending.keyCodes = keyCodes;
                pending.start = start;
                pending.end = start + leaseMs;
                pending.leaseFrames = 0;
                return pending.id;
            }
        }
        finish('replaced');
        return arm({ keyCodes, dx, dy, turnRequested, turnApplied: false, leaseFrames: 0 }, leaseMs);
    },
    setRoutePulse(name) {
        if (name !== 'W' && name !== 'S') throw new Error('Expected W or S for a one-frame pulse');
        return arm({ keyCodes: [keys[name]], turnRequested: false, turnApplied: false,
            leaseFrames: 0, singleFrame: true }, 60);
    },
    releaseRouteKeys,
    revokeRouteInput: revokeRoute,
    dispose() {
        finish('disarmed');
        combat = null;
        userKeys.clear();
        clearQueuedKeys('cancelled');
        backpack = null;
        clearFire();
        if (!disposed) hook.detach();
        disposed = true;
        return { disarmed: true, disposed: true };
    }
};
