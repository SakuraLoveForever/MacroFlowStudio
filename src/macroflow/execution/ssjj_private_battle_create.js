'use strict';

const expected = __OWNED_CREATE_PROCESS__;
if (Process.arch !== 'ia32' || Process.id !== expected.launcherPid) throw new Error('Unexpected owned launcher architecture or PID');
const abi = 'stdcall', nil = ptr(0), kernel = Process.getModuleByName('kernel32.dll');
const nt = Process.getModuleByName('ntdll.dll'), base = Process.getModuleByName('kernelbase.dll');
const native = (module, name, result, args) => new NativeFunction(module.getExportByName(name), result, args, abi);
const modulePath = native(kernel, 'GetModuleFileNameW', 'uint', ['pointer', 'pointer', 'uint']);
const buffer = Memory.alloc(32768 * 2), length = modulePath(nil, buffer, 32768);
const normalized = value => value.replace(/\//g, '\\').toLowerCase();
if (!length || length >= 32768 || normalized(buffer.readUtf16String(length)) !== normalized(expected.launcherPath)) {
    throw new Error('Unexpected owned launcher image');
}

const shell = Process.findModuleByName('shell32.dll') || Module.load('shell32.dll');
const split = native(shell, 'CommandLineToArgvW', 'pointer', ['pointer', 'pointer']);
const release = native(kernel, 'LocalFree', 'pointer', ['pointer']);
const processId = native(kernel, 'GetProcessId', 'uint', ['pointer']);
const threadId = native(kernel, 'GetThreadId', 'uint', ['pointer']);
const threadProcess = native(kernel, 'GetProcessIdOfThread', 'uint', ['pointer']);
const current = native(kernel, 'GetCurrentProcess', 'pointer', [])();
const open = native(kernel, 'OpenProcess', 'pointer', ['uint', 'int', 'uint']);
const close = native(kernel, 'CloseHandle', 'int', ['pointer']);
const terminate = native(kernel, 'TerminateProcess', 'int', ['pointer', 'uint']);
const duplicate = native(kernel, 'DuplicateHandle', 'int', ['pointer', 'pointer', 'pointer', 'pointer', 'uint', 'int', 'uint']);
const owner = open(0x1040, 0, expected.ownerPid); // PROCESS_DUP_HANDLE | PROCESS_QUERY_LIMITED_INFORMATION
if (owner.isNull() || processId(owner) !== expected.ownerPid) throw new Error('Cannot bind exact host process');
const target = normalized(expected.childPath);
const status = { state: 'ready', denied: 0, accepted: 0, native_create_failed: 0, denied_resume: 0, deferred_resume: 0 };
const installed = [];
let childThread = 0, creating = false, callerSuspended = false;

function authorized(app, command) {
    if (command.isNull() || (!app.isNull() && normalized(app.readUtf16String()) !== target)) return false;
    const argc = Memory.alloc(4), argv = split(command, argc);
    if (argv.isNull()) return false;
    try {
        const count = argc.readS32();
        if (count < 3 || count > 128 || normalized(argv.readPointer().readUtf16String()) !== target) return false;
        let token = null;
        for (let index = 1; index < count; index += 1) {
            if (argv.add(index * 4).readPointer().readUtf16String() !== '--la') continue;
            if (token !== null || index + 1 === count) return false;
            token = argv.add((index + 1) * 4).readPointer().readUtf16String();
        }
        return token === expected.token;
    } finally {
        release(argv);
    }
}

function inheritedDesktop(startup) {
    if (startup.isNull() || startup.readU32() < 68) return false; // x86 STARTUPINFOW
    const desktop = startup.add(8).readPointer();
    return desktop.isNull() || (expected.desktopName !== null &&
        normalized(desktop.readUtf16String()) === normalized(expected.desktopName));
}

function makeDuplicate(value) {
    const slot = Memory.alloc(8);
    if (!duplicate(current, value, owner, slot, 0, 0, 2)) throw new Error('Child handle transfer failed');
    return slot.readPointer();
}

function discardRemote(value) {
    if (value.isNull()) return;
    const slot = Memory.alloc(8);
    if (duplicate(owner, value, current, slot, 0, 0, 3)) close(slot.readPointer());
}

function intercept(address, types, handler) {
    const original = new SystemFunction(address, 'int', types, abi);
    const callback = new NativeCallback(function (...args) {
        return handler.call(this, original, args);
    }, 'int', types, abi);
    Interceptor.replace(address, callback);
    installed.push({ address, callback });
}

try {
    const resume = ['NtResumeThread', 'ZwResumeThread'].map(name => nt.getExportByName(name));
    for (const address of resume.filter((value, index) => !resume.slice(0, index).some(previous => value.equals(previous)))) {
        intercept(address, ['pointer', 'pointer'], function (original, args) {
            if (childThread && threadId(args[0]) === childThread) {
                if (callerSuspended) {
                    // ShellExecute created it suspended and expects its local resume to complete.
                    if (!args[1].isNull()) args[1].writeU32(1);
                    status.deferred_resume += 1;
                    if (status.deferred_resume === 1) send({kind: 'owned_create_resume', outcome: 'deferred'});
                    return 0;
                }
                status.denied_resume += 1;
                if (status.denied_resume === 1) send({kind: 'owned_create_resume', outcome: 'denied'});
                return -1073741790; // STATUS_ACCESS_DENIED
            }
            const result = original(...args);
            this.lastError = result.lastError;
            return result.value;
        });
    }
    intercept(base.getExportByName('CreateProcessInternalW'),
        ['pointer', 'pointer', 'pointer', 'pointer', 'pointer', 'int', 'uint', 'pointer', 'pointer', 'pointer', 'pointer', 'pointer'],
        function (original, args) {
            let permit = false, desktop = false;
            const fail = () => { this.lastError = 5; return 0; };
            try { permit = authorized(args[1], args[2]); desktop = inheritedDesktop(args[9]); }
            catch (_) { /* Exact parse required. */ }
            const problem = !permit ? 'identity' : status.state !== 'ready' || creating ? 'duplicate' :
                !desktop ? 'desktop' : args[10].isNull() ? 'output' : (args[6] & 0x3) ? 'debug_flags' : null;
            if (problem !== null) {
                status.denied += 1;
                if (status.denied <= 8) send({kind: 'owned_create_denied', reason: problem, flags: args[6]});
                return fail();
            }
            creating = true;
            try {
                callerSuspended = (args[6] & 4) !== 0;
                args[6] |= 4; // CREATE_SUSPENDED. Never admit a debug-owned primary thread.
                const result = original(...args);
                if (!result.value) {
                    status.native_create_failed += 1;
                    status.state = 'create_failed';
                    this.lastError = result.lastError;
                    return 0;
                }
                const info = args[10], process = info.readPointer(), thread = info.add(4).readPointer();
                const pid = info.add(8).readU32(), tid = info.add(12).readU32();
                let hostProcess = nil, hostThread = nil;
                try {
                    if (!pid || !tid || processId(process) !== pid || threadId(thread) !== tid || threadProcess(thread) !== pid) {
                        throw new Error('Unexpected child native handles');
                    }
                    childThread = tid;
                    hostProcess = makeDuplicate(process);
                    hostThread = makeDuplicate(thread);
                    status.state = 'held';
                    status.accepted = 1;
                    send({kind: 'owned_suspended_child', pid, tid, process_handle: hostProcess.toString(), thread_handle: hostThread.toString()});
                    this.lastError = result.lastError;
                    return result.value;
                } catch (_) {
                    status.state = terminate(process, 1) ? 'transfer_failed_terminated' : 'transfer_failed_suspended';
                    discardRemote(hostThread);
                    discardRemote(hostProcess);
                    close(thread);
                    close(process);
                    info.writeByteArray(new Uint8Array(16));
                    return fail();
                }
            } finally {
                creating = false;
            }
        });
    Interceptor.flush();
} catch (_) {
    for (const item of installed.reverse()) Interceptor.revert(item.address);
    close(owner);
    throw new Error('Owned launcher create and resume hooks could not be installed');
}

rpc.exports = { status() { return status; } };
send({ kind: 'agent_init', state: 'ready' });
