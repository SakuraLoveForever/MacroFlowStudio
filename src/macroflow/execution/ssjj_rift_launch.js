'use strict';

// AIR sends length-prefixed little-endian commands to its native launcher over loopback.
const expected = __EXACT_AIR_CAPTURE__;
if (Process.arch !== 'ia32' || Process.id !== expected.pid) throw new Error('Unexpected AIR process');
const abi = 'stdcall';
const kernel = Process.getModuleByName('kernel32.dll');
const getModulePath = new NativeFunction(kernel.getExportByName('GetModuleFileNameW'), 'uint',
    ['pointer', 'pointer', 'uint'], abi);
const path = Memory.alloc(32768 * 2);
const pathLength = getModulePath(ptr(0), path, 32768);
if (!pathLength || pathLength >= 32768 || path.readUtf16String(pathLength).toLowerCase() !== expected.path.toLowerCase()) {
    throw new Error('Unexpected AIR path');
}

const ws = Process.getModuleByName('ws2_32.dll');
const endpoint = name => new NativeFunction(ws.getExportByName(name), 'int',
    ['pointer', 'pointer', 'pointer'], { abi, scheduling: 'exclusive' });
const peer = endpoint('getpeername');
const local = endpoint('getsockname');
const invalidSocket = ptr('0xffffffff');
const hooks = [];
const limit = 65650;
const prefix = Array.from('http://wooduan.ssjj?funcname=startLauncher|paras=', c => c.charCodeAt(0));
const counts = { heartbeats: 0, blocked: 0, refused: 0, forwarded: 0, foreign_tuple: 0, invalid_body: 0 };
let socketId = null, inFlight = 0, transportError = false;
let fenced = false, active = false, captured = false, body = null;

function loopbackEndpoint(query, socket) {
    const address = Memory.alloc(16), size = Memory.alloc(4);
    size.writeInt(16);
    if (query(socket, address, size) !== 0 || address.readU16() !== 2 || address.add(4).readU8() !== 127) return null;
    return { address: address.add(4).readU32(), port: address.add(2).readU8() * 256 + address.add(3).readU8() };
}

function readFrames(data, rows) {
    if (!data || data.length < 8 || data.length > limit) return false;
    const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
    let start = 0;
    while (start < data.length) {
        if (data.length - start < 8) return false;
        const length = view.getUint32(start, true), nameLength = view.getUint16(start + 4, true);
        const payload = start + 6 + nameLength, end = start + length + 4;
        if (nameLength < 1 || nameLength >= 96 || length < nameLength + 4 || end > data.length) return false;
        const name = String.fromCharCode(...data.subarray(start + 6, payload));
        if (!/^[A-Za-z_][A-Za-z0-9_.]{0,94}$/.test(name) || view.getUint16(payload, true) !== end - payload - 2) return false;
        const content = data.subarray(payload + 2, end);
        const launch = name === 'startLauncher' || (name === 'window.hiddenLinkURL' &&
            prefix.every((value, index) => content[index] === value));
        rows.push({ name, content, launch });
        start = end;
    }
    return true;
}

function remember(content) {
    if (!active || captured) return;
    try {
        if (!content.length || content.length > 17000 || content.includes(0)) throw new Error();
        const buffer = Memory.alloc(content.length);
        buffer.writeByteArray(content);
        const raw = buffer.readUtf8String(content.length);
        const value = JSON.parse(raw);
        if (!value || Array.isArray(value) || Object.keys(value).length !== 2 ||
                value.app !== 'battle' || typeof value.args !== 'string') throw new Error();
        body = raw;
        captured = true;
    } catch (_) {
        counts.invalid_body += 1;
    }
}

