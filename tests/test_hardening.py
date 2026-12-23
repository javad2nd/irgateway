"""Regression tests for the 0.3.3 hardening pass (drop-in vs 0.2.11)."""
import asyncio

import pytest
import requests

from irgateway import (
    AsyncZibalClient, GatewayHTTPError, GatewayProtocolError,
    GatewayTransportError, PaymentAmountMismatch, ZarinpalClient, ZibalClient,
    is_valid_iban,
)
from irgateway._core import legacy_buyer_fee
from irgateway.zarinpal import ZarinpalConfig
from irgateway.zarinpal.enums import PaymentStatus
from irgateway.zarinpal.types import (
    FeeCalculation, PaymentCartData, PaymentCartDataAddedCosts,
    PaymentCartDataItem, PaymentMetadata, Wage,
)
from irgateway.zibal import ZibalConfig, ZibalPaymentStatus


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
        self.sent.append((url, json, kwargs))
        reply = self.responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        pass


def attach(client, *responses):
    client._session = Session(responses)
    client._owns_session = False
    return client


def z_response(**kwargs):
    return Response({'data': {'code': 100, **kwargs}, 'errors': []})


def b_response(**kwargs):
    return Response({'result': 100, **kwargs})


# 1. Legacy fee is currency-consistent; IRT amounts are untouched.
def test_legacy_fee_irr_matches_irt_order():
    for gateway in ('zarinpal', 'zibal'):
        assert legacy_buyer_fee(1_000_000, gateway=gateway, currency='IRR') == \
            legacy_buyer_fee(100_000, gateway=gateway, currency='IRT') * 10
    client = attach(ZibalClient('m', config=ZibalConfig(currency='IRR')),
                    b_response(trackId=1))
    payment = client.request(1_000_000, 'https://example.com/cb')
    assert payment.buyer_fee == 22_400 and payment.amount_rials == 1_022_400


# 2. reverse(): HTTP failure raises, business rejection still returns False.
def test_reverse_http_error_is_not_masked_as_false():
    client = attach(ZarinpalClient('id'),
                    Response({'errors': {'code': -60, 'message': 'no'}}, status=500),
                    Response({'data': {'code': -60}, 'errors': []}),
                    z_response())
    with pytest.raises(GatewayHTTPError):
        client.reverse('AUTH')
    assert client.reverse('AUTH') is False
    assert client.reverse('AUTH') is True


# 3. Zibal verify validates same-client payments without expected_amount.
def test_zibal_verify_same_client_fail_closed():
    client = attach(ZibalClient('m'),
                    b_response(trackId=10),
                    b_response(refNumber=1, amount=999),
                    b_response(trackId=11),
                    b_response(refNumber=2))  # amount missing
    payment = client.request(100_000, 'https://example.com/cb')
    with pytest.raises(PaymentAmountMismatch):
        client.verify(payment.track_id)
    payment2 = client.request(100_000, 'https://example.com/cb')
    with pytest.raises(GatewayProtocolError, match='missing amount'):
        client.verify(payment2.track_id)


def test_zibal_verify_expected_original_amount_accepted_for_known_payment():
    client = attach(ZibalClient('m'), b_response(trackId=10),
                    b_response(refNumber=1, amount=1_022_400))
    payment = client.request(100_000, 'https://example.com/cb')
    # Caller passes the plan price, not the gross payable: still validated
    # against the real charged total.
    assert client.verify(payment.track_id, expected_amount=100_000).is_success


def test_zibal_verification_multiplexing_parsed():
    client = attach(ZibalClient('m'), b_response(
        refNumber=1, amount=1000,
        multiplexingInfos=[{'iban': 'IR123456789012345678901234', 'amount': 500}]))
    result = client.verify(42)
    assert result.multiplexing[0].iban == 'IR123456789012345678901234'
    assert result.multiplexing[0].amount == 500


# 4. Malformed gateway responses raise GatewayProtocolError, not TypeError.
def test_malformed_responses_are_protocol_errors():
    client = attach(ZarinpalClient('id'),
                    z_response(authorities=None),
                    z_response(ref_id=1, wages=['x']),
                    z_response(),  # verify success without ref_id
                    Response({'data': {'code': 100}, 'errors': []}))
    with pytest.raises(GatewayProtocolError):
        client.unverified()
    with pytest.raises(GatewayProtocolError):
        client.verify('AUTH', 1000)
    with pytest.raises(GatewayProtocolError, match='ref_id'):
        client.verify('AUTH', 1000)
    with pytest.raises(GatewayProtocolError, match='incomplete'):
        client.calculate_fee(1000)

    zibal = attach(ZibalClient('m'), b_response(amount=1000))
    with pytest.raises(GatewayProtocolError, match='refNumber'):
        zibal.verify(42)


def test_from_dict_coerces_integer_strings():
    from irgateway.zarinpal.types import PaymentRequest
    request = PaymentRequest.from_dict(
        {'authority': 'A', 'code': '100', 'payment_url': 'https://example.com'})
    assert request.code == 100 and request.is_success
    with pytest.raises(TypeError):
        PaymentRequest.from_dict({'authority': 'A', 'code': True,
                                  'payment_url': 'https://example.com'})


# 5. Async client survives event-loop changes; injected session not closed.
def test_async_client_across_event_loops():
    client = AsyncZibalClient('zibal')

    async def open_session():
        await client._ensure_session()
        return client._session

    first = asyncio.run(open_session())
    second = asyncio.run(open_session())
    assert second is not first and not second.closed
    asyncio.run(client.close())


