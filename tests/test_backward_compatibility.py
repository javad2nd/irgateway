"""Legacy v0.2.11 calls are exercised *unchanged* against v0.3.2.

No actual HTTP is permitted. Keep these tests to detect accidental API breaks.
"""
import asyncio
import inspect
import json

import pytest

from irgateway.zarinpal import ZarinpalClient, AsyncZarinpalClient, ZarinpalConfig
from irgateway.zarinpal.types import PaymentRequest as ZarinpalPaymentRequest, FeeCalculation
from irgateway.zibal import ZibalClient, AsyncZibalClient, ZibalConfig
from irgateway.zibal.types import PaymentRequest as ZibalPaymentRequest
from irgateway._core import PaymentAmountMismatch

from test_gateway import Response, Session, FakeAsyncResponse, FakeAsyncSession, z_response, b_response, attach


def test_defaults_match_legacy_v0211():
    assert ZarinpalConfig().fee_type == 'BUYER'
    assert ZibalConfig().fee_type == 'BUYER'
    assert ZarinpalConfig().currency == ZibalConfig().currency == 'IRT'
    assert ZarinpalClient._add_fee(100_000) == 101_120
    assert ZibalClient._add_fee(100_000) == 102_240


@pytest.mark.parametrize('amount', [1, 30, 10_000, 100_000, 3_200_000, 10_000_000])
def test_original_request_zarinpal_no_new_args_no_extra_http(amount):
    c = attach(ZarinpalClient('merchant-id'), z_response(authority='AUTH'))
    result = c.request(amount, 'https://merchant.example/cb', 'پرداخت')
    assert len(c._session.sent) == 1
    assert c._session.sent[0][1]['amount'] == ZarinpalClient._add_fee(amount) * 10
    assert result.authority == 'AUTH'
    assert result.is_success
    assert result.to_dict() == {'authority': 'AUTH', 'code': 100, 'payment_url': result.payment_url,
                                'fee_type': None, 'fee': None}
    assert result.to_dict(include_extended=True)['payable_amount'] == ZarinpalClient._add_fee(amount)
    assert result.amount_rials == c._session.sent[0][1]['amount']


@pytest.mark.parametrize('amount', [1, 30, 10_000, 100_000, 2_000_000, 10_000_000])
def test_original_request_zibal_no_new_args_no_extra_http(amount):
    c = attach(ZibalClient('merchant-id'), b_response(trackId=987, message='OK'))
    result = c.request(amount, 'https://merchant.example/cb')
    assert len(c._session.sent) == 1
    assert c._session.sent[0][1]['amount'] == ZibalClient._add_fee(amount) * 10
    assert result.track_id == 987 and result.is_success
    assert result.to_dict() == {'code': 100, 'track_id': 987, 'message': 'OK', 'payment_url': result.payment_url}
    assert result.to_dict(include_extended=True)['buyer_fee'] == ZibalClient._add_fee(amount) - amount


def test_explicit_merchant_preserves_original_no_fee():
    z = attach(ZarinpalClient('id', config=ZarinpalConfig(fee_type='MERCHANT')), z_response(authority='AUTH'))
    b = attach(ZibalClient('id', config=ZibalConfig(fee_type='MERCHANT')), b_response(trackId=5))
    assert z.request(10000, 'https://x.example', 'ok').payable_amount == 10000
    assert b.request(10000, 'https://x.example').payable_amount == 10000
    assert z._session.sent[0][1]['amount'] == b._session.sent[0][1]['amount'] == 100000


def test_old_verify_call_uses_correct_amount_when_request_on_same_client():
    c = attach(ZarinpalClient('id'), z_response(authority='AUTH'), z_response(ref_id=7))
    c.request(100_000, 'https://merchant.example', 'payment')
    # The old application sends the original amount, not the final payable.
    result = c.verify('AUTH', 100_000)
    assert result.ref_id == 7
    assert c._session.sent[1][1]['amount'] == c._session.sent[0][1]['amount'] == 1_011_200


