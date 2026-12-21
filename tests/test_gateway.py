import asyncio
from datetime import datetime

import pytest
import requests

from irgateway import GatewayTransportError, GatewayHTTPError, GatewayProtocolError, PaymentAmountMismatch
from irgateway.zarinpal import ZarinpalClient, AsyncZarinpalClient, ZarinpalConfig
from irgateway.zarinpal.enums import PaymentStatus
from irgateway.zarinpal.errors import AlreadyVerifiedException, ZarinpalException
from irgateway.zarinpal.types import Wage, PaymentCartData, PaymentCartDataItem, UnverifiedTransactions
from irgateway.zibal import ZibalClient, AsyncZibalClient, ZibalConfig
from irgateway.zibal.types import MultiplexingInfo
from irgateway.zibal.errors import AlreadyVerifiedException as ZibalAlreadyVerified


class Response:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []

    def post(self, url, json, timeout, **kwargs):
        self.sent.append((url, json, timeout))
        reply = self.responses.pop(0)
        if isinstance(reply, requests.RequestException):
            raise reply
        return reply

    def close(self):
        pass


def z_response(**kwargs):
    return Response({'data': {'code': 100, **kwargs}, 'errors': []})


def b_response(**kwargs):
    return Response({'result': 100, **kwargs})


def attach(client, *responses):
    client._session = Session(responses)
    return client


def test_zarinpal_request_verify_rial_contract():
    client = attach(ZarinpalClient('merchant', config=ZarinpalConfig(fee_type='MERCHANT')),
                    z_response(authority='AUTH'), z_response(ref_id=99))
    request = client.request(100_000, 'https://example.com/cb', 'description')
    result = client.verify(request.authority, request.payable_amount)
    assert request.payable_amount == 100_000
    assert request.amount_rials == 1_000_000
    assert request.payment_url.endswith('/pg/StartPay/AUTH')
    assert client._session.sent[0][1]['amount'] == client._session.sent[1][1]['amount'] == 1_000_000
    assert client._session.sent[0][1]['currency'] == 'IRR'
    assert result.is_success and result.ref_id == 99


def test_zarinpal_irr_config():
    c = attach(ZarinpalClient('id', config=ZarinpalConfig(currency='IRR', fee_type='MERCHANT')),
               z_response(authority='AUTH'), z_response(ref_id=3))
    p = c.request(10_000, 'http://example.com/pay', 'test')
    c.verify(p.authority, p.payable_amount)
    assert c._session.sent[0][1]['amount'] == c._session.sent[1][1]['amount'] == 10_000


def test_fee_no_hidden_surcharge_and_explicit_buyer_fee():
    c = ZarinpalClient('id', config=ZarinpalConfig(fee_type='BUYER'))
    assert ZarinpalConfig().fee_type == 'BUYER'  # legacy default preserved
    assert ZibalConfig().fee_type == 'BUYER'
    attach(c, z_response(authority='a'))
    result = c.request(10_000, 'https://example.com', 'x', buyer_fee=500)
    assert result.payable_amount == 10_500 and result.amount_rials == 105_000
    assert c._session.sent[0][1]['amount'] == 105_000


def test_zarinpal_wages_and_cart_conversion():
    c = attach(ZarinpalClient('id'), z_response(authority='a'))
    cart = PaymentCartData(items=[PaymentCartDataItem('test', 2500, 2)])
    c.request(10000, 'https://example.com', 'x',
              wages=[Wage('IR123456789012345678901234', 3000, 'partner')], cart_data=cart)
    payload = c._session.sent[0][1]
    assert payload['wages'][0]['amount'] == 30_000
    assert payload['cart_data']['items'][0]['item_amount'] == 25_000
    assert payload['cart_data']['items'][0]['item_amount_sum'] == 50_000
    assert cart.items[0].item_amount == 2500  # caller untouched


def test_zibal_split_and_verify_expected_amount():
    c = attach(ZibalClient('zibal', config=ZibalConfig(fee_type='MERCHANT')), b_response(trackId=123),
               b_response(refNumber=9, amount=101_000, status=1))
    p = c.request(10_100, 'https://example.com/cb',
                  multiplexing_infos=[MultiplexingInfo('IR123456789012345678901234', 4000)])
    v = c.verify(p.track_id, expected_amount=p.payable_amount)
    assert c._session.sent[0][1]['multiplexingInfos'][0]['amount'] == 40_000
    assert p.amount_rials == v.amount == 101_000 and v.is_success


