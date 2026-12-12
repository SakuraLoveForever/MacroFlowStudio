// Reuse the pure Mono collector fixture; every native object is an in-memory stub.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const fixture = path.join(__dirname, 'ssjj_workspace_input.cjs');
const probe = `
const beforeAck = enqueued.length;
const firstRequest = agent.queueUserKey('Three', 1).id;
assert.equal(agent.queueUserKey('Three', 1).id, firstRequest);
frame();
assert.equal(enqueued.length, beforeAck + 1);
assert.equal(agent.queuedKeyStatus().state, 'applied');
assert.equal(agent.queueUserKey('Three', 1).id, firstRequest);
frame();
assert.equal(enqueued.length, beforeAck + 1, 'lost acceptance must not duplicate an applied key');
const cancelledRequest = agent.queueUserKey('E', 2).id;
agent.cancelQueuedKey(cancelledRequest);
assert.equal(agent.queueUserKey('E', 2).id, cancelledRequest);
assert.equal(agent.queuedKeyStatus().state, 'cancelled');
frame();
assert.equal(enqueued.length, beforeAck + 1);
agent.queueUserKey('E', 3); frame();
const finalWeapon = agent.queueUserKey('One', 4).id;
assert.equal(agent.queueUserKey('One', 4).id, finalWeapon);
frame();
assert.equal(agent.queuedKeyStatus().state, 'applied');
assert.deepEqual(enqueued.slice(beforeAck), [51, 101, 49]);
const expiring = agent.queueUserKey('V', 5).id;
time += 151; frame();
assert.equal(agent.queuedKeyStatus().state, 'expired');
assert.equal(agent.queueUserKey('V', 5).id, expiring);
frame();
assert.equal(enqueued.length, beforeAck + 3);
agent.queueUserKey('V', 6); frame();
assert.equal(enqueued.at(-1), 118);
agent.setCombatInput(true, false, 150);
agent.setRouteInput([], 100, 0, 150);
agent.revokeRouteInput();
frame();
assert.equal(values.get(924), 1, 'turn revocation must preserve primary fire');
agent.releaseCombatInput();
console.log('queued request deduplication, cancelled/expired retry, final One ack and independent fire passed');
`;
const source = fs.readFileSync(fixture, 'utf8').replace("agent.setUserKey('P', true);", probe + "agent.setUserKey('P', true);");
vm.runInNewContext(source, {require, process: {argv: process.argv}, console}, {filename: fixture});

// A managed AddKey failure has uncertain side effects. Preserve its terminal
// receipt whether the stub fails before or after consuming the key.
for (const consumed of [false, true]) {
    let faultSource = fs.readFileSync(fixture, 'utf8').replace(
        'runtime_invoke: (_, __, args) => enqueued.push(values.get(args.readPointer().address))',
        `runtime_invoke: (_, __, args) => {
            const code = values.get(args.readPointer().address);
            if (code === 51) {
                if (${consumed}) enqueued.push(code);
                throw new Error('collector AddKey fault');
            }
            enqueued.push(code);
        }`);
    faultSource = faultSource.slice(0, faultSource.indexOf("agent.setUserKey('P', true);")) + `
        const accepted = agent.queueUserKey('Three', 1);
        frame();
        const terminal = agent.queuedKeyStatus();
        assert.equal(terminal.id, accepted.id);
        assert.equal(terminal.state, 'fault');
        assert.match(terminal.failure, /collector AddKey fault/);
        const faultKeyCount = enqueued.filter(code => code === 51).length;
        for (let tick = 0; tick < 1000; tick++) frame();
        assert.equal(enqueued.filter(code => code === 51).length, faultKeyCount);
        assert.throws(() => agent.queueUserKey('Three', 1));
        assert.equal(agent.queuedKeyStatus().id, accepted.id);
    `;
    vm.runInNewContext(faultSource, {require, process: {argv: process.argv}, console}, {filename: fixture});
}
console.log('AddKey faults before/after consumption retain terminal receipt without duplicate keys');

