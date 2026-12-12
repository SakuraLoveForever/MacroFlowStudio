"""Optional Frida bridge to the selected AIR lobby's existing Winsock session."""
from __future__ import annotations

import threading
import time

from .adventure_background_guard import frida_native_deadline
from .warehouse_protocol import FrameStream, arguments, encode_outfit, encode_rpc, instance_id, login_stamp


LOGIN_CALLBACKS = {'callBackGetUserDataByLogin', 'callBackLoginSuccess'}


def _valid_full_login(message):
    try:
        values = arguments(message)
    except ValueError:
        return False
    if not values or login_stamp(values[0]) is None:
        return False
    rows = values[0]['storageMap'].values()
    return len({instance_id(row['id']) for row in rows}) == len(rows)


AGENT = r'''
'use strict';
const ws = Process.getModuleByName('ws2_32.dll');
const abi = Process.arch === 'ia32' ? 'stdcall' : 'default';
const peer = new NativeFunction(ws.getExportByName('getpeername'), 'int',
    ['pointer', 'pointer', 'pointer'], abi);
const closeSocket = new NativeFunction(ws.getExportByName('closesocket'), 'int', ['pointer'], abi);
const known = new Map();
let socketToken = 0;
let active = false;
function eligible(socket) {
    const key = socket.toString();
    if (known.has(key)) return known.get(key);
    const address = Memory.alloc(32), length = Memory.alloc(4);
    length.writeInt(32);
    const ok = peer(socket, address, length) === 0 && address.readU16() === 2;
    const port = ok ? (address.add(2).readU8() * 256 + address.add(3).readU8()) : 0;
    const accepted = port >= 2000 && port <= 2098;
    const token = accepted ? ++socketToken : 0;
    known.set(key, token);
    return token;
}
function emit(socket, buffer, size, direction) {
    if (active && size > 0 && size <= 16777216) {
        const token = eligible(socket);
        if (token) send({kind: 'bytes', socket: socket.toString(), direction: direction, token},
            buffer.readByteArray(size));
    }
}
const originalSend = new NativeFunction(ws.getExportByName('send'), 'int',
    ['pointer', 'pointer', 'int', 'int'], {abi: abi, scheduling: 'exclusive'});
// Passive observers can coexist with the adventure/background-query bridge.
const sending = Interceptor.attach(ws.getExportByName('send'), {
    onEnter(args) { this.socket = args[0]; this.buffer = args[1]; },
    onLeave(result) { emit(this.socket, this.buffer, result.toInt32(), 'out'); }
});
const receiving = Interceptor.attach(ws.getExportByName('recv'), {
    onEnter(args) { this.socket = args[0]; this.buffer = args[1]; this.flags = args[3].toInt32(); },
    onLeave(result) {
        // MSG_PEEK is not consumed and must not be appended to the receive stream.
        if (!(this.flags & 2)) emit(this.socket, this.buffer, result.toInt32(), 'in');
    }
});
const closing = Interceptor.attach(ws.getExportByName('closesocket'), {
    onEnter(args) {
        const key = args[0].toString();
        if (known.get(key)) send({kind: 'closed', socket: key});
        known.delete(key);
    }
});
rpc.exports = {
    start() { active = true; },
    sendPacket(socketText, bytes, expectedToken = 0, expiresAt = 0) {
        const socket = ptr(socketText);
        if (expectedToken && (!active || known.get(socketText) !== expectedToken || Date.now() > expiresAt))
            return 0;
        if (!active || !eligible(socket) || bytes.length < 6 || bytes.length > 4096)
            throw new Error('Lobby socket is unavailable');
        const buffer = Memory.alloc(bytes.length);
        buffer.writeByteArray(bytes);
        const result = originalSend(socket, buffer, bytes.length, 0);
        if (result !== bytes.length) {
            // A partial frame must not be followed by unrelated game traffic.
            if (result > 0) closeSocket(socket);
            throw new Error('Incomplete send; do not retry this request');
        }
        return result;
    },
    dispose() {
        active = false;
        sending.detach(); receiving.detach(); closing.detach();
        Interceptor.flush();
    }
};
'''


