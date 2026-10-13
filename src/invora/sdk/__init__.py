"""SDK Invora для бота мерчанта.

Платежи в звёздах нельзя провести через Invora: `sendInvoice` работает только
с токеном самого бота. Поэтому мерчант ловит `successful_payment` у себя и
передаёт событие нам — этим и занимается SDK.
"""

from invora.sdk.stars import StarsReporter, report_stars_refund, report_stars_payment

__all__ = ["StarsReporter", "report_stars_payment", "report_stars_refund"]