def test_zibal_amount_mismatch_is_not_success():
    c = attach(ZibalClient('zibal'), b_response(amount=1200))
    with pytest.raises(PaymentAmountMismatch):
        c.verify(42, expected_amount=100)


def test_zibal_missing_amount_fails_closed():
    c = attach(ZibalClient('zibal'), b_response(refNumber=44))
    with pytest.raises(GatewayProtocolError, match='missing amount'):
        c.verify(42, expected_amount=100)


def test_zarinpal_already_verified_safe_by_default():
    data = Response({'data': {'code': '101', 'ref_id': 7}, 'errors': []})
    c = attach(ZarinpalClient('id'), data, data)
    with pytest.raises(AlreadyVerifiedException):
        c.verify('AUTH', 1000)
    result = c.verify('AUTH', 1000, allow_already_verified=True)
    assert result.already_verified and not result.is_success


def test_zibal_already_verified_safe_by_default():
    data = Response({'result': '201', 'message': 'previously verified'})
    c = attach(ZibalClient('zibal'), data, data)
    with pytest.raises(ZibalAlreadyVerified):
        c.verify(42)
    result = c.verify(42, allow_already_verified=True)
    assert result.already_verified and not result.is_success


def test_error_http_response():
    c = attach(ZarinpalClient('id'), Response({'errors': {'code': -10, 'message': 'Invalid merchant'}}, 422))
    with pytest.raises(ZarinpalException) as e:
        c.request(100, 'https://example.com', 'x')
    assert e.value.code == -10


def test_error_http_non_gateway():
    c = attach(ZibalClient('zibal'), Response({'unrelated': 'oops'}, 503))
    with pytest.raises(GatewayHTTPError):
        c.verify(42)


def test_bad_json_response():
    c = attach(ZibalClient('zibal'), Response(ValueError('json decode error')))
    with pytest.raises(GatewayProtocolError):
        c.verify(42)


def test_connection_timeout_has_unknown_outcome():
    c = attach(ZibalClient('zibal'), requests.Timeout('timeout'))
    with pytest.raises(GatewayTransportError):
        c.request(10_000, 'https://example.com')


def test_zarinpal_validation_error_list():
    c = attach(ZarinpalClient('id'), Response({'errors': {'authority': ['Invalid authority', '-54']}}))
    with pytest.raises(ZarinpalException) as e:
        c.inquiry('a')
    assert e.value.code == -54


def test_unverified_string_code_iso_datetime():
    c = attach(ZarinpalClient('id'), Response({'data': {'code': '100', 'authorities': [
        {'authority': 'AUTH', 'amount': 1000, 'callback_url': 'https://example.com',
         'date': '2026-10-20T10:00:00Z'}]}}))
    result = c.unverified()
    assert result.code == 100 and isinstance(result.authorities[0].date, datetime)
    restored = UnverifiedTransactions.from_dict(result.to_dict())
    assert isinstance(restored.authorities[0].date, datetime)


def test_inquiry_is_not_verification():
    c = attach(ZarinpalClient('id'), z_response(status='PAID'))
    assert c.inquiry('authority') == PaymentStatus.PAID
    b = attach(ZibalClient('zibal'), b_response(status=2, amount=10000))
    assert b.inquiry(123)['status'] == 2


def test_reverse_returns_false_for_gateway_rejection():
    c = attach(ZarinpalClient('id'), Response({'data': {}, 'errors': {'code': -61}}))
    assert c.reverse('AUTH') is False


def test_validation():
    c = ZarinpalClient('id', config=ZarinpalConfig(fee_type='MERCHANT'))
    for value in (-1, 0, 1.3, True):
        with pytest.raises(ValueError):
            c.request(value, 'https://example.com', 'x')
    with pytest.raises(ValueError):
        c.request(100, 'file:///etc/passwd', 'x')
    with pytest.raises(ValueError):
        c.request(100, 'https://example.com', 'x', wages=[Wage('i', 200, 'x')])
    with pytest.raises(ValueError):
        ZibalConfig(currency='USD')