class WarehouseBridge:
    def __init__(self, inventory):
        self.inventory = inventory
        self.session = self.script = self.socket = None
        self._socket_verified = False
        self._outfit_socket_token = None
        self.outfit_observer = None
        self.pid = None
        self.streams = {}
        self.lock = threading.RLock()
        self.closed = False
        self.error = ''

    def connect(self, pid):
        try:
            import frida
        except ImportError:
            raise RuntimeError('请先安装 requirements-warehouse.txt 中的可选仓库插件依赖') from None
        import psutil
        if psutil.Process(int(pid)).name().lower() != 'airlobbypreloader.exe':
            raise ValueError('请选择游戏大厅 AirLobbyPreloader 进程')
        with self.lock:
            if self.session is not None or self.closed:
                raise RuntimeError('连接状态已变化，请重新打开插件')
        session = frida.attach(int(pid))
        try:
            with self.lock:
                if self.closed or self.session is not None:
                    raise RuntimeError('连接状态已变化，请重新打开插件')
                self.session, self.pid = session, int(pid)
                self.error = ''
            session.on('detached', lambda *args: self._detached(*args, session=session))
            script = session.create_script(AGENT)
            script.on('message', lambda message, data: self._message(message, data, session=session))
            with self.lock:
                if self.closed or self.session is not session:
                    raise RuntimeError('连接状态已变化，请重新连接大厅')
                self.script = script
            script.load()
            with self.lock:
                if self.closed or self.session is not session:
                    raise RuntimeError('连接状态已变化，请重新连接大厅')
            script.exports_sync.start()
        except Exception:
            try:
                session.detach()
            finally:
                self._detached(session=session)
            raise

    def _detached(self, *args, session=None):
        with self.lock:
            if session is not None and session is not self.session:
                return
            self.session = self.script = self.socket = self.pid = None
            self._outfit_socket_token = None
            self.streams.clear()
            self.error = '大厅已退出，重新登录后会自动同步仓库'
            self.inventory.invalidate(self.error)

    def _message(self, message, data, *, session=None):
        with self.lock:
            if self.closed or (session is not None and session is not self.session):
                return
            if message.get('type') == 'error':
                self.error = '大厅通信桥接出错，请重新连接'
                self.socket = None
                self._outfit_socket_token = None
                self.inventory.invalidate(self.error)
                return
            payload = message.get('payload') or {}
            socket = payload.get('socket')
            if payload.get('kind') == 'closed':
                for direction in ('in', 'out'):
                    self.streams.pop((socket, direction), None)
                if socket == self.socket:
                    self.socket = None
                    self._outfit_socket_token = None
                    self.inventory.invalidate('游戏连接已断开，请重新连接大厅')
                return
            if payload.get('kind') != 'bytes' or not data:
                return
            direction = payload.get('direction')
            if direction not in ('in', 'out'):
                return
            token = payload.get('token')
            if socket == self.socket and self._outfit_socket_token is not None and token != self._outfit_socket_token:
                self.socket = None
                self._socket_verified = False
                self._outfit_socket_token = None
                self.streams.pop((socket, 'in'), None)
                self.streams.pop((socket, 'out'), None)
                self.inventory.invalidate('大厅连接已更换，等待新的登录快照')
            try:
                stream = self.streams.setdefault((socket, direction), FrameStream())
                for obj in stream.feed(data):
                    name = obj.get('functionName')
                    if name in LOGIN_CALLBACKS:
                        if direction != 'in':
                            continue
                        if socket != self.socket:
                            if self.socket is not None and self._socket_verified:
                                continue
                            if not _valid_full_login(obj):
                                continue
                            self.socket, self._socket_verified = socket, False
                        with self.inventory.condition:
                            previous_login = self.inventory.full_login_serial
                            self.inventory.receive(obj)
                            if (self.inventory.full_login_serial > previous_login
                                    and self.inventory.login_stamp is not None):
                                self._socket_verified = True
                                self._outfit_socket_token = token
                                self._notify_outfit(obj)
                        continue
                    # Known master-connection messages, observed in this client.
                    if self.socket is None and name in ('getOnlineFriend', 'getOnlineTeamMember',
                            'getRpgTeamInfo', 'getTriggerActivityList', 'useStoragePack',
                            'getClientRpgUserInfo', 'callbackGetClientRpgUserInfo', 'callbackGetRpgTeamInfo',
                            'callbackUpdateStorages', 'useStorageRunePack', 'onAddStorage', 'onDeleteStorage'):
                        self.socket = socket
                        self._socket_verified = False
                    if socket != self.socket:
                        continue
                    if direction == 'in':
                        self.inventory.receive(obj)
                        if self._socket_verified:
                            self._notify_outfit(obj)
            except Exception:
                self.error = '大厅消息未完整解析，请重新连接大厅'
                if socket == self.socket:
                    self.socket = None
                    self._outfit_socket_token = None
                    self.inventory.invalidate(self.error)

    def _notify_outfit(self, message):
        observer = self.outfit_observer
        if observer is not None:
            try:
                observer(message)
            except Exception:
                # Disable outfit writes if its optional observer failed. Rewards still use this bridge.
                self._outfit_socket_token = None

    @property
    def outfit_authorized(self):
        return self._socket_verified and bool(self._outfit_socket_token)

    def send(self, name, params, *, expected_revision=None):
        packet = encode_rpc(name, params)
        with self.lock, self.inventory.condition:
            if self.closed or self.socket is None or self.script is None:
                raise RuntimeError(self.error or '等待大厅通信，请稍后再同步仓库')
            revision = self.inventory.revision
            if expected_revision is not None:
                self.inventory.require_revision(expected_revision)
            script, socket = self.script, self.socket
        # Do not hold the message lock during RPC: server replies use that lock.
        try:
            sent = script.exports_sync.send_packet(socket, list(packet))
            if sent != len(packet):
                raise RuntimeError('发送不完整，未重试')
        except Exception as exc:
            with self.inventory.condition:
                if self.inventory.revision == revision:
                    self.inventory.invalidate('请求发送结果不明，已停止；请重新连接并同步仓库')
            raise RuntimeError('请求发送失败或结果不明；未重发') from exc

    def send_outfit(self, role_id, instance, *, wing, facade, expected_revision, before_send):
        """Submit one slot change on the socket that supplied the live login."""
        packet = encode_outfit(role_id, instance, wing=wing, facade=facade)
        with self.lock, self.inventory.condition:
            token = self._outfit_socket_token
            if (self.closed or self.script is None or self.socket is None or not token
                    or not self._socket_verified or not self.inventory.live
                    or self.inventory.revision != expected_revision or not before_send()):
                return False
            script, socket = self.script, self.socket
            expires_at = int((time.time() + 2) * 1000)
        # Let the receiving thread process replies while the native call is in flight.
        with frida_native_deadline(4, '等待换装发送回执超时'):
            sent = script.exports_sync.send_packet(socket, list(packet), token, expires_at)
        if sent == 0:
            return False
        if sent != len(packet):
            raise RuntimeError('换装请求发送结果不明')
        return True

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            script, session = self.script, self.session
            self.script = self.session = self.socket = self.pid = None
            self._outfit_socket_token = None
            self.streams.clear()
            self.inventory.invalidate('仓库插件已断开')
        if session is not None:
            try:
                if script is not None:
                    script.exports_sync.dispose()
                    script.unload()
            finally:
                session.detach()
