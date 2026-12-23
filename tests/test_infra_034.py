"""Infrastructure hardening (0.3.4): additive/opt-in, drop-in defaults."""
import asyncio
import json
import subprocess
import sys
import threading

import pytest

from irgateway import GatewayProtocolError, ZarinpalClient, ZibalClient
from irgateway.zarinpal import ZarinpalConfig
from irgateway.zibal import ZibalConfig


class StreamResponse:
    def __init__(self, body: bytes, status=200, headers=None):
        self._body, self.status_code = body, status
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def close(self):
        self.closed = True


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []

    def post(self, url, json, timeout, **kwargs):
        self.sent.append((url, json, kwargs))
        return self.responses.pop(0)

    def close(self):
        pass


def b_body(**kwargs):
    return json.dumps({'result': 100, **kwargs}).encode()


def test_response_body_cap_sync():
    big = b_body(trackId=1, padding='x' * 5000)
    session = Session([StreamResponse(big)])
    client = ZibalClient('m', config=ZibalConfig(max_response_bytes=1024),
                         session=session)
    with pytest.raises(GatewayProtocolError, match='size limit'):
        client.request(1000, 'https://example.com/cb')
    assert session.sent[0][2]['stream'] is True


def test_response_content_length_cap_and_close():
    response = StreamResponse(b_body(trackId=1),
                              headers={'Content-Length': '99999999'})
    client = ZibalClient('m', session=Session([response]))
    with pytest.raises(GatewayProtocolError, match='size limit'):
        client.request(1000, 'https://example.com/cb')
    assert response.closed


def test_response_body_cap_async():
    class Content:
        async def iter_chunked(self, size):
            yield b_body(trackId=1, padding='x' * 5000)

    class Resp:
        status = 200
        headers = {}
        content = Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class AsyncSession:
        closed = False

        def post(self, url, json, **kwargs):
            return Resp()

        async def close(self):
            self.closed = True

    from irgateway import AsyncZibalClient
    client = AsyncZibalClient('m', config=ZibalConfig(max_response_bytes=1024),
                              session=AsyncSession())
    with pytest.raises(GatewayProtocolError, match='size limit'):
        asyncio.run(client.request(1000, 'https://example.com/cb'))


def test_require_https_opt_in():
    # Default preserves legacy http acceptance.
    ZibalConfig(api_base_url='http://gateway.example.com/v1/')
    with pytest.raises(ValueError):
        ZibalConfig(api_base_url='http://gateway.example.com/v1/',
                    require_https=True)
    client = ZibalClient('m', config=ZibalConfig(require_https=True),
                         session=Session([]))
    with pytest.raises(ValueError):
        client.request(1000, 'http://example.com/cb')
    zarin = ZarinpalClient('id', config=ZarinpalConfig(require_https=True),
                           session=Session([]))
    with pytest.raises(ValueError):
        zarin.request(1000, 'http://example.com/cb', 'x')


def test_require_expected_amount_opt_in():
    session = Session([StreamResponse(b_body(trackId=7)),
                       StreamResponse(b_body(refNumber=1, amount=32400))])
    client = ZibalClient('m', config=ZibalConfig(require_expected_amount=True),
                         session=session)
    with pytest.raises(ValueError, match='expected_amount is required'):
        client.verify(424242)
    assert session.sent == []  # rejected before any network call
    payment = client.request(1000, 'https://example.com/cb')
    # Same-client payment: amount is known, no expected_amount needed.
    assert client.verify(payment.track_id).is_success


def test_event_hook_receives_no_secrets_and_cannot_break_calls():
    events = []
    session = Session([StreamResponse(b_body(trackId=7))])
    client = ZibalClient('SECRET-MERCHANT', session=session,
                         event_hook=events.append)
    client.request(1000, 'https://example.com/cb', order_id='order-1')
    assert len(events) == 1
    event = events[0]
    assert event['gateway'] == 'zibal' and event['operation'] == 'request'
    assert event['ok'] is True and event['duration_ms'] >= 0
    assert 'SECRET-MERCHANT' not in str(event)
    assert 'order-1' not in str(event)

    def bad_hook(event):
        raise RuntimeError('hook bug')

    client = ZibalClient('m', session=Session([StreamResponse(b_body(trackId=8))]),
                         event_hook=bad_hook)
    assert client.request(1000, 'https://example.com/cb').track_id == 8


def test_config_mutation_caught_at_operation_time():
    client = ZibalClient('m', session=Session([]))
    client.config.timeout = -5
    with pytest.raises(ValueError, match='timeout'):
        client.request(1000, 'https://example.com/cb')
    client.config.timeout = 30
    client.config.max_response_bytes = 0
    with pytest.raises(ValueError, match='max_response_bytes'):
        client.request(1000, 'https://example.com/cb')


def test_unverified_missing_amount_is_protocol_error():
    body = json.dumps({'data': {'code': 100, 'authorities': [
        {'authority': 'AUTH', 'callback_url': 'https://example.com'}]},
        'errors': []}).encode()
    client = ZarinpalClient('id', session=Session([StreamResponse(body)]))
    with pytest.raises(GatewayProtocolError, match='amount'):
        client.unverified()


def test_recent_payments_thread_safe_bounded():
    client = ZibalClient('m', session=Session([]))

    class FakeResult:
        def __init__(self, track_id):
            self.track_id = track_id
            self.amount = self.payable_amount = self.amount_rials = 1000

    threads = [threading.Thread(
        target=lambda base=i: [client._remember_payment(FakeResult(base + j))
                               for j in range(100)])
        for i in range(0, 1000, 100)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(client._recent_payments) == 256


def test_all_error_classes_instantiate():
    from irgateway.zarinpal import errors as zarin_errors
    from irgateway.zibal import errors as zibal_errors
    for module in (zarin_errors, zibal_errors):
        for name in module.__all__:
            obj = getattr(module, name)
            if isinstance(obj, type) and issubclass(obj, Exception):
                try:
                    exc = obj()
                except TypeError:
                    exc = obj(0, 'message', '')
                assert str(exc)


def test_import_does_not_load_transports_or_asyncio():
    code = (
        "import sys; import irgateway; "
        "print('asyncio' in sys.modules, 'requests' in sys.modules, "
        "'aiohttp' in sys.modules)")
    out = subprocess.run([sys.executable, '-c', code], capture_output=True,
                         text=True, check=True)
    assert out.stdout.strip() == 'False False False'
