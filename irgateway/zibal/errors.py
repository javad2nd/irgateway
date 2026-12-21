class ZibalException(Exception):
    """Base exception for Zibal SDK"""

    def __init__(self, code: int, message: str, message_fa: str = ""):
        self.code = code
        self.message = message
        self.message_fa = message_fa
        super().__init__(f"[{code}] {message}")

    def __str__(self):
        return f"[{self.code}] {self.message}\n{self.message_fa}"


class MerchantNotFoundException(ZibalException):
    def __init__(self):
        super().__init__(102, "Merchant not found", "مرچنت یافت نشد")


class MerchantInactiveException(ZibalException):
    def __init__(self):
        super().__init__(103, "Merchant is inactive", "مرچنت غیرفعال")


class MerchantInvalidException(ZibalException):
    def __init__(self):
        super().__init__(104, "Merchant is invalid", "مرچنت نامعتبر")


class AmountTooSmallException(ZibalException):
    def __init__(self):
        super().__init__(105, "Amount must be greater than 1000 Rials",
                         "مبلغ (amount) بایستی بزرگتر از 1,000 ریال باشد")


class InvalidCallbackUrlException(ZibalException):
    def __init__(self):
        super().__init__(106, "Callback URL is invalid", "آدرس بازگشت (callbackUrl) نامعتبر می‌باشد")


class AmountExceedsLimitException(ZibalException):
    def __init__(self):
        super().__init__(113, "Amount exceeds the transaction limit", "مبلغ تراکنش از سقف میزان تراکنش بیشتر است")


class AlreadyVerifiedException(ZibalException):
    def __init__(self):
        super().__init__(201, "Transaction has already been verified", "قبلا تایید شده")


class PaymentFailedOrUnpaidException(ZibalException):
    def __init__(self):
        super().__init__(202, "Order is unpaid or failed", "سفارش پرداخت نشده یا ناموفق بوده است")


class InvalidTrackIdException(ZibalException):
    def __init__(self):
        super().__init__(203, "Track ID is invalid", "شماره پیگیری (trackId) نامعتبر می‌باشد")


class InternalServerException(ZibalException):
    def __init__(self):
        super().__init__(-2, "Internal server error", "خطای داخلی")


class UserCanceledException(ZibalException):
    def __init__(self):
        super().__init__(3, "Canceled by user", "لغو شده توسط کاربر")


class InvalidCardNumberException(ZibalException):
    def __init__(self):
        super().__init__(4, "Invalid card number", "شماره کارت نامعتبر می‌باشد")


class InsufficientFundsException(ZibalException):
    def __init__(self):
        super().__init__(5, "Insufficient funds", "موجودی حساب کافی نمی‌باشد")


class IncorrectPinException(ZibalException):
    def __init__(self):
        super().__init__(6, "Incorrect PIN", "رمز واردشده اشتباه می‌باشد")


class TooManyRequestsException(ZibalException):
    def __init__(self):
        super().__init__(7, "Too many requests", "تعداد درخواست‌ها بیش از حد مجاز می‌باشد")


class DailyTransactionCountLimitException(ZibalException):
    def __init__(self):
        super().__init__(8, "Daily internet payment count limit exceeded",
                         "تعداد پرداخت اینترنتی روزانه بیش از حد مجاز می‌باشد")


class DailyTransactionAmountLimitException(ZibalException):
    def __init__(self):
        super().__init__(9, "Daily internet payment amount limit exceeded",
                         "مبلغ پرداخت اینترنتی روزانه بیش از حد مجاز می‌باشد")


class InvalidCardIssuerException(ZibalException):
    def __init__(self):
        super().__init__(10, "Invalid card issuer", "صادرکننده‌ی کارت نامعتبر می‌باشد")


class SwitchErrorException(ZibalException):
    def __init__(self):
        super().__init__(11, "Switch error", "خطای سوییچ")


class CardInaccessibleException(ZibalException):
    def __init__(self):
        super().__init__(12, "Card inaccessible", "کارت قابل دسترسی نمی‌باشد")


ERROR_MAP = {
    -2: InternalServerException,
    3: UserCanceledException,
    4: InvalidCardNumberException,
    5: InsufficientFundsException,
    6: IncorrectPinException,
    7: TooManyRequestsException,
    8: DailyTransactionCountLimitException,
    9: DailyTransactionAmountLimitException,
    10: InvalidCardIssuerException,
    11: SwitchErrorException,
    12: CardInaccessibleException,
    102: MerchantNotFoundException,
    103: MerchantInactiveException,
    104: MerchantInvalidException,
    105: AmountTooSmallException,
    106: InvalidCallbackUrlException,
    113: AmountExceedsLimitException,
    201: AlreadyVerifiedException,
    202: PaymentFailedOrUnpaidException,
    203: InvalidTrackIdException,
}

__all__ = [
    'ZibalException',
    'MerchantNotFoundException',
    'MerchantInactiveException',
    'MerchantInvalidException',
    'AmountTooSmallException',
    'InvalidCallbackUrlException',
    'AmountExceedsLimitException',
    'AlreadyVerifiedException',
    'PaymentFailedOrUnpaidException',
    'InvalidTrackIdException',
    'InternalServerException',
    'UserCanceledException',
    'InvalidCardNumberException',
    'InsufficientFundsException',
    'IncorrectPinException',
    'TooManyRequestsException',
    'DailyTransactionCountLimitException',
    'DailyTransactionAmountLimitException',
    'InvalidCardIssuerException',
    'SwitchErrorException',
    'CardInaccessibleException',
    'ERROR_MAP',
]