def test_injected_session_is_not_closed():
    session = Session([b_response(trackId=1)])
    client = ZibalClient('m', session=session)
    client.request(1000, 'https://example.com/cb')
    client.close()  # must not close the caller's session
    assert session.sent[0][2]['allow_redirects'] is False


# 6. New opt-in API surface.
def test_expire_in_and_zibal_card_options():
    zarin = attach(ZarinpalClient('id', config=ZarinpalConfig(fee_type='MERCHANT')),
                   z_response(authority='A'))
    zarin.request(10000, 'https://example.com/cb', 'x', expire_in=3600)
    assert zarin._session.sent[0][1]['expire_in'] == 3600

    zibal = attach(ZibalClient('m', config=ZibalConfig(fee_type='MERCHANT')),
                   b_response(trackId=1))
    zibal.request(10000, 'https://example.com/cb', mobile='09120000000',
                  allowed_cards=['6037991234567890'], check_mobile_with_card=True)
    payload = zibal._session.sent[0][1]
    assert payload['allowedCards'] == ['6037991234567890']
    assert payload['checkMobileWithCard'] is True
    with pytest.raises(ValueError):
        zibal.request(10000, 'https://example.com/cb', allowed_cards=['123'])
    with pytest.raises(ValueError):
        zibal.request(10000, 'https://example.com/cb', mobile='not-a-mobile')


def test_inquiry_typed_and_raw_unchanged():
    client = attach(ZibalClient('m'),
                    b_response(status=1, amount=1022400, orderId='o1', refNumber=7),
                    b_response(status=1, amount=1022400, orderId='o1', refNumber=7),
                    b_response(status=99))
    typed = client.inquiry_typed(555)
    assert typed.status is ZibalPaymentStatus.PAID_VERIFIED
    assert typed.amount == 1022400 and typed.ref_number == 7
    assert client.inquiry(555)['status'] == 1
    unknown = client.inquiry_typed(555)
    assert unknown.status is None and unknown.status_code == 99


def test_cart_payload_has_no_nulls_and_wage_iban_validated():
    client = attach(ZarinpalClient('id', config=ZarinpalConfig(fee_type='MERCHANT')),
                    z_response(authority='A'))
    cart = PaymentCartData(items=[PaymentCartDataItem('a', 1000, 2)],
                           added_costs=PaymentCartDataAddedCosts(tax=500))
    client.request(100000, 'https://example.com/cb', 'x', cart_data=cart)
    sent_cart = client._session.sent[0][1]['cart_data']
    assert sent_cart == {'items': [{'item_name': 'a', 'item_amount': 10000,
                                    'item_count': 2, 'item_amount_sum': 20000}],
                         'added_costs': {'tax': 5000}}
    with pytest.raises(ValueError):
        client.request(100000, 'https://example.com/cb', 'x',
                       wages=[Wage('NOT-AN-IBAN', 100, 'partner')])
    with pytest.raises(ValueError):
        client.request(100000, 'https://example.com/cb', 'x',
                       metadata=PaymentMetadata(mobile='123'))


def test_iban_checksum_helper():
    assert is_valid_iban('IR062960000000100324200001')
    assert not is_valid_iban('IR123456789012345678901234')
    assert not is_valid_iban('IRxxx')
    assert not is_valid_iban(None)


# 7. Packaging / config behaviour.
def test_float_timeout_and_template_validation():
    assert ZibalConfig(timeout=2.5).timeout == 2.5
    assert ZarinpalConfig(timeout=0.5).timeout == 0.5
    with pytest.raises(ValueError):
        ZibalConfig(timeout=0)
    with pytest.raises(ValueError):
        ZibalConfig(startpay_endpoint='https://example.com/pay')
    with pytest.raises(ValueError):
        ZibalConfig(startpay_endpoint='https://example.com/{other}')


def test_read_retries_opt_in_only():
    config = ZibalConfig(read_retries=2)
    client = attach(ZibalClient('m', config=config),
                    requests.ConnectionError('down'),
                    Response({'result': 100, 'status': 1}))
    assert client.inquiry(1)['status'] == 1
    assert len(client._session.sent) == 2

    # Mutations never retry, even with read_retries set.
    client = attach(ZibalClient('m', config=config),
                    requests.ConnectionError('down'))
    with pytest.raises(GatewayTransportError):
        client.request(1000, 'https://example.com/cb')
    assert len(client._session.sent) == 1


def test_gateway_message_preserved_on_mapped_exception():
    from irgateway.zarinpal.errors import ValidationException
    client = attach(ZarinpalClient('id'),
                    Response({'errors': {'code': -9, 'message': 'amount invalid'}}))
    with pytest.raises(ValidationException) as exc:
        client.request(1000, 'https://example.com/cb', 'x')
    assert exc.value.gateway_message == 'amount invalid'


def test_top_level_exports_and_sensitive_repr():
    import irgateway
    assert irgateway.__version__ == '0.3.4'
    assert irgateway.ZibalClient is ZibalClient
    metadata = PaymentMetadata(mobile='09120000000', email='a@example.com')
    assert '09120000000' not in repr(metadata)
    assert 'a@example.com' not in repr(metadata)


def test_inquiry_status_case_insensitive():
    client = attach(ZarinpalClient('id'), z_response(status='paid'))
    assert client.inquiry('AUTH') is PaymentStatus.PAID


def test_fee_calculation_positional_and_optional_fields():
    fee = FeeCalculation(100000, 2000, 'Merchant', 102000)
    assert fee.suggested_amount == 102000
    assert FeeCalculation(amount=100000).fee is None
