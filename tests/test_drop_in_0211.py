"""Drop-in contract vs v0.2.11, using the consumer bots' actual call shapes.

icompress, deliverylink and onesubtitler pin irgateway==0.2.11 and use only
the async Zibal client. Upgrading must require changing the pin and nothing
else: same payloads, same legacy fee, same exceptions, same to_dict() keys.
"""
import asyncio
import inspect

import pytest

from irgateway.zibal import AsyncZibalClient, ZibalConfig, ZibalException
from irgateway.zibal.client import ZibalBaseClient
from irgateway.zarinpal.client import BaseClient as ZarinpalBaseClient


class FakeAsyncResponse:
    def __init__(self, response, status=200):
        self.response, self.status = response, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self, content_type=None):
        return self.response


class FakeAsyncSession:
    closed = False

    def __init__(self, *responses):
        self.responses = list(responses)
        self.sent = []

    def post(self, url, json, **kwargs):
        self.sent.append((url, json))
        return self.responses.pop(0)

    async def close(self):
        self.closed = True


def legacy_fee_0211_zibal(amount):
    fee = min(max(amount * 0.01, 2000), 20000) * 1.12
    return int(amount + fee) - amount


def legacy_fee_0211_zarinpal(amount):
    fee = (min(amount * 0.005, 16000) + 500) * 1.12
    return int(amount + fee) - amount


@pytest.mark.parametrize('amount', [1, 999, 1000, 10000, 54321, 100000, 250000,
                                    1000000, 3200000, 5000000])
def test_legacy_fee_matches_0211_exactly(amount):
    assert ZibalBaseClient._add_fee(amount) - amount == legacy_fee_0211_zibal(amount)
    assert ZarinpalBaseClient._add_fee(amount) - amount == legacy_fee_0211_zarinpal(amount)


def test_bot_request_verify_flow_payloads_unchanged():
    async def run():
        # icompress / onesubtitler construction and calls, verbatim shapes.
        client = AsyncZibalClient(
            'MERCHANT',
            ZibalConfig(startpay_endpoint='https://javad-dev.ir/p/start.php?auth={track_id}'))
        client._session = FakeAsyncSession(
            FakeAsyncResponse({'result': 100, 'trackId': 12345, 'message': 'ok'}),
            FakeAsyncResponse({'result': 100, 'refNumber': 999, 'amount': 1022400,
                               'orderId': '42:1', 'message': 'ok', 'status': 1}),
            FakeAsyncResponse({'result': 201, 'message': 'already'}),
            FakeAsyncResponse({'result': 202, 'message': 'unpaid'}),
        )
        transaction = await client.request(
            amount=100000, callback_url='https://javad-dev.ir/p/redirect.php',
            description='خرید پلن | شناسه: 42', order_id='42:1')
        assert client._session.sent[-1] == (
            'https://gateway.zibal.ir/v1/request',
            {'merchant': 'MERCHANT', 'amount': 1022400,
             'callbackUrl': 'https://javad-dev.ir/p/redirect.php',
             'description': 'خرید پلن | شناسه: 42', 'orderId': '42:1'})
        assert transaction.track_id == 12345
        assert transaction.payment_url == 'https://javad-dev.ir/p/start.php?auth=12345'
        # onesubtitler reads the gross amount defensively with getattr.
        assert getattr(transaction, 'amount_rials', None) == 1022400
        assert transaction.to_dict() == {
            'code': 100, 'track_id': 12345, 'message': 'ok',
            'payment_url': transaction.payment_url}

        verified = await client.verify(12345)
        assert client._session.sent[-1] == (
            'https://gateway.zibal.ir/v1/verify',
            {'merchant': 'MERCHANT', 'trackId': 12345})
        assert verified.is_success and verified.ref_number == 999
        assert verified.amount == 1022400 and verified.order_id == '42:1'
        assert verified.to_dict() == {
            'code': 100, 'message': 'ok', 'ref_number': 999, 'card_number': None,
            'amount': 1022400, 'order_id': '42:1', 'multiplexing': None}

        for expected_code in (201, 202):
            with pytest.raises(ZibalException) as exc:
                await client.verify(12345)
            assert exc.value.code == expected_code
    asyncio.run(run())


def test_deliverylink_compat_internals_unchanged():
    # deliverylink's zibal_compat subclasses AsyncZibalClient and relies on
    # these internals plus config fields; they must keep their semantics.
    client = AsyncZibalClient(
        'MERCHANT',
        ZibalConfig(startpay_endpoint='https://example.com/p?auth={track_id}',
                    fee_type='BUYER'))
    assert client.merchant == 'MERCHANT'
    assert client.config.api_base_url == 'https://gateway.zibal.ir/v1/'
    assert client.config.fee_type == 'BUYER'
    assert type(client.config.timeout) is int and client.config.timeout == 30
    assert client._add_fee(100000) == 102240
    assert client._get_endpoint('request') == 'https://gateway.zibal.ir/v1/request'
    assert client._get_start_pay_url(777) == 'https://example.com/p?auth=777'
    assert callable(client._ensure_session)


def test_positional_construction_unchanged():
    # v0.2.11 positional field order for configs and results.
    config = ZibalConfig('https://gateway.zibal.ir/v1/',
                         'https://gateway.zibal.ir/start/{track_id}', 30, 'BUYER')
    assert config.timeout == 30 and config.fee_type == 'BUYER'
    from irgateway.zibal.types import PaymentRequest as ZibalRequest
    from irgateway.zarinpal.types import PaymentRequest as ZarinpalRequest, ZarinpalConfig
    assert ZibalRequest(100, 5, 'ok', 'https://example.com').track_id == 5
    assert ZarinpalRequest('AUTH', 100, 'https://example.com').authority == 'AUTH'
    assert ZarinpalConfig(None, 30, 'BUYER').timeout == 30


def test_public_signatures_only_grew_keyword_options():
    # Every v0.2.11 parameter keeps its position; new options are keyword-only.
    from irgateway.zarinpal import AsyncZarinpalClient, ZarinpalClient
    from irgateway.zibal import ZibalClient
    expected = {
        ZibalClient.request: ['self', 'amount', 'callback_url', 'description',
                              'order_id', 'mobile', 'multiplexing_infos'],
        AsyncZibalClient.request: ['self', 'amount', 'callback_url', 'description',
                                   'order_id', 'mobile', 'multiplexing_infos'],
        ZibalClient.verify: ['self', 'track_id'],
        AsyncZibalClient.verify: ['self', 'track_id'],
        ZarinpalClient.request: ['self', 'amount', 'callback_url', 'description',
                                 'metadata', 'cart_data', 'wages'],
        AsyncZarinpalClient.request: ['self', 'amount', 'callback_url', 'description',
                                      'metadata', 'cart_data', 'wages'],
        ZarinpalClient.verify: ['self', 'authority', 'amount'],
        AsyncZarinpalClient.verify: ['self', 'authority', 'amount'],
    }
    for method, prefix in expected.items():
        params = list(inspect.signature(method).parameters.values())
        assert [p.name for p in params[:len(prefix)]] == prefix
        for extra in params[len(prefix):]:
            assert extra.kind is inspect.Parameter.KEYWORD_ONLY
