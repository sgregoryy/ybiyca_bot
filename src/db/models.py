from sqlalchemy import Column, Integer, String, Text, BigInteger, Boolean, DateTime, ForeignKey, Float
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship
from src.db.database import Base
import enum


class SubscriptionPlan(enum.Enum):
    MONTH_1 = "1_month"
    MONTH_3 = "3_months"
    MONTH_6 = "6_months"
    YEAR_1 = "1_year"


class Currency(Base):
    """Валюты и способы оплаты"""

    __tablename__ = "currencies"

    id = Column(Integer, primary_key=True)
    code = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    symbol = Column(String, nullable=False)
    is_active = Column(Boolean, default=True)
    requires_manual_confirmation = Column(Boolean, default=False)
    created_at = Column(DateTime, server_default=func.now())

    tariff_prices = relationship("TariffPrice", back_populates="currency")
    payment_methods = relationship("PaymentMethodCurrency", back_populates="currency")


class PaymentMethod(Base):
    """Способы оплаты"""

    __tablename__ = "payment_methods"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    code = Column(String, nullable=False, unique=True)
    default_currency_id = Column(Integer, ForeignKey("currencies.id"), nullable=False)
    price_modifier = Column(Float, default=0.0)
    fixed_fee = Column(Float, default=0.0)
    settings = Column(String, nullable=True)
    is_active = Column(Boolean, default=True)
    display_order = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())

    default_currency = relationship("Currency", foreign_keys=[default_currency_id])
    supported_currencies = relationship("PaymentMethodCurrency", back_populates="payment_method")


class PaymentMethodCurrency(Base):
    """Связь между способами оплаты и поддерживаемыми валютами"""

    __tablename__ = "payment_method_currencies"

    id = Column(Integer, primary_key=True)
    payment_method_id = Column(Integer, ForeignKey("payment_methods.id"), nullable=False)
    currency_id = Column(Integer, ForeignKey("currencies.id"), nullable=False)
    is_default = Column(Boolean, default=False)

    payment_method = relationship("PaymentMethod", back_populates="supported_currencies")
    currency = relationship("Currency", back_populates="payment_methods")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, unique=True, nullable=False)
    username = Column(String, nullable=True)
    full_name = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    is_active = Column(Boolean, default=True)
    language = Column(String(10), default="ru")
    is_blocked = Column(Boolean, nullable=False, default=False, server_default="false")
    blocked_until = Column(DateTime, nullable=True)  # naive UTC, NULL with is_blocked=True = permanent
    block_reason = Column(Text, nullable=True)
    muted_until = Column(DateTime, nullable=True)    # naive UTC; no channel ban

    subscriptions = relationship("Subscription", back_populates="user")


class Subscription(Base):
    __tablename__ = "subscriptions"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    plan_id = Column(Integer, ForeignKey("tariff_plans.id"), nullable=False)
    start_date = Column(DateTime, server_default=func.now())
    end_date = Column(DateTime, nullable=False)
    is_active = Column(Boolean, default=True)

    user = relationship("User", back_populates="subscriptions")
    plan = relationship("TariffPlan")


class Channel(Base):
    """Channel access configuration"""

    __tablename__ = "channels"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    channel_id = Column(BigInteger, nullable=False)
    invite_link = Column(String, nullable=False)
    is_active = Column(Boolean, default=True)
    display_order = Column(Integer, default=0)

    tariff_plans = relationship("TariffPlan", back_populates="channel")


class TariffPlan(Base):
    __tablename__ = "tariff_plans"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    code = Column(String, nullable=False, unique=True)
    price = Column(Float, nullable=False)
    duration_days = Column(Integer, nullable=False)
    channel_id = Column(Integer, ForeignKey("channels.id"), nullable=False)
    is_active = Column(Boolean, default=True)
    display_order = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())

    prices = relationship("TariffPrice", back_populates="tariff")
    channel = relationship("Channel", back_populates="tariff_plans")


class TariffPrice(Base):
    """Цены тарифов в разных валютах"""

    __tablename__ = "tariff_prices"

    id = Column(Integer, primary_key=True)
    tariff_id = Column(Integer, ForeignKey("tariff_plans.id"), nullable=False)
    currency_id = Column(Integer, ForeignKey("currencies.id"), nullable=False)
    price = Column(Float, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())

    tariff = relationship("TariffPlan", back_populates="prices")
    currency = relationship("Currency", back_populates="tariff_prices")


class Payment(Base):
    __tablename__ = "payments"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    plan_id = Column(Integer, ForeignKey("tariff_plans.id"), nullable=False)
    currency_id = Column(Integer, ForeignKey("currencies.id"), nullable=False)
    payment_method_id = Column(Integer, ForeignKey("payment_methods.id"), nullable=False)
    amount = Column(Float, nullable=False)
    screenshot_file_id = Column(String, nullable=True)
    external_id = Column(String, nullable=True)
    status = Column(String, default="pending")
    created_at = Column(DateTime, server_default=func.now())
    processed_at = Column(DateTime, nullable=True)
    notes = Column(String, nullable=True)

    user = relationship("User")
    plan = relationship("TariffPlan")
    currency = relationship("Currency")
    payment_method = relationship("PaymentMethod")


