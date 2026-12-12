"""A synchronous stand-in for the bridge's posted wire command and receipt."""
from unittest.mock import Mock


def mock_lobby_session():
    """Expose Frida's native detach callback while keeping existing mock effects."""
    session = Mock()

    def detach(complete, _cancellable):
        try:
            session.detach()
        except Exception as exc:
            complete(None, exc)
        else:
            complete(None, None)

    session._impl.detach.side_effect = detach
    return session


def mock_packet_send(bridge, sender=None):
    script = bridge.script
    if sender is None:
        sender = lambda _socket, packet, _token: len(packet)
    wire = Mock(side_effect=sender)

    def post(message):
        packet = message['bytes']
        sent = wire(message['socket'], packet, message['socket_token'])
        request_id = message.get('request_id')
        if request_id is not None:
            outcome = 'sent' if sent == len(packet) else 'not_sent' if sent == 0 else 'unknown'
            bridge._on_script_message({'type': 'send', 'payload': {
                'kind': 'send_result', 'request_id': request_id, 'outcome': outcome,
            }}, None, source_script=script)

    script.post = Mock(side_effect=post)
    return wire