class FakeAsyncResponse:
    def __init__(self, response, status=200):
        self.response = response
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self, content_type=None):
        if isinstance(self.response, Exception):
            raise self.response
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


def test_async_zarinpal_parity_and_error():
    async def run():
        c = AsyncZarinpalClient('id', config=ZarinpalConfig(fee_type='MERCHANT'))
        c._session = FakeAsyncSession(FakeAsyncResponse({'data': {'code': 100, 'authority': 'a'}}),
                                      FakeAsyncResponse({'data': {'code': 100, 'ref_id': 55}}))
        p = await c.request(10000, 'https://example.com', 'description')
        v = await c.verify(p.authority, p.payable_amount)
        assert c._session.sent[0][1]['amount'] == c._session.sent[1][1]['amount'] == 100000
        assert v.ref_id == 55
        await c.close()
        assert c._session.closed
    asyncio.run(run())


def test_async_zibal_parity_and_amount_mismatch():
    async def run():
        c = AsyncZibalClient('zibal')
        c._session = FakeAsyncSession(FakeAsyncResponse({'result': 100, 'trackId': 22}),
                                      FakeAsyncResponse({'result': 100, 'amount': 99}))
        p = await c.request(100, 'https://example.com')
        with pytest.raises(PaymentAmountMismatch):
            await c.verify(p.track_id, expected_amount=p.payable_amount)
    asyncio.run(run())


def test_async_non_json_and_http_error():
    async def run():
        c = AsyncZarinpalClient('id')
        c._session = FakeAsyncSession(FakeAsyncResponse(ValueError('bad json')),
                                      FakeAsyncResponse({'no': 'gateway data'}, status=502))
        with pytest.raises(GatewayProtocolError):
            await c.inquiry('AUTH')
        with pytest.raises(GatewayHTTPError):
            await c.inquiry('AUTH')
    asyncio.run(run())


def test_referrer_id_and_unsafe_authority():
    c = attach(ZarinpalClient('id'), z_response(authority='A123'))
    c.request(1000, 'https://example.com', 'x', referrer_id='affiliate')
    assert c._session.sent[0][1]['referrer_id'] == 'affiliate'
    c = attach(ZarinpalClient('id'), z_response(authority='https://attacker.test'))
    with pytest.raises(GatewayProtocolError):
        c.request(1000, 'https://example.com', 'x')


def test_cart_validation_and_serialization():
    with pytest.raises(ValueError):
        PaymentCartDataItem('x', 100, 0)
    with pytest.raises(ValueError):
        PaymentCartDataItem('x', 100, 2, 100)
    item = PaymentCartDataItem('x', 100, 2)
    assert PaymentCartDataItem.from_dict(item.to_dict()).item_amount_sum == 200


def test_valid_gateway_error_in_data_on_http_422():
    c = attach(ZarinpalClient('id'), Response({'data': {'code': -10}, 'errors': []}, status=422))
    with pytest.raises(ZarinpalException) as e:
        c.request(1000, 'https://example.com', 'x')
    assert e.value.code == -10


def test_non_json_server_error_reports_http_status():
    c = attach(ZibalClient('zibal'), Response(ValueError('html body'), status=502))
    with pytest.raises(GatewayHTTPError) as e:
        c.verify(123)
    assert e.value.status == 502


def test_zarinpal_misc_endpoints_and_fee_unit():
    c = attach(ZarinpalClient('id'),
               z_response(amount=100_000, fee=2000, fee_type='Merchant', suggested_amount=102_000),
               z_response(), z_response(status='VERIFIED'))
    fee = c.calculate_fee(10_000, amount_currency='IRT')
    assert fee.fee == 2000
    assert c._session.sent[0][1] == {'merchant_id': 'id', 'amount': 100_000, 'currency': 'IRR'}
    assert c.reverse('AUTH') is True
    assert c.inquiry('AUTH') == PaymentStatus.VERIFIED


def test_zibal_irr_and_explicit_fee():
    c = attach(ZibalClient('id', config=ZibalConfig(currency='IRR', fee_type='BUYER')),
               b_response(trackId='555'))
    payment = c.request(100_000, 'https://example.com', buyer_fee=2500)
    assert payment.track_id == 555
    assert payment.amount_rials == 102_500
    assert c._session.sent[0][1]['amount'] == 102_500