def test_old_manual_rial_verify_workaround_when_payment_is_unknown():
    c = attach(ZarinpalClient('id'), z_response(ref_id=7))
    c.verify('PREUPGRADE_AUTH', 1_011_200, amount_is_rials=True)
    assert c._session.sent[0][1]['amount'] == 1_011_200


def test_wrong_verify_amount_same_client_fails_before_network():
    c = attach(ZarinpalClient('id'), z_response(authority='AUTH'))
    c.request(100000, 'https://merchant.example', 'payment')
    with pytest.raises(PaymentAmountMismatch):
        c.verify('AUTH', 99000)
    assert len(c._session.sent) == 1
    with pytest.raises(PaymentAmountMismatch):
        c.verify('AUTH', 990000, amount_is_rials=True)
    assert len(c._session.sent) == 1


def test_zarinpal_old_calculate_fee_rial_argument():
    c = attach(ZarinpalClient('id'), z_response(amount=10000, fee=12, fee_type='Merchant', suggested_amount=10012))
    obj = c.calculate_fee(10000)
    assert isinstance(obj, FeeCalculation)
    assert c._session.sent[0][1] == {'merchant_id': 'id', 'amount': 10000}


def test_zarinpal_old_reverse_false_success_and_network_issue_are_distinct():
    c = attach(ZarinpalClient('id'), Response({'errors': {'code': -60}}), z_response())
    assert c.reverse('AUTH') is False
    assert c.reverse('AUTH') is True


def test_configuration_to_dict_shape_unchanged_by_default():
    assert ZarinpalConfig().to_dict().keys() == {'startpay_endpoint', 'timeout', 'fee_type'}
    assert ZibalConfig().to_dict().keys() == {'api_base_url', 'startpay_endpoint', 'timeout', 'fee_type'}
    assert ZibalConfig().to_dict(include_extended=True)['fee_policy']['rate_bps'] == 100


def test_old_signatures_retained_and_new_params_keyword_only():
    z = inspect.signature(ZarinpalClient.request)
    assert [p for p in z.parameters][:7] == ['self', 'amount', 'callback_url', 'description',
                                              'metadata', 'cart_data', 'wages']
    b = inspect.signature(ZibalClient.request)
    assert [p for p in b.parameters][:7] == ['self', 'amount', 'callback_url', 'description',
                                              'order_id', 'mobile', 'multiplexing_infos']
    assert list(inspect.signature(ZibalClient.verify).parameters)[:2] == ['self', 'track_id']


def test_async_old_requests_and_reverse():
    async def run():
        z = AsyncZarinpalClient('id')
        z._session = FakeAsyncSession(FakeAsyncResponse({'data': {'code': 100, 'authority': 'ASYNC'}}),
                                      FakeAsyncResponse({'data': {'code': 100, 'ref_id': 8}}),
                                      FakeAsyncResponse({'errors': {'code': -60}}))
        p = await z.request(100000, 'https://merchant.example', 'desc')
        await z.verify(p.authority, 100000)
        assert z._session.sent[0][1]['amount'] == z._session.sent[1][1]['amount'] == 1_011_200
        assert await z.reverse('ASYNC') is False
        b = AsyncZibalClient('id')
        b._session = FakeAsyncSession(FakeAsyncResponse({'result': 100, 'trackId': 12}))
        bp = await b.request(100000, 'https://merchant.example')
        assert bp.payable_amount == 102240
        assert b._session.sent[0][1]['amount'] == 1_022_400
    asyncio.run(run())


def test_new_auto_opt_in_does_not_change_default_legacy_calculation():
    z = attach(ZarinpalClient('id'),
               z_response(authority='LEGACY'),
               z_response(amount=100000, fee_type='Merchant', suggested_amount=104330),
               z_response(authority='AUTO'))
    old = z.request(10000, 'https://x.example', 'description')
    new = z.request(10000, 'https://x.example', 'description', buyer_fee='auto')
    assert old.payable_amount == ZarinpalClient._add_fee(10000)
    assert new.payable_amount == 10433
    assert z._session.sent[1][0].endswith('feeCalculation.json')