function inspect(socket, read, sync, sent = null) {
    const remote = loopbackEndpoint(peer, socket);
    if (remote === null) return null;
    const sameRemote = remote.address === 0x0100007f && remote.port === expected.remote;
    if (!fenced && !sameRemote) return null;
    const id = socket.toString();
    const source = sameRemote ? loopbackEndpoint(local, socket) : null;
    const exact = source !== null && source.address === 0x0100007f && source.port === expected.local &&
        (socketId === null || socketId === id);
    if (!exact && !fenced) return null;
    const rows = [];
    let data, completeFrames = false;
    try { data = read(); completeFrames = readFrames(data, rows); } catch (_) { /* Refuse on the verified peer. */ }
    if (fenced) {
        const launches = rows.some(row => row.launch);
        if (!sameRemote && !launches) return null;
        if (!exact) counts.foreign_tuple += 1;
        if (!completeFrames || !sync || transportError || (launches && rows.length !== 1)) {
            return { action: 'refuse' };
        }
        if (launches) return { action: 'block', exact, row: rows[0], length: data.length, sent };
    }
    return { id, exact, sync, sent, rows, length: completeFrames ? data.length : null };
}

function observe(name, inspectCall) {
    hooks.push(Interceptor.attach(ws.getExportByName(name), {
        onEnter(args) {
            const flight = inspectCall(args);
            if (flight === null) return;
            this.flight = flight;
            inFlight += 1;
            if (flight.action) {
                // Let Winsock return normally alongside the lobby's passive listeners.
                // INVALID_SOCKET cannot transmit or queue an overlapped send.
                this.previousError = this.lastError;
                args[0] = invalidSocket;
            }
        },
        onLeave(result) {
            const flight = this.flight;
            if (!flight) return;
            try {
                if (flight.action === 'block') {
                    try {
                        if (flight.sent) flight.sent.writeU32(flight.length);
                    } catch (_) {
                        flight.action = 'refuse';
                    }
                }
                if (flight.action === 'block') {
                    result.replace(flight.sent ? 0 : flight.length);
                    this.lastError = this.previousError;
                    counts.blocked += 1;
                    if (flight.exact && !counts.foreign_tuple && flight.row.name === 'startLauncher') {
                        remember(flight.row.content);
                    }
                } else if (flight.action === 'refuse') {
                    result.replace(-1);
                    this.lastError = 10035;
                    counts.refused += 1;
                } else {
                    let sent = result.toInt32();
                    if (flight.sent) sent = sent === 0 && !flight.sent.isNull() ? flight.sent.readU32() : -1;
                    if (flight.sync && flight.length !== null && sent === flight.length) {
                        counts.forwarded += flight.rows.length;
                        const beats = flight.rows.filter(row => row.name === 'airHeartBeat' && row.content.length === 0);
                        if (flight.exact && beats.length) {
                            socketId = flight.id;
                            counts.heartbeats += beats.length;
                        }
                    } else if (flight.exact && (sent > 0 || !flight.sync)) {
                        transportError = true;
                    }
                }
            } finally {
                inFlight -= 1;
            }
        },
    }));
}

function scatter(buffers, count) {
    if (!count || count > 32) return null;
    let length = 0;
    const chunks = [];
    for (let index = 0; index < count; index += 1) {
        const row = buffers.add(index * 8), size = row.readU32();
        length += size;
        if (length > limit) return null;
        if (size) chunks.push(new Uint8Array(row.add(4).readPointer().readByteArray(size)));
    }
    const bytes = new Uint8Array(length);
    let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    return bytes;
}

observe('send', args => {
    const memory = args[1], length = args[2].toInt32();
    return inspect(args[0], () => length > 0 && length <= limit ? new Uint8Array(memory.readByteArray(length)) : null,
        args[3].toInt32() === 0);
});

observe('WSASend', args => {
    const buffers = args[1], count = args[2].toUInt32(), sent = args[3];
    const sync = args[4].toInt32() === 0 && !sent.isNull() && args[5].isNull() && args[6].isNull();
    return inspect(args[0], () => scatter(buffers, count), sync, sent);
});

Interceptor.flush();
rpc.exports = {
    status() { return { ...counts, armed: active, captured, transport_error: transportError }; },
    arm() {
        if (active || inFlight || !counts.heartbeats || counts.foreign_tuple || transportError) return false;
        fenced = active = true;
        return true;
    },
    take() {
        if (!active || counts.foreign_tuple || transportError) return null;
        const result = body;
        body = null;
        return result;
    },
    reset() {
        if (inFlight) return false;
        active = captured = false;
        body = null;
        return true;
    },
    dispose() {
        if (active || inFlight) return false;
        while (hooks.length) hooks.pop().detach();
        Interceptor.flush();
        return true;
    },
};
send({ kind: 'agent_init', state: 'ready' });