def test_gateway_validation_and_unknown_status():
    c = attach(ZarinpalClient('id'), z_response(status='MYSTERY'))
    with pytest.raises(GatewayProtocolError):
        c.inquiry('AUTH')
    with pytest.raises(ValueError):
        ZarinpalConfig(timeout=0)
    with pytest.raises(ValueError):
        ZibalConfig(fee_type='UNKNOWN')


def test_async_zibal_all_endpoints():
    async def run():
        c = AsyncZibalClient('zibal', config=ZibalConfig(fee_type='MERCHANT'))
        c._session = FakeAsyncSession(
            FakeAsyncResponse({'result': 100, 'trackId': 32}),
            FakeAsyncResponse({'result': 100, 'amount': 200_000, 'status': 1, 'refNumber': 56}),
            FakeAsyncResponse({'result': 100, 'status': 1, 'amount': 200_000}),
        )
        payment = await c.request(20_000, 'https://example.com')
        verified = await c.verify(payment.track_id, expected_amount=payment.payable_amount)
        assert verified.is_success
        info = await c.inquiry(payment.track_id)
        assert info['status'] == 1
        await c.close()
    asyncio.run(run())


def test_async_zarinpal_extra_endpoints():
    async def run():
        c = AsyncZarinpalClient('id')
        c._session = FakeAsyncSession(
            FakeAsyncResponse({'data': {'code': '100', 'authorities': []}}),
            FakeAsyncResponse({'data': {'code': 100}}),
            FakeAsyncResponse({'data': {'code': 100, 'status': 'PAID'}}),
            FakeAsyncResponse({'data': {'code': 100, 'amount': 10000, 'fee': 20,
                                        'fee_type': 'Merchant', 'suggested_amount': 10020}}),
        )
        assert (await c.unverified()).authorities == []
        assert await c.reverse('AUTH')
        assert (await c.inquiry('AUTH')) == PaymentStatus.PAID
        result = await c.calculate_fee(1000, amount_currency='IRT')
        assert result.fee == 20
        assert c._session.sent[3][1]['amount'] == 10_000
        await c.close()
    asyncio.run(run())

# v0.3.1 automatic, opt-in buyer fee: provider quote for Zarinpal,
# published public IPG tariff for Zibal. All tests use mocked HTTP.

def test_zarinpal_buyer_fee_auto_uses_suggested_amount_and_rounds_up_irt():
    c = attach(ZarinpalClient('merchant', config=ZarinpalConfig(fee_type='BUYER')),
               z_response(amount=100_000, fee=4200, fee_type='Merchant', suggested_amount='104329'),
               z_response(authority='AUTH'))
    p = c.request(10_000, 'https://example.com/cb', 'order', buyer_fee='auto')
    assert p.amount == 10_000
    assert p.buyer_fee == 433
    assert p.payable_amount == 10_433   # 104329 IRR rounds UP to 104330 IRR
    assert p.amount_rials == 104_330
    assert len(c._session.sent) == 2
    assert c._session.sent[0][0].endswith('feeCalculation.json')
    assert c._session.sent[0][1] == {'merchant_id': 'merchant', 'amount': 100000, 'currency': 'IRR'}
    assert c._session.sent[1][1]['amount'] == 104_330


def test_zarinpal_auto_does_not_double_charge_existing_payer_fee():
    c = attach(ZarinpalClient('merchant', config=ZarinpalConfig(fee_type='BUYER')),
               z_response(amount=100_000, fee=4200, fee_type='Payer', suggested_amount=104329),
               z_response(authority='AUTH'))
    p = c.request(10_000, 'https://example.com', 'order', buyer_fee='auto')
    assert p.payable_amount == 10_000 and p.buyer_fee == 0
    assert c._session.sent[1][1]['amount'] == 100_000


