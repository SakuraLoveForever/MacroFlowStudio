'use strict';

// ZeusTool-style background input for one verified battle process.
//
// The exposed hooks are the input/focus queries confirmed in the project's
// reverse analysis. Real keys and the real foreground window keep working:
// only keys armed over RPC and the armed target window are virtualized.
// Hooked raw-input/SendInput entries stay on their original path because the
// analysis did not recover their packet semantics.

const VK = Object.freeze({
    W: 0x57, A: 0x41, S: 0x53, D: 0x44, Space: 0x20, Shift: 0x10, CapsLock: 0x14,
    E: 0x45, P: 0x50, F: 0x46, R: 0x52, Y: 0x59, One: 0x31, Two: 0x32,
    LButton: 0x01, RButton: 0x02,
});
const MAX_KEYS = 8;
const MAX_LEASE_MS = 5000;
const MAX_CALLS = 0x7fffffff;

const user32 = Process.findModuleByName('user32.dll');
if (user32 === null) throw new Error('Expected user32.dll in the battle process');

let armed = false, target = null, disposed = false, failure = null, calls = 0;
const held = new Map();
const hooks = [];

function stamp() {
    return Date.now();
}

function prune() {
    const now = stamp();
    for (const [vk, end] of held) {
        if (now >= end) held.delete(vk);
    }
}

function active(vk) {
    prune();
    return held.has(vk);
}

function fail(error) {
    failure = error instanceof Error ? error.message : String(error);
    held.clear();
    armed = false;
}

function attach(name, handlers) {
    const address = user32.getExportByName(name);
    if (address === null) throw new Error('Missing user32 export ' + name);
    hooks.push(Interceptor.attach(address, handlers));
}

// ZeusTool 0x18001fcc0: scripted keys win, otherwise the original result stays.
attach('GetAsyncKeyState', {
    onEnter(args) {
        if (disposed || failure !== null) return;
        try {
            if (calls < MAX_CALLS) calls += 1;
            const vk = args[0].toInt32();
            if (vk === 0 || vk > 255) return;
            this.scripted = active(vk);
        } catch (error) {
            fail(error);
        }
    },
    onLeave(retval) {
        if (!this.scripted || failure !== null) return;
        retval.replace(0x8000);
    }
});

// ZeusTool 0x18001fda0: scripted keys win, otherwise the original result stays.
attach('GetKeyState', {
    onEnter(args) {
        if (disposed || failure !== null) return;
        try {
            if (calls < MAX_CALLS) calls += 1;
            const vk = args[0].toInt32();
            if (vk === 0 || vk > 255) return;
            this.scripted = active(vk);
        } catch (error) {
            fail(error);
        }
    },
    onLeave(retval) {
        if (!this.scripted || failure !== null) return;
        retval.replace(0x8000);
    }
});

// ZeusTool 0x18001fe00: read the real state first, then overlay scripted 0x80.
attach('GetKeyboardState', {
    onEnter(args) {
        if (disposed || failure !== null) return;
        try {
            if (calls < MAX_CALLS) calls += 1;
            this.buffer = args[0];
        } catch (error) {
            fail(error);
        }
    },
    onLeave() {
        const buffer = this.buffer;
        if (failure !== null || buffer === undefined || buffer.isNull()) return;
        try {
            prune();
            for (const vk of held.keys()) {
                const cell = buffer.add(vk);
                cell.writeU8(cell.readU8() | 0x80);
            }
        } catch (error) {
            fail(error);
        }
    }
});

function virtualWindow(name) {
    attach(name, {
        onLeave(retval) {
            if (disposed || failure !== null || !armed || target === null) return;
            retval.replace(ptr(target));
        }
    });
}

// ZeusTool 0x18001fd60: report the bound window while armed.
virtualWindow('GetForegroundWindow');
// Unity and the game shell also ask for the active window and keyboard focus.
virtualWindow('GetActiveWindow');
virtualWindow('GetFocus');

rpc.exports = {
    arm(hwnd) {
        if (disposed || failure !== null) throw new Error('Input hooks are not available');
        if (!Number.isInteger(hwnd) || hwnd <= 0 || hwnd > 0x7fffffff) throw new Error('Expected a window handle');
        armed = true;
        target = hwnd;
        return { armed: true, target };
    },
    disarm() {
        armed = false;
        target = null;
        return { armed: false };
    },
    setKeys(names, leaseMs) {
        if (disposed || failure !== null) throw new Error('Input hooks are not available');
        if (!Array.isArray(names) || names.length > MAX_KEYS || new Set(names).size !== names.length ||
                names.some(name => typeof name !== 'string' || !Object.prototype.hasOwnProperty.call(VK, name))) {
            throw new Error('Unsupported background key');
        }
        if (!Number.isInteger(leaseMs) || leaseMs < 20 || leaseMs > MAX_LEASE_MS) {
            throw new Error('Expected a 20-' + MAX_LEASE_MS + ' ms key lease');
        }
        const end = stamp() + leaseMs;
        held.clear();
        for (const name of names) held.set(VK[name], end);
        return { keys: names.slice() };
    },
    releaseAll() {
        held.clear();
        return { released: true };
    },
    status() {
        prune();
        return { armed, target, hooks: hooks.length, calls, failure, disposed, keys: Array.from(held.keys()) };
    },
    dispose() {
        if (!disposed) {
            disposed = true;
            armed = false;
            target = null;
            held.clear();
            for (const hook of hooks) hook.detach();
        }
        return { disposed: true, hooks: hooks.length, failure };
    }
};