class Service(Base):
    """Услуга, которую продаёт владелец (название, цену и описание он задаёт в админке)"""

    __tablename__ = "services"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    price = Column(Float, default=0.0)  # 0 = цена по запросу
    access_url = Column(String, nullable=True)  # куда ведёт ссылка доступа
    login_enc = Column(Text, nullable=True)  # логин (зашифрован)
    password_enc = Column(Text, nullable=True)  # пароль (зашифрован)
    is_active = Column(Boolean, default=True)
    display_order = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())


class AccessLink(Base):
    """Временная ссылка доступа к услуге"""

    __tablename__ = "access_links"

    id = Column(Integer, primary_key=True)
    token = Column(String, unique=True, nullable=False, index=True)
    service_id = Column(Integer, ForeignKey("services.id"), nullable=False)
    tg_user_id = Column(BigInteger, nullable=True)  # кому выдана (если известно)
    expires_at = Column(DateTime, nullable=False)
    max_uses = Column(Integer, nullable=True)  # None = без лимита до истечения срока
    uses = Column(Integer, default=0)
    revoked = Column(Boolean, default=False)
    created_at = Column(DateTime, nullable=False)

    service = relationship("Service")


class ServiceOrder(Base):
    """Покупка услуги клиентом"""

    __tablename__ = "service_orders"

    id = Column(Integer, primary_key=True)
    service_id = Column(Integer, ForeignKey("services.id"), nullable=False)
    tg_user_id = Column(BigInteger, nullable=False)
    username = Column(String, nullable=True)
    full_name = Column(String, nullable=True)
    amount = Column(Float, nullable=False)
    method = Column(String, nullable=False)  # manual / youkassa / cryptobot
    status = Column(String, default="pending")  # pending / paid / rejected
    external_id = Column(String, nullable=True)
    screenshot_file_id = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False)
    paid_at = Column(DateTime, nullable=True)

    service = relationship("Service")


class RepairOrder(Base):
    """Ремонт телефона, присланного из другого города"""

    __tablename__ = "repair_orders"

    id = Column(Integer, primary_key=True)
    tg_user_id = Column(BigInteger, nullable=False, index=True)
    username = Column(String, nullable=True)
    full_name = Column(String, nullable=True)
    city = Column(String, nullable=False)
    model = Column(String, nullable=False)
    problem = Column(Text, nullable=False)
    contact = Column(String, nullable=True)
    status = Column(String, default="new")
    price = Column(Float, nullable=True)
    track_out = Column(String, nullable=True)  # трек СДЭК «обратно клиенту»
    # Оплата: способ выставляет админ (youkassa / manual), статус pending/paid
    payment_method = Column(String, nullable=True)
    payment_status = Column(String, nullable=True)
    payment_external_id = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class Staff(Base):
    """Сотрудники с ролью (владельцы из ADMIN_IDS в таблице не хранятся)"""

    __tablename__ = "staff"

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, unique=True, nullable=False)
    role = Column(String, nullable=False)  # manager / master
    name = Column(String, nullable=True)
    added_by = Column(BigInteger, nullable=True)
    added_at = Column(DateTime, nullable=False)


class AdminAudit(Base):
    """Журнал действий администраторов"""

    __tablename__ = "admin_audit"

    id = Column(Integer, primary_key=True)
    admin_id = Column(BigInteger, nullable=False, index=True)
    admin_name = Column(String, nullable=True)
    action = Column(String, nullable=False)
    target = Column(String, nullable=True)
    details = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False)


class PromoCode(Base):
    __tablename__ = "promo_codes"

    id = Column(Integer, primary_key=True)
    code = Column(String, unique=True, nullable=False, index=True)  # хранится в верхнем регистре
    kind = Column(String, nullable=False)  # percent / fixed
    value = Column(Float, nullable=False)
    max_uses = Column(Integer, nullable=True)  # None = без лимита
    valid_until = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, nullable=False)


class PromoRedemption(Base):
    """Активация промокода клиентом: active = скидка зарезервирована, used = подписка оплачена"""

    __tablename__ = "promo_redemptions"

    id = Column(Integer, primary_key=True)
    promo_id = Column(Integer, ForeignKey("promo_codes.id"), nullable=False)
    tg_user_id = Column(BigInteger, nullable=False, index=True)
    status = Column(String, default="active")
    created_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)

    promo = relationship("PromoCode")


class RepairNote(Base):
    """Внутренняя заметка по ремонту (клиент её не видит)"""

    __tablename__ = "repair_notes"

    id = Column(Integer, primary_key=True)
    repair_id = Column(Integer, nullable=False, index=True)
    author_id = Column(BigInteger, nullable=True)
    text = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False)


class RepairWarranty(Base):
    __tablename__ = "repair_warranty"

    repair_id = Column(Integer, primary_key=True)
    until = Column(DateTime, nullable=False)
    notified = Column(Boolean, default=False)