def test_zarinpal_auto_currency_irr_and_manual_do_not_double_fetch():
    c = attach(ZarinpalClient('m', config=ZarinpalConfig(currency='IRR', fee_type='BUYER')),
               z_response(amount=100_000, fee_type='Merchant', fee=4200, suggested_amount=104329),
               z_response(authority='AUTH'), z_response(authority='OTHER'))
    p = c.request(100_000, 'https://example.com', 'x', buyer_fee='auto')
    assert p.payable_amount == 104_329
    q = c.request(100_000, 'https://example.com', 'x', buyer_fee=0)
    assert q.payable_amount == 100_000
    assert len(c._session.sent) == 3
    assert c._session.sent[2][0].endswith('request.json')


@pytest.mark.parametrize('quote', [
    {'amount': 100_000, 'fee_type': 'Merchant', 'suggested_amount': None},
    {'amount': 99_000, 'fee_type': 'Merchant', 'suggested_amount': 101_000},
    {'amount': 100_000, 'fee_type': 'Merchant', 'suggested_amount': 99_000},
    {'amount': 100_000, 'fee_type': 'Mystery', 'suggested_amount': 105_000},
])
def test_zarinpal_invalid_auto_quote_fails_before_request(quote):
    c = attach(ZarinpalClient('m', config=ZarinpalConfig(fee_type='BUYER')),
               z_response(**quote))
    with pytest.raises(GatewayProtocolError):
        c.request(10_000, 'https://example.com', 'x', buyer_fee='auto')
    assert len(c._session.sent) == 1


def test_zarinpal_auto_transport_error_not_silently_estimated():
    c = attach(ZarinpalClient('m', config=ZarinpalConfig(fee_type='BUYER')),
               requests.Timeout('fee service timeout'))
    with pytest.raises(GatewayTransportError):
        c.request(10_000, 'https://example.com', 'x', buyer_fee='auto')
    assert len(c._session.sent) == 1


def test_zarinpal_public_calculator_independently_available():
    c = attach(ZarinpalClient('m'),
               z_response(amount=100_000, fee_type='Merchant', suggested_amount=104329))
    assert c.calculate_buyer_fee(10_000) == 433


def test_auto_disallowed_in_merchant_mode_before_network():
    z = attach(ZarinpalClient('m', config=ZarinpalConfig(fee_type='MERCHANT')), z_response(authority='AUTH'))
    b = attach(ZibalClient('m', config=ZibalConfig(fee_type='MERCHANT')), b_response(trackId=42))
    with pytest.raises(ValueError, match='BUYER'):
        z.request(10_000, 'https://example.com', 'x', buyer_fee='auto')
    with pytest.raises(ValueError, match='BUYER'):
        b.request(10_000, 'https://example.com', buyer_fee='auto')
    assert not z._session.sent and not b._session.sent


