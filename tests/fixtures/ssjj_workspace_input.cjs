const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const values = new Map();
class Pointer {
    constructor(address) { this.address = address; }
    isNull() { return this.address === 0; }
    equals(other) { return this.address === other.address; }
    add(offset) { return new Pointer(this.address + offset); }
    readUtf8String() { return values.get(this.address); }
    readPointer() { return values.get(this.address) || nil; }
    readFloat() { return values.get(this.address) || 0; }
    writePointer(value) { values.set(this.address, value); }
    writeS32(value) { values.set(this.address, value); }
    writeU8(value) { values.set(this.address, value); }
    writeFloat(value) { values.set(this.address, value); }
}

const ptr = address => new Pointer(address);
const nil = ptr(0), domain = ptr(2), collector = ptr(3), keyClass = ptr(4);
const collect = ptr(5), addKey = ptr(6), single = ptr(12), key = ptr(17), self = ptr(900);
const fields = { Instance: ptr(50), _axisX: ptr(51), _axisY: ptr(52), _leftMouse: ptr(53) };
let time = 1000, next = 2000, hook, detached = false;
const enqueued = [];
function str(value) {
    const address = next++;
    values.set(address, value);
    return ptr(address);
}

const native = {
    get_root_domain: () => domain, domain_get: () => domain,
    thread_attach: () => ptr(7), thread_detach() {}, assembly_foreach: callback => callback(ptr(10)),
    assembly_get_image: assembly => assembly, image_get_name: () => str('Assembly-CSharp'),
    class_from_name: () => collector, object_get_class: object => object.equals(self) ? collector : nil,
    class_get_name: () => str('KeyCode'), class_get_namespace: () => str('UnityEngine'),
    class_instance_size: () => 48, class_is_enum: () => 1, class_enum_basetype: () => ptr(8),
    class_vtable: () => ptr(9), class_from_mono_type: type => type.equals(key) ? keyClass : collector,
    type_get_type: type => type.address,
    class_get_method_from_name: (_, name) => name.readUtf8String() === 'Collect' ? collect : addKey,
    method_get_class: () => collector, method_get_flags: () => 0, method_signature: method => method,
    signature_get_param_count: () => 1, signature_get_params: signature => signature.equals(collect) ? single : key,
    signature_get_return_type: () => ptr(1), class_get_field_from_name: (_, name) => fields[name.readUtf8String()] || nil,
    field_get_parent: () => collector, field_get_flags: field => field.equals(fields.Instance) ? 16 : 0,
    field_get_type: field => field.equals(fields.Instance) ? collector : field.equals(fields._leftMouse) ? ptr(2) : single,
    field_get_offset: field => field.equals(fields._axisX) ? 16 : field.equals(fields._axisY) ? 20 : 24,
    field_static_get_value: (_, __, output) => output.writePointer(self), compile_method: method => method,
    object_unbox: object => object,
    runtime_invoke: (_, __, args) => enqueued.push(values.get(args.readPointer().address))
};

const rpc = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {
    ptr, Process: { arch: 'x64', pointerSize: 8, findModuleByName: () => ({ getExportByName: name => native[name.slice(5)] }) },
    NativeFunction: function (func) { assert.equal(typeof func, 'function'); return func; },
    NativeCallback: function (func) { return func; },
    Memory: { alloc: () => ptr(next++), allocUtf8String: str }, Date: { now: () => time }, rpc,
    Interceptor: { attach(_, callbacks) { hook = callbacks; return { detach() { detached = true; } }; } }
});

function frame(between = () => {}, object = self) {
    const context = { threadId: 3 };
    hook.onEnter.call(context, [object]);
    between();
    hook.onLeave.call(context);
}


const agent = rpc.exports;
assert.throws(() => agent.setCombatInput(true, false, 150));
frame();
agent.enableCombat();
agent.setCombatInput(true, true, 150);
frame();
assert.equal(values.get(924), 1);
assert.equal(enqueued.at(-1), 101);
const count = enqueued.length;
frame();
assert.equal(enqueued.length, count);
agent.setCombatInput(true, true, 150);
frame();
assert.equal(enqueued.length, count);
time += 181;
frame();
assert.equal(values.get(924), 0);
agent.setRouteInput(['W','CapsLock'], 4, -5, 240);
frame();
assert.equal(values.get(916), 4);
assert.equal(values.get(920), -5);
assert.deepEqual(enqueued.slice(-2), [119,301]);
const appliedTurn = agent.revokeRouteInput();
assert.equal(appliedTurn.last.turnApplied, true, 'revoking does not retract collector axes already written');
const unconsumed = agent.setRouteInput([], 7, 8, 150);
const cancelledTurn = agent.revokeRouteInput();
assert.equal(cancelledTurn.last.id, unconsumed);
assert.equal(cancelledTurn.last.turnApplied, false);
assert.equal(cancelledTurn.last.frames, 0);
frame();
assert.notEqual(values.get(916), 7, 'a cancelled unconsumed turn never reaches the collector');
agent.setUserKey('P', true);
frame();
const once = enqueued.length;
frame();
assert.equal(enqueued.length, once);
agent.setUserKey('W',true);
frame();
assert.equal(enqueued.at(-1),119);
time += 151;
const expired = enqueued.length;
frame();
assert.equal(enqueued.length,expired);
agent.setCombatInput(true,false,150);
frame();
assert.equal(values.get(924),1);
agent.releaseCombatInput();
assert.equal(values.get(924),0);
agent.setCombatInput(true,false,150);
frame();
agent.dispose();
assert.equal(values.get(924),0);
assert.equal(detached,true);
assert.throws(()=>agent.setCombatInput(true,false,150));
console.log('process input lease, single skill, fire, slow walk and cleanup passed');
