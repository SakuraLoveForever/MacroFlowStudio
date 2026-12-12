"""Use the running lobby's authenticated activity channel for Mojin rooms."""
from collections.abc import Mapping
from math import isfinite
from socket import SOCK_STREAM, getaddrinfo
from time import monotonic

import psutil

from .adventure_bridge import SEND_RECEIPT_SECONDS, SendContextChanged
from .adventure_protocol import WEEKLY_SELF_RANK_ID, arguments
from .ssjj_room_create import RoomCreationBridge, _positive_id


class MojinRoomCreationBridge(RoomCreationBridge):
    def __init__(self, receiver, **kwargs):
        super().__init__(receiver, **kwargs)
        self._festival_endpoint = None
        self._festival_alternate = None
        self._festival_check_at = 0.0
        self._festival_lookup_domain = None
        self._festival_addresses = set()
        self._owner_request = None
        self._owner_reply = None

    def _observe_festival_entry(self, sock, direction, name, obj):
        super()._observe_festival_entry(sock, direction, name, obj)
        account = self._normal_account()
        if (direction != 'in' or name != 'callbackGetGameChannelServerInfo' or sock != self.master_socket
                or self._festival_entry_account != account
                or self._festival_entry_target != self._send_target(sock) or self.festival_port is None):
            return
        try:
            status, endpoint = arguments(obj)
        except (TypeError, ValueError):
            return
        if (type(status) is int and status == 1 and isinstance(endpoint, Mapping)
                and endpoint.get('type') == 'festival' and endpoint.get('port') == self.festival_port):
            domain = endpoint.get('domain')
            if isinstance(domain, str) and domain:
                self._festival_endpoint = account, domain, self.festival_port

    def _festival_candidate(self, sock, target):
        if super()._festival_candidate(sock, target):
            return True
        token = self.socket_tokens.get(sock)
        return (self._festival_alternate is not None
                and self._festival_alternate == (self._festival_endpoint, self.socket_ports.get(sock))
                and self._festival_endpoint[0] == self._normal_account()
                and target is not None and target is self._festival_entry_target
                and self.master_socket is not None and target == self._send_target(self.master_socket)
                and self.festival_socket is None and self.festival_port == self._festival_endpoint[2]
                and sock not in (self.master_socket, self.rpg_socket, self.normal_socket, self.global_socket)
                and token is not None and token != self._retired_festival_tokens.get(sock))

    def _refresh_alternate(self):
        now = monotonic()
        if now < self._festival_check_at:
            return
        self._festival_check_at = now + 1.0
        with self.lock:
            endpoint = self._festival_endpoint
            identity = self.process_identity
            if (identity is None or endpoint is None or endpoint[0] != self._normal_account()
                    or self.festival_port != endpoint[2] or self.festival_socket is not None):
                self._festival_alternate = None
                return
        alternate = self._find_alternate(endpoint, identity)
        with self.lock:
            if (endpoint == self._festival_endpoint and endpoint[0] == self._normal_account()
                    and identity == self.process_identity and self.festival_socket is None):
                self._festival_alternate = (endpoint, alternate) if alternate is not None else None

    def _find_alternate(self, endpoint, identity):
        _, domain, port = endpoint
        pid, created_at = identity
        process = psutil.Process(pid)
        if process.create_time() != created_at:
            raise SendContextChanged('摸金大厅进程已变化')
        try:
            if domain != self._festival_lookup_domain:
                self._festival_addresses = {info[4][0] for info in getaddrinfo(domain, port, type=SOCK_STREAM)}
                self._festival_lookup_domain = domain
        except OSError:
            return  # The client's newly assigned channel may still log in on its own.
        connected = [connection for connection in process.net_connections(kind='tcp')
                     if connection.raddr and connection.status == psutil.CONN_ESTABLISHED]
        peers = [item.raddr.port for item in connected if item.raddr.ip in self._festival_addresses]
        # The client can retain a same-host socket after a new channel address response.
        # Only probe a unique live socket and use the normal activity reply to confirm it.
        if len(peers) != 1 or peers[0] == port:
            return None
        alternate, = peers
        if sum(item.raddr.port == alternate for item in connected) == 1 and process.is_running():
            return alternate
        return None

    def probe_festival(self, stopped):
        if not stopped.is_set():
            self._refresh_alternate()
        return super().probe_festival(stopped)

    def _festival_owner_id(self):
        with self.lock:
            proof = self._owner_reply
            identity = self._normal_account(), self.adventure_user_id
            return proof[1] if proof is not None and proof[0] == identity else None

    def confirm_festival_owner(self, stopped, *, checkpoint=None):
        with self.lock:
            identity = self._normal_account(), self.adventure_user_id
            if identity[1] is None or None in identity[0] or self.festival_socket is None:
                raise SendContextChanged('未确认本账号的摸金活动频道')

        def before_post():
            if identity != (self._normal_account(), self.adventure_user_id):
                raise SendContextChanged('确认摸金角色时大厅账号已变化')
            self._owner_reply = None
            self._owner_request = identity, monotonic() + SEND_RECEIPT_SECONDS
            return True

        try:
            if self.send('master', 'getReducedRankOverviewInfo', [WEEKLY_SELF_RANK_ID], stopped,
                         before_post=before_post) is False:
                raise SendContextChanged('未发送摸金角色确认请求')
            _, deadline = self._owner_request
            while True:
                if stopped.is_set():
                    raise InterruptedError('已停止')
                if checkpoint is not None:
                    checkpoint()
                with self.lock:
                    if identity != (self._normal_account(), self.adventure_user_id):
                        raise SendContextChanged('确认摸金角色时大厅账号已变化')
                    if self._festival_owner_id() is not None:
                        return
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError('未收到本账号的全局角色确认回执')
                stopped.wait(min(.15, remaining))
        finally:
            with self.lock:
                self._owner_request = None

    def observe(self, sock, direction, obj, port):
        super().observe(sock, direction, obj, port)
        if direction != 'in' or obj.get('functionName') != 'callbackGetMyRankOverviewInfo' or sock != self.master_socket:
            return
        request = self._owner_request
        identity = self._normal_account(), self.adventure_user_id
        if request is None or request[0] != identity or monotonic() > request[1]:
            return
        try:
            status, rank, overview = arguments(obj)
        except (TypeError, ValueError):
            return
        if (type(status) not in (float, int) or status != 1 or type(rank) not in (float, int)
                or rank != WEEKLY_SELF_RANK_ID or not isinstance(overview, Mapping)):
            return
        bean = overview.get('infoBean')
        if not isinstance(bean, Mapping):
            return
        values = [bean.get(key) for key in ('operatorId', 'loginId', 'charId')]
        if not all(type(value) in (int, float) and isfinite(value) and int(value) == value for value in values):
            return
        operator, realm, character = map(int, values)
        if operator >= 0 and 0 <= realm < 10**4 and 0 < character < 10**8:
            # Matches the client's UserIdUtil.generateGCid and TeamChannelProxy.isTeamOwner.
            owner = _positive_id(operator * 10**12 + realm * 10**8 + character)
            if owner is not None:
                self._owner_reply = identity, owner