def test_zibal_auto_public_tariff_min_max_vat_and_irt_irr():
    from irgateway.zibal import estimate_buyer_fee
    assert estimate_buyer_fee(10_000) == 2_200  # 2k minimum and 10% VAT
    assert estimate_buyer_fee(10_000_000) == 22_000  # capped at 20k + VAT
    assert estimate_buyer_fee(100_000, currency='IRR') == 22_000
    # For non-capped values, fee must be calculated against the gross payment,
    # rather than naively adding fee(base) to base.
    middle = estimate_buyer_fee(500_000)
    assert middle == 5_562
    assert middle >= ((500_000 + middle + 99) // 100 * 11 + 9) // 10
    assert middle - 1 < ((500_000 + middle - 1 + 99) // 100 * 11 + 9) // 10


def test_zibal_auto_request_keeps_amount_consistent_and_explicit_fees_work():
    from irgateway.zibal import estimate_buyer_fee
    c = attach(ZibalClient('m', config=ZibalConfig(fee_type='BUYER')),
               b_response(trackId=10), b_response(trackId=11))
    p = c.request(100_000, 'https://example.com', buyer_fee='auto')
    assert p.payable_amount == 100_000 + estimate_buyer_fee(100_000)
    assert p.buyer_fee == estimate_buyer_fee(100_000)
    assert p.amount_rials == c._session.sent[0][1]['amount'] == p.payable_amount * 10
    q = c.request(100_000, 'https://example.com', buyer_fee=0)
    assert q.payable_amount == 100_000
    assert c.calculate_buyer_fee(100_000) == estimate_buyer_fee(100_000)


def test_zibal_custom_policy_and_serialize():
    from irgateway.zibal import ZibalFeePolicy, estimate_buyer_fee
    special = ZibalFeePolicy(rate_bps=50, minimum_irt=0, maximum_irt=500, vat_bps=0)
    config = ZibalConfig(fee_type='BUYER', fee_policy=special)
    restored = ZibalConfig.from_dict(config.to_dict(include_extended=True))
    assert restored.fee_policy == special
    assert estimate_buyer_fee(100_000, policy=restored.fee_policy) == 500
    c = attach(ZibalClient('m', config=restored), b_response(trackId=12))
    p = c.request(100_000, 'https://example.com', buyer_fee='auto')
    assert p.payable_amount == 100_500
    with pytest.raises(ValueError, match='maximum_irt'):
        ZibalFeePolicy(minimum_irt=2_000, maximum_irt=1_000)
    with pytest.raises(ValueError, match='non-converging'):
        ZibalFeePolicy(rate_bps=9_999, vat_bps=1_000)


def test_buyer_fee_auto_rejects_invalid_values():
    from irgateway.zibal import estimate_buyer_fee
    for invalid in (True, -1, 1.1, 'AUTO', '1'):
        c = ZibalClient('m', config=ZibalConfig(fee_type='BUYER'))
        with pytest.raises(ValueError):
            c.request(1000, 'https://example.com', buyer_fee=invalid)
    with pytest.raises(ValueError):
        estimate_buyer_fee(True)
    with pytest.raises(ValueError):
        estimate_buyer_fee(1000, currency='BTC')


def test_async_zarinpal_buyer_fee_auto_parity():
    async def run():
        c = AsyncZarinpalClient('id', config=ZarinpalConfig(fee_type='BUYER'))
        c._session = FakeAsyncSession(
            FakeAsyncResponse({'data': {'code': 100, 'amount': 100_000,
                                        'fee_type': 'Merchant', 'suggested_amount': 104_329}}),
            FakeAsyncResponse({'data': {'code': 100, 'authority': 'AUTH'}}))
        p = await c.request(10_000, 'https://example.com', 'order', buyer_fee='auto')
        assert p.payable_amount == 10_433
        assert c._session.sent[0][0].endswith('feeCalculation.json')
        assert c._session.sent[1][1]['amount'] == 104330
    asyncio.run(run())


def test_async_zibal_buyer_fee_auto_parity():
    async def run():
        c = AsyncZibalClient('m', config=ZibalConfig(fee_type='BUYER'))
        c._session = FakeAsyncSession(FakeAsyncResponse({'result': 100, 'trackId': 7}))
        assert await c.calculate_buyer_fee(10_000) == 2_200
        p = await c.request(10_000, 'https://example.com', buyer_fee='auto')
        assert p.payable_amount == 12_200
        assert c._session.sent[0][1]['amount'] == 122_000
    asyncio.run(run())


def test_zarinpal_auto_payment_verify_uses_saved_payable_amount():
    c = attach(ZarinpalClient('m', config=ZarinpalConfig(fee_type='BUYER')),
               z_response(amount=100_000, fee_type='Merchant', suggested_amount=104329),
               z_response(authority='AUTO'), z_response(ref_id=1122))
    payment = c.request(10_000, 'https://example.com/cb', 'x', buyer_fee='auto')
    assert c.verify(payment.authority, payment.payable_amount).is_success
    assert c._session.sent[1][1]['amount'] == c._session.sent[2][1]['amount']
    assert payment.to_dict(include_extended=True)['buyer_fee'] == 433


def test_zibal_auto_verify_expected_paid_amount():
    c = attach(ZibalClient('m', config=ZibalConfig(fee_type='BUYER')),
               b_response(trackId=99), b_response(refNumber=7, amount=122000))
    payment = c.request(10000, 'https://example.com/cb', buyer_fee='auto')
    assert c.verify(payment.track_id, expected_amount=payment.payable_amount).is_success
    assert payment.buyer_fee == 2200


def test_zarinpal_auto_prevalidates_url_before_quote():
    c = attach(ZarinpalClient('m', config=ZarinpalConfig(fee_type='BUYER')),
               z_response(amount=100_000, fee_type='Merchant', suggested_amount=104329))
    with pytest.raises(ValueError):
        c.request(10_000, 'not-a-url', 'x', buyer_fee='auto')
    assert c._session.sent == []
