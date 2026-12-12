'use strict';

const hooks = [];
const zero = ptr(0);
let state = 'idle';
let blocked = 0;
let covered = 0;

function pathIdentity(path) {
    return typeof path === 'string' ? path.replace(/\//g, '\\').toLowerCase() : '';
}

function processImagePath() {
    const kernel = Process.getModuleByName('kernel32.dll');
    const getPath = new NativeFunction(kernel.getExportByName('GetModuleFileNameW'), 'uint',
        ['pointer', 'pointer', 'uint']);
    const capacity = 32768;
    const buffer = Memory.alloc(capacity * 2);
    const length = getPath(zero, buffer, capacity);
    return length && length < capacity ? buffer.readUtf16String(length) : '';
}

function remove() {
    while (hooks.length) {
        Interceptor.revert(hooks[hooks.length - 1].address);
        hooks.pop();
    }
    covered = 0;
    Interceptor.flush();
}

function status() {
    return { state, hooks: covered, native_hooks: hooks.length, blocked };
}

function install(expectedPid, expectedPath) {
    const expected = pathIdentity(expectedPath);
    if (state !== 'idle' || Process.arch !== 'x64' || !Number.isSafeInteger(expectedPid) ||
            expectedPid !== Process.id || !/^[a-z]:\\.*\\ssjj_battleclient_unity\.exe$/.test(expected) ||
            pathIdentity(processImagePath()) !== expected) {
        throw new Error('Unexpected private cursor guard target');
    }

    try {
        const user = Process.findModuleByName('user32.dll') || Module.load('user32.dll');
        const definitions = [
            ['SetCursorPos', 'int', ['int', 'int'], 1],
            ['SetPhysicalCursorPos', 'int', ['int', 'int'], 1],
            ['ClipCursor', 'int', ['pointer'], 1],
            ['SetCapture', 'pointer', ['pointer'], zero],
        ];
        for (const [name, type, args, result] of definitions) {
            const address = user.getExportByName(name);
            const signature = [type, ...args].join(',');
            const existing = hooks.find(hook => hook.address.toString() === address.toString());
            if (existing && existing.signature !== signature) throw new Error('Unexpected cursor export alias');
            if (!existing) {
                const callback = new NativeCallback(() => { blocked += 1; return result; }, type, args);
                Interceptor.replace(address, callback);
                hooks.push({ address, signature, callback });
            }
            covered += 1;
        }
        Interceptor.flush();
        state = 'ready';
        return status();
    } catch (error) {
        state = 'failed';
        remove();
        throw error;
    }
}

rpc.exports = { install, status };