let reentrantCases = 0;
const cases = [];
// First case reproduces the reviewer's exact dropped replacement key.
for (const action of ['release', 'cancel', 'revoke', 'expire', 'dispose']) {
    for (const replacement of ['E', 'Three', null]) {
        for (const fault of ['none', 'before', 'after']) {
            cases.push({action, replacement, fault, cancelReplacement: false});
        }
    }
}
for (const replacement of ['E', 'Three']) {
    cases.push({action: 'release', replacement, fault: 'none', cancelReplacement: true});
    cases.push({action: 'cancel', replacement, fault: 'after', cancelReplacement: true});
    cases.push({action: 'cancel', replacement, fault: 'none', expireReplacement: true});
    cases.push({action: 'cancel', replacement, fault: 'none', clearReplacement: true});
    cases.push({action: 'cancel', replacement, fault: 'none', disposeReplacement: true});
    cases.push({action: 'cancel', replacement, fault: 'before', disposeReplacement: true});
    cases.push({action: 'release', replacement, fault: 'after', disposeReplacement: true});
}
for (const scenario of cases) {
    let reentrantSource = fs.readFileSync(fixture, 'utf8').replace(
        'runtime_invoke: (_, __, args) => enqueued.push(values.get(args.readPointer().address))',
        `runtime_invoke: (_, __, args) => {
            const code = values.get(args.readPointer().address);
            if (code !== 51 || rpc.didReenter) { enqueued.push(code); return; }
            rpc.didReenter = true;
            rpc.during = rpc.exports.queuedKeyStatus();
            rpc.retryDuring = rpc.exports.queueUserKey('Three', 1);
            if (rpc.scenario.fault !== 'before') enqueued.push(code);
            switch (rpc.scenario.action) {
                case 'release': rpc.exports.releaseUserKeys(); break;
                case 'cancel': rpc.cancel = rpc.exports.cancelQueuedKey(rpc.original.id); break;
                case 'revoke': rpc.exports.revokeRouteInput(); break;
                case 'expire': time += 151; rpc.exports.status(); break;
                case 'dispose':
                    rpc.exports.dispose();
                    rpc.fireAtDisposeReturn = values.get(924);
                    break;
            }
            rpc.afterCancel = rpc.exports.queuedKeyStatus();
            if (rpc.scenario.replacement !== null) {
                if (rpc.scenario.action === 'dispose') {
                    assert.throws(() => rpc.exports.queueUserKey(rpc.scenario.replacement, 2));
                } else {
                    rpc.replacement = rpc.exports.queueUserKey(rpc.scenario.replacement, 2);
                    rpc.retryReplacement = rpc.exports.queueUserKey(rpc.scenario.replacement, 2);
                    if (rpc.scenario.cancelReplacement) rpc.exports.cancelQueuedKey(rpc.replacement.id);
                    if (rpc.scenario.clearReplacement) rpc.exports.releaseUserKeys();
                    if (rpc.scenario.expireReplacement) time += 151;
                    if (rpc.scenario.disposeReplacement) {
                        rpc.exports.dispose();
                        rpc.fireAtDisposeReturn = values.get(924);
                    }
                }
            }
            if (rpc.scenario.fault !== 'none') throw new Error('reentrant AddKey fault');
        }`);
    reentrantSource = reentrantSource.slice(0, reentrantSource.indexOf("agent.setUserKey('P', true);")) + `
        rpc.scenario = ${JSON.stringify(scenario)};
        const reentrantBefore = enqueued.length;
        agent.setCombatInput(true, false, 150);
        rpc.original = agent.queueUserKey('Three', 1);
        frame();
        const returnReceipt = agent.queuedKeyStatus();
        const terminal = rpc.scenario.fault !== 'none' || rpc.scenario.action === 'dispose' || rpc.scenario.disposeReplacement;
        const replacementAllowed = rpc.scenario.replacement !== null && rpc.scenario.action !== 'dispose';
        if (!terminal && replacementAllowed) {
            assert.equal(agent.queueUserKey(rpc.scenario.replacement, 2).id, rpc.replacement.id);
        }
        frame();
        if (!terminal && replacementAllowed) {
            assert.equal(agent.queueUserKey(rpc.scenario.replacement, 2).id, rpc.replacement.id,
                         'lost acceptance retry must retain the newest request identity');
        }
        frame();
        const expectedKeys = rpc.scenario.fault === 'before' ? [] : [51];
        if (!terminal && replacementAllowed && !rpc.scenario.cancelReplacement &&
                !rpc.scenario.clearReplacement && !rpc.scenario.expireReplacement) {
            expectedKeys.push(rpc.scenario.replacement === 'E' ? 101 : 51);
        }
        assert.deepEqual(enqueued.slice(reentrantBefore), expectedKeys,
                         'old AddKey completion must not remove a later request or repeat any request');
        assert.equal(rpc.during.state, 'in-flight');
        assert.equal(rpc.afterCancel.state, 'in-flight', 'cancel/clear/expiry cannot certify no consumption');
        assert.equal(rpc.retryDuring.id, rpc.original.id);
        if (rpc.cancel) assert.equal(rpc.cancel.cancelled, false);
        if (replacementAllowed) {
            assert.notEqual(rpc.replacement.id, rpc.original.id, 'new request is a new logical operation');
            assert.equal(rpc.retryReplacement.id, rpc.replacement.id);
            if (!terminal) {
                assert.equal(returnReceipt.id, rpc.replacement.id, 'old completion must not overwrite newest receipt');
                assert.equal(returnReceipt.state,
                             rpc.scenario.cancelReplacement || rpc.scenario.clearReplacement ? 'cancelled' : 'queued');
            }
        } else if (rpc.scenario.fault === 'none') {
            assert.equal(returnReceipt.id, rpc.original.id);
            assert.equal(returnReceipt.state, 'applied');
        }
        if (rpc.scenario.fault !== 'none') {
            assert.equal(returnReceipt.state, 'fault');
            assert.match(returnReceipt.failure, /reentrant AddKey fault/);
        }
        if (rpc.scenario.action === 'dispose' || rpc.scenario.disposeReplacement) {
            assert.equal(rpc.fireAtDisposeReturn, 0, 'stop/dispose releases fire before AddKey returns');
        }
        if (terminal) assert.equal(values.get(924), 0);
        for (let tick = 0; tick < 1000; tick++) frame();
        assert.deepEqual(enqueued.slice(reentrantBefore), expectedKeys);
    `;
    vm.runInNewContext(reentrantSource, {require, process: {argv: process.argv}, console}, {filename: fixture});
    reentrantCases++;
}
let repeatedSource = fs.readFileSync(fixture, 'utf8');
repeatedSource = repeatedSource.slice(0, repeatedSource.indexOf("agent.setUserKey('P', true);")) + `
    const repeatedBefore = enqueued.length;
    const firstE = agent.queueUserKey('E', 1); frame();
    assert.equal(agent.queuedKeyStatus().state, 'applied');
    const secondE = agent.queueUserKey('E', 2); frame();
    assert.equal(agent.queuedKeyStatus().state, 'applied');
    assert.notEqual(secondE.id, firstE.id);
    assert.equal(agent.queueUserKey('E', 2).id, secondE.id); frame();
    assert.deepEqual(enqueued.slice(repeatedBefore), [101, 101]);
    agent.queueUserKey('C', 3);
    assert.throws(() => agent.queueUserKey('E', 1), /Stale queued key request/);
    frame();
    assert.deepEqual(enqueued.slice(repeatedBefore), [101, 101, 99]);
`;
vm.runInNewContext(repeatedSource, {require, process: {argv: process.argv}, console}, {filename: fixture});
console.log('reentrant queued-key lifecycle matrix passed: ' + reentrantCases + ' cases; logical ee consumed twice');
